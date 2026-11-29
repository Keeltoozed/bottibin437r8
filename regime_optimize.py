"""Ищём настройки, которые прибыльны во ВСЕХ рыночных режимах."""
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
OUT = "/tmp/backtest_optimizer/regime_optimize.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def main():
    regimes = {}
    for f in sorted(os.listdir(DIR)):
        if not f.endswith(".json"):
            continue
        data = json.load(open(os.path.join(DIR, f), encoding="utf-8"))
        if not data or "BTCUSDT" not in data:
            continue
        ts = [int(c["time"]) for v in data.values() for c in v]
        btc = data["BTCUSDT"]
        bchg = (btc[-1]["close"] / btc[0]["close"] - 1) * 100
        regimes[f] = {
            "data": data,
            "pre": precompute_indicators(data),
            "tmax": max(ts),
            "btc_chg": bchg,
        }

    configs = [
        ("current", dict(max_slots_override=6, tg_safe_lock_r=1.5, btc_ema63_align=False)),
        ("btcon", dict(max_slots_override=6, tg_safe_lock_r=1.5, btc_ema63_align=True)),
        ("btcon_lock2", dict(max_slots_override=6, tg_safe_lock_r=2.0, btc_ema63_align=True)),
        ("btcon_lock3", dict(max_slots_override=6, tg_safe_lock_r=3.0, btc_ema63_align=True)),
        ("5slot_btcon", dict(max_slots_override=5, tg_safe_lock_r=1.5, btc_ema63_align=True)),
    ]

    results: List[Dict[str, Any]] = []
    for name, ov in configs:
        row = {"config": name, "params": ov, "regimes": {}}
        pnls = []
        for fname, info in regimes.items():
            kw = base_kwargs()
            kw.update(
                start_ts=int(info["tmax"] - WEEK_MS), end_ts=int(info["tmax"]),
                **ov,
            )
            r = simulate_strategy(info["data"], precomputed=info["pre"], **kw)
            row["regimes"][fname] = {"btc_chg": round(info["btc_chg"], 1), **r}
            pnls.append(r["net_pnl"])
        row["positive"] = sum(1 for p in pnls if p > 0)
        row["total"] = round(sum(pnls), 2)
        row["worst"] = round(min(pnls), 2)
        results.append(row)
        print(
            f"{name:16} pos={row['positive']}/{len(pnls)} total={row['total']:+8.2f} worst={row['worst']:+8.2f} | "
            + " ".join(f"{f.split('.')[0]}={row['regimes'][f]['net_pnl']:+7.1f}" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
