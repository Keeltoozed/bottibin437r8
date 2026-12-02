"""
Точный 4-месячный непрерывный бэктест Binance Futures (15m OHLCV + реальный 8h funding,
побарная Mark-to-Market эквити и проверка ликвидации, 0 lookahead).
"""
from __future__ import annotations

import asyncio
import datetime
import os
import pickle
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from smart_money_engine import compute_features, side_flags, sl_pct_for

CACHE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_cache_4m_15m.pkl")
BASE_URL = "https://fapi.binance.com"
BAR_SEC = 900
BAR_MS = BAR_SEC * 1000
DAYS_TOTAL = 122
TAKER_FEE = 0.0006      # 0.06% вход и 0.06% выход
ENTRY_SLIP = 0.0003     # 0.03% проскальзывание при входе
STOP_SLIP = 0.0005      # 0.05% проскальзывание при стопе


# ==============================================================================
# PART A: ЗАГРУЗКА 4 МЕСЯЦЕВ (122 ДНЯ) РЕАЛЬНЫХ 15m СВЕЧЕЙ И 8h ФАНДИНГА
# ==============================================================================
class RatePacer:
    def __init__(self, min_interval: float = 0.08):
        self.min_interval = min_interval
        self.lock = asyncio.Lock()
        self.next_ts = 0.0

    async def wait(self):
        async with self.lock:
            now = time.monotonic()
            if self.next_ts > now:
                await asyncio.sleep(self.next_ts - now)
            self.next_ts = time.monotonic() + self.min_interval


async def _fetch_json(session: aiohttp.ClientSession, pacer: RatePacer, path: str, params: dict, retries: int = 5) -> Any:
    url = f"{BASE_URL}{path}"
    for attempt in range(retries):
        await pacer.wait()
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                if resp.status == 200:
                    return await resp.json()
                if resp.status in (418, 429, 500, 502, 503, 504):
                    ra = resp.headers.get("Retry-After")
                    wait_s = float(ra) if ra and ra.isdigit() else min(30.0, 1.5 * (2 ** attempt))
                    if resp.status == 418:
                        raise RuntimeError(f"HTTP 418 IP ban from {url}: {await resp.text()}")
                    await asyncio.sleep(wait_s)
                    continue
                return None
        except asyncio.TimeoutError:
            await asyncio.sleep(1.0 + attempt)
        except aiohttp.ClientError:
            await asyncio.sleep(1.0 + attempt)
    return None


async def fetch_symbol_4m(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    pacer: RatePacer,
    sym: str,
    start_ms: int,
    end_ms: int,
) -> Tuple[str, Optional[np.ndarray], Dict[int, float]]:
    async with sem:
        rows: Dict[int, Tuple[int, float, float, float, float, float, float]] = {}
        cur_start = start_ms
        while cur_start < end_ms:
            data = await _fetch_json(
                session,
                pacer,
                "/fapi/v1/klines",
                {"symbol": sym, "interval": "15m", "startTime": cur_start, "endTime": end_ms, "limit": 1500},
            )
            if not data:
                break
            last_t = cur_start
            for c in data:
                try:
                    t_ms = int(c[0])
                    if t_ms < start_ms or t_ms > end_ms:
                        continue
                    rows[t_ms // 1000] = (
                        t_ms // 1000,
                        float(c[1]),
                        float(c[2]),
                        float(c[3]),
                        float(c[4]),
                        float(c[5]),
                        float(c[7]),
                    )
                    if t_ms > last_t:
                        last_t = t_ms
                except (ValueError, IndexError, TypeError):
                    continue
            if len(data) < 1500 or last_t <= cur_start:
                break
            cur_start = last_t + BAR_MS

        # Реальный 8h funding rate за весь период
        fund_map: Dict[int, float] = {}
        f_start = start_ms
        while f_start < end_ms:
            fdata = await _fetch_json(
                session,
                pacer,
                "/fapi/v1/fundingRate",
                {"symbol": sym, "startTime": f_start, "endTime": end_ms, "limit": 1000},
            )
            if not fdata:
                break
            last_ft = f_start
            for item in fdata:
                try:
                    ft_ms = int(item["fundingTime"])
                    rate = float(item["fundingRate"])
                    bar_ts = int(round(ft_ms / (BAR_SEC * 1000))) * BAR_SEC
                    fund_map[bar_ts] = rate
                    if ft_ms > last_ft:
                        last_ft = ft_ms
                except (KeyError, ValueError, TypeError):
                    continue
            if len(fdata) < 1000 or last_ft <= f_start:
                break
            f_start = last_ft + 1000

        if not rows:
            return sym, None, {}
        ordered = [rows[k] for k in sorted(rows.keys())]
        arr = np.array(ordered, dtype=np.float64)
        return sym, arr, fund_map


