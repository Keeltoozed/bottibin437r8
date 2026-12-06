"""
binance_executor.py
===================
Боевой и Демо-исполнитель для Binance USD-M Futures (Demo Trading: demo-fapi.binance.com / Prod: fapi.binance.com):
  - Автоматический расчёт HMAC-SHA256 подписи и синхронизация серверного времени Binance (-1021 protection).
  - Кэш exchangeInfo (tickSize, stepSize, minQty, minNotional) + Decimal-округление без ошибок -1111 / -4164.
  - Кэш leverageBracket: автоматический зажим плеча min(целевое, maxLever монеты) -> 0 ошибок "Leverage X is not valid".
  - Принудительный режим маржи CROSSED (Cross Margin) + One-Way режим (dualSidePosition=false).
  - Поддержка обновлённого Binance 2026 Algo Order API (/fapi/v1/algoOrder) для биржевых STOP_MARKET SL и TAKE_PROFIT_MARKET TP.
  - Авто-синхронизация (reconcile) открытых позиций и реальных закрытий при рестарте Render или срабатывании SL/TP на бирже.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp

import config


class BinanceFuturesExecutor:
    """Асинхронный исполнитель реальных и демо-ордеров Binance USD-M Futures."""

    def __init__(self):
        self._sessions: Dict[int, aiohttp.ClientSession] = {}
        self._sym_locks: Dict[Tuple[int, str], asyncio.Lock] = {}
        self._time_offset_ms: int = 0
        self._last_time_sync: float = 0.0
        self._specs: Dict[str, Dict[str, Any]] = {}
        self._specs_ts: float = 0.0
        self._max_lev: Dict[str, int] = {}
        self._lev_ts: float = 0.0
        self.dual_side_position: bool = False
        self.account_ready: bool = False
        self.can_trade: bool = False
        self.wallet_balance: float = 0.0
        self.available_balance: float = 0.0
        self.last_status_msg: str = "Paper mode"

    @staticmethod
    def base_url() -> str:
        custom = (getattr(config, "BINANCE_LIVE_BASE_URL", "") or "").strip().rstrip("/")
        if custom:
            return custom
        if getattr(config, "USE_TESTNET", True):
            return getattr(config, "BINANCE_TESTNET_FUTURES_URL", "https://demo-fapi.binance.com").rstrip("/")
        return getattr(config, "BINANCE_FUTURES_PUBLIC_URL", "https://fapi.binance.com").rstrip("/")

    @staticmethod
    def is_live_mode() -> bool:
        """True только когда LIVE_EXCHANGE='binance', выключен PAPER_TRADING, разрешён SM_ALLOW_LIVE и заданы API-ключи."""
        return (
            (getattr(config, "LIVE_EXCHANGE", "bitget") or "").strip().lower() == "binance"
            and (not getattr(config, "PAPER_TRADING", True))
            and bool(getattr(config, "SM_ALLOW_LIVE", False))
            and bool((getattr(config, "BINANCE_API_KEY", "") or "").strip())
            and bool((getattr(config, "BINANCE_SECRET", "") or "").strip())
        )

    def _get_lock(self, sym: str) -> asyncio.Lock:
        lid = id(asyncio.get_running_loop())
        if len(self._sym_locks) > 400:
            self._sym_locks = {k: v for k, v in self._sym_locks.items() if k[0] == lid}
        key = (lid, sym)
        lk = self._sym_locks.get(key)
        if lk is None:
            lk = asyncio.Lock()
            self._sym_locks[key] = lk
        return lk

    async def _get_session(self) -> aiohttp.ClientSession:
        lid = id(asyncio.get_running_loop())
        sess = self._sessions.get(lid)
        if sess is None or sess.closed:
            if len(self._sessions) > 4:
                for old_s in list(self._sessions.values()):
                    try:
                        if not old_s.closed:
                            await old_s.close()
                    except Exception:
                        pass
                self._sessions.clear()
            api_key = (getattr(config, "BINANCE_API_KEY", "") or "").strip()
            sess = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                headers={"X-MBX-APIKEY": api_key, "Accept": "application/json"},
            )
            self._sessions[lid] = sess
        return sess

    async def close(self):
        for s in list(self._sessions.values()):
            try:
                if not s.closed:
                    await s.close()
            except Exception:
                pass
        self._sessions.clear()

    def _sign_qs(self, params: Optional[Dict[str, Any]] = None) -> str:
        secret = (getattr(config, "BINANCE_SECRET", "") or "").strip().encode("utf-8")
        p: Dict[str, Any] = {}
        for k, v in (params or {}).items():
            if v is not None:
                p[k] = v
        p["timestamp"] = int(time.time() * 1000) + self._time_offset_ms
        p.setdefault("recvWindow", 10000)
        qs = urlencode(p)
        sig = hmac.new(secret, qs.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{qs}&signature={sig}"

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        signed: bool = True,
    ) -> Tuple[int, Any]:
        sess = await self._get_session()
        base = self.base_url()
        for attempt in range(2):
            qs = self._sign_qs(params) if signed else urlencode(params or {})
            url = f"{base}{path}" + (f"?{qs}" if qs and method.upper() in ("GET", "DELETE") else "")
            data_body = qs if (qs and method.upper() in ("POST", "PUT")) else None
            headers = {"Content-Type": "application/x-www-form-urlencoded"} if data_body else None
            try:
                async with sess.request(method.upper(), url, data=data_body, headers=headers) as resp:
                    status = resp.status
                    try:
                        payload = await resp.json(content_type=None)
                    except Exception:
                        payload = {"raw": await resp.text()}
                    if status == 400 and isinstance(payload, dict) and payload.get("code") == -1021 and attempt == 0:
                        await self._sync_server_time()
                        continue
                    return status, payload
            except Exception as e:
                if attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                return 0, {"msg": f"{type(e).__name__}: {e}"}
        return 0, {"msg": "unknown request failure"}

    async def _sync_server_time(self):
        status, data = await self._request("GET", "/fapi/v1/time", signed=False)
        if status == 200 and isinstance(data, dict) and data.get("serverTime"):
            self._time_offset_ms = int(data["serverTime"]) - int(time.time() * 1000)
            self._last_time_sync = time.time()

    async def ensure_specs_loaded(self, force: bool = False) -> bool:
        now = time.time()
        if not force and self._specs and (now - self._specs_ts) < 1800:
            return True
        if now - self._last_time_sync > 1800:
            await self._sync_server_time()

        st, ex = await self._request("GET", "/fapi/v1/exchangeInfo", signed=False)
        if st != 200 or not isinstance(ex, dict):
            return bool(self._specs)

        specs: Dict[str, Dict[str, Any]] = {}
        for item in ex.get("symbols", []):
            if item.get("status") != "TRADING" or item.get("contractType") != "PERPETUAL" or item.get("quoteAsset") != "USDT":
                continue
            tick = "0.0001"
            step = "1"
            min_qty = 0.0
            max_qty = 1e12
            min_notional = 5.0
            for f in item.get("filters", []):
                ft = f.get("filterType")
                if ft == "PRICE_FILTER" and f.get("tickSize"):
                    tick = str(f["tickSize"])
                elif ft == "LOT_SIZE":
                    if f.get("stepSize"):
                        step = str(f["stepSize"])
                    min_qty = float(f.get("minQty", 0) or 0)
                    max_qty = float(f.get("maxQty", 1e12) or 1e12)
                elif ft in ("MIN_NOTIONAL", "NOTIONAL"):
                    val = float(f.get("notional", f.get("minNotional", 5.0)) or 5.0)
                    min_notional = max(min_notional, val)
            specs[item["symbol"]] = {
                "tick": tick,
                "step": step,
                "min_qty": min_qty,
                "max_qty": max_qty,
                "min_notional": min_notional,
                "px_prec": int(item.get("pricePrecision", 6) or 6),
                "qty_prec": int(item.get("quantityPrecision", 3) or 3),
            }
        self._specs = specs
        self._specs_ts = now

        # Кэшируем допустимое плечо по каждой монете, чтобы никогда не падать с "Leverage X is not valid"
        if (getattr(config, "BINANCE_API_KEY", "") or "").strip():
            st_b, br = await self._request("GET", "/fapi/v1/leverageBracket", signed=True)
            if st_b == 200 and isinstance(br, list):
                lev_map: Dict[str, int] = {}
                for row in br:
                    sym_b = row.get("symbol")
                    brackets = row.get("brackets") or []
                    if sym_b and brackets:
                        lev_map[sym_b] = int(brackets[0].get("initialLeverage", 20) or 20)
                if lev_map:
                    self._max_lev = lev_map
                    self._lev_ts = now
        return bool(self._specs)

    def is_tradable(self, symbol: str) -> bool:
        if not self._specs:
            return True
        return symbol in self._specs

    def get_max_leverage(self, symbol: str, default: int = 20) -> int:
        return int(self._max_lev.get(symbol, default))

    @staticmethod
    def _quantize_step(value: float, step_str: str, rounding=ROUND_DOWN) -> str:
        d_val = Decimal(str(value))
        d_step = Decimal(str(step_str)).normalize()
        if d_step <= 0:
            return str(value)
        q = (d_val / d_step).to_integral_value(rounding=rounding) * d_step
        q_norm = q.quantize(d_step) if d_step < Decimal("1") else Decimal(int(q))
        txt = format(q_norm, "f")
        return txt.rstrip("0").rstrip(".") if "." in txt else txt

    def format_qty(self, symbol: str, qty: float) -> Tuple[float, str]:
        sp = self._specs.get(symbol)
        if not sp or qty <= 0:
            return 0.0, "0"
        s = self._quantize_step(qty, sp["step"], rounding=ROUND_DOWN)
        return float(s or 0.0), s

    def format_price(self, symbol: str, price: float) -> Tuple[float, str]:
        sp = self._specs.get(symbol)
        if not sp or price <= 0:
            return float(price), f"{price:.6f}"
        s = self._quantize_step(price, sp["tick"], rounding=ROUND_HALF_UP)
        return float(s), s

    async def preflight_check(self) -> Tuple[bool, str]:
        """Проверяет подключение, права ключа, One-Way режим и баланс на Binance Demo/Live."""
        await self.ensure_specs_loaded()
        st_d, d_dual = await self._request("GET", "/fapi/v1/positionSide/dual", signed=True)
        if st_d == 200 and isinstance(d_dual, dict):
            is_hedge = bool(d_dual.get("dualSidePosition", False))
            if is_hedge:
                st_set, res_set = await self._request("POST", "/fapi/v1/positionSide/dual", {"dualSidePosition": "false"}, signed=True)
                if st_set == 200 or (isinstance(res_set, dict) and res_set.get("code") == -4059):
                    is_hedge = False
            self.dual_side_position = is_hedge

        st, acc = await self._request("GET", "/fapi/v2/account", signed=True)
        if st != 200 or not isinstance(acc, dict):
            self.account_ready = False
            self.can_trade = False
            self.last_status_msg = f"Ошибка API Binance ({st}): {acc}"
            return False, self.last_status_msg

        self.can_trade = bool(acc.get("canTrade", False))
        try:
            self.wallet_balance = float(acc.get("totalWalletBalance") or 0.0)
            self.available_balance = float(acc.get("availableBalance") or 0.0)
        except (TypeError, ValueError):
            self.wallet_balance = 0.0
            self.available_balance = 0.0

        env_tag = "DEMO" if getattr(config, "USE_TESTNET", True) else "LIVE"
        if not self.can_trade or self.wallet_balance <= 0.0:
            self.account_ready = False
            self.last_status_msg = (
                f"[{env_tag}] Ключ отвечает, но canTrade={self.can_trade}, баланс=${self.wallet_balance:.2f}. "
                f"На demo.binance.com открой раздел Фьючерсы, нажми Faucet/Пополнить демо USDT и проверь право 'Enable Futures' у API-ключа."
            )
            return False, self.last_status_msg

        self.account_ready = True
        self.last_status_msg = (
            f"🟢 Binance {env_tag} активен ({self.base_url()}) | Баланс: ${self.wallet_balance:.2f} (свободно ${self.available_balance:.2f}) | Cross Margin"
        )
        return True, self.last_status_msg

    async def fetch_price(self, symbol: str) -> Optional[float]:
        st, d = await self._request("GET", "/fapi/v1/ticker/price", {"symbol": symbol}, signed=False)
        if st == 200 and isinstance(d, dict) and d.get("price"):
            px = float(d["price"])
            return px if px > 0 else None
        return None

    async def fetch_prices_map(self, symbols: Optional[List[str]] = None) -> Dict[str, float]:
        st, d = await self._request("GET", "/fapi/v1/ticker/price", signed=False)
        out: Dict[str, float] = {}
        if st == 200 and isinstance(d, list):
            want = set(symbols) if symbols else None
            for item in d:
                sym = item.get("symbol")
                if not sym or (want is not None and sym not in want):
                    continue
                try:
                    px = float(item.get("price") or 0)
                    if px > 0:
                        out[sym] = px
                except (TypeError, ValueError):
                    pass
        return out

    async def _ensure_cross_and_leverage(self, symbol: str, req_leverage: int) -> Tuple[bool, int, str]:
        margin_mode = str(getattr(config, "LIVE_MARGIN_TYPE", "CROSSED") or "CROSSED").upper()
        st_m, res_m = await self._request("POST", "/fapi/v1/marginType", {"symbol": symbol, "marginType": margin_mode}, signed=True)
        if st_m != 200 and not (isinstance(res_m, dict) and res_m.get("code") == -4046):
            return False, int(req_leverage), f"marginType err: {res_m}"

        max_lev = self.get_max_leverage(symbol, default=20)
        eff_lev = max(1, min(int(req_leverage), max_lev))
        st_l, res_l = await self._request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": eff_lev}, signed=True)
        if st_l != 200:
            # Если биржа по размеру позы просит ещё меньшее плечо, откатываемся на безопасное 10x
            for fallback_lev in (min(eff_lev, 20), min(eff_lev, 10), 5):
                st_l2, _ = await self._request("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": fallback_lev}, signed=True)
                if st_l2 == 200:
                    return True, fallback_lev, ""
            return False, eff_lev, f"leverage err: {res_l}"
        return True, eff_lev, ""

    async def _cancel_all_symbol_orders(self, symbol: str):
        await self._request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": symbol}, signed=True)
        await self._request("DELETE", "/fapi/v1/algoOpenOrders", {"symbol": symbol}, signed=True)

    async def _place_conditional_order(
        self,
        symbol: str,
        close_side: str,
        order_type: str,
        trigger_price: float,
    ) -> Tuple[bool, Optional[str], str]:
        """Ставит биржевой условный ордер SL/TP через Binance 2026 Algo Order API (с фолбэком на /fapi/v1/order)."""
        _, trig_str = self.format_price(symbol, trigger_price)
        tag_id = f"rh_{symbol}_{order_type[:2].lower()}_{int(time.time()*1000)%10000000}"
        algo_params = {
            "algoType": "CONDITIONAL",
            "symbol": symbol,
            "side": close_side,
            "type": order_type,
            "triggerPrice": trig_str,
            "closePosition": "true",
            "workingType": "CONTRACT_PRICE",
            "priceProtect": "TRUE",
            "clientAlgoId": tag_id,
        }
        if self.dual_side_position:
            algo_params["positionSide"] = "LONG" if close_side == "SELL" else "SHORT"
        st, res = await self._request("POST", "/fapi/v1/algoOrder", algo_params, signed=True)
        if st == 200 and isinstance(res, dict):
            return True, str(res.get("algoId") or res.get("clientAlgoId") or tag_id), ""
        if st == 404 or (isinstance(res, dict) and res.get("code") == -1000):
            # Фолбэк для старых тестнет-шлюзов без algoOrder
            leg_params = {
                "symbol": symbol,
                "side": close_side,
                "type": order_type,
                "stopPrice": trig_str,
                "closePosition": "true",
                "workingType": "CONTRACT_PRICE",
                "priceProtect": "TRUE",
            }
            st2, res2 = await self._request("POST", "/fapi/v1/order", leg_params, signed=True)
            if st2 == 200 and isinstance(res2, dict):
                return True, str(res2.get("orderId") or tag_id), ""
            return False, None, str(res2)
        return False, None, str(res)

    async def open_market_with_sl_tp(
        self,
        symbol: str,
        side: str,
        notional_usdt: float,
        req_leverage: int,
        sl_price: float,
        tp_price: float,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Открывает реальную Cross-позицию на Binance Futures + ставит биржевые SL и TP."""
        await self.ensure_specs_loaded()
        if not self.is_tradable(symbol):
            return False, f"{symbol} не торгуется на Binance Futures", {}
        if not self.account_ready:
            ok_pre, msg_pre = await self.preflight_check()
            if not ok_pre:
                return False, msg_pre, {}

        sp = self._specs[symbol]
        async with self._get_lock(symbol):
            ref_px = await self.fetch_price(symbol)
            if not ref_px or ref_px <= 0:
                return False, f"нет котировки Binance для {symbol}", {}

            min_not = max(float(sp.get("min_notional", 5.0)), 5.05)
            eff_notional = max(float(notional_usdt), 0.0)
            if eff_notional < min_not:
                return False, f"объём ${eff_notional:.2f} < мин. Binance ${min_not:.2f}", {}

            raw_qty = eff_notional / ref_px
            qty, qty_str = self.format_qty(symbol, raw_qty)
            if qty < sp["min_qty"] or qty * ref_px < min_not:
                # Добираем ровно 1 шаг вверх, только если не превысим лимит > 15%
                step_f = float(sp["step"])
                bumped_qty, bumped_str = self.format_qty(symbol, qty + step_f * 1.01)
                if bumped_qty > 0 and bumped_qty * ref_px >= min_not and bumped_qty * ref_px <= eff_notional * 1.25:
                    qty, qty_str = bumped_qty, bumped_str
                else:
                    return False, f"qty {qty_str} (${qty*ref_px:.2f}) < minNotional ${min_not:.2f}", {}

            ok_m, eff_lev, m_err = await self._ensure_cross_and_leverage(symbol, req_leverage)
            if not ok_m:
                return False, m_err, {}

            open_side = "BUY" if side == "LONG" else "SELL"
            close_side = "SELL" if side == "LONG" else "BUY"
            ord_params: Dict[str, Any] = {
                "symbol": symbol,
                "side": open_side,
                "type": "MARKET",
                "quantity": qty_str,
                "newOrderRespType": "RESULT",
            }
            if self.dual_side_position:
                ord_params["positionSide"] = side

            st_o, res_o = await self._request("POST", "/fapi/v1/order", ord_params, signed=True)
            if st_o != 200 or not isinstance(res_o, dict):
                return False, f"order rejected ({st_o}): {res_o}", {}

            exec_qty = float(res_o.get("executedQty") or qty or 0.0)
            fill_px = float(res_o.get("avgPrice") or 0.0)
            if fill_px <= 0 and float(res_o.get("cumQuote") or 0.0) > 0 and exec_qty > 0:
                fill_px = float(res_o["cumQuote"]) / exec_qty
            if fill_px <= 0:
                fill_px = ref_px
            if exec_qty <= 0:
                return False, f"нулевое исполнение {res_o}", {}

            # Пересчитываем SL/TP от реального цены входа fill_px с сохранением исходной % дистанции
            sl_dist_pct = abs(sl_price - ref_px) / max(ref_px, 1e-9)
            tp_dist_pct = abs(tp_price - ref_px) / max(ref_px, 1e-9)
            real_sl = fill_px * (1.0 - sl_dist_pct) if side == "LONG" else fill_px * (1.0 + sl_dist_pct)
            real_tp = fill_px * (1.0 + tp_dist_pct) if side == "LONG" else fill_px * (1.0 - tp_dist_pct)

            # Гарантируем валидный отступ триггера от текущей рыночной цены
            cur_px = (await self.fetch_price(symbol)) or fill_px
            if side == "LONG":
                real_sl = min(real_sl, cur_px * 0.994)
                real_tp = max(real_tp, cur_px * 1.006)
            else:
                real_sl = max(real_sl, cur_px * 1.006)
                real_tp = min(real_tp, cur_px * 0.994)

            await self._cancel_all_symbol_orders(symbol)
            ok_sl, sl_id, err_sl = await self._place_conditional_order(symbol, close_side, "STOP_MARKET", real_sl)
            if not ok_sl:
                # АВАРИЙНАЯ ЗАЩИТА: если биржевой стоп не поставился, немедленно закрываем позицию, не оставляя без стопа!
                print(f"🚨 [BINANCE LIVE SAFETY] SL не встал для {symbol} ({err_sl}) — экстренно закрываем позу!", flush=True)
                _, close_q_str = self.format_qty(symbol, exec_qty)
                em_params = {"symbol": symbol, "side": close_side, "type": "MARKET", "quantity": close_q_str, "reduceOnly": "true"}
                if self.dual_side_position:
                    em_params.pop("reduceOnly", None)
                    em_params["positionSide"] = side
                await self._request("POST", "/fapi/v1/order", em_params, signed=True)
                return False, f"биржевой SL отклонен ({err_sl}) — позиция сразу закрыта", {}

            ok_tp, tp_id, err_tp = await self._place_conditional_order(symbol, close_side, "TAKE_PROFIT_MARKET", real_tp)
            if not ok_tp:
                print(f"⚠️ [BINANCE LIVE] TP не поставился для {symbol}: {err_tp} (SL стоит, TP добьёт ExitManager)", flush=True)

            real_margin = round((exec_qty * fill_px) / max(eff_lev, 1), 4)
            sl_q, _ = self.format_price(symbol, real_sl)
            tp_q, _ = self.format_price(symbol, real_tp)
            print(
                f"⚡ [BINANCE {'DEMO' if getattr(config, 'USE_TESTNET', True) else 'LIVE'} OPEN] {side} {symbol} | "
                f"Qty={exec_qty} @ ${fill_px} | Маржа=${real_margin:.2f} ({eff_lev}x Cross) | Биржевой SL=${sl_q} | TP=${tp_q}",
                flush=True,
            )
            return True, "OK", {
                "fill_price": fill_px,
                "qty": exec_qty,
                "leverage": eff_lev,
                "margin_usdt": real_margin,
                "sl_price": sl_q,
                "tp_price": tp_q,
                "order_id": str(res_o.get("orderId", "")),
                "sl_algo_id": sl_id,
                "tp_algo_id": tp_id,
            }

    async def update_exchange_sl_tp(
        self,
        symbol: str,
        side: str,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None,
    ) -> bool:
        """Обновляет биржевые ордера SL/TP при переводе в БУ+, Lock2 или продлении до 7R."""
        if not self.is_live_mode():
            return False
        await self.ensure_specs_loaded()
        if not self.is_tradable(symbol):
            return False
        close_side = "SELL" if side == "LONG" else "BUY"
        async with self._get_lock(symbol):
            cur_px = await self.fetch_price(symbol)
            st_o, open_algos = await self._request("GET", "/fapi/v1/openAlgoOrders", {"symbol": symbol}, signed=True)
            algos_list = open_algos if (st_o == 200 and isinstance(open_algos, list)) else []

            if new_sl is not None and new_sl > 0:
                if cur_px and ((side == "LONG" and new_sl >= cur_px * 0.999) or (side == "SHORT" and new_sl <= cur_px * 1.001)):
                    return False
                for ao in algos_list:
                    if str(ao.get("orderType") or ao.get("type") or "").startswith("STOP"):
                        aid = ao.get("algoId")
                        if aid is not None:
                            await self._request("DELETE", "/fapi/v1/algoOrder", {"algoId": str(aid)}, signed=True)
                ok_sl, _, err_sl = await self._place_conditional_order(symbol, close_side, "STOP_MARKET", new_sl)
                if not ok_sl:
                    print(f"⚠️ [BINANCE SL UPDATE] {symbol} SL=${new_sl}: {err_sl}", flush=True)
                    return False

            if new_tp is not None and new_tp > 0:
                if cur_px and ((side == "LONG" and new_tp <= cur_px * 1.001) or (side == "SHORT" and new_tp >= cur_px * 0.999)):
                    return False
                for ao in algos_list:
                    if "TAKE_PROFIT" in str(ao.get("orderType") or ao.get("type") or ""):
                        aid = ao.get("algoId")
                        if aid is not None:
                            await self._request("DELETE", "/fapi/v1/algoOrder", {"algoId": str(aid)}, signed=True)
                await self._place_conditional_order(symbol, close_side, "TAKE_PROFIT_MARKET", new_tp)
        return True

    async def close_position_market(
        self,
        symbol: str,
        side: str,
        partial_pct: float = 1.0,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Закрывает реальную позицию на Binance (или фиксирует реальную цену уже сработавшего биржевого SL/TP)."""
        await self.ensure_specs_loaded()
        async with self._get_lock(symbol):
            st_r, risks = await self._request("GET", "/fapi/v2/positionRisk", {"symbol": symbol}, signed=True)
            pos_amt = 0.0
            if st_r == 200 and isinstance(risks, list):
                for row in risks:
                    amt = float(row.get("positionAmt") or 0.0)
                    if abs(amt) > 0:
                        if (not self.dual_side_position) or row.get("positionSide") == side:
                            pos_amt = amt
                            break

            if abs(pos_amt) <= 0.0:
                # Позиция уже закрыта на бирже (сработал STOP_MARKET или TAKE_PROFIT_MARKET!)
                await self._cancel_all_symbol_orders(symbol)
                fill_px = await self._fetch_last_exit_fill(symbol)
                return True, {"already_closed": True, "fill_price": fill_px}

            partial_pct = min(max(float(partial_pct), 0.01), 1.0)
            target_qty = abs(pos_amt) if partial_pct >= 0.99 else abs(pos_amt) * partial_pct
            q_val, q_str = self.format_qty(symbol, target_qty)
            if q_val <= 0:
                q_val, q_str = self.format_qty(symbol, abs(pos_amt))
            if partial_pct >= 0.99:
                await self._cancel_all_symbol_orders(symbol)

            close_side = "SELL" if pos_amt > 0 else "BUY"
            params: Dict[str, Any] = {
                "symbol": symbol,
                "side": close_side,
                "type": "MARKET",
                "quantity": q_str,
                "newOrderRespType": "RESULT",
            }
            if self.dual_side_position:
                params["positionSide"] = side
            else:
                params["reduceOnly"] = "true"

            st_c, res_c = await self._request("POST", "/fapi/v1/order", params, signed=True)
            if st_c != 200 or not isinstance(res_c, dict):
                return False, {"err": str(res_c)}

            exec_q = float(res_c.get("executedQty") or q_val or 0.0)
            avg_px = float(res_c.get("avgPrice") or 0.0)
            if avg_px <= 0 and float(res_c.get("cumQuote") or 0.0) > 0 and exec_q > 0:
                avg_px = float(res_c["cumQuote"]) / exec_q
            if avg_px <= 0:
                avg_px = (await self.fetch_price(symbol)) or 0.0
            return True, {"already_closed": False, "fill_price": avg_px, "qty": exec_q, "order_id": str(res_c.get("orderId", ""))}

    async def _fetch_last_exit_fill(self, symbol: str) -> Optional[float]:
        st, trades = await self._request("GET", "/fapi/v1/userTrades", {"symbol": symbol, "limit": 5}, signed=True)
        if st == 200 and isinstance(trades, list) and trades:
            try:
                last_t = trades[-1]
                px = float(last_t.get("price") or 0.0)
                return px if px > 0 else None
            except Exception:
                pass
        return await self.fetch_price(symbol)

    async def reconcile_positions(self, portfolio_obj: Any):
        """Синхронизирует открытые позиции с Binance: закрывает сработавшие на бирже SL/TP и подхватывает забытые после рестарта."""
        if not self.is_live_mode():
            return
        st, acc = await self._request("GET", "/fapi/v2/account", signed=True)
        if st != 200 or not isinstance(acc, dict):
            return
        self.can_trade = bool(acc.get("canTrade", False))
        try:
            self.wallet_balance = float(acc.get("totalWalletBalance") or 0.0)
            self.available_balance = float(acc.get("availableBalance") or 0.0)
        except (TypeError, ValueError):
            pass

        ex_positions: Dict[str, Dict[str, Any]] = {}
        for row in (acc.get("positions") or []):
            try:
                amt = float(row.get("positionAmt") or 0.0)
                if abs(amt) > 0:
                    ex_positions[row["symbol"]] = row
            except (TypeError, ValueError):
                continue

        # 1. Если локально висит live-позиция, а на бирже она уже закрылась (SL/TP на Binance сработал) -> закрываем в журнале по цене биржи
        paper_removed = False
        for sym, pos in list(portfolio_obj.open_positions.items()):
            if not pos.get("live_mode"):
                portfolio_obj.open_positions.pop(sym, None)
                paper_removed = True
                continue
            if sym not in ex_positions:
                fill_px = (await self._fetch_last_exit_fill(sym)) or float(pos.get("current_price") or pos["entry_price"])
                await self._cancel_all_symbol_orders(sym)
                sg = 1 if pos.get("side") == "LONG" else -1
                r_now = sg * (fill_px - float(pos["entry_price"])) / max(float(pos.get("risk_dist") or 1e-9), 1e-9)
                if r_now >= 2.5:
                    reason = f"🎯 Биржевой TP ({r_now:+.2f}R)"
                elif pos.get("breakeven_set") or r_now >= 0.0:
                    reason = f"🛡️ Биржевой SL/Lock ({r_now:+.2f}R)"
                else:
                    reason = f"🛑 Биржевой Stop-Loss ({r_now:+.2f}R)"
                portfolio_obj.close_position(sym, fill_px, reason=reason, partial_pct=1.0)

        # 2. Если на Binance открыта позиция, которой нет в portfolio.json (после рестарта Render) -> импортируем её обратно
        for sym, row in ex_positions.items():
            if sym in portfolio_obj.open_positions:
                continue
            try:
                amt = float(row.get("positionAmt") or 0.0)
                ep = float(row.get("entryPrice") or 0.0)
                lev = int(float(row.get("leverage") or 20) or 20)
                notional = float(row.get("notional") or (abs(amt) * ep))
                mg = round(abs(notional) / max(lev, 1), 4)
                side = "LONG" if amt > 0 else "SHORT"
                cur_px = (await self.fetch_price(sym)) or ep
                sl_pct = 0.04
                sgn = 1 if side == "LONG" else -1
                sl_px = config.round_price(ep * (1.0 - sgn * sl_pct))
                tp_px = config.round_price(ep * (1.0 + sgn * sl_pct * float(getattr(config, "SM_TP1_R", 4.0))))
                portfolio_obj.open_positions[sym] = {
                    "id": f"{sym}_{int(time.time())}",
                    "symbol": sym,
                    "side": side,
                    "entry_price": ep,
                    "current_price": cur_px,
                    "margin_usdt": mg,
                    "initial_margin_usdt": mg,
                    "notional_value": round(abs(notional), 2),
                    "coins_qty": abs(amt),
                    "leverage": lev,
                    "wick_sl": sl_px,
                    "original_sl": sl_px,
                    "risk_dist": abs(ep - sl_px),
                    "risk_usd": round(mg * lev * sl_pct, 3),
                    "atr_pct": sl_pct / 2.5,
                    "tp1": tp_px,
                    "tp2": tp_px,
                    "tp3": tp_px,
                    "exit_plan": {
                        "profile": "SMART_MONEY_TG_1H_DON24",
                        "tp1_r": float(getattr(config, "SM_TP1_R", 4.0)),
                        "tp1_share": 1.0,
                        "tp1_lock_r": 0.0,
                        "tp2_r": 5.0,
                        "tp2_share": 0.0,
                        "tp2_lock_r": 0.0,
                        "early_be_r": float(getattr(config, "SM_BE_TRIGGER_R", 1.0)),
                        "safe_lock_r": float(getattr(config, "SM_SAFE_LOCK_R", 0.25)),
                        "safe_buf_pct": float(getattr(config, "SM_SAFE_BUFFER_PCT", 0.0020)),
                        "lock2_trigger_r": float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)),
                        "lock2_lock_r": float(getattr(config, "SM_LOCK2_LOCK_R", 1.0)),
                    },
                    "tp1_hit": False,
                    "tp2_hit": False,
                    "breakeven_set": False,
                    "highest_price": max(ep, cur_px),
                    "lowest_price": min(ep, cur_px),
                    "unrealized_pnl": float(row.get("unRealizedProfit") or 0.0),
                    "pnl_pct": 0.0,
                    "realized_pnl_accum": 0.0,
                    "gross_pnl_accum": 0.0,
                    "fees_accum": 0.0,
                    "weighted_exit_num": 0.0,
                    "weighted_exit_den": 0.0,
                    "partial_notes": [],
                    "groq_reason": "🔄 Восстановлено с Binance Futures при синхронизации",
                    "opened_at": time.time(),
                    "opened_at_str": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "live_mode": True,
                }
                portfolio_obj.save()
                print(f"🔄 [BINANCE SYNC] Импортирована открытая поза {side} {sym} (Qty={abs(amt)} @ ${ep}, {lev}x)", flush=True)
            except Exception as e:
                print(f"⚠️ [BINANCE SYNC] Ошибка импорта {sym}: {e}", flush=True)

        alloc_cap = float(getattr(config, "LIVE_ALLOCATED_CAPITAL_USDT", 0.0) or 0.0)
        if alloc_cap <= 0:
            alloc_cap = float(getattr(config, "INITIAL_BALANCE", 20.0) or 20.0)
        has_live_hist = any(bool(t.get("live_mode")) for t in getattr(portfolio_obj, "trade_history", []))
        has_live_open = any(bool(p.get("live_mode")) for p in getattr(portfolio_obj, "open_positions", {}).values())
        if not has_live_hist and not has_live_open and alloc_cap > 0:
            target_cash = round(min(alloc_cap, self.available_balance), 2) if self.available_balance > 0 else round(alloc_cap, 2)
            if abs(float(portfolio_obj.cash) - target_cash) > 0.01 or abs(float(portfolio_obj.initial_balance) - target_cash) > 0.01 or paper_removed:
                portfolio_obj.initial_balance = target_cash
                portfolio_obj.cash = target_cash
                portfolio_obj.peak_equity = target_cash
                portfolio_obj.trade_history = [t for t in portfolio_obj.trade_history if t.get("live_mode")]
                portfolio_obj.symbol_lockouts.clear()
                portfolio_obj.consecutive_losses = 0
                portfolio_obj.daily_losses_count = 0
                portfolio_obj.save()
                print(f"💵 [BINANCE SYNC] База Live/Demo портфеля установлена на ${target_cash:.2f} (Binance доступно ${self.available_balance:.2f})", flush=True)
        elif paper_removed:
            portfolio_obj.save()

    async def sync_sl_if_live(
        self,
        pos: Optional[Dict[str, Any]],
        symbol: str,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None,
    ) -> bool:
        """Обновляет биржевой SL/TP на Binance, если позиция реально открыта на бирже."""
        if pos and pos.get("live_mode") and self.is_live_mode():
            return await self.update_exchange_sl_tp(symbol, pos.get("side", "LONG"), new_sl=new_sl, new_tp=new_tp)
        return True

    async def close_portfolio_position(
        self,
        portfolio_obj: Any,
        symbol: str,
        cur_price: float,
        reason: str,
        partial_pct: float = 1.0,
    ) -> bool:
        """Единая точка закрытия позиции: для Live-сделок сначала закрывает на Binance, затем пишет в журнал."""
        pos = portfolio_obj.open_positions.get(symbol)
        if not pos:
            return False
        fill_px = cur_price
        if pos.get("live_mode") and self.is_live_mode():
            ok_c, c_info = await self.close_position_market(symbol, pos.get("side", "LONG"), partial_pct=partial_pct)
            if not ok_c:
                print(f"⚠️ [BINANCE CLOSE FAIL] {symbol}: {c_info} — оставляем позицию до повторного синка!", flush=True)
                return False
            fill_px = float(c_info.get("fill_price") or cur_price or pos.get("current_price") or pos["entry_price"])
        portfolio_obj.close_position(symbol, fill_px, reason=reason, partial_pct=partial_pct)
        return True

    async def self_test_order_roundtrip(self, symbol: str = "DOGEUSDT", notional_usdt: float = 6.0) -> Tuple[bool, List[str]]:
        """Безопасный live/demo тест: открывает ~$6 ордер, проверяет перенос SL и сразу закрывает без правки portfolio.json."""
        logs: List[str] = []
        ok_pre, msg_pre = await self.preflight_check()
        logs.append(f"1. Preflight: ok={ok_pre} | {msg_pre}")
        if not ok_pre:
            return False, logs

        await self.ensure_specs_loaded()
        if not self.is_tradable(symbol):
            logs.append(f"2. Контракт {symbol} недоступен на Binance Futures")
            return False, logs

        px = await self.fetch_price(symbol)
        if not px or px <= 0:
            logs.append(f"2. Нет котировки для {symbol}")
            return False, logs
        logs.append(f"2. Рынок {symbol}: цена=${px}")

        opened = False
        ok_o = False
        ok_c = False
        try:
            ok_o, err_o, info = await self.open_market_with_sl_tp(symbol, "LONG", notional_usdt, 10, px * 0.95, px * 1.08)
            if not ok_o:
                logs.append(f"3. Ошибка открытия {symbol}: {err_o}")
                return False, logs
            opened = True
            logs.append(
                f"3. Открыт {symbol} LONG: qty={info.get('qty')} @ ${info.get('fill_price')} | "
                f"{info.get('leverage')}x Cross | SL=${info.get('sl_price')} | TP=${info.get('tp_price')}"
            )
            ok_sl = await self.update_exchange_sl_tp(symbol, "LONG", new_sl=float(info["fill_price"]) * 0.96)
            logs.append(f"4. Перенос SL: ok={ok_sl}")
        finally:
            if opened:
                ok_c, c_info = await self.close_position_market(symbol, "LONG", partial_pct=1.0)
                logs.append(f"5. Закрытие {symbol}: ok={ok_c} | info={c_info}")

        return bool(ok_o and ok_c), logs


binance_executor = BinanceFuturesExecutor()
