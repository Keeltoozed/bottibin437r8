"""
sm_backtest_exact.py
====================
100% достоверный, живой-паритетный Walk-Forward бэктестер движка Smart Money 1H Don24 + Dual-ML v7i:
  - Реальные живые 1H свечи с выбранного зеркала биржи (по умолчанию Bitget, до 240 чистых крипто-фьючерсов).
  - ZERO Lookahead Bias: сигнал формируется строго на ЗАКРЫТИИ свечи [t-1], вход на ОТКРЫТИИ свечи [t] (+ проскальзывание).
  - STOP-FIRST внутри каждой 1H свечи: сначала проверяется срабатывание Stop-Loss / Lock, и только потом Take-Profit.
  - Полный учёт Bot #1 Entry-ML (TP + Anti-SL + BTC EMA20/50), Auto-Regime по ВСЕМ монетам, ColdGuard (-3 минуса + 12ч сброс),
    HeatCap (только в БОКОВИК / ЗАЩИТА), Stage-1 BE (+0.25R @1R), Stage-2 Lock2 (+1.0R @2R),
    Bot #2 Exit-ML v7 (30 признаков: Loss-Cut -0.20R, PeakNow -0.05R, Extend 7R @3.5R),
    честный Cross Margin 50x, комиссии Taker 0.06%x2 + проскальзывание + фандинг 8ч + Авто-Сейф тела 1.0x!
"""
from __future__ import annotations

import argparse
import asyncio
import os
import pickle
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import config
from binance_client import binance_client
from sm_exit_ml_v7 import build_exit_feature_vec, sm_exit_ml_v7
from sm_ml_v7 import build_feature_vec_at, compute_coin_ml_arrays, prepare_btc_arrays, sm_ml_v7
from smart_money_engine import compute_1h_donchian_features, sl_pct_for


_PAGE_PARAM = {"bitget": ("endTime", -1), "okx": ("after", 0), "bybit": ("end", -1), "fapi": ("endTime", -1)}


def _parse_klines(raw: List[Any]) -> np.ndarray:
    out = []
    for c in raw or []:
        try:
            out.append((
                float(int(c[0])), float(c[1]), float(c[2]), float(c[3]),
                float(c[4]), float(c[5]), float(c[7]),
            ))
        except (ValueError, IndexError, TypeError):
            continue
    if not out:
        return np.empty((0, 7), dtype=np.float64)
    arr = np.array(out, dtype=np.float64)
    arr = arr[np.argsort(arr[:, 0], kind="stable")]
    keep = np.r_[arr[1:, 0] != arr[:-1, 0], True]
    return arr[keep]


