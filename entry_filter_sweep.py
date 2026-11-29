"""Перебор новых фильтров входа на всех режимах рынка."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from oos_backtest import base_kwargs

DIR = "/tmp/backtest_optimizer/regimes"
OUT = "/tmp/backtest_optimizer/entry_filter_sweep.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def load_regimes():
    regimes = {}
    for f in sorted(os.listdir(DIR)):
        if not f.endswith(".json"):
            continue
        data = json.load(open(os.path.join(DIR, f), encoding="utf-8"))
        if not data or "BTCUSDT" not in data:
            continue
        ts = [int(c["time"]) for v in data.values() for c in v]
        regimes[f] = {"data": data, "pre": precompute_indicators(data), "tmax": max(ts)}
    return regimes


def main():
    regimes = load_regimes()
    print(f"regimes: {list(regimes)}", flush=True)

    base = dict(
        max_slots_override=6, tg_safe_lock_r=1.5,
        smart_money_tg_min_rvol=1.0,
    )

    # По одному фильтру за раз
    variants: List[Dict[str, Any]] = [
        ("baseline", {}),
        ("alpha0.3", {"smart_money_tg_min_alpha": 0.3}),
        ("alpha0.6", {"smart_money_tg_min_alpha": 0.6}),
        ("alpha1.0", {"smart_money_tg_min_alpha": 1.0}),
        ("clv0.55", {"smart_money_tg_min_clv": 0.55}),
        ("clv0.65", {"smart_money_tg_min_clv": 0.65}),
        ("wick0.25", {"smart_money_tg_max_wick": 0.25}),
        ("imp0.3", {"smart_money_tg_min_impulse": 0.3}),
        ("ema", {"smart_money_tg_require_ema_align": True}),
        ("rvol1.5", {"smart_money_tg_min_rvol": 1.5}),
        ("rvol2.0", {"smart_money_tg_min_rvol": 2.0}),
        ("adx28", {"smart_money_tg_min_adx2": 28.0}),
    ]

    results = []
    for name, extra in variants:
        ov = dict(base); ov.update(extra)
        row = {"name": name, "params": ov, "regimes": {}}
        pnls = []
        for fname, info in regimes.items():
            kw = base_kwargs()
            kw.update(start_ts=int(info["tmax"] - WEEK_MS), end_ts=int(info["tmax"]), **ov)
            r = simulate_strategy(info["data"], precomputed=info["pre"], **kw)
            row["regimes"][fname] = r
            pnls.append(r["net_pnl"])
        row["positive"] = sum(1 for p in pnls if p > 0)
        row["total"] = round(sum(pnls), 2)
        row["worst"] = round(min(pnls), 2)
        results.append(row)
        print(
            f"{name:12} pos={row['positive']}/{len(pnls)} total={row['total']:+8.2f} worst={row['worst']:+8.2f} | "
            + " ".join(f"{f.split('.')[0]}={row['regimes'][f]['net_pnl']:+7.1f}" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
