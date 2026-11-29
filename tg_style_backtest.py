"""Тест TG-стиля: широкий стоп 2-3% и TP1=+8% (2.67R), как в SMART MONEY 1 BOT."""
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

OUT = "/tmp/backtest_optimizer/tg_style_backtest.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def extra_datasets():
    out = load_regimes()
    for name, path in [
        ("oos_nov2026", "/tmp/backtest_optimizer/binance_5m_oos_14d.json"),
        ("train_nov2026", "/tmp/backtest_optimizer/binance_5m_14d_cache.json"),
    ]:
        data = json.load(open(path, encoding="utf-8"))
        ts = [int(c["time"]) for v in data.values() for c in v]
        out[name] = {"data": data, "pre": precompute_indicators(data), "tmax": max(ts)}
    return out


def main():
    regimes = extra_datasets()

    variants: List[Dict[str, Any]] = [
        ("CURRENT_1slot", dict(max_slots_override=1, tg_safe_lock_r=1.5)),
        ("TG_sl18_tp267", dict(
            max_slots_override=1, sl_floor_pct=0.018, sl_cap_pct=0.028, sl_atr_mult=1.5,
            smart_money_tg_tp1_r=2.67, smart_money_tg_tp2_r=4.27, smart_money_tg_tp3_r=7.0,
            smart_money_tg_adaptive_tp=False, tg_safe_lock_r=2.0)),
        ("TG_sl20_tp267_3slot", dict(
            max_slots_override=3, sl_floor_pct=0.020, sl_cap_pct=0.030, sl_atr_mult=1.5,
            smart_money_tg_tp1_r=2.67, smart_money_tg_tp2_r=4.27, smart_money_tg_tp3_r=7.0,
            smart_money_tg_adaptive_tp=False, tg_safe_lock_r=2.0)),
        ("TG_sl18_tp200", dict(
            max_slots_override=1, sl_floor_pct=0.018, sl_cap_pct=0.028, sl_atr_mult=1.5,
            smart_money_tg_tp1_r=2.0, smart_money_tg_tp2_r=3.2, smart_money_tg_tp3_r=5.0,
            smart_money_tg_adaptive_tp=False, tg_safe_lock_r=1.5)),
        ("TG_sl15_tp267", dict(
            max_slots_override=1, sl_floor_pct=0.015, sl_cap_pct=0.025, sl_atr_mult=1.5,
            smart_money_tg_tp1_r=2.67, smart_money_tg_tp2_r=4.27, smart_money_tg_tp3_r=7.0,
            smart_money_tg_adaptive_tp=False, tg_safe_lock_r=1.5)),
    ]

    strict = {
        "smart_money_tg_min_clv": 0.65, "smart_money_tg_min_alpha": 1.2,
        "smart_money_tg_min_rvol": 1.5, "smart_money_tg_min_adx2": 25.0,
        "smart_money_tg_max_wick": 0.28, "smart_money_tg_min_impulse": 0.2,
        "smart_money_tg_require_ema_align": True, "btc_ema63_align": True,
        "smart_money_tg_strict_direction": True,
    }

    results = []
    for name, extra in variants:
        ov = dict(strict); ov.update(extra)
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
            + " ".join(f"{f.split('.')[0][:9]}={row['regimes'][f]['net_pnl']:+7.1f}" for f in regimes),
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(results, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
