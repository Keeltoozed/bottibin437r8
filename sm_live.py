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
from typing import Any, Dict, List, Optional
import numpy as np
import pandas as pd
import config
from binance_client import binance_client
from tracker import portfolio
from smart_money_engine import compute_features, side_flags, sl_pct_for
from gemini_gate import gemini_gate

BAR = 900
LOG_FIELDS = ["ts", "symbol", "side", "score", "atr_pct", "rsi", "adx", "rvol", "alpha4", "btc_tr", "close", "entry", "sl_pct",
              "tp1", "taker_delta4", "funding", "open_interest", "opened", "skip_reason",
              "clv", "range_atr", "brk_atr", "squeeze", "base_atr", "ai_p", "ai_why"]


EXIT_LOG_FIELDS = ["ts", "symbol", "side", "age_min", "r_now", "mfe_r", "mae_r", "stop_r", "safe", "ai_p", "ai_action", "ai_why", "closed"]

_SHORT = {"n": 0}   # сколько монет пропущено за проход из-за короткой истории (молодые листинги)


def _to_arr(raw: List[Any]) -> np.ndarray:
    """Свечи биржи -> компактный float64-массив [open_ms, o, h, l, c, vol, quote_vol, taker_buy_quote]. Экономит память кэша в ~10 раз."""
    out = []
    for c in raw or []:
        try:
            tbq = float(c[10]) if len(c) > 10 else np.nan
            out.append((float(int(c[0])), float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]), float(c[7]), tbq))
        except (ValueError, IndexError, TypeError):
            continue
    return np.array(out, dtype=np.float64).reshape(-1, 8)


def _merge(old: np.ndarray, new: np.ndarray) -> np.ndarray:
    """Объединяет массивы свечей по времени открытия; при совпадении побеждает новая запись."""
    a = np.vstack([old, new])
    a = a[np.argsort(a[:, 0], kind="stable")]
    keep = np.r_[a[1:, 0] != a[:-1, 0], True]
    return a[keep]


