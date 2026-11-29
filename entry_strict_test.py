"""Тест комбинированных строгих фильтров входа + режим-зависимая логика."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from oos_backtest import base_kwargs
from entry_filter_sweep import load_regimes

OUT = "/tmp/backtest_optimizer/entry_strict_test.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def main():
    regimes = load_regimes()

    variants: List[Dict[str, Any]] = [
        ("baseline", {}),
        ("clv65_alpha06", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6}),
        ("clv65_alpha10", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 1.0}),
        ("clv65_rvol15", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_rvol": 1.5}),
        ("clv65_adx28", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_adx2": 28.0}),
        ("clv65_alpha06_rvol15", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6, "smart_money_tg_min_rvol": 1.5}),
        ("clv65_alpha06_adx28", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6, "smart_money_tg_min_adx2": 28.0}),
        ("clv65_alpha06_ema", {"smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6, "smart_money_tg_require_ema_align": True}),
        ("STRICT_ALL", {
            "smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6,
            "smart_money_tg_min_rvol": 1.5, "smart_money_tg_min_adx2": 28.0,
            "smart_money_tg_max_wick": 0.28, "smart_money_tg_min_impulse": 0.3,
            "smart_money_tg_require_ema_align": True,
        }),
        ("STRICT_2SLOT", {
            "max_slots_override": 2,
            "smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6,
            "smart_money_tg_min_rvol": 1.5, "smart_money_tg_min_adx2": 28.0,
            "smart_money_tg_max_wick": 0.28, "smart_money_tg_min_impulse": 0.3,
            "smart_money_tg_require_ema_align": True,
        }),
        ("STRICT_3SLOT", {
            "max_slots_override": 3,
            "smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 0.6,
            "smart_money_tg_min_rvol": 1.5, "smart_money_tg_min_adx2": 28.0,
            "smart_money_tg_max_wick": 0.28, "smart_money_tg_min_impulse": 0.3,
            "smart_money_tg_require_ema_align": True,
        }),
    ]

    results = []
    for name, extra in variants:
        ov = dict(max_slots_override=6, tg_safe_lock_r=1.5)
        ov.update(extra)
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
            f"{name:18} pos={row['positive']}/{len(pnls)} total={row['total']:+8.2f} worst={row['worst']:+8.2f} | "
            + " ".join(f"{f.split('.')[0]}={row['regimes'][f]['net_pnl']:+7.1f}" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
