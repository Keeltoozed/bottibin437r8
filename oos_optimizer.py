"""Перебор параметров на интернет-данных + поиск варианта, стабильного на ОБОИХ наборах."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from oos_backtest import base_kwargs

OOS = "/tmp/backtest_optimizer/binance_5m_oos_14d.json"
TRAIN = "/tmp/backtest_optimizer/binance_5m_14d_cache.json"
OUT = "/tmp/backtest_optimizer/oos_optimizer.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def run(pre, t_min, t_max, **overrides) -> Dict[str, Any]:
    kw = base_kwargs()
    kw["start_ts"] = int(t_max - WEEK_MS)
    kw["end_ts"] = int(t_max)
    kw.update(overrides)
    return simulate_strategy(None, precomputed=pre, **kw)


def main():
    oos = json.load(open(OOS, encoding="utf-8"))
    train = json.load(open(TRAIN, encoding="utf-8"))
    pre_oos = precompute_indicators(oos)
    pre_tr = precompute_indicators(train)
    t_oos = [int(c["time"]) for v in oos.values() for c in v]
    t_tr = [int(c["time"]) for v in train.values() for c in v]
    omin, omax = min(t_oos), max(t_oos)
    tmin, tmax = min(t_tr), max(t_tr)

    slot_values = [5, 6, 7, 8, 10, 12]
    lock_values = [1.0, 1.15, 1.3, 1.5]

    results: List[Dict[str, Any]] = []
    i = 0
    total = len(slot_values) * len(lock_values)
    for slots in slot_values:
        for lock in lock_values:
            i += 1
            ov = dict(max_slots_override=int(slots), tg_safe_lock_r=float(lock))
            oos_r = run(pre_oos, omin, omax, **ov)
            tr_r = run(pre_tr, tmin, tmax, **ov)
            score = round(oos_r["net_pnl"] + tr_r["net_pnl"]
                          - 0.2 * (oos_r["max_drawdown_pct"] + tr_r["max_drawdown_pct"])
                          + 8.0 * ((oos_r["profit_factor"] - 1) + (tr_r["profit_factor"] - 1)), 2)
            row = {
                "slots": slots, "safe_lock_r": lock, "score": score,
                "oos": oos_r, "train": tr_r,
                "both_positive": oos_r["net_pnl"] > 0 and tr_r["net_pnl"] > 0,
            }
            results.append(row)
            print(
                f"{i}/{total} slots={slots:2} lock={lock:.2f} score={score:8.2f} "
                f"| OOS={oos_r['net_pnl']:+8.2f}(pf={oos_r['profit_factor']:.2f},dd={oos_r['max_drawdown_pct']:.0f}%) "
                f"TRAIN={tr_r['net_pnl']:+8.2f}(pf={tr_r['profit_factor']:.2f},dd={tr_r['max_drawdown_pct']:.0f}%) "
                f"both+={row['both_positive']}",
                flush=True,
            )

    results.sort(key=lambda x: x["score"], reverse=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({
            "note": "Combined train+OOS optimization. OOS = fresh internet data Nov 1-15.",
            "best": results[0], "all": results,
        }, f, ensure_ascii=False, indent=2)

    print("\n=== TOP 10 ===", flush=True)
    for r in results[:10]:
        print(
            f"slots={r['slots']:2} lock={r['safe_lock_r']:.2f} score={r['score']:8.2f} "
            f"OOS={r['oos']['net_pnl']:+8.2f} TRAIN={r['train']['net_pnl']:+8.2f} both+={r['both_positive']}",
            flush=True,
        )
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