def _df_from_arr(a: np.ndarray) -> Optional[pd.DataFrame]:
    if a is None or len(a) == 0:
        return None
    # Время закрытия считаем сами: у Bybit/других зеркал c[6] = время ОТКРЫТИЯ, и формирующаяся свеча считалась закрытой.
    closed = a[(a[:, 0] + BAR * 1000 - 1) < time.time() * 1000]
    if len(closed) < 900:
        _SHORT["n"] += 1
        return None
    return pd.DataFrame({"time_s": (closed[:, 0] // 1000).astype(np.int64), "open": closed[:, 1], "high": closed[:, 2], "low": closed[:, 3],
                         "close": closed[:, 4], "volume": closed[:, 5], "quote_vol": closed[:, 6], "tbq": closed[:, 7]})


def _df_from_klines(raw: List[Any]) -> Optional[pd.DataFrame]:
    return _df_from_arr(_to_arr(raw))


class SmartMoneyLive:
    def __init__(self):
        self.is_running = False
        self.last_bar = 0
        self.last_signal_bar: Dict[str, int] = {}
        self.paused_dd = False
        self.stats = {"scans": 0, "signals": 0, "opened": 0, "errors": 0}
        self._sem = asyncio.Semaphore(6)
        self._last_exit_review = 0.0           # время последнего пересмотра позиций ИИ (таймер GEMINI_EXIT_INTERVAL_MIN)
        self._kcache: Dict[str, Any] = {}      # sym -> (зеркало, {open_ms: свеча}) — инкрементальная подгрузка баров

    # ------------------------------------------------------------ данные
    # Параметр "верхняя граница времени" для постраничной подгрузки истории на зеркалах с потолком 200-300 свечей
    _PAGE_PARAM = {"bitget": ("endTime", -1), "okx": ("after", 0), "bybit": ("end", -1)}
    KEEP_BARS = 1100

    async def _full_history(self, sym: str, mirror: str) -> Optional[np.ndarray]:
        """Полная история 15m (>= 950 баров). Если зеркало отдаёт максимум 200-300 за запрос — докачиваем страницами."""
        raw = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": "15m", "limit": 1000})
        if not raw:
            return None
        arr = _to_arr(raw)
        if len(arr) < 950 and binance_client.active_mirror_name == mirror and mirror in self._PAGE_PARAM:
            pname, shift = self._PAGE_PARAM[mirror]
            for _ in range(8):                              # до 8 доп. страниц
                if len(arr) >= 950:
                    break
                page = await binance_client._request_with_fallback(
                    "klines", params={"symbol": sym, "interval": "15m", "limit": 1000, pname: int(arr[:, 0].min()) + shift})
                if not page or binance_client.active_mirror_name != mirror:
                    break
                before = len(arr)
                arr = _merge(arr, _to_arr(page))
                if len(arr) == before:                      # история закончилась (молодая монета)
                    break
        return arr

    async def _klines(self, sym: str) -> Optional[pd.DataFrame]:
        """15m свечи. Первый проход качает полную историю, дальше докачиваем только свежие бары (кэш в компактных массивах)."""
        async with self._sem:
            try:
                mirror = binance_client.active_mirror_name
                arr: Optional[np.ndarray] = None
                cached = self._kcache.get(sym)
                if cached and cached[0] == mirror and len(cached[1]):
                    last_open = int(cached[1][-1, 0])
                    need = int((time.time() * 1000 - last_open) // (BAR * 1000)) + 2
                    if need <= 150:
                        page = await binance_client._request_with_fallback("klines", params={"symbol": sym, "interval": "15m", "limit": max(need, 5)})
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
    def evaluate(f: pd.DataFrame, btc_tr: float, rej: Optional[Dict[str, int]] = None) -> List[Dict[str, Any]]:
        """Сигналы на ПОСЛЕДНЕЙ закрытой свече. Базовая логика как в sm_backtest.gen_signals + фильтр качества пробоя (SM_BREAKOUT_STRICT).
        rej — счётчик причин отказа (для лога скана)."""
        out = []
        def _rej(k):
            if rej is not None:
                rej[k] = rej.get(k, 0) + 1
        i = len(f) - 1
        if f["warm"].values[i] != 1:
            return out
        if f["qv24"].values[i] < config.SM_MIN_QV24:
            return out
        atr = f["atr_pct"].values[i]
        if not (config.SM_MIN_ATR <= atr <= config.SM_MAX_ATR):
            _rej("atr")
            return out
        if abs(f["ext21"].values[i]) > 0.05:
            _rej("ext21")
            return out
        for side in (1, -1):
            if side > 0 and not btc_tr > config.SM_REGIME_DEAD:
                continue
            if side < 0 and not btc_tr < -config.SM_REGIME_DEAD:
                continue
            bos, score, parts = side_flags(f, side, 20)
            if not bos[i]:
                continue
            if score[i] < config.SM_MIN_SCORE:
                _rej("score")
                continue
            if config.SM_BREAKOUT_STRICT:
                why = SmartMoneyLive.breakout_quality(f, i, side)
                if why:
                    _rej(why)
                    continue
            _rej("PASS")
            out.append(dict(side=side, score=int(score[i]), atr=float(atr)))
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

    def _heavy(self, work, btc, btc_tr, rej=None):
        """Тяжёлая часть (pandas): признаки и оценка сигнала. Запускается в отдельном потоке, чтобы не блокировать heartbeat/ExitManager."""
        cands = []
        for s, df in work:
            try:
                f = compute_features(df[["time_s", "open", "high", "low", "close", "volume", "quote_vol"]], btc)
                for sg in self.evaluate(f, btc_tr, rej):
                    qv = df["quote_vol"].values; tb = df["tbq"].values
                    with np.errstate(all="ignore"):
                        dl = float(np.nanmean((2 * tb[-4:] - qv[-4:]) / np.where(qv[-4:] == 0, np.nan, qv[-4:]))) if not np.isnan(tb[-4:]).all() else float("nan")
                    cands.append(dict(sym=s, f=f, close=float(df["close"].values[-1]), taker_delta4=dl, **sg))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] {s}: {type(e).__name__}: {e}", flush=True)
        return cands

    # ------------------------------------------------------------ один проход по закрытию 15m бара
    async def scan_once(self):
        self.stats["scans"] += 1
        if not config.in_trade_window():
            print("🕗 [SM] вне окна 08:00-24:00 (новые входы не открываем)", flush=True)
            return
        summary = portfolio.get_portfolio_summary()
        eq = summary["equity"]
        peak = max(getattr(portfolio, "peak_equity", eq), eq)
        self.paused_dd = peak > 0 and (peak - eq) / peak >= config.SM_MAX_DD_STOP
        if self.paused_dd:
            print(f"🛑 [SM] пауза входов: просадка {(peak-eq)/peak*100:.1f}% >= {config.SM_MAX_DD_STOP*100:.0f}%", flush=True)
            return

        btc = await self._klines("BTCUSDT")
        if btc is None:
            print("⚠️ [SM] нет свечей BTC — пропуск прохода", flush=True)
            return
        bc = pd.Series(btc["close"].values)
        btc_tr = float(bc.ewm(span=96, adjust=False).mean().values[-1] / bc.ewm(span=480, adjust=False).mean().values[-1] - 1)
        # Весь список фьючерсов биржи (как в TG-канале: и мелочь, и токенизированные акции). Топ-N по обороту идут первыми.
        allow_tf = config.SM_ALLOW_TRADFI
        tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=max(600, config.SM_UNIVERSE * 2), allow_tradfi=allow_tf)
        bad = config.SM_HARD_EXCLUDED if allow_tf else config.EXCLUDED_TICKERS
        ok = [t for t in tickers if t["symbol"].endswith("USDT") and t["symbol"] not in bad
              and (allow_tf or t["symbol"][:-4] not in config.STOCK_TICKER_ROOTS) and t["symbol"] != "BTCUSDT"
              and not t.get("is_new_listing")]          # у новых листингов нет 850+ баров истории — SM их всё равно отбросит
        top = sorted(ok, key=lambda t: float(t.get("volume_24h", 0) or 0), reverse=True)[:config.SM_TOP_N]
        top_set = {t["symbol"] for t in top}
        rest = [t for t in ok if t["symbol"] not in top_set]
        syms = [t["symbol"] for t in top] + [t["symbol"] for t in rest[:max(0, config.SM_UNIVERSE - len(top))]]
        _SHORT["n"] = 0
        dfs = await asyncio.gather(*[self._klines(s) for s in syms])

        # Дешёвый предфильтр (numpy): тяжёлые признаки считаем только для монет с BOS(20) на последней свече в разрешённую сторону
        # и оборотом >= порога. Раньше признаки считались для ВСЕХ монет подряд и на слабом CPU Render блокировали цикл на минуты.
        bar_t = int(btc["time_s"].values[-1])
        long_ok, short_ok = btc_tr > config.SM_REGIME_DEAD, btc_tr < -config.SM_REGIME_DEAD
        work, stale = [], 0
        for s, df in zip(syms, dfs):
            if df is None:
                continue
            if int(df["time_s"].values[-1]) != bar_t:
                stale += 1
                continue
            c = df["close"].values; h = df["high"].values; l = df["low"].values
            if float(df["quote_vol"].values[-96:].sum()) < config.SM_MIN_QV24:
                continue
            if (long_ok and c[-1] > h[-21:-1].max()) or (short_ok and c[-1] < l[-21:-1].min()):
                work.append((s, df))
        rej: Dict[str, int] = {}
        cands = await asyncio.to_thread(self._heavy, work, btc, btc_tr, rej)
        print(f"🔎 [SM] отказы по фильтрам (BOS был на {len(work)} монетах): " + (", ".join(f"{k}={v}" for k, v in sorted(rej.items(), key=lambda kv: -kv[1])) or "нет"), flush=True)
        try:
            import resource
            rss = f" | память процесса ~{resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} МБ (лимит Render free 512)"
        except Exception:
            rss = ""
        print(f"📥 [SM] данные: {len(syms)} монет, коротких историй (молодые листинги) {_SHORT['n']}, не на текущем баре {stale}, "
              f"пробой BOS на последней свече {len(work)}{rss}", flush=True)

        # Чтобы в HEARTBEAT/дашборде не было "Радар: 0 пар" (эти счётчики раньше обновлял только отключённый старый сканер)
        portfolio.last_universe_count = len(syms)
        portfolio.funnel_stats["universe"] = portfolio.funnel_stats.get("universe", 0) + 1
        cands.sort(key=lambda c: (c["score"], c["atr"]), reverse=True)
        print(f"🧭 [SM] BTC режим {btc_tr*100:+.2f}% ({'LONG' if btc_tr>0 else 'SHORT'}), монет {len(syms)} (топ по обороту {len(top)}), кандидатов {len(cands)}", flush=True)
        await self._ai_review(cands, btc_tr)
        for c in cands:
            await self._try_open(c, btc_tr)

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
        row = dict(ts=time.strftime("%Y-%m-%d %H:%M:%S"), symbol=sym, side=side, score=c["score"], atr_pct=round(c["atr"], 5),
                   rsi=round(float(f["rsi"].values[i]), 1), adx=round(float(f["adx"].values[i]), 1), rvol=round(float(f["rvol"].values[i]), 2),
                   alpha4=round(float(f["alpha4"].values[i]), 5), btc_tr=round(btc_tr, 5), close=c["close"], taker_delta4=round(c["taker_delta4"], 4),
                   clv=round(float(f["clv"].values[i]), 3), range_atr=round(float(f["range_atr"].values[i]), 2),
                   brk_atr=round(float(f["brk_up_atr"].values[i] if side_i > 0 else f["brk_dn_atr"].values[i]), 2),
                   squeeze=round(float(f["squeeze"].values[i]), 3), base_atr=round(float(f["base_atr"].values[i]), 2))
        row.update(await self._extra(sym))
        if c.get("ai_p") is not None:
            row.update(ai_p=round(c["ai_p"], 2), ai_why=c.get("ai_why", ""))
        skip = None
        bar = int(f["time_s"].values[i])
        if sym in portfolio.open_positions:
            skip = "уже открыта"
        elif bar - self.last_signal_bar.get(sym, 0) < 4 * BAR:
            skip = "кулдаун 1ч"
        elif len(portfolio.open_positions) >= config.SM_MAX_SLOTS:
            skip = "слоты заняты"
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
            # Как в TG: TP1 = 1R (по нему закрываем всю позицию), TP2 = 1.6R, TP3 = 2.6R (показываются, но не исполняются), стоп = 1R
            tp1 = config.round_price(price * (1 + sgn * sl_pct * r1))
            tp2 = config.round_price(price * (1 + sgn * sl_pct * 1.6))
            tp3 = config.round_price(price * (1 + sgn * sl_pct * 2.6))
            ref_eq = max(10.0, portfolio.cash + sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in portfolio.open_positions.values()))
            # Как в TG: фиксированный нотионал (SM_NOTIONAL_PCT депо), маржа = нотионал / плечо. Плечо НЕ меняет доллары риска: риск на стоп = нотионал * sl_pct.
            # SM_NOTIONAL_USDT > 0 -> фиксированная сумма позиции (в TG: "заходим на $100"), иначе % депозита.
            notional = config.SM_NOTIONAL_USDT if config.SM_NOTIONAL_USDT > 0 else ref_eq * config.SM_NOTIONAL_PCT
            if config.SM_NOTIONAL_USDT > 0 and config.SM_REINVEST:
                # Реинвест: $100 = размер при стартовом депозите, дальше растёт/падает вместе с реализованным балансом (кэш + маржа в позициях).
                notional *= ref_eq / max(config.INITIAL_BALANCE, 1.0)
            notional = min(notional, ref_eq * config.SM_MAX_NOTIONAL_PCT)   # жёсткий потолок размера позиции
            margin = round(min(notional / max(config.SM_LEVERAGE, 1), portfolio.cash * 0.5), 4)
            if margin < config.SM_MIN_MARGIN_USDT:
                skip = "маржа слишком мала"
            else:
                safe_r = round(config.SM_SAFE_FRAC * r1, 4) if config.SM_SAFE_FRAC > 0 else 99.0   # "Сейф при 50% пути к TP1"
                plan = {"profile": "SMART_MONEY_TG_SM15", "tp1_r": r1, "tp1_share": 1.0, "tp1_lock_r": 0.0,
                        "tp2_r": 1.6, "tp2_share": 0.0, "tp2_lock_r": 0.0, "tp3_r": 2.6, "tp3_share": 0.0, "tp3_lock_r": 0.0,
                        "trail_r": 2.6, "early_be_r": safe_r,
                        "stag_min": config.SM_STAG_MINUTES, "stag_mfe_r": config.SM_STAG_MFE_R}
                ok = portfolio.open_position(
                    symbol=sym, side=side, entry_price=price, size_usdt=margin, wick_sl=sl, tp1=tp1, tp2=tp2, tp3=tp3,
                    groq_reason=f"SM15 score {c['score']}/7 | BTC {btc_tr*100:+.2f}% | ATR {c['atr']*100:.2f}%"
                                + (f" | ИИ p={c['ai_p']:.2f}: {c.get('ai_why', '')}" if c.get("ai_p") is not None else ""),
                    leverage=config.SM_LEVERAGE, atr_pct=c["atr"],
                    risk_usd=round(margin * config.SM_LEVERAGE * sl_pct, 3), exit_plan=plan)
                if ok:
                    self.last_signal_bar[sym] = bar
                    self.stats["opened"] += 1
                    row.update(entry=price, sl_pct=round(sl_pct, 5), tp1=tp1)
                    print(f"🟢 [SM OPEN] {side} {sym} score {c['score']}/7 @ {config.round_price(price)} | маржа ${margin:.2f} x{config.SM_LEVERAGE} | "
                          f"SL {sl} ({sl_pct*100:.2f}%) | TP1 {tp1} ({r1}R)", flush=True)
                else:
                    skip = "tracker отклонил"
        row.update(opened=int(skip is None), skip_reason=skip or "")
        self._log(row)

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
        return dict(sym=sym, id=pos.get("id"), side=sg, age_min=elapsed / 60.0, ttl_left_h=max(0.0, config.TTL_HOURS - elapsed / 3600.0),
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
        size_txt = f"${config.SM_NOTIONAL_USDT:.0f} на сделку{' + реинвест (растёт с балансом)' if config.SM_REINVEST else ' (фикс.)'}, маржа ~${config.SM_NOTIONAL_USDT / max(config.SM_LEVERAGE, 1):.2f}" if config.SM_NOTIONAL_USDT > 0 else f"{config.SM_NOTIONAL_PCT*100:.0f}% депо"
        print(f"🧠 [SM] Smart Money 15m запущен | позиция {size_txt}, плечо x{config.SM_LEVERAGE} | слотов {config.SM_MAX_SLOTS} | ИИ-выход {('каждые ' + str(config.GEMINI_EXIT_INTERVAL_MIN) + ' мин') if config.GEMINI_EXIT_ENABLED and gemini_gate.enabled else 'выкл'} | строгий пробой {config.SM_BREAKOUT_STRICT} | "
              f"{'PAPER' if config.PAPER_TRADING else 'LIVE!'}", flush=True)
        while self.is_running:
            try:
                now = time.time()
                cur_bar = int(now // BAR) * BAR
                nxt = cur_bar + BAR + 6                      # через 6 с после закрытия 15m свечи
                if self.last_bar != cur_bar and now >= cur_bar + 6:
                    self.last_bar = cur_bar
                    await self.scan_once()
                await self.maybe_review_exits()        # 24/7 по своему таймеру (раз в 40 мин), независимо от окна входов 08-24
                await asyncio.sleep(max(2.0, min(30.0, nxt - time.time())))
            except Exception as e:
                self.stats["errors"] += 1
                print(f"⚠️ [SM] ошибка цикла: {type(e).__name__}: {e}", flush=True)
                await asyncio.sleep(10)


sm_live = SmartMoneyLive()
