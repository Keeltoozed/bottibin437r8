"""
SMART MONEY 15m — живой цикл (бумага по умолчанию). Использует тот же smart_money_engine, что и бэктест.
Правило (лучшее из бэктеста, но около нуля — это ФОРВАРД-ТЕСТ, не обещание прибыли):
  BOS(20) + оценка x/7 >= SM_MIN_SCORE, направление по тренду BTC (EMA96/EMA480 на 15m),
  ATR 0.8%..5%, ликвидность 24h >= $3M, окно 08:00-24:00 Киев, SL = 3*ATR (2.5%..6%), TP1 = 1.6R (100% позиции), TTL 24ч.
Маржа 4% депозита, плечо SM_LEVERAGE, максимум SM_MAX_SLOTS позиций, пауза при просадке SM_MAX_DD_STOP.
Каждый сигнал пишется в SM_LOG_FILE вместе с funding/OI/CVD — так бот сам копит данные для следующей проверки.
"""
from __future__ import annotations
import asyncio, csv, os, time
from typing import Any, Dict, List, Optional
import numpy as np
import pandas as pd
import config
from binance_client import binance_client
from tracker import portfolio
from smart_money_engine import compute_features, side_flags, sl_pct_for

BAR = 900
LOG_FIELDS = ["ts", "symbol", "side", "score", "atr_pct", "rsi", "adx", "rvol", "alpha4", "btc_tr", "close", "entry", "sl_pct",
              "tp1", "taker_delta4", "funding", "open_interest", "opened", "skip_reason"]


