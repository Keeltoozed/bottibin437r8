"""Тест EXIT-стратегий: безопасный замок vs свободный ранер."""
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

OUT = "/tmp/backtest_optimizer/exit_strategy_test.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def main():
    regimes = load_regimes()

    strict = {
        "smart_money_tg_min_clv": 0.65,
        "smart_money_tg_min_alpha": 0.8,
        "smart_money_tg_min_rvol": 1.5,
        "smart_money_tg_min_adx2": 25.0,
        "smart_money_tg_max_wick": 0.28,
        "smart_money_tg_min_impulse": 0.2,
        "smart_money_tg_require_ema_align": True,
    }

    variants: List[Dict[str, Any]] = [
        # Разные сейфы при строгом входе
        ("strict_lock05", dict(strict, tg_safe_lock_r=0.5)),
        ("strict_lock15", dict(strict, tg_safe_lock_r=1.5)),
        ("strict_lock30", dict(strict, tg_safe_lock_r=3.0)),
        ("strict_lock99", dict(strict, tg_safe_lock_r=99.0)),
        # Разные доли TP
        ("strict_tp50_25_0", dict(strict, tg_safe_lock_r=1.5, tg_tp1_share=0.50, tg_tp2_share=0.25, tg_tp3_share=0.0)),
        ("strict_tp25_25_25", dict(strict, tg_safe_lock_r=1.5, tg_tp1_share=0.25, tg_tp2_share=0.25, tg_tp3_share=0.25)),
        ("strict_tp10_20_70", dict(strict, tg_safe_lock_r=1.5, tg_tp1_share=0.10, tg_tp2_share=0.20, tg_tp3_share=0.70)),
        ("strict_tp0_0_100", dict(strict, tg_safe_lock_r=1.5, tg_tp1_share=0.0, tg_tp2_share=0.0, tg_tp3_share=1.0)),
        # Один слот
        ("strict_1slot_lock15", dict(strict, max_slots_override=1, tg_safe_lock_r=1.5)),
        ("strict_1slot_lock99", dict(strict, max_slots_override=1, tg_safe_lock_r=99.0)),
        ("strict_2slot_lock15", dict(strict, max_slots_override=2, tg_safe_lock_r=1.5)),
        ("strict_2slot_lock99", dict(strict, max_slots_override=2, tg_safe_lock_r=99.0)),
        ("strict_3slot_lock15", dict(strict, max_slots_override=3, tg_safe_lock_r=1.5)),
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
            f"{name:24} pos={row['positive']}/{len(pnls)} total={row['total']:+8.2f} worst={row['worst']:+8.2f} | "
            + " ".join(f"{f.split('.')[0]}={row['regimes'][f]['net_pnl']:+7.1f}" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
