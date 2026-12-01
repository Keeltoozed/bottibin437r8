"""
Gemini-фильтр для сигналов SM15. ОДИН запрос на закрытие 15m свечи для ВСЕХ кандидатов сразу (батч), а не по запросу на монету.
ИИ оценивает вероятность p, что цена дойдёт до TP1 (1R) раньше стопа. Решает бот: p >= GEMINI_MIN_PROB -> вход.
Токены (оценка по длине текста): системный промпт ~500 ток., ~95 ток. на кандидата на входе, ~25 на выходе, мышление минимальное (GEMINI_THINKING=low). 15 кандидатов = ~1.9k in.
Если ключа нет / сеть упала / лимит вызовов исчерпан -> по умолчанию вход по правилам (GEMINI_FAIL_OPEN=true), бот не встаёт.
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


class GeminiGate:
    def __init__(self):
        self.models: List[str] = [m.strip() for m in ([config.GEMINI_MODEL] + config.GEMINI_FALLBACK_MODELS.split(",")) if m.strip()]
        self.model_idx = 0
        self._day = ""
        self.calls_today = 0
        self.tokens_today = {"in": 0, "out": 0}
        self.last_error = ""

    @property
    def enabled(self) -> bool:
        return bool(config.GEMINI_API_KEY) and config.GEMINI_GATE_ENABLED

    def _budget_ok(self) -> bool:
        day = time.strftime("%Y-%m-%d")
        if day != self._day:
            self._day, self.calls_today, self.tokens_today = day, 0, {"in": 0, "out": 0}
        return self.calls_today < config.GEMINI_DAILY_CALL_CAP

    @staticmethod
    def _parse(text: str, n: int) -> Optional[Dict[int, Dict[str, Any]]]:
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
        if not isinstance(items, list):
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

    async def review(self, cands: List[Dict[str, Any]], btc_tr: float) -> Optional[Dict[int, Dict[str, Any]]]:
        """Возвращает {индекс кандидата: {"p": вероятность, "w": причина}} или None, если ИИ недоступен (тогда решает fail-open/closed)."""
        if not cands:
            return {}
        if not self.enabled:
            return None
        if not self._budget_ok():
            self.last_error = f"дневной лимит вызовов {config.GEMINI_DAILY_CALL_CAP}"
            return None
        payload = json.dumps([build_candidate(i, c, btc_tr) for i, c in enumerate(cands)], ensure_ascii=False, separators=(",", ":"))
        gen = {"temperature": 0.2, "maxOutputTokens": 600 + 50 * len(cands), "responseMimeType": "application/json"}
        if config.GEMINI_THINKING:
            gen["thinkingConfig"] = {"thinkingLevel": config.GEMINI_THINKING}
        body = {"systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": [{"role": "user", "parts": [{"text": payload}]}], "generationConfig": gen}
        self.calls_today += 1
        tried_no_think = False
        attempts = 0
        while attempts < 6 and self.model_idx < len(self.models):
            attempts += 1
            model = self.models[self.model_idx]
            try:
                res = await self._post(model, body)
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                return None
            st, data = res["status"], res["data"]
            if st == 200:
                parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                um = data.get("usageMetadata") or {}
                tin, tout = int(um.get("promptTokenCount", 0)), int(um.get("candidatesTokenCount", 0)) + int(um.get("thoughtsTokenCount", 0))
                self.tokens_today["in"] += tin
                self.tokens_today["out"] += tout
                print(f"🤖 [Gemini] {model}: {len(cands)} канд., токены in {tin} / out {tout} | за сутки: вызовов {self.calls_today}, "
                      f"in {self.tokens_today['in']} / out {self.tokens_today['out']}", flush=True)
                parsed = self._parse(text, len(cands))
                if parsed is None:
                    self.last_error = "ответ не разобран"
                return parsed
            msg = json.dumps(data, ensure_ascii=False)[:300] if data else ""
            self.last_error = f"HTTP {st} {msg}"
            if st == 400 and "thinking" in msg.lower() and not tried_no_think:
                gen.pop("thinkingConfig", None)          # у этой модели другое имя параметра мышления -> без него
                tried_no_think = True
                continue
            if st in (404,) or (st == 400 and "model" in msg.lower()):
                print(f"⚠️ [Gemini] модель {model} недоступна ({st}) -> пробую следующую", flush=True)
                self.model_idx += 1
                continue
            if st in (429, 500, 502, 503, 504) and attempts < 3:
                await asyncio.sleep(3.0)
                continue
            print(f"⚠️ [Gemini] {self.last_error}", flush=True)
            return None
        return None


gemini_gate = GeminiGate()
