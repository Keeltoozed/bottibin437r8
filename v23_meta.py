"""
v23_meta.py
===========
V23 Shadow No-Skim Multi-Engine Meta-Allocator:
  - 3 параллельных движка внутри одного бота и одного счёта Bitget:
      1) "v22"     — 1H Don24 V22-Turbo (агрессивный пробойник, риск 8.0%, α24-rank + α24-Boost)
      2) "ema200"  — 1H BTC-EMA200 Safe (строго по макро-тренду BTC >/< EMA200, риск 5.0%, ML-rank)
      3) "swing1d" — 1D Don14 Swing (дневные пробои по тренду BTC 1D >/< EMA20, риск 6.0%, TP 5R)
  - Теневой трекер (Shadow Equity) считает доходность каждого движка за последние 30 дней
    независимо от того, какой карман сейчас торгует.
  - Раз в 7 дней (No-Skim правило):
      • Если лидер НЕ сменился — капитал НЕ перераспределяем (0% срезания прибыли на ралли!).
      • Если лидер СМЕНИЛСЯ — один раз переводим 90% в нового лидера и по 5% остальным двум.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import config

ENGINES: Tuple[str, ...] = ("v22", "ema200", "swing1d")
ENGINE_LABELS: Dict[str, str] = {
    "v22": "V22-Turbo",
    "ema200": "BTC-EMA200 Safe",
    "swing1d": "1D Don14 Swing",
}


def _default_shadow_engine() -> Dict[str, Any]:
    return {
        "eq": 1.0,
        "peak": 1.0,
        "loss_streak": 0,
        "anti_chop": False,
        "open_positions": {},
        "last_close_s": {},
        "history": [],
    }


def default_v23_state(initial_balance: float) -> Dict[str, Any]:
    """Создаёт чистое стартовое состояние V23 (50% V22 / 25% EMA200 / 25% 1D до 1-й недельной оценки)."""
    bal = max(2.0, float(initial_balance or 160.0))
    sleeves = {
        "v22": round(bal * 0.50, 4),
        "ema200": round(bal * 0.25, 4),
        "swing1d": round(bal * 0.25, 4),
    }
    return {
        "leader": "v22",
        "initial_switch_done": False,
        "sleeve_equity": dict(sleeves),
        "sleeve_peak": dict(sleeves),
        "last_eval_ts": 0.0,
        "last_switch_ts": 0.0,
        "last_switch_reason": "Старт 50/25/25 (до 1-й недельной оценки)",
        "last_1d_bar_ts": 0,
        "last_4h_bar_ts": 0,
        "last_shadow_bar_ts": 0,
        "v24_btc_dual_ema": {"fast": True, "slow": True, "mode": "BOTH"},
        "shadow": {eng: _default_shadow_engine() for eng in ENGINES},
    }


def ensure_v23_state(state: Optional[Dict[str, Any]], total_equity: float) -> Dict[str, Any]:
    """Безопасно создаёт или дополняет структуру V23 (совместимость со старым portfolio.json)."""
    bal = max(2.0, float(total_equity or 160.0))
    base = default_v23_state(bal)
    if not isinstance(state, dict):
        return base
    out = dict(state)
    leader = str(out.get("leader") or "v22")
    out["leader"] = leader if leader in ENGINES else "v22"
    out["initial_switch_done"] = bool(out.get("initial_switch_done", False))
    out["last_eval_ts"] = float(out.get("last_eval_ts", 0.0) or 0.0)
    out["last_switch_ts"] = float(out.get("last_switch_ts", 0.0) or 0.0)
    out["last_switch_reason"] = str(out.get("last_switch_reason") or base["last_switch_reason"])
    out["last_1d_bar_ts"] = int(out.get("last_1d_bar_ts", 0) or 0)
    out["last_4h_bar_ts"] = int(out.get("last_4h_bar_ts", 0) or 0)
    out["last_shadow_bar_ts"] = int(out.get("last_shadow_bar_ts", 0) or 0)
    raw_de = out.get("v24_btc_dual_ema")
    if isinstance(raw_de, dict):
        out["v24_btc_dual_ema"] = {
            "fast": bool(raw_de.get("fast", True)),
            "slow": bool(raw_de.get("slow", True)),
            "mode": str(raw_de.get("mode") or "BOTH"),
        }
    else:
        out["v24_btc_dual_ema"] = {"fast": True, "slow": True, "mode": "BOTH"}

    raw_eq = out.get("sleeve_equity") if isinstance(out.get("sleeve_equity"), dict) else {}
    raw_pk = out.get("sleeve_peak") if isinstance(out.get("sleeve_peak"), dict) else {}
    sleeve_eq: Dict[str, float] = {}
    sleeve_pk: Dict[str, float] = {}
    for eng in ENGINES:
        try:
            v = float(raw_eq.get(eng, base["sleeve_equity"][eng]))
        except (TypeError, ValueError):
            v = base["sleeve_equity"][eng]
        if not math.isfinite(v) or v <= 0.0:
            v = base["sleeve_equity"][eng]
        sleeve_eq[eng] = round(v, 4)
        try:
            pk = float(raw_pk.get(eng, v))
        except (TypeError, ValueError):
            pk = v
        sleeve_pk[eng] = round(max(pk if math.isfinite(pk) else v, sleeve_eq[eng]), 4)
    out["sleeve_equity"] = sleeve_eq
    out["sleeve_peak"] = sleeve_pk

    raw_sh = out.get("shadow") if isinstance(out.get("shadow"), dict) else {}
    shadow: Dict[str, Dict[str, Any]] = {}
    for eng in ENGINES:
        se = raw_sh.get(eng) if isinstance(raw_sh.get(eng), dict) else {}
        dflt = _default_shadow_engine()
        dflt["eq"] = float(se.get("eq", 1.0) or 1.0)
        dflt["peak"] = max(float(se.get("peak", dflt["eq"]) or dflt["eq"]), dflt["eq"])
        dflt["loss_streak"] = int(se.get("loss_streak", 0) or 0)
        dflt["anti_chop"] = bool(se.get("anti_chop", False))
        dflt["open_positions"] = dict(se.get("open_positions", {}) or {})
        dflt["last_close_s"] = dict(se.get("last_close_s", {}) or {})
        dflt["history"] = list(se.get("history", []) or [])[-840:]
        shadow[eng] = dflt
    out["shadow"] = shadow
    return out


def credit_sleeve_pnl(v23_state: Dict[str, Any], engine_tag: str, realized_pnl: float) -> None:
    """Зачисляет реализованный PnL закрытой сделки в её собственный карман."""
    if not isinstance(v23_state, dict):
        return
    tag = str(engine_tag or "v22")
    if tag not in ENGINES:
        tag = "v22"
    try:
        pnl = float(realized_pnl or 0.0)
    except (TypeError, ValueError):
        return
    if not math.isfinite(pnl):
        return
    eq_map = v23_state.setdefault("sleeve_equity", {})
    pk_map = v23_state.setdefault("sleeve_peak", {})
    cur = float(eq_map.get(tag, 1.0) or 1.0)
    nxt = round(max(0.50, cur + pnl), 4)
    eq_map[tag] = nxt
    pk_map[tag] = round(max(float(pk_map.get(tag, nxt) or nxt), nxt), 4)


def get_engine_priority_order(v23_state: Dict[str, Any]) -> List[str]:
    """Порядок приоритета движков: самый крупный карман (лидер 90%) всегда выбирает монеты первым."""
    eq_map = (v23_state or {}).get("sleeve_equity") or {}
    leader = str((v23_state or {}).get("leader") or "v22")
    return sorted(
        ENGINES,
        key=lambda e: (float(eq_map.get(e, 0.0) or 0.0), 1 if e == leader else 0),
        reverse=True,
    )


def get_shadow_return(v23_state: Dict[str, Any], eng: str, lookback_days: Optional[int] = None) -> float:
    """Считает строго причинную теневую доходность движка за последние lookback_days дней."""
    if lookback_days is None:
        lookback_days = int(getattr(config, "SM_V23_LOOKBACK_DAYS", 30))
    sh = ((v23_state or {}).get("shadow") or {}).get(eng) or {}
    eq_now = float(sh.get("eq", 1.0) or 1.0)
    hist = sh.get("history") or []
    if not hist:
        return eq_now - 1.0
    last_ts = int(hist[-1][0])
    cutoff_ts = last_ts - int(lookback_days) * 86400
    base_eq = float(hist[0][1] or 1.0)
    for item in hist:
        try:
            ts_v, eq_v = int(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError):
            continue
        if ts_v >= cutoff_ts:
            base_eq = eq_v
            break
    if not math.isfinite(base_eq) or base_eq <= 1e-9:
        return 0.0
    return (eq_now / base_eq) - 1.0


def _shadow_exit_check(
    eng: str,
    pos: Dict[str, Any],
    bar_ts: int,
    h: float,
    l: float,
    c: float,
) -> Optional[float]:
    """Продвигает виртуальную shadow-позицию на 1 закрытом 1H баре. Возвращает exit_r при закрытии или None."""
    side = int(pos["side"])
    entry = float(pos["entry"])
    r_dist = max(float(pos["r_dist"]), entry * 0.005)
    sl = float(pos["sl"])
    tp = float(pos["tp"])
    is_1d = (eng == "swing1d")

    if side > 0:
        if l <= sl:
            return (sl - entry) / r_dist
        hi = max(float(pos.get("hi", entry)), h)
        pos["hi"] = hi
        mfe_r = (hi - entry) / r_dist
        if h >= tp:
            return float(pos["tp_r"])
        if is_1d:
            if (not pos.get("be")) and mfe_r >= float(getattr(config, "SM_V23_1D_BE_R", 1.5)):
                sl = max(sl, entry + float(getattr(config, "SM_V23_1D_SAFE_LOCK_R", 0.30)) * r_dist)
                pos["be"] = True
            if mfe_r >= float(getattr(config, "SM_V23_1D_TRAIL_TRIGGER_R", 2.5)):
                sl = max(sl, hi - float(getattr(config, "SM_V23_1D_TRAIL_DIST_R", 1.0)) * r_dist)
            pos["sl"] = sl
        else:
            if (not pos.get("be")) and mfe_r >= float(getattr(config, "SM_BE_TRIGGER_R", 1.0)):
                safe_r = float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
                sl = max(sl, entry + max(entry * 0.002, safe_r * r_dist))
                pos["be"] = True
            if (not pos.get("l2")) and mfe_r >= float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)):
                sl = max(sl, entry + float(getattr(config, "SM_LOCK2_LOCK_R", 1.0)) * r_dist)
                pos["l2"] = True
            if (not pos.get("l3")) and mfe_r >= float(getattr(config, "SM_LOCK3_TRIGGER_R", 3.0)):
                sl = max(sl, entry + float(getattr(config, "SM_LOCK3_LOCK_R", 2.2)) * r_dist)
                pos["l3"] = True
            pt_trig = float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 2.5))
            pt_dist = float(getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8))
            if mfe_r >= pt_trig:
                tr_r = float(pos.get("tr_r", -99.0))
                cand_r = round(mfe_r - pt_dist, 2)
                if cand_r >= tr_r + 0.10 or (tr_r < 0.0 and cand_r > 1.0):
                    cand_px = entry + cand_r * r_dist
                    if cand_px > sl:
                        sl = cand_px
                        pos["tr_r"] = cand_r
            pos["sl"] = sl
            hrs = (int(bar_ts) - int(pos.get("entry_s", bar_ts))) // 3600
            cur_r = (c - entry) / r_dist
            if (
                bool(getattr(config, "SM_FAST_FAIL_ENABLED", True))
                and not pos.get("be")
                and 1 <= hrs <= 3
                and mfe_r < float(getattr(config, "SM_FAST_FAIL_MAX_MFE_R", 0.25))
                and cur_r <= float(getattr(config, "SM_FAST_FAIL_CUT_R", -0.50))
            ):
                return cur_r
    else:
        if h >= sl:
            return (entry - sl) / r_dist
        lo = min(float(pos.get("lo", entry)), l)
        pos["lo"] = lo
        mfe_r = (entry - lo) / r_dist
        if l <= tp:
            return float(pos["tp_r"])
        if is_1d:
            if (not pos.get("be")) and mfe_r >= float(getattr(config, "SM_V23_1D_BE_R", 1.5)):
                sl = min(sl, entry - float(getattr(config, "SM_V23_1D_SAFE_LOCK_R", 0.30)) * r_dist)
                pos["be"] = True
            if mfe_r >= float(getattr(config, "SM_V23_1D_TRAIL_TRIGGER_R", 2.5)):
                sl = min(sl, lo + float(getattr(config, "SM_V23_1D_TRAIL_DIST_R", 1.0)) * r_dist)
            pos["sl"] = sl
        else:
            if (not pos.get("be")) and mfe_r >= float(getattr(config, "SM_BE_TRIGGER_R", 1.0)):
                safe_r = float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
                sl = min(sl, entry - max(entry * 0.002, safe_r * r_dist))
                pos["be"] = True
            if (not pos.get("l2")) and mfe_r >= float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)):
                sl = min(sl, entry - float(getattr(config, "SM_LOCK2_LOCK_R", 1.0)) * r_dist)
                pos["l2"] = True
            if (not pos.get("l3")) and mfe_r >= float(getattr(config, "SM_LOCK3_TRIGGER_R", 3.0)):
                sl = min(sl, entry - float(getattr(config, "SM_LOCK3_LOCK_R", 2.2)) * r_dist)
                pos["l3"] = True
            pt_trig = float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 2.5))
            pt_dist = float(getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8))
            if mfe_r >= pt_trig:
                tr_r = float(pos.get("tr_r", -99.0))
                cand_r = round(mfe_r - pt_dist, 2)
                if cand_r >= tr_r + 0.10 or (tr_r < 0.0 and cand_r > 1.0):
                    cand_px = entry - cand_r * r_dist
                    if cand_px < sl:
                        sl = cand_px
                        pos["tr_r"] = cand_r
            pos["sl"] = sl
            hrs = (int(bar_ts) - int(pos.get("entry_s", bar_ts))) // 3600
            cur_r = (entry - c) / r_dist
            if (
                bool(getattr(config, "SM_FAST_FAIL_ENABLED", True))
                and not pos.get("be")
                and 1 <= hrs <= 3
                and mfe_r < float(getattr(config, "SM_FAST_FAIL_MAX_MFE_R", 0.25))
                and cur_r <= float(getattr(config, "SM_FAST_FAIL_CUT_R", -0.50))
            ):
                return cur_r
    return None


def _sl_pct_from_atr(atr: float) -> float:
    sl_atr = float(getattr(config, "SM_SL_ATR", 2.5))
    sl_min = float(getattr(config, "SM_SL_MIN", 0.025))
    sl_max = float(getattr(config, "SM_SL_MAX", 0.10))
    return min(max(sl_atr * max(float(atr), 0.0), sl_min), sl_max)


def update_shadow_bar(
    v23_state: Dict[str, Any],
    bar_ts: int,
    dfs_1h_map: Dict[str, Optional[pd.DataFrame]],
    cands_1h: List[Dict[str, Any]],
    cands_1d: List[Dict[str, Any]],
    btc_r24: float,
) -> bool:
    """
    Обновляет виртуальные shadow-портфели всех 3 движков ровно 1 раз на закрытый 1H бар.
    Возвращает True, если бар был обработан, False если уже учитывался (идемпотентно).
    """
    bar_ts_i = int(bar_ts or 0)
    if bar_ts_i <= 0 or bar_ts_i <= int(v23_state.get("last_shadow_bar_ts", 0) or 0):
        return False

    shadow = v23_state.setdefault("shadow", {e: _default_shadow_engine() for e in ENGINES})
    win_min_r = float(getattr(config, "SM_ANTI_CHOP_WIN_MIN_R", 0.50))
    db_dd1 = float(getattr(config, "SM_DEEP_BRAKE_DD1", 0.30))
    db_m1 = float(getattr(config, "SM_DEEP_BRAKE_MULT1", 0.60))
    db_dd2 = float(getattr(config, "SM_DEEP_BRAKE_DD2", 0.45))
    db_m2 = float(getattr(config, "SM_DEEP_BRAKE_MULT2", 0.30))
    ab_pct = float(getattr(config, "SM_ALPHA_BOOST_PCT", 0.25))
    ab_hi = float(getattr(config, "SM_ALPHA_BOOST_HIGH", 0.08))
    ab_lo = float(getattr(config, "SM_ALPHA_BOOST_LOW", 0.025))
    ab_cap = float(getattr(config, "SM_ALPHA_BOOST_MAX_RISK", 0.130))
    corr_max = float(getattr(config, "SM_BTC_CORR_MAX", 0.65))
    corr_mult = float(getattr(config, "SM_BTC_CORR_RISK_MULT", 0.60))
    quiet = math.isfinite(float(btc_r24)) and abs(float(btc_r24)) < float(getattr(config, "SM_DEAD_MAX_BTC_24H", 0.025))

    for eng in ENGINES:
        se = shadow.setdefault(eng, _default_shadow_engine())
        open_map: Dict[str, Dict[str, Any]] = se.setdefault("open_positions", {})
        last_close_s: Dict[str, int] = se.setdefault("last_close_s", {})
        eq = float(se.get("eq", 1.0) or 1.0)
        pk = max(float(se.get("peak", eq) or eq), eq)
        ls = int(se.get("loss_streak", 0) or 0)
        ac = bool(se.get("anti_chop", False))

        # 1) Закрываем/обновляем открытые shadow-позиции по текущему закрытому 1H бару
        for sym in list(open_map.keys()):
            pos = open_map[sym]
            df = (dfs_1h_map or {}).get(sym)
            if df is None or len(df) < 1:
                continue
            if int(df["time_s"].values[-1]) < int(pos.get("entry_s", 0)):
                continue
            h = float(df["high"].values[-1])
            l = float(df["low"].values[-1])
            c = float(df["close"].values[-1])
            ex_r = _shadow_exit_check(eng, pos, bar_ts_i, h, l, c)
            if ex_r is not None:
                pnl = float(pos["risk_usd"]) * ex_r - float(pos["notional"]) * 0.0012
                eq = max(0.005, eq + pnl)
                pk = max(pk, eq)
                dd = (pk - eq) / pk if pk > 0 else 0.0
                last_close_s[sym] = bar_ts_i
                del open_map[sym]
                if pnl < 0.0:
                    ls += 1
                    if ls >= 2 or dd >= 0.15:
                        ac = True
                elif ex_r >= win_min_r:
                    ls = 0
                    ac = False

        # 2) Открываем новые shadow-позиции по правилам своего движка
        dd = (pk - eq) / pk if pk > 0 else 0.0
        if eng == "swing1d":
            max_slots_1d = int(getattr(config, "SM_V23_1D_MAX_SLOTS", 5))
            base_r_1d = float(getattr(config, "SM_V23_1D_RISK_PCT", 0.060))
            tp_r_1d = float(getattr(config, "SM_V23_1D_TP_R", 5.0))
            for sg in sorted(cands_1d or [], key=lambda x: float(x.get("quote_vol", 0.0) or 0.0), reverse=True):
                if len(open_map) >= max_slots_1d:
                    break
                sym = str(sg["sym"])
                if sym in open_map:
                    continue
                entry = float(sg["close"])
                sl_pct = float(sg["sl_pct"])
                side = int(sg["side"])
                if entry <= 0 or sl_pct <= 0:
                    continue
                rp = base_r_1d * (0.5 if dd >= 0.30 else 1.0)
                notl = min((eq * rp) / sl_pct, eq * 2.5)
                rusd = notl * sl_pct
                rd = entry * sl_pct
                open_map[sym] = {
                    "side": side,
                    "entry": entry,
                    "r_dist": rd,
                    "sl": entry - rd if side > 0 else entry + rd,
                    "tp": entry + tp_r_1d * rd if side > 0 else entry - tp_r_1d * rd,
                    "tp_r": tp_r_1d,
                    "hi": entry,
                    "lo": entry,
                    "be": False,
                    "risk_usd": rusd,
                    "notional": notl,
                    "entry_s": bar_ts_i,
                }
        else:
            ema_safe = (eng == "ema200")
            rank_key = "ml_p" if ema_safe else "alpha24"
            base_r = float(getattr(config, "SM_V23_EMA200_RISK_PCT", 0.050)) if ema_safe else float(getattr(config, "SM_RISK_PCT", 0.080))
            tp_r = float(getattr(config, "SM_TP1_R", 6.0))
            max_slots = int(getattr(config, "SM_DEAD_MAX_DON_SLOTS", 4)) if quiet else int(getattr(config, "SM_MAX_SLOTS", 8))
            max_unsh = int(getattr(config, "SM_DEAD_MAX_UNSHIELDED", 3)) if quiet else int(getattr(config, "SM_MAX_UNSHIELDED", 4))
            max_same = int(getattr(config, "SM_MAX_SAME_SIDE", 4))
            max_per_bar = int(getattr(config, "SM_MAX_PER_BAR", 2))
            cd_sec = int(getattr(config, "SM_COOLDOWN_BARS", 4)) * 3600
            opened_side = {1: 0, -1: 0}

            ordered = sorted(
                cands_1h or [],
                key=lambda s: float(s.get(rank_key, -999.0) or -999.0),
                reverse=True,
            )
            for sg in ordered:
                side = int(sg["side"])
                if ema_safe:
                    btc_bull = bool(sg.get("btc_bull", True))
                    if (side > 0 and not btc_bull) or (side < 0 and btc_bull):
                        continue
                sym = str(sg["sym"])
                if sym in open_map:
                    continue
                if bar_ts_i - int(last_close_s.get(sym, 0) or 0) < cd_sec:
                    continue
                if len(open_map) >= max_slots:
                    break
                if sum(1 for p in open_map.values() if int(p["side"]) == side) >= max_same:
                    continue
                if opened_side[side] >= max_per_bar:
                    continue
                if sum(1 for p in open_map.values() if not p.get("be")) >= max_unsh:
                    continue
                entry = float(sg["close"])
                sl_pct = _sl_pct_from_atr(float(sg.get("atr", 0.02)))
                if entry <= 0 or sl_pct <= 0:
                    continue
                rp = base_r
                deep = False
                if dd >= db_dd2:
                    rp *= db_m2
                    deep = True
                elif dd >= db_dd1:
                    rp *= db_m1
                    deep = True
                elif ac or dd >= 0.15:
                    rp = max(base_r * 0.75, rp * 0.75)
                a24 = sg.get("alpha24")
                if (not ema_safe) and (not deep) and a24 is not None and math.isfinite(float(a24)):
                    a24_v = float(a24)
                    if a24_v >= ab_hi:
                        rp = min(ab_cap, rp * (1.0 + ab_pct))
                    elif a24_v < ab_lo:
                        rp *= (1.0 - ab_pct * 0.5)
                corr_v = sg.get("corr_btc")
                if corr_v is not None and math.isfinite(float(corr_v)) and float(corr_v) > corr_max:
                    rp *= corr_mult
                notl = min((eq * rp) / sl_pct, eq * float(getattr(config, "SM_MAX_NOTIONAL_PCT", 4.0)))
                rusd = notl * sl_pct
                rd = entry * sl_pct
                open_map[sym] = {
                    "side": side,
                    "entry": entry,
                    "r_dist": rd,
                    "sl": entry - rd if side > 0 else entry + rd,
                    "tp": entry + tp_r * rd if side > 0 else entry - tp_r * rd,
                    "tp_r": tp_r,
                    "hi": entry,
                    "lo": entry,
                    "be": False,
                    "l2": False,
                    "l3": False,
                    "tr_r": -99.0,
                    "risk_usd": rusd,
                    "notional": notl,
                    "entry_s": bar_ts_i,
                }
                opened_side[side] += 1

        se["eq"] = round(eq, 6)
        se["peak"] = round(pk, 6)
        se["loss_streak"] = ls
        se["anti_chop"] = ac
        hist = se.setdefault("history", [])
        hist.append([bar_ts_i, round(eq, 6)])
        if len(hist) > 840:
            del hist[:-840]

    v23_state["last_shadow_bar_ts"] = bar_ts_i
    return True


def maybe_weekly_switch(
    v23_state: Dict[str, Any],
    now_ts: float,
    total_realized_equity: float,
) -> Tuple[bool, str]:
    """
    No-Skim еженедельная проверка лидера (раз в 7 дней, окно 30 дней):
      - Лидер тот же -> 0% срезания прибыли (sleeve_equity НЕ трогаем!).
      - Лидер сменился (или 1-я оценка) -> переводим 90% в нового лидера, по 5% в остальных.
    """
    reb_sec = max(1, int(getattr(config, "SM_V23_REBALANCE_DAYS", 7))) * 86400
    lb_days = max(1, int(getattr(config, "SM_V23_LOOKBACK_DAYS", 30)))
    last_eval = float(v23_state.get("last_eval_ts", 0.0) or 0.0)
    if last_eval <= 0.0:
        v23_state["last_eval_ts"] = float(now_ts)
        return False, ""
    if (float(now_ts) - last_eval) < reb_sec:
        return False, ""

    rets = {eng: get_shadow_return(v23_state, eng, lookback_days=lb_days) for eng in ENGINES}
    ranked = sorted(ENGINES, key=lambda e: (rets[e], 1 if e == v23_state.get("leader") else 0), reverse=True)
    new_leader, second, third = ranked[0], ranked[1], ranked[2]
    cur_leader = str(v23_state.get("leader") or "v22")
    init_done = bool(v23_state.get("initial_switch_done", False))
    rets_s = " | ".join(f"{ENGINE_LABELS[e]} {rets[e]*100:+.1f}%" for e in ranked)

    v23_state["last_eval_ts"] = float(now_ts)
    if (not init_done) or (new_leader != cur_leader):
        tot = max(2.0, float(total_realized_equity or 160.0))
        w_lead = float(getattr(config, "SM_V23_LEADER_WEIGHT", 0.90))
        w_pulse = float(getattr(config, "SM_V23_PULSE_WEIGHT", 0.05))
        w_third = max(0.0, 1.0 - w_lead - w_pulse)
        new_eq = {
            new_leader: round(tot * w_lead, 4),
            second: round(tot * w_pulse, 4),
            third: round(tot * w_third, 4),
        }
        v23_state["sleeve_equity"] = dict(new_eq)
        v23_state["sleeve_peak"] = dict(new_eq)
        v23_state["leader"] = new_leader
        v23_state["initial_switch_done"] = True
        v23_state["last_switch_ts"] = float(now_ts)
        msg = (
            f"🔄 [V23 SWITCH] {ENGINE_LABELS[cur_leader]} → {ENGINE_LABELS[new_leader]} "
            f"({int(round(w_lead*100))}/{int(round(w_pulse*100))}/{int(round(w_third*100))}) | {rets_s}"
        )
        v23_state["last_switch_reason"] = msg
        return True, msg

    msg = f"🧭 [V23 HOLD] Лидер без изменений: {ENGINE_LABELS[cur_leader]} (0% срезания) | {rets_s}"
    v23_state["last_switch_reason"] = msg
    return False, msg


def compute_1d_don14_signals(
    dfs_1d_map: Dict[str, Optional[pd.DataFrame]],
    btc_1d: Optional[pd.DataFrame],
) -> List[Dict[str, Any]]:
    """Генерирует дневные сигналы пробоя 1D Donchian(14) строго по тренду BTC 1D EMA(20)."""
    if btc_1d is None or len(btc_1d) < 21:
        return []
    bc = pd.Series(btc_1d["close"].values.astype(np.float64))
    btc_e20 = float(bc.ewm(span=20, adjust=False).mean().iloc[-1])
    btc_last = float(bc.iloc[-1])
    if not (math.isfinite(btc_e20) and math.isfinite(btc_last) and btc_e20 > 0):
        return []
    btc_bull_1d = btc_last > btc_e20

    don_n = int(getattr(config, "SM_V23_1D_DON_N", 14))
    min_qv = float(getattr(config, "SM_V23_1D_MIN_QV", 5_000_000))
    out: List[Dict[str, Any]] = []

    for sym, df in (dfs_1d_map or {}).items():
        if sym == "BTCUSDT" or df is None or len(df) < don_n + 4:
            continue
        try:
            h = df["high"].values.astype(np.float64)
            l = df["low"].values.astype(np.float64)
            c = df["close"].values.astype(np.float64)
            qv = df["quote_vol"].values.astype(np.float64)
            c_last = float(c[-1])
            qv_last = float(qv[-1])
            if not (math.isfinite(c_last) and c_last > 0 and math.isfinite(qv_last) and qv_last >= min_qv):
                continue
            don_hi = float(np.max(h[-(don_n + 1):-1]))
            don_lo = float(np.min(l[-(don_n + 1):-1]))
            prev_c = c[-11:-1]
            tr10 = np.maximum(
                h[-10:] - l[-10:],
                np.maximum(np.abs(h[-10:] - prev_c), np.abs(l[-10:] - prev_c)),
            )
            atr10 = float(np.mean(tr10)) / c_last
            if not (math.isfinite(don_hi) and math.isfinite(don_lo) and math.isfinite(atr10) and atr10 > 0):
                continue
            side = 0
            if c_last > don_hi and btc_bull_1d:
                side = 1
            elif c_last < don_lo and not btc_bull_1d:
                side = -1
            if side == 0:
                continue
            sl_pct = min(max(1.5 * atr10, 0.05), 0.18)
            out.append({
                "sym": sym,
                "side": side,
                "close": c_last,
                "atr": atr10,
                "sl_pct": sl_pct,
                "quote_vol": qv_last,
                "score": 7,
                "rvol": 1.0,
                "clv": 0.5,
                "rank": qv_last,
                "setup": f"1D_DON{don_n}",
                "engine_tag": "swing1d",
                "bar_ts": int(df["time_s"].values[-1]),
            })
        except Exception:
            continue

    out.sort(key=lambda x: float(x.get("quote_vol", 0.0) or 0.0), reverse=True)
    return out


def resample_1h_to_4h(df_1h: Optional[pd.DataFrame], max_closed_4h_bucket: int) -> Optional[pd.DataFrame]:
    """Пересчитывает закрытые 1H свечи в строго закрытые 4H бары (<= max_closed_4h_bucket)."""
    if df_1h is None or len(df_1h) < 4:
        return None
    try:
        ts = df_1h["time_s"].values.astype(np.int64)
        buckets = (ts // 14400) * 14400
        d = pd.DataFrame({
            "b": buckets,
            "open": df_1h["open"].values.astype(np.float64),
            "high": df_1h["high"].values.astype(np.float64),
            "low": df_1h["low"].values.astype(np.float64),
            "close": df_1h["close"].values.astype(np.float64),
            "volume": df_1h["volume"].values.astype(np.float64) if "volume" in df_1h.columns else 0.0,
            "quote_vol": df_1h["quote_vol"].values.astype(np.float64),
        })
        d = d[d["b"] <= int(max_closed_4h_bucket)]
        if len(d) < 4:
            return None
        g = d.groupby("b", sort=True)
        out = pd.DataFrame({
            "time_s": g["b"].first().values.astype(np.int64),
            "open": g["open"].first().values,
            "high": g["high"].max().values,
            "low": g["low"].min().values,
            "close": g["close"].last().values,
            "volume": g["volume"].sum().values,
            "quote_vol": g["quote_vol"].sum().values,
            "cnt": g["b"].count().values,
        })
        # Исключаем неполный последний бар (например, при дырах в истории или не закрывшемся часе)
        if int(out["cnt"].iloc[-1]) < 4:
            out = out.iloc[:-1]
        if len(out) == 0:
            return None
        return out.drop(columns=["cnt"]).reset_index(drop=True)
    except Exception:
        return None


def compute_4h_don20_signals(
    dfs_1h_map: Dict[str, Optional[pd.DataFrame]],
    btc_1h: Optional[pd.DataFrame],
    closed_4h_bucket: int,
) -> List[Dict[str, Any]]:
    """Генерирует 4H Donchian(20) + EMA20>EMA50 сигналы по тренду BTC 4H EMA50 (0 доп. HTTP-запросов)."""
    btc_4h = resample_1h_to_4h(btc_1h, closed_4h_bucket)
    if btc_4h is None or len(btc_4h) < 52 or int(btc_4h["time_s"].iloc[-1]) != int(closed_4h_bucket):
        return []
    bc = pd.Series(btc_4h["close"].values.astype(np.float64))
    btc_e50 = float(bc.ewm(span=50, adjust=False).mean().iloc[-1])
    btc_last = float(bc.iloc[-1])
    if not (math.isfinite(btc_e50) and math.isfinite(btc_last) and btc_e50 > 0):
        return []
    btc_bull_4h = btc_last > btc_e50

    don_n = int(getattr(config, "SM_V24_4H_DON_N", 20))
    min_qv24 = float(getattr(config, "SM_V24_4H_MIN_QV24", 1_000_000))
    min_rvol = float(getattr(config, "SM_V24_4H_MIN_RVOL", 1.3))
    out: List[Dict[str, Any]] = []

    for sym, df_1h in (dfs_1h_map or {}).items():
        if sym == "BTCUSDT" or df_1h is None:
            continue
        df_4h = resample_1h_to_4h(df_1h, closed_4h_bucket)
        if df_4h is None or len(df_4h) < 52 or int(df_4h["time_s"].iloc[-1]) != int(closed_4h_bucket):
            continue
        try:
            h = df_4h["high"].values.astype(np.float64)
            l = df_4h["low"].values.astype(np.float64)
            c = df_4h["close"].values.astype(np.float64)
            qv = df_4h["quote_vol"].values.astype(np.float64)
            c_last = float(c[-1])
            qv24 = float(np.sum(qv[-6:]))
            avg_qv20 = float(np.mean(qv[-21:-1]))
            if not (math.isfinite(c_last) and c_last > 0 and math.isfinite(qv24) and qv24 >= min_qv24):
                continue
            if not (math.isfinite(avg_qv20) and avg_qv20 > 0):
                continue
            rvol = float(qv[-1]) / avg_qv20
            if not (math.isfinite(rvol) and rvol >= min_rvol):
                continue
            don_hi = float(np.max(h[-(don_n + 1):-1]))
            don_lo = float(np.min(l[-(don_n + 1):-1]))
            cs = pd.Series(c)
            e20 = float(cs.ewm(span=20, adjust=False).mean().iloc[-1])
            e50 = float(cs.ewm(span=50, adjust=False).mean().iloc[-1])
            prev_c = c[-15:-1]
            tr14 = np.maximum(
                h[-14:] - l[-14:],
                np.maximum(np.abs(h[-14:] - prev_c), np.abs(l[-14:] - prev_c)),
            )
            atr14 = float(np.mean(tr14)) / c_last
            if not (math.isfinite(don_hi) and math.isfinite(don_lo) and math.isfinite(e20) and math.isfinite(e50) and math.isfinite(atr14) and atr14 > 0):
                continue
            side = 0
            if c_last > don_hi and c_last > e20 > e50 and btc_bull_4h:
                side = 1
            elif c_last < don_lo and c_last < e20 < e50 and (not btc_bull_4h):
                side = -1
            if side == 0:
                continue
            sl_pct = min(max(2.0 * atr14, 0.035), 0.12)
            rank_ret = side * (c_last / max(float(c[-7]), 1e-12) - 1.0)
            out.append({
                "sym": sym,
                "side": side,
                "close": c_last,
                "atr": atr14,
                "sl_pct": sl_pct,
                "quote_vol": qv24,
                "score": 7,
                "rvol": rvol,
                "clv": 0.5,
                "rank": rank_ret,
                "setup": f"4H_DON{don_n}",
                "engine_tag": "swing4h",
                "bar_ts": int(closed_4h_bucket),
            })
        except Exception:
            continue

    out.sort(key=lambda x: float(x.get("rank", -999.0) or -999.0), reverse=True)
    return out
