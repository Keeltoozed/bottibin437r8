"""
sm_calm_day.py
==============
Отдельный модуль спокойных/обычных дней (|BTC 24h| < 4.0%), проверенный на 22 месяцах строгих
Walk-Forward OOS (2025–2026) и 5m-истории Bitget с живым сопровождением Exit-ML:
  - CALM_DON16   : пробой Donchian(16) по полному трендовому стеку EMA20/50/200, RVOL >= 1.30, CLV >= 0.58
  - CALM_QUIET24 : пробой Donchian(24) на спокойном объёме 1.00 <= RVOL < 1.50, EMA20/50/200, CLV >= 0.60
Оба сетапа оцениваются отдельной 3-летней моделью Calm-ML (Dual-XGBoost JSON, 45 признаков,
цель +1.5R за 96ч, порог P >= 0.48), с фолбэком на sm_ml_v7 при отсутствии файла.
Строго не пересекается с базовым SM 1H Don24, торгует с пониженным риском (0.60x) и полным
выходом v7e (SL=2.5*ATR [2.5%..10%], БУ +0.25R, Lock2 +1.0R, TP 4.0R без раннего TTL + Exit-ML).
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


def passes_calm_prefilter(c: np.ndarray, h: np.ndarray, l: np.ndarray, qv: np.ndarray) -> bool:
    """Быстрый numpy-предфильтр на 1H свечах (без расчёта полного pandas DataFrame)."""
    don16_n = int(getattr(config, "SM_CALM_DON16_N", 16))
    don24_n = int(getattr(config, "SM_DON_N", 24))
    need_n = max(don16_n, don24_n)
    if len(c) <= need_n + 1 or len(qv) < 21:
        return False
    avg_qv20 = float(qv[-21:-1].mean())
    if not np.isfinite(avg_qv20) or avg_qv20 <= 0:
        return False
    rv = float(qv[-1]) / avg_qv20
    has_d16 = (c[-1] > h[-(don16_n + 1):-1].max()) or (c[-1] < l[-(don16_n + 1):-1].min())
    has_d24 = (c[-1] > h[-(don24_n + 1):-1].max()) or (c[-1] < l[-(don24_n + 1):-1].min())
    r16_min = float(getattr(config, "SM_CALM_DON16_RVOL", 1.30)) * 0.95
    rq_min = float(getattr(config, "SM_CALM_QUIET24_RVOL_MIN", 1.00)) * 0.95
    return bool((has_d16 and rv >= r16_min) or (has_d24 and rv >= rq_min))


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
    """Оценивает последний закрытый 1H бар по сетапам CALM_DON16 и CALM_QUIET24 (не дублируя базовый Don24)."""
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

    don16_hi = float(df["high"].astype(float).iloc[-(don16_n + 1):-1].max())
    don16_lo = float(df["low"].astype(float).iloc[-(don16_n + 1):-1].min())
    if not (np.isfinite(don16_hi) and np.isfinite(don16_lo)):
        return []

    c16_rvol = float(getattr(config, "SM_CALM_DON16_RVOL", 1.30))
    c16_clv = float(getattr(config, "SM_CALM_DON16_CLV", 0.58))
    c16_ml_min = float(getattr(config, "SM_CALM_DON16_ML_MIN", 0.25))

    q24_rvol_min = float(getattr(config, "SM_CALM_QUIET24_RVOL_MIN", 1.00))
    q24_clv = float(getattr(config, "SM_CALM_QUIET24_CLV", 0.60))
    q24_ml_min = float(getattr(config, "SM_CALM_QUIET24_ML_MIN", 0.23))

    calm_ml_on = bool(getattr(config, "SM_CALM_ML_ENABLED", True)) and (calm_ml_model is not None)
    calm_ml_min = float(getattr(config, "SM_CALM_ML_MIN_PROB", 0.48))

    chosen: Optional[Tuple[str, int, Optional[float], str]] = None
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

    # 1. CALM_DON16
    if rvol >= c16_rvol:
        sg16 = 1 if (full_l and c_px > don16_hi and clv >= c16_clv) else (-1 if (full_s and c_px < don16_lo and clv <= 1.0 - c16_clv) else 0)
        if sg16 != 0:
            p16, thr16, src16 = _score_calm(sg16, c16_ml_min)
            if p16 is None or p16 >= thr16:
                chosen = ("CALM_DON16", sg16, p16, src16)
            else:
                _rej("calm_ml")

    # 2. CALM_QUIET24
    if chosen is None and q24_rvol_min <= rvol < base_rv:
        sg24 = 1 if (full_l and c_px > dh24 and clv >= q24_clv) else (-1 if (full_s and c_px < dl24 and clv <= 1.0 - q24_clv) else 0)
        if sg24 != 0:
            p24, thr24, src24 = _score_calm(sg24, q24_ml_min)
            if p24 is None or p24 >= thr24:
                chosen = ("CALM_QUIET24", sg24, p24, src24)
            else:
                _rej("calm_ml")

    if chosen is None:
        return []

    setup_name, side_i, ml_p, ml_src = chosen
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
        "sl_atr": float(getattr(config, "SM_CALM_SL_ATR", 2.5)),
        "sl_min": float(getattr(config, "SM_CALM_SL_MIN", 0.025)),
        "sl_max": float(getattr(config, "SM_CALM_SL_MAX", 0.10)),
        "tp1_r": float(getattr(config, "SM_CALM_TP1_R", 4.0)),
        "ttl_hours": int(getattr(config, "SM_CALM_TTL_HOURS", 0)),
        "risk_mult": float(getattr(config, "SM_CALM_RISK_MULT", 0.60)),
    }
    if ml_p is not None:
        cand["ml_p"] = ml_p
    return [cand]
