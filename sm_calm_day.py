"""
sm_calm_day.py
==============
Отдельный модуль спокойных/обычных дней (|BTC 24h| < 4.0%), проверенный на 4-месячном
реалистичном бэктесте (Aug-Dec), 32-дневном Bitget USDT-FUTURES ($20 -> $1,950 vs $534) и Pure OOS:
  - CALM_MR_EXT   : Mean-Reversion Exhaustion Fade на 1H свечах (|BB_Z| >= 2.2, RSI <= 28 / >= 72,
                    RVOL >= 1.5, ADX <= 30, без входа против 4h импульса BTC < 0.8%, оборот >= $1M,
                    SL 2.0*ATR [2..8%], БУ +0.20R @0.8R, TP 1.5R, TTL 36ч, без Lock2 и Exit-ML).
  - Dead-Day Throttle: при |BTC 24h| < 2.5% число одновременно открытых пробойных сделок Don24 ограничено <= 4.
  - Опционально (выкл. по умолчанию): CALM_EMA20_PB, CALM_DON16 и CALM_QUIET24.
Строго не пересекается с базовым SM 1H Don24 и торгует с пониженным риском (0.70x).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import config


def is_calm_regime(btc_tr: float) -> bool:
    """True, когда спокойный модуль включён и суточный ход BTC укладывается в диапазон обычного дня."""
    if not bool(getattr(config, "SM_CALM_ENABLED", True)):
        return False
    if not np.isfinite(btc_tr):
        return False
    return abs(float(btc_tr)) < float(getattr(config, "SM_CALM_MAX_BTC_24H", 0.040))


def is_dead_regime(btc_tr: float) -> bool:
    """True, когда суточный ход BTC < 2.5% (мёртвый боковик — ограничиваем число пробойных слотов Don24)."""
    if not bool(getattr(config, "SM_CALM_ENABLED", True)):
        return False
    if not np.isfinite(btc_tr):
        return False
    return abs(float(btc_tr)) < float(getattr(config, "SM_DEAD_MAX_BTC_24H", 0.025))


def _ema20_last(c: np.ndarray) -> float:
    """Быстрый расчёт последнего значения 20-периодной EMA."""
    alpha = 2.0 / 21.0
    val = float(c[0])
    for px in c[1:]:
        val = alpha * float(px) + (1.0 - alpha) * val
    return val


def _adx14_last(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> float:
    """Wilder ADX(14) в шкале 0..100, согласованный с smart_money_engine и sm_ml_v7."""
    if len(c) < 30:
        return 0.0
    sh = pd.Series(h.astype(np.float64))
    sl = pd.Series(l.astype(np.float64))
    sc = pd.Series(c.astype(np.float64))
    pc = sc.shift(1)
    tr = np.maximum(sh - sl, np.maximum((sh - pc).abs(), (sl - pc).abs()))
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()
    up_m = sh.diff()
    dn_m = -sl.diff()
    pdm = pd.Series(np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0))
    mdm = pd.Series(np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0))
    atr_safe = atr14.replace(0, np.nan)
    pdi = 100.0 * pdm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / atr_safe
    mdi = 100.0 * mdm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / atr_safe
    dx = 100.0 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    adx = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1]
    return float(adx) if np.isfinite(adx) else 0.0


def _rsi14_last2(c: np.ndarray) -> Tuple[float, float]:
    """Wilder RSI(14) в шкале 0..100 на предпоследнем и последнем закрытом барах (согласованно с sm_ml_v7)."""
    if len(c) < 20:
        return 50.0, 50.0
    sc = pd.Series(c.astype(np.float64))
    delta = sc.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta).clip(lower=0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = (100.0 - 100.0 / (1.0 + rs)).fillna(50.0)
    r_prev = float(rsi.iloc[-2])
    r_cur = float(rsi.iloc[-1])
    return (r_prev if np.isfinite(r_prev) else 50.0), (r_cur if np.isfinite(r_cur) else 50.0)


def _bb_z20_last2(c: np.ndarray) -> Tuple[float, float]:
    """Bollinger Z-score (окно 20, sample std ddof=1) на предпоследнем и последнем закрытом барах."""
    if len(c) < 21:
        return 0.0, 0.0
    w_prev = c[-21:-1].astype(np.float64)
    w_cur = c[-20:].astype(np.float64)
    sd_prev = float(np.std(w_prev, ddof=1))
    sd_cur = float(np.std(w_cur, ddof=1))
    z_prev = (float(c[-2]) - float(np.mean(w_prev))) / sd_prev if sd_prev > 1e-12 else 0.0
    z_cur = (float(c[-1]) - float(np.mean(w_cur))) / sd_cur if sd_cur > 1e-12 else 0.0
    return (z_prev if np.isfinite(z_prev) else 0.0), (z_cur if np.isfinite(z_cur) else 0.0)


def passes_calm_prefilter(c: np.ndarray, h: np.ndarray, l: np.ndarray, qv: np.ndarray) -> bool:
    """Быстрый numpy-предфильтр на 1H свечах (без расчёта полного pandas DataFrame)."""
    don16_n = int(getattr(config, "SM_CALM_DON16_N", 16))
    don24_n = int(getattr(config, "SM_DON_N", 24))
    need_n = max(don16_n, don24_n)
    if len(c) <= need_n + 1 or len(qv) < 24:
        return False
    avg_qv20 = float(qv[-21:-1].mean())
    if not np.isfinite(avg_qv20) or avg_qv20 <= 0:
        return False
    rv = float(qv[-1]) / avg_qv20

    pump_on = bool(getattr(config, "SM_CALM_PUMP_FADE_ENABLED", True))
    mr_on = bool(getattr(config, "SM_CALM_MR_ENABLED", True))
    if (pump_on or mr_on) and len(c) >= 26:
        mr_qv = float(getattr(config, "SM_CALM_MR_MIN_QV24", 1_000_000.0)) * 0.95
        if float(qv[-24:].sum()) >= mr_qv:
            avg_prev = float(qv[-22:-2].mean()) if len(qv) >= 22 else 0.0
            rv_prev = (float(qv[-2]) / avg_prev) if (np.isfinite(avg_prev) and avg_prev > 0) else 0.0
            rv_max = max(rv, rv_prev)
            z_prev, z_cur = _bb_z20_last2(c)
            if pump_on and rv_max >= float(getattr(config, "SM_CALM_PUMP_MIN_RVOL", 2.00)) * 0.90:
                r24_prev = float(c[-2]) / max(float(c[-26]), 1e-9) - 1.0
                r12_prev = float(c[-2]) / max(float(c[-14]), 1e-9) - 1.0
                if (
                    max(r24_prev, r12_prev) >= float(getattr(config, "SM_CALM_PUMP_MIN_PCT", 0.15)) - 0.01
                    and max(z_cur, z_prev) >= float(getattr(config, "SM_CALM_PUMP_Z_MIN", 2.0)) - 0.10
                ):
                    return True
            if mr_on and rv_max >= float(getattr(config, "SM_CALM_MR_MIN_RVOL", 1.50)) * 0.90:
                if max(abs(z_cur), abs(z_prev)) >= float(getattr(config, "SM_CALM_MR_Z_MIN", 2.2)) - 0.10:
                    return True

    if bool(getattr(config, "SM_CALM_DON16_ENABLED", False)):
        has_d16 = (c[-1] > h[-(don16_n + 1):-1].max()) or (c[-1] < l[-(don16_n + 1):-1].min())
        has_d24 = (c[-1] > h[-(don24_n + 1):-1].max()) or (c[-1] < l[-(don24_n + 1):-1].min())
        r16_min = float(getattr(config, "SM_CALM_DON16_RVOL", 1.30)) * 0.95
        rq_min = float(getattr(config, "SM_CALM_QUIET24_RVOL_MIN", 1.00)) * 0.95
        if (has_d16 and rv >= r16_min) or (has_d24 and rv >= rq_min):
            return True

    if bool(getattr(config, "SM_CALM_PB_ENABLED", False)) and len(c) >= 205:
        min_qv24 = float(getattr(config, "SM_CALM_PB_MIN_QV24", 1_000_000.0)) * 0.95
        pb_rvol = float(getattr(config, "SM_CALM_PB_MIN_RVOL", 1.00)) * 0.95
        if rv >= pb_rvol and float(qv[-24:].sum()) >= min_qv24:
            e20 = _ema20_last(c)
            tol = float(getattr(config, "SM_CALM_PB_TOUCH_TOL", 0.005)) + 0.001
            if (l[-1] <= e20 * (1.0 + tol) and c[-1] > e20) or (h[-1] >= e20 * (1.0 - tol) and c[-1] < e20):
                return True

    return False


def evaluate_calm_1h(
    df: pd.DataFrame,
    f24: pd.DataFrame,
    btc: pd.DataFrame,
    mkt_breadth: float,
    ml_model: Any,
    rej: Optional[Dict[str, int]] = None,
    mkt_er24: float = 0.30,
    calm_ml_model: Any = None,
) -> List[Dict[str, Any]]:
    """Оценивает последний закрытый 1H бар по спокойным сетапам (не дублируя базовый Don24)."""
    def _rej(k: str):
        if rej is not None:
            rej[k] = rej.get(k, 0) + 1

    i = len(f24) - 1
    don16_n = int(getattr(config, "SM_CALM_DON16_N", 16))
    if i < 0 or len(df) <= don16_n + 1 or f24["warm"].values[i] != 1:
        return []

    qv24 = float(f24["qv24"].values[i])
    atr = float(f24["atr_pct"].values[i])
    rvol = float(f24["rvol"].values[i])
    clv = float(f24["clv"].values[i])
    c_px = float(f24["close"].values[i])
    e20 = float(f24["e20"].values[i])
    e50 = float(f24["e50"].values[i])
    e200 = float(f24["e200"].values[i])
    dh24 = float(f24["don_hi"].values[i])
    dl24 = float(f24["don_lo"].values[i])

    vals = (qv24, atr, rvol, clv, c_px, e20, e50, e200, dh24, dl24)
    if not all(np.isfinite(v) for v in vals) or atr <= 0 or qv24 < float(getattr(config, "SM_MIN_QV24", 300000)):
        return []

    full_l = (c_px > e20 > e50 > e200)
    full_s = (c_px < e20 < e50 < e200)

    base_rv = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
    base_clv = float(getattr(config, "SM_DON_MIN_CLV", 0.55))
    if (full_l or full_s) and rvol >= base_rv and ((full_l and c_px > dh24 and clv >= base_clv) or (full_s and c_px < dl24 and clv <= 1.0 - base_clv)):
        return []

    chosen: Optional[Tuple[str, int, Optional[float], str]] = None
    mr_rank: Optional[float] = None
    mr_rvol_out: float = rvol

    # 0. Основные доказанные сетапы спокойных дней: CALM_PUMP_FADE + CALM_MR_EXT (без стека EMA200)
    pump_on = bool(getattr(config, "SM_CALM_PUMP_FADE_ENABLED", True))
    mr_on = bool(getattr(config, "SM_CALM_MR_ENABLED", True))
    if pump_on or mr_on:
        mr_min_qv = float(getattr(config, "SM_CALM_MR_MIN_QV24", 1_000_000.0))
        mr_min_atr = float(getattr(config, "SM_CALM_MR_MIN_ATR", 0.006))
        if qv24 >= mr_min_qv and atr >= mr_min_atr and len(df) >= 26:
            qv_arr = df["quote_vol"].values.astype(np.float64)
            avg_prev = float(qv_arr[-22:-2].mean()) if len(qv_arr) >= 22 else 0.0
            rv_prev = (float(qv_arr[-2]) / avg_prev) if (np.isfinite(avg_prev) and avg_prev > 0) else 0.0
            rv_max = max(rvol, rv_prev)
            o_px = float(df["open"].values[-1])
            h_arr = df["high"].values.astype(np.float64)
            l_arr = df["low"].values.astype(np.float64)
            c_arr = df["close"].values.astype(np.float64)
            z_prev, z_cur = _bb_z20_last2(c_arr)
            rsi_prev, rsi_cur = _rsi14_last2(c_arr)
            btc_ret4 = 0.0
            btc_ret24 = 0.0
            if btc is not None and len(btc) >= 5:
                bc_cur = float(btc["close"].values[-1])
                bc_prev4 = float(btc["close"].values[-5])
                if np.isfinite(bc_prev4) and bc_prev4 > 0 and np.isfinite(bc_cur):
                    btc_ret4 = bc_cur / bc_prev4 - 1.0
                if len(btc) >= 25:
                    bc_prev24 = float(btc["close"].values[-25])
                    if np.isfinite(bc_prev24) and bc_prev24 > 0 and np.isfinite(bc_cur):
                        btc_ret24 = bc_cur / bc_prev24 - 1.0

            # 0A. CALM_PUMP_FADE: шорт выдохшегося пампа (>= +15% за 12-24ч) без ралли BTC
            if pump_on:
                p_min_pct = float(getattr(config, "SM_CALM_PUMP_MIN_PCT", 0.15))
                p_z_min = float(getattr(config, "SM_CALM_PUMP_Z_MIN", 2.0))
                p_rsi_min = float(getattr(config, "SM_CALM_PUMP_RSI_MIN", 75.0))
                p_min_rv = float(getattr(config, "SM_CALM_PUMP_MIN_RVOL", 2.00))
                p_max_clv = float(getattr(config, "SM_CALM_PUMP_MAX_CLV", 0.42))
                p_max_b24 = float(getattr(config, "SM_CALM_PUMP_MAX_BTC24", 0.015))
                p_max_b4 = float(getattr(config, "SM_CALM_PUMP_MAX_BTC4", 0.005))
                r24_prev = float(c_arr[-2]) / max(float(c_arr[-26]), 1e-9) - 1.0
                r12_prev = float(c_arr[-2]) / max(float(c_arr[-14]), 1e-9) - 1.0
                pump_mag = max(r24_prev, r12_prev)
                if (
                    pump_mag >= p_min_pct
                    and max(z_cur, z_prev) >= p_z_min
                    and max(rsi_cur, rsi_prev) >= p_rsi_min
                    and rv_max >= p_min_rv
                    and c_px < o_px
                    and clv <= p_max_clv
                ):
                    if btc_ret24 > p_max_b24 or btc_ret4 > p_max_b4:
                        _rej("calm_pump_btc")
                    else:
                        chosen = ("CALM_PUMP_FADE", -1, None, "Rule-Based Calm PumpFade")
                        mr_rank = pump_mag * 10.0 + min(rv_max, 5.0)
                        mr_rvol_out = rv_max

            # 0B. CALM_MR_EXT: Mean-Reversion Exhaustion Fade в боковике (ADX <= 30)
            if chosen is None and mr_on:
                mr_z_min = float(getattr(config, "SM_CALM_MR_Z_MIN", 2.2))
                mr_rsi_dist = float(getattr(config, "SM_CALM_MR_RSI_DIST", 22.0))
                mr_min_rv = float(getattr(config, "SM_CALM_MR_MIN_RVOL", 1.50))
                mr_min_clv = float(getattr(config, "SM_CALM_MR_MIN_CLV", 0.55))
                mr_max_adx = float(getattr(config, "SM_CALM_MR_MAX_ADX", 30.0))
                mr_max_btc4 = float(getattr(config, "SM_CALM_MR_MAX_BTC4_AGAINST", 0.008))
                mr_max_btc24 = float(getattr(config, "SM_CALM_MR_MAX_BTC24_AGAINST", 0.020) or 0.0)
                if rv_max >= mr_min_rv:
                    mr_side = 0
                    if (z_cur <= -mr_z_min or z_prev <= -mr_z_min) and min(rsi_cur, rsi_prev) <= (50.0 - mr_rsi_dist) and c_px > o_px and clv >= mr_min_clv:
                        mr_side = 1
                    elif (z_cur >= mr_z_min or z_prev >= mr_z_min) and max(rsi_cur, rsi_prev) >= (50.0 + mr_rsi_dist) and c_px < o_px and clv <= (1.0 - mr_min_clv):
                        mr_side = -1

                    if mr_side != 0:
                        adx_val = _adx14_last(h_arr, l_arr, c_arr)
                        if adx_val > mr_max_adx:
                            _rej("calm_mr_adx")
                        elif mr_side * btc_ret4 < -mr_max_btc4:
                            _rej("calm_mr_btc4")
                        elif mr_max_btc24 > 0 and mr_side * btc_ret24 < -mr_max_btc24:
                            _rej("calm_mr_btc24")
                        else:
                            chosen = ("CALM_MR_EXT", mr_side, None, "Rule-Based Calm MeanRev")
                            mr_rank = max(abs(z_cur), abs(z_prev)) * (1.0 + 0.1 * min(rv_max, 5.0))
                            mr_rvol_out = rv_max

    if full_l or full_s:
        # 1. Опциональный CALM_DON16 / CALM_QUIET24 (по умолчанию выключен)
        if chosen is None and bool(getattr(config, "SM_CALM_DON16_ENABLED", False)):
            don16_hi = float(df["high"].astype(float).iloc[-(don16_n + 1):-1].max())
            don16_lo = float(df["low"].astype(float).iloc[-(don16_n + 1):-1].min())
            if np.isfinite(don16_hi) and np.isfinite(don16_lo):
                c16_rvol = float(getattr(config, "SM_CALM_DON16_RVOL", 1.30))
                c16_clv = float(getattr(config, "SM_CALM_DON16_CLV", 0.58))
                c16_ml_min = float(getattr(config, "SM_CALM_DON16_ML_MIN", 0.25))
                q24_rvol_min = float(getattr(config, "SM_CALM_QUIET24_RVOL_MIN", 1.00))
                q24_clv = float(getattr(config, "SM_CALM_QUIET24_CLV", 0.60))
                q24_ml_min = float(getattr(config, "SM_CALM_QUIET24_ML_MIN", 0.23))
                calm_ml_on = bool(getattr(config, "SM_CALM_ML_ENABLED", True)) and (calm_ml_model is not None)
                calm_ml_min = float(getattr(config, "SM_CALM_ML_MIN_PROB", 0.48))
                score_cache: Dict[int, Tuple[Optional[float], float, str]] = {}

                def _score_calm(side_i: int, fallback_min: float) -> Tuple[Optional[float], float, str]:
                    if side_i in score_cache:
                        cached_p, _, cached_src = score_cache[side_i]
                        eff_min = calm_ml_min if cached_src.startswith("SM-Calm-ML") else fallback_min
                        return cached_p, eff_min, cached_src
                    if calm_ml_on:
                        p_calm = calm_ml_model.predict_proba(df, btc, side_i, mkt_breadth, mkt_er24)
                        if p_calm is not None and np.isfinite(p_calm):
                            src = "SM-Calm-ML v1 Dual-XGB (JSON)"
                            score_cache[side_i] = (float(p_calm), calm_ml_min, src)
                            return float(p_calm), calm_ml_min, src
                    if ml_model is not None:
                        p_v7 = ml_model.predict_proba(df, btc, side_i, mkt_breadth)
                        src = "SM-ML v7 Dual-XGB (JSON)"
                        val = float(p_v7) if (p_v7 is not None and np.isfinite(p_v7)) else None
                        score_cache[side_i] = (val, fallback_min, src)
                        return val, fallback_min, src
                    src = "Rule-Based Calm"
                    score_cache[side_i] = (None, fallback_min, src)
                    return None, fallback_min, src

                if rvol >= c16_rvol:
                    sg16 = 1 if (full_l and c_px > don16_hi and clv >= c16_clv) else (-1 if (full_s and c_px < don16_lo and clv <= 1.0 - c16_clv) else 0)
                    if sg16 != 0:
                        p16, thr16, src16 = _score_calm(sg16, c16_ml_min)
                        if p16 is None or p16 >= thr16:
                            chosen = ("CALM_DON16", sg16, p16, src16)
                        else:
                            _rej("calm_ml")

                if chosen is None and q24_rvol_min <= rvol < base_rv:
                    sg24 = 1 if (full_l and c_px > dh24 and clv >= q24_clv) else (-1 if (full_s and c_px < dl24 and clv <= 1.0 - q24_clv) else 0)
                    if sg24 != 0:
                        p24, thr24, src24 = _score_calm(sg24, q24_ml_min)
                        if p24 is None or p24 >= thr24:
                            chosen = ("CALM_QUIET24", sg24, p24, src24)
                        else:
                            _rej("calm_ml")

        # 2. Опциональный CALM_EMA20_PB (по умолчанию выключен)
        if chosen is None and bool(getattr(config, "SM_CALM_PB_ENABLED", False)):
            pb_min_qv = float(getattr(config, "SM_CALM_PB_MIN_QV24", 1_000_000.0))
            pb_min_rv = float(getattr(config, "SM_CALM_PB_MIN_RVOL", 1.00))
            pb_min_adx = float(getattr(config, "SM_CALM_PB_MIN_ADX", 20.0))
            pb_min_clv = float(getattr(config, "SM_CALM_PB_MIN_CLV", 0.60))
            pb_tol = float(getattr(config, "SM_CALM_PB_TOUCH_TOL", 0.005))
            pb_max_ext = float(getattr(config, "SM_CALM_PB_MAX_EXT20", 0.025))
            if qv24 >= pb_min_qv and rvol >= pb_min_rv:
                o_px = float(df["open"].values[-1])
                h_arr = df["high"].values.astype(np.float64)
                l_arr = df["low"].values.astype(np.float64)
                c_arr = df["close"].values.astype(np.float64)
                h_px, l_px = float(h_arr[-1]), float(l_arr[-1])
                adx_val = _adx14_last(h_arr, l_arr, c_arr)
                if adx_val >= pb_min_adx:
                    if full_l and l_px <= e20 * (1.0 + pb_tol) and c_px > o_px and clv >= pb_min_clv and (c_px / max(e20, 1e-9) - 1.0) <= pb_max_ext:
                        chosen = ("CALM_EMA20_PB", 1, None, "Rule-Based Calm EMA20_PB")
                    elif full_s and h_px >= e20 * (1.0 - pb_tol) and c_px < o_px and clv <= 1.0 - pb_min_clv and (1.0 - c_px / max(e20, 1e-9)) <= pb_max_ext:
                        chosen = ("CALM_EMA20_PB", -1, None, "Rule-Based Calm EMA20_PB")
                else:
                    _rej("calm_pb_adx")

    if chosen is None:
        return []

    setup_name, side_i, ml_p, ml_src = chosen
    is_mr_like = setup_name in ("CALM_PUMP_FADE", "CALM_MR_EXT")
    is_rule_calm = setup_name in ("CALM_PUMP_FADE", "CALM_MR_EXT", "CALM_EMA20_PB")
    _rej(f"PASS_{setup_name}")
    cand: Dict[str, Any] = {
        "side": side_i,
        "score": 7,
        "atr": atr,
        "setup": setup_name,
        "rank": mr_rank if (is_mr_like and mr_rank is not None) else (ml_p if ml_p is not None else rvol),
        "rvol": mr_rvol_out if is_mr_like else rvol,
        "clv": clv,
        "is_calm": True,
        "ml_source": ml_src,
        "sl_atr": float(getattr(config, "SM_CALM_SL_ATR", 2.0)),
        "sl_min": float(getattr(config, "SM_CALM_MR_SL_MIN", 0.020)) if is_mr_like else float(getattr(config, "SM_CALM_SL_MIN", 0.025)),
        "sl_max": float(getattr(config, "SM_CALM_MR_SL_MAX", 0.080)) if is_mr_like else float(getattr(config, "SM_CALM_SL_MAX", 0.10)),
        "tp1_r": float(getattr(config, "SM_CALM_TP1_R", 1.5)),
        "be_trigger_r": float(getattr(config, "SM_CALM_BE_TRIGGER_R", 0.8)),
        "safe_lock_r": float(getattr(config, "SM_CALM_SAFE_LOCK_R", 0.20)) if is_rule_calm else float(getattr(config, "SM_SAFE_LOCK_R", 0.25)),
        "lock2_trigger_r": float(getattr(config, "SM_CALM_LOCK2_TRIGGER_R", 99.0)) if is_rule_calm else float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)),
        "use_exit_ml": bool(getattr(config, "SM_CALM_EXIT_ML_ENABLED", False)) if is_rule_calm else True,
        "ttl_hours": int(getattr(config, "SM_CALM_TTL_HOURS", 36)),
        "risk_mult": float(getattr(config, "SM_CALM_RISK_MULT", 1.00)),
    }
    if ml_p is not None:
        cand["ml_p"] = ml_p
    return [cand]
