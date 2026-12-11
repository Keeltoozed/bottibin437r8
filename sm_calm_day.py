"""
sm_calm_day.py
==============
Отдельный модуль спокойных/обычных дней (|BTC 24h| < 4.0%), проверенный на 30-дневном
реалистичном бэктесте Bitget USDT-FUTURES ($20 -> $1,081 vs $416 Base, DD 42.2% vs 53.1%):
  - CALM_EMA20_PB : откат к 1H EMA20 в выровненном тренде EMA20/50/200, ADX >= 20, 24ч оборот >= $1M,
                    RVOL >= 1.0, CLV >= 0.60 (SL 2.0*ATR, БУ +0.25R @1.0R, TP 2.0R, без Lock2 и Exit-ML).
  - Опционально (SM_CALM_DON16_ENABLED): CALM_DON16 и CALM_QUIET24 с оценкой SM-Calm-ML v1.
Строго не пересекается с базовым SM 1H Don24 и торгует с пониженным риском (0.60x).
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

    if bool(getattr(config, "SM_CALM_DON16_ENABLED", False)):
        has_d16 = (c[-1] > h[-(don16_n + 1):-1].max()) or (c[-1] < l[-(don16_n + 1):-1].min())
        has_d24 = (c[-1] > h[-(don24_n + 1):-1].max()) or (c[-1] < l[-(don24_n + 1):-1].min())
        r16_min = float(getattr(config, "SM_CALM_DON16_RVOL", 1.30)) * 0.95
        rq_min = float(getattr(config, "SM_CALM_QUIET24_RVOL_MIN", 1.00)) * 0.95
        if (has_d16 and rv >= r16_min) or (has_d24 and rv >= rq_min):
            return True

    if bool(getattr(config, "SM_CALM_PB_ENABLED", True)) and len(c) >= 205:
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
    if not (full_l or full_s):
        return []

    base_rv = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
    base_clv = float(getattr(config, "SM_DON_MIN_CLV", 0.55))
    if rvol >= base_rv and ((full_l and c_px > dh24 and clv >= base_clv) or (full_s and c_px < dl24 and clv <= 1.0 - base_clv)):
        return []

    chosen: Optional[Tuple[str, int, Optional[float], str]] = None

    # 1. Опциональный CALM_DON16 / CALM_QUIET24 (по умолчанию выключен)
    if bool(getattr(config, "SM_CALM_DON16_ENABLED", False)):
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

    # 2. Основной доказанный сетап спокойных дней: CALM_EMA20_PB (откат к EMA20 на ликвидных >= $1M)
    if chosen is None and bool(getattr(config, "SM_CALM_PB_ENABLED", True)):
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
    is_pb = (setup_name == "CALM_EMA20_PB")
    _rej(f"PASS_{setup_name}")
    cand: Dict[str, Any] = {
        "side": side_i,
        "score": 7,
        "atr": atr,
        "setup": setup_name,
        "rank": ml_p if ml_p is not None else rvol,
        "rvol": rvol,
        "clv": clv,
        "is_calm": True,
        "ml_source": ml_src,
        "sl_atr": float(getattr(config, "SM_CALM_SL_ATR", 2.0)),
        "sl_min": float(getattr(config, "SM_CALM_SL_MIN", 0.025)),
        "sl_max": float(getattr(config, "SM_CALM_SL_MAX", 0.10)),
        "tp1_r": float(getattr(config, "SM_CALM_TP1_R", 2.0)),
        "be_trigger_r": float(getattr(config, "SM_CALM_BE_TRIGGER_R", 1.0)),
        "lock2_trigger_r": float(getattr(config, "SM_CALM_LOCK2_TRIGGER_R", 99.0)) if is_pb else float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)),
        "use_exit_ml": bool(getattr(config, "SM_CALM_EXIT_ML_ENABLED", False)) if is_pb else True,
        "ttl_hours": int(getattr(config, "SM_CALM_TTL_HOURS", 0)),
        "risk_mult": float(getattr(config, "SM_CALM_RISK_MULT", 0.60)),
    }
    if ml_p is not None:
        cand["ml_p"] = ml_p
    return [cand]
