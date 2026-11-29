"""
Backtest parameter sweep for non-sizing settings.

Finds historical Binance 5m records, caches them, runs a train/test split,
sweeps entry/exit parameters, ranks variants, and compares the result with
local real trade exports. Sizing is intentionally NOT optimized.
"""
from __future__ import annotations

import csv
import glob
import json
import math
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import get_7d_data, precompute_indicators, simulate_strategy

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.environ.get("BACKTEST_OUT_DIR", "/tmp/backtest_optimizer")
os.makedirs(OUT_DIR, exist_ok=True)

CACHE_PATH = os.path.join(OUT_DIR, "binance_5m_14d_cache.json")
RESULTS_PATH = os.path.join(OUT_DIR, "backtest_optimizer_results.json")
BEST_PATH = os.path.join(OUT_DIR, "best_variant.json")

DAYS = int(os.environ.get("BACKTEST_DAYS", "14"))
MAX_PAIRS = int(os.environ.get("BACKTEST_MAX_PAIRS", "120"))
TRAIN_RATIO = float(os.environ.get("BACKTEST_TRAIN_RATIO", "0.70"))

# Never optimize sizing. Keep live sizing exactly as-is.
FIXED_SIZING = dict(
    initial_balance=float(config.INITIAL_BALANCE),
    leverage=int(config.LEVERAGE),
    risk_pct=float(config.RISK_PER_TRADE_PCT),
    equal_margin_pct=float(config.FIXED_MARGIN_PCT),
    cap_risk_pct=float(config.MAX_RISK_PER_TRADE_PCT),
    max_slots_override=int(config.MAX_CONCURRENT_POSITIONS),
    tp1_share=0.0,  # current FULL_HOLD live setting; not optimized here
    big_runner_mode=True,
)

COMMON = dict(
    legacy_churn_mode=False,
    max_spike_5m=float(config.MAX_ENTRY_5M_SPIKE_PCT),
    **FIXED_SIZING,
)


def load_data() -> Dict[str, List[Dict[str, Any]]]:
    if os.path.exists(CACHE_PATH):
        with open(CACHE_PATH, encoding="utf-8") as f:
            cached = json.load(f)
        if cached:
            print(f"Using cached kline records: {CACHE_PATH}; pairs={len(cached)}", flush=True)
            return cached

    data = get_7d_data(prefer_extended_universe=True, days=DAYS, max_pairs=MAX_PAIRS)
    if not data:
        raise RuntimeError("No historical kline records found")

    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f)
    print(f"Saved kline records: {CACHE_PATH}; pairs={len(data)}", flush=True)
    return data


def split_train_test(data: Dict[str, List[Dict[str, Any]]], train_ratio: float):
    all_times = sorted(
        int(c["time"])
        for candles in data.values()
        for c in candles
    )
    if len(all_times) < 1000:
        raise RuntimeError("Not enough records for train/test split")

    cutoff = all_times[int(len(all_times) * train_ratio)]
    warmup_ms = 180 * 300_000

    train: Dict[str, List[Dict[str, Any]]] = {}
    test: Dict[str, List[Dict[str, Any]]] = {}

    for sym, candles in data.items():
        tr = [c for c in candles if int(c["time"]) < cutoff]
        te = [c for c in candles if int(c["time"]) >= cutoff - warmup_ms]
        if len(tr) >= 350:
            train[sym] = tr
        if len(te) >= 350:
            test[sym] = te

    if "BTCUSDT" in data:
        if len([c for c in data["BTCUSDT"] if int(c["time"]) < cutoff]) >= 350:
            train["BTCUSDT"] = [c for c in data["BTCUSDT"] if int(c["time"]) < cutoff]
        if len([c for c in data["BTCUSDT"] if int(c["time"]) >= cutoff - warmup_ms]) >= 350:
            test["BTCUSDT"] = [c for c in data["BTCUSDT"] if int(c["time"]) >= cutoff - warmup_ms]

    return train, test, cutoff


def score_result(r: Dict[str, Any]) -> float:
    # Prefer real profitability, low drawdown, real edge, and not crazy commissions.
    roi = float(r.get("roi_pct", 0.0))
    dd = float(r.get("max_drawdown_pct", 100.0))
    pf = float(r.get("profit_factor", 0.0))
    exp_r = float(r.get("expectancy_r", 0.0))
    wr = float(r.get("win_rate", 0.0))
    trades = int(r.get("total_trades", 0))
    commission = float(r.get("total_commission", 0.0))

    # Penalize no-trade and overtrading variants, but do not optimize sizing.
    trade_penalty = 0.0
    if trades < 5:
        trade_penalty = (5 - trades) * 5.0
    if trades > 600:
        trade_penalty += (trades - 600) * 0.02

    # Penalize unprofitable / negative-edge variants heavily.
    edge_penalty = 0.0
    if pf < 1.0:
        edge_penalty += (1.0 - pf) * 50.0
    if exp_r < 0.0:
        edge_penalty += abs(exp_r) * 50.0
    if roi < 0.0:
        edge_penalty += abs(roi) * 0.25

    return round(
        roi
        - 0.35 * dd
        + 8.0 * (pf - 1.0)
        + 12.0 * exp_r
        + 0.05 * wr
        - 0.02 * commission
        - trade_penalty
        - edge_penalty,
        4,
    )


