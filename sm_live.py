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
import asyncio, csv, os, time
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import pandas as pd
import config
from binance_client import binance_client
from tracker import portfolio
from smart_money_engine import compute_1h_donchian_features, compute_features, side_flags, sl_pct_for
from gemini_gate import gemini_gate
from sm_ml_v7 import sm_ml_v7
from sm_exit_ml_v7 import sm_exit_ml_v7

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
        self.paused_dd = False
        self.stats = {"scans": 0, "signals": 0, "opened": 0, "errors": 0}
        self._sems: Dict[int, asyncio.Semaphore] = {}
        self._last_exit_review = 0.0           # время последнего пересмотра позиций Gemini (таймер GEMINI_EXIT_INTERVAL_MIN)
        self._last_exit_ml_review = 0.0        # время последнего пересмотра позиций Bot #2 Exit-ML (каждые 5 мин)
        self._last_radar_refresh = 0.0         # время последнего 15-мин обновления радара 240 пар
        self._last_mkt_breadth = 0.5
        self._kcache: Dict[str, Any] = {}      # sym -> (зеркало, {open_ms: свеча}) — инкрементальная подгрузка баров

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

    # ------------------------------------------------------------ данные
    # Параметр "верхняя граница времени" для постраничной подгрузки истории на зеркалах с потолком 200-300 свечей
    _PAGE_PARAM = {"bitget": ("endTime", -1), "okx": ("after", 0), "bybit": ("end", -1)}
    KEEP_BARS = 350 if BAR == 3600 else 1100

    async def _full_history(self, sym: str, mirror: str) -> Optional[np.ndarray]:
        """Полная история (1H: >=250 баров за 1 запрос; при необходимости докачиваем страницами)."""
        req_limit = 300 if BAR == 3600 else 1000
        min_need = 250 if BAR == 3600 else 950
        max_pages = 3 if BAR == 3600 else 8
        raw = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": TF_INTERVAL, "limit": req_limit})
        if not raw:
            return None
        arr = _to_arr(raw)
        if len(arr) < min_need and binance_client.active_mirror_name == mirror and mirror in self._PAGE_PARAM:
            pname, shift = self._PAGE_PARAM[mirror]
            for _ in range(max_pages):
                if len(arr) >= min_need:
                    break
                page = await binance_client._request_with_fallback(
                    "klines", params={"symbol": sym, "interval": TF_INTERVAL, "limit": req_limit, pname: int(arr[:, 0].min()) + shift})
                if not page or binance_client.active_mirror_name != mirror:
                    break
                before = len(arr)
                arr = _merge(arr, _to_arr(page))
                if len(arr) == before:                      # история закончилась (молодая монета)
                    break
        return arr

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
                    arr = await self._full_history(sym, mirror)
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

    @staticmethod
    def detect_market_regime(mkt_breadth: float, btc_tr: float, btc_atr_ratio: float) -> Tuple[bool, str]:
        """Определяет режим рынка: True = 🔥 ТРЕНД (полный газ), False = 🧊 БОКОВИК (снайпер 0.5x)."""
        if not getattr(config, "SM_AUTO_REGIME_ENABLED", True):
            return True, "🔥 ТРЕНД"
        is_hot = (
            mkt_breadth <= 0.25
            or mkt_breadth >= 0.75
            or abs(btc_tr) >= 0.03
            or btc_atr_ratio >= 1.25
        )
        return (True, "🔥 ТРЕНД (полный газ)") if is_hot else (False, "🧊 БОКОВИК (снайпер 0.5x)")

    @staticmethod
    def is_cold_streak(trade_history: List[Dict[str, Any]], now_ts: Optional[float] = None) -> Tuple[bool, str]:
        """ColdGuard: определяет серию минусов или низкий скользящий WR для авто-перехода в защиту 0.5x, и сам снимает её при восстановлении."""
        if not getattr(config, "SM_COLD_GUARD_ENABLED", True) or not trade_history:
            return False, ""
        streak_lim = max(1, int(getattr(config, "SM_COLD_GUARD_STREAK", 3)))
        min_wr = float(getattr(config, "SM_COLD_GUARD_MIN_WR", 0.40))
        decay_h = float(getattr(config, "SM_COLD_GUARD_DECAY_HOURS", 12.0))
        now_val = time.time() if now_ts is None else float(now_ts)
        last_ts = float(trade_history[-1].get("closed_at_ts") or 0.0)
        if decay_h > 0 and last_ts > 0 and (now_val - last_ts) >= decay_h * 3600.0:
            return False, ""
        cons = 0
        for tr in reversed(trade_history):
            if float(tr.get("realized_pnl", 0.0) or 0.0) < 0:
                cons += 1
            else:
                break
        if cons >= streak_lim:
            return True, f"{cons} минуса подряд"
        recent = trade_history[-6:]
        if len(recent) >= 5:
            if all(float(tr.get("realized_pnl", 0.0) or 0.0) > 0 for tr in trade_history[-2:]):
                return False, ""
            wr = sum(1 for tr in recent if float(tr.get("realized_pnl", 0.0) or 0.0) > 0) / len(recent)
            if wr < min_wr:
                return True, f"WR {wr * 100:.0f}% за {len(recent)} сд."
        return False, ""

    def _heavy(self, work, btc, btc_tr, rej=None, mkt_breadth: float = 0.5, btc_ema_tr: float = 0.0, is_hot: bool = True, reg_icon_override: Optional[str] = None):
        """Тяжёлая часть (pandas + ML v7 TP+AntiSL + Auto-Regime): признаки и оценка сигнала. Запускается в отдельном потоке."""
        cands = []
        use_1h = (BAR == 3600)
        don_n = int(getattr(config, "SM_DON_N", 24))
        ml_on = use_1h and bool(getattr(config, "SM_ML_V7_ENABLED", True))
        if is_hot:
            ml_min_p = float(getattr(config, "SM_ML_V7_MIN_PROB", 0.22))
            ml_counter_p = float(getattr(config, "SM_ML_V7_COUNTER_BTC_MIN_PROB", 0.30))
            ml_max_sl_p = float(getattr(config, "SM_ML_V7_MAX_SL_PROB", 0.45))
            risk_mult = 1.0
            reg_icon = reg_icon_override or "🔥"
        else:
            ml_min_p = float(getattr(config, "SM_CHOP_MIN_PROB", 0.28))
            ml_counter_p = float(getattr(config, "SM_CHOP_COUNTER_BTC_MIN_PROB", 0.35))
            ml_max_sl_p = float(getattr(config, "SM_CHOP_MAX_SL_PROB", 0.38))
            risk_mult = float(getattr(config, "SM_CHOP_RISK_MULT", 0.50))
            reg_icon = reg_icon_override or "🧊"
        for s, df in work:
            try:
                if use_1h:
                    f = compute_1h_donchian_features(df[["time_s", "open", "high", "low", "close", "quote_vol"]], don_n=don_n)
                    sgs = self.evaluate_1h(f, rej)
                else:
                    f = compute_features(df[["time_s", "open", "high", "low", "close", "volume", "quote_vol"]], btc)
                    sgs = self.evaluate(f, btc_tr, rej)
                for sg in sgs:
                    if ml_on:
                        p, p_sl = sm_ml_v7.predict_entry_scores(df, btc, sg["side"], mkt_breadth)
                        with_btc = (btc_ema_tr == 0.0) or (sg["side"] * btc_ema_tr >= 0.0)
                        req_p = ml_min_p if with_btc else ml_counter_p
                        if p is not None and p < req_p:
                            if rej is not None:
                                rkey = "ml_v7_btc" if not with_btc else "ml_v7"
                                rej[rkey] = rej.get(rkey, 0) + 1
                            continue
                        if p_sl is not None and p_sl >= ml_max_sl_p:
                            if rej is not None:
                                rej["anti_sl"] = rej.get("anti_sl", 0) + 1
                            continue
                        if p is not None:
                            sg["ml_p"] = p
                            sg["rank"] = p
                        if p_sl is not None:
                            sg["sl_p"] = p_sl
                        sg["with_btc"] = with_btc
                    sg["risk_mult"] = risk_mult
                    sg["regime_tag"] = reg_icon
                    sg["is_hot"] = bool(is_hot)
                    qv = df["quote_vol"].values; tb = df["tbq"].values
                    with np.errstate(all="ignore"):
                        dl = float(np.nanmean((2 * tb[-4:] - qv[-4:]) / np.where(qv[-4:] == 0, np.nan, qv[-4:]))) if not np.isnan(tb[-4:]).all() else float("nan")
                    cands.append(dict(sym=s, f=f, close=float(df["close"].values[-1]), taker_delta4=dl, **sg))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] {s}: {type(e).__name__}: {e}", flush=True)
        return cands

    # ------------------------------------------------------------ один проход по закрытию 1H/15m бара
    async def scan_once(self):
        self.stats["scans"] += 1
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
        btc_ema_tr = float(bc.ewm(span=20, adjust=False).mean().values[-1] / max(float(bc.ewm(span=50, adjust=False).mean().values[-1]), 1e-9) - 1.0) if BAR == 3600 else btc_tr
        bh = pd.Series(btc["high"].values.astype(np.float64)); bl = pd.Series(btc["low"].values.astype(np.float64)); bpc = bc.astype(np.float64).shift(1)
        b_tr_raw = np.maximum(bh - bl, np.maximum((bh - bpc).abs(), (bl - bpc).abs()))
        b_atr14 = float(b_tr_raw.ewm(alpha=1.0 / 14.0, adjust=False).mean().iloc[-1])
        b_atr72 = float(b_tr_raw.ewm(alpha=1.0 / 72.0, adjust=False).mean().iloc[-1])
        btc_atr_ratio = b_atr14 / max(b_atr72, 1e-9)
        # 2-этапный охват 240 крипто-перпов биржи (без лишней нагрузки на RAM и API Render).
        allow_tf = config.SM_ALLOW_TRADFI
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=max(600, config.SM_UNIVERSE * 2), allow_tradfi=allow_tf)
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
        don_n = int(getattr(config, "SM_DON_N", 48))
        don_rv = float(getattr(config, "SM_DON_MIN_RVOL", 1.5))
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
                if has_don and has_vol:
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
        # Ширина рынка по ВСЕМ монетам юниверса (до 240: 1H EMA50 для загруженных + знак 24h для остальных, 0 доп. запросов)
        ab_cnt, ab_tot = 0, 0
        for s_b in syms_all:
            df_b = dfs_map.get(s_b)
            if df_b is not None and len(df_b) >= 60:
                c_b = pd.Series(df_b["close"].values.astype(np.float64))
                if float(c_b.iloc[-1]) > float(c_b.ewm(span=50, adjust=False).mean().iloc[-1]):
                    ab_cnt += 1
                ab_tot += 1
            else:
                t_b = t_map.get(s_b) or {}
                chg_b = t_b.get("price_change_24h_pct")
                if chg_b is not None:
                    if float(chg_b) > 0.0:
                        ab_cnt += 1
                    ab_tot += 1
        mkt_breadth = ab_cnt / max(ab_tot, 1) if ab_tot > 0 else 0.5
        self._last_mkt_breadth = mkt_breadth
        self._last_breadth_n = ab_tot
        is_hot, regime_tag = self.detect_market_regime(mkt_breadth, btc_tr, btc_atr_ratio)
        is_cold, cold_why = self.is_cold_streak(getattr(portfolio, "trade_history", []))
        eff_hot = is_hot and (not is_cold)
        if is_cold:
            regime_tag = f"🛡️ АВТО-ЗАЩИТА 0.5x ({cold_why})"
        self._last_is_hot = eff_hot
        self._last_regime_tag = regime_tag

        # Bot #2 (Exit-ML v7): сопровождает открытые позиции до открытия новых кандидатов (высвобождая слоты)
        self._last_exit_ml_review = time.time()
        self._last_radar_refresh = self._last_exit_ml_review
        await self.review_exits_ml_v7(btc, mkt_breadth)

        # Очистка старых счётчиков bar_opened (старше 2 баров)
        self.bar_opened = {k: v for k, v in self.bar_opened.items() if bar_t - k[0] <= 2 * BAR}
        rej: Dict[str, int] = {}
        reg_icon_ovr = "🛡️" if is_cold else ("🔥" if eff_hot else "🧊")
        cands = await asyncio.to_thread(self._heavy, work, btc, btc_tr, rej, mkt_breadth, btc_ema_tr, eff_hot, reg_icon_ovr)
        print(f"🔎 [SM] отказы по фильтрам ({regime_tag}, кандидатов предфильтра {len(work)}): " + (", ".join(f"{k}={v}" for k, v in sorted(rej.items(), key=lambda kv: -kv[1])) or "нет"), flush=True)
        try:
            import resource
            rss = f" | память процесса ~{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} МБ (лимит Render free 512)"
        except Exception:
            rss = ""
        print(f"📥 [SM] данные [{TF_INTERVAL}]: охват {len(syms_all)} монет (свечи запрошены для {len(fetch_syms)} активных), "
              f"коротких {_SHORT['n']}, не на баре {stale}, предфильтр Don{don_n} {len(work)}{rss}", flush=True)

        # Обновляем счётчики, радар, воронку и статус для HEARTBEAT / дашборда
        cands.sort(key=lambda c: (c.get("rank", 0.0), c["score"], c["atr"]), reverse=True)
        ml_rej = int(rej.get("ml_v7", 0)) + int(rej.get("ml_v7_btc", 0)) + int(rej.get("anti_sl", 0))
        hg_cnt = len(cands) + ml_rej
        portfolio.last_universe_count = len(syms_all)
        portfolio.last_scan_str = time.strftime("%H:%M:%S")
        portfolio.btc_regime_str = f"{regime_tag} | 1H Don{don_n}+MLv7 | Ширина({ab_tot}): {mkt_breadth*100:.0f}% | BTC 24h: {btc_tr*100:+.2f}%"
        portfolio.funnel_stats["universe"] = portfolio.funnel_stats.get("universe", 0) + len(syms_all)
        portfolio.funnel_stats["gate_failed"] = portfolio.funnel_stats.get("gate_failed", 0) + max(0, len(syms_all) - hg_cnt)
        portfolio.funnel_stats["hard_gates"] = portfolio.funnel_stats.get("hard_gates", 0) + hg_cnt
        portfolio.funnel_stats["groq_evaluated"] = portfolio.funnel_stats.get("groq_evaluated", 0) + hg_cnt
        portfolio.funnel_stats["groq_skip"] = portfolio.funnel_stats.get("groq_skip", 0) + ml_rej

        cand_map = {c["sym"]: c for c in cands}
        portfolio.live_ml_ranking = self._build_radar_240(syms_all, t_map, dfs_map, cand_map, don_n)[:15]

        print(f"🧭 [SM v7] {TF_INTERVAL} Don{don_n}+MLv7 (BTC 24h {btc_tr*100:+.2f}%, ширина({ab_tot}) {mkt_breadth*100:.0f}%), монет {len(syms_all)} (свечи {len(fetch_syms)}), кандидатов {len(cands)}", flush=True)
        await self._ai_review(cands, btc_tr)
        for c in cands:
            await self._try_open(c, btc_tr)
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

    async def _try_open(self, c: Dict[str, Any], btc_tr: float):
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
        if c.get("ai_p") is not None:
            row.update(ai_p=round(c["ai_p"], 2), ai_why=c.get("ai_why", ""))
        elif c.get("ml_p") is not None:
            row.update(ai_p=round(c["ml_p"], 3), ai_why="SM-ML v7 Dual-XGB (JSON)")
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
        same_side_cnt = sum(1 for p in portfolio.open_positions.values() if p.get("side") == side)
        unsh_same_side = sum(1 for p in portfolio.open_positions.values() if p.get("side") == side and not p.get("breakeven_set"))
        max_unsh = int(getattr(config, "SM_MAX_UNSHIELDED_SAME_SIDE", 3))
        is_hot_cand = bool(c.get("is_hot", getattr(self, "_last_is_hot", True)))
        if sym in portfolio.open_positions:
            skip = "уже открыта"
        elif (bar - self.last_signal_bar.get(sym, 0) < cd_bars * BAR) or (last_close_ts > 0 and (time.time() - last_close_ts) < cd_bars * BAR):
            skip = f"кулдаун {max(1, (cd_bars * BAR) // 3600)}ч"
            portfolio.funnel_stats["cooldown_blocked"] = portfolio.funnel_stats.get("cooldown_blocked", 0) + 1
        elif len(portfolio.open_positions) >= config.SM_MAX_SLOTS:
            skip = "слоты заняты"
        elif same_side_cnt >= int(getattr(config, "SM_MAX_SAME_SIDE", 6)):
            skip = "лимит стороны"
        elif (not is_hot_cand) and max_unsh > 0 and unsh_same_side >= max_unsh:
            skip = f"HeatCap: {unsh_same_side}/{max_unsh} неприкрытых {side}"
        elif self.bar_opened.get((bar, side_i), 0) >= int(getattr(config, "SM_MAX_PER_BAR", 2)):
            skip = "лимит на свечу"
        elif c.get("ai_status") == "reject":
            skip = f"ИИ отказ p={c['ai_p']:.2f}: {c.get('ai_why', '')}"
        elif c.get("ai_status") == "down" and not config.GEMINI_FAIL_OPEN:
            skip = "ИИ недоступен (fail-closed)"
        price = None
        if not skip:
            price = await binance_client.fetch_price(sym)
            if not price or abs(price / c["close"] - 1) > config.SM_MAX_DRIFT:
                skip = "цена ушла от сигнала"
        if not skip:
            sl_pct = sl_pct_for(c["atr"], config.SM_SL_ATR, config.SM_SL_MIN, config.SM_SL_MAX)
            r1 = config.SM_TP1_R
            sgn = 1 if side == "LONG" else -1
            sl = config.round_price(price * (1 - sgn * sl_pct))
            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
            tp2 = config.round_price(price * (1 + sgn * sl_pct * round(r1 * 1.25, 2)))
            tp3 = config.round_price(price * (1 + sgn * sl_pct * round(r1 * 1.5, 2)))
            ref_eq = max(10.0, portfolio.cash + sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in portfolio.open_positions.values()))
            risk_mult = float(c.get("risk_mult", 1.0))
            eff_risk_pct = float(getattr(config, "SM_RISK_PCT", 0.080)) * risk_mult
            if config.SM_NOTIONAL_USDT > 0:
                notional = config.SM_NOTIONAL_USDT * risk_mult * (ref_eq / max(config.INITIAL_BALANCE, 1.0) if config.SM_REINVEST else 1.0)
            else:
                notional = (ref_eq * eff_risk_pct) / max(sl_pct, 1e-6)
            notional = min(notional, ref_eq * config.SM_MAX_NOTIONAL_PCT)   # жёсткий потолок размера позиции
            margin = round(min(notional / max(config.SM_LEVERAGE, 1), portfolio.cash * 0.5), 4)
            if margin < config.SM_MIN_MARGIN_USDT:
                skip = "маржа слишком мала"
            else:
                be_trig = float(getattr(config, "SM_BE_TRIGGER_R", 99.0))
                safe_r = be_trig if 0 < be_trig < 90.0 else 99.0
                don_n = int(getattr(config, "SM_DON_N", 48))
                setup_tag = c.get("setup", f"1H_DON{don_n}")
                plan = {
                    "profile": f"SMART_MONEY_TG_{setup_tag}",
                    "tp1_r": r1, "tp1_share": 1.0, "tp1_lock_r": 0.0,
                    "tp2_r": round(r1 * 1.25, 2), "tp2_share": 0.0, "tp2_lock_r": 0.0,
                    "tp3_r": round(r1 * 1.5, 2), "tp3_share": 0.0, "tp3_lock_r": 0.0,
                    "trail_r": 99.0, "early_be_r": safe_r,
                    "safe_lock_r": float(getattr(config, "SM_SAFE_LOCK_R", 0.0)),
                    "safe_buf_pct": float(getattr(config, "SM_SAFE_BUFFER_PCT", 0.0020)),
                    "lock2_trigger_r": float(getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)),
                    "lock2_lock_r": float(getattr(config, "SM_LOCK2_LOCK_R", 1.0)),
                    "ttl_hours": int(getattr(config, "SM_TTL_HOURS", 0)),
                    "stag_min": config.SM_STAG_MINUTES, "stag_mfe_r": config.SM_STAG_MFE_R,
                }
                rvol_val = float(c.get("rvol", _fv("rvol")))
                clv_val = float(c.get("clv", _fv("clv")))
                ml_tag = f" | ML {c['ml_p']*100:.1f}%" if c.get("ml_p") is not None else ""
                sl_p_tag = f" | SL-риск {c['sl_p']*100:.0f}%" if c.get("sl_p") is not None else ""
                reg_ic = str(c.get("regime_tag", "🔥"))
                be_tag = f" | БУ @{safe_r:.1f}R" if safe_r < 90.0 else ""
                ok = portfolio.open_position(
                    symbol=sym, side=side, entry_price=price, size_usdt=margin, wick_sl=sl, tp1=tp1, tp2=tp2, tp3=tp3,
                    groq_reason=f"{reg_ic} 1H DON{don_n}{ml_tag}{sl_p_tag} | RVOL {rvol_val:.1f}x | CLV {clv_val:.2f} | SL {sl_pct*100:.2f}% | TP {r1:.1f}R{be_tag} (риск {eff_risk_pct*100:.1f}%)"
                                + (f" | ИИ p={c['ai_p']:.2f}: {c.get('ai_why', '')}" if c.get("ai_p") is not None else ""),
                    leverage=config.SM_LEVERAGE, atr_pct=c["atr"],
                    risk_usd=round(margin * config.SM_LEVERAGE * sl_pct, 3), exit_plan=plan)
                if ok:
                    self.last_signal_bar[sym] = bar
                    self.bar_opened[(bar, side_i)] = self.bar_opened.get((bar, side_i), 0) + 1
                    self.stats["opened"] += 1
                    row.update(entry=price, sl_pct=round(sl_pct, 5), tp1=tp1)
                    print(f"🟢 [SM OPEN] {side} {sym} [{setup_tag}] @ {config.round_price(price)} | поза ${notional:.1f} (маржа ${margin:.2f} x{config.SM_LEVERAGE}) | "
                          f"SL {sl} ({sl_pct*100:.2f}%) | TP {tp1} ({r1}R)", flush=True)
                else:
                    skip = "tracker отклонил"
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
            "model": "SM-ML v7 Dual-XGB (JSON)",
            "surge": round(float(c.get("rvol", _fv("rvol"))), 2),
            "pullback": 0.0,
            "reason": f"1H Don{int(getattr(config, 'SM_DON_N', 24))} | " + ("Вход открыт" if skip is None else f"Пропуск: {skip}"),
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
                    portfolio.close_position(sym, px, reason=f"🤖 ИИ-выход ({it['r']:+.2f}R, p={r['p']:.2f}): {r['w']}", partial_pct=1.0)
                    did = 1
                    closed_n += 1
                    self.stats["ai_exits"] = self.stats.get("ai_exits", 0) + 1
            self._exit_log(dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), symbol=sym, side="LONG" if it["side"] > 0 else "SHORT",
                                age_min=int(it["age_min"]), r_now=round(it["r"], 2), mfe_r=round(it["mfe"], 2), mae_r=round(it["mae"], 2),
                                stop_r=round(it["stop_r"], 2), safe=int(it["safe"]), ai_p=round(r["p"], 2), ai_action=r["a"], ai_why=r["w"], closed=did))
        print(f"🤖 [SM-EXIT] ИИ пересмотрел {len(items)} позиций, закрыто досрочно {closed_n} (порог p<={config.GEMINI_EXIT_MAX_P})", flush=True)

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
            prev_hi = float(cur_pos.get("highest_price", entry) or entry)
            prev_lo = float(cur_pos.get("lowest_price", entry) or entry)
            hi = max(prev_hi, cur_px)
            lo = min(prev_lo, cur_px)
            cur_pos.setdefault("mfe_at_ts", opened_at)
            if (sg > 0 and cur_px > prev_hi) or (sg < 0 and cur_px < prev_lo):
                cur_pos["mfe_at_ts"] = now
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

            ev_hold = (p_tp * tp1_r + (1.0 - p_tp) * be_lock_r) if p_tp is not None else None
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
                portfolio.close_position(
                    sym, cur_px,
                    reason=f"🤖 Exit-ML срез ({r_now:+.2f}R, E={pred_gain:+.2f}R)",
                    partial_pct=1.0,
                )
                cut_n += 1
                self.stats["ai_exits"] = self.stats.get("ai_exits", 0) + 1
            elif will_ext:
                new_sl = config.round_price(entry + sg * risk_dist * ext_lock_r)
                old_sl = float(cur_pos["wick_sl"])
                if (sg > 0 and new_sl > old_sl) or (sg < 0 and new_sl < old_sl):
                    cur_pos["wick_sl"] = new_sl
                cur_pos["breakeven_set"] = True
                cur_pos["tp1"] = config.round_price(entry + sg * risk_dist * ext_tp_r)
                cur_pos["ml_extended"] = True
                if isinstance(cur_pos.get("exit_plan"), dict):
                    cur_pos["exit_plan"]["tp1_r"] = ext_tp_r
                cur_pos.setdefault("partial_notes", []).append(f"🚀 Exit-ML({ext_tp_r:.0f}R, lock +{ext_lock_r:.1f}R)")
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
                portfolio.close_position(
                    sym, cur_px,
                    reason=f"🎯 Exit-ML пик! ({r_now:+.2f}R, {pk_why}{p_txt})",
                    partial_pct=1.0,
                )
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
        allow_tf = config.SM_ALLOW_TRADFI
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=max(600, config.SM_UNIVERSE * 2), allow_tradfi=allow_tf)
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

    # ------------------------------------------------------------ главный цикл
    async def run_loop(self):
        if not config.SM_ENGINE_ENABLED:
            print("ℹ️ [SM] движок выключен (SM_ENGINE_ENABLED=false)", flush=True)
            return
        if not config.PAPER_TRADING and not config.SM_ALLOW_LIVE:
            print("🛑 [SM] PAPER_TRADING=false и SM_ALLOW_LIVE не включён — движок НЕ запущен (стратегия не доказана).", flush=True)
            return
        self.is_running = True
        if BAR == 3600:
            if getattr(config, "SM_ML_V7_ENABLED", True):
                sm_ml_v7.load()
            if getattr(config, "SM_EXIT_ML_ENABLED", True):
                sm_exit_ml_v7.load()
        size_txt = (f"риск {config.SM_RISK_PCT*100:.1f}%/стоп (потолок {config.SM_MAX_NOTIONAL_PCT*100:.0f}%)"
                    if config.SM_NOTIONAL_USDT <= 0 else f"${config.SM_NOTIONAL_USDT:.0f}/сделка")
        ttl_txt = "выкл" if config.SM_TTL_HOURS <= 0 else f"{config.SM_TTL_HOURS}ч"
        win_txt = "24/7" if getattr(config, "SM_TRADE_24H", True) else "08-24"
        print(f"🧠 [SM v7 Dual-ML (Entry+Exit)] {TF_INTERVAL.upper()} Don{getattr(config, 'SM_DON_N', 24)} TP{config.SM_TP1_R:.1f}R | {size_txt}, {config.SM_LEVERAGE}x Cross | "
              f"слотов {config.SM_MAX_SLOTS} (макс {config.SM_MAX_SAME_SIDE}/сторона, {config.SM_MAX_PER_BAR}/свеча) | "
              f"TTL {ttl_txt} | {win_txt} | {'PAPER' if config.PAPER_TRADING else 'LIVE!'}", flush=True)
        while self.is_running:
            try:
                now = time.time()
                cur_bar = int(now // BAR) * BAR
                nxt = cur_bar + BAR + 6                      # через 6 с после закрытия 15m свечи
                if self.last_bar != cur_bar and now >= cur_bar + 6:
                    self.last_bar = cur_bar
                    await self.scan_once()
                await self.maybe_review_exits_ml_v7()
                await self.maybe_review_exits()        # 24/7 по своему таймеру (раз в 40 мин), независимо от окна входов 08-24
                await asyncio.sleep(max(2.0, min(30.0, nxt - time.time())))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] ошибка цикла: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(10)


sm_live = SmartMoneyLive()
