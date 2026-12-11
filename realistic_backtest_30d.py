"""
realistic_backtest_30d.py
=========================
Честный 30-дневный Walk-Forward бэктест актуального бота:
  Smart Money 1H Dual-ML v7 (sm_live.py + sm_ml_v7.py + sm_exit_ml_v7.py + exit_manager.py + tracker.py + bitget_executor.py)

Реалистичные условия:
  - Реальный юниверс Bitget USDT-FUTURES (топ-240 крипто-перпов с 24h объёмом >= $300K, исключая TradFi/акции/стейблы).
  - Реальные спецификации контрактов Bitget LIVE (maxLever, minTradeUSDT >= $5.05, minTradeNum, шаг лота, тик цены, takerFee).
  - Реальные 1H OHLCV свечи Bitget + реальный исторический 8h/4h фандинг Bitget.
  - Zero Lookahead: сигнал строго по закрытой свече [t], вход по Open следующей свечи [t+1] + проскальзывание 0.03%.
  - На каждой свече SL проверяется СТРОГО РАНЬШЕ TP (консервативный стандарт); проскальзывание стопа 0.05%.
  - Консервативная проверка Cross-Margin ликвидации (MMR 0.5%).
  - Чёткое разделение: In-Sample (до 2026-12-03 21:00 UTC, дата обучения Exit-ML) vs Pure Out-of-Sample (после 2026-12-03 21:00 UTC).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime
import os
import pickle
import sys
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
import numpy as np
import pandas as pd
import xgboost as xgb

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from bitget_executor import bitget_executor
from smart_money_engine import sl_pct_for
from sm_exit_ml_v7 import build_exit_feature_vec, sm_exit_ml_v7
from sm_ml_v7 import build_feature_vec_at, compute_coin_ml_arrays, prepare_btc_arrays, sm_ml_v7
from tracker import compute_anti_chop_state, compute_smart_ml_risk, resolve_pnl_timezone

CACHE_PATH = "/tmp/data_cache_30d_bitget_1h.pkl"
BITGET_BASE = "https://api.bitget.com"
BAR_SEC = 3600
BAR_MS = BAR_SEC * 1000
TARGET_CANDLES = 1000       # ~41.6 дней (30 дней теста + >= 280 баров прогрева)
BACKTEST_DAYS = 30
EXIT_ML_TRAIN_CUTOFF_TS = int(
    datetime.datetime(2026, 12, 3, 21, 0, tzinfo=datetime.timezone.utc).timestamp()
)
ENTRY_ML_TRAIN_CUTOFF_TS = int(
    datetime.datetime(2026, 12, 2, 16, 0, tzinfo=datetime.timezone.utc).timestamp()
)

DEFAULT_TAKER_FEE = 0.0006
STOP_SLIP = 0.0005
EXIT_MKT_SLIP = 0.0003
MMR_PCT = float(getattr(config, "PAPER_MMR_PCT", 0.005))


# ==============================================================================
# PART 1: ЗАГРУЗКА ДАННЫХ BITGET USDT-FUTURES (1H СВЕЧИ + FUNDING + SPECS)
# ==============================================================================
class RatePacer:
    def __init__(self, min_interval: float = 0.065):
        self.min_interval = min_interval
        self.lock = asyncio.Lock()
        self.next_ts = 0.0

    async def wait(self):
        async with self.lock:
            now = time.monotonic()
            if self.next_ts > now:
                await asyncio.sleep(self.next_ts - now)
            self.next_ts = time.monotonic() + self.min_interval


async def _fetch_json(
    session: aiohttp.ClientSession,
    pacer: RatePacer,
    path: str,
    params: dict,
    retries: int = 5,
) -> Any:
    url = f"{BITGET_BASE}{path}"
    for attempt in range(retries):
        await pacer.wait()
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if isinstance(data, dict) and str(data.get("code")) == "00000":
                        return data.get("data")
                    # Bitget rate limit in JSON body
                    if isinstance(data, dict) and str(data.get("code")) in ("40014", "429", "40725"):
                        await asyncio.sleep(min(10.0, 0.5 * (2 ** attempt)))
                        continue
                    return None
                if resp.status in (429, 500, 502, 503, 504):
                    await asyncio.sleep(min(15.0, 0.7 * (2 ** attempt)))
                    continue
                return None
        except (asyncio.TimeoutError, aiohttp.ClientError):
            await asyncio.sleep(0.5 + 0.5 * attempt)
    return None


async def _fetch_symbol_data(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    pacer: RatePacer,
    sym: str,
    now_ms: int,
    start_ms: int,
) -> Tuple[str, Optional[pd.DataFrame], Dict[int, float]]:
    async with sem:
        rows: Dict[int, Tuple[int, float, float, float, float, float, float]] = {}
        end_cursor = now_ms
        for _ in range(6):
            data = await _fetch_json(
                session,
                pacer,
                "/api/v2/mix/market/history-candles",
                {
                    "symbol": sym,
                    "productType": "USDT-FUTURES",
                    "granularity": "1H",
                    "endTime": str(end_cursor),
                    "limit": "200",
                },
            )
            if not data or not isinstance(data, list):
                break
            min_ms = None
            added = 0
            for c in data:
                try:
                    t_ms = int(c[0])
                    if min_ms is None or t_ms < min_ms:
                        min_ms = t_ms
                    # Исключаем незакрытую текущую свечу
                    if t_ms + BAR_MS > now_ms:
                        continue
                    t_s = t_ms // 1000
                    if t_s not in rows:
                        added += 1
                    rows[t_s] = (
                        t_s,
                        float(c[1]),
                        float(c[2]),
                        float(c[3]),
                        float(c[4]),
                        float(c[5]),
                        float(c[6]),
                    )
                except (ValueError, IndexError, TypeError):
                    continue
            if min_ms is None or min_ms <= start_ms or len(rows) >= TARGET_CANDLES or added == 0:
                break
            end_cursor = min_ms - 1

        df: Optional[pd.DataFrame] = None
        if len(rows) >= 215:
            ordered = [rows[k] for k in sorted(rows.keys())]
            df = pd.DataFrame(
                ordered,
                columns=["time_s", "open", "high", "low", "close", "volume", "quote_vol"],
            )

        # Исторический funding rate (1-2 страницы по 100 записей)
        fund_map: Dict[int, float] = {}
        for page_no in (1, 2):
            fdata = await _fetch_json(
                session,
                pacer,
                "/api/v2/mix/market/history-fund-rate",
                {
                    "symbol": sym,
                    "productType": "USDT-FUTURES",
                    "pageSize": "100",
                    "pageNo": str(page_no),
                },
            )
            if not fdata or not isinstance(fdata, list):
                break
            min_f_ms = None
            for item in fdata:
                try:
                    ft_ms = int(item["fundingTime"])
                    fr = float(item["fundingRate"])
                    if min_f_ms is None or ft_ms < min_f_ms:
                        min_f_ms = ft_ms
                    ft_hr = ((ft_ms // 1000 + 1800) // BAR_SEC) * BAR_SEC
                    fund_map[ft_hr] = fr
                except (KeyError, ValueError, TypeError):
                    continue
            if len(fdata) < 100 or (min_f_ms is not None and min_f_ms <= start_ms):
                break

        return sym, df, fund_map


async def load_or_fetch_market_data(force_refresh: bool = False) -> Dict[str, Any]:
    if not force_refresh and os.path.exists(CACHE_PATH):
        age_sec = time.time() - os.path.getmtime(CACHE_PATH)
        if age_sec < 6 * 3600:
            try:
                with open(CACHE_PATH, "rb") as fp:
                    cached = pickle.load(fp)
                if isinstance(cached, dict) and len(cached.get("ohlcv", {})) >= 150 and "BTCUSDT" in cached["ohlcv"]:
                    print(f"📦 Загружен локальный кэш Bitget 1H ({len(cached['ohlcv'])} монет, возраст {age_sec/60:.0f} мин).", flush=True)
                    bitget_executor._specs = cached["specs"]
                    bitget_executor._max_lev = cached["max_lev"]
                    bitget_executor._specs_ts = time.time()
                    bitget_executor._specs_demo_mode = False
                    return cached
            except Exception:
                pass

    print("🌐 Загрузка живых спецификаций и 1H истории Bitget USDT-FUTURES (41 день: 30д тест + прогрев)...", flush=True)
    await bitget_executor.ensure_specs_loaded(force=True, use_live_specs=True)
    specs_copy = dict(bitget_executor._specs)
    max_lev_copy = dict(bitget_executor._max_lev)
    await bitget_executor.close()
    print(f"📋 Загружено контрактов Bitget LIVE: {len(specs_copy)}", flush=True)

    pacer = RatePacer(min_interval=0.065)
    sem = asyncio.Semaphore(10)
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - TARGET_CANDLES * BAR_MS

    async with aiohttp.ClientSession() as session:
        tickers = await _fetch_json(
            session, pacer, "/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"}
        )
        if not tickers:
            raise RuntimeError("Не удалось получить тикеры Bitget USDT-FUTURES")

        allow_tf = bool(getattr(config, "SM_ALLOW_TRADFI", False))
        bad = config.SM_HARD_EXCLUDED if allow_tf else config.EXCLUDED_TICKERS
        min_qv24 = float(getattr(config, "SM_MIN_QV24", 300_000.0))
        ok = []
        for t in tickers:
            sym = str(t.get("symbol") or "")
            if not sym.endswith("USDT") or sym in bad or sym == "BTCUSDT":
                continue
            if (not allow_tf) and (sym[:-4] in config.STOCK_TICKER_ROOTS):
                continue
            if sym not in specs_copy:
                continue
            qv = float(t.get("usdtVolume") or 0.0)
            if qv < min_qv24:
                continue
            ok.append((sym, qv))

        ok.sort(key=lambda x: x[1], reverse=True)
        top_n = int(getattr(config, "SM_UNIVERSE", 240))
        ranked_syms = [s for s, _ in ok[:top_n]]
        top50_syms = ranked_syms[:50]
        fetch_syms = ["BTCUSDT"] + ranked_syms
        print(f"📡 Отфильтровано по правилам sm_live.py: {len(ranked_syms)} альтов + BTCUSDT. Скачиваем свечи и funding...", flush=True)

        t0 = time.time()
        tasks = [_fetch_symbol_data(session, sem, pacer, sym, now_ms, start_ms) for sym in fetch_syms]
        results = await asyncio.gather(*tasks)

    ohlcv: Dict[str, pd.DataFrame] = {}
    funding: Dict[str, Dict[int, float]] = {}
    short_skipped = 0
    for sym, df, fmap in results:
        if df is not None and len(df) >= 215:
            ohlcv[sym] = df
            funding[sym] = fmap
        else:
            short_skipped += 1

    if "BTCUSDT" not in ohlcv:
        raise RuntimeError("Не удалось скачать свечи BTCUSDT с Bitget")

    payload = {
        "fetched_at": time.time(),
        "top50": [s for s in top50_syms if s in ohlcv],
        "symbols": [s for s in ranked_syms if s in ohlcv],
        "ohlcv": ohlcv,
        "funding": funding,
        "specs": specs_copy,
        "max_lev": max_lev_copy,
        "short_skipped": short_skipped,
    }
    with open(CACHE_PATH, "wb") as fp:
        pickle.dump(payload, fp, protocol=pickle.HIGHEST_PROTOCOL)
    print(
        f"✅ Загрузка завершена за {time.time() - t0:.1f}с: {len(ohlcv)} пар (вкл. BTC), "
        f"пропущено коротких листингов (<215ч): {short_skipped}. Кэш: {CACHE_PATH}",
        flush=True,
    )
    return payload


# ==============================================================================
# PART 2: ПРИЗНАКИ И БАТЧ-ИНФЕРЕНС ENTRY-ML v7 (ZERO LOOKAHEAD)
# ==============================================================================
def precompute_market(market: Dict[str, Any]) -> Dict[str, Any]:
    ohlcv = market["ohlcv"]
    btc_df = ohlcv["BTCUSDT"]
    btc_ctx = prepare_btc_arrays(btc_df)
    btc_ts = btc_df["time_s"].values.astype(np.int64)
    end_ts = int(btc_ts[-1])
    start_ts_30d = end_ts - BACKTEST_DAYS * 86400

    arrs_map: Dict[str, Dict[str, np.ndarray]] = {}
    ts_idx_map: Dict[str, Dict[int, int]] = {}
    top50_set = set(market["top50"])

    # Для causal mkt_breadth[t]: считаем только по топ-50 парам с историей >= 60 баров
    breadth_counts: Dict[int, List[int]] = {}
    all_ts_set = set(int(x) for x in btc_ts)

    for sym, df in ohlcv.items():
        if sym == "BTCUSDT":
            continue
        arrs = compute_coin_ml_arrays(df, btc_ctx)
        # Сохраняем также неклиппированный RVOL для точного совпадения с evaluate_1h
        sqv = pd.Series(df["quote_vol"].values.astype(np.float64))
        arrs["rvol_raw"] = (sqv / sqv.rolling(20).mean().shift(1)).values
        arrs_map[sym] = arrs
        ts_arr = arrs["ts"]
        ts_idx_map[sym] = {int(t): idx for idx, t in enumerate(ts_arr)}
        all_ts_set.update(int(x) for x in ts_arr)

        if sym in top50_set:
            C_arr = arrs["C"]
            e50_arr = arrs["e50"]
            for i in range(59, len(ts_arr)):
                t = int(ts_arr[i])
                is_ab = 1 if C_arr[i] > e50_arr[i] else 0
                b = breadth_counts.get(t)
                if b is None:
                    breadth_counts[t] = [is_ab, 1]
                else:
                    b[0] += is_ab
                    b[1] += 1

    mkt_breadth = {t: v[0] / max(v[1], 1) for t, v in breadth_counts.items()}

    # Загружаем модели Bot #1 и Bot #2
    entry_bundle = sm_ml_v7.load()
    exit_bundle = sm_exit_ml_v7.load()
    if entry_bundle is None or exit_bundle is None:
        raise RuntimeError("Не удалось загрузить XGBoost модели SM v7 (Entry или Exit)")

    # Предсканируем все сырые Don24 сигналы и прогоним батч Entry-ML v7
    min_qv24 = float(getattr(config, "SM_MIN_QV24", 300_000.0))
    min_rvol = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
    min_clv = float(getattr(config, "SM_DON_MIN_CLV", 0.55))

    raw_signals_meta: List[Tuple[int, str, int, int, float, float, float]] = []
    feat_vecs: List[np.ndarray] = []

    for sym, arrs in arrs_map.items():
        ts_arr = arrs["ts"]
        n = len(ts_arr)
        for i in range(205, n - 1):
            t = int(ts_arr[i])
            if t < start_ts_30d - 24 * 3600 or t >= end_ts:
                continue
            qv24 = float(arrs["qv24"][i])
            rv = float(arrs["rvol_raw"][i])
            atr = float(arrs["atr"][i])
            if not (np.isfinite(qv24) and qv24 >= min_qv24 and np.isfinite(rv) and rv >= min_rvol and np.isfinite(atr) and atr > 0):
                continue
            c_px = float(arrs["C"][i])
            e20, e50, e200 = float(arrs["e20"][i]), float(arrs["e50"][i]), float(arrs["e200"][i])
            dh, dl = float(arrs["d24h"][i]), float(arrs["d24l"][i])
            clv = float(arrs["clv"][i])
            if not (np.isfinite(dh) and np.isfinite(dl)):
                continue

            side = 0
            if c_px > dh and clv >= min_clv and (c_px > e20 > e50 > e200):
                side = 1
            elif c_px < dl and clv <= (1.0 - min_clv) and (c_px < e20 < e50 < e200):
                side = -1
            if side == 0:
                continue

            mb = mkt_breadth.get(t, 0.5)
            vec = build_feature_vec_at(arrs, i, side, mb)
            raw_signals_meta.append((t, sym, side, i, atr, rv, clv))
            feat_vecs.append(vec)

    signals_by_ts: Dict[int, List[Dict[str, Any]]] = {}
    if feat_vecs:
        X = np.vstack(feat_vecs)
        dm = xgb.DMatrix(X)
        preds = np.mean([b.predict(dm) for b in entry_bundle["boosters"]], axis=0)
        for idx, (t, sym, side, bar_i, atr, rv, clv) in enumerate(raw_signals_meta):
            signals_by_ts.setdefault(t, []).append({
                "sym": sym,
                "side": side,
                "bar_i": bar_i,
                "atr": atr,
                "rvol": rv,
                "clv": clv,
                "ml_p": float(preds[idx]),
            })

    all_ts = sorted(t for t in all_ts_set if start_ts_30d <= t <= end_ts)
    return {
        "btc_df": btc_df,
        "btc_ts": btc_ts,
        "arrs_map": arrs_map,
        "ts_idx_map": ts_idx_map,
        "mkt_breadth": mkt_breadth,
        "signals_by_ts": signals_by_ts,
        "funding": market["funding"],
        "specs": market["specs"],
        "entry_bundle": entry_bundle,
        "exit_bundle": exit_bundle,
        "all_ts": all_ts,
        "start_ts": start_ts_30d,
        "end_ts": end_ts,
    }


# ==============================================================================
# PART 3: ТОЧНЫЙ ПОЧАСОВОЙ СИМУЛЯТОР ПОРТФЕЛЯ (LIVE LOGIC + BITGET SPECS)
# ==============================================================================
def run_simulation(
    pre: Dict[str, Any],
    initial_balance: float = 100.0,
    start_ts: Optional[int] = None,
    end_ts: Optional[int] = None,
    use_entry_ml: bool = True,
    use_exit_ml: bool = True,
    use_tiered_risk: bool = True,
    use_anti_chop: bool = True,
    fixed_risk_pct: Optional[float] = None,
    label: str = "Live Dual-ML",
) -> Dict[str, Any]:
    arrs_map = pre["arrs_map"]
    ts_idx_map = pre["ts_idx_map"]
    mkt_breadth = pre["mkt_breadth"]
    signals_by_ts = pre["signals_by_ts"]
    funding_map = pre["funding"]
    specs = pre["specs"]
    exit_bundle = pre["exit_bundle"]

    s_ts = start_ts if start_ts is not None else pre["start_ts"]
    e_ts = end_ts if end_ts is not None else pre["end_ts"]
    ts_list = [t for t in pre["all_ts"] if s_ts <= t <= e_ts]
    if not ts_list:
        raise ValueError("Пустой временной диапазон для симуляции")

    # Параметры живого бота из config.py
    req_leverage = int(getattr(config, "SM_LEVERAGE", 50))
    max_slots = int(getattr(config, "SM_MAX_SLOTS", 10))
    max_same_side = int(getattr(config, "SM_MAX_SAME_SIDE", 6))
    max_per_bar = int(getattr(config, "SM_MAX_PER_BAR", 2))
    cooldown_sec = int(getattr(config, "SM_COOLDOWN_BARS", 4)) * BAR_SEC
    max_drift = float(getattr(config, "SM_MAX_DRIFT", 0.025))
    max_notional_pct = float(getattr(config, "SM_MAX_NOTIONAL_PCT", 4.00))
    ml_min_prob = float(getattr(config, "SM_ML_V7_MIN_PROB", 0.22))

    sl_atr = float(getattr(config, "SM_SL_ATR", 2.5))
    sl_min = float(getattr(config, "SM_SL_MIN", 0.025))
    sl_max = float(getattr(config, "SM_SL_MAX", 0.10))
    tp1_r = float(getattr(config, "SM_TP1_R", 4.0))
    be_trigger_r = float(getattr(config, "SM_BE_TRIGGER_R", 1.0))
    safe_lock_r = float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
    safe_buf_pct = float(getattr(config, "SM_SAFE_BUFFER_PCT", 0.0020))
    lock2_trigger_r = float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0))
    lock2_lock_r = float(getattr(config, "SM_LOCK2_LOCK_R", 1.0))

    cut_thr = float(getattr(config, "SM_EXIT_ML_CUT_R", -0.20))
    peak_on = bool(getattr(config, "SM_EXIT_ML_PEAK_ENABLED", True))
    peak_min_r = float(getattr(config, "SM_EXIT_ML_PEAK_MIN_R", 1.20))
    peak_reg_thr = float(getattr(config, "SM_EXIT_ML_PEAK_REG_THR", -0.05))
    peak_margin = float(getattr(config, "SM_EXIT_ML_PEAK_MARGIN", 0.35))
    ext_min_p = float(getattr(config, "SM_EXIT_ML_EXTEND_MIN_P", 0.65))
    ext_trig_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TRIGGER_R", 3.50))
    ext_min_gain = float(getattr(config, "SM_EXIT_ML_EXTEND_R", 0.15))
    ext_lock_r = float(getattr(config, "SM_EXIT_ML_EXTEND_LOCK_R", 3.20))
    ext_tp_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TP_R", 7.0))
    min_age_h = float(getattr(config, "SM_EXIT_ML_MIN_AGE_H", 1.0))

    loss_boosters = exit_bundle.get("boosters") or []
    peak_reg_boosters = exit_bundle.get("peak_reg_boosters") or []
    peak_boosters = exit_bundle.get("peak_boosters") or []

    kyiv_tz = resolve_pnl_timezone(
        getattr(config, "TRADE_WINDOW_TZ", "Europe/Kyiv"),
        float(getattr(config, "TRADE_WINDOW_UTC_OFFSET", 2.0)),
    )

    cash = float(initial_balance)
    peak_eq = float(initial_balance)
    max_dd = 0.0
    open_pos: Dict[str, Dict[str, Any]] = {}
    trade_history: List[Dict[str, Any]] = []
    last_signal_ts: Dict[str, int] = {}
    last_close_ts: Dict[str, int] = {}
    daily_stats: Dict[str, Dict[str, Any]] = {}
    skip_reasons: Counter = Counter()
    exit_reasons: Counter = Counter()
    total_fees = 0.0
    total_funding = 0.0
    liquidations = 0

    def _close_trade(sym: str, pos: Dict[str, Any], fill_px: float, exit_ts: int, reason: str, fee_override: Optional[float] = None):
        nonlocal cash, total_fees
        notional = pos["notional"]
        entry = pos["entry"]
        side = pos["side"]
        taker_fee = pos["taker_fee"]
        gross = side * (fill_px / entry - 1.0) * notional
        exit_fee = notional * taker_fee if fee_override is None else fee_override
        total_fees += exit_fee
        cash = max(0.0, cash + pos["margin"] + gross - exit_fee)
        net_pnl = gross - pos["entry_fee"] - exit_fee - pos["funding_paid"]
        r_mult = net_pnl / max(pos["risk_usd"], 1e-6)
        trade_rec = {
            "symbol": sym,
            "side": "LONG" if side > 0 else "SHORT",
            "entry": entry,
            "exit": fill_px,
            "opened_ts": pos["opened_ts"],
            "closed_ts": exit_ts,
            "hold_h": int((exit_ts - pos["opened_ts"]) // BAR_SEC) + 1,
            "margin": pos["margin"],
            "notional": notional,
            "leverage": pos["leverage"],
            "risk_pct": pos["risk_pct"],
            "risk_usd": pos["risk_usd"],
            "ml_p": pos["ml_p"],
            "gross_pnl": gross,
            "fees": pos["entry_fee"] + exit_fee,
            "funding": pos["funding_paid"],
            "realized_pnl": net_pnl,
            "r_mult": r_mult,
            "mfe_r": pos["mfe_r"],
            "mae_r": pos["mae_r"],
            "reason": reason,
        }
        trade_history.append(trade_rec)
        exit_reasons[reason] += 1
        last_close_ts[sym] = exit_ts
        d_key = datetime.datetime.fromtimestamp(exit_ts, kyiv_tz).strftime("%Y-%m-%d")
        if d_key in daily_stats:
            daily_stats[d_key]["trades"] += 1
            if net_pnl > 0:
                daily_stats[d_key]["wins"] += 1
            else:
                daily_stats[d_key]["losses"] += 1
            daily_stats[d_key]["realized_pnl"] += net_pnl

    for t in ts_list:
        d_key = datetime.datetime.fromtimestamp(t, kyiv_tz).strftime("%Y-%m-%d")
        if d_key not in daily_stats:
            cur_u = 0.0
            for _s, _p in open_pos.items():
                _j = ts_idx_map[_s].get(t)
                _px = float(arrs_map[_s]["C"][_j]) if _j is not None else _p["last_px"]
                cur_u += _p["side"] * (_px / _p["entry"] - 1.0) * _p["notional"]
            start_e = cash + sum(_p["margin"] for _p in open_pos.values()) + cur_u
            daily_stats[d_key] = {
                "date": d_key,
                "start_eq": start_e,
                "end_eq": start_e,
                "trades": 0,
                "wins": 0,
                "losses": 0,
                "realized_pnl": 0.0,
                "open_end": len(open_pos),
            }

        # ------------------------------------------------------------------
        # A. Сопровождение открытых позиций на свече t
        # ------------------------------------------------------------------
        # 1) Реальный 8h/4h funding для позиций, открытых ДО текущей свечи
        for sym, pos in open_pos.items():
            if pos["opened_ts"] < t:
                f_rate = funding_map.get(sym, {}).get(t)
                if f_rate is None and (t % (8 * BAR_SEC) == 0):
                    f_rate = 0.0001
                if f_rate is not None and f_rate != 0.0:
                    f_cost = pos["notional"] * f_rate * pos["side"]
                    cash = max(0.0, cash - f_cost)
                    pos["funding_paid"] += f_cost
                    total_funding += f_cost

        # 2) Проверка Cross-Margin ликвидации на наихудшем сценарии внутри свечи
        if open_pos:
            tot_notional = sum(p["notional"] for p in open_pos.values())
            worst_u = 0.0
            for sym, pos in open_pos.items():
                j = ts_idx_map[sym].get(t)
                if j is None:
                    worst_u += pos["side"] * (pos["last_px"] / pos["entry"] - 1.0) * pos["notional"]
                    continue
                arrs = arrs_map[sym]
                if pos["side"] > 0:
                    w_px = min(float(arrs["L"][j]), pos["last_px"])
                    # Если стоп не проскользнул фатально — ограничиваем убыток ценой стопа + проскальзывание, если SL выше w_px
                    # Для честного Cross-Margin теста проверяем, выдержит ли депо просадку до стопов
                    w_px = max(w_px, pos["sl"] * (1.0 - STOP_SLIP))
                    worst_u += (w_px / pos["entry"] - 1.0) * pos["notional"]
                else:
                    w_px = max(float(arrs["H"][j]), pos["last_px"])
                    w_px = min(w_px, pos["sl"] * (1.0 + STOP_SLIP))
                    worst_u += (1.0 - w_px / pos["entry"]) * pos["notional"]
            worst_eq = cash + sum(p["margin"] for p in open_pos.values()) + worst_u
            if tot_notional > 0 and worst_eq <= tot_notional * MMR_PCT:
                liquidations += 1
                for sym in list(open_pos.keys()):
                    pos = open_pos.pop(sym)
                    j = ts_idx_map[sym].get(t)
                    fill_px = float(arrs_map[sym]["C"][j]) if j is not None else pos["last_px"]
                    _close_trade(sym, pos, fill_px, t, "LIQ")
                cash = 0.0

        # 3) SL (строго раньше TP), затем TP, затем Profit-Lock и Exit-ML
        exit_ml_inputs: List[Tuple[str, Dict[str, Any], int, np.ndarray, float, Optional[float]]] = []
        mb_now = mkt_breadth.get(t, 0.5)

        for sym in list(open_pos.keys()):
            pos = open_pos[sym]
            j = ts_idx_map[sym].get(t)
            if j is None:
                continue
            arrs = arrs_map[sym]
            o_px = float(arrs["O"][j])
            h_px = float(arrs["H"][j])
            l_px = float(arrs["L"][j])
            c_px = float(arrs["C"][j])
            qv_px = float(arrs["qv"][j])
            pos["last_px"] = c_px
            side = pos["side"]
            entry = pos["entry"]
            rd = pos["risk_dist"]

            # 3a) Строгий SL-check (по уровню стопа, действовавшему ДО свечи j)
            hit_sl = (l_px <= pos["sl"]) if side > 0 else (h_px >= pos["sl"])
            if hit_sl:
                if side > 0:
                    fill_px = min(o_px, pos["sl"]) * (1.0 - STOP_SLIP)
                else:
                    fill_px = max(o_px, pos["sl"]) * (1.0 + STOP_SLIP)
                if pos["ml_extended"]:
                    r_lbl = "EXT_LOCK"
                elif pos["lock2_set"]:
                    r_lbl = "LOCK2"
                elif pos["be_set"]:
                    r_lbl = "BE"
                else:
                    r_lbl = "SL"
                del open_pos[sym]
                _close_trade(sym, pos, fill_px, t, r_lbl)
                continue

            # 3b) TP-check
            hit_tp = (h_px >= pos["tp"]) if side > 0 else (l_px <= pos["tp"])
            if hit_tp:
                tp_lbl = "TP7R" if pos["ml_extended"] else "TP4R"
                del open_pos[sym]
                _close_trade(sym, pos, pos["tp"], t, tp_lbl)
                continue

            # 3c) Обновляем MFE/MAE и ступени защиты прибыли (на СЛЕДУЮЩУЮ свечу)
            prev_hi = pos["hi"]
            prev_lo = pos["lo"]
            pos["hi"] = max(prev_hi, h_px)
            pos["lo"] = min(prev_lo, l_px)
            if (side > 0 and h_px > prev_hi) or (side < 0 and l_px < prev_lo):
                pos["mfe_ts"] = t
            mfe_r = (pos["hi"] - entry) / rd if side > 0 else (entry - pos["lo"]) / rd
            mae_r = -((entry - pos["lo"]) / rd) if side > 0 else -((pos["hi"] - entry) / rd)
            pos["mfe_r"] = max(pos["mfe_r"], mfe_r)
            pos["mae_r"] = min(pos["mae_r"], mae_r)

            if not pos["be_set"] and 0 < be_trigger_r < 90.0 and mfe_r >= be_trigger_r:
                safe_r_actual = min(safe_lock_r, max(0.0, mfe_r - 0.30))
                be_px = entry + side * max(entry * safe_buf_pct, safe_r_actual * rd)
                if (side > 0 and be_px > pos["sl"]) or (side < 0 and be_px < pos["sl"]):
                    pos["sl"] = be_px
                pos["be_set"] = True

            if not pos["lock2_set"] and 0 < lock2_trigger_r < 90.0 and mfe_r >= lock2_trigger_r:
                l2_px = entry + side * lock2_lock_r * rd
                if (side > 0 and l2_px > pos["sl"]) or (side < 0 and l2_px < pos["sl"]):
                    pos["sl"] = l2_px
                pos["be_set"] = True
                pos["lock2_set"] = True

            # 3d) Подготовка Exit-ML на закрытии свечи t
            r_now = side * (c_px - entry) / rd
            pos["r_hist"].append(r_now)
            pos["qv_peak"] = max(pos["qv_peak"], qv_px)
            age_h = (t - pos["opened_ts"]) / 3600.0 + 1.0
            if use_exit_ml and age_h >= min_age_h and j >= 205:
                r_vel1 = (r_now - pos["r_hist"][-2]) if (age_h >= 1.2 and len(pos["r_hist"]) >= 2) else 0.0
                r_vel3 = (r_now - pos["r_hist"][-4]) if (age_h >= 3.5 and len(pos["r_hist"]) >= 4) else 0.0
                bars_since_mfe = max(0.0, (t - pos["mfe_ts"]) / 3600.0)
                vol_decay = qv_px / max(pos["qv_peak"], 1e-9)
                vec = build_exit_feature_vec(
                    arrs, j, side, mb_now, r_now, pos["mfe_r"], pos["mae_r"],
                    age_h, r_vel3, pos["sl_pct"],
                    bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
                )
                exit_ml_inputs.append((sym, pos, j, vec, r_now, c_px))

        # Батч-инференс Exit-ML v7 для всех подходящих открытых позиций на баре t
        if exit_ml_inputs and loss_boosters:
            X_ex = np.vstack([it[3] for it in exit_ml_inputs])
            dm_ex = xgb.DMatrix(X_ex)
            pred_gains = np.mean([b.predict(dm_ex) for b in loss_boosters], axis=0)
            # Для сделок с r_now >= 0.8 дополнительно считаем P(4R) и peak_hold_gain
            win_idx = [idx for idx, it in enumerate(exit_ml_inputs) if it[4] >= 0.8]
            p_tps: Dict[int, float] = {}
            peak_gains: Dict[int, float] = {}
            if win_idx:
                dm_w = xgb.DMatrix(X_ex[win_idx])
                if peak_boosters:
                    p_arr = np.mean([b.predict(dm_w) for b in peak_boosters], axis=0)
                    for k_i, orig_i in enumerate(win_idx):
                        p_tps[orig_i] = float(p_arr[k_i])
                if peak_reg_boosters:
                    pr_arr = np.mean([b.predict(dm_w) for b in peak_reg_boosters], axis=0)
                    for k_i, orig_i in enumerate(win_idx):
                        peak_gains[orig_i] = float(pr_arr[k_i])

            for idx, (sym, pos, _j, _vec, r_now, c_px) in enumerate(exit_ml_inputs):
                pred_gain = float(pred_gains[idx])
                p_tp = p_tps.get(idx)
                peak_gain = peak_gains.get(idx)
                ev_hold = (p_tp * tp1_r + (1.0 - p_tp) * safe_lock_r) if p_tp is not None else None

                will_cut = (r_now < 0.0 and pred_gain < cut_thr)
                will_ext = (
                    (not pos["ml_extended"])
                    and r_now >= ext_trig_r
                    and ((p_tp is not None and p_tp >= ext_min_p) or (p_tp is None and pred_gain > ext_min_gain))
                    and (peak_gain is None or peak_gain >= peak_reg_thr)
                )
                will_peak_tp = (
                    (not will_ext)
                    and peak_on
                    and r_now >= peak_min_r
                    and (
                        (peak_gain is not None and peak_gain < peak_reg_thr)
                        or (peak_gain is None and ev_hold is not None and ev_hold < r_now - peak_margin)
                    )
                )
                if will_cut:
                    fill_px = c_px * (1.0 - pos["side"] * EXIT_MKT_SLIP)
                    del open_pos[sym]
                    _close_trade(sym, pos, fill_px, t, "ML_CUT")
                elif will_ext:
                    new_sl = pos["entry"] + pos["side"] * pos["risk_dist"] * ext_lock_r
                    if (pos["side"] > 0 and new_sl > pos["sl"]) or (pos["side"] < 0 and new_sl < pos["sl"]):
                        pos["sl"] = new_sl
                    pos["be_set"] = True
                    pos["tp"] = pos["entry"] + pos["side"] * pos["risk_dist"] * ext_tp_r
                    pos["ml_extended"] = True
                elif will_peak_tp:
                    fill_px = c_px * (1.0 - pos["side"] * EXIT_MKT_SLIP)
                    del open_pos[sym]
                    _close_trade(sym, pos, fill_px, t, "ML_PEAK")

        # ------------------------------------------------------------------
        # B. Пересчёт Mark-to-Market Equity & MaxDD в конце свечи t
        # ------------------------------------------------------------------
        unr_sum = 0.0
        unr_loss = 0.0
        for sym, pos in open_pos.items():
            u = pos["side"] * (pos["last_px"] / pos["entry"] - 1.0) * pos["notional"]
            unr_sum += u
            if u < 0:
                unr_loss += u
        eq = cash + sum(p["margin"] for p in open_pos.values()) + unr_sum
        peak_eq = max(peak_eq, eq)
        if peak_eq > 0:
            max_dd = max(max_dd, (peak_eq - eq) / peak_eq)
        daily_stats[d_key]["end_eq"] = eq
        daily_stats[d_key]["open_end"] = len(open_pos)

        # ------------------------------------------------------------------
        # C. Новые входы по закрытию свечи t (исполнение по Open[t+1])
        # ------------------------------------------------------------------
        if t == e_ts:
            continue
        raw_cands = signals_by_ts.get(t)
        if not raw_cands or len(open_pos) >= max_slots:
            continue

        cands = []
        for c in raw_cands:
            if use_entry_ml and c["ml_p"] < ml_min_prob:
                skip_reasons["Entry-ML < 22%"] += 1
                continue
            cands.append(c)
        if not cands:
            continue

        # Приоритет как в sm_live.py: rank = ml_p (если Entry-ML) иначе rvol
        cands.sort(key=lambda c: (c["ml_p"] if use_entry_ml else c["rvol"], 7, c["atr"]), reverse=True)
        bar_opened_side = {1: 0, -1: 0}

        for c in cands:
            sym = c["sym"]
            side = c["side"]
            if sym in open_pos:
                skip_reasons["уже открыта"] += 1
                continue
            if (t - last_signal_ts.get(sym, 0) < cooldown_sec) or (t - last_close_ts.get(sym, 0) < cooldown_sec):
                skip_reasons["кулдаун 4ч"] += 1
                continue
            if len(open_pos) >= max_slots:
                skip_reasons["слоты заняты (10)"] += 1
                break
            same_side_cnt = sum(1 for p in open_pos.values() if p["side"] == side)
            if same_side_cnt >= max_same_side:
                skip_reasons["лимит стороны (6)"] += 1
                continue
            if bar_opened_side[side] >= max_per_bar:
                skip_reasons["лимит на свечу (2)"] += 1
                continue

            i_sig = c["bar_i"]
            arrs = arrs_map[sym]
            j_next = i_sig + 1
            if j_next >= len(arrs["ts"]) or int(arrs["ts"][j_next]) != t + BAR_SEC:
                continue

            sig_close = float(arrs["C"][i_sig])
            ref_px = float(arrs["O"][j_next])
            if sig_close <= 0 or ref_px <= 0 or abs(ref_px / sig_close - 1.0) > max_drift:
                skip_reasons["дрифт цены >2.5%"] += 1
                continue

            sl_pct = sl_pct_for(c["atr"], sl_atr, sl_min, sl_max)
            if use_anti_chop:
                ac = compute_anti_chop_state(trade_history, eq, peak_eq)
            else:
                ac = {"active": False, "base_risk_pct": float(getattr(config, "SM_RISK_PCT", 0.080)), "risk_pct": float(getattr(config, "SM_RISK_PCT", 0.080)), "reason": "off"}

            if fixed_risk_pct is not None:
                risk_pct_eff = float(fixed_risk_pct)
            elif use_tiered_risk:
                risk_pct_eff = float(compute_smart_ml_risk(c["ml_p"] if use_entry_ml else None, ac)["risk_pct"])
            else:
                risk_pct_eff = float(ac["risk_pct"])

            ref_eq = max(2.0, eq)
            target_notional = min((ref_eq * risk_pct_eff) / max(sl_pct, 1e-6), ref_eq * max_notional_pct)
            raw_sl = ref_px * (1.0 - side * sl_pct)
            raw_tp = ref_px * (1.0 + side * sl_pct * tp1_r)

            free_cross = max(0.0, cash + unr_loss)
            side_str = "LONG" if side > 0 else "SHORT"
            ok_sim, err_sim, sim_info = bitget_executor.simulate_paper_order_constraints(
                sym, side_str, ref_px, target_notional, req_leverage, raw_sl, raw_tp, cash, free_cross
            )
            if not ok_sim:
                if "не хватает маржи" in err_sim:
                    skip_reasons["Bitget: не хватает маржи"] += 1
                elif "мин. Bitget" in err_sim or "шаг лота" in err_sim:
                    skip_reasons["Bitget: < мин. ордера $5.05"] += 1
                else:
                    skip_reasons[f"Bitget: {err_sim[:40]}"] += 1
                continue

            fill_px = float(sim_info["fill_price"])
            margin = float(sim_info["margin_usdt"])
            notional = float(sim_info["notional_usdt"])
            lev_used = int(sim_info["leverage"])
            sl_px = float(sim_info["sl_price"])
            tp_px = float(sim_info["tp_price"])
            taker_fee = float(sim_info.get("taker_fee", DEFAULT_TAKER_FEE))
            entry_fee = notional * taker_fee
            if cash < margin + entry_fee:
                skip_reasons["не хватает кэша+комиссии"] += 1
                continue

            cash -= (margin + entry_fee)
            total_fees += entry_fee
            risk_dist = max(abs(fill_px - sl_px), fill_px * sl_min)
            open_pos[sym] = {
                "side": side,
                "entry": fill_px,
                "last_px": fill_px,
                "sl": sl_px,
                "tp": tp_px,
                "sl_pct": sl_pct,
                "risk_dist": risk_dist,
                "risk_pct": risk_pct_eff,
                "risk_usd": notional * (risk_dist / fill_px),
                "margin": margin,
                "notional": notional,
                "leverage": lev_used,
                "taker_fee": taker_fee,
                "entry_fee": entry_fee,
                "funding_paid": 0.0,
                "ml_p": c["ml_p"],
                "opened_ts": t + BAR_SEC,
                "hi": fill_px,
                "lo": fill_px,
                "mfe_ts": t + BAR_SEC,
                "mfe_r": 0.0,
                "mae_r": 0.0,
                "be_set": False,
                "lock2_set": False,
                "ml_extended": False,
                "qv_peak": float(arrs["qv"][i_sig]),
                "r_hist": [],
            }
            last_signal_ts[sym] = t
            bar_opened_side[side] += 1

    # Финальная оценка (включая Mark-to-Market открытых позиций на конец периода)
    open_mtm_rows = []
    open_margin_total = 0.0
    open_unr_total = 0.0
    for sym, pos in open_pos.items():
        j_end = ts_idx_map[sym].get(e_ts)
        end_px = float(arrs_map[sym]["C"][j_end]) if j_end is not None else pos["last_px"]
        u_pnl = pos["side"] * (end_px / pos["entry"] - 1.0) * pos["notional"] - pos["entry_fee"] - pos["funding_paid"]
        open_margin_total += pos["margin"]
        open_unr_total += pos["side"] * (end_px / pos["entry"] - 1.0) * pos["notional"]
        open_mtm_rows.append((sym, "LONG" if pos["side"] > 0 else "SHORT", pos["entry"], end_px, u_pnl))

    final_equity = cash + open_margin_total + open_unr_total
    realized_only_eq = initial_balance + sum(tr["realized_pnl"] for tr in trade_history)

    wins = [tr for tr in trade_history if tr["realized_pnl"] > 0]
    losses = [tr for tr in trade_history if tr["realized_pnl"] <= 0]
    win_sum = sum(tr["realized_pnl"] for tr in wins)
    loss_sum = abs(sum(tr["realized_pnl"] for tr in losses))
    pf = (win_sum / loss_sum) if loss_sum > 1e-9 else (99.0 if win_sum > 0 else 0.0)
    wr = (len(wins) / len(trade_history) * 100.0) if trade_history else 0.0
    exp_r = float(np.mean([tr["r_mult"] for tr in trade_history])) if trade_history else 0.0
    avg_win_usd = float(np.mean([tr["realized_pnl"] for tr in wins])) if wins else 0.0
    avg_loss_usd = float(np.mean([tr["realized_pnl"] for tr in losses])) if losses else 0.0
    avg_win_r = float(np.mean([tr["r_mult"] for tr in wins])) if wins else 0.0
    avg_loss_r = float(np.mean([tr["r_mult"] for tr in losses])) if losses else 0.0

    daily_rows = []
    green_days = red_days = 0
    for dk in sorted(daily_stats.keys()):
        ds = daily_stats[dk]
        d_pnl = ds["end_eq"] - ds["start_eq"]
        d_pct = (d_pnl / max(ds["start_eq"], 1.0)) * 100.0
        if ds["trades"] > 0 or abs(d_pnl) >= 0.05:
            if d_pnl >= 0:
                green_days += 1
            else:
                red_days += 1
        daily_rows.append({
            "date": dk,
            "start_eq": ds["start_eq"],
            "end_eq": ds["end_eq"],
            "pnl_usd": d_pnl,
            "pnl_pct": d_pct,
            "trades": ds["trades"],
            "wins": ds["wins"],
            "losses": ds["losses"],
            "realized_pnl": ds["realized_pnl"],
            "open_end": ds["open_end"],
        })

    return {
        "label": label,
        "initial_balance": initial_balance,
        "final_equity": final_equity,
        "realized_equity": realized_only_eq,
        "net_pnl": final_equity - initial_balance,
        "roi_pct": (final_equity - initial_balance) / initial_balance * 100.0,
        "realized_pnl": realized_only_eq - initial_balance,
        "total_trades": len(trade_history),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": wr,
        "profit_factor": pf,
        "expectancy_r": exp_r,
        "avg_win_usd": avg_win_usd,
        "avg_loss_usd": avg_loss_usd,
        "avg_win_r": avg_win_r,
        "avg_loss_r": avg_loss_r,
        "max_dd_pct": max_dd * 100.0,
        "calmar": ((final_equity - initial_balance) / initial_balance * 100.0) / max(max_dd * 100.0, 0.1),
        "total_fees": total_fees,
        "total_funding": total_funding,
        "liquidations": liquidations,
        "green_days": green_days,
        "red_days": red_days,
        "open_count": len(open_pos),
        "open_mtm": open_mtm_rows,
        "trades": trade_history,
        "daily_rows": daily_rows,
        "exit_reasons": exit_reasons,
        "skip_reasons": skip_reasons,
    }


def _subset_metrics(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    if not trades:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "pnl": 0.0, "exp_r": 0.0}
    w = [t["realized_pnl"] for t in trades if t["realized_pnl"] > 0]
    l = [t["realized_pnl"] for t in trades if t["realized_pnl"] <= 0]
    pf = sum(w) / abs(sum(l)) if l and sum(l) != 0 else (99.0 if w else 0.0)
    return {
        "n": len(trades),
        "wr": len(w) / len(trades) * 100.0,
        "pf": pf,
        "pnl": sum(t["realized_pnl"] for t in trades),
        "exp_r": float(np.mean([t["r_mult"] for t in trades])),
    }


def print_detailed_report(res: Dict[str, Any], oos_cutoff_ts: int):
    print("\n" + "=" * 92)
    print(f"📊 ДЕТАЛЬНЫЙ ОТЧЁТ: {res['label']} (Старт ${res['initial_balance']:.2f})")
    print("=" * 92)
    print(
        f"  Итого Equity (MtM):  ${res['final_equity']:.2f} ({res['roi_pct']:+.1f}%, Net ${res['net_pnl']:+.2f})\n"
        f"  Только закрытые:     ${res['realized_equity']:.2f} (Net ${res['realized_pnl']:+.2f}) | Открытых в конце: {res['open_count']}\n"
        f"  Сделок (закрытых):   {res['total_trades']} (W:{res['wins']} / L:{res['losses']}, WR {res['win_rate']:.1f}%)\n"
        f"  Profit Factor:       {res['profit_factor']:.2f} | Expectancy: {res['expectancy_r']:+.3f}R\n"
        f"  Ср. профит / убыток: ${res['avg_win_usd']:+.2f} ({res['avg_win_r']:+.2f}R) / ${res['avg_loss_usd']:+.2f} ({res['avg_loss_r']:+.2f}R)\n"
        f"  Макс. просадка (DD): {res['max_dd_pct']:.1f}% | Return/DD: {res['calmar']:.2f}x | Ликвидаций: {res['liquidations']}\n"
        f"  Комиссии / Фандинг:  ${res['total_fees']:.2f} / ${res['total_funding']:+.2f} (знак + = уплачено)\n"
        f"  Дни (Плюс / Минус):  {res['green_days']}W / {res['red_days']}L"
    )

    is_tr = [t for t in res["trades"] if t["opened_ts"] < oos_cutoff_ts]
    oos_tr = [t for t in res["trades"] if t["opened_ts"] >= oos_cutoff_ts]
    m_is = _subset_metrics(is_tr)
    m_oos = _subset_metrics(oos_tr)
    print(
        f"\n  Сплит по дате обучения Exit-ML (2026-12-03 21:00 UTC):\n"
        f"    • In-Sample (до 03.12): {m_is['n']:3d} сд. | WR {m_is['wr']:5.1f}% | PF {m_is['pf']:5.2f} | Exp {m_is['exp_r']:+.3f}R | PnL ${m_is['pnl']:+.2f}\n"
        f"    • Pure OOS  (с 03.12):  {m_oos['n']:3d} сд. | WR {m_oos['wr']:5.1f}% | PF {m_oos['pf']:5.2f} | Exp {m_oos['exp_r']:+.3f}R | PnL ${m_oos['pnl']:+.2f}"
    )

    print("\n  Причины выхода:")
    for rsn, cnt in res["exit_reasons"].most_common():
        r_trades = [t for t in res["trades"] if t["reason"] == rsn]
        r_pnl = sum(t["realized_pnl"] for t in r_trades)
        r_avg = float(np.mean([t["r_mult"] for t in r_trades])) if r_trades else 0.0
        print(f"    {rsn:<10s}: {cnt:3d} сд. | Avg {r_avg:+.2f}R | PnL ${r_pnl:+.2f}")

    if res["skip_reasons"]:
        print("\n  Фильтры и ограничения Bitget (сколько сигналов отсеяно):")
        for rsn, cnt in res["skip_reasons"].most_common(8):
            print(f"    {rsn:<32s}: {cnt}")

    # Недельная сводка
    rows = res["daily_rows"]
    if rows:
        print("\n  Недельная разбивка:")
        for w_idx in range(0, len(rows), 7):
            chunk = rows[w_idx : w_idx + 7]
            w_pnl = chunk[-1]["end_eq"] - chunk[0]["start_eq"]
            w_pct = (w_pnl / max(chunk[0]["start_eq"], 1.0)) * 100.0
            w_tr = sum(r["trades"] for r in chunk)
            w_w = sum(r["wins"] for r in chunk)
            w_l = sum(r["losses"] for r in chunk)
            print(
                f"    Неделя {w_idx//7 + 1} ({chunk[0]['date']}..{chunk[-1]['date']}): "
                f"${chunk[0]['start_eq']:.2f} -> ${chunk[-1]['end_eq']:.2f} ({w_pct:+.1f}%, ${w_pnl:+.2f}) | "
                f"{w_tr} сд. ({w_w}W/{w_l}L)"
            )

        print("\n  Посуточная таблица (Europe/Kyiv):")
        print(f"  {'Дата':<12} {'Итог':<6} {'PnL ($)':>10} {'PnL (%)':>9} {'Сделки (W/L)':>14} {'Эквити':>10} {'Откр.':>6}")
        for r in rows:
            tag = "✅" if r["pnl_usd"] >= 0 else "❌"
            wl = f"{r['trades']} ({r['wins']}W/{r['losses']}L)"
            print(
                f"  {r['date']:<12} {tag:<6} {r['pnl_usd']:>+10.2f} {r['pnl_pct']:>+8.1f}% {wl:>14} ${r['end_eq']:>9.2f} {r['open_end']:>6d}"
            )

    if res["trades"]:
        sorted_tr = sorted(res["trades"], key=lambda x: x["realized_pnl"], reverse=True)
        print("\n  Топ-5 лучших сделок:")
        for tr in sorted_tr[:5]:
            dt_in = datetime.datetime.fromtimestamp(tr["opened_ts"], datetime.timezone.utc).strftime("%m-%d %H:%M")
            print(
                f"    {tr['side']:<5} {tr['symbol']:<14} {dt_in} | ML {tr['ml_p']*100:4.1f}% | "
                f"{tr['reason']:<8} | {tr['r_mult']:+.2f}R | ${tr['realized_pnl']:+.2f} (hold {tr['hold_h']}ч)"
            )
        print("  Топ-5 худших сделок:")
        for tr in sorted_tr[-5:][::-1]:
            dt_in = datetime.datetime.fromtimestamp(tr["opened_ts"], datetime.timezone.utc).strftime("%m-%d %H:%M")
            print(
                f"    {tr['side']:<5} {tr['symbol']:<14} {dt_in} | ML {tr['ml_p']*100:4.1f}% | "
                f"{tr['reason']:<8} | {tr['r_mult']:+.2f}R | ${tr['realized_pnl']:+.2f} (hold {tr['hold_h']}ч)"
            )


async def async_main(force_refresh: bool):
    market = await load_or_fetch_market_data(force_refresh=force_refresh)
    pre = precompute_market(market)

    btc_df = pre["btc_df"]
    s_ts, e_ts = pre["start_ts"], pre["end_ts"]
    btc_sub = btc_df[(btc_df["time_s"] >= s_ts) & (btc_df["time_s"] <= e_ts)]
    btc_ret = (float(btc_sub["close"].iloc[-1]) / float(btc_sub["close"].iloc[0]) - 1.0) * 100.0

    s_dt = datetime.datetime.fromtimestamp(s_ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    e_dt = datetime.datetime.fromtimestamp(e_ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    oos_dt = datetime.datetime.fromtimestamp(EXIT_ML_TRAIN_CUTOFF_TS, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    print("\n" + "=" * 92)
    print("🧪 РЕАЛИСТИЧНЫЙ 30-ДНЕВНЫЙ БЭКТЕСТ BITGET USDT-FUTURES (SMART MONEY 1H DUAL-ML v7)")
    print("=" * 92)
    print(f"  Период теста:     {s_dt} -> {e_dt} ({BACKTEST_DAYS} дней, {len(pre['all_ts'])} 1H баров)")
    print(f"  Юниверс Bitget:   {len(market['symbols'])} крипто-перпов (из топ-240 >= $300K/24ч) + BTCUSDT")
    print(f"  Движение BTC:     {btc_ret:+.2f}% (${float(btc_sub['close'].iloc[0]):.0f} -> ${float(btc_sub['close'].iloc[-1]):.0f})")
    print(f"  Граница Pure OOS: после {oos_dt} (Entry-ML обучен 02.12, Exit-ML обучен 03.12)")

    configs = [
        ("1. Live Dual-ML ($100, 4/8/10%+AC)", dict(initial_balance=100.0, use_entry_ml=True, use_exit_ml=True, use_tiered_risk=True, use_anti_chop=True)),
        ("2. Live Dual-ML ($20,  4/8/10%+AC)", dict(initial_balance=20.0,  use_entry_ml=True, use_exit_ml=True, use_tiered_risk=True, use_anti_chop=True)),
        ("3. Консерватив  ($100, Fix 2.0%)",   dict(initial_balance=100.0, use_entry_ml=True, use_exit_ml=True, use_tiered_risk=False, use_anti_chop=False, fixed_risk_pct=0.020)),
        ("4. Entry-ML Only ($100, без ExitML)",dict(initial_balance=100.0, use_entry_ml=True, use_exit_ml=False, use_tiered_risk=True, use_anti_chop=True)),
        ("5. No-ML Baseline ($100, Fix 4.0%)", dict(initial_balance=100.0, use_entry_ml=False, use_exit_ml=False, use_tiered_risk=False, use_anti_chop=False, fixed_risk_pct=0.040)),
    ]

    full_results = []
    oos_results = []
    for name, kw in configs:
        res_full = run_simulation(pre, label=name, **kw)
        res_oos = run_simulation(pre, start_ts=EXIT_ML_TRAIN_CUTOFF_TS, label=f"{name} [Pure OOS]", **kw)
        full_results.append(res_full)
        oos_results.append(res_oos)

    print("\n" + "-" * 106)
    print(f"{'Сценарий (30 дней целиком)':<36} {'Старт':>7} {'Итог':>9} {'ROI':>9} {'Сд.':>5} {'WR':>6} {'PF':>5} {'ExpR':>7} {'MaxDD':>7} {'Комис+Фанд':>11}")
    print("-" * 106)
    for r in full_results:
        costs = r["total_fees"] + r["total_funding"]
        print(
            f"{r['label']:<36} ${r['initial_balance']:>6.0f} ${r['final_equity']:>8.2f} {r['roi_pct']:>+8.1f}% "
            f"{r['total_trades']:>5d} {r['win_rate']:>5.1f}% {r['profit_factor']:>5.2f} {r['expectancy_r']:>+6.3f}R "
            f"{r['max_dd_pct']:>6.1f}% ${costs:>9.2f}"
        )

    print("\n" + "-" * 106)
    print(f"{'Standalone Pure OOS (с 03.12 21:00 UTC)':<36} {'Старт':>7} {'Итог':>9} {'ROI':>9} {'Сд.':>5} {'WR':>6} {'PF':>5} {'ExpR':>7} {'MaxDD':>7} {'Комис+Фанд':>11}")
    print("-" * 106)
    for r in oos_results:
        costs = r["total_fees"] + r["total_funding"]
        print(
            f"{r['label']:<36} ${r['initial_balance']:>6.0f} ${r['final_equity']:>8.2f} {r['roi_pct']:>+8.1f}% "
            f"{r['total_trades']:>5d} {r['win_rate']:>5.1f}% {r['profit_factor']:>5.2f} {r['expectancy_r']:>+6.3f}R "
            f"{r['max_dd_pct']:>6.1f}% ${costs:>9.2f}"
        )

    print_detailed_report(full_results[0], EXIT_ML_TRAIN_CUTOFF_TS)
    print_detailed_report(full_results[1], EXIT_ML_TRAIN_CUTOFF_TS)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="Принудительно перекачать свечи и фандинг с Bitget")
    args = parser.parse_args()
    asyncio.run(async_main(force_refresh=args.refresh))


if __name__ == "__main__":
    main()
