"""
Gemini-фильтр для сигналов SM15. ОДИН запрос на закрытие 15m свечи для ВСЕХ кандидатов сразу (батч), а не по запросу на монету.
ИИ оценивает вероятность p, что цена дойдёт до TP1 (1R) раньше стопа. Решает бот: p >= GEMINI_MIN_PROB -> вход.
Токены (оценка по длине текста): системный промпт ~500 ток., ~95 ток. на кандидата на входе, ~25 на выходе, мышление минимальное (GEMINI_THINKING=low). 15 кандидатов = ~1.9k in.
Если ключа нет / сеть упала / лимит вызовов исчерпан -> по умолчанию вход по правилам (GEMINI_FAIL_OPEN=true), бот не встаёт.
ВЫХОД: review_exits() — один батч-запрос раз в GEMINI_EXIT_INTERVAL_MIN минут (40) по ВСЕМ открытым позициям: ИИ оценивает p (TP1 раньше стопа) и говорит HOLD/CLOSE.
ИИ может только закрыть раньше; если он недоступен — позиция живёт по обычным правилам (стоп/TP1/сейф/TTL).
ВАЖНО: p от LLM по числам индикаторов — не доказанный предсказатель. Поэтому p пишется в sm_signals_log.csv для ВСЕХ кандидатов
(и принятых, и отклонённых) — через 1-2 недели можно честно сравнить, лучше ли отобранные ИИ сделки отклонённых.
"""
from __future__ import annotations
import asyncio, json, re, time
from typing import Any, Dict, List, Optional

import aiohttp
import config

SYSTEM_PROMPT = """You are a probability filter for a 15-minute crypto-futures breakout bot (Binance perpetuals).
Every candidate already passed a mechanical breakout rule (close above the prior 20-bar high for L, below the prior 20-bar low for S).
Trade plan is fixed: market entry at the next price, stop at sl% away, ONE take-profit at the same distance (1R), forced close after 24h.
TASK: for each candidate estimate p = probability that TP1 is hit BEFORE the stop, using ONLY the numbers given. No news, no guessing about the project.
CALIBRATION: with symmetric stop/TP and fees, break-even is about p=0.52. Use p>=0.60 only with several clear positives; p<=0.40 for clear traps. Most candidates should land in 0.40-0.60.
All signed fields are already oriented to the trade: positive = in the trade direction (shorts are flipped).
Fields: sc score/7; sl stop%; atr 15m ATR%; rsi; adx; rvol signal-bar volume vs 20-bar avg; clv close location in bar (1=at the extreme in trade direction);
rng bar range in ATR; brk close beyond the level in ATR; sq pre-break compression (TR6/TR48, <1 = squeeze); base 20-bar base width in ATR;
ext close distance from EMA21 %; htf distance from 1h EMA200 %; r4,r16,r96 returns over 1h,4h,24h %; a4 1h return minus BTC %; pos position in 24h range (1=at the extreme in trade direction);
btc BTC trend % (EMA96/EMA480, trade-direction oriented); c last 12 closes in % relative to the latest close (oldest first).
PLUS: breakout out of a squeeze, strong close, volume expansion, room left in the 24h range, BTC aligned, positive alpha.
MINUS: exhaustion (large r96/r16 and large ext, RSI>75 after a run), pos near 1 with a thin breakout, wide noisy base, weak volume, wick-like bar, BTC against.
Return ONLY JSON, no markdown: {"r":[{"i":0,"p":0.52,"w":"<=8 words in Russian"}]} - one item per candidate, same i."""


def _r(x: Any, n: int = 2) -> Any:
    try:
        v = float(x)
        if v != v:  # NaN
            return None
        return round(v, n)
    except Exception:
        return None


def build_candidate(i: int, c: Dict[str, Any], btc_tr: float) -> Dict[str, Any]:
    """Компактная запись кандидата. Все знаковые признаки ориентированы по направлению сделки (для SHORT знак меняется)."""
    f = c["f"]
    k = len(f) - 1
    sg = 1.0 if c["side"] > 0 else -1.0
    v = lambda name: float(f[name].values[k])
    close = f["close"].values.astype(float)
    hi, lo = f["high"].values.astype(float), f["low"].values.astype(float)
    h96, l96 = hi[-96:].max(), lo[-96:].min()
    pos = (close[-1] - l96) / (h96 - l96) if h96 > l96 else 0.5
    pos = pos if sg > 0 else 1.0 - pos
    shape = [round(sg * (x / close[-1] - 1.0) * 100.0, 1) for x in close[-12:]]
    brk = v("brk_up_atr") if sg > 0 else v("brk_dn_atr")
    clv = v("clv") if sg > 0 else 1.0 - v("clv")
    return {
        "i": i, "s": c["sym"].replace("USDT", ""), "d": "L" if sg > 0 else "S", "sc": c["score"],
        "sl": _r(c.get("sl_pct", 0) * 100, 1), "atr": _r(c["atr"] * 100, 2), "rsi": _r(v("rsi"), 0), "adx": _r(v("adx"), 0),
        "rvol": _r(v("rvol"), 1), "clv": _r(clv, 2), "rng": _r(v("range_atr"), 1), "brk": _r(brk, 2),
        "sq": _r(v("squeeze"), 2), "base": _r(v("base_atr"), 1), "ext": _r(sg * v("ext21") * 100, 1),
        "htf": _r(sg * v("htf_dist") * 100, 1), "r4": _r(sg * v("ret4") * 100, 1), "r16": _r(sg * v("ret16") * 100, 1),
        "r96": _r(sg * v("ret96") * 100, 1), "a4": _r(sg * v("alpha4") * 100, 1), "pos": _r(pos, 2),
        "btc": _r(sg * btc_tr * 100, 2), "c": shape,
    }


