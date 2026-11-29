"""Догружает недостающие режимы через SPOT API (фьючерс временно блокирует 418)."""
from __future__ import annotations

import concurrent.futures
import datetime as dt
import json
import os
import time
import urllib.request
from typing import Any, Dict, List

CACHE = "/tmp/backtest_optimizer/binance_5m_14d_cache.json"
BASE = "https://api.binance.com/api/v3/klines"
OUTDIR = "/tmp/backtest_optimizer/regimes"
UTC = dt.timezone.utc


def ms(y, m, d):
    return int(dt.datetime(y, m, d, tzinfo=UTC).timestamp() * 1000)


REGIMES = {
    "bear_nov2025": (ms(2025, 11, 1), ms(2025, 11, 15)),
    "flat_jun2025": (ms(2025, 6, 1), ms(2025, 6, 15)),
    "flat_mar2026": (ms(2026, 3, 1), ms(2026, 3, 15)),
}


def fetch(symbol: str, start: int, end: int) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    cur = start
    while cur < end:
        url = f"{BASE}?symbol={symbol}&interval=5m&limit=1000&startTime={cur}&endTime={end}"
        for a in range(4):
            try:
                with urllib.request.urlopen(url, timeout=25) as r:
                    chunk = json.load(r)
                break
            except Exception:
                if a == 3:
                    return rows
                time.sleep(1 + a)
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
        if len(chunk) < 1000:
            break
    return rows


def main():
    cache = json.load(open(CACHE, encoding="utf-8"))
    symbols = [s for s in cache if s.endswith("USDT")]
    # Спот-символы, которые точно existed: используем только топ-ликвидные
    top = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT",
           "AVAXUSDT", "LINKUSDT", "DOTUSDT", "MATICUSDT", "LTCUSDT", "ATOMUSDT", "UNIUSDT",
           "NEARUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "INJUSDT", "SUIUSDT", "SEIUSDT",
           "TIAUSDT", "JUPUSDT", "PEPEUSDT", "WIFUSDT", "BONKUSDT", "FLOKIUSDT", "FETUSDT",
           "RNDRUSDT", "IMXUSDT", "GRTUSDT", "SANDUSDT", "MANAUSDT", "AAVEUSDT", "CRVUSDT",
           "MKRUSDT", "LDOUSDT", "SNXUSDT", "YFIUSDT", "COMPUSDT", "EGLDUSDT", "FLOWUSDT",
           "CHZUSDT", "XTZUSDT", "EOSUSDT", "TRXUSDT", "BCHUSDT", "ETCUSDT", "FILUSDT",
           "ICPUSDT", "HBARUSDT", "VETUSDT", "ALGOUSDT", "THETAUSDT", "ONEUSDT", "ZECUSDT"]
    symbols = [s for s in top if s in symbols or True]
    print(f"Fetching {len(symbols)} spot pairs...", flush=True)

    for name, (start, end) in REGIMES.items():
        t0 = time.time()
        out: Dict[str, List[Dict[str, Any]]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            futures = {ex.submit(fetch, s, start, end): s for s in symbols}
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
        btc = out.get("BTCUSDT", [])
        chg = (btc[-1]["close"] / btc[0]["close"] - 1) * 100 if len(btc) > 1 else 0
        print(
            f"{name:16} {dt.datetime.fromtimestamp(start/1000, UTC).date()} -> {dt.datetime.fromtimestamp(end/1000, UTC).date()} "
            f"| {len(out)} pairs {total} bars | BTC {chg:+.1f}% | {time.time()-t0:.0f}s",
            flush=True,
        )


if __name__ == "__main__":
    main()
