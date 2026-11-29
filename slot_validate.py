"""Валидация топ-вариантов на 4 окнах, включая среднюю неделю."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from slot_optimizer import load_cache, base_kwargs

DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS
OUT = "/tmp/backtest_optimizer/slot_validate.json"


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
    mid = (t_min + t_max) // 2

    windows = [
        ("last_1d", t_max - DAY_MS, t_max),
        ("last_7d", t_max - WEEK_MS, t_max),
        ("mid_7d", mid - WEEK_MS // 2, mid + WEEK_MS // 2),
        ("first_7d", t_min, t_min + WEEK_MS),
    ]

    variants = [
        ("base_15_lock1.0", 15, 1.00),
        ("small_6_lock1.15", 6, 1.15),
        ("small_6_lock1.00", 6, 1.00),
        ("mid_10_lock1.00", 10, 1.00),
        ("mid_11_lock1.15", 11, 1.15),
        ("big_12_lock1.00", 12, 1.00),
        ("big_12_lock1.15", 12, 1.15),
    ]

    out = []
    print(f"windows: {[(l, s, e) for l, s, e in windows]}", flush=True)
    for name, slots, lock in variants:
        ov = dict(
            max_slots_override=int(slots),
            tg_safe_lock_r=float(lock),
            tg_tp1_share=0.25, tg_tp2_share=0.25, tg_tp3_share=0.25,
        )
        wruns = {label: run(data, pre, s, e, **ov) for label, s, e in windows}
        pnls = [wruns[l]["net_pnl"] for l, _, _ in windows]
        pos = sum(1 for p in pnls if p > 0)
        dd_max = max(wruns[l]["max_drawdown_pct"] for l, _, _ in windows)
        pf_min = min(wruns[l]["profit_factor"] for l, _, _ in windows)
        row = {
            "name": name,
            "slots": slots,
            "safe_lock_r": lock,
            "positive_windows": pos,
            "worst_pnl": round(min(pnls), 2),
            "best_pnl": round(max(pnls), 2),
            "total_pnl": round(sum(pnls), 2),
            "max_dd": dd_max,
            "min_pf": pf_min,
            "windows": wruns,
        }
        out.append(row)
        print(
            f"{name:20} slots={slots:2} lock={lock:.2f} | "
            f"last1={wruns['last_1d']['net_pnl']:+8.2f} last7={wruns['last_7d']['net_pnl']:+8.2f} "
            f"mid7={wruns['mid_7d']['net_pnl']:+8.2f} first7={wruns['first_7d']['net_pnl']:+8.2f} "
            f"| pos={pos}/4 worst={min(pnls):+.2f} maxDD={dd_max:.0f}% minPF={pf_min:.2f}",
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"windows": [l for l, _, _ in windows], "variants": out}, f, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