EXIT_SYSTEM_PROMPT = """You are an exit manager for a 15-minute crypto-futures breakout bot (Binance perpetuals).
Each item is an OPEN position that was entered after a mechanical breakout. The plan is fixed: ONE take-profit at TP1 (+1R from entry), hard stop at the stop level, forced close after 24h.
"Safe" rule: once price covered 50% of the way to TP1 the stop is moved to break-even (+fees); safe=1 means the stop is already there, so the downside is about 0 and the position costs nothing to keep.
TASK: for each position estimate p = probability that TP1 is hit BEFORE the current stop, starting NOW, using ONLY the numbers given (no news). Then decide a = "H" (hold) or "C" (close now at market).
Close ("C") ONLY when the breakout has clearly failed or momentum is clearly exhausted, so that waiting has negative expectancy: for example price back inside the base with a weak/negative bar, volume dying, BTC turning against the trade, long time open with no progress and trend indicators fading. Normal pullbacks to the entry or the broken level are EXPECTED and are NOT a reason to close. Do not close just because r is slightly negative. If safe=1 prefer "H" unless the reversal is obvious. If TP1 is close (tp small) and the last bars still push toward it, hold.
All signed fields are oriented to the trade: positive = in the trade direction (shorts are flipped), so r>0 is profit.
Fields: age minutes open; ttl hours left until forced close; r current result in R (R = the original stop distance; -1 = original stop); mfe best result so far in R; mae worst result so far in R (negative); tp R still needed to reach TP1; stop result in R at the current stop (-1 = original stop, ~0 = break-even);
safe 1 if the stop is at break-even; atr 15m ATR%; rsi (oriented: 100-rsi for shorts); adx; di (+DI minus -DI, oriented; positive = trend direction dominates); rvol last closed bar volume vs 20-bar avg;
clv close location in last bar (1 = at the extreme in trade direction); ext close distance from EMA21 %; r1 last bar return %; r4 1h return %; btc BTC trend % (oriented); c last 12 closes in % relative to the latest close (oriented, oldest first).
CALIBRATION: with TP1 = 1R and the stop at -1R, a fresh position has p about 0.50. Use p<=0.30 only for clear failure. Most positions should be p 0.35-0.60 and "H".
Return ONLY JSON, no markdown: {"r":[{"i":0,"p":0.45,"a":"H","w":"<=8 words in Russian"}]} - one item per position, same i."""


def build_position(i: int, s: Dict[str, Any], f, btc_tr: float) -> Dict[str, Any]:
    """Компактная запись открытой позиции + текущие признаки рынка. Знаковые признаки ориентированы по направлению сделки."""
    k = len(f) - 1
    sg = 1.0 if s["side"] > 0 else -1.0
    v = lambda name: float(f[name].values[k])
    close = f["close"].values.astype(float)
    shape = [round(sg * (x / close[-1] - 1.0) * 100.0, 1) for x in close[-12:]]
    clv = v("clv") if sg > 0 else 1.0 - v("clv")
    rsi = v("rsi") if sg > 0 else 100.0 - v("rsi")
    return {
        "i": i, "s": s["sym"].replace("USDT", ""), "d": "L" if sg > 0 else "S",
        "age": int(s["age_min"]), "ttl": _r(s["ttl_left_h"], 1),
        "r": _r(s["r"]), "mfe": _r(s["mfe"]), "mae": _r(s["mae"]), "tp": _r(s["tp_left"]), "stop": _r(s["stop_r"]), "safe": int(bool(s["safe"])),
        "atr": _r(v("atr_pct") * 100, 2), "rsi": _r(rsi, 0), "adx": _r(v("adx"), 0), "di": _r(sg * (v("pdi") - v("mdi")), 0),
        "rvol": _r(v("rvol"), 1), "clv": _r(clv, 2), "ext": _r(sg * v("ext21") * 100, 1),
        "r1": _r(sg * v("ret1") * 100, 2), "r4": _r(sg * v("ret4") * 100, 1),
        "btc": _r(sg * btc_tr * 100, 2), "c": shape,
    }


