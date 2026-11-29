"""Реальный бэктест на всех вариантах рынка (бык/медведь/флэт)."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy
from oos_backtest import base_kwargs

DIR = "/tmp/backtest_optimizer/regimes"
OUT = "/tmp/backtest_optimizer/regime_results.json"
WEEK_MS = 7 * 24 * 60 * 60 * 1000


def main():
    files = sorted(f for f in os.listdir(DIR) if f.endswith(".json"))
    out = []
    for f in files:
        path = os.path.join(DIR, f)
        data = json.load(open(path, encoding="utf-8"))
        if not data or "BTCUSDT" not in data:
            print(f"{f}: SKIP (no BTC / empty)", flush=True)
            continue
        pre = precompute_indicators(data)
        ts = [int(c["time"]) for v in data.values() for c in v]
        tmin, tmax = min(ts), max(ts)

        # Используем последние 7 дней каждого окна, чтобы сравнить режимы честно.
        kw = base_kwargs()
        kw.update(
            start_ts=int(tmax - WEEK_MS), end_ts=int(tmax),
            max_slots_override=int(config.MAX_CONCURRENT_POSITIONS),
            tg_safe_lock_r=float(config.SMART_MONEY_TG_SAFE_LOCK_R),
        )
        r = simulate_strategy(data, precomputed=pre, **kw)
        btc = data["BTCUSDT"]
        bchg = (btc[-1]["close"] / btc[0]["close"] - 1) * 100

        if bchg > 4:
            regime = "🐂 БЫК"
        elif bchg < -4:
            regime = "🐻 МЕДВЕДЬ"
        else:
            regime = "↔️ ФЛЭТ"

        row = {
            "file": f, "regime": regime, "btc_change_pct": round(bchg, 1),
            "pairs": len(data), "bars": len(ts), "result": r,
        }
        out.append(row)
        print(
            f"{f:20} {regime:14} BTC={bchg:+5.1f}% pairs={len(data):3} | "
            f"PnL={r['net_pnl']:+8.2f} PF={r['profit_factor']:.2f} WR={r['win_rate']}% "
            f"trades={r['total_trades']:4} DD={r['max_drawdown_pct']:.0f}% exp={r['expectancy_r']:.3f}",
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as fp:
        json.dump(out, fp, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)

    pos = sum(1 for r in out if r["result"]["net_pnl"] > 0)
    print(f"\nИТОГО: {pos}/{len(out)} режимов в плюс", flush=True)


if __name__ == "__main__":
    main()