async def download_4m_dataset(cache_path: str = CACHE_PATH) -> Dict[str, Any]:
    end_sec = (int(time.time()) // BAR_SEC) * BAR_SEC - BAR_SEC  # последний полностью закрытый 15m бар
    start_sec = end_sec - DAYS_TOTAL * 86400
    start_ms = start_sec * 1000
    end_ms = end_sec * 1000

    pacer = RatePacer(min_interval=0.075)
    sem = asyncio.Semaphore(8)
    print(
        f"📥 Загрузка {DAYS_TOTAL} дней 15m OHLCV + 8h funding с Binance Futures "
        f"({datetime.datetime.utcfromtimestamp(start_sec).strftime('%Y-%m-%d %H:%M')} .. "
        f"{datetime.datetime.utcfromtimestamp(end_sec).strftime('%Y-%m-%d %H:%M')} UTC)...",
        flush=True,
    )
    async with aiohttp.ClientSession() as session:
        t24 = await _fetch_json(session, pacer, "/fapi/v1/ticker/24hr", {})
        if not t24:
            raise RuntimeError("Не удалось получить /fapi/v1/ticker/24hr с Binance")
        ex_info = await _fetch_json(session, pacer, "/fapi/v1/exchangeInfo", {})
        trading_perps = set()
        if ex_info and isinstance(ex_info.get("symbols"), list):
            for s_info in ex_info["symbols"]:
                if (
                    s_info.get("contractType") == "PERPETUAL"
                    and s_info.get("quoteAsset") == "USDT"
                    and s_info.get("status") == "TRADING"
                ):
                    trading_perps.add(s_info["symbol"])

        candidates = []
        for t in t24:
            sym = str(t.get("symbol", ""))
            if not sym.endswith("USDT") or sym == "BTCUSDT":
                continue
            if trading_perps and sym not in trading_perps:
                continue
            if sym in config.EXCLUDED_TICKERS or sym[:-4] in config.STOCK_TICKER_ROOTS:
                continue
            qv = float(t.get("quoteVolume", 0.0) or 0.0)
            candidates.append((qv, sym))
        candidates.sort(reverse=True)
        selected = ["BTCUSDT"] + [sym for _, sym in candidates[:100]]
        print(f"🔎 Отобрано {len(selected)} пар (BTCUSDT + топ-100 ликвидных перпов).", flush=True)

        ohlcv: Dict[str, pd.DataFrame] = {}
        funding: Dict[str, Dict[int, float]] = {}
        done = 0
        tasks = [fetch_symbol_4m(session, sem, pacer, sym, start_ms, end_ms) for sym in selected]
        for coro in asyncio.as_completed(tasks):
            sym, arr, fmap = await coro
            done += 1
            if arr is not None and (sym == "BTCUSDT" or len(arr) >= 6000):
                ohlcv[sym] = pd.DataFrame(
                    {
                        "time_s": arr[:, 0].astype(np.int64),
                        "open": arr[:, 1],
                        "high": arr[:, 2],
                        "low": arr[:, 3],
                        "close": arr[:, 4],
                        "volume": arr[:, 5],
                        "quote_vol": arr[:, 6],
                    }
                )
                funding[sym] = fmap
            if done % 20 == 0 or done == len(selected):
                print(f"  ⏳ Скачано {done}/{len(selected)} монет (валидных >=6000 баров: {len(ohlcv)})", flush=True)

    payload = {
        "meta": {"start_sec": start_sec, "end_sec": end_sec, "days": DAYS_TOTAL, "created_at": time.time()},
        "ohlcv": ohlcv,
        "funding": funding,
    }
    with open(cache_path, "wb") as fp:
        pickle.dump(payload, fp, protocol=pickle.HIGHEST_PROTOCOL)
    print(f"💾 Сохранено в кэш: {cache_path} ({len(ohlcv)} пар)", flush=True)
    return payload


def load_or_download(refresh: bool = False) -> Dict[str, Any]:
    if not refresh and os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, "rb") as fp:
            data = pickle.load(fp)
        print(f"📦 Загружен локальный кэш 4M: {len(data['ohlcv'])} пар ({CACHE_PATH})", flush=True)
        return data
    return asyncio.run(download_4m_dataset(CACHE_PATH))


# ==============================================================================
# PART B: ПРЕДРАСЧЁТ ПРИЗНАКОВ И ПОБАРНАЯ MARK-TO-MARKET СИМУЛЯЦИЯ
# ==============================================================================
def prepare_universe(payload: Dict[str, Any]) -> Dict[str, Any]:
    t0 = time.time()
    ohlcv: Dict[str, pd.DataFrame] = payload["ohlcv"]
    funding_raw: Dict[str, Dict[int, float]] = payload["funding"]
    btc_df = ohlcv["BTCUSDT"]
    btc_ts = btc_df["time_s"].values.astype(np.int64)
    bc = pd.Series(btc_df["close"].values.astype(np.float64))
    btc_tr_s = pd.Series(
        (bc.ewm(span=96, adjust=False).mean() / bc.ewm(span=480, adjust=False).mean() - 1.0).values,
        index=btc_ts,
    )

    coins: Dict[str, Dict[str, Any]] = {}
    all_ts_set = set()
    for sym, df in ohlcv.items():
        if sym == "BTCUSDT":
            continue
        f = compute_features(df, btc_df, bos_n=(20, 32, 48), warm_bars=850)
        ts = f["time_s"].values.astype(np.int64)
        all_ts_set.update(ts.tolist())
        ts_to_idx = {int(t): idx for idx, t in enumerate(ts)}
        coin_d: Dict[str, Any] = {
            "ts": ts,
            "ts_to_idx": ts_to_idx,
            "open": f["open"].values.astype(np.float64),
            "high": f["high"].values.astype(np.float64),
            "low": f["low"].values.astype(np.float64),
            "close": f["close"].values.astype(np.float64),
            "atr_pct": f["atr_pct"].values.astype(np.float64),
            "qv24": f["qv24"].values.astype(np.float64),
            "rvol": f["rvol"].values.astype(np.float64),
            "adx": f["adx"].values.astype(np.float64),
            "clv": f["clv"].values.astype(np.float64),
            "ext21": f["ext21"].values.astype(np.float64),
            "htf_dist": f["htf_dist"].values.astype(np.float64),
            "e21": f["e21"].values.astype(np.float64),
            "e50": f["e50"].values.astype(np.float64),
            "e200": f["e200"].values.astype(np.float64),
            "pdi": f["pdi"].values.astype(np.float64),
            "mdi": f["mdi"].values.astype(np.float64),
            "warm": f["warm"].values == 1,
            "btc_tr": pd.Series(ts).map(btc_tr_s).fillna(0.0).values.astype(np.float64),
            "funding": funding_raw.get(sym, {}),
        }
        for bn in (20, 32, 48):
            bl, sl_, _ = side_flags(f, 1, bn)
            bs, ss_, _ = side_flags(f, -1, bn)
            coin_d[f"bos_l_{bn}"] = bl
            coin_d[f"sc_l_{bn}"] = sl_
            coin_d[f"bos_s_{bn}"] = bs
            coin_d[f"sc_s_{bn}"] = ss_
        coins[sym] = coin_d

    timeline = np.array(sorted(all_ts_set), dtype=np.int64)
    # Отсекаем прогревочные первые 850 баров от старта таймлайна
    warm_start_ts = int(timeline[min(850, len(timeline) - 1)])
    timeline = timeline[timeline >= warm_start_ts]
    # Быстрый индекс сигналов: строим по мере необходимости, но массивы уже в памяти
    print(
        f"⚙️ Предрасчёт признаков завершён за {time.time()-t0:.1f}с: {len(coins)} монет, "
        f"{len(timeline)} торговых 15m баров ({len(timeline)/96:.1f} дн.)",
        flush=True,
    )
    return {"coins": coins, "timeline": timeline, "start_ts": int(timeline[0]), "end_ts": int(timeline[-1])}


