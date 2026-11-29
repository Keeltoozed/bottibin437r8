"""
SMART MONEY TG parameter sweep.

This is NOT an exact clone of `SMART MONEY 1 BOT`.
Telegram export exposes indicator names, not numeric thresholds/source.
Sweeps only non-sizing parameters on real Binance 5m kline records with train/test split.
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from realistic_backtest_7d import precompute_indicators, simulate_strategy
from backtest_optimizer import COMMON, load_data, score_result, split_train_test

OUT_DIR = os.environ.get("SMART_MONEY_OUT_DIR", "/tmp/smart_money_optimizer")
os.makedirs(OUT_DIR, exist_ok=True)

RESULTS_PATH = os.path.join(OUT_DIR, "smart_money_optimizer_results.json")
BEST_PATH = os.path.join(OUT_DIR, "smart_money_best_variant.json")

GRID = dict(
    smart_money_tg_min_adx=[20.0],
    smart_money_tg_min_rvol=[1.0, 1.8],
    smart_money_tg_max_ema_ext=[0.032, 0.048],
    smart_money_tg_max_sl=[0.028, 0.038],
    max_spike_5m=[2.5, 3.5],
    tp1_r=[1.35],
    btc_ema63_align=[False, True],
    smart_money_tg_require_bos=[True, False],
    smart_money_tg_require_macro=[True],
    smart_money_tg_require_anti_wall=[True],
    smart_money_tg_require_vol=[True],
)


def product(items: List[Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = [{}]
    for key, values in items:
        rows = [dict(row, **{key: value}) for row in rows for value in values]
    return rows


def evaluate(data, pre, params):
    merged = dict(COMMON)
    merged.update(dict(
        smart_money_tg_mode=True,
        use_ml_hybrid=False,
        big_runner_mode=True,
        tp1_share=0.0,
    ))
    merged.update(params)
    r = simulate_strategy(data, precomputed=pre, **merged)
    return {
        "score": score_result(r),
        "result": {k: v for k, v in r.items() if k != "daily_breakdown"},
    }


def main():
    data = load_data()
    train, test, cutoff = split_train_test(data, float(os.environ.get("BACKTEST_TRAIN_RATIO", "0.70")))
    train_pre = precompute_indicators(train)
    test_pre = precompute_indicators(test)

    grid = product(list(GRID.items()))
    # `product` gets `list(GRID.items())`; each item is (key, values)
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
            f"adx={params['smart_money_tg_min_adx']} rvol={params['smart_money_tg_min_rvol']} "
            f"spike={params['max_spike_5m']} sl={params['smart_money_tg_max_sl']} "
            f"tp1={params['tp1_r']} btc={params['btc_ema63_align']} "
            f"bos={params['smart_money_tg_require_bos']} macro={params['smart_money_tg_require_macro']} "
            f"wall={params['smart_money_tg_require_anti_wall']} vol={params['smart_money_tg_require_vol']} "
            f"test_pf={test_eval['result'].get('profit_factor')} test_roi={test_eval['result'].get('roi_pct')}",
            flush=True,
        )

    evaluated.sort(key=lambda x: x["combined_score"], reverse=True)
    for i, row in enumerate(evaluated, 1):
        row["rank"] = i

    output = {
        "note": "Not an exact clone of SMART MONEY 1 BOT; numeric TG thresholds are unknown.",
        "smart_money_tg_mode": True,
        "use_ml_hybrid": False,
        "sizing_not_optimized": COMMON,
        "data": {
            "pairs_total": len(data),
            "train_pairs": len(train),
            "test_pairs": len(test),
            "cutoff_time_ms": cutoff,
            "kline_records": sum(len(v) for v in data.values()),
        },
        "best_variant": evaluated[0] if evaluated else None,
        "top_10": evaluated[:10],
        "all_results": evaluated,
    }

    with open(RESULTS_PATH, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    with open(BEST_PATH, "w", encoding="utf-8") as f:
        json.dump(output["best_variant"], f, ensure_ascii=False, indent=2)

    print("\nBEST_VARIANT", json.dumps(output["best_variant"], ensure_ascii=False, indent=2), flush=True)
    print(f"Saved: {RESULTS_PATH}", flush=True)
    print(f"Saved: {BEST_PATH}", flush=True)


if __name__ == "__main__":
    main()
