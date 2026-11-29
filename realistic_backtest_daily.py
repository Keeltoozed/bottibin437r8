"""
Реалистичный бэктест по текущему коду на 1 день и 1 неделю.
Использует кэш реальных 5m свечей Binance, текущий sizing и текущий SMART_MONEY_TG exit.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy

CACHE = "/tmp/backtest_optimizer/binance_5m_14d_cache.json"
OUT = "/tmp/backtest_optimizer/realistic_daily_weekly.json"

DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS


def load_cache() -> Dict[str, Any]:
    with open(CACHE, encoding="utf-8") as f:
        return json.load(f)


def common_kwargs(end_ts: int) -> Dict[str, Any]:
    return dict(
        initial_balance=float(config.INITIAL_BALANCE),
        leverage=int(config.LEVERAGE),
        risk_pct=float(config.RISK_PER_TRADE_PCT),
        equal_margin_pct=float(config.FIXED_MARGIN_PCT),
        cap_risk_pct=float(config.MAX_RISK_PER_TRADE_PCT),
        max_slots_override=int(config.MAX_CONCURRENT_POSITIONS),
        big_runner_mode=True,
        legacy_churn_mode=False,
        max_spike_5m=float(config.MAX_ENTRY_5M_SPIKE_PCT),
        btc_ema63_align=bool(config.ENABLE_BTC_MACRO_ALIGNMENT),
        use_ml_hybrid=False,
        end_ts=int(end_ts),
        smart_money_tg_mode=True,
        smart_money_tg_min_adx=float(config.SMART_MONEY_TG_MIN_ADX),
        smart_money_tg_min_rvol=float(config.SMART_MONEY_TG_MIN_RVOL),
        smart_money_tg_max_ema_ext=float(config.SMART_MONEY_TG_MAX_EMA_EXT),
        smart_money_tg_max_sl=float(config.SMART_MONEY_TG_MAX_SL),
        smart_money_tg_require_bos=bool(config.SMART_MONEY_TG_REQUIRE_BOS),
        smart_money_tg_require_macro=bool(config.SMART_MONEY_TG_REQUIRE_MACRO),
        smart_money_tg_require_anti_wall=bool(config.SMART_MONEY_TG_REQUIRE_ANTI_WALL),
        smart_money_tg_require_vol=bool(config.SMART_MONEY_TG_REQUIRE_VOL),
        smart_money_tg_adaptive_tp=bool(config.SMART_MONEY_TG_ADAPTIVE_TP),
        smart_money_tg_tp1_r=float(config.SMART_MONEY_TG_TP1_R),
        smart_money_tg_tp2_r=float(config.SMART_MONEY_TG_TP2_R),
        smart_money_tg_tp3_r=float(config.SMART_MONEY_TG_TP3_R),
        smart_money_tg_safe_r=float(config.SMART_MONEY_TG_SAFE_R),
        smart_money_tg_tp_mult_min=float(config.SMART_MONEY_TG_TP_MULT_MIN),
        smart_money_tg_tp_mult_max=float(config.SMART_MONEY_TG_TP_MULT_MAX),
    )


def run_one(data, pre, label: str, start_ts: int, end_ts: int, overrides: Dict[str, Any]) -> Dict[str, Any]:
    kw = common_kwargs(end_ts)
    kw["start_ts"] = int(start_ts)
    kw.update(overrides)
    r = simulate_strategy(data, precomputed=pre, **kw)
    return {
        "window": label,
        "start_ts": int(start_ts),
        "end_ts": int(end_ts),
        "overrides": overrides,
        "result": r,
    }


def score(r: Dict[str, Any]) -> float:
    return round(
        r["net_pnl"]
        - 0.3 * r["max_drawdown_pct"]
        + 10.0 * (r["profit_factor"] - 1.0)
        + 15.0 * r["expectancy_r"],
        3,
    )


def main():
    data = load_cache()
    pre = precompute_indicators(data)
    ts = [int(c["time"]) for v in data.values() for c in v]
    end_ts = max(ts)

    variants = [
        {"tg_safe_lock_r": 0.15, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.25, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.35, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.65, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.80, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 1.00, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.20, "tg_tp2_share": 0.20, "tg_tp3_share": 0.20},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.30, "tg_tp2_share": 0.30, "tg_tp3_share": 0.20},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.15, "tg_tp2_share": 0.25, "tg_tp3_share": 0.35},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.30, "tg_tp2_share": 0.20, "tg_tp3_share": 0.30},
        {"tg_safe_lock_r": 0.50, "tg_tp1_share": 0.25, "tg_tp2_share": 0.25, "tg_tp3_share": 0.25,
         "smart_money_tg_tp1_r": 1.10, "smart_money_tg_tp2_r": 1.80, "smart_money_tg_tp3_r": 3.00},
    ]

    results: List[Dict[str, Any]] = []
    for i, ov in enumerate(variants, 1):
        day = run_one(data, pre, "1d", end_ts - DAY_MS, end_ts, ov)
        week = run_one(data, pre, "7d", end_ts - WEEK_MS, end_ts, ov)
        combined = round(score(day["result"]) + score(week["result"]), 3)
        row = {"variant": ov, "combined": combined, "day": day, "week": week}
        results.append(row)
        print(
            f"{i}/{len(variants)} combined={combined} "
            f"day_pnl={day['result']['net_pnl']:+.2f} day_pf={day['result']['profit_factor']} "
            f"week_pnl={week['result']['net_pnl']:+.2f} week_pf={week['result']['profit_factor']} "
            f"safe_lock={ov['tg_safe_lock_r']} shares={ov['tg_tp1_share']}/{ov['tg_tp2_share']}/{ov['tg_tp3_share']}",
            flush=True,
        )

    results.sort(key=lambda x: x["combined"], reverse=True)
    best = results[0]
    payload = {
        "note": "Realistic 5m backtest, current sizing, current SMART_MONEY_TG entry, stop checked before TP, fees included.",
        "cache": CACHE,
        "data_end_ts": end_ts,
        "sizing": {
            "initial_balance": float(config.INITIAL_BALANCE),
            "leverage": int(config.LEVERAGE),
            "margin_pct": float(config.FIXED_MARGIN_PCT),
            "risk_cap_pct": float(config.MAX_RISK_PER_TRADE_PCT),
            "max_slots": int(config.MAX_CONCURRENT_POSITIONS),
        },
        "best": best,
        "all": results,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    print("\nBEST", json.dumps(best, ensure_ascii=False, indent=2), flush=True)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