class GeminiGate:
    def __init__(self):
        self.models: List[str] = [m.strip() for m in ([config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS.split(",")) if m.strip()]
        self.model_idx = 0
        self._day = ""
        self.calls_today = 0
        self.exit_calls_today = 0
        self.tokens_today = {"in": 0, "out": 0}
        self.last_error = ""
        self._exhausted_at = 0.0

    @property
    def enabled(self) -> bool:
        return bool(config.GEMINI_API_KEY) and config.GEMINI_GATE_ENABLED

    def _budget_ok(self, kind: str = "entry") -> bool:
        day = time.strftime("%Y-%m-%d")
        if day != self._day:
            self._day, self.calls_today, self.exit_calls_today, self.tokens_today = day, 0, 0, {"in": 0, "out": 0}
        if kind == "exit":
            return self.exit_calls_today < config.GEMINI_EXIT_DAILY_CALL_CAP
        return self.calls_today < config.GEMINI_DAILY_CALL_CAP

    @staticmethod
    def _load_items(text: str) -> Optional[List[Any]]:
        """Достаёт список элементов {"r":[...]} из ответа модели (с запасом на ```json и мусор вокруг)."""
        if not text:
            return None
        t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.MULTILINE)
        obj = None
        try:
            obj = json.loads(t)
        except Exception:
            m = re.search(r"\{.*\}|\[.*\]", t, flags=re.DOTALL)
            if m:
                try:
                    obj = json.loads(m.group(0))
                except Exception:
                    obj = None
        if obj is None:
            return None
        items = obj.get("r") if isinstance(obj, dict) else obj
        return items if isinstance(items, list) else None

    @staticmethod
    def _parse_exit(text: str, n: int) -> Optional[Dict[int, Dict[str, Any]]]:
        items = GeminiGate._load_items(text)
        if items is None:
            return None
        out: Dict[int, Dict[str, Any]] = {}
        for it in items:
            try:
                idx, p = int(it["i"]), float(it["p"])
                a = str(it.get("a", "H")).strip().upper()[:1]
                if 0 <= idx < n and 0.0 <= p <= 1.0 and a in ("H", "C"):
                    out[idx] = {"p": p, "a": a, "w": str(it.get("w", ""))[:60]}
            except Exception:
                continue
        return out or None

    @staticmethod
    def _parse(text: str, n: int) -> Optional[Dict[int, Dict[str, Any]]]:
        items = GeminiGate._load_items(text)
        if items is None:
            return None
        out: Dict[int, Dict[str, Any]] = {}
        for it in items:
            try:
                idx, p = int(it["i"]), float(it["p"])
                if 0 <= idx < n and 0.0 <= p <= 1.0:
                    out[idx] = {"p": p, "w": str(it.get("w", ""))[:60]}
            except Exception:
                continue
        return out or None

    async def _post(self, model: str, body: Dict[str, Any]) -> Dict[str, Any]:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": config.GEMINI_API_KEY, "Content-Type": "application/json"}
        timeout = aiohttp.ClientTimeout(total=config.GEMINI_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as s:
            async with s.post(url, headers=headers, json=body) as r:
                try:
                    data = await r.json(content_type=None)
                except Exception:
                    data = {}
                return {"status": r.status, "data": data}

    async def _ask(self, system_prompt: str, payload: str, n: int, parser, kind: str) -> Optional[Dict[int, Dict[str, Any]]]:
        """Один батч-запрос к Gemini с перебором моделей. kind: "entry" (фильтр входа) или "exit" (разбор открытых позиций) — у каждого свой дневной лимит."""
        if not self.enabled:
            return None
        if not self._budget_ok(kind):
            cap = config.GEMINI_EXIT_DAILY_CALL_CAP if kind == "exit" else config.GEMINI_DAILY_CALL_CAP
            self.last_error = f"дневной лимит вызовов {cap} ({kind})"
            return None
        # Раньше после 404 на всех моделях ИИ оставался \"недоступен\" до перезапуска бота. Теперь через 30 минут пробуем список заново.
        if self.model_idx >= len(self.models):
            if not self._exhausted_at:
                self._exhausted_at = time.time()
            if time.time() - self._exhausted_at < 1800:
                self.last_error = "все модели Gemini из списка вернули ошибку (повтор через 30 мин)"
                return None
            self.model_idx, self._exhausted_at = 0, 0.0
        gen = {"temperature": 0.2, "maxOutputTokens": 600 + 50 * n, "responseMimeType": "application/json"}
        if config.GEMINI_THINKING:
            gen["thinkingConfig"] = {"thinkingLevel": config.GEMINI_THINKING}
        body = {"systemInstruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": payload}]}], "generationConfig": gen}
        if kind == "exit":
            self.exit_calls_today += 1
        else:
            self.calls_today += 1
        tried_no_think = False
        attempts = 0
        t0 = time.time()
        budget = float(getattr(config, "GEMINI_RETRY_BUDGET_SEC", 45.0))   # общий потолок на все повторы одного запроса
        rot = 0            # сколько раз за этот запрос уже переключались на другую модель из-за перегрузки (503/429/5xx/таймаут)
        backoff = 2.0
        while attempts < 8 and self.model_idx < len(self.models) and (time.time() - t0) < budget:
            attempts += 1
            cands = self.models[self.model_idx:]
            model = cands[rot % len(cands)]
            transient = False
            try:
                res = await self._post(model, body)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                transient = True
                st, data = 0, {}
            else:
                st, data = res["status"], res["data"]
            if not transient and st == 200:
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                um = data.get("usageMetadata") or {}
                tin, tout = int(um.get("promptTokenCount", 0)), int(um.get("candidatesTokenCount", 0)) + int(um.get("thoughtsTokenCount", 0))
                self.tokens_today["in"] += tin
                self.tokens_today["out"] += tout
                print(f"🤖 [Gemini/{kind}] {model}: {n} шт., токены in {tin} / out {tout} | за сутки: вызовов вход {self.calls_today} / выход {self.exit_calls_today}, "
                      f"in {self.tokens_today['in']} / out {self.tokens_today['out']}", flush=True)
                parsed = parser(text, n)
                if parsed is None:
                    self.last_error = "ответ не разобран"
                return parsed
            if not transient:
                msg = json.dumps(data, ensure_ascii=False)[:300] if data else ""
                self.last_error = f"HTTP {st} {msg}"
                if st == 400 and "thinking" in msg.lower() and not tried_no_think:
                    gen.pop("thinkingConfig", None)          # у этой модели другое имя параметра мышления -> без него
                    tried_no_think = True
                    continue
                if st in (404,) or (st == 400 and "model" in msg.lower()):
                    print(f"⚠️ [Gemini] модель {model} недоступна ({st}) -> пробую следующую", flush=True)
                    self.model_idx += 1                      # постоянно: такой модели нет
                    rot = 0
                    continue
                transient = st in (429, 500, 502, 503, 504)
            if transient:
                # Перегрузка (503 "high demand") — временная и обычно по конкретной модели. Раньше бот трижды долбил ОДНУ и ту же модель
                # и сдавался -> вход "по правилам" без ИИ. Теперь на каждой ошибке идём к следующей модели из списка (model_idx НЕ меняем —
                # основная модель вернётся сама), а после полного круга по моделям ждём с нарастающей паузой.
                rot += 1
                print(f"⚠️ [Gemini] {model}: {self.last_error[:120]} -> следующая модель (попытка {attempts})", flush=True)
                if rot % len(cands) == 0:
                    await asyncio.sleep(min(backoff, 8.0))
                    backoff *= 2
                continue
            print(f"⚠️ [Gemini] {self.last_error}", flush=True)
            return None
        return None

    async def review(self, cands: List[Dict[str, Any]], btc_tr: float) -> Optional[Dict[int, Dict[str, Any]]]:
        """Возвращает {индекс кандидата: {"p": вероятность, "w": причина}} или None, если ИИ недоступен (тогда решает fail-open/closed)."""
        if not cands:
            return {}
        if not self.enabled:
            return None
        payload = json.dumps([build_candidate(i, c, btc_tr) for i, c in enumerate(cands)], ensure_ascii=False, separators=(",", ":"))
        return await self._ask(SYSTEM_PROMPT, payload, len(cands), self._parse, "entry")

    async def review_exits(self, items: List[Dict[str, Any]], btc_tr: float) -> Optional[Dict[int, Dict[str, Any]]]:
        """items: [{sym, side(+1/-1), age_min, ttl_left_h, r, mfe, mae, tp_left, stop_r, safe, f(DataFrame признаков)}].
        Возвращает {индекс: {"p": p(TP1 раньше стопа), "a": "H"|"C", "w": причина}} или None, если ИИ недоступен (тогда позиции просто живут по правилам)."""
        if not items:
            return {}
        if not self.enabled:
            return None
        payload = json.dumps([build_position(i, it, it["f"], btc_tr) for i, it in enumerate(items)], ensure_ascii=False, separators=(",", ":"))
        return await self._ask(EXIT_SYSTEM_PROMPT, payload, len(items), self._parse_exit, "exit")


gemini_gate = GeminiGate()
