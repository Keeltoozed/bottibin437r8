"""
SMART MONEY 15m — живой цикл (бумага по умолчанию), настроен под сигналы TG-канала SMART MONEY 1. Движок тот же, что в бэктесте.
Правило: BOS(20) + оценка x/7 >= SM_MIN_SCORE (3), направление по тренду BTC (EMA96/EMA480 на 15m), ATR 0.8%..5%,
ликвидность 24h >= $1M, окно 08:00-24:00 Киев. Юниверс — ВЕСЬ список фьючерсов (вкл. мелочь и токенизированные акции).
Выход как в канале: SL = 3*ATR (2%..8%), TP1 = 1R (закрываем всю позицию), TP2/TP3 = 1.6R/2.6R (справочно),
"сейф" при 50% пути к TP1 (стоп в безубыток), TTL 24ч. До SM_MAX_SLOTS (15) позиций, маржа SM_MARGIN_PCT, плечо SM_LEVERAGE.
Размер как в TG: сделка SM_NOTIONAL_USDT ($100 позиции при стартовом депозите; SM_REINVEST=true -> растёт вместе с балансом) при плече SM_LEVERAGE (75x) -> маржа ~$1.33.
ИИ-выход: каждые GEMINI_EXIT_INTERVAL_MIN минут (40) Gemini пересматривает ОТКРЫТЫЕ позиции и может закрыть раньше (review_exits). Решения пишутся в GEMINI_EXIT_LOG_FILE.
Это ФОРВАРД-ТЕСТ, не обещание прибыли. Каждый сигнал пишется в SM_LOG_FILE вместе с funding/OI/CVD.
"""
from __future__ import annotations
import asyncio, csv, math, os, time
from typing import Any, Dict, List, Optional, Tuple
import aiohttp
import numpy as np
import pandas as pd
import config
from binance_client import binance_client
from bitget_executor import bitget_executor
from live_executor import live_executor
from tracker import compute_smart_ml_risk, portfolio
from smart_money_engine import compute_1h_donchian_features, compute_features, side_flags, sl_pct_for
from gemini_gate import gemini_gate
from sm_ml_v7 import sm_ml_v7
from sm_exit_ml_v7 import sm_exit_ml_v7
from sm_calm_ml import sm_calm_ml
import sm_calm_day
import v23_meta

BAR = 3600 if getattr(config, "SM_TIMEFRAME", "1h") == "1h" else 900
MIN_BARS = 210 if BAR == 3600 else 900
TF_INTERVAL = "1h" if BAR == 3600 else "15m"
LOG_FIELDS = ["ts", "symbol", "side", "score", "atr_pct", "rsi", "adx", "rvol", "alpha4", "btc_tr", "close", "entry", "sl_pct",
              "tp1", "taker_delta4", "funding", "open_interest", "opened", "skip_reason",
              "clv", "range_atr", "brk_atr", "squeeze", "base_atr", "ai_p", "ai_why"]


EXIT_LOG_FIELDS = ["ts", "symbol", "side", "age_min", "r_now", "mfe_r", "mae_r", "stop_r", "safe", "ai_p", "ai_action", "ai_why", "closed"]

_SHORT = {"n": 0}   # сколько монет пропущено за проход из-за короткой истории (молодые листинги)


def _to_arr(raw: List[Any]) -> np.ndarray:
    """Свечи биржи -> компактный float64-массив [open_ms, o, h, l, c, vol, quote_vol, taker_buy_quote, trades]. Экономит память кэша в ~10 раз."""
    out = []
    for c in raw or []:
        try:
            tbq = float(c[10]) if len(c) > 10 else np.nan
            trd = float(c[8]) if len(c) > 8 else np.nan
            out.append((float(int(c[0])), float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]), float(c[7]), tbq, trd))
        except (ValueError, IndexError, TypeError):
            continue
    return np.array(out, dtype=np.float64).reshape(-1, 9)


def _merge(old: np.ndarray, new: np.ndarray) -> np.ndarray:
    """Объединяет массивы свечей по времени открытия; при совпадении побеждает новая запись."""
    if old.shape[1] != new.shape[1]:
        # Совместимость со старым 8-колоночным кэшем
        if old.shape[1] < 9:
            old = np.column_stack([old, np.full(len(old), np.nan, dtype=np.float64)])
        if new.shape[1] < 9:
            new = np.column_stack([new, np.full(len(new), np.nan, dtype=np.float64)])
    a = np.vstack([old, new])
    a = a[np.argsort(a[:, 0], kind="stable")]
    keep = np.r_[a[1:, 0] != a[:-1, 0], True]
    return a[keep]


