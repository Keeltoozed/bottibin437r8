"""
Smart Money 1 engine (как в TG-боте): BOS + FVG + HTF EMA200 + RSI + ADX + MACD + RVOL, оценка x/7.
Один и тот же код используется и в бэктесте, и в живом боте (compute_features -> signals).
Работает на 15m свечах. HTF EMA200 = 1h EMA200 ~ EMA(800) на 15m.
"""
from __future__ import annotations
import numpy as np
import pandas as pd

COLS = ["time_s", "open", "high", "low", "close", "volume", "quote_vol"]


def _ema(x, span):
    return pd.Series(x).ewm(span=span, adjust=False).mean().values


def _wilder(x, n):
    return pd.Series(x).ewm(alpha=1.0 / n, adjust=False).mean().values


def hs_prev_max(h, n):
    """Максимум high за n баров, НЕ включая текущий."""
    return pd.Series(h).rolling(n).max().shift(1).values


def hs_prev_min(l, n):
    """Минимум low за n баров, НЕ включая текущий."""
    return pd.Series(l).rolling(n).min().shift(1).values


def compute_features(df: pd.DataFrame, btc: pd.DataFrame | None = None, bos_n=(12, 20, 32, 48), warm_bars: int = 850) -> pd.DataFrame:
    o, h, l, c, v, qv = (df[k].values.astype(float) for k in ("open", "high", "low", "close", "volume", "quote_vol"))
    n = len(c)
    f = pd.DataFrame({"time_s": df["time_s"].values.astype(np.int64)})
    prev_c = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))
    atr = _wilder(tr, 14)
    f["atr_pct"] = atr / c
    # RSI
    d = np.diff(c, prepend=c[0])
    up, dn = _wilder(np.maximum(d, 0), 14), _wilder(np.maximum(-d, 0), 14)
    f["rsi"] = 100 - 100 / (1 + up / np.where(dn == 0, 1e-12, dn))
    # ADX / DI
    upm = h - np.r_[h[0], h[:-1]]
    dnm = np.r_[l[0], l[:-1]] - l
    pdm = np.where((upm > dnm) & (upm > 0), upm, 0.0)
    mdm = np.where((dnm > upm) & (dnm > 0), dnm, 0.0)
    atr_s = np.where(atr == 0, 1e-12, atr)
    pdi = 100 * _wilder(pdm, 14) / atr_s
    mdi = 100 * _wilder(mdm, 14) / atr_s
    dx = 100 * np.abs(pdi - mdi) / np.where(pdi + mdi == 0, 1e-12, pdi + mdi)
    f["adx"], f["pdi"], f["mdi"] = _wilder(dx, 14), pdi, mdi
    # MACD
    macd = _ema(c, 12) - _ema(c, 26)
    hist = macd - _ema(macd, 9)
    f["macd_h"] = hist
    f["macd_h_prev"] = np.r_[hist[0], hist[:-1]]
    # EMAs
    # HTF EMA200 (1h) ~ EMA(800) на 15m. У молодых монет (< 850 баров) 800 не прогреть -> берём EMA покороче от доступной истории.
    htf_span = 800 if n >= 850 else max(96, n // 2)
    e21, e50, e63, e200, e800 = _ema(c, 21), _ema(c, 50), _ema(c, 63), _ema(c, 200), _ema(c, htf_span)
    f["e21"], f["e50"], f["e200"] = e21, e50, e200
    f["ext21"] = (c - e21) / c
    f["htf_dist"] = (c - e800) / c
    f["ema_up"] = ((e21 > e50)).astype(int)
    # volume
    qs = pd.Series(qv)
    f["rvol"] = (qs / qs.rolling(20).mean().shift(1)).values
    f["qv24"] = qs.rolling(96).sum().values
    # candle shape
    rng = np.where(h - l == 0, 1e-12, h - l)
    f["clv"] = (c - l) / rng
    f["body"] = np.abs(c - o) / rng
    f["up_wick"] = (h - np.maximum(o, c)) / rng
    f["lo_wick"] = (np.minimum(o, c) - l) / rng
    f["range_atr"] = (h - l) / atr_s
    # returns
    cs = pd.Series(c)
    for k in (1, 4, 16, 96):
        f[f"ret{k}"] = (cs / cs.shift(k) - 1).values
    # BOS (пробой макс/мин за N баров, не включая текущий)
    hs, ls = pd.Series(h), pd.Series(l)
    for N in bos_n:
        f[f"bos_up{N}"] = (c > hs.rolling(N).max().shift(1).values).astype(int)
        f[f"bos_dn{N}"] = (c < ls.rolling(N).min().shift(1).values).astype(int)
    # --- Качество пробоя (новые колонки, старые не менялись) ---
    # squeeze: средний TR последних 6 баров ДО сигнальной свечи / средний TR за 48 баров. < 1 = перед пробоем было сжатие.
    trs = pd.Series(tr)
    f["squeeze"] = (trs.rolling(6).mean().shift(1) / trs.rolling(48).mean().shift(1)).values
    # brk_up_atr / brk_dn_atr: насколько close ушёл за уровень пробоя N=20 в единицах ATR (0.25 = не "тычок", а уверенный выход)
    atr_abs = np.where(atr == 0, 1e-12, atr)
    f["brk_up_atr"] = (c - hs_prev_max(h, 20)) / atr_abs
    f["brk_dn_atr"] = (hs_prev_min(l, 20) - c) / atr_abs
    # base_atr: ширина 20-барной базы перед пробоем в ATR (узкая база = накопленная энергия, широкая = уже шумная болтанка)
    f["base_atr"] = (hs_prev_max(h, 20) - hs_prev_min(l, 20)) / atr_abs
    # FVG в последних 6 барах (трёхсвечный гэп), не закрытый текущей ценой
    fv_up = np.zeros(n); fv_dn = np.zeros(n)
    fv_up[2:] = (l[2:] > h[:-2])
    fv_dn[2:] = (h[2:] < l[:-2])
    f["fvg_up"] = (pd.Series(fv_up).rolling(6).max().fillna(0).values > 0).astype(int)
    f["fvg_dn"] = (pd.Series(fv_dn).rolling(6).max().fillna(0).values > 0).astype(int)
    # raw arrays для симулятора
    f["open"], f["high"], f["low"], f["close"] = o, h, l, c
    f["warm"] = (np.arange(n) >= warm_bars).astype(int)
    # swing structure for SL: min low / max high of last 8 bars
    f["swing_lo8"] = ls.rolling(8).min().values
    f["swing_hi8"] = hs.rolling(8).max().values
    if btc is not None:
        bf = btc.set_index("time_s")
        bc = bf["close"]
        b4 = (bc / bc.shift(4) - 1)
        b16 = (bc / bc.shift(16) - 1)
        be21, be63 = bc.ewm(span=21, adjust=False).mean(), bc.ewm(span=63, adjust=False).mean()
        bm = pd.DataFrame({"btc_ret4": b4, "btc_ret16": b16, "btc_up": (be21 > be63).astype(int)})
        m = f[["time_s"]].join(bm, on="time_s")
        for k in ("btc_ret4", "btc_ret16", "btc_up"):
            f[k] = m[k].values
        f["alpha4"] = f["ret4"] - f["btc_ret4"]
        f["alpha16"] = f["ret16"] - f["btc_ret16"]
    return f


def side_flags(f: pd.DataFrame, side: int, bos_n=20, rsi_lo=52.0, rsi_hi=80.0, adx_min=20.0, rvol_min=1.2):
    """Возвращает (bos, score, parts) для side=+1 (LONG) / -1 (SHORT). score = 0..7."""
    if side > 0:
        bos = f[f"bos_up{bos_n}"].values == 1
        htf = f["htf_dist"].values > 0
        rsi = (f["rsi"].values >= rsi_lo) & (f["rsi"].values <= rsi_hi)
        adx = (f["adx"].values >= adx_min) & (f["pdi"].values > f["mdi"].values)
        fvg = f["fvg_up"].values == 1
        macd = (f["macd_h"].values > 0) & (f["macd_h"].values > f["macd_h_prev"].values)
    else:
        bos = f[f"bos_dn{bos_n}"].values == 1
        htf = f["htf_dist"].values < 0
        rsi = (f["rsi"].values <= 100 - rsi_lo) & (f["rsi"].values >= 100 - rsi_hi)
        adx = (f["adx"].values >= adx_min) & (f["mdi"].values > f["pdi"].values)
        fvg = f["fvg_dn"].values == 1
        macd = (f["macd_h"].values < 0) & (f["macd_h"].values < f["macd_h_prev"].values)
    vol = f["rvol"].values >= rvol_min
    parts = np.vstack([bos, htf, rsi, adx, fvg, macd, vol]).astype(int)
    return bos, parts.sum(axis=0), parts


# ---------------------------------------------------------------- SL / TP
def sl_pct_for(atr_pct: float, sl_atr=2.0, sl_min=0.02, sl_max=0.06) -> float:
    return float(min(sl_max, max(sl_min, sl_atr * atr_pct)))


def simulate_trade(H, L, O, C, i0, side, entry, sl_pct, tps, shares, safe_frac=0.5,
                   ttl=96, fee_buf=0.0012, stop_slip=0.0005):
    """
    i0 = индекс бара входа (вход по open бара i0). Консервативно: стоп проверяется раньше тейка в одном баре,
    гэпы исполняются по цене открытия. После TP1 -> стоп в БУ, после TP2 -> стоп на TP1.
    Возвращает (gross_ret_on_notional, exit_idx, kind).
    """
    d = side
    stop = entry * (1 - d * sl_pct)
    tpp = [entry * (1 + d * sl_pct * r) for r in tps]
    safe_trig = entry * (1 + d * sl_pct * tps[0] * safe_frac) if safe_frac and safe_frac > 0 else None
    be = entry * (1 + d * fee_buf)
    rem, pnl, k, safe_done = 1.0, 0.0, 0, False
    end = min(i0 + ttl, len(C))
    for j in range(i0, end):
        h, l, o = H[j], L[j], O[j]
        if d > 0:
            if l <= stop:
                fill = min(o, stop) * (1 - stop_slip)
                return pnl + rem * (fill / entry - 1), j, ("SL" if k == 0 and not safe_done else "BE")
        else:
            if h >= stop:
                fill = max(o, stop) * (1 + stop_slip)
                return pnl + rem * (1 - fill / entry), j, ("SL" if k == 0 and not safe_done else "BE")
        while k < len(tpp) and ((h >= tpp[k]) if d > 0 else (l <= tpp[k])):
            pnl += shares[k] * sl_pct * tps[k]
            rem -= shares[k]
            k += 1
            stop = be if k == 1 else entry * (1 + d * sl_pct * tps[0])
            if rem <= 1e-9:
                return pnl, j, f"TP{k}"
        if safe_trig is not None and not safe_done and k == 0:
            if (h >= safe_trig) if d > 0 else (l <= safe_trig):
                safe_done = True
                stop = be if d > 0 and be > stop or d < 0 and be < stop else stop
    j = end - 1
    return pnl + rem * d * (C[j] / entry - 1), j, "TTL"


def compute_1h_donchian_features(df: pd.DataFrame, don_n: int = 48, warm_bars: int = 205) -> pd.DataFrame:
    """Точный 1-в-1 расчёт признаков для 1H Donchian Breakout (совпадает с backtest_4m_exact.py)."""
    o = df["open"].astype(float)
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    qv = df["quote_vol"].astype(float)
    n = len(c)

    prev_c = c.shift(1)
    tr = np.maximum(h - l, np.maximum((h - prev_c).abs(), (l - prev_c).abs()))
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()
    atr_pct = atr14 / c

    e20 = c.ewm(span=20, adjust=False).mean()
    e50 = c.ewm(span=50, adjust=False).mean()
    e200 = c.ewm(span=200, adjust=False).mean()

    rvol = qv / qv.rolling(20).mean().shift(1)
    qv24 = qv.rolling(24).sum()
    rng = np.where((h.values - l.values) == 0, 1e-12, h.values - l.values)
    clv = (c.values - l.values) / rng

    don_hi = h.rolling(don_n).max().shift(1)
    don_lo = l.rolling(don_n).min().shift(1)

    return pd.DataFrame({
        "time_s": df["time_s"].values.astype(np.int64),
        "open": o.values,
        "high": h.values,
        "low": l.values,
        "close": c.values,
        "quote_vol": qv.values,
        "atr_pct": atr_pct.values,
        "e20": e20.values,
        "e50": e50.values,
        "e200": e200.values,
        "rvol": rvol.values,
        "qv24": qv24.values,
        "clv": clv,
        "don_hi": don_hi.values,
        "don_lo": don_lo.values,
        "warm": (np.arange(n) >= warm_bars).astype(int),
    })
