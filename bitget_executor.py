"""
bitget_executor.py
==================
Боевой и Демо-исполнитель для Bitget USDT-M Futures API v2 (https://api.bitget.com):
  - Автоматическая подпись ACCESS-SIGN (HMAC-SHA256 + Base64) и синхронизация времени сервера (/api/v2/public/time).
  - Поддержка как реального счёта, так и Bitget Demo Trading (заголовок paptrading: 1 при BITGET_DEMO=true).
  - Кэш контрактов (/api/v2/mix/market/contracts): sizeMultiplier, pricePlace/priceEndStep, minTradeNum, minTradeUSDT и maxLever.
  - Принудительный Cross Margin (marginMode="crossed") и автоматическое определение Hedge / One-Way режима (posMode).
  - Биржевые SL/TP прямо при открытии (presetStopLossPrice/presetStopSurplusPrice + страхующая доустановка через place-tpsl-order) и перенос стопа в БУ+/Lock2/Trail/7R.
  - Авто-синхронизация (reconcile) открытых позиций, сработавших биржевых SL/TP и базы депозита ($20) при рестартах.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

import aiohttp

import config


class BitgetFuturesExecutor:
    """Асинхронный исполнитель реальных и демо-ордеров Bitget USDT-M Futures v2."""

    def __init__(self):
        self._sessions: Dict[int, aiohttp.ClientSession] = {}
        self._sym_locks: Dict[Tuple[int, str], asyncio.Lock] = {}
        self._time_offset_ms: int = 0
        self._last_time_sync: float = 0.0
        self._specs: Dict[str, Dict[str, Any]] = {}
        self._specs_ts: float = 0.0
        self._specs_demo_mode: Optional[bool] = None
        self._max_lev: Dict[str, int] = {}
        self.pos_mode: str = "hedge_mode"  # "hedge_mode" | "one_way_mode"
        self.account_ready: bool = False
        self.can_trade: bool = False
        self.wallet_balance: float = 0.0
        self.available_balance: float = 0.0
        self.last_status_msg: str = "Paper mode"

    @staticmethod
    def exchange_name() -> str:
        return "BITGET DEMO" if getattr(config, "BITGET_DEMO", False) else "BITGET LIVE"

    @staticmethod
    def base_url() -> str:
        return (getattr(config, "BITGET_BASE_URL", "https://api.bitget.com") or "https://api.bitget.com").strip().rstrip("/")

    @staticmethod
    def product_type() -> str:
        return (getattr(config, "BITGET_PRODUCT_TYPE", "USDT-FUTURES") or "USDT-FUTURES").strip()

    @staticmethod
    def is_live_mode() -> bool:
        """True только когда LIVE_EXCHANGE='bitget', выключен PAPER_TRADING, разрешён SM_ALLOW_LIVE и заданы ключи Bitget."""
        return (
            (getattr(config, "LIVE_EXCHANGE", "bitget") or "").strip().lower() == "bitget"
            and (not getattr(config, "PAPER_TRADING", True))
            and bool(getattr(config, "SM_ALLOW_LIVE", False))
            and bool((getattr(config, "BITGET_API_KEY", "") or "").strip())
            and bool((getattr(config, "BITGET_SECRET", "") or "").strip())
            and bool((getattr(config, "BITGET_PASSPHRASE", "") or "").strip())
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
            sess = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                headers={"Accept": "application/json", "Content-Type": "application/json", "locale": "en-US"},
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

    async def _sync_time(self, force: bool = False):
        now = time.time()
        if not force and (now - self._last_time_sync) < 900.0:
            return
        try:
            sess = await self._get_session()
            async with sess.get(f"{self.base_url()}/api/v2/public/time") as r:
                if r.status == 200:
                    d = await r.json()
                    srv = int((d.get("data") or {}).get("serverTime") or 0)
                    if srv > 0:
                        self._time_offset_ms = srv - int(time.time() * 1000)
                        self._last_time_sync = now
        except Exception:
            pass

    @staticmethod
    def _sign(ts: str, method: str, request_path: str, body_str: str, secret: str) -> str:
        msg = f"{ts}{method.upper()}{request_path}{body_str}"
        return base64.b64encode(
            hmac.new(secret.encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).digest()
        ).decode("utf-8")

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        signed: bool = False,
        retry: int = 1,
        force_no_demo: bool = False,
    ) -> Tuple[int, Any]:
        clean: Dict[str, Any] = {}
        if params:
            clean = {k: v for k, v in params.items() if v is not None}

        if signed:
            await self._sync_time(force=False)

        for attempt in range(retry + 1):
            sess = await self._get_session()
            m_up = method.upper()
            req_path = path
            body_str = ""
            if m_up == "GET":
                qs = urlencode(clean) if clean else ""
                if qs:
                    req_path = f"{path}?{qs}"
            else:
                body_str = json.dumps(clean, separators=(",", ":")) if clean else ""

            headers: Dict[str, str] = {"Content-Type": "application/json", "Accept": "application/json"}
            if getattr(config, "BITGET_DEMO", False) and (not force_no_demo):
                headers["paptrading"] = "1"
            if signed:
                ts = str(int(time.time() * 1000 + self._time_offset_ms))
                api_key = (getattr(config, "BITGET_API_KEY", "") or "").strip()
                secret = (getattr(config, "BITGET_SECRET", "") or "").strip()
                passphrase = (getattr(config, "BITGET_PASSPHRASE", "") or "").strip()
                headers.update({
                    "ACCESS-KEY": api_key,
                    "ACCESS-SIGN": self._sign(ts, m_up, req_path, body_str, secret),
                    "ACCESS-TIMESTAMP": ts,
                    "ACCESS-PASSPHRASE": passphrase,
                })

            url = f"{self.base_url()}{req_path}"
            try:
                if m_up == "GET":
                    async with sess.get(url, headers=headers) as r:
                        txt = await r.text()
                        status = r.status
                else:
                    async with sess.post(url, headers=headers, data=body_str) as r:
                        txt = await r.text()
                        status = r.status
                try:
                    data = json.loads(txt)
                except Exception:
                    data = {"raw": txt}

                # Рассинхрон timestamp / повторы
                if signed and isinstance(data, dict) and str(data.get("code", "")) in ("40005", "40006") and attempt < retry:
                    await self._sync_time(force=True)
                    continue
                if status in (429, 500, 502, 503, 504) and attempt < retry:
                    await asyncio.sleep(0.35 * (attempt + 1))
                    continue
                return status, data
            except Exception as e:
                if attempt < retry:
                    await asyncio.sleep(0.3)
                    continue
                return 0, {"err": f"{type(e).__name__}: {e}"}
        return 0, {"err": "max retries"}

    async def ensure_specs_loaded(self, force: bool = False, use_live_specs: Optional[bool] = None):
        """Загружает контракты Bitget USDT-FUTURES (sizeMultiplier, pricePlace/EndStep, minTradeUSDT, maxLever)."""
        now = time.time()
        effective_demo = (not use_live_specs) if use_live_specs is not None else bool(getattr(config, "BITGET_DEMO", False))
        if not force and self._specs and self._specs_demo_mode == effective_demo and (now - self._specs_ts) < 1800.0:
            return
        st, d = await self._request(
            "GET",
            "/api/v2/mix/market/contracts",
            {"productType": self.product_type()},
            signed=False,
            force_no_demo=(not effective_demo),
        )
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000" and isinstance(d.get("data"), list):
            new_specs: Dict[str, Dict[str, Any]] = {}
            new_lev: Dict[str, int] = {}
            for s in d["data"]:
                if s.get("symbolStatus") != "normal" or s.get("symbolType") != "perpetual":
                    continue
                if str(s.get("isRwa", "NO")).upper() == "YES":
                    continue
                sym = s.get("symbol")
                if not sym:
                    continue
                try:
                    p_place = int(s.get("pricePlace") or 4)
                    p_end = int(s.get("priceEndStep") or 1)
                    tick = Decimal(max(1, p_end)) * (Decimal(10) ** (-p_place))
                    step_raw = str(s.get("sizeMultiplier") or "").strip()
                    if step_raw and float(step_raw) > 0:
                        step = Decimal(step_raw)
                    else:
                        v_place = int(s.get("volumePlace") or 4)
                        step = Decimal(10) ** (-v_place)
                    min_qty = float(s.get("minTradeNum") or step)
                    min_notional = max(float(s.get("minTradeUSDT") or 5.0), 5.0)
                    max_lev = int(float(s.get("maxLever") or 20) or 20)
                    taker_fee = float(s.get("takerFeeRate") or 0.0006)
                except Exception:
                    continue
                new_specs[sym] = {
                    "tick": tick,
                    "step": step,
                    "min_qty": min_qty,
                    "min_notional": min_notional,
                    "taker_fee": taker_fee,
                }
                new_lev[sym] = max(1, max_lev)
            if new_specs:
                self._specs = new_specs
                self._max_lev = new_lev
                self._specs_ts = now
                self._specs_demo_mode = effective_demo

    def is_tradable(self, symbol: str) -> bool:
        return symbol in self._specs

    def get_max_leverage(self, symbol: str, default: int = 20) -> int:
        return int(self._max_lev.get(symbol, default))

    def format_qty(self, symbol: str, qty: float) -> Tuple[float, str]:
        sp = self._specs.get(symbol)
        if not sp or qty <= 0:
            val = max(0.0, round(float(qty), 4))
            return val, str(val)
        step: Decimal = sp["step"]
        q_dec = (Decimal(str(qty)) / step).to_integral_value(rounding=ROUND_DOWN) * step
        s = format(q_dec.normalize(), "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".") or "0"
        return float(q_dec), s

    def format_price(self, symbol: str, price: float) -> Tuple[float, str]:
        sp = self._specs.get(symbol)
        if not sp or price <= 0:
            val = config.round_price(float(price))
            return val, str(val)
        tick: Decimal = sp["tick"]
        p_dec = (Decimal(str(price)) / tick).to_integral_value(rounding=ROUND_HALF_UP) * tick
        s = format(p_dec.normalize(), "f")
        if "." in s:
            s = s.rstrip("0").rstrip(".") or "0"
        return float(p_dec), s

    def simulate_paper_order_constraints(
        self,
        symbol: str,
        side: str,
        ref_price: float,
        target_notional: float,
        req_leverage: int,
        sl_price: float,
        tp_price: float,
        cash_usdt: float,
        free_cross_margin_usdt: float,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Моделирует реальные ограничения Bitget LIVE для Paper Trading (maxLever, minTradeUSDT, minTradeNum, шаг лота, тик, проскальзывание, Cross Margin)."""
        if symbol not in self._specs:
            return False, f"{symbol} не торгуется на Bitget USDT-FUTURES", {}
        if ref_price <= 0:
            return False, f"некорректная цена {ref_price} для {symbol}", {}

        sp = self._specs[symbol]
        max_lev = self.get_max_leverage(symbol, default=20)
        eff_lev = max(1, min(int(req_leverage), max_lev))

        slip = float(getattr(config, "PAPER_SLIPPAGE_PCT", 0.0003))
        raw_fill = ref_price * (1.0 + slip) if side == "LONG" else ref_price * (1.0 - slip)
        fill_px, _ = self.format_price(symbol, raw_fill)
        if fill_px <= 0:
            fill_px = raw_fill

        min_not = max(float(sp.get("min_notional", 5.0)), 5.05)
        min_qty = float(sp.get("min_qty", 0.0))
        min_order_notional = max(min_not, min_qty * fill_px)
        min_order_margin = min_order_notional / eff_lev
        taker_fee = float(sp.get("taker_fee", 0.0006))

        max_margin_cap = min(max(0.0, float(free_cross_margin_usdt)), max(0.0, float(cash_usdt)) * 0.50)
        margin_avail_net = max(0.0, max_margin_cap / (1.0 + 2.0 * taker_fee * eff_lev))
        max_notional_by_margin = margin_avail_net * eff_lev

        if max_notional_by_margin < min_order_notional:
            return (
                False,
                f"не хватает маржи Bitget для {symbol}: мин.маржа ${min_order_margin:.2f} (плечо {eff_lev}x, мин.поза ${min_order_notional:.2f}), свободно ${free_cross_margin_usdt:.2f}",
                {},
            )

        eff_notional = min(float(target_notional), max_notional_by_margin)
        if eff_notional < min_order_notional:
            if min_order_notional <= float(target_notional) * 1.25 and min_order_notional <= max_notional_by_margin:
                eff_notional = min_order_notional
            else:
                return (
                    False,
                    f"поза ${eff_notional:.2f} < мин. Bitget ${min_order_notional:.2f} (плечо {eff_lev}x, мин.маржа ${min_order_margin:.2f})",
                    {},
                )

        qty, qty_str = self.format_qty(symbol, eff_notional / fill_px)
        if qty < min_qty or qty * fill_px < min_not:
            step_f = float(sp["step"])
            bumped_qty, bumped_str = self.format_qty(symbol, max(qty + step_f * 1.01, min_qty))
            if (
                bumped_qty >= min_qty
                and bumped_qty * fill_px >= min_not
                and bumped_qty * fill_px <= max(float(target_notional), min_order_notional) * 1.25
                and bumped_qty * fill_px <= max_notional_by_margin
            ):
                qty, qty_str = bumped_qty, bumped_str
            else:
                return (
                    False,
                    f"шаг лота {symbol}: qty={qty_str} (${qty * fill_px:.2f}) < мин. Bitget ${min_order_notional:.2f}",
                    {},
                )

        real_notional = round(qty * fill_px, 4)
        real_margin = round(real_notional / eff_lev, 4)
        sl_dist_pct = abs(float(sl_price) - float(ref_price)) / max(float(ref_price), 1e-9)
        tp_dist_pct = abs(float(tp_price) - float(ref_price)) / max(float(ref_price), 1e-9)
        adj_sl = fill_px * (1.0 - sl_dist_pct) if side == "LONG" else fill_px * (1.0 + sl_dist_pct)
        adj_tp = fill_px * (1.0 + tp_dist_pct) if side == "LONG" else fill_px * (1.0 - tp_dist_pct)
        sl_q, _ = self.format_price(symbol, adj_sl)
        tp_q, _ = self.format_price(symbol, adj_tp)
        return True, "OK", {
            "fill_price": fill_px,
            "qty": qty,
            "qty_str": qty_str,
            "leverage": eff_lev,
            "max_leverage": max_lev,
            "notional_usdt": real_notional,
            "margin_usdt": real_margin,
            "min_notional": round(min_order_notional, 2),
            "min_margin": round(min_order_margin, 2),
            "sl_price": sl_q,
            "tp_price": tp_q,
            "taker_fee": taker_fee,
        }

    async def preflight_check(self) -> Tuple[bool, str]:
        """Проверяет Bitget API v2, определяет posMode (hedge/one_way) и баланс USDT-FUTURES."""
        if not (
            (getattr(config, "BITGET_API_KEY", "") or "").strip()
            and (getattr(config, "BITGET_SECRET", "") or "").strip()
            and (getattr(config, "BITGET_PASSPHRASE", "") or "").strip()
        ):
            self.account_ready = False
            self.can_trade = False
            self.last_status_msg = "Не заданы BITGET_API_KEY / BITGET_SECRET / BITGET_PASSPHRASE"
            return False, self.last_status_msg

        await self.ensure_specs_loaded()
        await self._sync_time(force=True)

        st, d = await self._request("GET", "/api/v2/mix/account/accounts", {"productType": self.product_type()}, signed=True)
        if st != 200 or not isinstance(d, dict) or str(d.get("code")) != "00000":
            self.account_ready = False
            self.can_trade = False
            self.last_status_msg = f"Ошибка Bitget API ({st}): {d}"
            return False, self.last_status_msg

        rows = d.get("data") or []
        acct = next((x for x in rows if str(x.get("marginCoin", "")).upper() == "USDT"), rows[0] if rows else {})
        if not isinstance(acct, dict) or not acct:
            self.account_ready = False
            self.can_trade = False
            self.last_status_msg = f"Пустой ответ Bitget accounts: {d}"
            return False, self.last_status_msg

        self.pos_mode = str(acct.get("posMode") or "hedge_mode")
        try:
            self.wallet_balance = float(acct.get("usdtEquity") or acct.get("accountEquity") or 0.0)
            self.available_balance = float(acct.get("crossedMaxAvailable") or acct.get("available") or 0.0)
        except (TypeError, ValueError):
            self.wallet_balance = 0.0
            self.available_balance = 0.0

        env_tag = "DEMO" if getattr(config, "BITGET_DEMO", False) else "LIVE"
        if self.wallet_balance <= 0.0:
            self.account_ready = False
            self.can_trade = False
            self.last_status_msg = (
                f"[BITGET {env_tag}] Ключ отвечает, но баланс USDT-FUTURES = ${self.wallet_balance:.2f}. "
                f"Пополни фьючерсный аккаунт на Bitget (от $10-$20)."
            )
            return False, self.last_status_msg

        self.can_trade = True
        self.account_ready = True
        demo_warn = ""
        if getattr(config, "BITGET_DEMO", False) and len(self._specs) < 100:
            demo_warn = f" | ⚠️ DEMO ограничен {len(self._specs)} парами (для всех 240 альтов нужен BITGET_DEMO=false)"
        self.last_status_msg = (
            f"🟢 Bitget {env_tag} активен | Баланс: ${self.wallet_balance:.2f} (свободно ${self.available_balance:.2f}) | Cross Margin ({self.pos_mode}){demo_warn}"
        )
        return True, self.last_status_msg

    async def refresh_account_balance(self) -> bool:
        """Обновляет wallet_balance, available_balance и pos_mode напрямую с Bitget Futures."""
        if not self.is_live_mode():
            return False
        st_a, d_a = await self._request("GET", "/api/v2/mix/account/accounts", {"productType": self.product_type()}, signed=True)
        if st_a == 200 and isinstance(d_a, dict) and str(d_a.get("code")) == "00000":
            rows = d_a.get("data") or []
            acct = next((x for x in rows if str(x.get("marginCoin", "")).upper() == "USDT"), rows[0] if rows else {})
            if isinstance(acct, dict) and acct:
                self.pos_mode = str(acct.get("posMode") or self.pos_mode)
                try:
                    self.wallet_balance = float(acct.get("usdtEquity") or acct.get("accountEquity") or 0.0)
                    self.available_balance = float(acct.get("crossedMaxAvailable") or acct.get("available") or 0.0)
                    self.can_trade = self.wallet_balance > 0.0
                    self.account_ready = self.can_trade
                except (TypeError, ValueError):
                    pass
        return self.account_ready

    async def fetch_price(self, symbol: str) -> Optional[float]:
        st, d = await self._request(
            "GET", "/api/v2/mix/market/ticker",
            {"productType": self.product_type(), "symbol": symbol},
            signed=False,
        )
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            rows = d.get("data") or []
            row = rows[0] if isinstance(rows, list) and rows else (rows if isinstance(rows, dict) else {})
            px = float(row.get("lastPr") or row.get("markPrice") or 0.0)
            return px if px > 0 else None
        return None

    async def fetch_prices_map(self, symbols: Optional[List[str]] = None) -> Dict[str, float]:
        st, d = await self._request("GET", "/api/v2/mix/market/tickers", {"productType": self.product_type()}, signed=False)
        out: Dict[str, float] = {}
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            want = set(symbols) if symbols else None
            for item in (d.get("data") or []):
                sym = item.get("symbol")
                if not sym or (want is not None and sym not in want):
                    continue
                try:
                    px = float(item.get("lastPr") or item.get("markPrice") or 0.0)
                    if px > 0:
                        out[sym] = px
                except (TypeError, ValueError):
                    pass
        return out

    async def _ensure_cross_and_leverage(self, symbol: str, side: str, req_leverage: int) -> Tuple[bool, int, str]:
        raw_m = str(getattr(config, "LIVE_MARGIN_TYPE", "CROSSED") or "CROSSED").strip().lower()
        bg_margin = "crossed" if "cross" in raw_m else "isolated"
        prod = self.product_type()

        st_m, res_m = await self._request(
            "POST", "/api/v2/mix/account/set-margin-mode",
            {"symbol": symbol, "productType": prod, "marginCoin": "USDT", "marginMode": bg_margin},
            signed=True,
        )
        if st_m != 200 or not isinstance(res_m, dict) or str(res_m.get("code")) != "00000":
            msg_m = str(res_m.get("msg", "") if isinstance(res_m, dict) else res_m).lower()
            code_m = str(res_m.get("code", "") if isinstance(res_m, dict) else "")
            # На Bitget set-margin-mode может вернуть предупреждение, если режим уже crossed или не поддерживается на демо — в ордер всё равно передаём marginMode="crossed"
            if ("same" not in msg_m) and ("no change" not in msg_m) and ("already" not in msg_m) and (code_m not in ("40915", "40774")):
                print(f"⚠️ [BITGET MARGIN] {symbol} set-margin-mode ({code_m}): {res_m} — продолжаем с marginMode={bg_margin}", flush=True)

        max_lev = self.get_max_leverage(symbol, default=20)
        eff_lev = max(1, min(int(req_leverage), max_lev))
        hold_side = "long" if side == "LONG" else "short"

        res_l: Any = None
        for try_lev in dict.fromkeys([eff_lev, min(eff_lev, 20), min(eff_lev, 10), 5]):
            lev_payload: Dict[str, Any] = {
                "symbol": symbol,
                "productType": prod,
                "marginCoin": "USDT",
                "leverage": str(try_lev),
            }
            # На Bitget v2 в режиме crossed параметр holdSide опускается даже при hedge_mode!
            if bg_margin == "isolated" and self.pos_mode == "hedge_mode":
                lev_payload["holdSide"] = hold_side
            st_l, res_l = await self._request("POST", "/api/v2/mix/account/set-leverage", lev_payload, signed=True)
            if st_l == 200 and isinstance(res_l, dict) and str(res_l.get("code")) == "00000":
                return True, int(try_lev), ""
            if bg_margin == "crossed" and self.pos_mode == "hedge_mode":
                lev_retry = dict(lev_payload)
                lev_retry["holdSide"] = hold_side
                st_l2, res_l2 = await self._request("POST", "/api/v2/mix/account/set-leverage", lev_retry, signed=True)
                if st_l2 == 200 and isinstance(res_l2, dict) and str(res_l2.get("code")) == "00000":
                    return True, int(try_lev), ""
        return False, eff_lev, f"Bitget leverage err: {res_l}"

    async def _list_pending_tpsl(self, symbol: str) -> List[Dict[str, Any]]:
        st, d = await self._request(
            "GET", "/api/v2/mix/order/orders-plan-pending",
            {"productType": self.product_type(), "symbol": symbol, "planType": "profit_loss"},
            signed=True,
        )
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            data = d.get("data") or {}
            if isinstance(data, dict):
                return list(data.get("entrustedList") or [])
            if isinstance(data, list):
                return data
        return []

    async def _cancel_symbol_plans(self, symbol: str, plan_kinds: Optional[Tuple[str, ...]] = None, hold_side: Optional[str] = None):
        plans = await self._list_pending_tpsl(symbol)
        prod = self.product_type()
        for pl in plans:
            p_type = str(pl.get("planType") or "")
            if plan_kinds is not None and p_type not in plan_kinds:
                continue
            if hold_side and pl.get("holdSide") and str(pl.get("holdSide")).lower() != hold_side.lower():
                continue
            oid = pl.get("orderId")
            if oid:
                await self._request(
                    "POST", "/api/v2/mix/order/cancel-plan-order",
                    {"symbol": symbol, "productType": prod, "marginCoin": "USDT", "orderId": str(oid), "planType": p_type or "loss_plan"},
                    signed=True,
                )

    async def _place_tpsl(
        self,
        symbol: str,
        side: str,
        plan_type: str,
        trigger_price: float,
        qty_str: Optional[str] = None,
    ) -> Tuple[bool, Optional[str], str]:
        _, trig_str = self.format_price(symbol, trigger_price)
        if self.pos_mode == "hedge_mode":
            hold_side = "long" if side == "LONG" else "short"
        else:
            hold_side = "buy" if side == "LONG" else "sell"

        payload: Dict[str, Any] = {
            "symbol": symbol,
            "productType": self.product_type(),
            "marginCoin": "USDT",
            "planType": plan_type,  # "pos_loss" | "pos_profit"
            "triggerPrice": trig_str,
            "triggerType": "mark_price",
            "holdSide": hold_side,
        }
        if qty_str and plan_type not in ("pos_loss", "pos_profit"):
            payload["size"] = qty_str
        st, d = await self._request("POST", "/api/v2/mix/order/place-tpsl-order", payload, signed=True)
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            oid = str((d.get("data") or {}).get("orderId") or "")
            return True, oid, ""
        # Фолбэк с передачей size + loss_plan/profit_plan при необходимости
        if qty_str and plan_type in ("pos_loss", "pos_profit"):
            alt_type = "loss_plan" if plan_type == "pos_loss" else "profit_plan"
            payload2 = {
                "symbol": symbol,
                "productType": self.product_type(),
                "marginCoin": "USDT",
                "planType": alt_type,
                "triggerPrice": trig_str,
                "triggerType": "mark_price",
                "holdSide": hold_side,
                "size": qty_str,
            }
            st2, d2 = await self._request("POST", "/api/v2/mix/order/place-tpsl-order", payload2, signed=True)
            if st2 == 200 and isinstance(d2, dict) and str(d2.get("code")) == "00000":
                oid2 = str((d2.get("data") or {}).get("orderId") or "")
                return True, oid2, ""
            return False, None, str(d2)
        return False, None, str(d)

    async def _fetch_order_fill(self, symbol: str, order_id: str) -> Tuple[float, float]:
        if not order_id:
            return 0.0, 0.0
        for wait_s in (0.0, 0.20, 0.45):
            if wait_s > 0:
                await asyncio.sleep(wait_s)
            st, d = await self._request(
                "GET", "/api/v2/mix/order/detail",
                {"symbol": symbol, "productType": self.product_type(), "orderId": order_id},
                signed=True,
            )
            if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
                data = d.get("data") or {}
                px = float(data.get("priceAvg") or 0.0)
                qty = float(data.get("baseVolume") or 0.0)
                if px > 0 and qty > 0:
                    return px, qty
        return 0.0, 0.0

    async def _fetch_position_qty(self, symbol: str, side: str) -> float:
        st, d = await self._request(
            "GET", "/api/v2/mix/position/single-position",
            {"productType": self.product_type(), "symbol": symbol, "marginCoin": "USDT"},
            signed=True,
        )
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            want_hold = "long" if side == "LONG" else "short"
            for row in (d.get("data") or []):
                tot = abs(float(row.get("total") or 0.0))
                if tot <= 0:
                    continue
                hs = str(row.get("holdSide") or "").lower()
                if not hs or hs == want_hold or self.pos_mode == "one_way_mode":
                    return tot
        return 0.0

    async def open_market_with_sl_tp(
        self,
        symbol: str,
        side: str,
        notional_usdt: float,
        req_leverage: int,
        sl_price: float,
        tp_price: float,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """Открывает Cross-позицию на Bitget USDT-FUTURES с защитными биржевыми SL и TP."""
        await self.ensure_specs_loaded()
        if not self.is_tradable(symbol):
            return False, f"{symbol} не торгуется на Bitget USDT-FUTURES", {}
        if not self.account_ready:
            ok_pre, msg_pre = await self.preflight_check()
            if not ok_pre:
                return False, msg_pre, {}

        sp = self._specs[symbol]
        async with self._get_lock(symbol):
            ref_px = await self.fetch_price(symbol)
            if not ref_px or ref_px <= 0:
                return False, f"нет котировки Bitget для {symbol}", {}

            min_not = max(float(sp.get("min_notional", 5.0)), 5.05)
            min_qty = float(sp.get("min_qty", 0.0))
            min_order_notional = max(min_not, min_qty * ref_px)
            max_lev = self.get_max_leverage(symbol, default=20)
            eff_req_lev = max(1, min(int(req_leverage), max_lev))
            eff_notional = max(float(notional_usdt), 0.0)
            if eff_notional < min_order_notional:
                if min_order_notional <= eff_notional * 1.25 and (
                    self.available_balance <= 0 or (min_order_notional / eff_req_lev) <= self.available_balance * 0.95
                ):
                    eff_notional = min_order_notional
                else:
                    return False, f"объём ${eff_notional:.2f} < мин. Bitget ${min_order_notional:.2f}", {}

            raw_qty = eff_notional / ref_px
            qty, qty_str = self.format_qty(symbol, raw_qty)
            if qty < min_qty or qty * ref_px < min_not:
                step_f = float(sp["step"])
                bumped_qty, bumped_str = self.format_qty(symbol, max(qty + step_f * 1.01, min_qty))
                if (
                    bumped_qty >= min_qty
                    and bumped_qty * ref_px >= min_not
                    and bumped_qty * ref_px <= max(eff_notional, min_order_notional) * 1.25
                ):
                    qty, qty_str = bumped_qty, bumped_str
                else:
                    return False, f"qty {qty_str} (${qty*ref_px:.2f}) < minTradeUSDT ${min_order_notional:.2f}", {}

            ok_m, eff_lev, m_err = await self._ensure_cross_and_leverage(symbol, side, req_leverage)
            if not ok_m:
                return False, m_err, {}

            raw_m = str(getattr(config, "LIVE_MARGIN_TYPE", "CROSSED") or "CROSSED").strip().lower()
            bg_margin = "crossed" if "cross" in raw_m else "isolated"
            open_side = "buy" if side == "LONG" else "sell"

            # Гарантируем валидный отступ триггера от цены входа
            adj_sl = min(sl_price, ref_px * 0.994) if side == "LONG" else max(sl_price, ref_px * 1.006)
            adj_tp = max(tp_price, ref_px * 1.006) if side == "LONG" else min(tp_price, ref_px * 0.994)
            _, pre_sl_str = self.format_price(symbol, adj_sl)
            _, pre_tp_str = self.format_price(symbol, adj_tp)

            ord_payload: Dict[str, Any] = {
                "symbol": symbol,
                "productType": self.product_type(),
                "marginMode": bg_margin,
                "marginCoin": "USDT",
                "size": qty_str,
                "side": open_side,
                "orderType": "market",
                "clientOid": f"rh_{symbol}_{int(time.time()*1000)%10000000}",
                "presetStopLossPrice": pre_sl_str,
                "presetStopSurplusPrice": pre_tp_str,
            }
            if self.pos_mode == "hedge_mode":
                ord_payload["tradeSide"] = "open"

            st_o, res_o = await self._request("POST", "/api/v2/mix/order/place-order", ord_payload, signed=True)
            if st_o != 200 or not isinstance(res_o, dict) or str(res_o.get("code")) != "00000":
                # Фолбэк: на некоторых контрактах/демо presetStop* отклонён на market-ордере -> открываем market без preset и ставим SL/TP через place-tpsl-order ниже
                ord_fallback = dict(ord_payload)
                ord_fallback.pop("presetStopLossPrice", None)
                ord_fallback.pop("presetStopSurplusPrice", None)
                ord_fallback["clientOid"] = f"rh_{symbol}_{(int(time.time()*1000)+7)%10000000}"
                st_o2, res_o2 = await self._request("POST", "/api/v2/mix/order/place-order", ord_fallback, signed=True)
                if st_o2 != 200 or not isinstance(res_o2, dict) or str(res_o2.get("code")) != "00000":
                    return False, f"Bitget order rejected ({st_o}/{st_o2}): {res_o} | {res_o2}", {}
                res_o = res_o2

            order_id = str((res_o.get("data") or {}).get("orderId") or "")
            fill_px, exec_qty = await self._fetch_order_fill(symbol, order_id)
            if exec_qty <= 0:
                exec_qty = qty
            if fill_px <= 0:
                fill_px = ref_px

            sl_dist_pct = abs(sl_price - ref_px) / max(ref_px, 1e-9)
            tp_dist_pct = abs(tp_price - ref_px) / max(ref_px, 1e-9)
            real_sl = fill_px * (1.0 - sl_dist_pct) if side == "LONG" else fill_px * (1.0 + sl_dist_pct)
            real_tp = fill_px * (1.0 + tp_dist_pct) if side == "LONG" else fill_px * (1.0 - tp_dist_pct)
            cur_px = (await self.fetch_price(symbol)) or fill_px
            if side == "LONG":
                real_sl = min(real_sl, cur_px * 0.994)
                real_tp = max(real_tp, cur_px * 1.006)
            else:
                real_sl = max(real_sl, cur_px * 1.006)
                real_tp = min(real_tp, cur_px * 0.994)

            # Проверяем, встали ли preset SL/TP на бирже; при отсутствии — доустанавливаем явно
            pending = await self._list_pending_tpsl(symbol)
            has_sl = any(str(p.get("planType") or "") in ("pos_loss", "loss_plan") or float(p.get("stopLossTriggerPrice") or 0) > 0 for p in pending)
            has_tp = any(str(p.get("planType") or "") in ("pos_profit", "profit_plan") or float(p.get("stopSurplusTriggerPrice") or 0) > 0 for p in pending)

            sl_id = None
            tp_id = None
            _, q_exec_str = self.format_qty(symbol, exec_qty)
            if not has_sl:
                ok_sl, sl_id, err_sl = await self._place_tpsl(symbol, side, "pos_loss", real_sl, q_exec_str)
                if not ok_sl:
                    print(f"🚨 [BITGET LIVE SAFETY] SL не встал для {symbol} ({err_sl}) — экстренно закрываем позу!", flush=True)
                    await self._close_market_unlocked(symbol, side, partial_pct=1.0)
                    return False, f"биржевой SL отклонён ({err_sl}) — позиция сразу закрыта", {}
            if not has_tp:
                ok_tp, tp_id, err_tp = await self._place_tpsl(symbol, side, "pos_profit", real_tp, q_exec_str)
                if not ok_tp:
                    print(f"⚠️ [BITGET LIVE] TP не поставился для {symbol}: {err_tp} (SL стоит)", flush=True)

            real_margin = round((exec_qty * fill_px) / max(eff_lev, 1), 4)
            sl_q, _ = self.format_price(symbol, real_sl)
            tp_q, _ = self.format_price(symbol, real_tp)
            print(
                f"⚡ [{self.exchange_name()} OPEN] {side} {symbol} | "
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
                "order_id": order_id,
                "sl_algo_id": sl_id,
                "tp_algo_id": tp_id,
            }

    @staticmethod
    def _extract_plan_prices(plans: List[Dict[str, Any]], hold_side_filter: Optional[str] = None) -> Tuple[float, float]:
        """Извлекает активные триггеры SL и TP из списка отложенных план-ордеров Bitget."""
        sl_px, tp_px = 0.0, 0.0
        want_hs = hold_side_filter.lower() if hold_side_filter else None
        for pl in plans or []:
            hs = str(pl.get("holdSide") or "").lower()
            if want_hs and hs and hs != want_hs:
                continue
            pt = str(pl.get("planType") or "")
            try:
                trig = float(pl.get("triggerPrice") or 0.0)
            except (TypeError, ValueError):
                trig = 0.0
            if pt in ("pos_loss", "loss_plan") and trig > 0 and sl_px <= 0:
                sl_px = trig
            elif pt in ("pos_profit", "profit_plan") and trig > 0 and tp_px <= 0:
                tp_px = trig
            if sl_px <= 0:
                try:
                    sl_alt = float(pl.get("stopLossTriggerPrice") or 0.0)
                    if sl_alt > 0:
                        sl_px = sl_alt
                except (TypeError, ValueError):
                    pass
            if tp_px <= 0:
                try:
                    tp_alt = float(pl.get("stopSurplusTriggerPrice") or 0.0)
                    if tp_alt > 0:
                        tp_px = tp_alt
                except (TypeError, ValueError):
                    pass
        return sl_px, tp_px

    async def update_exchange_sl_tp(
        self,
        symbol: str,
        side: str,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None,
    ) -> bool:
        """Обновляет биржевые ордера SL/TP на Bitget при переносе в БУ+, Lock2, Trail или 7R."""
        if not self.is_live_mode():
            return False
        await self.ensure_specs_loaded()
        if not self.is_tradable(symbol):
            return False

        async with self._get_lock(symbol):
            cur_px = await self.fetch_price(symbol)
            pos_qty = await self._fetch_position_qty(symbol, side)
            _, q_str = self.format_qty(symbol, pos_qty) if pos_qty > 0 else (0.0, "")
            hold_filter = ("long" if side == "LONG" else "short") if self.pos_mode == "hedge_mode" else None
            existing_plans = await self._list_pending_tpsl(symbol)
            prev_sl_px, prev_tp_px = self._extract_plan_prices(existing_plans, hold_side_filter=hold_filter)

            if new_sl is not None and new_sl > 0:
                if cur_px and ((side == "LONG" and new_sl >= cur_px * 0.999) or (side == "SHORT" and new_sl <= cur_px * 1.001)):
                    return False
                await self._cancel_symbol_plans(symbol, ("pos_loss", "loss_plan"), hold_side=hold_filter)
                ok_sl, _, err_sl = await self._place_tpsl(symbol, side, "pos_loss", new_sl, q_str or None)
                if not ok_sl:
                    latest_px = (await self.fetch_price(symbol)) or cur_px or 0.0
                    prev_valid = prev_sl_px > 0 and (
                        latest_px <= 0
                        or (side == "LONG" and prev_sl_px < latest_px * 0.998)
                        or (side == "SHORT" and prev_sl_px > latest_px * 1.002)
                    )
                    fallback_sl = prev_sl_px if prev_valid else (
                        latest_px * (0.994 if side == "LONG" else 1.006) if latest_px > 0 else 0.0
                    )
                    if fallback_sl > 0:
                        await self._place_tpsl(symbol, side, "pos_loss", fallback_sl, q_str or None)
                        print(f"⚠️ [BITGET SL UPDATE] {symbol} SL=${new_sl} отклонён ({err_sl}) — восстановлен защитный SL=${fallback_sl}", flush=True)
                    else:
                        print(f"⚠️ [BITGET SL UPDATE] {symbol} SL=${new_sl}: {err_sl}", flush=True)
                    return False

            if new_tp is not None and new_tp > 0:
                if cur_px and ((side == "LONG" and new_tp <= cur_px * 1.001) or (side == "SHORT" and new_tp >= cur_px * 0.999)):
                    return False
                await self._cancel_symbol_plans(symbol, ("pos_profit", "profit_plan"), hold_side=hold_filter)
                ok_tp, _, _ = await self._place_tpsl(symbol, side, "pos_profit", new_tp, q_str or None)
                if (not ok_tp) and prev_tp_px > 0:
                    latest_px = (await self.fetch_price(symbol)) or cur_px or 0.0
                    if latest_px <= 0 or (side == "LONG" and prev_tp_px > latest_px * 1.001) or (side == "SHORT" and prev_tp_px < latest_px * 0.999):
                        await self._place_tpsl(symbol, side, "pos_profit", prev_tp_px, q_str or None)
        return True

    async def _fetch_last_exit_fill(self, symbol: str, min_ts_ms: int = 0) -> Optional[float]:
        st, d = await self._request(
            "GET", "/api/v2/mix/position/history-position",
            {"productType": self.product_type(), "symbol": symbol, "limit": "5"},
            signed=True,
        )
        if st == 200 and isinstance(d, dict) and str(d.get("code")) == "00000":
            rows = (d.get("data") or {}).get("list") or []
            for r in rows:
                try:
                    ut_raw = r.get("utime") or r.get("uTime") or r.get("ctime") or r.get("cTime") or 0
                    ut_ms = int(float(ut_raw) or 0)
                except (TypeError, ValueError):
                    ut_ms = 0
                if ut_ms > 0 and min_ts_ms > 0 and ut_ms < (min_ts_ms - 5000):
                    continue
                try:
                    px = float(r.get("closeAvgPrice") or 0.0)
                    if px > 0:
                        return px
                except Exception:
                    pass
        return await self.fetch_price(symbol)

    async def _close_market_unlocked(self, symbol: str, side: str, partial_pct: float = 1.0) -> Tuple[bool, Dict[str, Any]]:
        pos_qty = await self._fetch_position_qty(symbol, side)
        if pos_qty <= 0.0:
            hold_filter = ("long" if side == "LONG" else "short") if self.pos_mode == "hedge_mode" else None
            await self._cancel_symbol_plans(symbol, None, hold_side=hold_filter)
            fill_px = await self._fetch_last_exit_fill(symbol)
            return True, {"already_closed": True, "fill_price": fill_px}

        partial_pct = min(max(float(partial_pct), 0.01), 1.0)
        hold_side = "long" if side == "LONG" else "short"
        if partial_pct >= 0.99:
            await self._cancel_symbol_plans(symbol, None, hold_side=hold_side if self.pos_mode == "hedge_mode" else None)
            cp_payload: Dict[str, Any] = {"symbol": symbol, "productType": self.product_type()}
            if self.pos_mode == "hedge_mode":
                cp_payload["holdSide"] = hold_side
            st_c, res_c = await self._request("POST", "/api/v2/mix/order/close-positions", cp_payload, signed=True)
            if st_c == 200 and isinstance(res_c, dict) and str(res_c.get("code")) == "00000":
                await asyncio.sleep(0.25)
                fill_px = (await self._fetch_last_exit_fill(symbol, min_ts_ms=int((time.time() - 180) * 1000))) or (await self.fetch_price(symbol)) or 0.0
                return True, {"already_closed": False, "fill_price": fill_px, "qty": pos_qty}
            print(f"⚠️ [BITGET CLOSE FALLBACK] close-positions {symbol} -> {res_c}, пробуем market place-order", flush=True)

        # Полный фолбэк или частичное закрытие через market place-order
        target_qty = pos_qty if partial_pct >= 0.99 else pos_qty * partial_pct
        q_val, q_str = self.format_qty(symbol, target_qty)
        if q_val <= 0:
            q_val, q_str = self.format_qty(symbol, pos_qty)
        raw_m = str(getattr(config, "LIVE_MARGIN_TYPE", "CROSSED") or "CROSSED").strip().lower()
        bg_margin = "crossed" if "cross" in raw_m else "isolated"
        ord_p: Dict[str, Any] = {
            "symbol": symbol,
            "productType": self.product_type(),
            "marginMode": bg_margin,
            "marginCoin": "USDT",
            "size": q_str,
            "orderType": "market",
        }
        if self.pos_mode == "hedge_mode":
            ord_p["side"] = "buy" if side == "LONG" else "sell"
            ord_p["tradeSide"] = "close"
        else:
            ord_p["side"] = "sell" if side == "LONG" else "buy"
            ord_p["reduceOnly"] = "YES"

        st_o, res_o = await self._request("POST", "/api/v2/mix/order/place-order", ord_p, signed=True)
        if st_o != 200 or not isinstance(res_o, dict) or str(res_o.get("code")) != "00000":
            return False, {"err": str(res_o)}
        oid = str((res_o.get("data") or {}).get("orderId") or "")
        fill_px, exec_q = await self._fetch_order_fill(symbol, oid)
        if fill_px <= 0:
            fill_px = (await self.fetch_price(symbol)) or 0.0
        return True, {"already_closed": False, "fill_price": fill_px, "qty": exec_q or q_val, "order_id": oid}

    async def close_position_market(
        self,
        symbol: str,
        side: str,
        partial_pct: float = 1.0,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Закрывает реальную/демо позицию на Bitget (или фиксирует уже сработавший SL/TP)."""
        await self.ensure_specs_loaded()
        async with self._get_lock(symbol):
            return await self._close_market_unlocked(symbol, side, partial_pct=partial_pct)

    async def reconcile_positions(self, portfolio_obj: Any):
        """Синхронизирует открытые позиции с Bitget: закрывает сработавшие на бирже SL/TP и подхватывает после рестарта."""
        if not self.is_live_mode():
            return
        await self.refresh_account_balance()

        st_p, d_p = await self._request(
            "GET", "/api/v2/mix/position/all-position",
            {"productType": self.product_type(), "marginCoin": "USDT"},
            signed=True,
        )
        if st_p != 200 or not isinstance(d_p, dict) or str(d_p.get("code")) != "00000":
            return

        ex_positions: Dict[str, Dict[str, Any]] = {}
        for row in (d_p.get("data") or []):
            try:
                tot = abs(float(row.get("total") or 0.0))
                if tot > 0 and row.get("symbol"):
                    ex_positions[row["symbol"]] = row
            except (TypeError, ValueError):
                continue

        paper_removed = False
        for sym, pos in list(portfolio_obj.open_positions.items()):
            if not pos.get("live_mode"):
                portfolio_obj.open_positions.pop(sym, None)
                paper_removed = True
                continue
            if sym not in ex_positions:
                min_ts_ms = int(float(pos.get("opened_at", 0) or 0) * 1000)
                fill_px = (await self._fetch_last_exit_fill(sym, min_ts_ms=min_ts_ms)) or float(pos.get("current_price") or pos["entry_price"])
                await self._cancel_symbol_plans(sym)
                sg = 1 if pos.get("side") == "LONG" else -1
                r_now = sg * (fill_px - float(pos["entry_price"])) / max(float(pos.get("risk_dist") or 1e-9), 1e-9)
                if r_now >= 2.5:
                    reason = f"🎯 Биржевой TP ({r_now:+.2f}R)"
                elif pos.get("breakeven_set") or r_now >= 0.0:
                    reason = f"🛡️ Биржевой SL/Lock ({r_now:+.2f}R)"
                else:
                    reason = f"🛑 Биржевой Stop-Loss ({r_now:+.2f}R)"
                portfolio_obj.close_position(sym, fill_px, reason=reason, partial_pct=1.0)

        tp1_r_cfg = float(getattr(config, "SM_TP1_R", 4.0))
        for sym, row in ex_positions.items():
            if sym in portfolio_obj.open_positions:
                continue
            try:
                tot = abs(float(row.get("total") or 0.0))
                ep = float(row.get("openPriceAvg") or 0.0)
                lev = int(float(row.get("leverage") or 20) or 20)
                mg = round(float(row.get("marginSize") or ((tot * ep) / max(lev, 1))), 4)
                hold_raw = str(row.get("holdSide") or "").lower()
                side = "SHORT" if hold_raw == "short" else "LONG"
                cur_px = (await self.fetch_price(sym)) or ep
                sgn = 1 if side == "LONG" else -1

                hold_filter = hold_raw if (self.pos_mode == "hedge_mode" and hold_raw in ("long", "short")) else None
                plans = await self._list_pending_tpsl(sym)
                real_sl_px, real_tp_px = self._extract_plan_prices(plans, hold_side_filter=hold_filter)
                if real_sl_px <= 0:
                    try:
                        real_sl_px = float(row.get("presetStopLossPrice") or row.get("stopLoss") or 0.0)
                    except (TypeError, ValueError):
                        real_sl_px = 0.0
                if real_tp_px <= 0:
                    try:
                        real_tp_px = float(row.get("presetStopSurplusPrice") or row.get("takeProfit") or 0.0)
                    except (TypeError, ValueError):
                        real_tp_px = 0.0

                if real_sl_px > 0:
                    sl_px = real_sl_px
                    be_already = (side == "LONG" and sl_px > ep) or (side == "SHORT" and sl_px < ep)
                    if (not be_already) and abs(ep - sl_px) > 0:
                        risk_dist = abs(ep - sl_px)
                    elif real_tp_px > 0 and abs(real_tp_px - ep) > 0:
                        risk_dist = abs(real_tp_px - ep) / max(tp1_r_cfg, 1.0)
                    else:
                        risk_dist = ep * 0.05
                    lock2_already = bool(be_already and abs(sl_px - ep) >= 0.8 * risk_dist)
                else:
                    sl_pct_fb = 0.06
                    raw_fb_sl = ep * (1.0 - sgn * sl_pct_fb)
                    raw_fb_sl = min(raw_fb_sl, cur_px * 0.992) if side == "LONG" else max(raw_fb_sl, cur_px * 1.008)
                    sl_px, _ = self.format_price(sym, raw_fb_sl)
                    risk_dist = max(abs(ep - sl_px), ep * 0.025)
                    be_already = False
                    lock2_already = False
                    _, q_imp_str = self.format_qty(sym, tot)
                    await self._place_tpsl(sym, side, "pos_loss", sl_px, q_imp_str or None)

                tp_px = real_tp_px if real_tp_px > 0 else config.round_price(ep + sgn * risk_dist * tp1_r_cfg)
                sl_pct_est = risk_dist / max(ep, 1e-9)

                portfolio_obj.open_positions[sym] = {
                    "id": f"{sym}_{int(time.time())}",
                    "symbol": sym,
                    "side": side,
                    "entry_price": ep,
                    "current_price": cur_px,
                    "margin_usdt": mg,
                    "initial_margin_usdt": mg,
                    "notional_value": round(tot * ep, 2),
                    "coins_qty": tot,
                    "leverage": lev,
                    "wick_sl": sl_px,
                    "original_sl": sl_px,
                    "risk_dist": risk_dist,
                    "risk_usd": round(mg * lev * sl_pct_est, 3),
                    "atr_pct": round(sl_pct_est / 2.5, 6),
                    "tp1": tp_px,
                    "tp2": tp_px,
                    "tp3": tp_px,
                    "exit_plan": {
                        "profile": "SMART_MONEY_TG_1H_DON24",
                        "tp1_r": tp1_r_cfg,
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
                    "breakeven_set": be_already,
                    "lock2_set": lock2_already,
                    "highest_price": max(ep, cur_px),
                    "lowest_price": min(ep, cur_px),
                    "unrealized_pnl": float(row.get("unrealizedPL") or 0.0),
                    "pnl_pct": 0.0,
                    "realized_pnl_accum": 0.0,
                    "gross_pnl_accum": 0.0,
                    "fees_accum": 0.0,
                    "weighted_exit_num": 0.0,
                    "weighted_exit_den": 0.0,
                    "partial_notes": [],
                    "groq_reason": "🔄 Восстановлено с Bitget Futures при синхронизации",
                    "opened_at": time.time(),
                    "opened_at_str": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "live_mode": True,
                }
                portfolio_obj.save()
                print(f"🔄 [BITGET SYNC] Импортирована открытая поза {side} {sym} (Qty={tot} @ ${ep}, {lev}x, SL=${sl_px}, TP=${tp_px}, BE={be_already})", flush=True)
            except Exception as e:
                print(f"⚠️ [BITGET SYNC] Ошибка импорта {sym}: {e}", flush=True)

        raw_alloc = float(getattr(config, "LIVE_ALLOCATED_CAPITAL_USDT", 0.0) or 0.0)
        has_live_hist = any(bool(t.get("live_mode")) for t in getattr(portfolio_obj, "trade_history", []))
        live_locked = sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in getattr(portfolio_obj, "open_positions", {}).values() if p.get("live_mode"))
        if not has_live_hist:
            if raw_alloc > 0:
                base_eq = min(raw_alloc, self.wallet_balance) if self.wallet_balance > 0 else raw_alloc
                avail_cap = self.available_balance if self.available_balance > 0 else base_eq
                target_cash = round(max(0.0, min(base_eq - live_locked, avail_cap)), 4)
            else:
                base_eq = self.wallet_balance if self.wallet_balance > 0 else float(getattr(config, "INITIAL_BALANCE", 20.0) or 20.0)
                target_cash = round(max(0.0, self.available_balance if self.available_balance > 0 else (base_eq - live_locked)), 4)
            base_eq_r = round(base_eq, 2)
            target_peak = max(base_eq_r, round(target_cash + live_locked, 2))
            if abs(float(portfolio_obj.cash) - target_cash) > 0.01 or abs(float(portfolio_obj.initial_balance) - base_eq_r) > 0.01 or paper_removed:
                portfolio_obj.initial_balance = base_eq_r
                portfolio_obj.cash = target_cash
                portfolio_obj.peak_equity = target_peak
                portfolio_obj.trade_history = [t for t in portfolio_obj.trade_history if t.get("live_mode")]
                portfolio_obj.symbol_lockouts.clear()
                portfolio_obj.consecutive_losses = 0
                portfolio_obj.daily_losses_count = 0
                portfolio_obj.save()
                print(f"💵 [BITGET SYNC] База Live/Demo портфеля: старт=${base_eq_r:.2f}, кэш=${target_cash:.2f} (Bitget доступно ${self.available_balance:.2f})", flush=True)
        else:
            changed = paper_removed
            if self.available_balance > 0 and float(portfolio_obj.cash) > self.available_balance + 0.05:
                portfolio_obj.cash = round(self.available_balance, 4)
                changed = True
            if changed:
                portfolio_obj.save()

    async def sync_sl_if_live(
        self,
        pos: Optional[Dict[str, Any]],
        symbol: str,
        new_sl: Optional[float] = None,
        new_tp: Optional[float] = None,
    ) -> bool:
        """Обновляет биржевой SL/TP на Bitget, если позиция реально открыта на бирже."""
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
        """Единая точка закрытия позиции: для Live-сделок сначала закрывает на Bitget, затем пишет в журнал."""
        pos = portfolio_obj.open_positions.get(symbol)
        if not pos:
            return False
        fill_px = cur_price
        if pos.get("live_mode") and self.is_live_mode():
            ok_c, c_info = await self.close_position_market(symbol, pos.get("side", "LONG"), partial_pct=partial_pct)
            if not ok_c:
                print(f"⚠️ [BITGET CLOSE FAIL] {symbol}: {c_info} — оставляем позицию до повторного синка!", flush=True)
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
            logs.append(f"2. Контракт {symbol} недоступен на {self.product_type()}")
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


bitget_executor = BitgetFuturesExecutor()
