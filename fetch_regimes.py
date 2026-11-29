"""Скачивает 5m данные Binance для разных рыночных режимов (бык/медведь/флэт)."""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import time
import urllib.request
from typing import Any, Dict, List

CACHE = "/tmp/backtest_optimizer/binance_5m_14d_cache.json"
BASE = "https://fapi.binance.com/fapi/v1/klines"
MAX_LIMIT = 1500
STEP = MAX_LIMIT * 5 * 60 * 1000
OUTDIR = "/tmp/backtest_optimizer/regimes"
os.makedirs(OUTDIR, exist_ok=True)

UTC = dt.timezone.utc


def ms(y, m, d, h=0):
    return int(dt.datetime(y, m, d, h, tzinfo=UTC).timestamp() * 1000)


REGIMES = {
    # TRUE BULL: BTC +25% за август 2025
    "bull_aug2025": (ms(2025, 8, 1), ms(2025, 8, 15)),
    # BULL: BTC +12% за апрель 2026
    "bull_apr2026": (ms(2026, 4, 1), ms(2026, 4, 15)),
    # BEAR: BTC -18% за ноябрь 2025
    "bear_nov2025": (ms(2025, 11, 1), ms(2025, 11, 15)),
    # SIDEWAYS: BTC +1.4% за июнь 2025
    "flat_jun2025": (ms(2025, 6, 1), ms(2025, 6, 15)),
    # SIDEWAYS: BTC +3.8% за март 2026
    "flat_mar2026": (ms(2026, 3, 1), ms(2026, 3, 15)),
    # CRASH: BTC -24% за ноябрь 2026 (уже есть OOS, но для полноты)
    "bear_nov2026": (ms(2026, 11, 1), ms(2026, 11, 15)),
}


def fetch_range(symbol: str, start: int, end: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    cur = start
    while cur < end:
        url = f"{BASE}?symbol={symbol}&interval=5m&limit={MAX_LIMIT}&startTime={cur}&endTime={end}"
        for attempt in range(4):
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    chunk = json.load(r)
                break
            except Exception:
                if attempt == 3:
                    return rows
                time.sleep(1.5 * (attempt + 1))
        else:
            return rows
        if not chunk:
            break
        for c in chunk:
            rows.append({
                "time": int(c[0]), "open": float(c[1]), "high": float(c[2]),
                "low": float(c[3]), "close": float(c[4]),
                "volume": float(c[5]), "quote_vol": float(c[7]),
            })
        cur = int(chunk[-1][0]) + 300000
        if len(chunk) < MAX_LIMIT:
            break
    return rows


def main():
    cache = json.load(open(CACHE, encoding="utf-8"))
    symbols = list(cache.keys())
    print(f"Fetching {len(symbols)} pairs for {len(REGIMES)} regimes...", flush=True)

    for name, (start, end) in REGIMES.items():
        t0 = time.time()
        out: Dict[str, List[Dict[str, Any]]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
            futures = {ex.submit(fetch_range, s, start, end): s for s in symbols}
            for fut in concurrent.futures.as_completed(futures):
                s = futures[fut]
                try:
                    rows = fut.result()
                except Exception:
                    rows = []
                if rows:
                    out[s] = rows
        total = sum(len(v) for v in out.values())
        path = os.path.join(OUTDIR, f"{name}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, separators=(",", ":"))
        # BTC change over the window
        btc = out.get("BTCUSDT", [])
        chg = (btc[-1]["close"] / btc[0]["close"] - 1) * 100 if len(btc) > 1 else 0
        print(
            f"{name:16} {dt.datetime.fromtimestamp(start/1000, UTC).date()} -> "
            f"{dt.datetime.fromtimestamp(end/1000, UTC).date()} | {len(out)} pairs {total} bars | BTC {chg:+.1f}% | {time.time()-t0:.0f}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
