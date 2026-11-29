"""Оптимизация однслотной стратегии на всех режимах."""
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

OUT = "/tmp/backtest_optimizer/one_slot_optimize.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def main():
    regimes = load_regimes()

    strict_base = {
        "smart_money_tg_min_clv": 0.65,
        "smart_money_tg_min_alpha": 0.8,
        "smart_money_tg_min_rvol": 1.5,
        "smart_money_tg_min_adx2": 25.0,
        "smart_money_tg_max_wick": 0.28,
        "smart_money_tg_min_impulse": 0.2,
        "smart_money_tg_require_ema_align": True,
    }

    variants: List[Dict[str, Any]] = [
        ("1slot_strict", dict(strict_base)),
        ("1slot_strict_tp50", dict(strict_base, tg_tp1_share=0.5, tg_tp2_share=0.25, tg_tp3_share=0.0)),
        ("1slot_strict_tp0", dict(strict_base, tg_tp1_share=0.0, tg_tp2_share=0.0, tg_tp3_share=1.0)),
        ("1slot_clv72", dict(strict_base, smart_money_tg_min_clv=0.72)),
        ("1slot_alpha12", dict(strict_base, smart_money_tg_min_alpha=1.2)),
        ("1slot_adx30", dict(strict_base, smart_money_tg_min_adx2=30.0)),
        ("1slot_rvol20", dict(strict_base, smart_money_tg_min_rvol=2.0)),
        ("1slot_no_ema", dict(strict_base, smart_money_tg_require_ema_align=False)),
        ("1slot_allmax", dict(strict_base, smart_money_tg_min_clv=0.72, smart_money_tg_min_alpha=1.2, smart_money_tg_min_adx2=30.0, smart_money_tg_min_rvol=2.0)),
        ("1slot_ultra", dict(strict_base, smart_money_tg_min_clv=0.75, smart_money_tg_min_alpha=1.5, smart_money_tg_min_adx2=32.0, smart_money_tg_min_rvol=2.2, smart_money_tg_min_impulse=0.35)),
    ]

    results = []
    for name, extra in variants:
        ov = dict(max_slots_override=1, tg_safe_lock_r=1.5)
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
            f"{name:20} pos={row['positive']}/{len(pnls)} total={row['total']:+8.2f} worst={row['worst']:+8.2f} | "
            + " ".join(f"{f.split('.')[0]}={row['regimes'][f]['net_pnl']:+7.1f}(n={row['regimes'][f]['total_trades']})" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