def _df_from_klines(raw: List[Any]) -> Optional[pd.DataFrame]:
    rows = []
    now_ms = int(time.time() * 1000)
    for c in raw or []:
        try:
            # Время закрытия считаем сами: у Bybit/других зеркал c[6] = время ОТКРЫТИЯ, и формирующаяся свеча считалась закрытой.
            close_ms = int(c[0]) + BAR * 1000 - 1
            if close_ms >= now_ms:      # формирующаяся свеча — пропускаем, только закрытые
                continue
            tbq = float(c[10]) if len(c) > 10 else np.nan
            rows.append([int(c[0]) // 1000, float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]), float(c[7]), tbq])
        except (ValueError, IndexError, TypeError):
            continue
    if len(rows) < 900:
        print(f"⚠️ [SM] мало свечей: {len(rows)} < 900 (зеркало {binance_client.active_mirror_name}) — данных недостаточно для EMA480/признаков", flush=True)
        return None
    return pd.DataFrame(rows, columns=["time_s", "open", "high", "low", "close", "volume", "quote_vol", "tbq"])


class SmartMoneyLive:
    def __init__(self):
        self.is_running = False
        self.last_bar = 0
        self.last_signal_bar: Dict[str, int] = {}
        self.paused_dd = False
        self.stats = {"scans": 0, "signals": 0, "opened": 0, "errors": 0}
        self._sem = asyncio.Semaphore(6)

    # ------------------------------------------------------------ данные
    async def _klines(self, sym: str) -> Optional[pd.DataFrame]:
        async with self._sem:
            try:
                raw = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": "15m", "limit": 1000})
            except Exception:
                return None
        return _df_from_klines(raw) if raw else None

    async def _extra(self, sym: str) -> Dict[str, float]:
        """funding и OI — только для лога/накопления данных (в решении не участвуют)."""
        out = {"funding": np.nan, "open_interest": np.nan}
        if binance_client.active_mirror_name != "fapi":
            return out
        try:
            s = await binance_client.get_session()
            base = config.BINANCE_FUTURES_PUBLIC_URL
            async with s.get(f"{base}/fapi/v1/premiumIndex", params={"symbol": sym}) as r:
                if r.status == 200:
                    out["funding"] = float((await r.json()).get("lastFundingRate", "nan"))
            async with s.get(f"{base}/fapi/v1/openInterest", params={"symbol": sym}) as r:
                if r.status == 200:
                    out["open_interest"] = float((await r.json()).get("openInterest", "nan"))
        except Exception:
            pass
        return out

    # ------------------------------------------------------------ правило сигнала
    @staticmethod
    def evaluate(f: pd.DataFrame, btc_tr: float) -> List[Dict[str, Any]]:
        """Сигналы на ПОСЛЕДНЕЙ закрытой свече. Та же логика, что в sm_backtest.gen_signals."""
        out = []
        i = len(f) - 1
        if f["warm"].values[i] != 1:
            return out
        if f["qv24"].values[i] < config.SM_MIN_QV24:
            return out
        atr = f["atr_pct"].values[i]
        if not (config.SM_MIN_ATR <= atr <= config.SM_MAX_ATR):
            return out
        if abs(f["ext21"].values[i]) > 0.05:
            return out
        for side in (1, -1):
            if side > 0 and not btc_tr > config.SM_REGIME_DEAD:
                continue
            if side < 0 and not btc_tr < -config.SM_REGIME_DEAD:
                continue
            bos, score, parts = side_flags(f, side, 20)
            if bos[i] and score[i] >= config.SM_MIN_SCORE:
                out.append(dict(side=side, score=int(score[i]), atr=float(atr)))
        return out

    # ------------------------------------------------------------ лог
    @staticmethod
    def _log(row: Dict[str, Any]):
        try:
            new = not os.path.exists(config.SM_LOG_FILE)
            with open(config.SM_LOG_FILE, "a", newline="", encoding="utf-8") as fp:
                w = csv.DictWriter(fp, fieldnames=LOG_FIELDS)
                if new:
                    w.writeheader()
                w.writerow({k: row.get(k, "") for k in LOG_FIELDS})
        except Exception as e:
            print(f"⚠️ [SM] не удалось записать лог: {e}", flush=True)

    # ------------------------------------------------------------ один проход по закрытию 15m бара
    async def scan_once(self):
        self.stats["scans"] += 1
        if not config.in_trade_window():
            print("🕗 [SM] вне окна 08:00-24:00 (новые входы не открываем)", flush=True)
            return
        summary = portfolio.get_portfolio_summary()
        eq = summary["equity"]
        peak = max(getattr(portfolio, "peak_equity", eq), eq)
        self.paused_dd = peak > 0 and (peak - eq) / peak >= config.SM_MAX_DD_STOP
        if self.paused_dd:
            print(f"🛑 [SM] пауза входов: просадка {(peak-eq)/peak*100:.1f}% >= {config.SM_MAX_DD_STOP*100:.0f}%", flush=True)
            return

        btc = await self._klines("BTCUSDT")
        if btc is None:
            print("⚠️ [SM] нет свечей BTC — пропуск прохода", flush=True)
            return
        bc = pd.Series(btc["close"].values)
        btc_tr = float(bc.ewm(span=96, adjust=False).mean().values[-1] / bc.ewm(span=480, adjust=False).mean().values[-1] - 1)
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=config.SM_UNIVERSE)
        syms = [t["symbol"] for t in tickers if t["symbol"].endswith("USDT") and t["symbol"] not in config.EXCLUDED_TICKERS
                and t["symbol"][:-4] not in config.STOCK_TICKER_ROOTS and t["symbol"] != "BTCUSDT"]
        dfs = await asyncio.gather(*[self._klines(s) for s in syms])

        cands = []
        bar_t = int(btc["time_s"].values[-1])
        for s, df in zip(syms, dfs):
            if df is None or int(df["time_s"].values[-1]) != bar_t:
                continue
            try:
                f = compute_features(df[["time_s", "open", "high", "low", "close", "volume", "quote_vol"]], btc)
                for sg in self.evaluate(f, btc_tr):
                    qv = df["quote_vol"].values; tb = df["tbq"].values
                    dl = float(np.nanmean((2 * tb[-4:] - qv[-4:]) / np.where(qv[-4:] == 0, np.nan, qv[-4:])))
                    cands.append(dict(sym=s, f=f, close=float(df["close"].values[-1]), taker_delta4=dl, **sg))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] {s}: {type(e).__name__}: {e}", flush=True)

        # Чтобы в HEARTBEAT/дашборде не было "Радар: 0 пар" (эти счётчики раньше обновлял только отключённый старый сканер)
        portfolio.last_universe_count = len(syms)
        portfolio.funnel_stats["universe"] = portfolio.funnel_stats.get("universe", 0) + 1
        cands.sort(key=lambda c: (c["score"], c["atr"]), reverse=True)
        print(f"🧭 [SM] BTC режим {btc_tr*100:+.2f}% ({'LONG' if btc_tr>0 else 'SHORT'}), монет {len(syms)}, кандидатов {len(cands)}", flush=True)
        for c in cands:
            await self._try_open(c, btc_tr)

    async def _try_open(self, c: Dict[str, Any], btc_tr: float):
        sym, side_i = c["sym"], c["side"]
        side = "LONG" if side_i > 0 else "SHORT"
        f = c["f"]; i = len(f) - 1
        self.stats["signals"] += 1
        row = dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), symbol=sym, side=side, score=c["score"], atr_pct=round(c["atr"], 5),
                   rsi=round(float(f["rsi"].values[i]), 1), adx=round(float(f["adx"].values[i]), 1), rvol=round(float(f["rvol"].values[i]), 2),
                   alpha4=round(float(f["alpha4"].values[i]), 5), btc_tr=round(btc_tr, 5), close=c["close"], taker_delta4=round(c["taker_delta4"], 4))
        row.update(await self._extra(sym))
        skip = None
        bar = int(f["time_s"].values[i])
        if sym in portfolio.open_positions:
            skip = "уже открыта"
        elif bar - self.last_signal_bar.get(sym, 0) < 4 * BAR:
            skip = "кулдаун 1ч"
        elif len(portfolio.open_positions) >= config.SM_MAX_SLOTS:
            skip = "слоты заняты"
        price = None
        if not skip:
            price = await binance_client.fetch_price(sym)
            if not price or abs(price / c["close"] - 1) > config.SM_MAX_DRIFT:
                skip = "цена ушла от сигнала"
        if not skip:
            sl_pct = sl_pct_for(c["atr"], config.SM_SL_ATR, config.SM_SL_MIN, config.SM_SL_MAX)
            r1 = config.SM_TP1_R
            sgn = 1 if side == "LONG" else -1
            sl = config.round_price(price * (1 - sgn * sl_pct))
            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
            tp2 = config.round_price(price * (1 + sgn * sl_pct * r1 * 1.6))
            tp3 = config.round_price(price * (1 + sgn * sl_pct * r1 * 2.6))
            ref_eq = max(10.0, portfolio.cash + sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in portfolio.open_positions.values()))
            margin = round(min(ref_eq * config.SM_MARGIN_PCT, portfolio.cash * 0.5), 2)
            if margin < config.MIN_MARGIN_USDT:
                skip = "маржа слишком мала"
            else:
                plan = {"profile": "SMART_MONEY_TG_SM15", "tp1_r": r1, "tp1_share": 1.0, "tp1_lock_r": 0.0,
                        "tp2_r": r1 * 1.6, "tp2_share": 0.0, "tp2_lock_r": 0.0, "tp3_r": r1 * 2.6, "tp3_share": 0.0, "tp3_lock_r": 0.0,
                        "trail_r": r1 * 2.6, "early_be_r": 99.0}
                ok = portfolio.open_position(
                    symbol=sym, side=side, entry_price=price, size_usdt=margin, wick_sl=sl, tp1=tp1, tp2=tp2, tp3=tp3,
                    groq_reason=f"SM15 score {c['score']}/7 | BTC {btc_tr*100:+.2f}% | ATR {c['atr']*100:.2f}%",
                    leverage=config.SM_LEVERAGE, atr_pct=c["atr"],
                    risk_usd=round(margin * config.SM_LEVERAGE * sl_pct, 3), exit_plan=plan)
                if ok:
                    self.last_signal_bar[sym] = bar
                    self.stats["opened"] += 1
                    row.update(entry=price, sl_pct=round(sl_pct, 5), tp1=tp1)
                    print(f"🟢 [SM OPEN] {side} {sym} score {c['score']}/7 @ {config.round_price(price)} | маржа ${margin:.2f} x{config.SM_LEVERAGE} | "
                          f"SL {sl} ({sl_pct*100:.2f}%) | TP1 {tp1} ({r1}R)", flush=True)
                else:
                    skip = "tracker отклонил"
        row.update(opened=int(skip is None), skip_reason=skip or "")
        self._log(row)

    # ------------------------------------------------------------ главный цикл
    async def run_loop(self):
        if not config.SM_ENGINE_ENABLED:
            print("ℹ️ [SM] движок выключен (SM_ENGINE_ENABLED=false)", flush=True)
            return
        if not config.PAPER_TRADING and not config.SM_ALLOW_LIVE:
            print("🛑 [SM] PAPER_TRADING=false и SM_ALLOW_LIVE не включён — движок НЕ запущен (стратегия не доказана).", flush=True)
            return
        self.is_running = True
        print(f"🧠 [SM] Smart Money 15m запущен | маржа {config.SM_MARGIN_PCT*100:.1f}% x{config.SM_LEVERAGE} | слотов {config.SM_MAX_SLOTS} | "
              f"{'PAPER' if config.PAPER_TRADING else 'LIVE!'}", flush=True)
        while self.is_running:
            try:
                now = time.time()
                cur_bar = int(now // BAR) * BAR
                nxt = cur_bar + BAR + 6                      # через 6 с после закрытия 15m свечи
                if self.last_bar != cur_bar and now >= cur_bar + 6:
                    self.last_bar = cur_bar
                    await self.scan_once()
                await asyncio.sleep(max(2.0, min(30.0, nxt - time.time())))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] ошибка цикла: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(10)


sm_live = SmartMoneyLive()