def build_signals_by_entry_ts(
    coins: Dict[str, Dict[str, Any]],
    cfg: Dict[str, Any],
) -> Dict[int, List[Tuple[float, str, int, int, float, str]]]:
    """
    Возвращает {entry_ts_s: [(neg_rank, sym, side, i0_idx, atr_pct, setup), ...]} отсортировано по силе.
    Сигнал на закрытом баре i -> вход на следующем баре i+1 (open[i+1]), 0 lookahead.
    """
    by_ts: Dict[int, List[Tuple[float, str, int, int, float, str]]] = {}
    mode = cfg["mode"]  # "v1" or "v5"
    min_atr = cfg["min_atr"]
    max_atr = cfg.get("max_atr", 0.05)
    min_qv24 = cfg.get("min_qv24", 1_000_000.0)
    win_08_24 = cfg.get("window_08_24", True)

    for sym, d in coins.items():
        ts = d["ts"]
        n = len(ts)
        atr = d["atr_pct"]
        base = d["warm"] & (d["qv24"] >= min_qv24) & (atr >= min_atr) & (atr <= max_atr)

        if mode == "v1":
            btc_tr = d["btc_tr"]
            base_v1 = base & (np.abs(d["ext21"]) <= 0.05)
            for s in (1, -1):
                bos = d["bos_l_20"] if s > 0 else d["bos_s_20"]
                sc = d["sc_l_20"] if s > 0 else d["sc_s_20"]
                m = base_v1 & bos & (sc >= cfg["min_score"]) & ((btc_tr > 0) if s > 0 else (btc_tr < 0))
                for i in np.where(m)[0]:
                    if i + 1 >= n:
                        continue
                    if win_08_24 and (((int(ts[i]) + 7200) % 86400) // 3600) < 8:
                        continue
                    ets = int(ts[i + 1])
                    by_ts.setdefault(ets, []).append((-float(sc[i]) - float(atr[i]), sym, s, int(i + 1), float(atr[i]), "SM_V1"))
        else:
            bos_n = cfg["bos_n"]
            b_base = base & (np.abs(d["ext21"]) <= 0.05) & (d["rvol"] >= cfg["bos_min_rvol"]) & (d["adx"] >= cfg["bos_min_adx"])
            htf = d["htf_dist"]
            clv = d["clv"]
            picked = {}
            for s in (1, -1):
                bos = d[f"bos_l_{bos_n}"] if s > 0 else d[f"bos_s_{bos_n}"]
                sc = d[f"sc_l_{bos_n}"] if s > 0 else d[f"sc_s_{bos_n}"]
                m = b_base & bos & (sc >= cfg["min_score"])
                if s > 0:
                    m &= (htf > 0) & (clv >= cfg["bos_min_clv"])
                else:
                    m &= (htf < 0) & (clv <= 1.0 - cfg["bos_min_clv"])
                for i in np.where(m)[0]:
                    if i + 1 >= n:
                        continue
                    if win_08_24 and (((int(ts[i]) + 7200) % 86400) // 3600) < 8:
                        continue
                    ets = int(ts[i + 1])
                    picked[(ets, s)] = True
                    by_ts.setdefault(ets, []).append((-float(d["rvol"][i]), sym, s, int(i + 1), float(atr[i]), f"BOS{bos_n}"))

            if cfg.get("enable_pb", True):
                c, l, h, o = d["close"], d["low"], d["high"], d["open"]
                e21, e50, e200 = d["e21"], d["e50"], d["e200"]
                p_base = base & (d["adx"] >= cfg["pb_min_adx"]) & (d["rvol"] >= cfg["pb_min_rvol"])
                ml = p_base & (e21 > e50) & (e50 > e200) & (htf > 0) & (l <= e21 * 1.003) & (c > e21) & (c > o) & (clv >= cfg["pb_min_clv"]) & (d["pdi"] > d["mdi"])
                ms = p_base & (e21 < e50) & (e50 < e200) & (htf < 0) & (h >= e21 * 0.997) & (c < e21) & (c < o) & (clv <= 1.0 - cfg["pb_min_clv"]) & (d["mdi"] > d["pdi"])
                for s, m in ((1, ml), (-1, ms)):
                    for i in np.where(m)[0]:
                        if i + 1 >= n:
                            continue
                        if win_08_24 and (((int(ts[i]) + 7200) % 86400) // 3600) < 8:
                            continue
                        ets = int(ts[i + 1])
                        if (ets, s) in picked:
                            continue
                        by_ts.setdefault(ets, []).append((-float(d["adx"][i] * 0.08), sym, s, int(i + 1), float(atr[i]), "EMA21_PB"))

    for ets in by_ts:
        by_ts[ets].sort()
    return by_ts


def simulate_4m(prep: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    coins = prep["coins"]
    timeline = prep["timeline"]
    t_start = int(timeline[0])
    t_end = int(timeline[-1])
    total_days = max(1.0, (t_end - t_start) / 86400.0)
    by_ts = build_signals_by_entry_ts(coins, cfg)

    realized_eq = 100.0
    peak_mtm = 100.0
    max_mtm_dd = 0.0
    liquidated = False

    open_pos: List[Dict[str, Any]] = []
    last_sym_ts: Dict[str, int] = {}
    trades: List[Dict[str, Any]] = []
    fees_total = 0.0
    funding_total = 0.0

    max_slots = cfg["max_slots"]
    max_same_side = cfg.get("max_same_side", max_slots)
    max_per_bar = cfg.get("max_per_bar", 99)
    cd_sec = cfg.get("cd_bars", 8) * BAR_SEC
    sl_atr = cfg["sl_atr"]
    sl_min = cfg["sl_min"]
    sl_max = cfg["sl_max"]
    tp_r = cfg["tp_r"]
    be_at_r = cfg.get("be_at_r", 0.0)
    safe_frac = cfg.get("safe_frac", 0.0)
    safe_lock_r = cfg.get("safe_lock_r", 0.25)
    safe_buf = cfg.get("safe_buf", 0.0020)
    ttl_bars = cfg["ttl_hours"] * 4

    # 4 равных месяца по ~30.5 дней
    span = t_end - t_start
    m_bounds = [t_start + int(span * k / 4) for k in range(1, 5)]
    m_idx = 0
    m_eq = [100.0]

    # Недельные срезы эквити
    next_week_ts = t_start + 7 * 86400
    w_eq = [100.0]

    for t_raw in timeline:
        t = int(t_raw)

        # 1) Сопровождение открытых позиций на баре t
        still_open = []
        unrealized = 0.0
        for pos in open_pos:
            sym = pos["sym"]
            c_data = coins[sym]
            idx = c_data["ts_to_idx"].get(t)
            if idx is None:
                unrealized += pos["last_unr"]
                still_open.append(pos)
                continue

            o = float(c_data["open"][idx])
            h = float(c_data["high"][idx])
            l = float(c_data["low"][idx])
            c = float(c_data["close"][idx])
            d = pos["side"]
            notional = pos["notional"]
            entry = pos["entry"]

            # Реальный 8h фандинг
            fr = c_data["funding"].get(t)
            if fr is not None:
                f_cost = d * notional * fr
                realized_eq -= f_cost
                funding_total += f_cost
                pos["fund_cost"] += f_cost

            closed = False
            exit_px = c
            reason = ""

            # Worst-case: стоп проверяется РАНЬШЕ тейка в пределах одного бара
            if d > 0:
                if l <= pos["stop"]:
                    exit_px = min(o, pos["stop"]) * (1.0 - STOP_SLIP)
                    reason = "BE" if pos["be_set"] else "SL"
                    closed = True
                elif h >= pos["tp"]:
                    exit_px = pos["tp"]
                    reason = "TP"
                    closed = True
            else:
                if h >= pos["stop"]:
                    exit_px = max(o, pos["stop"]) * (1.0 + STOP_SLIP)
                    reason = "BE" if pos["be_set"] else "SL"
                    closed = True
                elif l <= pos["tp"]:
                    exit_px = pos["tp"]
                    reason = "TP"
                    closed = True

            if not closed and (pos["bars"] + 1) >= ttl_bars:
                exit_px = c
                reason = "TTL"
                closed = True

            if closed:
                gross = notional * d * (exit_px / entry - 1.0)
                exit_fee = notional * (exit_px / entry) * TAKER_FEE
                fees_total += exit_fee
                realized_eq += gross - exit_fee
                net_pnl = gross - pos["entry_fee"] - exit_fee - pos["fund_cost"]
                trades.append(
                    {
                        "sym": sym,
                        "side": "LONG" if d > 0 else "SHORT",
                        "setup": pos["setup"],
                        "entry_ts": pos["entry_ts"],
                        "exit_ts": t,
                        "pnl": net_pnl,
                        "r": net_pnl / max(pos["risk_usd"], 1e-9),
                        "reason": reason,
                        "sl_pct": pos["sl_pct"],
                    }
                )
            else:
                pos["bars"] += 1
                # Обновление MFE и Shield ТОЛЬКО ДЛЯ СЛЕДУЮЩЕГО БАРА (0 intra-bar lookahead!)
                if d > 0:
                    if h > pos["best"]:
                        pos["best"] = h
                    mfe_r = (pos["best"] - entry) / pos["risk_dist"]
                    trig = (tp_r * safe_frac) if safe_frac > 0 else be_at_r
                    if not pos["be_set"] and trig > 0 and mfe_r >= trig:
                        lock_dist = max(entry * safe_buf, safe_lock_r * pos["risk_dist"]) if safe_frac == 0 else (entry * 0.0012)
                        be_px = entry + lock_dist
                        if be_px > pos["stop"]:
                            pos["stop"] = be_px
                            pos["be_set"] = True
                else:
                    if l < pos["best"]:
                        pos["best"] = l
                    mfe_r = (entry - pos["best"]) / pos["risk_dist"]
                    trig = (tp_r * safe_frac) if safe_frac > 0 else be_at_r
                    if not pos["be_set"] and trig > 0 and mfe_r >= trig:
                        lock_dist = max(entry * safe_buf, safe_lock_r * pos["risk_dist"]) if safe_frac == 0 else (entry * 0.0012)
                        be_px = entry - lock_dist
                        if be_px < pos["stop"]:
                            pos["stop"] = be_px
                            pos["be_set"] = True

                pos_unr = notional * d * (c / entry - 1.0) - notional * TAKER_FEE
                pos["last_unr"] = pos_unr
                unrealized += pos_unr
                still_open.append(pos)

        open_pos = still_open

        # 2) Открытие новых позиций на баре t по сигналам предыдущего закрытого бара
        cands = by_ts.get(t)
        if cands and not liquidated and realized_eq > 10.0 and len(open_pos) < max_slots:
            bar_side_cnt = {1: 0, -1: 0}
            for _, sym, d, i0, atr, setup in cands:
                if len(open_pos) >= max_slots:
                    break
                if bar_side_cnt[d] >= max_per_bar:
                    continue
                if sum(1 for p in open_pos if p["side"] == d) >= max_same_side:
                    continue
                if any(p["sym"] == sym for p in open_pos):
                    continue
                if t - last_sym_ts.get(sym, 0) < cd_sec:
                    continue

                sl_pct = sl_pct_for(atr, sl_atr, sl_min, sl_max)
                if cfg.get("fixed_notional_pct"):
                    notional = realized_eq * cfg["fixed_notional_pct"]
                else:
                    notional = min(cfg["max_notional_pct"] * realized_eq, cfg["risk_pct"] * realized_eq / sl_pct)
                if notional < 5.0:
                    continue

                o_px = float(coins[sym]["open"][i0])
                c_px = float(coins[sym]["close"][i0])
                entry = o_px * (1.0 + d * ENTRY_SLIP)
                risk_dist = entry * sl_pct
                stop = entry * (1.0 - d * sl_pct)
                tp = entry * (1.0 + d * sl_pct * tp_r)
                entry_fee = notional * TAKER_FEE
                realized_eq -= entry_fee
                fees_total += entry_fee
                bar_side_cnt[d] += 1
                last_sym_ts[sym] = t

                pos = {
                    "sym": sym,
                    "side": d,
                    "setup": setup,
                    "entry_ts": t,
                    "entry": entry,
                    "stop": stop,
                    "tp": tp,
                    "best": entry,
                    "risk_dist": risk_dist,
                    "sl_pct": sl_pct,
                    "risk_usd": notional * sl_pct,
                    "notional": notional,
                    "entry_fee": entry_fee,
                    "fund_cost": 0.0,
                    "be_set": False,
                    "bars": 0,
                    "last_unr": 0.0,
                }
                # Внутри первого бара i0 (вход по open[i0], проверка выхода на этом же баре):
                # Проверяем сразу SL / TP на i0 консервативно
                h0 = float(coins[sym]["high"][i0])
                l0 = float(coins[sym]["low"][i0])
                closed0 = False
                exit0 = c_px
                rsn0 = ""
                if d > 0:
                    if l0 <= stop:
                        exit0 = min(o_px, stop) * (1.0 - STOP_SLIP)
                        rsn0 = "SL"
                        closed0 = True
                    elif h0 >= tp:
                        exit0 = tp
                        rsn0 = "TP"
                        closed0 = True
                else:
                    if h0 >= stop:
                        exit0 = max(o_px, stop) * (1.0 + STOP_SLIP)
                        rsn0 = "SL"
                        closed0 = True
                    elif l0 <= tp:
                        exit0 = tp
                        rsn0 = "TP"
                        closed0 = True
                if closed0:
                    gross = notional * d * (exit0 / entry - 1.0)
                    exit_fee = notional * (exit0 / entry) * TAKER_FEE
                    fees_total += exit_fee
                    realized_eq += gross - exit_fee
                    net_pnl = gross - entry_fee - exit_fee
                    trades.append(
                        {
                            "sym": sym,
                            "side": "LONG" if d > 0 else "SHORT",
                            "setup": setup,
                            "entry_ts": t,
                            "exit_ts": t,
                            "pnl": net_pnl,
                            "r": net_pnl / max(pos["risk_usd"], 1e-9),
                            "reason": rsn0,
                            "sl_pct": sl_pct,
                        }
                    )
                else:
                    pos["bars"] = 1
                    if d > 0:
                        pos["best"] = max(entry, h0)
                        mfe_r = (pos["best"] - entry) / risk_dist
                        trig = (tp_r * safe_frac) if safe_frac > 0 else be_at_r
                        if trig > 0 and mfe_r >= trig:
                            lock_dist = max(entry * safe_buf, safe_lock_r * risk_dist) if safe_frac == 0 else (entry * 0.0012)
                            if entry + lock_dist > pos["stop"]:
                                pos["stop"] = entry + lock_dist
                                pos["be_set"] = True
                    else:
                        pos["best"] = min(entry, l0)
                        mfe_r = (entry - pos["best"]) / risk_dist
                        trig = (tp_r * safe_frac) if safe_frac > 0 else be_at_r
                        if trig > 0 and mfe_r >= trig:
                            lock_dist = max(entry * safe_buf, safe_lock_r * risk_dist) if safe_frac == 0 else (entry * 0.0012)
                            if entry - lock_dist < pos["stop"]:
                                pos["stop"] = entry - lock_dist
                                pos["be_set"] = True
                    pos["last_unr"] = notional * d * (c_px / entry - 1.0) - notional * TAKER_FEE
                    unrealized += pos["last_unr"]
                    open_pos.append(pos)

        # 3) Честная Mark-to-Market эквити и Cross-Margin ликвидация на каждом баре
        mtm_eq = realized_eq + unrealized
        tot_notional = sum(p["notional"] for p in open_pos)
        if tot_notional > 0 and mtm_eq <= tot_notional * 0.005:
            liquidated = True
            for p in open_pos:
                realized_eq += p["last_unr"]
            open_pos.clear()
            mtm_eq = realized_eq
        if mtm_eq > peak_mtm:
            peak_mtm = mtm_eq
        dd = (peak_mtm - mtm_eq) / max(peak_mtm, 1e-9) * 100.0
        if dd > max_mtm_dd:
            max_mtm_dd = dd

        while m_idx < 4 and t >= m_bounds[m_idx]:
            m_eq.append(mtm_eq)
            m_idx += 1
        while t >= next_week_ts:
            w_eq.append(mtm_eq)
            next_week_ts += 7 * 86400

    # Закрываем остаток позиций по последней цене
    for p in open_pos:
        d_c = coins[p["sym"]]
        last_c = float(d_c["close"][-1])
        gross = p["notional"] * p["side"] * (last_c / p["entry"] - 1.0)
        exit_fee = p["notional"] * (last_c / p["entry"]) * TAKER_FEE
        fees_total += exit_fee
        realized_eq += gross - exit_fee
        net_pnl = gross - p["entry_fee"] - exit_fee - p["fund_cost"]
        trades.append(
            {
                "sym": p["sym"],
                "side": "LONG" if p["side"] > 0 else "SHORT",
                "setup": p["setup"],
                "entry_ts": p["entry_ts"],
                "exit_ts": t_end,
                "pnl": net_pnl,
                "r": net_pnl / max(p["risk_usd"], 1e-9),
                "reason": "EOD",
                "sl_pct": p["sl_pct"],
            }
        )
    while len(m_eq) < 5:
        m_eq.append(realized_eq)
    if len(w_eq) == 1 or t_end > (t_start + (len(w_eq) - 1) * 7 * 86400):
        w_eq.append(realized_eq)

    m_rets = [(m_eq[k + 1] / max(m_eq[k], 1e-9) - 1.0) * 100.0 for k in range(4)]
    w_rets = [(w_eq[k + 1] / max(w_eq[k], 1e-9) - 1.0) * 100.0 for k in range(len(w_eq) - 1)]
    green_weeks = sum(1 for r in w_rets if r > 0)

    nt = len(trades)
    wins = sum(1 for tr in trades if tr["pnl"] > 0)
    gp = sum(tr["pnl"] for tr in trades if tr["pnl"] > 0)
    gl = abs(sum(tr["pnl"] for tr in trades if tr["pnl"] < 0))
    return {
        "final_eq": realized_eq,
        "roi_pct": (realized_eq / 100.0 - 1.0) * 100.0,
        "trades": nt,
        "t_day": nt / total_days,
        "wr": (wins / nt * 100.0) if nt else 0.0,
        "pf": (gp / gl) if gl > 0 else 9.99,
        "avg_r": float(np.mean([tr["r"] for tr in trades])) if nt else 0.0,
        "mtm_dd": max_mtm_dd,
        "green_w": f"{green_weeks}/{len(w_rets)}",
        "m_rets": m_rets,
        "fees": fees_total,
        "funding": funding_total,
        "liq": liquidated,
        "trade_list": trades,
    }


def print_breakdown(title: str, res: Dict[str, Any]):
    trs = res["trade_list"]
    print(f"\n--- Детали: {title} (сделок: {len(trs)}, итог ${res['final_eq']:.2f}, MaxDD {res['mtm_dd']:.1f}%) ---")
    for lbl, pred in [
        ("LONG", lambda x: x["side"] == "LONG"),
        ("SHORT", lambda x: x["side"] == "SHORT"),
        ("BOS", lambda x: x["setup"].startswith("BOS")),
        ("EMA21_PB", lambda x: x["setup"] == "EMA21_PB"),
    ]:
        sub = [x for x in trs if pred(x)]
        if not sub:
            continue
        wr = sum(1 for x in sub if x["pnl"] > 0) / len(sub) * 100
        tot = sum(x["pnl"] for x in sub)
        avgr = np.mean([x["r"] for x in sub])
        print(f"  {lbl:10s}: {len(sub):4d} сд | WR {wr:4.1f}% | Net ${tot:+7.2f} | avgR {avgr:+.3f}R")
    by_rsn = {}
    for x in trs:
        by_rsn.setdefault(x["reason"], []).append(x["pnl"])
    rsn_str = " | ".join(f"{k}: {len(v)} (${sum(v):+.1f})" for k, v in sorted(by_rsn.items()))
    print(f"  Выходы: {rsn_str}")
    s_tr = sorted(trs, key=lambda x: x["pnl"])
    print("  Худшие 5:", [(x["sym"], x["side"], x["setup"], round(x["pnl"], 2), x["reason"]) for x in s_tr[:5]])
    print("  Лучшие 5:", [(x["sym"], x["side"], x["setup"], round(x["pnl"], 2), x["reason"]) for x in s_tr[-5:][::-1]])


def main():
    refresh = "--refresh" in sys.argv
    payload = load_or_download(refresh=refresh)
    prep = prepare_universe(payload)

    base_v5 = dict(
        mode="v5",
        bos_n=48,
        min_score=5,
        bos_min_rvol=1.8,
        bos_min_adx=20.0,
        bos_min_clv=0.65,
        enable_pb=True,
        pb_min_rvol=1.2,
        pb_min_adx=22.0,
        pb_min_clv=0.65,
        min_atr=0.008,
        sl_atr=2.8,
        sl_min=0.02,
        sl_max=0.055,
        tp_r=3.0,
        be_at_r=1.6,
        safe_lock_r=0.25,
        safe_buf=0.0020,
        ttl_hours=48,
        max_slots=12,
        max_same_side=6,
        max_per_bar=2,
        cd_bars=8,
        risk_pct=0.015,
        max_notional_pct=0.80,
        window_08_24=True,
    )

    def v5(**ov):
        d = dict(base_v5)
        d.update(ov)
        return d

    variants = [
        ("0.OLD_V1_RENDER", dict(
            mode="v1", min_score=3, min_atr=0.008, sl_atr=3.0, sl_min=0.02, sl_max=0.08,
            tp_r=1.0, safe_frac=0.5, ttl_hours=24, max_slots=15, cd_bars=4,
            fixed_notional_pct=0.50, window_08_24=True,
        )),
        ("1.V5_LIVE_NOW", v5()),
        ("2.V5_ATR04_08_24", v5(min_atr=0.004)),
        ("3.V5_ATR04_24H", v5(min_atr=0.004, window_08_24=False)),
        ("4.V5_ATR05_24H", v5(min_atr=0.005, window_08_24=False)),
        ("5.V5_BOS32_ATR05_24H", v5(bos_n=32, bos_min_rvol=1.6, min_atr=0.005, window_08_24=False)),
        ("6.V5_RV15_ATR04_24H", v5(min_score=4, bos_min_rvol=1.5, pb_min_rvol=1.0, pb_min_adx=20.0, min_atr=0.004, window_08_24=False)),
        ("7.V5_ATR04_24H_TP2.5", v5(min_atr=0.004, window_08_24=False, tp_r=2.5, be_at_r=1.5)),
        ("8.V5_ATR04_24H_TP3.5", v5(min_atr=0.004, window_08_24=False, tp_r=3.5, be_at_r=1.8)),
        ("9.V5_ATR04_24H_RISK2.0", v5(min_atr=0.004, window_08_24=False, risk_pct=0.020, max_notional_pct=1.0)),
        ("10.V5_ATR05_08_24_R2.0", v5(min_atr=0.005, window_08_24=True, risk_pct=0.020, max_notional_pct=1.0)),
        ("11.V5_NOLOCK_ATR04_24H", v5(min_atr=0.004, window_08_24=False, be_at_r=0.0)),
    ]

    print(
        f"\n{'STRATEGY':25s} | {'EQ$':>7s} {'ROI%':>7s} | {'N':>4s} {'N/d':>4s} | {'WR%':>5s} {'PF':>4s} {'avgR':>6s} | {'DD%':>5s} {'GrW':>5s} | "
        f"{'M1%':>6s} {'M2%':>6s} {'M3%':>6s} {'M4%':>6s} | {'Fee$':>6s} {'Fund$':>6s}",
        flush=True,
    )
    print("-" * 145, flush=True)

    results = {}
    for name, cfg in variants:
        r = simulate_4m(prep, cfg)
        results[name] = r
        m1, m2, m3, m4 = r["m_rets"]
        liq_tag = "!" if r["liq"] else ""
        print(
            f"{name:25s} | {r['final_eq']:7.2f}{liq_tag} {r['roi_pct']:+6.1f}% | {r['trades']:4d} {r['t_day']:4.1f} | "
            f"{r['wr']:5.1f} {r['pf']:4.2f} {r['avg_r']:+6.3f} | {r['mtm_dd']:5.1f} {r['green_w']:>5s} | "
            f"{m1:+5.1f}% {m2:+5.1f}% {m3:+5.1f}% {m4:+5.1f}% | {r['fees']:6.1f} {r['funding']:+6.1f}",
            flush=True,
        )

    print_breakdown("1.V5_LIVE_NOW", results["1.V5_LIVE_NOW"])
    best_sorted = sorted([(k, v) for k, v in results.items() if k != "0.OLD_V1_RENDER"], key=lambda kv: kv[1]["final_eq"], reverse=True)
    for bname, bres in best_sorted[:2]:
        print_breakdown(bname, bres)

    run_1h_don48_benchmark(payload)


def simulate_1h_don48(
    payload: Dict[str, Any],
    risk_pct: float = 0.015,
    max_notional_pct: float = 0.80,
    fee: float = TAKER_FEE,
    eslip: float = ENTRY_SLIP,
    sslip: float = STOP_SLIP,
    print_weekly: bool = False,
    label: str = "",
) -> Dict[str, Any]:
    """Точный 1H Mark-to-Market бэктест Don48 + EMA20/50/200 + RVOL>=1.5 + CLV>=0.55 + SL=2.5*ATR + TP=4.0R."""
    ohlcv = payload["ohlcv"]
    funding = payload["funding"]
    btc_b = (ohlcv["BTCUSDT"]["time_s"].values // 3600) * 3600
    grid = np.unique(btc_b)
    syms = [s for s in sorted(ohlcv.keys()) if s != "BTCUSDT"]
    G, S = len(grid), len(syms)
    idx_map = {int(t): i for i, t in enumerate(grid)}

    O = np.full((G, S), np.nan)
    H = np.full((G, S), np.nan)
    L = np.full((G, S), np.nan)
    C = np.full((G, S), np.nan)
    QV = np.full((G, S), np.nan)
    FR = np.zeros((G, S))

    for j, s in enumerate(syms):
        df = ohlcv[s]
        bk = (df["time_s"].values // 3600) * 3600
        tmp = pd.DataFrame({
            "bk": bk, "o": df["open"].values, "h": df["high"].values,
            "l": df["low"].values, "c": df["close"].values, "qv": df["quote_vol"].values,
        })
        g = tmp.groupby("bk", sort=True).agg(o=("o", "first"), h=("h", "max"), l=("l", "min"), c=("c", "last"), qv=("qv", "sum"))
        for k_ts, row in g.iterrows():
            gi = idx_map.get(int(k_ts))
            if gi is not None:
                O[gi, j] = row["o"]
                H[gi, j] = row["h"]
                L[gi, j] = row["l"]
                C[gi, j] = row["c"]
                QV[gi, j] = row["qv"]
        for fts, rate in funding.get(s, {}).items():
            gi = idx_map.get((int(fts) // 3600) * 3600)
            if gi is not None:
                FR[gi, j] += rate

    C_df, H_df, L_df, QV_df = pd.DataFrame(C), pd.DataFrame(H), pd.DataFrame(L), pd.DataFrame(QV)
    prev_c = C_df.shift(1)
    tr = np.maximum(H_df - L_df, np.maximum((H_df - prev_c).abs(), (L_df - prev_c).abs()))
    atr_pct = tr.ewm(alpha=1 / 14, adjust=False).mean().values / C
    e20 = C_df.ewm(span=20, adjust=False).mean().values
    e50 = C_df.ewm(span=50, adjust=False).mean().values
    e200 = C_df.ewm(span=200, adjust=False).mean().values
    rvol = (QV_df / QV_df.rolling(20).mean().shift(1)).values
    qv24 = QV_df.rolling(24).sum().values
    clv = (C - L) / np.where(H - L == 0, 1e-12, H - L)
    dh = H_df.rolling(48).max().shift(1).values
    dl = L_df.rolling(48).min().shift(1).values

    base = np.isfinite(C) & (qv24 >= 2e6) & (rvol >= 1.5)
    ml = base & (C > dh) & (clv >= 0.55) & (C > e50) & (e20 > e50) & (C > e200)
    ms = base & (C < dl) & (clv <= 0.45) & (C < e50) & (e20 < e50) & (C < e200)
    sig_side = np.where(ml, 1, np.where(ms, -1, 0))
    sig_rank = np.nan_to_num(rvol, nan=0.0)

    warm = 210
    realized_eq = 100.0
    peak_mtm = 100.0
    max_dd = 0.0
    open_pos: List[Dict[str, Any]] = []
    last_b = np.full(S, -99999)
    trades = []
    fees = 0.0
    fund = 0.0
    m_bounds = [warm + int((G - warm) * k / 4) for k in range(1, 5)]
    m_eq = [100.0]
    mi = 0
    w_eq = [(grid[warm], 100.0)]
    next_w = warm + 168

    for i in range(warm, G):
        still = []
        unr = 0.0
        for p in open_pos:
            j, dd_s, entry, notl = p["j"], p["d"], p["entry"], p["notl"]
            o, h, l, c = O[i, j], H[i, j], L[i, j], C[i, j]
            if not np.isfinite(c):
                unr += p["lu"]
                still.append(p)
                continue
            fr = FR[i, j]
            if fr != 0:
                fc = dd_s * notl * fr
                realized_eq -= fc
                fund += fc
                p["fc"] += fc
            closed, ex, rsn = False, c, ""
            if dd_s > 0:
                if l <= p["stop"]:
                    ex, rsn, closed = min(o, p["stop"]) * (1 - sslip), "SL", True
                elif h >= p["tp"]:
                    ex, rsn, closed = p["tp"], "TP", True
            else:
                if h >= p["stop"]:
                    ex, rsn, closed = max(o, p["stop"]) * (1 + sslip), "SL", True
                elif l <= p["tp"]:
                    ex, rsn, closed = p["tp"], "TP", True
            if closed:
                gross = notl * dd_s * (ex / entry - 1.0)
                ef = notl * (ex / entry) * fee
                fees += ef
                realized_eq += gross - ef
                net = gross - p["ef0"] - ef - p["fc"]
                trades.append((net, net / p["ru"], rsn, dd_s, syms[j], p["bars"], p["slp"]))
            else:
                p["bars"] += 1
                pu = notl * dd_s * (c / entry - 1.0) - notl * fee
                p["lu"] = pu
                unr += pu
                still.append(p)
        open_pos = still

        if realized_eq > 10.0 and len(open_pos) < 10:
            ss = sig_side[i - 1]
            c_idx = np.where(ss != 0)[0]
            if len(c_idx):
                order = c_idx[np.argsort(-sig_rank[i - 1, c_idx])]
                bcnt = {1: 0, -1: 0}
                osyms = {p["j"] for p in open_pos}
                for j in order:
                    if len(open_pos) >= 10:
                        break
                    dd_s = int(ss[j])
                    if bcnt[dd_s] >= 2 or sum(1 for p in open_pos if p["d"] == dd_s) >= 6:
                        continue
                    if j in osyms or i - last_b[j] < 4:
                        continue
                    o0, h0, l0, c0 = O[i, j], H[i, j], L[i, j], C[i, j]
                    ap = atr_pct[i - 1, j]
                    if not (np.isfinite(o0) and np.isfinite(c0) and np.isfinite(ap) and o0 > 0):
                        continue
                    slp = float(min(0.10, max(0.025, 2.5 * ap)))
                    notl = min(max_notional_pct * realized_eq, risk_pct * realized_eq / slp)
                    if notl < 5.0:
                        continue
                    entry = o0 * (1 + dd_s * eslip)
                    stop = entry * (1 - dd_s * slp)
                    tp = entry * (1 + dd_s * slp * 4.0)
                    ef0 = notl * fee
                    realized_eq -= ef0
                    fees += ef0
                    bcnt[dd_s] += 1
                    last_b[j] = i
                    osyms.add(j)
                    closed0, ex0, rsn0 = False, c0, ""
                    if dd_s > 0:
                        if l0 <= stop:
                            ex0, rsn0, closed0 = min(o0, stop) * (1 - sslip), "SL", True
                        elif h0 >= tp:
                            ex0, rsn0, closed0 = tp, "TP", True
                    else:
                        if h0 >= stop:
                            ex0, rsn0, closed0 = max(o0, stop) * (1 + sslip), "SL", True
                        elif l0 <= tp:
                            ex0, rsn0, closed0 = tp, "TP", True
                    if closed0:
                        gross = notl * dd_s * (ex0 / entry - 1.0)
                        ef = notl * (ex0 / entry) * fee
                        fees += ef
                        realized_eq += gross - ef
                        net = gross - ef0 - ef
                        trades.append((net, net / (notl * slp), rsn0, dd_s, syms[j], 1, slp))
                    else:
                        pu = notl * dd_s * (c0 / entry - 1.0) - notl * fee
                        unr += pu
                        open_pos.append(dict(j=j, d=dd_s, entry=entry, stop=stop, tp=tp, ru=notl * slp, notl=notl, ef0=ef0, fc=0.0, bars=1, lu=pu, slp=slp))

        mtm = realized_eq + unr
        peak_mtm = max(peak_mtm, mtm)
        max_dd = max(max_dd, (peak_mtm - mtm) / max(peak_mtm, 1e-9) * 100.0)
        while mi < 4 and i >= m_bounds[mi]:
            m_eq.append(mtm)
            mi += 1
        while i >= next_w:
            w_eq.append((grid[i], mtm))
            next_w += 168

    for p in open_pos:
        c = C[G - 1, p["j"]]
        if np.isfinite(c):
            gross = p["notl"] * p["d"] * (c / p["entry"] - 1)
            ef = p["notl"] * (c / p["entry"]) * fee
            fees += ef
            realized_eq += gross - ef
            net = gross - p["ef0"] - ef - p["fc"]
            trades.append((net, net / p["ru"], "EOD", p["d"], syms[p["j"]], p["bars"], p["slp"]))
    while len(m_eq) < 5:
        m_eq.append(realized_eq)

    m_rets = [(m_eq[k + 1] / max(m_eq[k], 1e-9) - 1) * 100 for k in range(4)]
    w_rets = [(w_eq[k + 1][1] / max(w_eq[k][1], 1e-9) - 1) * 100 for k in range(len(w_eq) - 1)]
    gw = sum(1 for r in w_rets if r > 0)
    nt = len(trades)
    days = max(1.0, (grid[-1] - grid[warm]) / 86400.0)
    wr = sum(1 for x in trades if x[0] > 0) / nt * 100 if nt else 0.0
    gp = sum(x[0] for x in trades if x[0] > 0)
    gl = abs(sum(x[0] for x in trades if x[0] < 0))
    pf = gp / gl if gl > 0 else 9.99
    avgr = float(np.mean([x[1] for x in trades])) if nt else 0.0

    m_str = " ".join(f"{x:+5.1f}%" for x in m_rets)
    print(
        f"{label:28s} | {realized_eq:7.2f} {realized_eq-100:+6.1f}% | {nt:4d} {nt/days:4.1f} | "
        f"{wr:5.1f} {pf:4.2f} {avgr:+6.3f} | {max_dd:5.1f} {gw:2d}/{len(w_rets):2d} | {m_str} | {fees:6.1f} {fund:+6.1f}",
        flush=True,
    )
    if print_weekly:
        for side_lbl, side_v in [("LONG", 1), ("SHORT", -1)]:
            sub = [x for x in trades if x[3] == side_v]
            swr = sum(1 for x in sub if x[0] > 0) / len(sub) * 100 if sub else 0
            print(f"    {side_lbl:5s}: {len(sub):3d} сд | WR {swr:4.1f}% | Net ${sum(x[0] for x in sub):+7.2f} | avgR {np.mean([x[1] for x in sub]):+.3f}R | avgHold {np.mean([x[5] for x in sub]):.1f}ч")
        print("    Понедельная кривая эквити:")
        for k in range(len(w_eq) - 1):
            d_s = datetime.datetime.utcfromtimestamp(int(w_eq[k + 1][0])).strftime("%Y-%m-%d")
            wret = (w_eq[k + 1][1] / w_eq[k][1] - 1) * 100
            print(f"      W{k+1:2d} ({d_s}): ${w_eq[k+1][1]:6.2f} ({wret:+5.1f}%)")
    return {"final_eq": realized_eq, "mtm_dd": max_dd, "trades": nt, "wr": wr, "pf": pf, "avg_r": avgr}


def run_1h_don48_benchmark(payload: Dict[str, Any]):
    print("\n=== СРАВНЕНИЕ С 1H DON48 + EMA20/50/200 + TP4.0R (НА ТЕХ ЖЕ 4 МЕСЯЦАХ) ===")
    print(f"{'1H VARIANT':28s} | {'EQ$':>7s} {'ROI%':>7s} | {'N':>4s} {'N/d':>4s} | {'WR%':>5s} {'PF':>4s} {'avgR':>6s} | {'DD%':>5s} {'GrW':>5s} | {'M1..M4':>29s} | {'Fee$':>6s} {'Fund$':>6s}")
    print("-" * 145)
    simulate_1h_don48(payload, risk_pct=0.015, max_notional_pct=0.80, print_weekly=True, label="1H_DON48_TP4R_R1.5%")
    simulate_1h_don48(payload, risk_pct=0.020, max_notional_pct=1.00, print_weekly=False, label="1H_DON48_TP4R_R2.0%")
    simulate_1h_don48(payload, risk_pct=0.015, max_notional_pct=0.80, fee=0.0010, eslip=0.0005, sslip=0.0015, label="1H_DON48_HARSH_FEES_2X")


if __name__ == "__main__":
    main()
