"""Тонкий перебор слотов вокруг 10 + проверка качества входов."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from slot_optimizer import load_cache, base_kwargs

DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS
OUT = "/tmp/backtest_optimizer/slot_optimizer_fine.json"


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

    windows = [
        ("last_1d", t_max - DAY_MS, t_max),
        ("last_7d", t_max - WEEK_MS, t_max),
        ("first_7d", t_min, t_min + WEEK_MS),
    ]

    slot_values = [6, 8, 9, 10, 11, 12, 14]
    lock_values = [0.8, 1.0, 1.15]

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

            pnl_sum = last7["net_pnl"] + first7["net_pnl"]
            dd_penalty = 0.25 * (last7["max_drawdown_pct"] + first7["max_drawdown_pct"])
            instability = 0.0
            for r in (last7, first7):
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
                f"{i}/{total} slots={slots:2d} lock={lock:.2f} score={score:8.2f} "
                f"| last1={last1['net_pnl']:+8.2f} last7={last7['net_pnl']:+8.2f}(pf={last7['profit_factor']:.2f},dd={last7['max_drawdown_pct']:.0f}%,exp={last7['expectancy_r']:.3f}) "
                f"first7={first7['net_pnl']:+8.2f}(pf={first7['profit_factor']:.2f},dd={first7['max_drawdown_pct']:.0f}%)",
                flush=True,
            )

    results.sort(key=lambda x: x["score"], reverse=True)
    payload = {
        "note": "Fine slot sweep around 10.",
        "windows": [{"label": l, "start": s, "end": e} for l, s, e in windows],
        "best": results[0],
        "all": results,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    b = results[0]
    print("\n=== TOP 5 ===", flush=True)
    for r in results[:5]:
        print(
            f"slots={r['slots']} lock={r['safe_lock_r']} score={r['score']:.2f} "
            f"last1={r['windows']['last_1d']['net_pnl']:+.2f} last7={r['windows']['last_7d']['net_pnl']:+.2f} "
            f"first7={r['windows']['first_7d']['net_pnl']:+.2f}",
            flush=True,
        )
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