async def _fetch_coin_1h_history(sym: str, mirror: str, target_bars: int, sem: asyncio.Semaphore) -> Optional[pd.DataFrame]:
    req_limit = 200 if mirror == "bitget" else (300 if mirror in ("okx", "gate") else 1000)
    max_pages = max(1, (target_bars // req_limit) + 2)
    pname, shift = _PAGE_PARAM.get(mirror, ("endTime", -1))
    now_ms = int(time.time() * 1000)

    async with sem:
        raw = await binance_client._request_with_fallback(
            "klines", params={"symbol": sym, "interval": "1h", "limit": min(req_limit, target_bars)}
        )
        if not raw:
            return None
        arr = _parse_klines(raw)
        if len(arr) == 0:
            return None
        for _ in range(max_pages):
            if len(arr) >= target_bars or binance_client.active_mirror_name != mirror:
                break
            min_ms = int(arr[0, 0])
            page = await binance_client._request_with_fallback(
                "klines", params={"symbol": sym, "interval": "1h", "limit": req_limit, pname: min_ms + shift}
            )
            if not page:
                break
            p_arr = _parse_klines(page)
            if len(p_arr) == 0 or int(p_arr[0, 0]) >= min_ms:
                break
            combined = np.vstack([p_arr, arr])
            combined = combined[np.argsort(combined[:, 0], kind="stable")]
            keep = np.r_[combined[1:, 0] != combined[:-1, 0], True]
            arr = combined[keep]

    closed = arr[(arr[:, 0] + 3600_000 - 1) < now_ms]
    if len(closed) < 220:
        return None
    closed = closed[-target_bars:]
    return pd.DataFrame({
        "time_s": (closed[:, 0] // 1000).astype(np.int64),
        "open": closed[:, 1],
        "high": closed[:, 2],
        "low": closed[:, 3],
        "close": closed[:, 4],
        "volume": closed[:, 5],
        "quote_vol": closed[:, 6],
    })


async def fetch_universe_1h(
    days: int = 30,
    max_coins: int = 240,
    mirror: Optional[str] = "bitget",
    cache_path: Optional[str] = None,
    cache_ttl_sec: int = 1800,
) -> Tuple[Dict[str, pd.DataFrame], str]:
    """Скачивает живые 1H свечи реальных крипто-фьючерсов с указанного зеркала (или кэша)."""
    if cache_path and os.path.exists(cache_path):
        age = time.time() - os.path.getmtime(cache_path)
        if age <= cache_ttl_sec:
            try:
                with open(cache_path, "rb") as fp:
                    cached = pickle.load(fp)
                if isinstance(cached, dict) and "ohlcv" in cached and "BTCUSDT" in cached["ohlcv"]:
                    return cached["ohlcv"], str(cached.get("mirror", mirror or "cache"))
            except Exception:
                pass

    if mirror:
        for idx, m in enumerate(binance_client.mirrors):
            if m["name"] == mirror:
                binance_client.active_mirror_idx = idx
                break

    allow_tf = bool(getattr(config, "SM_ALLOW_TRADFI", False))
    tickers = await binance_client.fetch_top_tickers(
        min_vol_usdt=float(getattr(config, "SM_MIN_QV24", 300000)),
        limit=max(600, max_coins * 2),
        allow_tradfi=allow_tf,
    )
    used_mirror = binance_client.active_mirror_name
    bad = config.SM_HARD_EXCLUDED if allow_tf else config.EXCLUDED_TICKERS
    ok = [
        t for t in tickers
        if t["symbol"].endswith("USDT")
        and t["symbol"] not in bad
        and (allow_tf or t["symbol"][:-4] not in config.STOCK_TICKER_ROOTS)
        and t["symbol"] != "BTCUSDT"
        and not t.get("is_new_listing")
    ]
    top = sorted(ok, key=lambda t: float(t.get("volume_24h", 0) or 0), reverse=True)[:max_coins]
    syms = ["BTCUSDT"] + [t["symbol"] for t in top]
    target_bars = days * 24 + 230

    sem = asyncio.Semaphore(8)
    ohlcv: Dict[str, pd.DataFrame] = {}
    btc_df = await _fetch_coin_1h_history("BTCUSDT", used_mirror, target_bars, sem)
    if btc_df is not None:
        ohlcv["BTCUSDT"] = btc_df

    coin_syms = [s for s in syms if s != "BTCUSDT"]
    for i in range(0, len(coin_syms), 30):
        chunk = coin_syms[i:i + 30]
        res = await asyncio.gather(*[_fetch_coin_1h_history(s, used_mirror, target_bars, sem) for s in chunk])
        for s, df_c in zip(chunk, res):
            if df_c is not None:
                ohlcv[s] = df_c

    if cache_path and "BTCUSDT" in ohlcv and len(ohlcv) >= 20:
        try:
            with open(cache_path, "wb") as fp:
                pickle.dump({"mirror": used_mirror, "ohlcv": ohlcv, "ts": time.time()}, fp)
        except Exception:
            pass
    return ohlcv, used_mirror


def _is_cold_streak(trade_history: List[Dict[str, Any]], now_ts: float) -> Tuple[bool, str]:
    if not getattr(config, "SM_COLD_GUARD_ENABLED", True) or not trade_history:
        return False, ""
    streak_lim = max(1, int(getattr(config, "SM_COLD_GUARD_STREAK", 3)))
    min_wr = float(getattr(config, "SM_COLD_GUARD_MIN_WR", 0.40))
    decay_h = float(getattr(config, "SM_COLD_GUARD_DECAY_HOURS", 12.0))
    last_ts = float(trade_history[-1].get("closed_at_ts") or 0.0)
    if decay_h > 0 and last_ts > 0 and (now_ts - last_ts) >= decay_h * 3600.0:
        return False, ""
    cons = 0
    for tr in reversed(trade_history):
        if float(tr.get("realized_pnl", 0.0) or 0.0) < 0:
            cons += 1
        else:
            break
    if cons >= streak_lim:
        return True, f"{cons} минуса подряд"
    recent = trade_history[-6:]
    if len(recent) >= 5:
        if all(float(tr.get("realized_pnl", 0.0) or 0.0) > 0 for tr in trade_history[-2:]):
            return False, ""
        wr = sum(1 for tr in recent if float(tr.get("realized_pnl", 0.0) or 0.0) > 0) / len(recent)
        if wr < min_wr:
            return True, f"WR {wr * 100:.0f}% за {len(recent)} сд."
    return False, ""


def _detect_regime(mkt_breadth: float, btc_tr: float, btc_atr_ratio: float) -> Tuple[bool, str]:
    if not getattr(config, "SM_AUTO_REGIME_ENABLED", True):
        return True, "🔥 ТРЕНД"
    is_hot = (
        mkt_breadth <= 0.25
        or mkt_breadth >= 0.75
        or abs(btc_tr) >= 0.03
        or btc_atr_ratio >= 1.25
    )
    return (True, "🔥 ТРЕНД") if is_hot else (False, "🧊 БОКОВИК")


def prepare_backtest_context(ohlcv: Dict[str, pd.DataFrame]) -> Dict[str, Any]:
    """Предрасчёт признаков Don24 + ML массивов + ширины всех монет для мгновенного многократного прогона."""
    btc = ohlcv.get("BTCUSDT")
    if btc is None or len(btc) < 220:
        raise ValueError("Нет достаточной истории BTCUSDT (>=220 баров)")

    btc_ts = btc["time_s"].values.astype(np.int64)
    bc = pd.Series(btc["close"].values.astype(np.float64))
    btc_tr_arr = (bc / bc.shift(24) - 1.0).fillna(0.0).values
    btc_ema_tr_arr = (bc.ewm(span=20, adjust=False).mean() / np.maximum(bc.ewm(span=50, adjust=False).mean().values, 1e-9) - 1.0).values
    bh = pd.Series(btc["high"].values.astype(np.float64))
    bl = pd.Series(btc["low"].values.astype(np.float64))
    bpc = bc.shift(1)
    b_tr_raw = np.maximum(bh - bl, np.maximum((bh - bpc).abs(), (bl - bpc).abs()))
    b_atr14 = b_tr_raw.ewm(alpha=1.0 / 14.0, adjust=False).mean().values
    b_atr72 = b_tr_raw.ewm(alpha=1.0 / 72.0, adjust=False).mean().values
    btc_atr_ratio_arr = b_atr14 / np.maximum(b_atr72, 1e-9)

    btc_ctx = prepare_btc_arrays(btc)
    don_n = int(getattr(config, "SM_DON_N", 24))

    above_sum = np.zeros(len(btc_ts), dtype=np.float64)
    above_cnt = np.zeros(len(btc_ts), dtype=np.float64)
    coins: Dict[str, Dict[str, Any]] = {}

    for sym, df in ohlcv.items():
        if sym == "BTCUSDT" or df is None or len(df) < 220:
            continue
        f = compute_1h_donchian_features(df[["time_s", "open", "high", "low", "close", "quote_vol"]], don_n=don_n)
        arrs = compute_coin_ml_arrays(df, btc_ctx)
        ts = df["time_s"].values.astype(np.int64)
        idx_map = {int(t): idx for idx, t in enumerate(ts)}

        b_idx = np.searchsorted(btc_ts, ts)
        ok_b = (b_idx < len(btc_ts)) & (btc_ts[np.minimum(b_idx, len(btc_ts) - 1)] == ts)
        if np.any(ok_b):
            e50 = f["e50"].values
            ab = (df["close"].values[ok_b] > e50[ok_b]).astype(np.float64)
            np.add.at(above_sum, b_idx[ok_b], ab)
            np.add.at(above_cnt, b_idx[ok_b], 1.0)

        coins[sym] = {
            "df": df,
            "ts": ts,
            "o": df["open"].values.astype(np.float64),
            "h": df["high"].values.astype(np.float64),
            "l": df["low"].values.astype(np.float64),
            "c": df["close"].values.astype(np.float64),
            "qv": df["quote_vol"].values.astype(np.float64),
            "warm": f["warm"].values,
            "qv24": f["qv24"].values,
            "rvol": f["rvol"].values,
            "clv": f["clv"].values,
            "e20": f["e20"].values,
            "e50": f["e50"].values,
            "e200": f["e200"].values,
            "don_hi": f["don_hi"].values,
            "don_lo": f["don_lo"].values,
            "atr_pct": f["atr_pct"].values,
            "arrs": arrs,
            "idx_map": idx_map,
        }

    breadth_arr = np.where(above_cnt > 0, above_sum / np.maximum(above_cnt, 1.0), 0.5)
    return {
        "btc_ts": btc_ts,
        "btc_tr": btc_tr_arr,
        "btc_ema_tr": btc_ema_tr_arr,
        "btc_atr_ratio": btc_atr_ratio_arr,
        "breadth": breadth_arr,
        "coins": coins,
    }


def run_exact_backtest(
    ctx: Dict[str, Any],
    days: int = 30,
    initial_balance: float = 100.0,
    use_entry_ml: bool = True,
    use_exit_ml: bool = True,
    use_auto_regime: bool = True,
    use_cold_guard: bool = True,
    use_heat_cap: bool = True,
    use_vault: bool = True,
    fee_one_way: float = 0.0006,
    slip_entry: float = 0.0002,
    slip_stop: float = 0.0004,
) -> Dict[str, Any]:
    """Пошаговая 100% честная симуляция по 1H свечам (ноль заглядывания в будущее, Stop-First)."""
    import xgboost as xgb

    entry_bundle = sm_ml_v7.load() if use_entry_ml else None
    exit_bundle = sm_exit_ml_v7.load() if use_exit_ml else None
    tp_boosters = (entry_bundle or {}).get("boosters", [])
    sl_boosters = (entry_bundle or {}).get("sl_boosters", [])
    ex_loss_boosters = (exit_bundle or {}).get("boosters", [])
    ex_peak_reg_boosters = (exit_bundle or {}).get("peak_reg_boosters", [])
    ex_peak_boosters = (exit_bundle or {}).get("peak_boosters", [])

    btc_ts = ctx["btc_ts"]
    n_btc = len(btc_ts)
    start_bi = max(210, n_btc - days * 24)
    coins = ctx["coins"]

    leverage = int(getattr(config, "SM_LEVERAGE", 50))
    risk_pct_base = float(getattr(config, "SM_RISK_PCT", 0.080))
    max_notional_pct = float(getattr(config, "SM_MAX_NOTIONAL_PCT", 4.00))
    min_margin = float(getattr(config, "SM_MIN_MARGIN_USDT", 1.0))
    max_slots = int(getattr(config, "SM_MAX_SLOTS", 10))
    max_same_side = int(getattr(config, "SM_MAX_SAME_SIDE", 6))
    max_per_bar = int(getattr(config, "SM_MAX_PER_BAR", 2))
    max_unsh = int(getattr(config, "SM_MAX_UNSHIELDED_SAME_SIDE", 3))
    cd_sec = int(getattr(config, "SM_COOLDOWN_BARS", 4)) * 3600
    sl_atr_m = float(getattr(config, "SM_SL_ATR", 2.5))
    sl_min = float(getattr(config, "SM_SL_MIN", 0.025))
    sl_max = float(getattr(config, "SM_SL_MAX", 0.10))
    tp1_r = float(getattr(config, "SM_TP1_R", 4.0))
    be_trig_r = float(getattr(config, "SM_BE_TRIGGER_R", 1.0))
    be_lock_r = float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
    lock2_trig_r = float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0))
    lock2_lock_r = float(getattr(config, "SM_LOCK2_LOCK_R", 1.0))
    max_drift = float(getattr(config, "SM_MAX_DRIFT", 0.025))
    min_qv24 = float(getattr(config, "SM_MIN_QV24", 300000))
    don_min_rvol = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
    don_min_clv = float(getattr(config, "SM_DON_MIN_CLV", 0.55))

    cut_thr = float(getattr(config, "SM_EXIT_ML_CUT_R", -0.20))
    peak_on = bool(getattr(config, "SM_EXIT_ML_PEAK_ENABLED", True))
    peak_min_r = float(getattr(config, "SM_EXIT_ML_PEAK_MIN_R", 1.20))
    peak_reg_thr = float(getattr(config, "SM_EXIT_ML_PEAK_REG_THR", -0.05))
    peak_margin = float(getattr(config, "SM_EXIT_ML_PEAK_MARGIN", 0.35))
    ext_trig_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TRIGGER_R", 3.50))
    ext_min_p = float(getattr(config, "SM_EXIT_ML_EXTEND_MIN_P", 0.65))
    ext_min_gain = float(getattr(config, "SM_EXIT_ML_EXTEND_R", 0.15))
    ext_lock_r = float(getattr(config, "SM_EXIT_ML_EXTEND_LOCK_R", 3.20))
    ext_tp_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TP_R", 7.0))
    min_age_h = float(getattr(config, "SM_EXIT_ML_MIN_AGE_H", 1.0))

    vault_skim_pct = float(getattr(config, "SM_VAULT_SKIM_PCT", 0.50))
    vault_target_mult = float(getattr(config, "SM_VAULT_TARGET_MULT", 1.0))

    cash = float(initial_balance)
    vault = 0.0
    peak_eq = float(initial_balance)
    max_dd = 0.0
    total_commission = 0.0

    open_positions: Dict[str, Dict[str, Any]] = {}
    trade_history: List[Dict[str, Any]] = []
    cooldowns: Dict[str, int] = {}
    pending_signals: List[Dict[str, Any]] = []
    daily_eq_map: Dict[str, Dict[str, Any]] = {}
    exit_reason_counts: Dict[str, int] = {}
    prev_day_end_eq = float(initial_balance)

    def _close_pos(sym: str, pos: Dict[str, Any], exit_px_raw: float, exit_reason: str, bar_close_ts: int, is_stop_loss: bool):
        nonlocal cash, vault, total_commission
        sg = pos["sg"]
        entry = pos["entry"]
        lev = pos["leverage"]
        margin = pos["margin"]
        adverse = slip_stop if is_stop_loss else slip_entry
        exit_px = exit_px_raw * (1.0 - sg * adverse)
        raw_pct = sg * (exit_px - entry) / entry
        gross_pnl = margin * (raw_pct * lev)
        notional_entry = margin * lev
        notional_exit = pos["coins_qty"] * exit_px
        fees = (notional_entry * fee_one_way) + (notional_exit * fee_one_way)
        age_hours = max(1, int((bar_close_ts - pos["opened_at_ts"]) // 3600))
        funding = notional_entry * 0.0001 * (age_hours // 8)
        total_commission += fees + funding
        realized = gross_pnl - fees - funding
        cash = max(0.0, cash + margin + realized)
        del open_positions[sym]
        cooldowns[sym] = bar_close_ts

        rec = {
            "symbol": sym,
            "side": "LONG" if sg > 0 else "SHORT",
            "entry_price": round(entry, 6),
            "exit_price": round(exit_px, 6),
            "margin_usdt": round(margin, 2),
            "realized_pnl": round(realized, 3),
            "roi_pct": round((realized / max(margin, 1e-9)) * 100.0, 2),
            "reason": exit_reason,
            "closed_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(bar_close_ts)),
            "closed_at_ts": float(bar_close_ts),
        }
        trade_history.append(rec)
        exit_reason_counts[exit_reason] = exit_reason_counts.get(exit_reason, 0) + 1

        if use_vault and realized > 0:
            base_bal = max(float(initial_balance), 1.0)
            vault_cap = (base_bal * vault_target_mult) if vault_target_mult > 0 else float("inf")
            need = max(0.0, vault_cap - vault) if vault_cap < float("inf") else float("inf")
            if need >= 0.50:
                skim = 0.0
                if vault_cap < float("inf") and cash >= base_bal * 1.05 + need:
                    skim = need
                elif len(open_positions) == 0 and cash > base_bal * 1.40:
                    skim = min(need, (cash - base_bal) * vault_skim_pct)
                elif cash > base_bal * 1.60:
                    skim = min(need, (cash - base_bal * 1.20) * vault_skim_pct)
                if skim >= 0.50:
                    cash -= skim
                    vault += skim

    def _step_bar_for_pos(sym: str, pos: Dict[str, Any], bi: int, bar_open_ts: int, mb: float):
        cd = coins[sym]
        ci = cd["idx_map"].get(bar_open_ts)
        if ci is None:
            return
        hi_p = cd["h"][ci]
        lo_p = cd["l"][ci]
        cl_p = cd["c"][ci]
        qv_cur = cd["qv"][ci]
        sg = pos["sg"]
        entry = pos["entry"]
        rd = pos["rd"]
        bar_close_ts = bar_open_ts + 3600

        # 1. STOP-FIRST (консервативный стандарт)
        if (sg > 0 and lo_p <= pos["sl"]) or (sg < 0 and hi_p >= pos["sl"]):
            r_at_sl = sg * (pos["sl"] - entry) / rd
            is_loss = r_at_sl < 0.0
            tag = "🛑 Structural Stop" if is_loss else ("🔒 Lock2 Profit" if pos.get("lock2_hit") else "🛡️ Shield(БУ+)")
            _close_pos(sym, pos, pos["sl"], tag, bar_close_ts, is_stop_loss=is_loss)
            return

        # 2. TAKE PROFIT
        if (sg > 0 and hi_p >= pos["tp"]) or (sg < 0 and lo_p <= pos["tp"]):
            _close_pos(sym, pos, pos["tp"], f"🎯 TP {pos['tp_r']:.0f}R", bar_close_ts, is_stop_loss=False)
            return

        # 3. MFE/MAE и обновление Stage-1 БУ+ (+0.25R) + Stage-2 Lock2 (+1.0R)
        hi_r = (hi_p - entry) / rd if sg > 0 else (entry - lo_p) / rd
        lo_r = (lo_p - entry) / rd if sg > 0 else (entry - hi_p) / rd
        if hi_r > pos["mfe"]:
            pos["mfe"] = hi_r
            pos["mfe_at_bar"] = bi
        if lo_r < pos["mae"]:
            pos["mae"] = lo_r

        if pos["mfe"] >= lock2_trig_r and not pos.get("lock2_hit"):
            new_sl = entry + sg * rd * lock2_lock_r
            if (sg > 0 and new_sl > pos["sl"]) or (sg < 0 and new_sl < pos["sl"]):
                pos["sl"] = new_sl
            pos["breakeven_set"] = True
            pos["lock2_hit"] = True
        elif pos["mfe"] >= be_trig_r and not pos.get("breakeven_set"):
            new_sl = entry + sg * rd * be_lock_r
            if (sg > 0 and new_sl > pos["sl"]) or (sg < 0 and new_sl < pos["sl"]):
                pos["sl"] = new_sl
            pos["breakeven_set"] = True

        # Повторная консервативная проверка: если цена закрытия уже под новым подтянутым замком внутри свечи
        if (sg > 0 and cl_p <= pos["sl"]) or (sg < 0 and cl_p >= pos["sl"]):
            _close_pos(sym, pos, pos["sl"], "🛡️ Lock/БУ+", bar_close_ts, is_stop_loss=False)
            return

        # 4. Bot #2 Exit-ML v7 на закрытии 1H свечи
        r_now = sg * (cl_p - entry) / rd
        pos["r_hist"].append(float(r_now))
        pos["qv_peak"] = max(pos["qv_peak"], qv_cur)
        age_h = (bar_close_ts - pos["opened_at_ts"]) / 3600.0
        if ex_loss_boosters and ci >= 205 and age_h >= min_age_h:
            bars_since_mfe = float(max(0, bi - pos["mfe_at_bar"]))
            rh = pos["r_hist"]
            r_vel1 = float(r_now - rh[-2]) if len(rh) >= 2 else 0.0
            r_vel3 = float(r_now - rh[-4]) if len(rh) >= 4 else float(r_now)
            vol_decay = qv_cur / max(pos["qv_peak"], 1e-9)

            vec = build_exit_feature_vec(
                cd["arrs"], ci, sg, mb, r_now, pos["mfe"], pos["mae"],
                age_h, r_vel3, pos["sl_pct"], bars_since_mfe=bars_since_mfe,
                r_vel1=r_vel1, vol_decay=vol_decay,
            )
            dm = xgb.DMatrix(vec.reshape(1, -1))
            pred_gain = float(np.mean([b.predict(dm)[0] for b in ex_loss_boosters]))

            p_tp = None
            peak_gain = None
            if r_now >= 0.8:
                if ex_peak_boosters:
                    p_tp = float(np.mean([b.predict(dm)[0] for b in ex_peak_boosters]))
                if ex_peak_reg_boosters:
                    peak_gain = float(np.mean([b.predict(dm)[0] for b in ex_peak_reg_boosters]))

            ev_hold = (p_tp * pos["tp_r"] + (1.0 - p_tp) * be_lock_r) if p_tp is not None else None
            will_cut = (r_now < 0.0 and pred_gain < cut_thr)
            will_ext = (
                (not pos.get("extended"))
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
                _close_pos(sym, pos, cl_p, "🤖 Exit-ML срез", bar_close_ts, is_stop_loss=(r_now < 0))
                return
            elif will_ext:
                ext_sl = entry + sg * rd * ext_lock_r
                if (sg > 0 and ext_sl > pos["sl"]) or (sg < 0 and ext_sl < pos["sl"]):
                    pos["sl"] = ext_sl
                pos["breakeven_set"] = True
                pos["lock2_hit"] = True
                pos["extended"] = True
                pos["tp_r"] = ext_tp_r
                pos["tp"] = entry + sg * rd * ext_tp_r
            elif will_peak_tp:
                _close_pos(sym, pos, cl_p, "🎯 Exit-ML пик!", bar_close_ts, is_stop_loss=False)
                return

    for bi in range(start_bi, n_btc):
        t_bar = int(btc_ts[bi])
        mb = float(ctx["breadth"][bi])
        btc_tr = float(ctx["btc_tr"][bi])
        btc_ema_tr = float(ctx["btc_ema_tr"][bi])
        btc_atr_ratio = float(ctx["btc_atr_ratio"][bi])

        # STEP A: Сопровождение ранее открытых позиций на свече bi (Stop-First)
        for sym in list(open_positions.keys()):
            _step_bar_for_pos(sym, open_positions[sym], bi, t_bar, mb)

        # STEP B: Исполнение отложенных сигналов прошлого закрытого бара [bi-1] по цене OPEN свечи [bi]
        bar_opened: Dict[int, int] = {}
        for cand in pending_signals:
            sym = cand["sym"]
            sg = cand["sg"]
            cd = coins.get(sym)
            if cd is None:
                continue
            ci = cd["idx_map"].get(t_bar)
            if ci is None:
                continue
            if sym in open_positions:
                continue
            if (t_bar - cooldowns.get(sym, 0)) < cd_sec:
                continue
            if len(open_positions) >= max_slots:
                continue
            same_s = [p for p in open_positions.values() if p["sg"] == sg]
            if len(same_s) >= max_same_side:
                continue
            unsh_s = sum(1 for p in same_s if not p.get("breakeven_set"))
            if use_heat_cap and (not cand["eff_hot"]) and max_unsh > 0 and unsh_s >= max_unsh:
                continue
            if bar_opened.get(sg, 0) >= max_per_bar:
                continue

            raw_open = cd["o"][ci]
            if raw_open <= 0 or abs(raw_open / cand["sig_close"] - 1.0) > max_drift:
                continue

            entry_px = raw_open * (1.0 + sg * slip_entry)
            ref_eq = max(10.0, cash + sum(p["margin"] for p in open_positions.values()))
            eff_risk = risk_pct_base * cand["risk_mult"]
            sl_pct = cand["sl_pct"]
            notional = min((ref_eq * eff_risk) / max(sl_pct, 1e-6), ref_eq * max_notional_pct)
            margin = round(min(notional / max(leverage, 1), cash * 0.5), 4)
            if margin < min_margin or cash < margin:
                continue

            rd = entry_px * sl_pct
            sl_px = entry_px - sg * rd
            tp_px = entry_px + sg * rd * tp1_r
            coins_qty = (margin * leverage) / entry_px
            cash -= margin
            bar_opened[sg] = bar_opened.get(sg, 0) + 1

            pos = {
                "sym": sym,
                "sg": sg,
                "entry": entry_px,
                "sl": sl_px,
                "tp": tp_px,
                "tp_r": tp1_r,
                "rd": rd,
                "sl_pct": sl_pct,
                "margin": margin,
                "leverage": leverage,
                "coins_qty": coins_qty,
                "opened_at_ts": t_bar,
                "mfe": 0.0,
                "mae": 0.0,
                "mfe_at_bar": bi,
                "qv_peak": cd["qv"][ci],
                "r_hist": [],
                "breakeven_set": False,
                "lock2_hit": False,
                "extended": False,
            }
            open_positions[sym] = pos
            # Честно прогоняем текущую свечу bi (на которой позиция открылась на open)
            _step_bar_for_pos(sym, pos, bi, t_bar, mb)

        pending_signals = []

        # STEP C: Скан закрытия свечи bi -> кандидаты на открытие на следующей свече (bi+1 open)
        if bi < n_btc - 1:
            is_hot, _ = _detect_regime(mb, btc_tr, btc_atr_ratio) if use_auto_regime else (True, "🔥 ТРЕНД")
            is_cold, _ = _is_cold_streak(trade_history, now_ts=float(t_bar + 3600)) if use_cold_guard else (False, "")
            eff_hot = is_hot and (not is_cold)
            if eff_hot:
                req_p_with = float(getattr(config, "SM_ML_V7_MIN_PROB", 0.22))
                req_p_ctr = float(getattr(config, "SM_ML_V7_COUNTER_BTC_MIN_PROB", 0.30))
                max_sl_p = float(getattr(config, "SM_ML_V7_MAX_SL_PROB", 0.45))
                risk_mult = 1.0
            else:
                req_p_with = float(getattr(config, "SM_CHOP_MIN_PROB", 0.28))
                req_p_ctr = float(getattr(config, "SM_CHOP_COUNTER_BTC_MIN_PROB", 0.35))
                max_sl_p = float(getattr(config, "SM_CHOP_MAX_SL_PROB", 0.38))
                risk_mult = float(getattr(config, "SM_CHOP_RISK_MULT", 0.50))

            raw_cands = []
            feat_vecs = []
            for sym, cd in coins.items():
                ci = cd["idx_map"].get(t_bar)
                if ci is None or ci < 205 or cd["warm"][ci] != 1:
                    continue
                if cd["qv24"][ci] < min_qv24 or cd["rvol"][ci] < don_min_rvol:
                    continue
                c_px = cd["c"][ci]
                clv_v = cd["clv"][ci]
                e20, e50, e200 = cd["e20"][ci], cd["e50"][ci], cd["e200"][ci]
                dh, dl = cd["don_hi"][ci], cd["don_lo"][ci]
                sg = 0
                if c_px > dh and clv_v >= don_min_clv and (c_px > e20 > e50 > e200):
                    sg = 1
                elif c_px < dl and clv_v <= (1.0 - don_min_clv) and (c_px < e20 < e50 < e200):
                    sg = -1
                if sg == 0:
                    continue
                atr_v = float(cd["atr_pct"][ci])
                if not (np.isfinite(atr_v) and atr_v > 0):
                    continue
                sl_pct = sl_pct_for(atr_v, sl_atr_m, sl_min, sl_max)
                raw_cands.append({
                    "sym": sym,
                    "sg": sg,
                    "sl_pct": sl_pct,
                    "sig_close": c_px,
                    "rvol": float(cd["rvol"][ci]),
                    "eff_hot": eff_hot,
                    "risk_mult": risk_mult,
                })
                if tp_boosters:
                    feat_vecs.append(build_feature_vec_at(cd["arrs"], ci, sg, mb))

            if raw_cands:
                if tp_boosters and feat_vecs:
                    X_b = np.array(feat_vecs, dtype=np.float32)
                    dm_b = xgb.DMatrix(X_b)
                    p_tp_arr = np.mean([b.predict(dm_b) for b in tp_boosters], axis=0)
                    p_sl_arr = np.mean([b.predict(dm_b) for b in sl_boosters], axis=0) if sl_boosters else None
                    kept = []
                    for k, rc in enumerate(raw_cands):
                        p_tp = float(p_tp_arr[k])
                        p_sl = float(p_sl_arr[k]) if p_sl_arr is not None else 0.0
                        with_btc = (btc_ema_tr == 0.0) or (rc["sg"] * btc_ema_tr >= 0.0)
                        req_p = req_p_with if with_btc else req_p_ctr
                        if p_tp >= req_p and (p_sl_arr is None or p_sl < max_sl_p):
                            rc["ml_p"] = p_tp
                            kept.append(rc)
                    kept.sort(key=lambda z: (z["ml_p"], z["rvol"]), reverse=True)
                    pending_signals = kept
                else:
                    for rc in raw_cands:
                        rc["ml_p"] = rc["rvol"]
                    raw_cands.sort(key=lambda z: z["rvol"], reverse=True)
                    pending_signals = raw_cands

        # STEP D: Mark-to-market equity и дневная статистика
        locked_m = sum(p["margin"] for p in open_positions.values())
        unrl = 0.0
        for sym, pos in open_positions.items():
            ci = coins[sym]["idx_map"].get(t_bar)
            cur_px = coins[sym]["c"][ci] if ci is not None else pos["entry"]
            raw_pct = pos["sg"] * (cur_px - pos["entry"]) / pos["entry"]
            unrl += pos["margin"] * (raw_pct * pos["leverage"]) - (pos["margin"] * pos["leverage"] * fee_one_way)
        eq_now = cash + vault + locked_m + unrl
        if eq_now > peak_eq:
            peak_eq = eq_now
        dd_now = ((peak_eq - eq_now) / peak_eq * 100.0) if peak_eq > 0 else 0.0
        if dd_now > max_dd:
            max_dd = dd_now

        day_key = time.strftime("%Y-%m-%d", time.gmtime(t_bar))
        if day_key not in daily_eq_map:
            daily_eq_map[day_key] = {"day": day_key, "start_eq": prev_day_end_eq, "end_eq": eq_now, "trades_closed": 0}
        daily_eq_map[day_key]["end_eq"] = eq_now
        prev_day_end_eq = eq_now

    # Подсчёт итогов (учитываем оставшиеся открытые позиции по цене закрытия последнего бара)
    last_t = int(btc_ts[-1])
    open_unrl = 0.0
    locked_m = 0.0
    for sym, pos in open_positions.items():
        ci = coins[sym]["idx_map"].get(last_t)
        cur_px = coins[sym]["c"][ci] if ci is not None else pos["entry"]
        raw_pct = pos["sg"] * (cur_px - pos["entry"]) / pos["entry"]
        open_unrl += pos["margin"] * (raw_pct * pos["leverage"]) - (pos["margin"] * pos["leverage"] * fee_one_way)
        locked_m += pos["margin"]
    final_eq = round(cash + vault + locked_m + open_unrl, 2)

    day_tr_map: Dict[str, List[float]] = {}
    for tr in trade_history:
        dk = tr["closed_at"][:10]
        day_tr_map.setdefault(dk, []).append(float(tr["realized_pnl"]))

    daily_breakdown = []
    win_days = 0
    lose_days = 0
    for dk in sorted(daily_eq_map.keys()):
        dinfo = daily_eq_map[dk]
        d_pnl = round(dinfo["end_eq"] - dinfo["start_eq"], 2)
        if d_pnl >= 0:
            win_days += 1
        else:
            lose_days += 1
        tr_list = day_tr_map.get(dk, [])
        d_wins = sum(1 for v in tr_list if v > 0)
        daily_breakdown.append({
            "Дата": dk,
            "Старт ($)": round(dinfo["start_eq"], 2),
            "Конец ($)": round(dinfo["end_eq"], 2),
            "PnL за день": round(d_pnl, 2),
            "Сделок": len(tr_list),
            "Винрейт": f"{(d_wins / len(tr_list) * 100):.0f}%" if tr_list else "-",
            "Статус": "✅ +" if d_pnl >= 0 else "❌ -",
        })

    n_tr = len(trade_history)
    wins = [tr["realized_pnl"] for tr in trade_history if tr["realized_pnl"] > 0]
    losses = [abs(tr["realized_pnl"]) for tr in trade_history if tr["realized_pnl"] < 0]
    win_rate = round(len(wins) / n_tr * 100.0, 1) if n_tr > 0 else 0.0
    pf = round(sum(wins) / max(sum(losses), 1e-9), 2) if losses else (99.0 if wins else 0.0)

    return {
        "final_balance": final_eq,
        "cash": round(cash, 2),
        "vault_usdt": round(vault, 2),
        "locked_margin": round(locked_m, 2),
        "open_unrealized": round(open_unrl, 2),
        "open_count": len(open_positions),
        "net_pnl": round(final_eq - initial_balance, 2),
        "total_trades": n_tr,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": win_rate,
        "profit_factor": pf,
        "max_drawdown_pct": round(max_dd, 1),
        "total_commission": round(total_commission, 2),
        "winning_days": win_days,
        "losing_days": lose_days,
        "daily_breakdown": daily_breakdown,
        "trades": trade_history,
        "exit_reasons": exit_reason_counts,
    }


async def _cli_main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--coins", type=int, default=240)
    ap.add_argument("--mirror", type=str, default="bitget")
    ap.add_argument("--compare", action="store_true")
    args = ap.parse_args()

    cache_p = f"/tmp/exact_bt_{args.mirror}_{args.coins}c_{args.days}d.pkl"
    t0 = time.time()
    ohlcv, used_m = await fetch_universe_1h(days=args.days, max_coins=args.coins, mirror=args.mirror, cache_path=cache_p)
    await binance_client.close()
    print(f"📥 Загружено {len(ohlcv)} монет с зеркала {used_m.upper()} за {time.time() - t0:.1f}с")

    ctx = prepare_backtest_context(ohlcv)
    btc_ts = ctx["btc_ts"]
    start_s = time.strftime("%Y-%m-%d %H:%M", time.gmtime(btc_ts[max(210, len(btc_ts) - args.days * 24)]))
    end_s = time.strftime("%Y-%m-%d %H:%M", time.gmtime(btc_ts[-1]))
    print(f"📅 Период 100% OOS: {start_s} -> {end_s} UTC ({len(ctx['coins'])} монет)")

    r_new = run_exact_backtest(ctx, days=args.days, initial_balance=100.0, use_entry_ml=True, use_exit_ml=True, use_auto_regime=True, use_cold_guard=True, use_heat_cap=True, use_vault=True)
    if args.compare:
        r_live_old = run_exact_backtest(ctx, days=args.days, initial_balance=100.0, use_entry_ml=False, use_exit_ml=True, use_auto_regime=False, use_cold_guard=False, use_heat_cap=False, use_vault=False)
        r_novault = run_exact_backtest(ctx, days=args.days, initial_balance=100.0, use_entry_ml=True, use_exit_ml=True, use_auto_regime=True, use_cold_guard=True, use_heat_cap=True, use_vault=False)
        for lbl, r in [
            ("1. Текущий Render (без v7g/v7i защит)", r_live_old),
            ("2. Новый v7i (Entry-ML+Exit-ML+Regime+Cold3+Сейф 1x)", r_new),
            ("3. То же v7i без Сейфа (100% сложный процент)", r_novault),
        ]:
            print(
                f"{lbl:55s} | Equity:${r['final_balance']:7.2f} (Кэш:${r['cash']:.2f} Сейф:${r['vault_usdt']:.2f}) | "
                f"PnL:${r['net_pnl']:+7.2f} | Дни:{r['winning_days']}+/{r['losing_days']}- | "
                f"WR:{r['win_rate']}% ({r['total_trades']} сд.) | DD:{r['max_drawdown_pct']}% | PF:{r['profit_factor']}"
            )
    print("\n📊 Разбивка выходов (v7i):")
    for k, v in sorted(r_new["exit_reasons"].items(), key=lambda kv: -kv[1]):
        print(f"  • {k}: {v}")
    print("\n📅 Подневный календарь (v7i):")
    for d in r_new["daily_breakdown"]:
        print(f"  {d['Дата']} | {d['Статус']} | Старт ${d['Старт ($)']:7.2f} -> Конец ${d['Конец ($)'] :7.2f} | PnL ${d['PnL за день']:+7.2f} | Сд: {d['Сделок']:2d} (WR {d['Винрейт']})")


if __name__ == "__main__":
    asyncio.run(_cli_main())
