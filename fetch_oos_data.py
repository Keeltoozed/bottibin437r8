"""
Скачивает НОВЫЕ данные с Binance Futures (интернет), которые НЕ были в кэше.
Используется для честного out-of-sample бэктеста.
"""
from __future__ import annotations

import concurrent.futures
import datetime
import json
import os
import time
import urllib.request
from typing import Any, Dict, List

CACHE = "/tmp/backtest_optimizer/binance_5m_14d_cache.json"
OUT = "/tmp/backtest_optimizer/binance_5m_oos_14d.json"

BASE = "https://fapi.binance.com/fapi/v1/klines"
INTERVAL = "5m"
MAX_LIMIT = 1500
STEP = MAX_LIMIT * 5 * 60 * 1000  # 5.2 дня


def fetch_range(symbol: str, start: int, end: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    cur = start
    while cur < end:
        url = f"{BASE}?symbol={symbol}&interval={INTERVAL}&limit={MAX_LIMIT}&startTime={cur}&endTime={end}"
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
                "time": int(c[0]),
                "open": float(c[1]), "high": float(c[2]),
                "low": float(c[3]), "close": float(c[4]),
                "volume": float(c[5]), "quote_vol": float(c[7]),
            })
        cur = int(chunk[-1][0]) + 5 * 60 * 1000
        if len(chunk) < MAX_LIMIT:
            break
    return rows


def main():
    cache = json.load(open(CACHE, encoding="utf-8"))
    symbols = list(cache.keys())

    # OOS: 14 дней ПОСЛЕДОВАТЕЛЬНО ПЕРЕД кэшем (совсем другой отрезок рынка).
    cache_start = min(int(c["time"]) for v in cache.values() for c in v)
    end = cache_start - 5 * 60 * 1000
    start = end - 14 * 24 * 60 * 60 * 1000
    print(
        f"OOS window: {datetime.datetime.fromtimestamp(start/1000, datetime.timezone.utc).isoformat()}"
        f" -> {datetime.datetime.fromtimestamp(end/1000, datetime.timezone.utc).isoformat()}",
        flush=True,
    )
    print(f"Fetching {len(symbols)} pairs...", flush=True)

    out: Dict[str, List[Dict[str, Any]]] = {}
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(fetch_range, s, start, end): s for s in symbols}
        for i, fut in enumerate(concurrent.futures.as_completed(futures), 1):
            s = futures[fut]
            try:
                rows = fut.result()
            except Exception as e:
                print(f"  {s}: FAIL {e}", flush=True)
                rows = []
            if rows:
                out[s] = rows
            if i % 10 == 0 or i == len(symbols):
                print(f"  {i}/{len(symbols)} pairs, ok={len(out)}, elapsed={time.time()-t0:.0f}s", flush=True)

    total = sum(len(v) for v in out.values())
    print(f"DONE: {len(out)} pairs, {total} bars, elapsed={time.time()-t0:.0f}s", flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, separators=(",", ":"))
    print(f"Saved: {OUT} ({os.path.getsize(OUT)/1e6:.1f} MB)", flush=True)


if __name__ == "__main__":
    main()
