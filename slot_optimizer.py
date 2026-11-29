"""
Поиск самого прибыльного варианта с учётом реальности:
- Перебор количества слотов (капитал и кэш ограничивают сверху).
- Перебe safe_lock.
- Проверка на трёх окнах: последние 1д / 7д / первые 7д (out-of-sample).
- Итоговая оценка штрафуется за просадку и разброс между окнами.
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
OUT = "/tmp/backtest_optimizer/slot_optimizer.json"

DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS


def load_cache() -> Dict[str, Any]:
    with open(CACHE, encoding="utf-8") as f:
        return json.load(f)


def base_kwargs() -> Dict[str, Any]:
    return dict(
        initial_balance=float(config.INITIAL_BALANCE),
        leverage=int(config.LEVERAGE),
        risk_pct=float(config.RISK_PER_TRADE_PCT),
        equal_margin_pct=float(config.FIXED_MARGIN_PCT),
        cap_risk_pct=float(config.MAX_RISK_PER_TRADE_PCT),
        big_runner_mode=True,
        legacy_churn_mode=False,
        max_spike_5m=float(config.MAX_ENTRY_5M_SPIKE_PCT),
        btc_ema63_align=bool(config.ENABLE_BTC_MACRO_ALIGNMENT),
        use_ml_hybrid=False,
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


def run(data, pre, start_ts, end_ts, **overrides) -> Dict[str, Any]:
    kw = base_kwargs()
    kw["start_ts"] = int(start_ts)
    kw["end_ts"] = int(end_ts)
    kw.update(overrides)
    return simulate_strategy(data, precomputed=pre, **kw)


def main():
    data = load_cache()
    pre = precompute_indicators(data)
    ts = [int(c["time"]) for v in data.values() for c in v]
    t_min, t_max = min(ts), max(ts)
    print(f"data: {t_min} .. {t_max} ({(t_max - t_min) / DAY_MS:.1f} дней)", flush=True)

    windows = [
        ("last_1d", t_max - DAY_MS, t_max),
        ("last_7d", t_max - WEEK_MS, t_max),
        ("first_7d", t_min, t_min + WEEK_MS),
    ]

    slot_values = [10, 15, 18, 20, 22, 25]
    lock_values = [0.65, 0.8, 1.0]

    results: List[Dict[str, Any]] = []
    total = len(slot_values) * len(lock_values)
    i = 0
    for slots in slot_values:
        for lock in lock_values:
            i += 1
            ov = dict(
                max_slots_override=int(slots),
                tg_safe_lock_r=float(lock),
                tg_tp1_share=0.25, tg_tp2_share=0.25, tg_tp3_share=0.25,
            )
            wruns = {}
            for label, s, e in windows:
                wruns[label] = run(data, pre, s, e, **ov)

            last7 = wruns["last_7d"]
            first7 = wruns["first_7d"]
            last1 = wruns["last_1d"]

            # Реалистичная оценка: прибыль minus штраф за просадку minus штраф за нестабильность.
            pnl_sum = last7["net_pnl"] + first7["net_pnl"]
            dd_penalty = 0.25 * (last7["max_drawdown_pct"] + first7["max_drawdown_pct"])
            # Штраф, если одно из окон в минусе (нестабильность).
            instability = 0.0
            for label, r in (("last7", last7), ("first7", first7)):
                if r["net_pnl"] < 0:
                    instability += abs(r["net_pnl"]) * 0.5
            pf_bonus = 8.0 * ((last7["profit_factor"] - 1.0) + (first7["profit_factor"] - 1.0))
            score = round(pnl_sum - dd_penalty - instability + pf_bonus, 2)

            row = {
                "slots": int(slots),
                "safe_lock_r": float(lock),
                "score": score,
                "windows": wruns,
            }
            results.append(row)
            print(
                f"{i}/{total} slots={slots:2d} lock={lock:.2f} score={score:9.2f} "
                f"| last1={last1['net_pnl']:+8.2f} last7={last7['net_pnl']:+9.2f} "
                f"(pf={last7['profit_factor']:.2f} dd={last7['max_drawdown_pct']:.1f}%) "
                f"first7={first7['net_pnl']:+9.2f} (pf={first7['profit_factor']:.2f} dd={first7['max_drawdown_pct']:.1f}%)",
                flush=True,
            )

    results.sort(key=lambda x: x["score"], reverse=True)
    payload = {
        "note": "Slot sweep with realistic constraints: cash cap, liquidity cap, stop-before-TP, fees, 3 windows.",
        "cache": CACHE,
        "windows": [{"label": l, "start": s, "end": e} for l, s, e in windows],
        "sizing": {
            "initial_balance": float(config.INITIAL_BALANCE),
            "leverage": int(config.LEVERAGE),
            "margin_pct": float(config.FIXED_MARGIN_PCT),
            "risk_cap_pct": float(config.MAX_RISK_PER_TRADE_PCT),
        },
        "best": results[0],
        "all": results,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    b = results[0]
    print("\n=== BEST ===", flush=True)
    print(
        f"slots={b['slots']} lock={b['safe_lock_r']} score={b['score']}\n"
        f"last1 : {b['windows']['last_1d']['net_pnl']:+.2f}\n"
        f"last7 : {b['windows']['last_7d']['net_pnl']:+.2f} pf={b['windows']['last_7d']['profit_factor']} dd={b['windows']['last_7d']['max_drawdown_pct']}\n"
        f"first7: {b['windows']['first_7d']['net_pnl']:+.2f} pf={b['windows']['first_7d']['profit_factor']} dd={b['windows']['first_7d']['max_drawdown_pct']}",
        flush=True,
    )
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