def _df_from_arr(a: np.ndarray) -> Optional[pd.DataFrame]:
    if a is None or len(a) == 0:
        return None
    # Время закрытия считаем сами: у Bybit/других зеркал c[6] = время ОТКРЫТИЯ, и формирующаяся свеча считалась закрытой.
    closed = a[(a[:, 0] + BAR * 1000 - 1) < time.time() * 1000]
    if len(closed) < MIN_BARS:
        _SHORT["n"] += 1
        return None
    trd_col = closed[:, 8] if closed.shape[1] > 8 else np.full(len(closed), np.nan, dtype=np.float64)
    return pd.DataFrame({"time_s": (closed[:, 0] // 1000).astype(np.int64), "open": closed[:, 1], "high": closed[:, 2], "low": closed[:, 3],
                         "close": closed[:, 4], "volume": closed[:, 5], "quote_vol": closed[:, 6], "tbq": closed[:, 7], "trades": trd_col})


def _df_from_klines(raw: List[Any]) -> Optional[pd.DataFrame]:
    return _df_from_arr(_to_arr(raw))


class SmartMoneyLive:
    def __init__(self):
        self.is_running = False
        self.last_bar = 0
        self.last_signal_bar: Dict[str, int] = {}
        self.bar_opened: Dict[tuple, int] = {}  # (bar_ts, side_i) -> открыто на этой свече
        self.ema200_bar_opened: Dict[tuple, int] = {}  # V23: (bar_ts, side_i) -> открытий EMA200 Safe
        self.swing1d_bar_opened: Dict[tuple, int] = {}  # V23/V24: (bar_ts, side_i) -> открытий 1D Don14
        self.swing4h_bar_opened: Dict[tuple, int] = {}  # V24: (bar_ts, side_i) -> открытий 4H Don20
        self.calm_bar_opened: Dict[tuple, int] = {}  # (bar_ts, side_i) -> calm-открытий на свече
        self._last_btc_dual_ema: Dict[str, Any] = {"fast": True, "slow": True, "mode": "BOTH"}
        self.paused_dd = False
        self.stats = {"scans": 0, "signals": 0, "opened": 0, "errors": 0}
        self._sems: Dict[int, asyncio.Semaphore] = {}
        self._last_exit_review = 0.0           # время последнего пересмотра позиций Gemini (таймер GEMINI_EXIT_INTERVAL_MIN)
        self._last_exit_ml_review = 0.0        # время последнего пересмотра позиций Bot #2 Exit-ML (каждые 5 мин)
        self._last_radar_refresh = 0.0         # время последнего 15-мин обновления радара 240 пар
        self._last_mkt_breadth = 0.5
        self._kcache: Dict[str, Any] = {}      # sym -> (зеркало, {open_ms: свеча}) — инкрементальная подгрузка баров
        self._oi_snapshots: Dict[str, List[Tuple[int, float]]] = {}   # sym -> [(bar_ts, oi_coins), ...] (до 8 баров)
        self._oi4_cache: Dict[Tuple[str, int], Optional[float]] = {}  # (sym, bar_ts) -> 4h изменение OI в монетах
        self._last_t_map: Dict[str, Dict[str, Any]] = {}

    def _get_sem(self) -> asyncio.Semaphore:
        """Возвращает Semaphore, привязанный к текущему event loop (защита от RuntimeError в Streamlit)."""
        loop_id = id(asyncio.get_running_loop())
        sem = self._sems.get(loop_id)
        if sem is None:
            if len(self._sems) > 4:
                self._sems.clear()
            sem = asyncio.Semaphore(8)
            self._sems[loop_id] = sem
        return sem

    def _evict_kcache(self, keep_syms: set, max_size: int = 260):
        """Держит кэш 1H свечей в строгих рамках <= 260 монет (~5 МБ), защищая память Render."""
        if len(self._kcache) <= max_size:
            return
        for k in list(self._kcache.keys()):
            if k not in keep_syms and len(self._kcache) > max_size:
                self._kcache.pop(k, None)

    def _record_oi_snapshots(self, t_map: Dict[str, Dict[str, Any]], bar_ts: int, keep_syms: set) -> None:
        """Сохраняет почасовые снимки Open Interest (в монетах) с нулевой нагрузкой на API и память."""
        for sym, info in (t_map or {}).items():
            if not isinstance(info, dict):
                continue
            oi_raw = info.get("open_interest")
            if oi_raw is None:
                continue
            try:
                oi_val = float(oi_raw)
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(oi_val) and oi_val > 0.0):
                continue
            snaps = self._oi_snapshots.setdefault(sym, [])
            if snaps and snaps[-1][0] == bar_ts:
                snaps[-1] = (bar_ts, oi_val)
            else:
                snaps.append((bar_ts, oi_val))
                if len(snaps) > 8:
                    del snaps[:-8]
        for sym in list(self._oi_snapshots.keys()):
            if sym not in keep_syms:
                self._oi_snapshots.pop(sym, None)
        cutoff = bar_ts - 2 * BAR
        for k in list(self._oi4_cache.keys()):
            if k[1] < cutoff:
                self._oi4_cache.pop(k, None)

    @staticmethod
    def _calc_oi4_from_pts(pts: List[Tuple[int, float]], bar_ts: int) -> Optional[float]:
        valid = sorted((int(ts_s), float(v)) for ts_s, v in pts if v > 0.0 and math.isfinite(v) and ts_s <= bar_ts + 3600)
        if len(valid) < 2:
            return None
        cur_ts, cur_v = valid[-1]
        target_ts = cur_ts - 4 * 3600
        best = min(valid[:-1], key=lambda item: abs(item[0] - target_ts))
        if abs(best[0] - target_ts) > 3600 or best[1] <= 0.0:
            return None
        return (cur_v - best[1]) / best[1]

    async def _fetch_oi4_change(self, sym: str, bar_ts: int, ticker_info: Optional[Dict[str, Any]] = None) -> Optional[float]:
        """Возвращает 4ч относительное изменение OI в монетах (fail-open: при отсутствии данных возвращает None)."""
        cache_key = (sym, int(bar_ts))
        if cache_key in self._oi4_cache:
            return self._oi4_cache[cache_key]

        # 1. Быстрый локальный путь из накопленных снимков тикера (0 HTTP-запросов)
        snaps = self._oi_snapshots.get(sym) or []
        pts = list(snaps)
        if isinstance(ticker_info, dict) and ticker_info.get("open_interest") is not None:
            try:
                cur_t_oi = float(ticker_info["open_interest"])
                if math.isfinite(cur_t_oi) and cur_t_oi > 0.0:
                    if pts and pts[-1][0] == bar_ts:
                        pts[-1] = (bar_ts, cur_t_oi)
                    else:
                        pts.append((bar_ts, cur_t_oi))
            except (TypeError, ValueError):
                pass
        val = self._calc_oi4_from_pts(pts, bar_ts)
        if val is not None:
            self._oi4_cache[cache_key] = val
            return val

        # 2. Холодный старт (< 4ч аптайма): редкий фолбэк только для Don24-кандидатов, прошедших остальные фильтры
        try:
            sess = await binance_client.get_session()
            tout = aiohttp.ClientTimeout(total=3.0)
            try:
                async with sess.get(
                    "https://api.bybit.com/v5/market/open-interest",
                    params={"category": "linear", "symbol": sym, "intervalTime": "1h", "limit": 6},
                    timeout=tout,
                ) as r:
                    if r.status == 200:
                        data = await r.json()
                        lst = (data.get("result") or {}).get("list") or []
                        bybit_pts = [
                            (int(item["timestamp"]) // 1000, float(item["openInterest"]))
                            for item in lst
                            if item.get("timestamp") and item.get("openInterest") is not None
                        ]
                        val = self._calc_oi4_from_pts(bybit_pts, bar_ts)
            except Exception:
                val = None

            if val is None:
                try:
                    async with sess.get(
                        "https://fapi.binance.com/futures/data/openInterestHist",
                        params={"symbol": sym, "period": "1h", "limit": 6},
                        timeout=tout,
                    ) as r:
                        if r.status == 200:
                            data = await r.json()
                            if isinstance(data, list):
                                bin_pts = [
                                    (int(item["timestamp"]) // 1000, float(item["sumOpenInterest"]))
                                    for item in data
                                    if item.get("timestamp") and item.get("sumOpenInterest") is not None
                                ]
                                val = self._calc_oi4_from_pts(bin_pts, bar_ts)
                except Exception:
                    val = None
        except Exception:
            val = None

        self._oi4_cache[cache_key] = val
        return val

    # ------------------------------------------------------------ данные
    # Параметр "верхняя граница времени" для постраничной подгрузки истории на зеркалах с потолком 200-300 свечей
    _PAGE_PARAM = {"bitget": ("endTime", -1), "okx": ("after", 0), "bybit": ("end", -1)}
    KEEP_BARS = 350 if BAR == 3600 else 1100

    async def _full_history(self, sym: str) -> Tuple[str, Optional[np.ndarray]]:
        """Полная история (1H: >=250 баров за 1 запрос; при необходимости докачиваем страницами, даже если зеркало сменилось по ходу)."""
        req_limit = 300 if BAR == 3600 else 1000
        min_need = 250 if BAR == 3600 else 950
        max_pages = 3 if BAR == 3600 else 8
        raw = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": TF_INTERVAL, "limit": req_limit})
        cur_mirror = binance_client.active_mirror_name
        if not raw:
            return cur_mirror, None
        arr = _to_arr(raw)
        for _ in range(max_pages):
            if len(arr) >= min_need:
                break
            cur_mirror = binance_client.active_mirror_name
            if cur_mirror not in self._PAGE_PARAM:
                break
            pname, shift = self._PAGE_PARAM[cur_mirror]
            page = await binance_client._request_with_fallback(
                "klines", params={"symbol": sym, "interval": TF_INTERVAL, "limit": req_limit, pname: int(arr[:, 0].min()) + shift})
            if not page:
                break
            before = len(arr)
            arr = _merge(arr, _to_arr(page))
            if len(arr) == before:                      # история закончилась (молодая монета)
                break
        return binance_client.active_mirror_name, arr

    async def _klines(self, sym: str) -> Optional[pd.DataFrame]:
        """Свечи (1H по умолчанию). Первый проход качает историю, дальше докачиваем только свежие бары."""
        async with self._get_sem():
            try:
                mirror = binance_client.active_mirror_name
                arr: Optional[np.ndarray] = None
                cached = self._kcache.get(sym)
                if cached and cached[0] == mirror and len(cached[1]):
                    last_open = int(cached[1][-1, 0])
                    need = int((time.time() * 1000 - last_open) // (BAR * 1000)) + 2
                    if need <= 150:
                        page = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": TF_INTERVAL, "limit": max(need, 5)})
                        if page and binance_client.active_mirror_name == mirror:
                            new = _to_arr(page)
                            if len(new) and new[:, 0].min() <= last_open:
                                arr = _merge(cached[1], new)   # новая запись перезаписывает формировавшуюся свечу
                if arr is None:
                    mirror, arr = await self._full_history(sym)
                    if arr is None or len(arr) == 0:
                        return None
                arr = arr[-self.KEEP_BARS:]
                self._kcache[sym] = (mirror, arr)
            except Exception:
                return None
        return _df_from_arr(arr)

    async def _klines_fast(self, sym: str) -> Optional[pd.DataFrame]:
        """Мгновенно отдаёт 1H свечи из кэша без HTTP-запроса, если последняя закрытая свеча уже в памяти."""
        mirror = binance_client.active_mirror_name
        cached = self._kcache.get(sym)
        if cached and cached[0] == mirror and len(cached[1]) >= MIN_BARS:
            last_open = int(cached[1][-1, 0])
            if (time.time() * 1000 - last_open) < 2 * BAR * 1000 - 5000:
                df = _df_from_arr(cached[1])
                if df is not None and len(df) >= MIN_BARS:
                    return df
        return await self._klines(sym)

    async def _fetch_1d_klines(self, sym: str, limit: int = 30) -> Optional[pd.DataFrame]:
        """Загружает закрытые дневные (1D) свечи для V23 движка 1D Don14 Swing."""
        async with self._get_sem():
            try:
                raw = await binance_client._request_with_fallback(
                    "klines", params={"symbol": sym, "interval": "1d", "limit": limit}
                )
                if not raw:
                    return None
                arr = _to_arr(raw)
                if len(arr) == 0:
                    return None
                closed = arr[(arr[:, 0] + 86400 * 1000 - 1) < time.time() * 1000]
                if len(closed) < 18:
                    return None
                return pd.DataFrame({
                    "time_s": (closed[:, 0] // 1000).astype(np.int64),
                    "open": closed[:, 1],
                    "high": closed[:, 2],
                    "low": closed[:, 3],
                    "close": closed[:, 4],
                    "volume": closed[:, 5],
                    "quote_vol": closed[:, 6],
                })
            except Exception:
                return None

    async def _extra(self, sym: str) -> Dict[str, float]:
        """funding и OI — только для лога/накопления данных (в решении не участвуют)."""
        out = {"funding": np.nan, "open_interest": np.nan}
        if binance_client.active_mirror_name != "fapi":
            return out
        try:
            s = await binance_client.get_session()
            base = config.BINANCE_FUTURES_PUBLIC_URL
            async with s.get(f"{base}/fapi/v1/premiumIndex", params={"symbol": sym}) as r:
                if r.status == 200:
                    out["funding"] = float((await r.json()).get("lastFundingRate", "nan"))
            async with s.get(f"{base}/fapi/v1/openInterest", params={"symbol": sym}) as r:
                if r.status == 200:
                    out["open_interest"] = float((await r.json()).get("openInterest", "nan"))
        except Exception:
            pass
        return out

    # ------------------------------------------------------------ правило сигнала
    @staticmethod
    def breakout_quality(f: pd.DataFrame, i: int, side: int) -> Optional[str]:
        """Фильтр "настоящий пробой, а не касание уровня в боковике". Возвращает причину отказа или None, если пробой годный.
        Все пороги — config.SM_* (гипотезы, не проверены бэктестом)."""
        g = lambda k: float(f[k].values[i])
        clv = g("clv")
        if (side > 0 and clv < config.SM_MIN_CLV) or (side < 0 and clv > 1.0 - config.SM_MIN_CLV):
            return "clv"                                   # закрылись не у края свечи -> продавец/покупатель ещё в игре
        if g("range_atr") < config.SM_MIN_RANGE_ATR:
            return "range"                                 # свеча не импульсная
        if g("body") < config.SM_MIN_BODY:
            return "body"
        opp = g("up_wick") if side > 0 else g("lo_wick")
        if opp > config.SM_MAX_OPP_WICK:
            return "wick"
        if g("rvol") < config.SM_MIN_RVOL:
            return "rvol"
        brk = g("brk_up_atr") if side > 0 else g("brk_dn_atr")
        if not brk >= config.SM_MIN_BRK_ATR:               # NaN тоже отсекается
            return "brk_dist"
        sq = g("squeeze")
        if not sq <= config.SM_MAX_SQUEEZE:
            return "no_squeeze"                            # перед пробоем не было сжатия -> уже шумная пила
        if not g("base_atr") <= config.SM_MAX_BASE_ATR:
            return "wide_base"
        return None

    @staticmethod
    def evaluate_1h(f: pd.DataFrame, rej: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
        """Сигналы v6 на ПОСЛЕДНЕЙ закрытой 1H свече: Don48 + EMA20/50/200 + RVOL >= 1.5 + CLV >= 0.55."""
        out: List[Dict[str, Any]] = []
        def _rej(k: str):
            if rej is not None:
                rej[k] = rej.get(k, 0) + 1
        i = len(f) - 1
        if i < 0 or f["warm"].values[i] != 1:
            return out
        qv24 = float(f["qv24"].values[i])
        if not np.isfinite(qv24) or qv24 < config.SM_MIN_QV24:
            _rej("qv24")
            return out
        rvol = float(f["rvol"].values[i])
        if not np.isfinite(rvol) or rvol < config.SM_DON_MIN_RVOL:
            _rej("rvol")
            return out
        atr = float(f["atr_pct"].values[i])
        c_px = float(f["close"].values[i])
        e20 = float(f["e20"].values[i])
        e50 = float(f["e50"].values[i])
        e200 = float(f["e200"].values[i])
        clv = float(f["clv"].values[i])
        dh = float(f["don_hi"].values[i])
        dl = float(f["don_lo"].values[i])
        if not (np.isfinite(atr) and atr > 0 and np.isfinite(dh) and np.isfinite(dl)):
            return out

        min_clv = float(getattr(config, "SM_DON_MIN_CLV", 0.55))
        don_n = int(getattr(config, "SM_DON_N", 48))

        if c_px > dh:
            if clv < min_clv:
                _rej("clv")
            elif not (c_px > e20 > e50 > e200):
                _rej("ema_align")
            else:
                _rej("PASS_DON")
                out.append(dict(side=1, score=7, atr=atr, setup=f"1H_DON{don_n}", rank=rvol, rvol=rvol, clv=clv))
        elif c_px < dl:
            if clv > 1.0 - min_clv:
                _rej("clv")
            elif not (c_px < e20 < e50 < e200):
                _rej("ema_align")
            else:
                _rej("PASS_DON")
                out.append(dict(side=-1, score=7, atr=atr, setup=f"1H_DON{don_n}", rank=rvol, rvol=rvol, clv=clv))
        return out

    @staticmethod
    def evaluate(f: pd.DataFrame, btc_tr: float, rej: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
        """Сигналы v5 на ПОСЛЕДНЕЙ закрытой свече: BOS48 + EMA21 Pullback, по 1h EMA200 (htf_dist) каждой монеты."""
        out = []
        def _rej(k):
            if rej is not None:
                rej[k] = rej.get(k, 0) + 1
        i = len(f) - 1
        if f["warm"].values[i] != 1:
            return out
        if f["qv24"].values[i] < config.SM_MIN_QV24:
            return out
        atr = float(f["atr_pct"].values[i])
        if not (config.SM_MIN_ATR <= atr <= config.SM_MAX_ATR):
            _rej("atr")
            return out

        htf = float(f["htf_dist"].values[i])
        ext21 = float(f["ext21"].values[i])
        rvol = float(f["rvol"].values[i])
        adx = float(f["adx"].values[i])
        clv = float(f["clv"].values[i])
        pdi = float(f["pdi"].values[i])
        mdi = float(f["mdi"].values[i])
        c_px = float(f["close"].values[i])
        o_px = float(f["open"].values[i])
        h_px = float(f["high"].values[i])
        l_px = float(f["low"].values[i])
        e21 = float(f["e21"].values[i]) if "e21" in f.columns else c_px
        e50 = float(f["e50"].values[i]) if "e50" in f.columns else c_px
        e200 = float(f["e200"].values[i]) if "e200" in f.columns else c_px

        matched_sides = set()
        # 1) Setup BOS48 (структурный пробой 48 баров = 12ч)
        for side in (1, -1):
            if config.SM_USE_BTC_REGIME:
                if side > 0 and not btc_tr > config.SM_REGIME_DEAD:
                    continue
                if side < 0 and not btc_tr < -config.SM_REGIME_DEAD:
                    continue
            bos, score, _ = side_flags(f, side, config.SM_BOS_N)
            if not bos[i]:
                continue
            if (side > 0 and htf <= 0) or (side < 0 and htf >= 0):
                _rej("htf")
                continue
            if abs(ext21) > config.SM_BOS_MAX_EXT21:
                _rej("ext21")
                continue
            if score[i] < config.SM_MIN_SCORE:
                _rej("score")
                continue
            if rvol < config.SM_BOS_MIN_RVOL:
                _rej("rvol")
                continue
            if adx < config.SM_BOS_MIN_ADX:
                _rej("adx")
                continue
            if (side > 0 and clv < config.SM_BOS_MIN_CLV) or (side < 0 and clv > 1.0 - config.SM_BOS_MIN_CLV):
                _rej("clv")
                continue
            if config.SM_BREAKOUT_STRICT:
                why = SmartMoneyLive.breakout_quality(f, i, side)
                if why:
                    _rej(why)
                    continue
            _rej("PASS_BOS")
            matched_sides.add(side)
            out.append(dict(side=side, score=int(score[i]), atr=atr, setup=f"BOS{config.SM_BOS_N}", rank=rvol))

        # 2) Setup EMA21 Pullback (откат к EMA21 в выровненном тренде EMA21/50/200 + 1h EMA200)
        if config.SM_ENABLE_PULLBACK and adx >= config.SM_PB_MIN_ADX and rvol >= config.SM_PB_MIN_RVOL:
            for side in (1, -1):
                if side in matched_sides:
                    continue
                if config.SM_USE_BTC_REGIME:
                    if side > 0 and not btc_tr > config.SM_REGIME_DEAD:
                        continue
                    if side < 0 and not btc_tr < -config.SM_REGIME_DEAD:
                        continue
                if side > 0:
                    ok_pb = (e21 > e50 > e200 and htf > 0 and l_px <= e21 * 1.003 and c_px > e21
                             and c_px > o_px and clv >= config.SM_PB_MIN_CLV and pdi > mdi)
                else:
                    ok_pb = (e21 < e50 < e200 and htf < 0 and h_px >= e21 * 0.997 and c_px < e21
                             and c_px < o_px and clv <= 1.0 - config.SM_PB_MIN_CLV and mdi > pdi)
                if ok_pb:
                    _rej("PASS_PB")
                    out.append(dict(side=side, score=6, atr=atr, setup="EMA21_PB", rank=adx * 0.08))
        return out

    # ------------------------------------------------------------ лог
    @staticmethod
    def _log(row: Dict[str, Any]):
        try:
            new = not os.path.exists(config.SM_LOG_FILE)
            with open(config.SM_LOG_FILE, "a", newline="", encoding="utf-8") as fp:
                w = csv.DictWriter(fp, fieldnames=LOG_FIELDS)
                if new:
                    w.writeheader()
                w.writerow({k: row.get(k, "") for k in LOG_FIELDS})
        except Exception as e:
            print(f"⚠️ [SM] не удалось записать лог: {e}", flush=True)

    def _heavy(self, work, btc, btc_tr, rej=None, mkt_breadth: float = 0.5, calm_active: bool = False, mkt_er24: float = 0.30):
        """Тяжёлая часть (pandas + ML v7 + Calm-ML): признаки и оценка сигнала. Запускается в отдельном потоке."""
        cands = []
        use_1h = (BAR == 3600)
        don_n = int(getattr(config, "SM_DON_N", 24))
        ml_on = use_1h and bool(getattr(config, "SM_ML_V7_ENABLED", True))
        calm_ml_on = use_1h and bool(getattr(config, "SM_CALM_ML_ENABLED", True))
        ml_min_p = float(getattr(config, "SM_ML_V7_MIN_PROB", 0.22))
        min_alpha24 = float(getattr(config, "SM_MIN_ALPHA24", 0.030))
        sort_by_alpha24 = bool(getattr(config, "SM_SORT_BY_ALPHA24", True))
        btc_ema_max_ext = float(getattr(config, "SM_BTC_EMA_MAX_EXT", 0.002))
        btc_max_1h = float(getattr(config, "SM_BTC_MAX_1H_MOVE", 0.012))
        v23_on = use_1h and bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))
        v24_on = use_1h and (not v23_on) and bool(getattr(config, "SM_V24_UNIFIED_ENABLED", True))
        de_fast_sp = max(5, int(getattr(config, "SM_V24_DUAL_EMA_FAST", 50)))
        de_slow_sp = max(de_fast_sp, int(getattr(config, "SM_V24_DUAL_EMA_SLOW", 150)))
        btc_btr = 0.0
        btc_r1 = float("nan")
        btc_bull = True
        btc_bull_fast = True
        btc_bull_slow = True
        if use_1h and btc is not None and len(btc) >= 2:
            _c_prev = float(btc["close"].values[-2])
            _c_now = float(btc["close"].values[-1])
            if _c_prev > 0 and np.isfinite(_c_prev) and np.isfinite(_c_now):
                btc_r1 = _c_now / _c_prev - 1.0
        if use_1h and btc is not None and len(btc) >= 50:
            _bc_s = pd.Series(btc["close"].values.astype(np.float64))
            _bc_last = float(_bc_s.iloc[-1])
            _be20 = float(_bc_s.ewm(span=20, adjust=False).mean().iloc[-1])
            _be50 = float(_bc_s.ewm(span=50, adjust=False).mean().iloc[-1])
            if np.isfinite(_be20) and np.isfinite(_be50) and _be50 > 0:
                btc_btr = _be20 / _be50 - 1.0
                btc_bull = bool(_be20 >= _be50)
            _be_fast = float(_bc_s.ewm(span=de_fast_sp, adjust=False).mean().iloc[-1])
            if np.isfinite(_be_fast) and _be_fast > 0:
                btc_bull_fast = bool(_bc_last > _be_fast)
            if len(btc) >= de_slow_sp:
                _be_slow = float(_bc_s.ewm(span=de_slow_sp, adjust=False).mean().iloc[-1])
                if np.isfinite(_be_slow) and _be_slow > 0:
                    btc_bull_slow = bool(_bc_last > _be_slow)
                else:
                    btc_bull_slow = btc_bull_fast
            else:
                btc_bull_slow = btc_bull_fast
            if len(btc) >= 200:
                _be200 = float(_bc_s.ewm(span=200, adjust=False).mean().iloc[-1])
                if np.isfinite(_be200) and _be200 > 0:
                    btc_bull = bool(_bc_last > _be200)
        if use_1h:
            _de_mode = "LONG" if (btc_bull_fast and btc_bull_slow) else ("SHORT" if ((not btc_bull_fast) and (not btc_bull_slow)) else "BOTH")
            self._last_btc_dual_ema = {"fast": btc_bull_fast, "slow": btc_bull_slow, "mode": _de_mode}
        _btc_r24_vec = None
        _btc_r24_std = 0.0
        if use_1h and btc is not None and len(btc) >= 25:
            _btc_c25 = btc["close"].values[-25:].astype(np.float64)
            _btc_r24_vec = _btc_c25[1:] / np.where(_btc_c25[:-1] > 0, _btc_c25[:-1], np.nan) - 1.0
            _btc_r24_std = float(np.nanstd(_btc_r24_vec)) if np.isfinite(_btc_r24_vec).all() else 0.0

        def _td4(df_):
            qv = df_["quote_vol"].values; tb = df_["tbq"].values
            with np.errstate(all="ignore"):
                return float(np.nanmean((2 * tb[-4:] - qv[-4:]) / np.where(qv[-4:] == 0, np.nan, qv[-4:]))) if not np.isnan(tb[-4:]).all() else float("nan")

        for s, df in work:
            try:
                if use_1h:
                    f = compute_1h_donchian_features(df[["time_s", "open", "high", "low", "close", "quote_vol"]], don_n=don_n)
                    sgs = self.evaluate_1h(f, rej)
                else:
                    f = compute_features(df[["time_s", "open", "high", "low", "close", "volume", "quote_vol"]], btc)
                    sgs = self.evaluate(f, btc_tr, rej)
                td4_val = None
                c_arr = df["close"].values
                coin_r24 = float(c_arr[-1] / c_arr[-25] - 1.0) if (len(c_arr) >= 25 and c_arr[-25] > 0) else float("nan")
                corr_btc = float("nan")
                if use_1h and _btc_r24_vec is not None and _btc_r24_std > 1e-9 and len(c_arr) >= 25:
                    _cc25 = c_arr[-25:].astype(np.float64)
                    if np.all(_cc25 > 0):
                        _cr24 = _cc25[1:] / _cc25[:-1] - 1.0
                        if np.isfinite(_cr24).all() and float(np.std(_cr24)) > 1e-9:
                            _cv = float(np.corrcoef(_cr24, _btc_r24_vec)[0, 1])
                            if math.isfinite(_cv):
                                corr_btc = round(_cv, 3)
                for sg in sgs:
                    alpha24 = float(sg["side"]) * (coin_r24 - float(btc_tr)) if (np.isfinite(coin_r24) and np.isfinite(btc_tr)) else float("nan")
                    if use_1h and btc_ema_max_ext < 9.0 and np.isfinite(btc_btr):
                        if float(sg["side"]) * btc_btr > btc_ema_max_ext:
                            if rej is not None:
                                rej["btc_chase"] = rej.get("btc_chase", 0) + 1
                            continue
                    if use_1h and btc_max_1h < 9.0 and np.isfinite(btc_r1) and abs(btc_r1) > btc_max_1h:
                        if rej is not None:
                            rej["btc_1h_shock"] = rej.get("btc_1h_shock", 0) + 1
                        continue
                    if use_1h and min_alpha24 > -0.9:
                        if (not np.isfinite(alpha24)) or alpha24 < min_alpha24:
                            if rej is not None:
                                rej["alpha24"] = rej.get("alpha24", 0) + 1
                            continue
                    if np.isfinite(alpha24):
                        sg["alpha24"] = round(alpha24, 5)
                    if np.isfinite(corr_btc):
                        sg["corr_btc"] = corr_btc
                    if use_1h:
                        sg["btc_bull"] = btc_bull
                        sg["btc_bull_fast"] = btc_bull_fast
                        sg["btc_bull_slow"] = btc_bull_slow
                        if v24_on:
                            if int(sg["side"]) == 1 and (not btc_bull_fast) and (not btc_bull_slow):
                                if rej is not None:
                                    rej["btc_dual_ema"] = rej.get("btc_dual_ema", 0) + 1
                                continue
                            if int(sg["side"]) == -1 and btc_bull_fast and btc_bull_slow:
                                if rej is not None:
                                    rej["btc_dual_ema"] = rej.get("btc_dual_ema", 0) + 1
                                continue
                    if ml_on:
                        p = sm_ml_v7.predict_proba(df, btc, sg["side"], mkt_breadth)
                        if p is not None:
                            if p < ml_min_p:
                                if rej is not None:
                                    rej["ml_v7"] = rej.get("ml_v7", 0) + 1
                                continue
                            sg["ml_p"] = p
                            sg["rank"] = p
                    if use_1h and (sort_by_alpha24 or min_alpha24 > -0.9) and np.isfinite(alpha24):
                        sg["rank"] = alpha24
                    if td4_val is None:
                        td4_val = _td4(df)
                    cands.append(dict(sym=s, f=f, close=float(df["close"].values[-1]), taker_delta4=td4_val, **sg))
                if use_1h and calm_active and not sgs:
                    calm_sgs = sm_calm_day.evaluate_calm_1h(
                        df,
                        f,
                        btc,
                        mkt_breadth,
                        sm_ml_v7 if ml_on else None,
                        rej=rej,
                        mkt_er24=mkt_er24,
                        calm_ml_model=sm_calm_ml if calm_ml_on else None,
                    )
                    for csg in calm_sgs:
                        if td4_val is None:
                            td4_val = _td4(df)
                        cands.append(dict(sym=s, f=f, close=float(df["close"].values[-1]), taker_delta4=td4_val, **csg))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] {s}: {type(e).__name__}: {e}", flush=True)
        return cands

    # ------------------------------------------------------------ один проход по закрытию 1H/15m бара
    async def scan_once(self, allow_entries: bool = True):
        self.stats["scans"] += 1
        self._prefer_exchange_mirror()
        if not getattr(config, "SM_TRADE_24H", True) and not config.in_trade_window():
            print("🕗 [SM] вне окна 08:00-24:00 (новые входы не открываем)", flush=True)
            return
        summary = portfolio.get_portfolio_summary()
        eq = summary["equity"]
        peak = max(getattr(portfolio, "peak_equity", eq), eq)
        dd_limit = float(getattr(config, "SM_MAX_DD_STOP", 0.0) or 0.0)
        self.paused_dd = dd_limit > 0.0 and peak > 0 and (peak - eq) / peak >= dd_limit
        if self.paused_dd:
            print(f"🛑 [SM] пауза входов: просадка {(peak-eq)/peak*100:.1f}% >= {dd_limit*100:.0f}%", flush=True)
            return

        btc = await self._klines("BTCUSDT")
        if btc is None:
            print("⚠️ [SM] нет свечей BTC — пропуск прохода", flush=True)
            return
        bc = pd.Series(btc["close"].values)
        btc_tr = float(bc.iloc[-1] / bc.iloc[-min(len(bc), 25)] - 1) if BAR == 3600 else float(bc.ewm(span=96, adjust=False).mean().values[-1] / bc.ewm(span=480, adjust=False).mean().values[-1] - 1)
        # 2-этапный охват 240 крипто-перпов биржи (без лишней нагрузки на RAM и API Render).
        allow_tf = config.SM_ALLOW_TRADFI
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=max(600, config.SM_UNIVERSE * 2), allow_tradfi=allow_tf, ignore_24h_cap=True)
        bad = config.SM_HARD_EXCLUDED if allow_tf else config.EXCLUDED_TICKERS
        ok = [t for t in tickers if t["symbol"].endswith("USDT") and t["symbol"] not in bad
              and (allow_tf or t["symbol"][:-4] not in config.STOCK_TICKER_ROOTS) and t["symbol"] != "BTCUSDT"
              and not t.get("is_new_listing")]
        top = sorted(ok, key=lambda t: float(t.get("volume_24h", 0) or 0), reverse=True)[:config.SM_TOP_N]
        top_set = {t["symbol"] for t in top}
        rest = [t for t in ok if t["symbol"] not in top_set]
        ranked_tickers = top + rest[:max(0, config.SM_UNIVERSE - len(top))]
        syms_all = [t["symbol"] for t in ranked_tickers]
        t_map = {t["symbol"]: t for t in ranked_tickers}

        # Этап 1 (0 доп. API-запросов): Топ-50 по обороту (для ширины рынка) + открытые позы + альты #51..#240 у границ 24h пробоя.
        dist_thr = float(getattr(config, "SM_PREFILTER_DIST_24H", 0.045))
        must_top50 = set(syms_all[:50])
        open_syms = set(portfolio.open_positions.keys())
        fetch_syms: List[str] = []
        for s_cand in syms_all:
            if s_cand in must_top50 or s_cand in open_syms:
                fetch_syms.append(s_cand)
                continue
            t_info = t_map.get(s_cand) or {}
            d_hi = t_info.get("dist_to_high_24h")
            d_lo = t_info.get("dist_to_low_24h")
            chg_24 = abs(float(t_info.get("price_change_24h_pct", 0.0) or 0.0))
            if d_hi is None or d_lo is None or min(float(d_hi), float(d_lo)) <= dist_thr or chg_24 >= 8.0:
                fetch_syms.append(s_cand)

        _SHORT["n"] = 0
        dfs_map: Dict[str, Optional[pd.DataFrame]] = {}
        for chunk_i in range(0, len(fetch_syms), 40):
            chunk = fetch_syms[chunk_i:chunk_i + 40]
            chunk_dfs = await asyncio.gather(*[self._klines(s) for s in chunk])
            for s_c, df_c in zip(chunk, chunk_dfs):
                dfs_map[s_c] = df_c
        self._evict_kcache(set(fetch_syms) | open_syms | {"BTCUSDT"})

        # Дешёвый предфильтр (numpy): тяжёлые признаки считаем только для монет с пробоем Donchian(N) или BOS/PB.
        bar_t = int(btc["time_s"].values[-1])
        self._last_t_map = t_map
        self._record_oi_snapshots(t_map, bar_t, set(syms_all) | open_syms)
        don_n = int(getattr(config, "SM_DON_N", 48))
        don_rv = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
        calm_active = (BAR == 3600) and sm_calm_day.is_calm_regime(btc_tr)
        qv_bars = 24 if BAR == 3600 else 96
        work, stale = [], 0
        for s in fetch_syms:
            df = dfs_map.get(s)
            if df is None:
                continue
            if int(df["time_s"].values[-1]) != bar_t:
                stale += 1
                continue
            c = df["close"].values; h = df["high"].values; l = df["low"].values; qv = df["quote_vol"].values
            if float(qv[-qv_bars:].sum()) < config.SM_MIN_QV24:
                continue
            if BAR == 3600:
                avg_qv20 = float(qv[-21:-1].mean()) if len(qv) >= 21 else 0.0
                has_vol = avg_qv20 > 0 and float(qv[-1]) >= don_rv * 0.95 * avg_qv20
                has_don = (len(c) > don_n + 1) and (c[-1] > h[-(don_n + 1):-1].max() or c[-1] < l[-(don_n + 1):-1].min())
                has_calm = calm_active and sm_calm_day.passes_calm_prefilter(c, h, l, qv)
                if (has_don and has_vol) or has_calm:
                    work.append((s, df))
            else:
                long_ok, short_ok = (btc_tr > config.SM_REGIME_DEAD, btc_tr < -config.SM_REGIME_DEAD) if config.SM_USE_BTC_REGIME else (True, True)
                bos_n = int(getattr(config, "SM_BOS_N", 48))
                pb_on = bool(getattr(config, "SM_ENABLE_PULLBACK", True))
                pb_rv = float(getattr(config, "SM_PB_MIN_RVOL", 1.2))
                has_bos = (len(c) > bos_n + 1) and ((long_ok and c[-1] > h[-(bos_n + 1):-1].max()) or (short_ok and c[-1] < l[-(bos_n + 1):-1].min()))
                avg_qv20 = float(qv[-21:-1].mean()) if len(qv) >= 21 else 0.0
                has_pb_vol = pb_on and avg_qv20 > 0 and float(qv[-1]) >= pb_rv * 0.95 * avg_qv20
                if has_bos or has_pb_vol:
                    work.append((s, df))
        # Ширина рынка (доля монет топ-50 выше 1H EMA50) и средний ER24 рынка для ML v7 / Calm-ML
        ab_cnt, ab_tot = 0, 0
        er_sum, er_tot = 0.0, 0
        for s_b in syms_all[:50]:
            df_b = dfs_map.get(s_b)
            if df_b is not None and len(df_b) >= 60:
                c_b = pd.Series(df_b["close"].values.astype(np.float64))
                if float(c_b.iloc[-1]) > float(c_b.ewm(span=50, adjust=False).mean().iloc[-1]):
                    ab_cnt += 1
                ab_tot += 1
                if len(c_b) >= 26:
                    path24 = float(c_b.diff().abs().iloc[-24:].sum())
                    net24 = abs(float(c_b.iloc[-1]) - float(c_b.iloc[-25]))
                    if path24 > 0 and np.isfinite(net24):
                        er_sum += net24 / path24
                        er_tot += 1
        mkt_breadth = ab_cnt / max(ab_tot, 1) if ab_tot > 0 else 0.5
        mkt_er24 = er_sum / max(er_tot, 1) if er_tot > 0 else 0.30
        self._last_mkt_breadth = mkt_breadth
        self._last_mkt_er24 = mkt_er24

        # V22 FastFail 1H Close: режем ложные пробои до полного стопа строго на закрытии часовой свечи
        await self.review_fast_fail_1h(dfs_map)
        # Bot #2 (Exit-ML v7): сопровождает открытые позиции до открытия новых кандидатов (высвобождая слоты)
        self._last_exit_ml_review = time.time()
        self._last_radar_refresh = self._last_exit_ml_review
        await self.review_exits_ml_v7(btc, mkt_breadth)

        # Очистка старых счётчиков bar_opened (старше 2 баров)
        self.bar_opened = {k: v for k, v in self.bar_opened.items() if bar_t - k[0] <= 2 * BAR}
        self.ema200_bar_opened = {k: v for k, v in self.ema200_bar_opened.items() if bar_t - k[0] <= 2 * BAR}
        self.swing1d_bar_opened = {k: v for k, v in self.swing1d_bar_opened.items() if bar_t - k[0] <= 2 * 86400}
        self.swing4h_bar_opened = {k: v for k, v in self.swing4h_bar_opened.items() if bar_t - k[0] <= 2 * 14400}
        self.calm_bar_opened = {k: v for k, v in self.calm_bar_opened.items() if bar_t - k[0] <= 2 * BAR}
        rej: Dict[str, int] = {}
        cands = await asyncio.to_thread(self._heavy, work, btc, btc_tr, rej, mkt_breadth, calm_active, mkt_er24)
        print(f"🔎 [SM] отказы по фильтрам (кандидатов предфильтра {len(work)}): " + (", ".join(f"{k}={v}" for k, v in sorted(rej.items(), key=lambda kv: -kv[1])) or "нет"), flush=True)
        try:
            import resource
            rss = f" | память процесса ~{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} МБ (лимит Render free 512)"
        except Exception:
            rss = ""
        print(f"📥 [SM] данные [{TF_INTERVAL}]: охват {len(syms_all)} монет (свечи запрошены для {len(fetch_syms)} активных), "
              f"коротких {_SHORT['n']}, не на баре {stale}, предфильтр Don{don_n} {len(work)}{rss}", flush=True)

        # Обновляем счётчики, радар, воронку и статус для HEARTBEAT / дашборда (приоритет слотов: сначала Don24, потом Calm-Day)
        cands.sort(key=lambda c: (not bool(c.get("is_calm", False)), c.get("rank", 0.0), c["score"], c["atr"]), reverse=True)
        v23_on = (BAR == 3600) and bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))
        v24_on = (BAR == 3600) and (not v23_on) and bool(getattr(config, "SM_V24_UNIFIED_ENABLED", True))
        v23_hdr = ""
        if v23_on:
            real_eq_now = float(summary.get("realized_equity", eq) or eq)
            portfolio.v23_meta = v23_meta.ensure_v23_state(getattr(portfolio, "v23_meta", None), real_eq_now)
            day_bucket = (bar_t // 86400) * 86400
            cands_1d: List[Dict[str, Any]] = []
            if day_bucket > int(portfolio.v23_meta.get("last_1d_bar_ts", 0) or 0):
                min_1d_qv = float(getattr(config, "SM_V23_1D_MIN_QV", 5_000_000))
                syms_1d = [
                    t["symbol"] for t in ranked_tickers
                    if float(t.get("volume_24h", 0.0) or 0.0) >= min_1d_qv
                ][:80]
                btc_1d = await self._fetch_1d_klines("BTCUSDT", limit=30)
                if btc_1d is not None:
                    dfs_1d_map: Dict[str, Optional[pd.DataFrame]] = {}
                    for _ci in range(0, len(syms_1d), 25):
                        _ch = syms_1d[_ci:_ci + 25]
                        _res = await asyncio.gather(*[self._fetch_1d_klines(s) for s in _ch])
                        for _sc, _dfc in zip(_ch, _res):
                            if _dfc is not None:
                                dfs_1d_map[_sc] = _dfc
                    cands_1d = v23_meta.compute_1d_don14_signals(dfs_1d_map, btc_1d)
                    portfolio.v23_meta["last_1d_bar_ts"] = int(day_bucket)
                    print(f"📅 [V23 1D-SWING] Закрыт дневной бар: найдено {len(cands_1d)} сигналов Don{int(getattr(config, 'SM_V23_1D_DON_N', 14))}", flush=True)

            don24_raw = [c for c in cands if not c.get("is_calm")]
            calm_raw = [c for c in cands if c.get("is_calm")]
            v23_meta.update_shadow_bar(portfolio.v23_meta, bar_t, dfs_map, don24_raw, cands_1d, btc_tr)
            _switched, _sw_msg = v23_meta.maybe_weekly_switch(portfolio.v23_meta, time.time(), real_eq_now)
            if _sw_msg:
                print(_sw_msg, flush=True)

            prio_order = v23_meta.get_engine_priority_order(portfolio.v23_meta)
            expanded_cands: List[Dict[str, Any]] = []
            for eng in prio_order:
                if eng == "v22":
                    for c_it in sorted(don24_raw, key=lambda x: float(x.get("alpha24", -999.0) or -999.0), reverse=True):
                        c_cp = dict(c_it)
                        c_cp["engine_tag"] = "v22"
                        expanded_cands.append(c_cp)
                elif eng == "ema200":
                    ema_ok = [
                        c_it for c_it in don24_raw
                        if (int(c_it["side"]) > 0 and bool(c_it.get("btc_bull", True)))
                        or (int(c_it["side"]) < 0 and not bool(c_it.get("btc_bull", True)))
                    ]
                    for c_it in sorted(ema_ok, key=lambda x: float(x.get("ml_p", 0.0) or 0.0), reverse=True):
                        c_cp = dict(c_it)
                        c_cp["engine_tag"] = "ema200"
                        expanded_cands.append(c_cp)
                elif eng == "swing1d":
                    for c_it in cands_1d:
                        c_cp = dict(c_it)
                        c_cp["engine_tag"] = "swing1d"
                        c_cp["f"] = pd.DataFrame({"time_s": [int(c_it["bar_ts"])]})
                        c_cp["taker_delta4"] = float("nan")
                        expanded_cands.append(c_cp)
            expanded_cands.extend(calm_raw)
            cands = expanded_cands
            _ld = str(portfolio.v23_meta.get("leader") or "v22")
            _sl_eq = portfolio.v23_meta.get("sleeve_equity") or {}
            _tot_sl = max(sum(float(_sl_eq.get(e, 0.0) or 0.0) for e in v23_meta.ENGINES), 1e-6)
            _ld_pct = int(round(float(_sl_eq.get(_ld, 0.0) or 0.0) / _tot_sl * 100.0))
            v23_hdr = f" 🏆V23:{_ld.upper()}({_ld_pct}%)"
        elif v24_on:
            real_eq_now = float(summary.get("realized_equity", eq) or eq)
            portfolio.v23_meta = v23_meta.ensure_v23_state(getattr(portfolio, "v23_meta", None), real_eq_now)
            portfolio.v23_meta["v24_btc_dual_ema"] = dict(self._last_btc_dual_ema)
            don24_raw = [c for c in cands if not c.get("is_calm")]
            calm_raw = [c for c in cands if c.get("is_calm")]
            cands_1d: List[Dict[str, Any]] = []
            cands_4h: List[Dict[str, Any]] = []

            if bool(getattr(config, "SM_V24_1D_ENABLED", True)):
                day_bucket = (bar_t // 86400) * 86400
                if day_bucket > int(portfolio.v23_meta.get("last_1d_bar_ts", 0) or 0):
                    min_1d_qv = float(getattr(config, "SM_V23_1D_MIN_QV", 5_000_000))
                    syms_1d = [
                        t["symbol"] for t in ranked_tickers
                        if float(t.get("volume_24h", 0.0) or 0.0) >= min_1d_qv
                    ][:80]
                    btc_1d = await self._fetch_1d_klines("BTCUSDT", limit=30)
                    if btc_1d is not None:
                        dfs_1d_map: Dict[str, Optional[pd.DataFrame]] = {}
                        for _ci in range(0, len(syms_1d), 25):
                            _ch = syms_1d[_ci:_ci + 25]
                            _res = await asyncio.gather(*[self._fetch_1d_klines(s) for s in _ch])
                            for _sc, _dfc in zip(_ch, _res):
                                if _dfc is not None:
                                    dfs_1d_map[_sc] = _dfc
                        cands_1d = v23_meta.compute_1d_don14_signals(dfs_1d_map, btc_1d)
                        portfolio.v23_meta["last_1d_bar_ts"] = int(day_bucket)
                        print(f"📅 [V24 1D-SWING] Закрыт дневной бар: найдено {len(cands_1d)} сигналов Don{int(getattr(config, 'SM_V23_1D_DON_N', 14))}", flush=True)

            if bool(getattr(config, "SM_V24_4H_ENABLED", True)) and ((bar_t + 3600) % 14400 == 0):
                bucket_4h = bar_t + 3600 - 14400
                if bucket_4h > int(portfolio.v23_meta.get("last_4h_bar_ts", 0) or 0):
                    cands_4h = v23_meta.compute_4h_don20_signals(dfs_map, btc, bucket_4h)
                    portfolio.v23_meta["last_4h_bar_ts"] = int(bucket_4h)
                    print(f"🌊 [V24 4H-SWING] Закрыт 4H бар: найдено {len(cands_4h)} сигналов Don{int(getattr(config, 'SM_V24_4H_DON_N', 20))}", flush=True)

            expanded_cands: List[Dict[str, Any]] = []
            # Приоритет 1: 1H Dual-EMA Turbo (никогда не голодает из-за свингов)
            for c_it in sorted(don24_raw, key=lambda x: float(x.get("alpha24", -999.0) or -999.0), reverse=True):
                c_cp = dict(c_it)
                c_cp["engine_tag"] = "v22"
                expanded_cands.append(c_cp)
            # Приоритет 2: 1D Don14 Swing (авто-пауза при общем тепле >= 28%)
            for c_it in cands_1d:
                c_cp = dict(c_it)
                c_cp["engine_tag"] = "swing1d"
                c_cp["f"] = pd.DataFrame({"time_s": [int(c_it["bar_ts"])]})
                c_cp["taker_delta4"] = float("nan")
                expanded_cands.append(c_cp)
            # Приоритет 3: 4H Don20 Swing (авто-пауза при общем тепле >= 28%)
            for c_it in cands_4h:
                c_cp = dict(c_it)
                c_cp["engine_tag"] = "swing4h"
                c_cp["f"] = pd.DataFrame({"time_s": [int(c_it["bar_ts"])]})
                c_cp["taker_delta4"] = float("nan")
                expanded_cands.append(c_cp)
            expanded_cands.extend(calm_raw)
            cands = expanded_cands
            _df_sp = int(getattr(config, "SM_V24_DUAL_EMA_FAST", 50))
            _ds_sp = int(getattr(config, "SM_V24_DUAL_EMA_SLOW", 150))
            _dm = str(self._last_btc_dual_ema.get("mode", "BOTH"))
            v23_hdr = f" ⚡V24-Apex 3TF DualEMA({_df_sp}|{_ds_sp}:{_dm})"
        ml_rej = int(rej.get("ml_v7", 0)) + int(rej.get("calm_ml", 0))
        hg_cnt = len(cands) + ml_rej
        dead_active = (BAR == 3600) and sm_calm_day.is_dead_regime(btc_tr)
        _calm_entries_on = bool(
            getattr(config, "SM_CALM_MR_ENABLED", False)
            or getattr(config, "SM_CALM_PUMP_FADE_ENABLED", False)
            or getattr(config, "SM_CALM_DON16_ENABLED", False)
            or getattr(config, "SM_CALM_PB_ENABLED", False)
        )
        if dead_active and _calm_entries_on:
            calm_tag = f" | 🌤️ Calm-MR+Pump ON (Don24≤{int(getattr(config, 'SM_DEAD_MAX_DON_SLOTS', 2))})"
        elif dead_active:
            _d_unsh = int(getattr(config, "SM_DEAD_MAX_UNSHIELDED", 1) or 0)
            _d_unsh_s = f", ≤{_d_unsh} без БУ" if _d_unsh > 0 else ""
            calm_tag = f" | 🛡️ Quiet-BTC (Don24≤{int(getattr(config, 'SM_DEAD_MAX_DON_SLOTS', 2))}{_d_unsh_s}, RVOL≤{float(getattr(config, 'SM_DEAD_DON_MAX_RVOL', 8.0)):.0f}x)"
        elif calm_active and _calm_entries_on:
            calm_tag = " | 🌤️ Calm-MR+Pump ON"
        else:
            calm_tag = ""
        portfolio.last_universe_count = len(syms_all)
        portfolio.last_scan_str = time.strftime("%H:%M:%S")
        _p_sh = float(getattr(config, "SM_PARTIAL_TP_SHARE", 0.0) or 0.0)
        _p_r = float(getattr(config, "SM_PARTIAL_TP_R", 2.0) or 2.0)
        _tp_tag = (
            f"TP {int(round(_p_sh*100))}%@{_p_r:.0f}R+{int(round((1.0-_p_sh)*100))}%@{config.SM_TP1_R:.0f}R"
            if (0.01 <= _p_sh <= 0.95 and 0.1 < _p_r < config.SM_TP1_R)
            else f"TP{config.SM_TP1_R:.0f}R"
        )
        _a24_min = float(getattr(config, "SM_MIN_ALPHA24", 0.0) or 0.0)
        _a24_hdr = f" α24≥{_a24_min*100:.0f}%" if _a24_min > 0.0 else ""
        if bool(getattr(config, "SM_SORT_BY_ALPHA24", True)):
            _a24_hdr += " α24-rank"
        _btc_ext = float(getattr(config, "SM_BTC_EMA_MAX_EXT", 0.002))
        _ac_hdr = f" | AntiChase≤{_btc_ext*100:+.1f}%" if _btc_ext < 9.0 else ""
        _tr_on = (
            bool(getattr(config, "SM_TREND_SLOTS_ENABLED", True))
            and np.isfinite(btc_tr)
            and abs(float(btc_tr)) >= float(getattr(config, "SM_TREND_BTC_MIN_24H", 0.040))
            and (not portfolio.get_anti_chop_state()["active"])
        )
        _tr_hdr = f" | 🔥 TREND-{int(getattr(config, 'SM_TREND_MAX_SLOTS', 15))} ON" if _tr_on else ""
        _pt_tr = float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 99.0))
        _pt_ds = float(getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8))
        _pt_hdr = f" Trail@{_pt_tr:.1f}R(-{_pt_ds:.1f}R)" if 0 < _pt_tr < 90.0 else ""
        _v22_hdr = ""
        if bool(getattr(config, "SM_FAST_FAIL_ENABLED", True)):
            _v22_hdr += " FF1H"
        _db1_h = float(getattr(config, "SM_DEEP_BRAKE_DD1", 0.0) or 0.0)
        _db2_h = float(getattr(config, "SM_DEEP_BRAKE_DD2", 0.0) or 0.0)
        if _db1_h > 0.0:
            _v22_hdr += f" DeepBrk {_db1_h*100:.0f}/{_db2_h*100:.0f}" if _db2_h > 0.0 else f" DeepBrk {_db1_h*100:.0f}"
        if 0.1 <= float(getattr(config, "SM_BTC_CORR_RISK_MULT", 0.60)) < 1.0:
            _v22_hdr += f" Corr≤{float(getattr(config, 'SM_BTC_CORR_MAX', 0.65)):.2f}"
        portfolio.btc_regime_str = f"🚀 1H Don{don_n}+MLv7{_a24_hdr} {_tp_tag}{_pt_hdr}{_v22_hdr}{v23_hdr} (24/7) | Ширина: {mkt_breadth*100:.0f}% | BTC 24h: {btc_tr*100:+.2f}%{_ac_hdr}{calm_tag}{_tr_hdr}"
        portfolio.funnel_stats["universe"] = portfolio.funnel_stats.get("universe", 0) + len(syms_all)
        portfolio.funnel_stats["gate_failed"] = portfolio.funnel_stats.get("gate_failed", 0) + max(0, len(syms_all) - hg_cnt)
        portfolio.funnel_stats["hard_gates"] = portfolio.funnel_stats.get("hard_gates", 0) + hg_cnt
        portfolio.funnel_stats["groq_evaluated"] = portfolio.funnel_stats.get("groq_evaluated", 0) + hg_cnt
        portfolio.funnel_stats["groq_skip"] = portfolio.funnel_stats.get("groq_skip", 0) + ml_rej

        cand_map = {c["sym"]: c for c in cands}
        portfolio.live_ml_ranking = self._build_radar_240(syms_all, t_map, dfs_map, cand_map, don_n)[:15]

        base_cnt = sum(1 for c in cands if not c.get("is_calm"))
        calm_cnt = len(cands) - base_cnt
        print(f"🧭 [SM v7] {TF_INTERVAL} Don{don_n}+MLv7 (BTC 24h {btc_tr*100:+.2f}%, ширина {mkt_breadth*100:.0f}%{calm_tag}), монет {len(syms_all)} (свечи {len(fetch_syms)}), кандидатов {len(cands)} (Don24={base_cnt}, Calm={calm_cnt})", flush=True)
        if allow_entries:
            await self._ai_review(cands, btc_tr)
            for c in cands:
                await self._try_open(c, btc_tr, ticker_info=t_map.get(c["sym"]))
        elif cands:
            print(f"⏳ [SM] Холодный старт после закрытия бара: пропущено {len(cands)} устаревших кандидатов (ждём свежую свечу :00)", flush=True)
        portfolio.save()

    async def _ai_review(self, cands: List[Dict[str, Any]], btc_tr: float):
        """Gemini оценивает только тех, кого бот реально открыл бы (не открыты, нет кулдауна, есть слоты). Один батч-запрос на скан."""
        if not cands or not gemini_gate.enabled:
            return
        free = config.SM_MAX_SLOTS - len(portfolio.open_positions)
        todo = []
        for c in cands:
            f = c["f"]; bar = int(f["time_s"].values[-1])
            if c["sym"] in portfolio.open_positions or bar - self.last_signal_bar.get(c["sym"], 0) < 4 * BAR:
                continue
            c["sl_pct"] = sl_pct_for(c["atr"], config.SM_SL_ATR, config.SM_SL_MIN, config.SM_SL_MAX)
            todo.append(c)
        todo = todo[:max(0, min(len(todo), config.GEMINI_MAX_CANDIDATES, max(free, 0) + 3))]
        if not todo:
            return
        res = await gemini_gate.review(todo, btc_tr)
        if res is None:
            for c in todo:
                c["ai_status"] = "down"
            print(f"⚠️ [SM] ИИ недоступен ({gemini_gate.last_error}) -> " + ("вход по правилам" if config.GEMINI_FAIL_OPEN else "входы пропущены"), flush=True)
            return
        for i, c in enumerate(todo):
            r = res.get(i)
            if r is None:
                c["ai_status"] = "down"
                continue
            c["ai_p"], c["ai_why"] = r["p"], r["w"]
            c["ai_status"] = "ok" if r["p"] >= config.GEMINI_MIN_PROB else "reject"
        # лучшие по вероятности открываем первыми (если слотов меньше, чем кандидатов)
        cands.sort(key=lambda c: (c.get("ai_p", 0.0), c["score"]), reverse=True)
        ok_n = sum(1 for c in todo if c.get("ai_status") == "ok")
        print(f"🤖 [SM] ИИ: из {len(todo)} кандидатов одобрено {ok_n} (порог p>={config.GEMINI_MIN_PROB})", flush=True)

    async def _try_open(self, c: Dict[str, Any], btc_tr: float, ticker_info: Optional[Dict[str, Any]] = None):
        sym, side_i = c["sym"], c["side"]
        side = "LONG" if side_i > 0 else "SHORT"
        f = c["f"]; i = len(f) - 1
        self.stats["signals"] += 1
        def _fv(col: str, default: float = 0.0) -> float:
            return float(f[col].values[i]) if col in f.columns else default
        row = dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), symbol=sym, side=side, score=c["score"], atr_pct=round(c["atr"], 5),
                   rsi=round(_fv("rsi"), 1), adx=round(_fv("adx"), 1), rvol=round(_fv("rvol"), 2),
                   alpha4=round(_fv("alpha4"), 5), btc_tr=round(btc_tr, 5), close=c["close"], taker_delta4=round(c["taker_delta4"], 4),
                   clv=round(_fv("clv"), 3), range_atr=round(_fv("range_atr"), 2),
                   brk_atr=round(_fv("brk_up_atr" if side_i > 0 else "brk_dn_atr"), 2),
                   squeeze=round(_fv("squeeze"), 3), base_atr=round(_fv("base_atr"), 2))
        row.update(await self._extra(sym))
        t_info = ticker_info if ticker_info is not None else (self._last_t_map.get(sym) or {})
        funding_rate: Optional[float] = None
        if isinstance(t_info, dict) and t_info.get("funding_rate") is not None:
            try:
                _fr_v = float(t_info["funding_rate"])
                if math.isfinite(_fr_v):
                    funding_rate = _fr_v
            except (TypeError, ValueError):
                funding_rate = None
        if funding_rate is None:
            try:
                _row_fr = float(row.get("funding", np.nan))
                if math.isfinite(_row_fr):
                    funding_rate = _row_fr
            except (TypeError, ValueError):
                funding_rate = None
        else:
            try:
                if not math.isfinite(float(row.get("funding", np.nan))):
                    row["funding"] = funding_rate
            except (TypeError, ValueError):
                row["funding"] = funding_rate
        if isinstance(t_info, dict) and t_info.get("open_interest") is not None:
            try:
                if not math.isfinite(float(row.get("open_interest", np.nan))):
                    row["open_interest"] = float(t_info["open_interest"])
            except (TypeError, ValueError):
                pass
        spread_pct: Optional[float] = None
        if isinstance(t_info, dict) and t_info.get("spread_pct") is not None:
            try:
                _sp_v = float(t_info["spread_pct"])
                if math.isfinite(_sp_v) and _sp_v >= 0.0:
                    spread_pct = _sp_v
            except (TypeError, ValueError):
                spread_pct = None
        if spread_pct is None:
            _book = getattr(binance_client, "_book_tickers_cache", {}).get(sym)
            if _book and len(_book) == 2 and _book[0] > 0 and _book[1] >= _book[0]:
                spread_pct = (_book[1] - _book[0]) / _book[0]
        if c.get("ai_p") is not None:
            row.update(ai_p=round(c["ai_p"], 2), ai_why=c.get("ai_why", ""))
        elif c.get("ml_p") is not None:
            row.update(ai_p=round(c["ml_p"], 3), ai_why=c.get("ml_source", "SM-ML v7 Dual-XGB (JSON)"))
        skip = None
        bar = int(f["time_s"].values[i])
        cd_bars = int(getattr(config, "SM_COOLDOWN_BARS", 4))
        last_close_ts = 0.0
        for tr in reversed(getattr(portfolio, "trade_history", ())):
            if tr.get("symbol") == sym:
                if tr.get("closed_at_ts"):
                    last_close_ts = float(tr["closed_at_ts"])
                elif tr.get("closed_at"):
                    try:
                        last_close_ts = float(time.mktime(time.strptime(tr["closed_at"], "%Y-%m-%d %H:%M:%S")))
                    except Exception:
                        pass
                break
        is_calm = bool(c.get("is_calm", False))
        v23_on = (BAR == 3600) and bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))
        v24_on = (BAR == 3600) and (not v23_on) and bool(getattr(config, "SM_V24_UNIFIED_ENABLED", True))
        multi_tf = v23_on or v24_on
        engine_tag = str(c.get("engine_tag") or ("calm" if is_calm else "v22"))
        is_swing1d = (engine_tag == "swing1d")
        is_swing4h = (engine_tag == "swing4h")
        is_swing = is_swing1d or is_swing4h
        is_ema200 = (engine_tag == "ema200")
        def _pos_eng(p_dict: Dict[str, Any]) -> str:
            return str(p_dict.get("engine_tag") or ("calm" if p_dict.get("is_calm") else "v22"))
        same_side_cnt = sum(1 for p in portfolio.open_positions.values() if p.get("side") == side and (not multi_tf or _pos_eng(p) == engine_tag))
        calm_open_cnt = sum(1 for p in portfolio.open_positions.values() if p.get("is_calm"))
        calm_same_side_cnt = sum(1 for p in portfolio.open_positions.values() if p.get("is_calm") and p.get("side") == side)
        don_open_cnt = sum(
            1 for p in portfolio.open_positions.values()
            if (not p.get("is_calm")) and (not multi_tf or _pos_eng(p) == engine_tag)
        )
        is_dead = (BAR == 3600) and sm_calm_day.is_dead_regime(btc_tr)
        dead_don_cap = int(getattr(config, "SM_DEAD_MAX_DON_SLOTS", 2))
        dead_max_rv = float(getattr(config, "SM_DEAD_DON_MAX_RVOL", 8.0))
        _ac_tag_arg = engine_tag if (
            (v23_on and engine_tag in v23_meta.ENGINES)
            or (v24_on and engine_tag in ("v22", "swing1d", "swing4h"))
        ) else None
        ac = portfolio.get_anti_chop_state(calm_only=is_calm, engine_tag=_ac_tag_arg)
        trend_btc_min = float(getattr(config, "SM_TREND_BTC_MIN_24H", 0.040))
        is_trend_boost = (
            (not is_calm)
            and (not is_swing)
            and bool(getattr(config, "SM_TREND_SLOTS_ENABLED", True))
            and (not ac["active"])
            and np.isfinite(btc_tr)
            and abs(float(btc_tr)) >= trend_btc_min
            and (side_i * float(btc_tr) > 0.0)
        )
        eff_max_slots = (
            (int(getattr(config, "SM_V24_1D_MAX_SLOTS", 4)) if v24_on else int(getattr(config, "SM_V23_1D_MAX_SLOTS", 5)))
            if is_swing1d
            else (
                int(getattr(config, "SM_V24_4H_MAX_SLOTS", 3))
                if is_swing4h
                else (int(getattr(config, "SM_TREND_MAX_SLOTS", 15)) if is_trend_boost else int(config.SM_MAX_SLOTS))
            )
        )
        eff_max_same = int(getattr(config, "SM_TREND_MAX_SAME_SIDE", 8)) if is_trend_boost else int(getattr(config, "SM_MAX_SAME_SIDE", 3))
        eff_max_bar = int(getattr(config, "SM_TREND_MAX_PER_BAR", 2)) if is_trend_boost else int(getattr(config, "SM_MAX_PER_BAR", 1))
        unshielded_cnt = sum(
            1 for p in portfolio.open_positions.values()
            if (not multi_tf or _pos_eng(p) == engine_tag)
            and not (p.get("breakeven_set", False) or p.get("lock2_set", False) or p.get("tp1_hit", False))
        )
        max_unsh = int(getattr(config, "SM_MAX_UNSHIELDED", 2) or 0)
        dead_max_unsh = int(getattr(config, "SM_DEAD_MAX_UNSHIELDED", 1) or 0)
        if is_dead and dead_max_unsh > 0:
            eff_max_unsh = min(max_unsh, dead_max_unsh) if max_unsh > 0 else dead_max_unsh
        else:
            eff_max_unsh = max_unsh
        _bar_opened_map = (
            self.swing1d_bar_opened if is_swing1d
            else (
                self.swing4h_bar_opened if is_swing4h
                else (self.ema200_bar_opened if is_ema200 else self.bar_opened)
            )
        )
        _eng_open_cnt = sum(1 for p in portfolio.open_positions.values() if _pos_eng(p) == engine_tag) if multi_tf else len(portfolio.open_positions)
        if sym in portfolio.open_positions:
            skip = "уже открыта"
        elif (not is_swing) and ((bar - self.last_signal_bar.get(sym, 0) < cd_bars * BAR) or (last_close_ts > 0 and (time.time() - last_close_ts) < cd_bars * BAR)):
            skip = f"кулдаун {max(1, (cd_bars * BAR) // 3600)}ч"
            portfolio.funnel_stats["cooldown_blocked"] = portfolio.funnel_stats.get("cooldown_blocked", 0) + 1
        elif _eng_open_cnt >= eff_max_slots:
            skip = "слоты заняты"
        elif (not is_swing) and (not is_calm) and same_side_cnt >= eff_max_same:
            skip = "лимит стороны"
        elif (not is_swing) and (not is_calm) and eff_max_unsh > 0 and unshielded_cnt >= eff_max_unsh:
            skip = f"щит риска: {unshielded_cnt}/{eff_max_unsh} без БУ (ждём безубыток)"
        elif (not is_swing) and (not is_calm) and is_dead and dead_don_cap >= 0 and don_open_cnt >= dead_don_cap:
            skip = f"лимит Don24 в тихий день ({dead_don_cap})"
        elif (not is_swing) and (not is_calm) and is_dead and dead_max_rv > 0 and float(c.get("rvol", 0.0)) > dead_max_rv:
            skip = f"climax RVOL>{dead_max_rv:.0f}x в тихий день"
        elif is_calm and calm_open_cnt >= int(getattr(config, "SM_CALM_MAX_SLOTS", 5)):
            skip = "лимит calm-слотов"
        elif is_calm and calm_same_side_cnt >= int(getattr(config, "SM_CALM_MAX_SAME_SIDE", 3)):
            skip = "лимит calm-стороны"
        elif is_calm and self.calm_bar_opened.get((bar, side_i), 0) >= int(getattr(config, "SM_CALM_MAX_PER_BAR", 2)):
            skip = "лимит calm на свечу"
        elif (not is_swing) and (not is_calm) and _bar_opened_map.get((bar, side_i), 0) >= eff_max_bar:
            skip = "лимит на свечу"
        elif c.get("ai_status") == "reject":
            skip = f"ИИ отказ p={c['ai_p']:.2f}: {c.get('ai_why', '')}"
        elif c.get("ai_status") == "down" and not config.GEMINI_FAIL_OPEN:
            skip = "ИИ недоступен (fail-closed)"
        else:
            don_max_rv = float(getattr(config, "SM_DON_MAX_RVOL", 50.0) or 0.0)
            fund_max = float(getattr(config, "SM_FUNDING_GUARD_MAX", 0.00015) or 0.0)
            spread_max = float(getattr(config, "SM_MAX_SPREAD_PCT", 0.0020) or 0.0)
            cand_rv = float(c.get("rvol", 0.0) or 0.0)
            if (not is_swing) and (not is_calm) and don_max_rv > 0 and cand_rv > don_max_rv:
                skip = f"climax RVOL {cand_rv:.1f}x > {don_max_rv:.0f}x"
            elif fund_max > 0 and funding_rate is not None and (side_i * funding_rate) > fund_max:
                skip = f"перегрет фандинг {side_i * funding_rate * 100:+.3f}%/8ч > {fund_max * 100:.3f}%"
            elif spread_max > 0 and spread_pct is not None and spread_pct > spread_max:
                skip = f"широкий спред {spread_pct * 100:.2f}% > {spread_max * 100:.2f}%"

        oi4_chg: Optional[float] = None
        if not skip and (not is_calm) and (not is_swing) and bool(getattr(config, "SM_OI_GUARD_ENABLED", True)):
            oi4_chg = await self._fetch_oi4_change(sym, bar, t_info)
            oi_min = float(getattr(config, "SM_OI_4H_MIN_CHG", -0.020))
            if oi4_chg is not None and math.isfinite(oi4_chg) and oi4_chg < oi_min:
                skip = f"OI падает ({oi4_chg * 100:+.1f}% за 4ч < {oi_min * 100:.1f}%)"
        is_live = live_executor.is_live_mode()
        if not skip and is_live:
            await live_executor.ensure_specs_loaded()
            if hasattr(live_executor, "refresh_account_balance"):
                await live_executor.refresh_account_balance()
            if not live_executor.is_tradable(sym):
                skip = f"нет на {live_executor.exchange_name()}"
            else:
                max_dl_pct = float(getattr(config, "LIVE_MAX_DAILY_LOSS_PCT", 0.30) or 0.0)
                if max_dl_pct > 0:
                    base_cap = float(getattr(config, "LIVE_ALLOCATED_CAPITAL_USDT", 0.0) or 0.0) or float(getattr(config, "INITIAL_BALANCE", 20.0) or 20.0)
                    if portfolio.get_daily_loss() >= base_cap * max_dl_pct:
                        skip = f"дневной лимит убытка Live ({max_dl_pct*100:.0f}%)"
        price = None
        if not skip:
            price = await (live_executor.fetch_price(sym) if is_live else binance_client.fetch_price(sym))
            if not price or abs(price / c["close"] - 1) > config.SM_MAX_DRIFT:
                skip = "цена ушла от сигнала"
        if not skip:
            if is_swing1d:
                sl_pct = float(c["sl_pct"])
                r_final = float(getattr(config, "SM_V23_1D_TP_R", 5.0))
                use_hybrid = False
            elif is_swing4h:
                sl_pct = float(c["sl_pct"])
                r_final = float(getattr(config, "SM_V24_4H_TP_R", 5.0))
                use_hybrid = False
            else:
                sl_atr_eff = float(c.get("sl_atr", config.SM_SL_ATR)) if is_calm else config.SM_SL_ATR
                sl_min_eff = float(c.get("sl_min", config.SM_SL_MIN)) if is_calm else config.SM_SL_MIN
                sl_max_eff = float(c.get("sl_max", config.SM_SL_MAX)) if is_calm else config.SM_SL_MAX
                sl_pct = sl_pct_for(c["atr"], sl_atr_eff, sl_min_eff, sl_max_eff)
                r_final = float(c.get("tp1_r", config.SM_TP1_R)) if is_calm else float(config.SM_TP1_R)
                p_share = 0.0 if is_calm else float(getattr(config, "SM_PARTIAL_TP_SHARE", 0.0) or 0.0)
                p_r = float(getattr(config, "SM_PARTIAL_TP_R", 2.0) or 2.0)
                use_hybrid = (not is_calm) and (0.01 <= p_share <= 0.95) and (0.1 < p_r < r_final)
            if use_hybrid:
                r1 = p_r
                r2 = r_final
                r3 = round(r_final * 1.5, 2)
                tp1_share = round(p_share, 4)
                tp2_share = round(1.0 - tp1_share, 4)
                tp1_lock_r = float(getattr(config, "SM_LOCK2_LOCK_R", 1.0))
                tp_tag = f"{int(round(tp1_share * 100))}%@{r1:.1f}R+{int(round(tp2_share * 100))}%@{r2:.1f}R"
            else:
                r1 = r_final
                r2 = round(r_final * 1.25, 2)
                r3 = round(r_final * 1.5, 2)
                tp1_share = 1.0
                tp2_share = 0.0
                tp1_lock_r = 0.0
                tp_tag = f"{r1:.1f}R"
            deep_brake_active = False
            deep_brake_tag = ""
            if is_swing:
                _sw_base_r = (
                    (float(getattr(config, "SM_V24_1D_RISK_PCT", 0.030)) if v24_on else float(getattr(config, "SM_V23_1D_RISK_PCT", 0.060)))
                    if is_swing1d
                    else float(getattr(config, "SM_V24_4H_RISK_PCT", 0.015))
                )
                ml_rk = {"risk_pct": _sw_base_r, "tier_base_risk": _sw_base_r, "tier_tag": ""}
                risk_pct_eff = float(ml_rk["risk_pct"])
                _sw_dd = float(ac.get("dd_pct", 0.0) or 0.0)
                if v24_on:
                    if _sw_dd >= 0.30:
                        risk_pct_eff = round(risk_pct_eff * 0.40, 6)
                        deep_brake_active = True
                        deep_brake_tag = f" 🪂DeepBrake(DD {_sw_dd*100:.0f}%→x0.40)"
                    elif _sw_dd >= 0.20:
                        risk_pct_eff = round(risk_pct_eff * 0.65, 6)
                        deep_brake_active = True
                        deep_brake_tag = f" 🪂DeepBrake(DD {_sw_dd*100:.0f}%→x0.65)"
                elif _sw_dd >= 0.30:
                    risk_pct_eff = round(risk_pct_eff * 0.50, 6)
                    deep_brake_active = True
                    deep_brake_tag = f" 🪂DeepBrake(DD {_sw_dd*100:.0f}%→x0.50)"
            else:
                ml_rk = compute_smart_ml_risk(None if (is_calm or is_ema200) else c.get("ml_p"), ac)
                risk_pct_eff = float(ml_rk["risk_pct"]) * (float(c.get("risk_mult", 1.0)) if is_calm else 1.0)
                if not is_calm:
                    _dd_pct = float(ac.get("dd_pct", 0.0) or 0.0)
                    _db_dd2 = float(getattr(config, "SM_DEEP_BRAKE_DD2", 0.35) or 0.0)
                    _db_m2 = float(getattr(config, "SM_DEEP_BRAKE_MULT2", 0.35) or 0.35)
                    _db_dd1 = float(getattr(config, "SM_DEEP_BRAKE_DD1", 0.22) or 0.0)
                    _db_m1 = float(getattr(config, "SM_DEEP_BRAKE_MULT1", 0.60) or 0.60)
                    _base_rk = float(ml_rk.get("tier_base_risk", config.SM_RISK_PCT))
                    if _db_dd2 > 0.0 and _dd_pct >= _db_dd2:
                        risk_pct_eff = round(max(0.01, _base_rk * _db_m2), 6)
                        deep_brake_active = True
                        deep_brake_tag = f" 🪂DeepBrake(DD {_dd_pct * 100:.0f}%→x{_db_m2:.2f})"
                    elif _db_dd1 > 0.0 and _dd_pct >= _db_dd1:
                        risk_pct_eff = round(max(0.01, _base_rk * _db_m1), 6)
                        deep_brake_active = True
                        deep_brake_tag = f" 🪂DeepBrake(DD {_dd_pct * 100:.0f}%→x{_db_m1:.2f})"
            a24_boost_tag = ""
            _ab_pct = float(getattr(config, "SM_ALPHA_BOOST_PCT", 0.0) or 0.0)
            _c_a24 = c.get("alpha24")
            if (not is_calm) and (not is_ema200) and (not is_swing) and (not deep_brake_active) and _ab_pct > 0.0 and _c_a24 is not None:
                try:
                    _a24_v = float(_c_a24)
                    if math.isfinite(_a24_v):
                        _ab_hi = float(getattr(config, "SM_ALPHA_BOOST_HIGH", 0.08))
                        _ab_lo = float(getattr(config, "SM_ALPHA_BOOST_LOW", 0.025))
                        _ab_cap = float(getattr(config, "SM_ALPHA_BOOST_MAX_RISK", 0.150))
                        if _a24_v >= _ab_hi:
                            risk_pct_eff = round(min(risk_pct_eff * (1.0 + _ab_pct), _ab_cap), 6)
                            a24_boost_tag = f" ⚡α24+{int(round(_ab_pct * 100))}%"
                        elif _a24_v < _ab_lo:
                            risk_pct_eff = round(max(0.01, risk_pct_eff * (1.0 - _ab_pct * 0.5)), 6)
                            a24_boost_tag = f" α24-{int(round(_ab_pct * 50))}%"
                except (TypeError, ValueError):
                    pass
            corr_tag = ""
            _c_corr = c.get("corr_btc")
            _corr_max = float(getattr(config, "SM_BTC_CORR_MAX", 0.65))
            _corr_mult = float(getattr(config, "SM_BTC_CORR_RISK_MULT", 0.60))
            if (not is_calm) and (not is_swing) and _c_corr is not None and 0.1 <= _corr_mult < 1.0:
                try:
                    _corr_v = float(_c_corr)
                    if math.isfinite(_corr_v) and _corr_v > _corr_max:
                        risk_pct_eff = round(max(0.01, risk_pct_eff * _corr_mult), 6)
                        corr_tag = f" 🔗BTC-Corr({_corr_v:.2f}→x{_corr_mult:.2f})"
                except (TypeError, ValueError):
                    pass
            oi_boost_tag = ""
            if (not is_calm) and oi4_chg is not None and math.isfinite(oi4_chg):
                oi_b_min = float(getattr(config, "SM_OI_BOOST_MIN_CHG", 0.030))
                oi_b_mult = float(getattr(config, "SM_OI_BOOST_MULT", 1.25))
                oi_b_cap = float(getattr(config, "SM_OI_BOOST_MAX_RISK", 0.120))
                if oi_b_mult > 1.0 and oi4_chg >= oi_b_min:
                    risk_pct_eff = round(min(risk_pct_eff * oi_b_mult, oi_b_cap), 6)
                    oi_boost_tag = f" | ⚡OI4h {oi4_chg * 100:+.1f}% (x{oi_b_mult:.2f})"
                else:
                    oi_boost_tag = f" | OI4h {oi4_chg * 100:+.1f}%"
            tier_lbl = f" {ml_rk['tier_tag']}" if ml_rk["tier_tag"] else ""
            ac_tag = f"{tier_lbl} 🛡️Anti-Chop({ac['reason']})" if ac["active"] else tier_lbl
            ttl_h = int(c.get("ttl_hours", config.SM_TTL_HOURS)) if is_calm else int(getattr(config, "SM_TTL_HOURS", 0))
            sgn = 1 if side == "LONG" else -1
            sl = config.round_price(price * (1 - sgn * sl_pct))
            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
            tp2 = config.round_price(price * (1 + sgn * sl_pct * r2))
            tp3 = config.round_price(price * (1 + sgn * sl_pct * r3))
            tp_exchange = tp2 if use_hybrid else tp1
            open_margins = sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in portfolio.open_positions.values())
            unr_pnl_sum = sum(float(p.get("unrealized_pnl", 0.0) or 0.0) for p in portfolio.open_positions.values())
            unr_loss = sum(min(0.0, float(p.get("unrealized_pnl", 0.0) or 0.0)) for p in portfolio.open_positions.values())
            use_paper_bitget = (not is_live) and self._is_realistic_paper_bitget()
            total_ref_eq = max(2.0, portfolio.cash + open_margins + (unr_pnl_sum if use_paper_bitget else 0.0))
            if is_live and live_executor.available_balance > 0:
                total_ref_eq = max(2.0, min(total_ref_eq, live_executor.available_balance + open_margins))
            ref_eq = total_ref_eq
            if v23_on and engine_tag in v23_meta.ENGINES:
                _v23_st = v23_meta.ensure_v23_state(getattr(portfolio, "v23_meta", None), total_ref_eq)
                _sl_eq = float(_v23_st["sleeve_equity"].get(engine_tag, total_ref_eq) or 0.0)
                if math.isfinite(_sl_eq) and _sl_eq > 0.0:
                    ref_eq = min(total_ref_eq, max(0.50, _sl_eq))
            if config.SM_NOTIONAL_USDT > 0:
                notional = config.SM_NOTIONAL_USDT * (ref_eq / max(config.INITIAL_BALANCE, 1.0) if config.SM_REINVEST else 1.0)
            else:
                notional = (ref_eq * risk_pct_eff) / max(sl_pct, 1e-6)
            if is_swing1d:
                _notl_cap = float(getattr(config, "SM_V24_1D_MAX_NOTIONAL_PCT", 2.0)) if v24_on else 2.5
            elif is_swing4h:
                _notl_cap = float(getattr(config, "SM_V24_4H_MAX_NOTIONAL_PCT", 2.0))
            else:
                _notl_cap = float(config.SM_MAX_NOTIONAL_PCT)
            notional = min(notional, ref_eq * _notl_cap)   # жёсткий потолок размера позиции
            if v24_on and is_swing:
                _heat_cap = float(getattr(config, "SM_V24_SWING_HEAT_CAP", 0.28))
                _unsh_heat_usd = 0.0
                for _op in portfolio.open_positions.values():
                    if _op.get("breakeven_set", False) or _op.get("lock2_set", False) or _op.get("tp1_hit", False):
                        continue
                    _r_u = float(_op.get("risk_usd", 0.0) or 0.0)
                    if _r_u <= 0.0:
                        _mg_u = float(_op.get("margin_usdt", 0.0) or 0.0)
                        _lv_u = float(_op.get("leverage", 1.0) or 1.0)
                        _en_u = float(_op.get("entry_price", 0.0) or 0.0)
                        _sl_u = float(_op.get("original_sl", _op.get("wick_sl", _en_u)) or _en_u)
                        _sp_u = (abs(_en_u - _sl_u) / _en_u) if _en_u > 0 else 0.0
                        _r_u = _mg_u * _lv_u * _sp_u
                    _unsh_heat_usd += max(0.0, _r_u)
                _cand_risk_usd = min(notional * sl_pct, ref_eq * risk_pct_eff)
                _cur_heat = _unsh_heat_usd / max(total_ref_eq, 1.0)
                _cand_heat = _cand_risk_usd / max(total_ref_eq, 1.0)
                if _heat_cap > 0.0 and (_cur_heat + _cand_heat) > _heat_cap:
                    skip = f"тепло {_cur_heat*100:.1f}%+{_cand_heat*100:.1f}% > {_heat_cap*100:.0f}% (приоритет 1H ралли)"
            lev_cap = min(config.SM_LEVERAGE, live_executor.get_max_leverage(sym, default=config.SM_LEVERAGE)) if is_live else config.SM_LEVERAGE
            live_avail_cap = (live_executor.available_balance * 0.95) if (is_live and live_executor.available_balance > 0) else (portfolio.cash * 0.5)
            margin = round(min(notional / max(lev_cap, 1), portfolio.cash * 0.5, live_avail_cap), 4)
            if is_live:
                notional = min(notional, margin * max(lev_cap, 1))
            if skip:
                pass
            elif margin < config.SM_MIN_MARGIN_USDT:
                skip = "пульс-карман < мин. лота (учтено в Shadow)" if (v23_on and ref_eq < total_ref_eq * 0.20) else "маржа слишком мала"
            else:
                if is_swing1d:
                    safe_r = float(getattr(config, "SM_V23_1D_BE_R", 1.5))
                    safe_lock_eff = float(getattr(config, "SM_V23_1D_SAFE_LOCK_R", 0.30))
                    l2_trig = 99.0
                    l3_trig = 99.0
                    pt_trig = float(getattr(config, "SM_V23_1D_TRAIL_TRIGGER_R", 2.5))
                    pt_dist = float(getattr(config, "SM_V23_1D_TRAIL_DIST_R", 1.0))
                    use_exit_ml = False
                    ff_on = False
                elif is_swing4h:
                    safe_r = float(getattr(config, "SM_V24_4H_BE_R", 1.2))
                    safe_lock_eff = float(getattr(config, "SM_V24_4H_SAFE_LOCK_R", 0.30))
                    l2_trig = 99.0
                    l3_trig = 99.0
                    pt_trig = float(getattr(config, "SM_V24_4H_TRAIL_TRIGGER_R", 2.5))
                    pt_dist = float(getattr(config, "SM_V24_4H_TRAIL_DIST_R", 0.9))
                    use_exit_ml = False
                    ff_on = False
                else:
                    be_trig = float(c.get("be_trigger_r", getattr(config, "SM_BE_TRIGGER_R", 99.0))) if is_calm else float(getattr(config, "SM_BE_TRIGGER_R", 99.0))
                    safe_r = be_trig if 0 < be_trig < 90.0 else 99.0
                    safe_lock_eff = float(c.get("safe_lock_r", getattr(config, "SM_SAFE_LOCK_R", 0.25))) if is_calm else float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
                    l2_trig = float(c.get("lock2_trigger_r", getattr(config, "SM_LOCK2_TRIGGER_R", 2.0))) if is_calm else float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0))
                    l3_trig = 99.0 if is_calm else float(getattr(config, "SM_LOCK3_TRIGGER_R", 3.0))
                    pt_trig = 99.0 if is_calm else float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 2.5))
                    pt_dist = float(getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8))
                    use_exit_ml = bool(c.get("use_exit_ml", True)) if is_calm else True
                    ff_on = not is_calm
                don_n = int(getattr(config, "SM_DON_N", 48))
                setup_tag = c.get("setup", f"1H_DON{don_n}")
                plan = {
                    "profile": f"SMART_MONEY_TG_{setup_tag}",
                    "tp1_r": r1, "tp1_share": tp1_share, "tp1_lock_r": tp1_lock_r,
                    "tp2_r": r2, "tp2_share": tp2_share, "tp2_lock_r": tp1_lock_r,
                    "tp3_r": r3, "tp3_share": 0.0, "tp3_lock_r": 0.0,
                    "trail_r": 99.0, "early_be_r": safe_r,
                    "safe_lock_r": safe_lock_eff,
                    "safe_buf_pct": float(getattr(config, "SM_SAFE_BUFFER_PCT", 0.0020)),
                    "lock2_trigger_r": l2_trig,
                    "lock2_lock_r": float(getattr(config, "SM_LOCK2_LOCK_R", 1.0)),
                    "lock3_trigger_r": l3_trig,
                    "lock3_lock_r": float(getattr(config, "SM_LOCK3_LOCK_R", 2.2)),
                    "profit_trail_trigger_r": pt_trig,
                    "profit_trail_dist_r": pt_dist,
                    "fast_fail_enabled": ff_on,
                    "exit_ml_enabled": use_exit_ml,
                    "ttl_hours": ttl_h,
                    "stag_min": config.SM_STAG_MINUTES, "stag_mfe_r": config.SM_STAG_MFE_R,
                }
                rvol_val = float(c.get("rvol", _fv("rvol")))
                clv_val = float(c.get("clv", _fv("clv")))
                if c.get("ml_p") is not None:
                    _ml_lbl = "Calm-ML" if (is_calm and "Calm-ML" in str(c.get("ml_source", ""))) else "ML"
                    ml_tag = f" | {_ml_lbl} {c['ml_p']*100:.1f}%"
                else:
                    ml_tag = ""
                be_tag = f" | БУ @{safe_r:.1f}R" if safe_r < 90.0 else ""
                lev_used = config.SM_LEVERAGE
                sim_note = ""
                live_meta: Dict[str, Any] = {"engine_tag": engine_tag}
                if is_calm:
                    live_meta["is_calm"] = True
                ok_exec = True
                if is_live:
                    ok_ex, err_ex, ex_info = await live_executor.open_market_with_sl_tp(sym, side, notional, config.SM_LEVERAGE, sl, tp_exchange)
                    if not ok_ex:
                        ok_exec = False
                        print(f"⚠️ [LIVE ORDER REJECTED] {side} {sym}: {err_ex}", flush=True)
                        skip = f"{live_executor.exchange_name()}: {err_ex[:180]}"
                    else:
                        price = float(ex_info["fill_price"])
                        lev_used = int(ex_info["leverage"])
                        margin = round(min(float(ex_info["margin_usdt"]), portfolio.cash), 4) if portfolio.cash > 0 else float(ex_info["margin_usdt"])
                        sl = float(ex_info.get("sl_price") or config.round_price(price * (1 - sgn * sl_pct)))
                        if use_hybrid:
                            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
                            tp2 = float(ex_info.get("tp_price") or config.round_price(price * (1 + sgn * sl_pct * r2)))
                        else:
                            tp1 = float(ex_info.get("tp_price") or config.round_price(price * (1 + sgn * sl_pct * r1)))
                            tp2 = config.round_price(price * (1 + sgn * sl_pct * r2))
                        tp3 = config.round_price(price * (1 + sgn * sl_pct * r3))
                        live_meta = {
                            "live_mode": True,
                            "coins_qty": float(ex_info["qty"]),
                            "live_order_id": ex_info.get("order_id", ""),
                            "sl_algo_id": ex_info.get("sl_algo_id"),
                            "tp_algo_id": ex_info.get("tp_algo_id"),
                            "is_calm": is_calm,
                            "engine_tag": engine_tag,
                        }
                elif use_paper_bitget:
                    await bitget_executor.ensure_specs_loaded(use_live_specs=True)
                    free_cross = max(0.0, portfolio.cash + unr_loss)
                    ok_sim, err_sim, sim_info = bitget_executor.simulate_paper_order_constraints(
                        sym, side, price, notional, config.SM_LEVERAGE, sl, tp_exchange, portfolio.cash, free_cross
                    )
                    if not ok_sim:
                        ok_exec = False
                        skip = "пульс-карман < мин. лота (учтено в Shadow)" if (v23_on and ref_eq < total_ref_eq * 0.20) else f"Bitget-Sim: {err_sim[:180]}"
                    else:
                        price = float(sim_info["fill_price"])
                        lev_used = int(sim_info["leverage"])
                        margin = float(sim_info["margin_usdt"])
                        sl = float(sim_info["sl_price"])
                        if use_hybrid:
                            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
                            tp2 = float(sim_info.get("tp_price") or config.round_price(price * (1 + sgn * sl_pct * r2)))
                        else:
                            tp1 = float(sim_info.get("tp_price") or config.round_price(price * (1 + sgn * sl_pct * r1)))
                            tp2 = config.round_price(price * (1 + sgn * sl_pct * r2))
                        tp3 = config.round_price(price * (1 + sgn * sl_pct * r3))
                        sim_note = f" | Bitget {lev_used}x (max {sim_info['max_leverage']}x)"
                        live_meta = {
                            "paper_realistic": True,
                            "coins_qty": float(sim_info["qty"]),
                            "notional_value": float(sim_info["notional_usdt"]),
                            "max_leverage": int(sim_info["max_leverage"]),
                            "is_calm": is_calm,
                            "engine_tag": engine_tag,
                        }
                ok = False
                if ok_exec:
                    if is_swing1d:
                        _eng_badge = "[1D-SWING] "
                    elif is_swing4h:
                        _eng_badge = "[4H-SWING] "
                    elif is_ema200:
                        _eng_badge = "[EMA200] "
                    elif v24_on and not is_calm:
                        _eng_badge = "[1H-DUAL] "
                    elif v23_on and not is_calm:
                        _eng_badge = "[V22] "
                    else:
                        _eng_badge = ""
                    hdr_tag = f"🌤️ {setup_tag}" if is_calm else (f"{_eng_badge}{setup_tag}" if is_swing else f"{_eng_badge}1H DON{don_n}")
                    a24_tag = f" | α24 {float(c['alpha24'])*100:+.1f}%" if (not is_calm and not is_swing and c.get("alpha24") is not None) else ""
                    trend_tag = f" | 🔥TREND-{eff_max_slots}" if is_trend_boost else ""
                    ok = portfolio.open_position(
                        symbol=sym, side=side, entry_price=price, size_usdt=margin, wick_sl=sl, tp1=tp1, tp2=tp2, tp3=tp3,
                        groq_reason=f"{hdr_tag}{ml_tag} | RVOL {rvol_val:.1f}x | CLV {clv_val:.2f}{a24_tag} | SL {sl_pct*100:.2f}% | TP {tp_tag}{be_tag}{sim_note} (риск {risk_pct_eff*100:.1f}%{ac_tag}{deep_brake_tag}{a24_boost_tag}{corr_tag}){oi_boost_tag}{trend_tag}"
                                    + (f" | ИИ p={c['ai_p']:.2f}: {c.get('ai_why', '')}" if c.get("ai_p") is not None else ""),
                        leverage=lev_used, atr_pct=c["atr"],
                        risk_usd=round(margin * lev_used * sl_pct, 3), exit_plan=plan, live_meta=live_meta)
                if ok:
                    if not is_swing:
                        self.last_signal_bar[sym] = bar
                    if is_calm:
                        self.calm_bar_opened[(bar, side_i)] = self.calm_bar_opened.get((bar, side_i), 0) + 1
                    else:
                        _bar_opened_map[(bar, side_i)] = _bar_opened_map.get((bar, side_i), 0) + 1
                    self.stats["opened"] += 1
                    row.update(entry=price, sl_pct=round(sl_pct, 5), tp1=tp1)
                    open_prefix = "🌤️ [CALM OPEN]" if is_calm else "🟢 [SM OPEN]"
                    tp_log = f"TP1 {tp1} ({r1:.1f}R) / TP2 {tp2} ({r2:.1f}R)" if use_hybrid else f"TP {tp1} ({r1}R)"
                    print(f"{open_prefix} {side} {sym} [{setup_tag}] @ {config.round_price(price)} | поза ${margin*lev_used:.1f} (маржа ${margin:.2f} x{lev_used}{sim_note}, риск {risk_pct_eff*100:.1f}%{ac_tag}){oi_boost_tag}{trend_tag} | "
                          f"SL {sl} ({sl_pct*100:.2f}%) | {tp_log}", flush=True)
                elif ok_exec:
                    skip = "tracker отклонил"
        if skip:
            print(f"⏭️ [SM SKIP] {side} {sym} (ML {float(c.get('ml_p') or 0)*100:.1f}%): {skip}", flush=True)
        row.update(opened=int(skip is None), skip_reason=skip or "")
        self._log(row)
        ml_v = float(c.get("ml_p") or c.get("ai_p") or 0.0)
        dec_lbl = ("BUY" if side == "LONG" else "SHORT") if skip is None else "SKIP"
        ev_item = {
            "symbol": sym,
            "time": time.strftime("%H:%M:%S"),
            "decision": dec_lbl,
            "confidence": ml_v,
            "ml_prob": round(ml_v * 100.0, 1) if ml_v > 0 else None,
            "model": c.get("ml_source", "Rule-Based Calm") if is_calm else "SM-ML v7 Dual-XGB (JSON)",
            "surge": round(float(c.get("rvol", _fv("rvol"))), 2),
            "pullback": 0.0,
            "reason": (f"🌤️ {c.get('setup', 'CALM')} | " if is_calm else f"1H Don{int(getattr(config, 'SM_DON_N', 24))} | ") + ("Вход открыт" if skip is None else f"Пропуск: {skip}"),
            "price": row.get("entry") or c["close"],
            "sl": None,
            "tp1": row.get("tp1"),
        }
        portfolio.recent_evaluations.insert(0, ev_item)
        if len(portfolio.recent_evaluations) > 30:
            portfolio.recent_evaluations = portfolio.recent_evaluations[:30]

    # ------------------------------------------------------------ ИИ-выход
    @staticmethod
    def _exit_log(row: Dict[str, Any]):
        try:
            new = not os.path.exists(config.GEMINI_EXIT_LOG_FILE)
            with open(config.GEMINI_EXIT_LOG_FILE, "a", newline="", encoding="utf-8") as fp:
                w = csv.DictWriter(fp, fieldnames=EXIT_LOG_FIELDS)
                if new:
                    w.writeheader()
                w.writerow({k: row.get(k, "") for k in EXIT_LOG_FIELDS})
        except Exception as e:
            print(f"⚠️ [SM-EXIT] не удалось записать лог: {e}", flush=True)

    @staticmethod
    def _position_snapshot(sym: str, pos: Dict[str, Any], now: float) -> Dict[str, Any]:
        """Снимок позиции в R (R = исходная дистанция до стопа). Все значения ориентированы по сделке: плюс = в нашу пользу."""
        entry = float(pos["entry_price"])
        cur = float(pos.get("current_price") or entry)
        rd = max(float(pos.get("risk_dist") or abs(entry - float(pos.get("original_sl", pos["wick_sl"])))), entry * 0.005)
        sg = 1 if pos.get("side", "LONG") == "LONG" else -1
        hi = float(pos.get("highest_price", entry))
        lo = float(pos.get("lowest_price", entry))
        r_now = sg * (cur - entry) / rd
        mfe = max(0.0, (hi - entry) / rd) if sg > 0 else max(0.0, (entry - lo) / rd)
        mae = -max(0.0, (entry - lo) / rd) if sg > 0 else -max(0.0, (hi - entry) / rd)
        stop_r = sg * (float(pos["wick_sl"]) - entry) / rd
        tp1_r = float((pos.get("exit_plan") or {}).get("tp1_r", config.SM_TP1_R))
        elapsed = now - float(pos.get("opened_at", now))
        ttl_h = float((pos.get("exit_plan") or {}).get("ttl_hours", config.TTL_HOURS))
        ttl_left = 999.0 if ttl_h <= 0 else max(0.0, ttl_h - elapsed / 3600.0)
        return dict(sym=sym, id=pos.get("id"), side=sg, age_min=elapsed / 60.0, ttl_left_h=ttl_left,
                    r=r_now, mfe=mfe, mae=mae, tp_left=tp1_r - r_now, stop_r=stop_r,
                    safe=bool(pos.get("breakeven_set") or stop_r > -0.5), price=cur)

    @staticmethod
    def _exit_features(work, btc):
        """Тяжёлая часть (pandas) в отдельном потоке: признаки по каждой открытой позиции."""
        out = []
        for snap, df in work:
            try:
                f = compute_features(df[["time_s", "open", "high", "low", "close", "volume", "quote_vol"]], btc)
                out.append(dict(snap, f=f))
            except Exception as e:
                print(f"⚠️ [SM-EXIT] {snap['sym']}: признаки: {type(e).__name__}: {e}", flush=True)
        return out

    async def review_exits(self):
        """Gemini пересматривает ОТКРЫТЫЕ позиции SM15 и может закрыть раньше TP1/стопа. Работает 24/7 (позиции сопровождаются круглосуточно).
        Закрываем, только если ИИ сказал CLOSE И p(TP1 раньше стопа) <= GEMINI_EXIT_MAX_P. ИИ недоступен -> ничего не делаем (HOLD)."""
        if not (config.GEMINI_EXIT_ENABLED and gemini_gate.enabled):
            return
        now = time.time()
        min_age = config.GEMINI_EXIT_MIN_AGE_MIN * 60
        snaps = []
        for sym, pos in list(portfolio.open_positions.items()):
            if not str((pos.get("exit_plan") or {}).get("profile", "")).startswith("SMART_MONEY_TG"):
                continue
            if now - float(pos.get("opened_at", now)) < min_age:
                continue
            snaps.append(self._position_snapshot(sym, pos, now))
        snaps = snaps[:max(1, config.GEMINI_EXIT_MAX_POSITIONS)]
        if not snaps:
            return
        btc = await self._klines("BTCUSDT")
        if btc is None:
            return
        bc = pd.Series(btc["close"].values)
        btc_tr = float(bc.ewm(span=96, adjust=False).mean().values[-1] / bc.ewm(span=480, adjust=False).mean().values[-1] - 1)
        dfs = await asyncio.gather(*[self._klines(sn["sym"]) for sn in snaps])
        work = [(sn, df) for sn, df in zip(snaps, dfs) if df is not None]
        if not work:
            return
        items = await asyncio.to_thread(self._exit_features, work, btc)
        if not items:
            return
        res = await gemini_gate.review_exits(items, btc_tr)
        if res is None:
            print(f"⚠️ [SM-EXIT] ИИ недоступен ({gemini_gate.last_error}) -> позиции живут по правилам", flush=True)
            return
        closed_n = 0
        for i, it in enumerate(items):
            r = res.get(i)
            if r is None:
                continue
            sym = it["sym"]
            want_close = r["a"] == "C" and r["p"] <= config.GEMINI_EXIT_MAX_P
            did = 0
            if want_close:
                pos = portfolio.open_positions.get(sym)
                # Пока ждали ответ ИИ, ExitManager мог закрыть позицию по стопу/TP1 (или она закрыта и открыта заново) — проверяем, что это та же сделка.
                if pos is not None and pos.get("id") == it["id"]:
                    px = float(pos.get("current_price") or it["price"])
                    if await live_executor.close_portfolio_position(
                        portfolio, sym, px,
                        reason=f"🤖 ИИ-выход ({it['r']:+.2f}R, p={r['p']:.2f}): {r['w']}",
                        partial_pct=1.0,
                    ):
                        did = 1
                    closed_n += 1
                    self.stats["ai_exits"] = self.stats.get("ai_exits", 0) + 1
            self._exit_log(dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), symbol=sym, side="LONG" if it["side"] > 0 else "SHORT",
                                age_min=int(it["age_min"]), r_now=round(it["r"], 2), mfe_r=round(it["mfe"], 2), mae_r=round(it["mae"], 2),
                                stop_r=round(it["stop_r"], 2), safe=int(it["safe"]), ai_p=round(r["p"], 2), ai_action=r["a"], ai_why=r["w"], closed=did))
        print(f"🤖 [SM-EXIT] ИИ пересмотрел {len(items)} позиций, закрыто досрочно {closed_n} (порог p<={config.GEMINI_EXIT_MAX_P})", flush=True)

    async def review_fast_fail_1h(self, dfs_map: Optional[Dict[str, Optional[pd.DataFrame]]] = None) -> int:
        """V22-Turbo FastFail: режет ложные пробои строго на закрытии 1H свечи (<=3.2ч, MFE < 0.25R, close <= -0.50R)."""
        if BAR != 3600 or not getattr(config, "SM_FAST_FAIL_ENABLED", True) or not portfolio.open_positions:
            return 0
        max_h = float(getattr(config, "SM_FAST_FAIL_MAX_HOURS", 3.2))
        max_mfe_r = float(getattr(config, "SM_FAST_FAIL_MAX_MFE_R", 0.25))
        cut_r = float(getattr(config, "SM_FAST_FAIL_CUT_R", -0.50))
        now = time.time()
        cut_n = 0
        for sym, pos in list(portfolio.open_positions.items()):
            ep = pos.get("exit_plan") or {}
            if (
                pos.get("is_calm")
                or pos.get("engine_tag") in ("swing1d", "swing4h")
                or ep.get("fast_fail_enabled") is False
                or pos.get("breakeven_set")
                or pos.get("lock2_set")
                or pos.get("tp1_hit")
            ):
                continue
            if not str(ep.get("profile", "")).startswith("SMART_MONEY_TG"):
                continue
            age_h = (now - float(pos.get("opened_at", now))) / 3600.0
            if not (0.5 <= age_h <= max_h):
                continue
            pos_id = pos.get("id")
            df = (dfs_map or {}).get(sym)
            if df is None or len(df) < 1:
                df = await self._klines_fast(sym)
            if df is None or len(df) < 1:
                continue
            cur_pos = portfolio.open_positions.get(sym)
            if cur_pos is None or cur_pos.get("id") != pos_id:
                continue
            entry = float(cur_pos["entry_price"])
            close_1h = float(df["close"].values[-1])
            sg = 1 if cur_pos.get("side", "LONG") == "LONG" else -1
            risk_dist = max(
                float(cur_pos.get("risk_dist") or abs(entry - float(cur_pos.get("original_sl", cur_pos["wick_sl"])))),
                entry * 0.005,
            )
            hi = max(float(cur_pos.get("highest_price", entry) or entry), close_1h)
            lo = min(float(cur_pos.get("lowest_price", entry) or entry), close_1h)
            mfe_r = max(0.0, (hi - entry) / risk_dist) if sg > 0 else max(0.0, (entry - lo) / risk_dist)
            r_close = sg * (close_1h - entry) / risk_dist
            if mfe_r < max_mfe_r and r_close <= cut_r:
                ok_cut = await live_executor.close_portfolio_position(
                    portfolio,
                    sym,
                    close_1h,
                    reason=f"⚡ V22 FastFail 1H ({r_close:+.2f}R за {age_h:.1f}ч, MFE {mfe_r:.2f}R)",
                    partial_pct=1.0,
                )
                if ok_cut:
                    cut_n += 1
                    print(
                        f"⚡ [V22 FAST-FAIL 1H] {sym} {cur_pos.get('side')}: close {close_1h} "
                        f"({r_close:+.2f}R <= {cut_r:+.2f}R, MFE {mfe_r:.2f}R < {max_mfe_r:.2f}R, age {age_h:.1f}ч) -> режем фейкаут!",
                        flush=True,
                    )
        return cut_n

    async def review_exits_ml_v7(self, btc: Optional[pd.DataFrame], mkt_breadth: float = 0.5):
        """Bot #2 (Exit-ML v7): каждые 5 мин оценивает открытые сделки — режет убытки, фиксит развороты на пике (Peak-Reg v3) и тянет ракеты до 7R."""
        if BAR != 3600 or not getattr(config, "SM_EXIT_ML_ENABLED", True) or not portfolio.open_positions or btc is None:
            return
        if sm_exit_ml_v7.load() is None:
            return
        now = time.time()
        min_age_h = float(getattr(config, "SM_EXIT_ML_MIN_AGE_H", 1.0))
        cut_thr = float(getattr(config, "SM_EXIT_ML_CUT_R", -0.20))
        peak_on = bool(getattr(config, "SM_EXIT_ML_PEAK_ENABLED", True))
        peak_min_r = float(getattr(config, "SM_EXIT_ML_PEAK_MIN_R", 1.20))
        peak_reg_thr = float(getattr(config, "SM_EXIT_ML_PEAK_REG_THR", -0.05))
        peak_margin = float(getattr(config, "SM_EXIT_ML_PEAK_MARGIN", 0.35))
        ext_min_p = float(getattr(config, "SM_EXIT_ML_EXTEND_MIN_P", 0.65))
        ext_trig_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TRIGGER_R", 3.50))
        ext_min_gain = float(getattr(config, "SM_EXIT_ML_EXTEND_R", 0.15))
        ext_lock_r = float(getattr(config, "SM_EXIT_ML_EXTEND_LOCK_R", 3.20))
        ext_tp_r = float(getattr(config, "SM_EXIT_ML_EXTEND_TP_R", 7.0))
        be_lock_r = float(getattr(config, "SM_SAFE_LOCK_R", 0.25))
        tp1_r = float(getattr(config, "SM_TP1_R", 4.0))

        checked = 0
        cut_n = 0
        peak_n = 0
        ext_n = 0
        need_save = False
        for sym, pos in list(portfolio.open_positions.items()):
            ep = pos.get("exit_plan") or {}
            if not str(ep.get("profile", "")).startswith("SMART_MONEY_TG"):
                continue
            if ep.get("exit_ml_enabled") is False:
                continue
            opened_at = float(pos.get("opened_at", now))
            age_h = (now - opened_at) / 3600.0
            if age_h < min_age_h:
                continue
            pos_id = pos.get("id")
            df = await self._klines_fast(sym)
            if df is None or len(df) < 205:
                continue
            cur_pos = portfolio.open_positions.get(sym)
            if cur_pos is None or cur_pos.get("id") != pos_id:
                continue

            entry = float(cur_pos["entry_price"])
            cur_px = float(cur_pos.get("current_price") or df["close"].values[-1] or entry)
            sg = 1 if cur_pos.get("side", "LONG") == "LONG" else -1
            risk_dist = max(float(cur_pos.get("risk_dist") or abs(entry - float(cur_pos.get("original_sl", cur_pos["wick_sl"])))), entry * 0.005)
            sl_pct = risk_dist / max(entry, 1e-9)
            r_now = sg * (cur_px - entry) / risk_dist
            portfolio.update_position_extremes(cur_pos, cur_px, cur_px, now_ts=now)
            hi = float(cur_pos.get("highest_price", entry) or entry)
            lo = float(cur_pos.get("lowest_price", entry) or entry)
            bars_since_mfe = max(0.0, (now - float(cur_pos.get("mfe_at_ts", opened_at))) / 3600.0)

            mfe_r = max(0.0, (hi - entry) / risk_dist) if sg > 0 else max(0.0, (entry - lo) / risk_dist)
            mae_r = -max(0.0, (entry - lo) / risk_dist) if sg > 0 else -max(0.0, (hi - entry) / risk_dist)

            rh = cur_pos.setdefault("ml_r_ts_hist", [])
            rh.append([float(now), float(r_now)])
            if len(rh) > 40:
                del rh[:-40]
            r_ref = 0.0
            if age_h >= 3.5:
                for ts_item in rh:
                    if now - float(ts_item[0]) >= 10500.0:
                        r_ref = float(ts_item[1])
            r_vel3 = r_now - r_ref
            r_ref1 = None
            for ts_item in rh:
                if now - float(ts_item[0]) >= 3000.0:
                    r_ref1 = float(ts_item[1])
            r_vel1 = (r_now - r_ref1) if (r_ref1 is not None and age_h >= 1.2) else 0.0

            cur_qv = float(df["quote_vol"].values[-1])
            qv_peak = max(float(cur_pos.get("ml_qv_peak") or cur_qv), cur_qv)
            cur_pos["ml_qv_peak"] = qv_peak
            vol_decay = cur_qv / max(qv_peak, 1e-9)

            pred_gain = await asyncio.to_thread(
                sm_exit_ml_v7.predict_hold_gain,
                df, btc, sg, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
                bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
            )
            if pred_gain is None:
                continue
            p_tp = None
            peak_gain = None
            if r_now >= 0.8:
                p_tp = await asyncio.to_thread(
                    sm_exit_ml_v7.predict_tp_prob,
                    df, btc, sg, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
                    bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
                )
                peak_gain = await asyncio.to_thread(
                    sm_exit_ml_v7.predict_peak_hold_gain,
                    df, btc, sg, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
                    bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
                )
            checked += 1

            cur_pos = portfolio.open_positions.get(sym)
            if cur_pos is None or cur_pos.get("id") != pos_id:
                continue

            is_hybrid_pos = float(ep.get("tp2_share", 0.0) or 0.0) > 0.001
            final_tp_r = float(ep.get("tp2_r", tp1_r)) if is_hybrid_pos else float(ep.get("tp1_r", tp1_r))
            eff_lock_r = float(ep.get("lock2_lock_r", 1.0)) if (cur_pos.get("lock2_set") or cur_pos.get("tp1_hit")) else be_lock_r
            ev_hold = (p_tp * final_tp_r + (1.0 - p_tp) * eff_lock_r) if p_tp is not None else None
            will_cut = (r_now < 0.0 and pred_gain < cut_thr)
            # КРИТИЧЕСКИЙ ПРИОРИТЕТ: сначала проверяем продление ракеты до 7R (исключает случай ALGOUSDT), и только потом фиксацию пика!
            will_ext = (
                (not cur_pos.get("ml_extended"))
                and r_now >= ext_trig_r
                and ((p_tp is not None and p_tp >= ext_min_p) or (p_tp is None and pred_gain > ext_min_gain))
                and (peak_gain is None or peak_gain >= peak_reg_thr)
            )
            will_peak_tp = (
                (not will_ext)
                and peak_on
                and r_now >= peak_min_r
                and (
                    (peak_gain is not None and peak_gain < peak_reg_thr)
                    or (peak_gain is None and ev_hold is not None and ev_hold < r_now - peak_margin)
                )
            )
            cur_pos["ml_exit_pred"] = round(float(pred_gain), 3)
            cur_pos["ml_exit_ts"] = time.strftime("%H:%M:%S")
            cur_pos["ml_exit_r_now"] = round(float(r_now), 2)
            cur_pos["ml_exit_p_tp"] = round(float(p_tp), 3) if p_tp is not None else None
            cur_pos["ml_exit_ev_hold"] = round(float(ev_hold), 2) if ev_hold is not None else None
            cur_pos["ml_exit_peak_gain"] = round(float(peak_gain), 3) if peak_gain is not None else None
            cur_pos["ml_exit_bars_since_mfe"] = round(float(bars_since_mfe), 1)
            cur_pos["ml_exit_verdict"] = (
                "✂️ Срез" if will_cut else ("🚀 Продление 7R" if will_ext else ("🎯 Фикс пика" if will_peak_tp else "🛡️ Держим"))
            )
            need_save = True

            if will_cut:
                if await live_executor.close_portfolio_position(
                    portfolio, sym, cur_px,
                    reason=f"🤖 Exit-ML срез ({r_now:+.2f}R, E={pred_gain:+.2f}R)",
                    partial_pct=1.0,
                ):
                    cut_n += 1
                    self.stats["ai_exits"] = self.stats.get("ai_exits", 0) + 1
            elif will_ext:
                new_sl = config.round_price(entry + sg * risk_dist * ext_lock_r)
                old_sl = float(cur_pos["wick_sl"])
                if (sg > 0 and new_sl > old_sl) or (sg < 0 and new_sl < old_sl):
                    cur_pos["wick_sl"] = new_sl
                cur_pos["breakeven_set"] = True
                new_ext_tp = config.round_price(entry + sg * risk_dist * ext_tp_r)
                if is_hybrid_pos:
                    cur_pos["tp2"] = new_ext_tp
                    if isinstance(cur_pos.get("exit_plan"), dict):
                        cur_pos["exit_plan"]["tp2_r"] = ext_tp_r
                else:
                    cur_pos["tp1"] = new_ext_tp
                    if isinstance(cur_pos.get("exit_plan"), dict):
                        cur_pos["exit_plan"]["tp1_r"] = ext_tp_r
                cur_pos["ml_extended"] = True
                cur_pos.setdefault("partial_notes", []).append(f"🚀 Exit-ML({ext_tp_r:.0f}R, lock +{ext_lock_r:.1f}R)")
                await live_executor.sync_sl_if_live(cur_pos, sym, new_sl=cur_pos["wick_sl"], new_tp=new_ext_tp)
                portfolio.save()
                need_save = False
                ext_n += 1
                print(
                    f"🚀 [SM-EXIT ML v7] {sym} продлён до {ext_tp_r:.0f}R (замок SL +{ext_lock_r:.1f}R={cur_pos['wick_sl']}, E={pred_gain:+.2f}R)",
                    flush=True,
                )
            elif will_peak_tp:
                pk_why = f"E_hold={peak_gain:+.2f}R" if peak_gain is not None else f"EV={ev_hold:+.2f}R"
                p_txt = f", P(4R)={p_tp*100:.0f}%" if p_tp is not None else ""
                if await live_executor.close_portfolio_position(
                    portfolio, sym, cur_px,
                    reason=f"🎯 Exit-ML пик! ({r_now:+.2f}R, {pk_why}{p_txt})",
                    partial_pct=1.0,
                ):
                    peak_n += 1
                    self.stats["ai_exits"] = self.stats.get("ai_exits", 0) + 1
        if need_save:
            portfolio.save()
        if checked > 0:
            print(f"🤖 [SM-EXIT ML v7] проверено {checked} позиций | срезано {cut_n} | пиков {peak_n} | продлено до {ext_tp_r:.0f}R: {ext_n}", flush=True)

    @staticmethod
    def _build_radar_240(
        syms_all: List[str],
        t_map: Dict[str, Dict[str, Any]],
        dfs_map: Dict[str, Optional[pd.DataFrame]],
        cand_map: Dict[str, Dict[str, Any]],
        don_n: int,
    ) -> List[Dict[str, Any]]:
        """Строит Топ-15 живого радара по всем 240 крипто-перпам без лишней загрузки свечей."""
        radar_rows: List[Dict[str, Any]] = []
        for s_r in syms_all:
            c_obj = cand_map.get(s_r)
            df_r = dfs_map.get(s_r)
            t_info = t_map.get(s_r) or {}
            if df_r is not None and len(df_r) >= don_n + 2:
                c_r = df_r["close"].values; h_r = df_r["high"].values; l_r = df_r["low"].values; qv_r = df_r["quote_vol"].values
                avg_q = float(qv_r[-21:-1].mean()) if len(qv_r) >= 21 else 0.0
                rvol_r = float(qv_r[-1]) / max(avg_q, 1e-9) if avg_q > 0 else 1.0
                dh_r = float(h_r[-(don_n + 1):-1].max())
                dl_r = float(l_r[-(don_n + 1):-1].min())
                px_r = float(c_r[-1])
                d_up = max(0.0, (dh_r - px_r) / max(px_r, 1e-9) * 100.0)
                d_dn = max(0.0, (px_r - dl_r) / max(px_r, 1e-9) * 100.0)
                pct_move = (px_r / max(float(c_r[-2]), 1e-9) - 1.0) * 100.0
            elif t_info:
                d_up = float(t_info.get("dist_to_high_24h", 0.5) or 0.5) * 100.0
                d_dn = float(t_info.get("dist_to_low_24h", 0.5) or 0.5) * 100.0
                rvol_r = round(float(t_info.get("rocket_heat", 1.0) or 1.0) * 0.25, 2)
                pct_move = float(t_info.get("price_change_24h_pct", 0.0) or 0.0)
            else:
                continue

            if c_obj is not None:
                c_side = "LONG" if c_obj["side"] > 0 else "SHORT"
                p_ml = float(c_obj.get("ml_p") or 0.0)
                sl_d = sl_pct_for(c_obj["atr"], config.SM_SL_ATR, config.SM_SL_MIN, config.SM_SL_MAX)
                d_brk = 0.0
                st_lbl = f"🚀 Сигнал 1H Don{don_n} (ML {p_ml*100:.1f}%)" if p_ml > 0 else f"🚀 Сигнал 1H Don{don_n}"
            else:
                c_side = "LONG" if d_up <= d_dn else "SHORT"
                p_ml = 0.0
                sl_d = 0.025
                d_brk = min(d_up, d_dn)
                st_lbl = f"👀 До пробоя Don{don_n}: {d_brk:.2f}%"
            radar_rows.append({
                "symbol": s_r, "candidate_side": c_side, "ml_prob": p_ml,
                "volume_surge_ratio": round(rvol_r, 2), "pct_5m": round(pct_move, 2),
                "sl_pct_distance": sl_d, "short_sl_dist": sl_d,
                "dist_to_breakout_pct": round(d_brk, 2), "rsi": 50.0, "radar_status": st_lbl,
                "_sort": (1 if c_obj else 0, p_ml, 100.0 - min(d_brk, 100.0), rvol_r),
            })
        radar_rows.sort(key=lambda x: x["_sort"], reverse=True)
        for rr in radar_rows:
            rr.pop("_sort", None)
        return radar_rows

    async def refresh_radar_15m(self):
        """Быстрое обновление радара всех 240 пар за 1 HTTP-запрос (0 доп. свечей, <0.5с) каждые 15 минут."""
        self._prefer_exchange_mirror()
        allow_tf = config.SM_ALLOW_TRADFI
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=max(600, config.SM_UNIVERSE * 2), allow_tradfi=allow_tf, ignore_24h_cap=True)
        if not tickers:
            return
        bad = config.SM_HARD_EXCLUDED if allow_tf else config.EXCLUDED_TICKERS
        ok = [t for t in tickers if t["symbol"].endswith("USDT") and t["symbol"] not in bad
              and (allow_tf or t["symbol"][:-4] not in config.STOCK_TICKER_ROOTS) and t["symbol"] != "BTCUSDT"
              and not t.get("is_new_listing")]
        ranked = sorted(ok, key=lambda t: float(t.get("volume_24h", 0) or 0), reverse=True)[:config.SM_UNIVERSE]
        if not ranked:
            return
        syms_all = [t["symbol"] for t in ranked]
        t_map = {t["symbol"]: t for t in ranked}
        don_n = int(getattr(config, "SM_DON_N", 24))
        portfolio.last_universe_count = len(syms_all)
        portfolio.last_scan_str = time.strftime("%H:%M:%S")
        portfolio.live_ml_ranking = self._build_radar_240(syms_all, t_map, {}, {}, don_n)[:15]
        portfolio.save()
        print(f"📡 [SM-RADAR 15m] обновлён живой радар по {len(syms_all)} крипто-перпам (1 запрос без нагрузки)", flush=True)

    async def maybe_review_exits_ml_v7(self):
        """Каждые 5 мин проверяет открытые сделки через Bot #2 Exit-ML (0 доп. свечей внутри часа), раз в 15 мин обновляет радар."""
        if BAR != 3600:
            return
        now = time.time()
        if now - self._last_radar_refresh >= 900:
            self._last_radar_refresh = now
            try:
                await self.refresh_radar_15m()
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM-RADAR 15m] ошибка: {type(e).__name__}: {e}", flush=True)

        interval_sec = max(60, int(getattr(config, "SM_EXIT_ML_INTERVAL_MIN", 5)) * 60)
        if now - self._last_exit_ml_review < interval_sec:
            return
        self._last_exit_ml_review = now
        try:
            if getattr(config, "SM_EXIT_ML_ENABLED", True) and portfolio.open_positions:
                btc = await self._klines_fast("BTCUSDT")
                await self.review_exits_ml_v7(btc, self._last_mkt_breadth)
        except Exception as e:
            self.stats["errors"] += 1
            print(f"⚠️ [SM-EXIT ML v7] ошибка пересмотра: {type(e).__name__}: {e}", flush=True)

    async def maybe_review_exits(self):
        """Запускает ИИ-пересмотр позиций не чаще, чем раз в GEMINI_EXIT_INTERVAL_MIN минут. Ошибки ИИ-выхода не должны ронять цикл сканера."""
        now = time.time()
        if now - self._last_exit_review < config.GEMINI_EXIT_INTERVAL_MIN * 60:
            return
        self._last_exit_review = now
        try:
            await self.review_exits()
        except Exception as e:
            self.stats["errors"] += 1
            print(f"⚠️ [SM-EXIT] ошибка ИИ-выхода: {type(e).__name__}: {e}", flush=True)

    @staticmethod
    def _is_realistic_paper_bitget() -> bool:
        return (
            (not live_executor.is_live_mode())
            and bool(getattr(config, "PAPER_REALISTIC_EXCHANGE", True))
            and live_executor.selected_exchange() == "bitget"
        )

    @staticmethod
    def _prefer_exchange_mirror():
        """При торговле или реалистичном Paper-режиме на Bitget синхронизируем зеркало котировок с Bitget (100% совпадение монет и листингов)."""
        want_bitget = (
            (live_executor.is_live_mode() and live_executor.selected_exchange() == "bitget")
            or SmartMoneyLive._is_realistic_paper_bitget()
        )
        binance_client.preferred_mirror_name = "bitget" if want_bitget else None
        if not want_bitget:
            return
        bg_idx = next((i for i, m in enumerate(binance_client.mirrors) if m.get("name") == "bitget"), -1)
        if bg_idx < 0:
            return
        if binance_client.active_mirror_name != "bitget" and time.time() >= binance_client._mirror_cooldowns.get(bg_idx, 0.0):
            binance_client.active_mirror_idx = bg_idx
            binance_client._ticker24_cache = ("", 0.0, [])
            print("🌐 [SM] Синхронизировано зеркало данных с биржей Bitget USDT-FUTURES: BITGET", flush=True)

    # ------------------------------------------------------------ главный цикл
    async def run_loop(self):
        if not config.SM_ENGINE_ENABLED:
            print("ℹ️ [SM] движок выключен (SM_ENGINE_ENABLED=false)", flush=True)
            return
        if not config.PAPER_TRADING and not config.SM_ALLOW_LIVE:
            print("🛑 [SM] PAPER_TRADING=false и SM_ALLOW_LIVE не включён — движок НЕ запущен (стратегия не доказана).", flush=True)
            return
        self.is_running = True
        self._last_preflight_retry = time.time()
        if live_executor.is_live_mode():
            ok_pre, msg_pre = await live_executor.preflight_check()
            print(f"🔌 [LIVE PREFLIGHT] [{live_executor.exchange_name()}] {msg_pre}", flush=True)
            if ok_pre:
                await live_executor.reconcile_positions(portfolio)
            self._prefer_exchange_mirror()
        elif self._is_realistic_paper_bitget():
            await bitget_executor.ensure_specs_loaded(use_live_specs=True)
            self._prefer_exchange_mirror()
            print(
                f"🧪 [PAPER BITGET-SIM] Реалистичный Paper режим (${portfolio.cash:.2f}): "
                f"{len(bitget_executor._specs)} контрактов Bitget LIVE (реальные maxLever, minTradeUSDT, minTradeNum, шаг лота, Cross Margin)",
                flush=True,
            )
        elif not config.PAPER_TRADING and config.SM_ALLOW_LIVE:
            print(f"🛑 [LIVE PREFLIGHT] Торговля не активна (LIVE_EXCHANGE={live_executor.selected_exchange()}): {live_executor.missing_config_hint()}", flush=True)
        if BAR == 3600:
            if getattr(config, "SM_ML_V7_ENABLED", True):
                sm_ml_v7.load()
            if getattr(config, "SM_EXIT_ML_ENABLED", True):
                sm_exit_ml_v7.load()
        if getattr(config, "SM_ML_TIERED_RISK_ENABLED", True) and getattr(config, "SM_ANTI_CHOP_ENABLED", True):
            _lo = float(getattr(config, "SM_ML_TIER_LOW_RISK", 0.040))
            _mid = float(config.SM_RISK_PCT)
            _hi = float(getattr(config, "SM_ML_TIER_HIGH_RISK", 0.100))
            _m = float(getattr(config, "SM_ANTI_CHOP_RISK_MULT", 0.50))
            _fl = float(getattr(config, "SM_ANTI_CHOP_MIN_RISK", 0.030))
            _norm_s = f"{_lo*100:.0f}/{_mid*100:.0f}/{_hi*100:.0f}%"
            _chop_s = f"{max(_fl, _lo*_m)*100:.0f}/{max(_fl, _mid*_m)*100:.0f}/{max(_fl, _hi*_m)*100:.0f}%"
            size_txt = (
                f"риск {_norm_s} (ML) ⇄ {_chop_s} (Anti-Chop)/стоп (потолок {config.SM_MAX_NOTIONAL_PCT*100:.0f}%)"
                if config.SM_NOTIONAL_USDT <= 0 else f"${config.SM_NOTIONAL_USDT:.0f}/сделка"
            )
        else:
            ac_txt = (
                f"⇄{config.SM_RISK_PCT*getattr(config, 'SM_ANTI_CHOP_RISK_MULT', 0.50)*100:.1f}% (Anti-Chop, ML>={getattr(config, 'SM_ML_V7_MIN_PROB', 0.22)*100:.0f}%)"
                if getattr(config, "SM_ANTI_CHOP_ENABLED", True) else ""
            )
            size_txt = (f"риск {config.SM_RISK_PCT*100:.1f}%{ac_txt}/стоп (потолок {config.SM_MAX_NOTIONAL_PCT*100:.0f}%)"
                        if config.SM_NOTIONAL_USDT <= 0 else f"${config.SM_NOTIONAL_USDT:.0f}/сделка")
        ttl_txt = "выкл" if config.SM_TTL_HOURS <= 0 else f"{config.SM_TTL_HOURS}ч"
        win_txt = "24/7" if getattr(config, "SM_TRADE_24H", True) else "08-24"
        _b_sh = float(getattr(config, "SM_PARTIAL_TP_SHARE", 0.0) or 0.0)
        _b_r = float(getattr(config, "SM_PARTIAL_TP_R", 2.0) or 2.0)
        _tp_banner = (
            f"TP {int(round(_b_sh*100))}%@{_b_r:.0f}R+{int(round((1.0-_b_sh)*100))}%@{config.SM_TP1_R:.0f}R"
            if (0.01 <= _b_sh <= 0.95 and 0.1 < _b_r < config.SM_TP1_R)
            else f"TP{config.SM_TP1_R:.1f}R"
        )
        _a24_ban = float(getattr(config, "SM_MIN_ALPHA24", 0.0) or 0.0)
        _a24_txt = f" α24>={_a24_ban*100:.0f}%" if _a24_ban > 0.0 else ""
        _slots_ban = (
            f"слотов {config.SM_MAX_SLOTS}→{getattr(config, 'SM_TREND_MAX_SLOTS', 15)} (TREND |BTC|≥{float(getattr(config, 'SM_TREND_BTC_MIN_24H', 0.040))*100:.0f}%)"
            if getattr(config, "SM_TREND_SLOTS_ENABLED", True)
            else f"слотов {config.SM_MAX_SLOTS} (макс {config.SM_MAX_SAME_SIDE}/сторона, {config.SM_MAX_PER_BAR}/свеча)"
        )
        if int(getattr(config, "SM_MAX_UNSHIELDED", 2) or 0) > 0:
            _slots_ban += f" | щит ≤{config.SM_MAX_UNSHIELDED} без БУ (Quiet≤{config.SM_DEAD_MAX_UNSHIELDED})"
        print(f"🧠 [SM v7 Dual-ML (Entry+Exit)] {TF_INTERVAL.upper()} Don{getattr(config, 'SM_DON_N', 24)}{_a24_txt} {_tp_banner} | {size_txt}, {config.SM_LEVERAGE}x Cross | "
              f"{_slots_ban} | "
              f"TTL {ttl_txt} | {win_txt} | {'PAPER' if config.PAPER_TRADING else 'LIVE!'}", flush=True)
        while self.is_running:
            try:
                now = time.time()
                if live_executor.is_live_mode() and (not live_executor.account_ready) and (now - getattr(self, "_last_preflight_retry", 0.0) >= 60.0):
                    self._last_preflight_retry = now
                    ok_pre, msg_pre = await live_executor.preflight_check()
                    if ok_pre:
                        print(f"🔌 [LIVE PREFLIGHT] {msg_pre}", flush=True)
                        await live_executor.reconcile_positions(portfolio)
                cur_bar = int(now // BAR) * BAR
                nxt = cur_bar + BAR + 6                      # через 6 с после закрытия 15m свечи
                if self.last_bar != cur_bar and now >= cur_bar + 6:
                    is_cold_start = (self.last_bar == 0)
                    bar_age_s = now - cur_bar
                    stale_max_s = int(getattr(config, "SM_STARTUP_STALE_BAR_MAX_SEC", 300) or 0)
                    allow_new = True
                    if is_cold_start and stale_max_s > 0 and bar_age_s > stale_max_s:
                        allow_new = False
                        print(
                            f"⏳ [SM] Старт сервера через {int(bar_age_s // 60)}м {int(bar_age_s % 60)}с после закрытия 1H бара "
                            f"(>{stale_max_s // 60}м): обновляем радар без открытия устаревших сделок, ждём свежую свечу :00.",
                            flush=True,
                        )
                    self.last_bar = cur_bar
                    await self.scan_once(allow_entries=allow_new)
                await self.maybe_review_exits_ml_v7()
                await self.maybe_review_exits()        # 24/7 по своему таймеру (раз в 40 мин), независимо от окна входов 08-24
                await asyncio.sleep(max(2.0, min(30.0, nxt - time.time())))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] ошибка цикла: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(10)


sm_live = SmartMoneyLive()
