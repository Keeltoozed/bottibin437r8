"""
Честный out-of-sample бэктест на НОВЫХ данных, скачанных из интернета
(период 01.11–15.11.2026, отсутствовал в кэше, на котором подбирались параметры).
"""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config
from realistic_backtest_7d import precompute_indicators, simulate_strategy

OOS = "/tmp/backtest_optimizer/binance_5m_oos_14d.json"
OUT = "/tmp/backtest_optimizer/oos_results.json"
DAY_MS = 24 * 60 * 60 * 1000
WEEK_MS = 7 * DAY_MS


def base_kwargs() -> Dict[str, Any]:
    return dict(
        initial_balance=float(config.INITIAL_BALANCE),
        leverage=int(config.LEVERAGE),
        risk_pct=float(config.RISK_PER_TRADE_PCT),
        equal_margin_pct=float(config.FIXED_MARGIN_PCT),
        cap_risk_pct=float(config.MAX_RISK_PER_TRADE_PCT),
        big_runner_mode=True,
        legacy_churn_mode=False,
        max_spike_5m=float(config.MAX_ENTRY_5M_SPIKE_PCT),
        btc_ema63_align=bool(config.ENABLE_BTC_MACRO_ALIGNMENT),
        use_ml_hybrid=False,
        smart_money_tg_mode=True,
        smart_money_tg_min_adx=float(config.SMART_MONEY_TG_MIN_ADX),
        smart_money_tg_min_rvol=float(config.SMART_MONEY_TG_MIN_RVOL),
        smart_money_tg_max_ema_ext=float(config.SMART_MONEY_TG_MAX_EMA_EXT),
        smart_money_tg_max_sl=float(config.SMART_MONEY_TG_MAX_SL),
        smart_money_tg_require_bos=bool(config.SMART_MONEY_TG_REQUIRE_BOS),
        smart_money_tg_require_macro=bool(config.SMART_MONEY_TG_REQUIRE_MACRO),
        smart_money_tg_require_anti_wall=bool(config.SMART_MONEY_TG_REQUIRE_ANTI_WALL),
        smart_money_tg_require_vol=bool(config.SMART_MONEY_TG_REQUIRE_VOL),
        smart_money_tg_adaptive_tp=bool(config.SMART_MONEY_TG_ADAPTIVE_TP),
        smart_money_tg_tp1_r=float(config.SMART_MONEY_TG_TP1_R),
        smart_money_tg_tp2_r=float(config.SMART_MONEY_TG_TP2_R),
        smart_money_tg_tp3_r=float(config.SMART_MONEY_TG_TP3_R),
        smart_money_tg_safe_r=float(config.SMART_MONEY_TG_SAFE_R),
        smart_money_tg_tp_mult_min=float(config.SMART_MONEY_TG_TP_MULT_MIN),
        smart_money_tg_tp_mult_max=float(config.SMART_MONEY_TG_TP_MULT_MAX),
        tg_tp1_share=0.25, tg_tp2_share=0.25, tg_tp3_share=0.25,
    )


def run(data, pre, start_ts, end_ts, **overrides) -> Dict[str, Any]:
    kw = base_kwargs()
    kw["start_ts"] = int(start_ts)
    kw["end_ts"] = int(end_ts)
    kw.update(overrides)
    return simulate_strategy(data, precomputed=pre, **kw)


def main():
    data = json.load(open(OOS, encoding="utf-8"))
    pre = precompute_indicators(data)
    ts = [int(c["time"]) for v in data.values() for c in v]
    t_min, t_max = min(ts), max(ts)
    print(
        f"OOS data: {len(data)} pairs, {len(ts)} bars, "
        f"{__import__('datetime').datetime.fromtimestamp(t_min/1000, __import__('datetime').timezone.utc).isoformat()}"
        f" -> {__import__('datetime').datetime.fromtimestamp(t_max/1000, __import__('datetime').timezone.utc).isoformat()}",
        flush=True,
    )

    windows = [
        ("last_1d", t_max - DAY_MS, t_max),
        ("last_7d", t_max - WEEK_MS, t_max),
        ("first_7d", t_min, t_min + WEEK_MS),
    ]

    variants = [
        ("CURRENT 6slots lock1.15", 6, 1.15),
        ("6slots lock1.00", 6, 1.00),
        ("10slots lock1.00", 10, 1.00),
        ("11slots lock1.15", 11, 1.15),
        ("12slots lock1.00", 12, 1.00),
        ("OLD 15slots lock1.00", 15, 1.00),
        ("20slots lock1.00", 20, 1.00),
    ]

    out = []
    for name, slots, lock in variants:
        ov = dict(max_slots_override=int(slots), tg_safe_lock_r=float(lock))
        wruns = {label: run(data, pre, s, e, **ov) for label, s, e in windows}
        pnls = [wruns[l]["net_pnl"] for l, _, _ in windows]
        row = {
            "name": name,
            "slots": slots,
            "safe_lock_r": lock,
            "positive_windows": sum(1 for p in pnls if p > 0),
            "total_pnl": round(sum(pnls), 2),
            "worst_pnl": round(min(pnls), 2),
            "windows": wruns,
        }
        out.append(row)
        l1, l7, f7 = wruns["last_1d"], wruns["last_7d"], wruns["first_7d"]
        print(
            f"{name:26} | 1d={l1['net_pnl']:+8.2f} 7d={l7['net_pnl']:+8.2f}(pf={l7['profit_factor']:.2f},dd={l7['max_drawdown_pct']:.0f}%) "
            f"first7={f7['net_pnl']:+8.2f}(pf={f7['profit_factor']:.2f}) | pos={row['positive_windows']}/3 worst={min(pnls):+.2f}",
            flush=True,
        )

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({
            "source": "fapi.binance.com (internet, fresh download)",
            "data_file": OOS,
            "windows": [{"label": l, "start": s, "end": e} for l, s, e in windows],
            "variants": out,
        }, f, ensure_ascii=False, indent=2)
    print(f"Saved: {OUT}", flush=True)


if __name__ == "__main__":
    main()