def evaluate(data, pre, params: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(COMMON)
    merged.update(params)
    r = simulate_strategy(data, precomputed=pre, **merged)
    return {
        "params": params,
        "score": score_result(r),
        "result": {k: v for k, v in r.items() if k != "daily_breakdown"},
    }


def real_export_summary() -> Dict[str, Any]:
    paths = sorted(glob.glob("/Users/taya/Downloads/*export.csv"))
    rows = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    try:
                        pnl = float(row.get("realized_pnl", 0.0) or 0.0)
                        roi = float(row.get("roi_pct", 0.0) or 0.0)
                    except ValueError:
                        continue
                    rows.append({
                        "file": os.path.basename(path),
                        "symbol": row.get("symbol"),
                        "side": row.get("side"),
                        "realized_pnl": pnl,
                        "roi_pct": roi,
                        "reason": row.get("reason"),
                        "closed_at": row.get("closed_at"),
                    })
        except Exception:
            continue

    total_pnl = sum(r["realized_pnl"] for r in rows)
    wins = sum(1 for r in rows if r["realized_pnl"] > 0)
    total = len(rows)
    return {
        "records_found": len(paths),
        "trades": total,
        "wins": wins,
        "losses": total - wins,
        "win_rate": round(wins / total * 100.0, 2) if total else 0.0,
        "total_realized_pnl": round(total_pnl, 4),
        "avg_realized_pnl": round(total_pnl / total, 4) if total else 0.0,
        "sum_roi_pct": round(sum(r["roi_pct"] for r in rows), 4),
        "avg_roi_pct": round(sum(r["roi_pct"] for r in rows) / total, 4) if total else 0.0,
        "note": "Real exports are separate records; not apples-to-apples with train/test kline backtest.",
    }


def main() -> None:
    data = load_data()
    train, test, cutoff = split_train_test(data, TRAIN_RATIO)

    train_pre = precompute_indicators(train)
    test_pre = precompute_indicators(test)

    grid = []
    for smart_tg in (False, True):
        for use_ml_hybrid in (False, True):
            for btc_align in (False, True):
                for tp1_r in (1.35, 1.46, 1.72, 2.0):
                    for max_spike in (2.5, 3.5, 5.0):
                        grid.append(dict(
                            smart_money_tg_mode=smart_tg,
                            use_ml_hybrid=use_ml_hybrid,
                            btc_ema63_align=btc_align,
                            tp1_r=tp1_r,
                            max_spike_5m=max_spike,
                            big_runner_mode=True,
                        ))

    evaluated = []
    for i, params in enumerate(grid, 1):
        train_eval = evaluate(train, train_pre, params)
        test_eval = evaluate(test, test_pre, params)
        train_score = train_eval["score"]
        test_score = test_eval["score"]
        combined_score = round(0.5 * train_score + 0.5 * test_score, 4)
        row = {
            "rank": 0,
            "combined_score": combined_score,
            "train_score": train_score,
            "test_score": test_score,
            "params": params,
            "train_result": train_eval["result"],
            "test_result": test_eval["result"],
        }
        evaluated.append(row)
        print(
            f"{i}/{len(grid)} combined={combined_score} train={train_score} test={test_score} "
            f"smart={params['smart_money_tg_mode']} ml={params['use_ml_hybrid']} "
            f"btc={params['btc_ema63_align']} tp1={params['tp1_r']} spike={params['max_spike_5m']} "
            f"test_pf={test_eval['result'].get('profit_factor')} test_roi={test_eval['result'].get('roi_pct')}",
            flush=True,
        )

    evaluated.sort(key=lambda x: x["combined_score"], reverse=True)
    for i, row in enumerate(evaluated, 1):
        row["rank"] = i

    best = evaluated[0]
    output = {
        "fixed_sizing_not_optimized": FIXED_SIZING,
        "common": {k: v for k, v in COMMON.items() if k not in FIXED_SIZING},
        "data": {
            "pairs_total": len(data),
            "train_pairs": len(train),
            "test_pairs": len(test),
            "cutoff_time_ms": cutoff,
            "train_ratio": TRAIN_RATIO,
            "cache_path": CACHE_PATH,
            "kline_records": sum(len(v) for v in data.values()),
            "existing_logs_found": [
                p for p in [
                    os.path.join(ROOT, "backtest_live.log"),
                    os.path.join(ROOT, "backtest_14d.log"),
                    os.path.join(ROOT, "backtest_full_market.log"),
                ]
                if os.path.exists(p)
            ],
        },
        "real_export_summary": real_export_summary(),
        "best_variant": best,
        "top_10": evaluated[:10],
    }

    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    with open(BEST_PATH, "w", encoding="utf-8") as f:
        json.dump(best, f, ensure_ascii=False, indent=2)

    print("\nBEST_VARIANT", json.dumps(best, ensure_ascii=False, indent=2), flush=True)
    print(f"\nSaved: {RESULTS_PATH}", flush=True)
    print(f"Saved: {BEST_PATH}", flush=True)
    print(f"Cached kline records: {CACHE_PATH}", flush=True)


if __name__ == "__main__":
    main()
