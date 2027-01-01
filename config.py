import os
from dotenv import load_dotenv

load_dotenv()

# ==============================================================================
# 1. GROQ AI ENGINE CONFIG (JEV ROCKET HUNTER ENGINE)
# ==============================================================================
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip().strip('"').strip("'")
GROQ_PRIMARY_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
GROQ_FALLBACK_MODEL = os.getenv("GROQ_MODEL_FALLBACK", "openai/gpt-oss-20b").strip()
GROQ_RPM_LIMIT = int(os.getenv("GROQ_RPM_LIMIT", "25"))  # Безопасный лимит Groq Free Tier (до 30 RPM)
GROQ_MIN_CONFIDENCE = float(os.getenv("GROQ_MIN_CONFIDENCE", "0.65"))  # 65% минимальная уверенность ИИ
# Входить в КАЖДЫЙ математически валидный сигнал ракеты/Smart Money (Groq пишет тезис, но НЕ блокирует ранние развороты 3/7 со дна ниже EMA200!):
ENTER_ALL_QUANT_SIGNALS = os.getenv("ENTER_ALL_QUANT_SIGNALS", "true").lower() == "true"

# Диапазоны RSI для структурных пробоев (Momentum Ignition):
# На свежем пробое многочасовой базы RSI закономерно выходит в 70-85 (это импульс, а не разворот!)
MIN_RSI_LONG = float(os.getenv("MIN_RSI_LONG", "48.0"))
MAX_RSI_LONG = float(os.getenv("MAX_RSI_LONG", "86.0"))
MIN_RSI_SHORT = float(os.getenv("MIN_RSI_SHORT", "14.0"))
MAX_RSI_SHORT = float(os.getenv("MAX_RSI_SHORT", "52.0"))

# ==============================================================================
# 2. LIVE EXCHANGE & BINANCE API CONFIG
# ==============================================================================
# Выбор биржи для реального/демо исполнения (при PAPER_TRADING=false и SM_ALLOW_LIVE=true):
# "bitget" (активна по умолчанию) | "binance" (все настройки сохранены ниже) | "off"
LIVE_EXCHANGE = os.getenv("LIVE_EXCHANGE", "bitget").strip().lower()

BINANCE_API_KEY = (os.getenv("BINANCE_API_KEY") or "").strip()
BINANCE_SECRET = (os.getenv("BINANCE_SECRET") or "").strip()
USE_TESTNET = os.getenv("USE_TESTNET", "true").lower() == "true"

# Endpoints
BINANCE_FUTURES_PUBLIC_URL = "https://fapi.binance.com"
BINANCE_TESTNET_FUTURES_URL = os.getenv("BINANCE_TESTNET_FUTURES_URL", "https://demo-fapi.binance.com").strip()
BINANCE_LIVE_BASE_URL = (os.getenv("BINANCE_LIVE_BASE_URL") or "").strip()

# ==============================================================================
# 2B. BITGET FUTURES API CONFIG (USDT-FUTURES / DEMO PAPTRADING)
# ==============================================================================
BITGET_API_KEY = (os.getenv("BITGET_API_KEY") or "").strip()
BITGET_SECRET = (os.getenv("BITGET_SECRET") or "").strip()
BITGET_PASSPHRASE = (os.getenv("BITGET_PASSPHRASE") or "").strip()
BITGET_DEMO = os.getenv("BITGET_DEMO", "false").lower() == "true"
BITGET_BASE_URL = os.getenv("BITGET_BASE_URL", "https://api.bitget.com").strip().rstrip("/")
BITGET_PRODUCT_TYPE = os.getenv("BITGET_PRODUCT_TYPE", "USDT-FUTURES").strip()

# ==============================================================================
# 3. TRADING & FIXED-RISK SIZING (STRUCTURAL ROCKET HUNTER)
# ==============================================================================
PAPER_TRADING = os.getenv("PAPER_TRADING", "true").lower() == "true"
INITIAL_BALANCE = float(os.getenv("INITIAL_BALANCE_V22", "160.0"))
PAPER_REALISTIC_EXCHANGE = os.getenv("PAPER_REALISTIC_EXCHANGE", "true").lower() == "true"
PAPER_SLIPPAGE_PCT = float(os.getenv("PAPER_SLIPPAGE_PCT", "0.0003"))
PAPER_MMR_PCT = float(os.getenv("PAPER_MMR_PCT", "0.005"))
LIVE_MARGIN_TYPE = os.getenv("LIVE_MARGIN_TYPE", "CROSSED").strip().upper()
LIVE_ALLOCATED_CAPITAL_USDT = float(os.getenv("LIVE_ALLOCATED_CAPITAL_USDT", "0.0"))
LIVE_MAX_DAILY_LOSS_PCT = float(os.getenv("LIVE_MAX_DAILY_LOSS_PCT", "0.30"))

# Режим сайзинга: equal_margin (с потолком риска MAX_RISK_PER_TRADE_PCT — без дыр по -150%..-189%!) или risk_parity
SIZING_MODE = os.getenv("SIZING_MODE", "equal_margin")
# FIX: размер входа уменьшен ~3.5x (было 4.2% депо = $210 позиция на $100 при 50x). Теперь 1.2% = ~$60 позиция, один стоп <= 2% депо.
FIXED_MARGIN_PCT = float(os.getenv("FIXED_MARGIN_PCT_V4", "0.012"))
MAX_RISK_PER_TRADE_PCT = float(os.getenv("MAX_RISK_PER_TRADE_PCT_V4", "0.020"))

# Параметры Risk-Parity и защиты от просадки:
RISK_PER_TRADE_PCT = float(os.getenv("RISK_PER_TRADE_PCT", "0.038"))
CONVICTION_RISK_MULT = float(os.getenv("CONVICTION_RISK_MULT", "1.00"))
DD_GUARD_THRESHOLD = float(os.getenv("DD_GUARD_THRESHOLD", "0.20"))
DD_GUARD_RISK_MULT = float(os.getenv("DD_GUARD_RISK_MULT", "0.75"))
TRADE_AMOUNT_USDT = float(os.getenv("TRADE_AMOUNT_USDT", "10.0"))
# ВАЖНО: бэктест показал, что 6 слотов устойчивее 15 (все 4 окна в плюс, DD 54% против 87%).
# Используем НОВУЮ переменную, чтобы старый MAX_POSITIONS из Render Dashboard не переопределил значение.
# FIX: раньше default = 1 слот (пока не открыт дашборд, где стояло =15) -> бот пропускал все монеты, пока висела одна сделка.
# Новые имена переменных _V4, чтобы старые значения из Render Dashboard их не перебили.
MAX_CONCURRENT_POSITIONS = max(1, min(int(os.getenv("SMART_MAX_SLOTS_V4", "15")), 20))
MAX_SAME_SIDE_POSITIONS = int(os.getenv("SMART_MAX_SAME_SIDE_V4", "15"))
LEVERAGE = int(os.getenv("LEVERAGE", "50"))
ENABLE_SHORT = os.getenv("ENABLE_SHORT", "true").lower() == "true"
SCAN_TIMEFRAME = os.getenv("SCAN_TIMEFRAME_V2", "5m").strip()                # Быстрый 5m Rocket + 15m EMA21 (EMA63) макро-фильтр BTC ($100->$515 за 14д, +$44 сегодня!)
ENABLE_BTC_MACRO_ALIGNMENT = os.getenv("ENABLE_BTC_MACRO_ALIGNMENT", "true").lower() == "true"
SKIP_DEAD_NIGHT_WINDOW = os.getenv("SKIP_DEAD_NIGHT_WINDOW_V2", "false").lower() == "true"  # FALSE: радар работает 24/7 со старта без зависания на 0 пар!

# Предохранитель депозита (Circuit Breaker):
# Дневной лимит убытка отключён (0 = без дневного лимита); пауза охлаждения после 2 стопов подряд сохранена.
ENABLE_CIRCUIT_BREAKER = os.getenv("ENABLE_CIRCUIT_BREAKER", "true").lower() == "true"
DAILY_LOSS_LIMIT = int(os.getenv("DAILY_LOSS_LIMIT_V3", "0"))
# FIX: при 15 слотах 2 стопа подряд случаются почти каждый час -> 45-мин пауза глушила сканер и бот пропускал сигналы.
MAX_CONSECUTIVE_LOSSES = int(os.getenv("MAX_CONSECUTIVE_LOSSES_V4", "4"))
CONSECUTIVE_LOSS_PAUSE_SECONDS = int(os.getenv("CONSECUTIVE_LOSS_PAUSE_SECONDS_V4", "1200"))  # 20 минут после 4 стопов подряд
MAX_DAILY_LOSS_USD = float(os.getenv("MAX_DAILY_LOSS_USD_V3", "0.0"))

# ==============================================================================
# 4. ALPHA ROCKET ENGINE (RS vs BTC + 3H STRUCT + SM_FVG — 6/6 WINDOWS VALIDATED!)
# ==============================================================================
BREAKOUT_LOOKBACK_BARS = int(os.getenv("BREAKOUT_LOOKBACK_BARS", "36"))   # Пробой 3-часовой структуры (36 x 5m баров — ранний вход в ракету!)
ENABLE_SQUEEZE_ENTRY = os.getenv("ENABLE_SQUEEZE_ENTRY_V3", "false").lower() == "true"  # FALSE: 80m сжатие даёт ложные пробои внутри 3H флета (28-32% WR)
MIN_ADX_ROCKET = float(os.getenv("MIN_ADX_ROCKET_V3", "18.0"))            # Блок флетовых пробоев при ADX < 18 (PORTAL/SSV/MMT chop, Nov 29 +$17 / BB94 +$31!)
SQUEEZE_LOOKBACK_BARS = int(os.getenv("SQUEEZE_LOOKBACK_BARS", "16"))     # Быстрый старт из 80-мин сжатия (диапазон <= 6.5%)
SQUEEZE_MAX_RANGE_PCT = float(os.getenv("SQUEEZE_MAX_RANGE_PCT", "0.065"))
SQUEEZE_MIN_RVOL = float(os.getenv("SQUEEZE_MIN_RVOL", "2.00"))
ENABLE_RUG_HUNTER_SHORT = os.getenv("ENABLE_RUG_HUNTER_SHORT", "false").lower() == "true"  # Перехват сливов после пампа >= +15%
RUG_PUMP_MIN_PCT = float(os.getenv("RUG_PUMP_MIN_PCT", "0.15"))
RUG_SUPPORT_BARS = int(os.getenv("RUG_SUPPORT_BARS", "16"))

# ФИЛЬТР ОТНОСИТЕЛЬНОЙ СИЛЫ ПРОТИВ BTC (IDIOSYNCRATIC ALPHA vs BETA):
# Монета обязана двигаться САМА значительно сильнее BTC — полностью отсекает ложные синхронные проливы типа 14:35 UTC!
MIN_ALPHA_5M_PCT = float(os.getenv("MIN_ALPHA_5M_PCT", "0.80"))    # |coin_5m - btc_5m| >= 0.80%
MIN_ALPHA_15M_PCT = float(os.getenv("MIN_ALPHA_15M_PCT", "1.00"))  # |coin_15m - btc_15m| >= 1.00%

FAST_IGNITION_LOOKBACK_BARS = int(os.getenv("FAST_IGNITION_LOOKBACK_BARS", "36"))
FAST_IGNITION_SURGE = float(os.getenv("FAST_IGNITION_SURGE", "99.0"))
CONTINUATION_LOOKBACK_BARS = int(os.getenv("CONTINUATION_LOOKBACK_BARS", "36"))
ENABLE_FLAG_CONTINUATION = os.getenv("ENABLE_FLAG_CONTINUATION", "false").lower() == "true"
ENABLE_LIVE_INTRABAR_IGNITION = os.getenv("ENABLE_LIVE_INTRABAR_IGNITION", "false").lower() == "true"

MIN_5M_VOLUME_SURGE_RATIO = float(os.getenv("MIN_5M_VOLUME_SURGE_RATIO", "1.80"))  # Всплеск RVOL >= 1.80x к 20-свечной средней
MIN_VOLUME_SURGE = MIN_5M_VOLUME_SURGE_RATIO
MIN_5M_PRICE_IMPULSE_PCT = float(os.getenv("MIN_5M_PRICE_IMPULSE_PCT", "0.55"))    # Чистый импульс >= 0.55% (и >= 0.85 * ATR14)
MIN_IMPULSE_PCT = MIN_5M_PRICE_IMPULSE_PCT
MIN_ATR_PCT = float(os.getenv("MIN_ATR_PCT", "0.0025"))                           # Минимум 0.25% 5m ATR (работает и на fapi, и на vision)

MIN_CLOSE_STRENGTH = float(os.getenv("MIN_CLOSE_STRENGTH", "0.66"))
WICK_REJECTION_MIN = float(os.getenv("WICK_REJECTION_MIN", "0.0"))
WICK_EXHAUSTION_MAX = float(os.getenv("WICK_EXHAUSTION_MAX", "0.26"))              # Встречный фитиль истощения <= 26%

# ANTI-RUG TOP GUARD & ANTI-SPIKE (защита от покупки вертикального спайка и хая параболы перед откатом!):
MAX_ENTRY_5M_SPIKE_PCT = float(os.getenv("MAX_ENTRY_5M_SPIKE_PCT", "2.50"))  # Блок выдохшихся 5m свечей > 2.5%; backtest_optimizer выбрал 2.5
MAX_EMA21_EXTENSION_PCT = float(os.getenv("MAX_EMA21_EXTENSION_PCT", "0.048"))     # Не выше 4.8% от EMA21 на сигнальной свече
MAX_PRE_BREAKOUT_EXT_PCT = float(os.getenv("MAX_PRE_BREAKOUT_EXT_PCT", "0.028"))   # За 15 мин (3 бара) до пробоя монета была в базе <= 2.8% от EMA21!
MAX_3H_CLIMAX_RETURN_PCT = float(os.getenv("MAX_3H_CLIMAX_RETURN_PCT", "0.20"))    # Блок входа в выдохшуюся параболу (> +20% за 3 часа)
MAX_LIVE_DRIFT_PCT = float(os.getenv("MAX_LIVE_DRIFT_PCT", "0.018"))
MAX_RVOL_EXHAUST = float(os.getenv("MAX_RVOL_EXHAUST_V3", "6.5"))                  # Блок climax-свечей с RVOL > 6.5x (истощение объёма, OOS +$23)

# ANTI-DOUBLE-TOP / 12H WALL GUARD & NIGHT DEAD-ZONE FILTER (защита от 2-го круга в стену и ночной пилы):
ENABLE_12H_WALL_GUARD = os.getenv("ENABLE_12H_WALL_GUARD", "true").lower() == "true"
WALL_GUARD_MIN_12H_RANGE_PCT = float(os.getenv("WALL_GUARD_MIN_12H_RANGE_PCT", "0.14"))  # При размахе >= 14% за 12ч проверяем запас хода до 12ч хая/лоя (Room-to-TP1)!
ENABLE_NIGHT_LIQUIDITY_GUARD = os.getenv("ENABLE_NIGHT_LIQUIDITY_GUARD", "true").lower() == "true"
NIGHT_MIN_RVOL = float(os.getenv("NIGHT_MIN_RVOL", "2.10"))               # В мертвую сессию 21:00–01:00 UTC требуем RVOL >= 2.10x
NIGHT_MIN_CLOSE_STRENGTH = float(os.getenv("NIGHT_MIN_CLOSE_STRENGTH", "0.72"))  # И плотное закрытие CLV >= 0.72 без теней
LOSS_SYMBOL_QUARANTINE_MINUTES = int(os.getenv("LOSS_SYMBOL_QUARANTINE_MINUTES", "120"))  # 2ч карантина монеты после полного стопа

# Волатильно-адаптивные индивидуальные границы стопа под каждую монету (мин 1.10%, макс 5.00% на 15m, а долларовый риск жестко ограничен MAX_RISK_PER_TRADE_PCT <= 2.8%!):
STOP_LOSS_MIN_PCT = float(os.getenv("STOP_LOSS_MIN_PCT", "0.0250"))  # 2.5% — как в SMART MONEY 1 BOT (реальные движения, не микро-скальпинг)
STOP_LOSS_MAX_PCT = float(os.getenv("STOP_LOSS_MAX_PCT_V2", "0.0380"))  # Макс 3.80% ЧЕСТНЫЙ незажатый стоп (11W/3L дней и $615 на 14д, монеты с фитилем >3.80% отсекаются!)
MAX_ALLOWED_SL_PCT = STOP_LOSS_MAX_PCT
# FIX (PORTALUSDT SHORT: стоп ~3.8% закрылся на +54% = -2700% ROI):
# 1) стоп исполняется по цене стопа + проскальзывание, а не по "текущей" цене через N секунд;
# 2) если лента цен старше PRICE_FEED_MAX_AGE_SEC - берём цену напрямую по символу.
STOP_SLIPPAGE_PCT = float(os.getenv("STOP_SLIPPAGE_PCT", "0.005"))          # макс. проскальзывание сверх стопа (0.5%)
PRICE_FEED_MAX_AGE_SEC = float(os.getenv("PRICE_FEED_MAX_AGE_SEC", "8"))     # старше - лента считается устаревшей
SL_ATR_MULT = float(os.getenv("SL_ATR_MULT_V2", "2.8"))             # 2.8 * ATR14 — широкий структурный стоп под нормальные движения
SIZING_SL_FLOOR_PCT = float(os.getenv("SIZING_SL_FLOOR_PCT", "0.0110"))
MIN_MARGIN_USDT = float(os.getenv("MIN_MARGIN_USDT", "0.50"))
MIN_MARGIN_EQUITY_PCT = float(os.getenv("MIN_MARGIN_EQUITY_PCT", "0.04"))
MAX_MARGIN_EQUITY_PCT = float(os.getenv("MAX_MARGIN_EQUITY_PCT", "0.30"))
ENABLE_SM_FVG_ENTRY = os.getenv("ENABLE_SM_FVG_ENTRY", "true").lower() == "true"  # Входы Smart Money (16b BOS + FVG + EMA200 + ADX>=20)
SMART_MONEY_TG_MODE = os.getenv("SMART_MONEY_TG_MODE", "true").lower() == "true"  # backtest_optimizer выбрал baseline, но включено для большего числа входов
SMART_MONEY_TG_ADAPTIVE = os.getenv("SMART_MONEY_TG_ADAPTIVE", "true").lower() == "true"  # индивидуальные пороги на монету по ATR (wick/CLV/spike/BE/TP1)
SMART_MONEY_TG_MIN_ADX = float(os.getenv("SMART_MONEY_TG_MIN_ADX", "20.0"))
SMART_MONEY_TG_MIN_RVOL = float(os.getenv("SMART_MONEY_TG_MIN_RVOL", "1.2"))
SMART_MONEY_TG_MAX_EMA_EXT = float(os.getenv("SMART_MONEY_TG_MAX_EMA_EXT", "0.032"))
SMART_MONEY_TG_MAX_SL = float(os.getenv("SMART_MONEY_TG_MAX_SL", "0.038"))
SMART_MONEY_TG_REQUIRE_BOS = os.getenv("SMART_MONEY_TG_REQUIRE_BOS", "false").lower() == "true"
SMART_MONEY_TG_REQUIRE_MACRO = os.getenv("SMART_MONEY_TG_REQUIRE_MACRO", "true").lower() == "true"
SMART_MONEY_TG_REQUIRE_ANTI_WALL = os.getenv("SMART_MONEY_TG_REQUIRE_ANTI_WALL", "true").lower() == "true"
SMART_MONEY_TG_REQUIRE_VOL = os.getenv("SMART_MONEY_TG_REQUIRE_VOL", "true").lower() == "true"

# Жёсткие фильтры входа, найденные перебором на 5 рыночных режимах (2025–2026).
# Без них бот совершал ~900 сделок/нед и был в минус на 4 из 5 режимов.
SMART_MONEY_TG_STRICT_ENTRY = os.getenv("SMART_MONEY_TG_STRICT_ENTRY", "true").lower() == "true"
SMART_MONEY_TG_MIN_ALPHA = float(os.getenv("SMART_MONEY_TG_MIN_ALPHA", "0.8"))
SMART_MONEY_TG_MIN_CLV = float(os.getenv("SMART_MONEY_TG_MIN_CLV", "0.60"))
SMART_MONEY_TG_MAX_WICK = float(os.getenv("SMART_MONEY_TG_MAX_WICK", "0.30"))
SMART_MONEY_TG_MIN_IMPULSE = float(os.getenv("SMART_MONEY_TG_MIN_IMPULSE", "0.10"))
SMART_MONEY_TG_REQUIRE_EMA_ALIGN = os.getenv("SMART_MONEY_TG_REQUIRE_EMA_ALIGN", "false").lower() == "true"
SMART_MONEY_TG_MIN_ADX2 = float(os.getenv("SMART_MONEY_TG_MIN_ADX2", "22.0"))
SMART_MONEY_TG_STRICT_DIRECTION = os.getenv("SMART_MONEY_TG_STRICT_DIRECTION", "true").lower() == "true"

# SMART MONEY 1 BOT стиль: TP1≈1R, TP2≈1.6R, TP3≈2.6R, сейф на 50% пути к TP1.
# Умножители подстраиваются под АTR/ADX/RVOL/ML/FVG каждой монеты.
SMART_MONEY_TG_ADAPTIVE_TP = os.getenv("SMART_MONEY_TG_ADAPTIVE_TP", "true").lower() == "true"
SMART_MONEY_TG_TP1_R = float(os.getenv("SMART_MONEY_TG_TP1_R", "1.0"))
SMART_MONEY_TG_TP2_R = float(os.getenv("SMART_MONEY_TG_TP2_R", "1.6"))
SMART_MONEY_TG_TP3_R = float(os.getenv("SMART_MONEY_TG_TP3_R", "2.6"))
SMART_MONEY_TG_TP_MULT_MIN = float(os.getenv("SMART_MONEY_TG_TP_MULT_MIN", "0.85"))
SMART_MONEY_TG_TP_MULT_MAX = float(os.getenv("SMART_MONEY_TG_TP_MULT_MAX", "1.20"))
# FIX: TP1 = главный выход, как в TG-боте ("тейк строго по первому тейку"). Раньше 25/25/25 + 25% трейл -> прибыль съедалась, а стоп оставался полным.
SMART_MONEY_TG_TP1_SHARE = float(os.getenv("SMART_MONEY_TG_TP1_SHARE_V4", "1.00"))
SMART_MONEY_TG_TP2_SHARE = float(os.getenv("SMART_MONEY_TG_TP2_SHARE_V4", "0.00"))
SMART_MONEY_TG_TP3_SHARE = float(os.getenv("SMART_MONEY_TG_TP3_SHARE_V4", "0.00"))
SMART_MONEY_TG_SAFE_R = float(os.getenv("SMART_MONEY_TG_SAFE_R", "0.5"))
# Множитель R, на который переносим SL после срабатывания сейфа (0.5R пути к TP1).
# Ограничивается достигнутым MFE минус буфер, чтобы SL не оказался выше рынка.
# FIX: было 3.0 -> формула min(3.0, mfe_r-0.05) ставила стоп на 0.05R ПОД текущую цену: любая мелкая коррекция выбивала сделку в +0.45R (+64..+80% ROI вместо цели 1R).
# Теперь "Сейф" = безубыток + комиссия: стоп на entry +/- SAFE_BUFFER_PCT.
SMART_MONEY_TG_SAFE_LOCK_R = float(os.getenv("SMART_MONEY_TG_SAFE_LOCK_R_V4", "0.0"))
SMART_MONEY_TG_SAFE_BUFFER_PCT = float(os.getenv("SMART_MONEY_TG_SAFE_BUFFER_PCT", "0.0012"))  # ~комиссия круга (0.06% x2)

# Защита от быстрого разворота: не входить, если ценаalready ушла против сигнала.
SMART_MONEY_TG_FAST_REVERSAL_GUARD = os.getenv("SMART_MONEY_TG_FAST_REVERSAL_GUARD", "false").lower() == "true"
SMART_MONEY_TG_FAST_REVERSAL_R = float(os.getenv("SMART_MONEY_TG_FAST_REVERSAL_R", "0.35"))  # доля стопа
SMART_MONEY_TG_FAST_REVERSAL_EXIT_MINUTES = int(os.getenv("SMART_MONEY_TG_FAST_REVERSAL_EXIT_MINUTES", "10"))
SMART_MONEY_TG_FAST_REVERSAL_EXIT_R = float(os.getenv("SMART_MONEY_TG_FAST_REVERSAL_EXIT_R", "0.60"))
FVG_EMA200_SCORE_BOOST = float(os.getenv("FVG_EMA200_SCORE_BOOST", "1.25"))       # Приоритет ракетам с FVG + трендом EMA200
ADX_TREND_SCORE_BOOST = float(os.getenv("ADX_TREND_SCORE_BOOST", "1.15"))         # Приоритет трендовым пробоям (ADX >= 20)
WICK_BUFFER_PCT = float(os.getenv("WICK_BUFFER_PCT", "0.0015"))
MIN_PULLBACK_PCT = float(os.getenv("MIN_PULLBACK_PCT", "0.0005"))

# ==============================================================================
# 5. ANTI-RUG ROCKET HARVEST EXIT (60% В КЭШ ДО СЛИВА + 40% БЕЗРИСКОВЫЙ РАНЕР)
# ==============================================================================
EARLY_BE_TRIGGER_PCT = float(os.getenv("EARLY_BE_TRIGGER_PCT", "9.99"))   # Отключен до TP1: не душим нормальный ретест пробоя
EARLY_BE_TRIGGER_R = float(os.getenv("EARLY_BE_TRIGGER_R", "99.0"))
EARLY_BE_LOCK_PCT = float(os.getenv("EARLY_BE_LOCK_PCT", "0.0022"))

# Режим удержания позиции: FULL_HOLD_MODE=True (100% объема едет без вытаскиваний долей, ступени 1.46R–1.62R / 2.21R–2.55R / 2.80R+ Трейл!)
FULL_HOLD_MODE = os.getenv("FULL_HOLD_MODE", "true").lower() == "true"
TARGET_1_R = float(os.getenv("TARGET_1_R_V2", "1.35"))          # Ступень 1 (+1.46R..+1.62R): перевод 100% сделки в безрисковый плюс +0.35R!
TARGET_2_R = float(os.getenv("TARGET_2_R_V2", "2.21"))          # Ступень 2 (+2.21R..+2.55R): подтягивание замка SL в жирный плюс +1.25R..+1.40R!
TP1_PARTIAL_PCT = float(os.getenv("TP1_PARTIAL_PCT", "0.00")) # 0% в Full-Hold (все 100% маржи ловят ракету целиком!)
POST_TP1_LOCK_R = float(os.getenv("POST_TP1_LOCK_R", "0.35"))
MAX_RISK_FREE_RUNNERS = int(os.getenv("MAX_RISK_FREE_RUNNERS", "5"))  # Безрисковые ранеры (после TP1) не блокируют 15 активных слотов!
TP2_PARTIAL_OF_REMAINING = 1.00

TP1_PCT = float(os.getenv("TP1_PCT", "0.0000"))
TP2_PCT = float(os.getenv("TP2_PCT", "0.0000"))

RUNNER_ATR_MULT = float(os.getenv("RUNNER_ATR_MULT", "2.05"))
RUNNER_ACTIVATION_R = float(os.getenv("RUNNER_ACTIVATION_R_V2", "2.80"))
TRAILING_STOP_PCT = float(os.getenv("TRAILING_STOP_PCT", "0.0100"))
TIME_STOP_MINUTES = int(os.getenv("TIME_STOP_MINUTES", "0"))  # 0 = ранний срез отключен (не режет нормальный ретест)
FIRST_BAR_EXIT_MINUTES = int(os.getenv("FIRST_BAR_EXIT_MINUTES_V3", "0"))  # 0 = отключен (резка на первом баре ухудшает WR и PF на всех 6 окнах)
FIRST_BAR_EXIT_ADVERSE_PCT = float(os.getenv("FIRST_BAR_EXIT_ADVERSE_PCT", "1.0"))
TTL_HOURS = int(os.getenv("TTL_HOURS", "24"))                  # Максимальное время жизни сделки (как в TG-боте: через 24ч закрываем в плюс или минус)
HARD_TTL = os.getenv("HARD_TTL", "true").lower() == "true"       # FIX: TTL теперь работает и после переноса стопа в безубыток (раньше такие сделки могли висеть вечно)
STAGNATION_EXIT_MINUTES = int(os.getenv("STAGNATION_EXIT_MINUTES", "0"))
# Stagnation 24b: закрываем позицию если за 24 бара (2ч) MFE < 0.35R и цена против нас.
# ВАЛИДИРОВАНО на 5-window OOS бектесте: единственная стратегия которая УЛУЧШАЕТ OOS ($305→$311) И TODAY($234→$260)!
STAGNATION_BARS = int(os.getenv("STAGNATION_BARS", "0"))          # 0 = выключен (убивает медленные ракеты!)
STAGNATION_MIN_MFE_R = float(os.getenv("STAGNATION_MIN_MFE_R", "0.35"))  # Минимальный пик прибыли (< 0.35R = тухляк)
TAKER_FEE_PCT = float(os.getenv("TAKER_FEE_PCT", "0.0006"))

# Динамическая фиксация прибыли по ROI (не по 1.46R цены — при 50x это недостижимо).
DYNAMIC_PROFIT_ENABLED = os.getenv("DYNAMIC_PROFIT_ENABLED", "true").lower() == "true"
DYNAMIC_PROFIT_LOCK_PCT = float(os.getenv("DYNAMIC_PROFIT_LOCK_PCT", "8.0"))           # ROI%, после которого стоп в БУ+
DYNAMIC_PROFIT_PARTIAL1_PCT = float(os.getenv("DYNAMIC_PROFIT_PARTIAL1_PCT", "14.0"))  # ROI%, первая частичная фиксация
DYNAMIC_PROFIT_PARTIAL1_SHARE = float(os.getenv("DYNAMIC_PROFIT_PARTIAL1_SHARE", "0.50"))
DYNAMIC_PROFIT_PARTIAL2_PCT = float(os.getenv("DYNAMIC_PROFIT_PARTIAL2_PCT", "28.0"))  # ROI%, вторая частичная фиксация
DYNAMIC_PROFIT_PARTIAL2_SHARE = float(os.getenv("DYNAMIC_PROFIT_PARTIAL2_SHARE", "0.30"))
DYNAMIC_TRAIL_ACTIVATE_PCT = float(os.getenv("DYNAMIC_TRAIL_ACTIVATE_PCT", "12.0"))    # ROI%, с которого включается трейл по отдаче пика
DYNAMIC_TRAIL_GIVEBACK = float(os.getenv("DYNAMIC_TRAIL_GIVEBACK", "0.25"))            # закрыть, если от пика отдано 25% профита

# ==============================================================================
# 6. 500-COIN FULL-MARKET RADAR + SMART PRE-FILTER (ВСЕ КРИПТО-ПЕРПЫ + НОВЫЕ ЛИСТИНГИ!)
# ==============================================================================
MIN_24H_VOLUME_USDT = float(os.getenv("MIN_24H_VOLUME_USDT", "1500000"))                  # От $1.5M + авто-добор от $250K (охват 400-500+ крипто-пар!)
ALT_FUTURES_MIN_VOL_USDT = float(os.getenv("ALT_FUTURES_MIN_VOL_USDT", "350000"))         # $350K+ на Bybit/Gate/Bitget (до 450+ чистых перпов)
BITGET_MIRROR_MIN_VOL_USDT = ALT_FUTURES_MIN_VOL_USDT
SPOT_MIRROR_MIN_VOL_USDT = float(os.getenv("SPOT_MIRROR_MIN_VOL_USDT", "350000"))
SCAN_TICKERS_LIMIT = max(240, min(int(os.getenv("SCAN_TICKERS_LIMIT_240", "240")), 300))    # Гарантированно 240 горячих пар (игнорирует старый лимит 200 на Render!)
MIN_24H_TRADES_COUNT = int(os.getenv("MIN_24H_TRADES_COUNT", "1000"))
SPOT_MIRROR_MIN_TRADES = int(os.getenv("SPOT_MIRROR_MIN_TRADES", "600"))
MIN_AVG_5M_QUOTE_VOL = float(os.getenv("MIN_AVG_5M_QUOTE_VOL", "3000.0"))                 # $3.0K/5m база (отсекает неликвидные пустышки)
ALT_FUTURES_MIN_AVG_5M_VOL = float(os.getenv("ALT_FUTURES_MIN_AVG_5M_VOL", "2500.0"))      # $2.5K/5m база на Bybit/Bitget/Gate (только живые ракеты с ликвидным стаканом!)
BITGET_MIRROR_MIN_AVG_5M_VOL = ALT_FUTURES_MIN_AVG_5M_VOL
SPOT_MIRROR_MIN_AVG_5M_VOL = float(os.getenv("SPOT_MIRROR_MIN_AVG_5M_VOL", "600.0"))
MIN_SIGNAL_5M_QUOTE_VOL = float(os.getenv("MIN_SIGNAL_5M_QUOTE_VOL", "8000.0"))            # Минимум $8K на сигнальной 5m свече (fapi)
ALT_FUTURES_MIN_SIGNAL_5M_VOL = float(os.getenv("ALT_FUTURES_MIN_SIGNAL_5M_VOL", "3500.0")) # Минимум $3.5K на сигнальной свече зеркал (+ пред. бар >=$400 на тонких парах)
MIN_RECENT_5M_BAR_VOL = float(os.getenv("MIN_RECENT_5M_BAR_VOL", "400.0"))
MIN_V3_VOLUME_PERSISTENCE = float(os.getenv("MIN_V3_VOLUME_PERSISTENCE", "1.10"))         # Кумулятивный приток объема за 3 свечи >= 1.10x
ENABLE_MTF_15M_FILTER = os.getenv("ENABLE_MTF_15M_FILTER", "true").lower() == "true"      # Строгая 15m лента EMA9 > EMA21 > EMA50
MAX_24H_CHANGE_CAP = float(os.getenv("MAX_24H_CHANGE_CAP", "120.0"))
STRICT_WHITELIST_ONLY = os.getenv("STRICT_WHITELIST_ONLY", "false").lower() == "true"     # FALSE: динамический поиск настоящих ракет по всему рынку!
CHOP_MIN_VOLUME_SURGE = float(os.getenv("CHOP_MIN_VOLUME_SURGE", "2.00"))
# МУЛЬТИ-ТАЙМФРЕЙМОВЫЙ QUANT ML ФИЛЬТР (обучено на 932 335 свечах 75 фьючерсов):
ML_MIN_FILTER_PROB = float(os.getenv("ML_MIN_FILTER_PROB_V3", "0.000"))       # backtest_optimizer выбрал use_ml_hybrid=false; 0.000 выключает ML-фильтр
ML_PULLBACK_MIN_PROB = float(os.getenv("ML_PULLBACK_MIN_PROB", "0.484"))      # Порог ML для снайперских откатов к EMA21
ML_TOP_ROCKET_PROB = float(os.getenv("ML_TOP_ROCKET_PROB_V3", "9.90"))        # Порог топ-ракет (9.9 = отключен, tier-split выключен)
ML_MEDIUM_BE_TRIGGER_R = float(os.getenv("ML_MEDIUM_BE_TRIGGER_R_V3", "99.0")) # Shield отключен (99.0 = никогда не срабатывает; shield разрушает большие трейды!)
ENABLE_TREND_PULLBACK = os.getenv("ENABLE_TREND_PULLBACK_V3", "false").lower() == "true"  # FALSE: откаты без объёма ловят шпильки на ретесте (как LABUSDT)
PULLBACK_MAX_SLOTS = int(os.getenv("PULLBACK_MAX_SLOTS", "8"))                # До 8 слотов под откаты (оставляя минимум 7 слотов под взрывные ракеты!)
ML_CONFIDENCE_THRESHOLD = float(os.getenv("ML_CONFIDENCE_THRESHOLD_V2", "0.484"))

# ==============================================================================
# TRADE WINDOW: новые входы только 08:00-24:00 (как у TG-бота). Позиции сопровождаются 24/7.
# Часовой пояс задаётся TRADE_WINDOW_TZ (по умолчанию Europe/Kyiv). Если tzdata нет - используется TRADE_WINDOW_UTC_OFFSET.
# ==============================================================================
TRADE_WINDOW_ENABLED = os.getenv("TRADE_WINDOW_ENABLED", "true").lower() == "true"
TRADE_WINDOW_START_HOUR = int(os.getenv("TRADE_WINDOW_START_HOUR", "8"))
TRADE_WINDOW_END_HOUR = int(os.getenv("TRADE_WINDOW_END_HOUR", "24"))
TRADE_WINDOW_TZ = os.getenv("TRADE_WINDOW_TZ", "Europe/Kyiv").strip()
TRADE_WINDOW_UTC_OFFSET = float(os.getenv("TRADE_WINDOW_UTC_OFFSET", "2"))

def local_hour(ts: float = None) -> float:
    import time as _t
    from datetime import datetime, timezone, timedelta
    ts = _t.time() if ts is None else ts
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(ts, ZoneInfo(TRADE_WINDOW_TZ)).hour
    except Exception:
        return datetime.fromtimestamp(ts, timezone.utc).astimezone(timezone(timedelta(hours=TRADE_WINDOW_UTC_OFFSET))).hour

def in_trade_window(ts: float = None) -> bool:
    if not TRADE_WINDOW_ENABLED:
        return True
    h = local_hour(ts)
    return TRADE_WINDOW_START_HOUR <= h < TRADE_WINDOW_END_HOUR

def round_price(val: float) -> float:
    """Форматирует цену с сохранением 8 значащих цифр (защита мемов и дешевых монет от обрезки round(x, 6))."""
    if val is None or val <= 0:
        return 0.0
    if val >= 1.0:
        return round(val, 6)
    return float(f"{val:.8g}")

# Элитный юниверс доказанной ликвидности (топ мажоры, L1/L2, импульсные мемкоины и ракеты):
TOP_CRYPTO_UNIVERSE = [
    "SOLUSDT", "1000PEPEUSDT", "DOGEUSDT", "NEARUSDT", "SUIUSDT",
    "ENAUSDT", "JUPUSDT", "RENDERUSDT", "WIFUSDT", "APTUSDT",
    "TIAUSDT", "SEIUSDT", "AVAXUSDT", "LINKUSDT", "INJUSDT",
    "FETUSDT", "OPUSDT", "ARBUSDT", "BTCUSDT", "ETHUSDT",
    "BNBUSDT", "XRPUSDT", "1000SHIBUSDT", "1000BONKUSDT", "1000FLOKIUSDT",
    "POPCATUSDT", "NEIROUSDT", "MOODENGUSDT", "GOATUSDT", "ACTUSDT",
    "PNUTUSDT", "DRIFTUSDT", "GRASSUSDT", "VIRTUALUSDT", "AIXBTUSDT",
    "PENDLEUSDT", "UNIUSDT", "AAVEUSDT", "DOTUSDT", "LTCUSDT",
    "BCHUSDT", "FILUSDT", "TONUSDT", "TAOUSDT", "PYTHUSDT",
    "JTOUSDT", "RAYUSDT", "ORDIUSDT", "BEAMXUSDT", "POWRUSDT",
    "GTCUSDT", "WLDUSDT", "ONDOUSDT", "PEPEUSDT", "SHIBUSDT", "BONKUSDT", "FLOKIUSDT",
    "STXUSDT", "CRVUSDT", "DYDXUSDT", "FTMUSDT", "ENSUSDT", "GALAUSDT", "KASUSDT"
]

# Полный список 255 не-криптовалютных контрактов TradFi (акции США/Гонконга/Кореи/Китая, ETF, сырье, индексы):
TRADFI_EXCLUSION_SET = {
    "AAOIUSDT", "AAPLUSDT", "ABBVUSDT", "ACNUSDT", "ADBEUSDT", "AGPUUSDT", "AKAMUSDT", "ALABUSDT",
    "ALLUSDT", "AMATUSDT", "AMCUSDT", "AMDLUSDT", "AMDUSDT", "AMGNUSDT", "AMZNUSDT", "ANETUSDT",
    "ANTHROPICUSDT", "ANTUSDT", "APLDUSDT", "APPUSDT", "ARMUSDT", "ARTYUSDT", "ASMLUSDT", "ASTSUSDT",
    "AVGOUSDT", "AXTIUSDT", "BABAUSDT", "BACUSDT", "BBXUSDT", "BEUSDT", "BITOUSDT", "BMNRUSDT",
    "BNCUSDT", "BOTUSDT", "BRKBUSDT", "BSPUSDT", "BTCDOMUSDT", "BTCUSDT_261225", "BTCUSDT_270326",
    "BWETUSDT", "BXUSDT", "BYDUSDT", "BZUSDT", "CATUSDT", "CBRSUSDT", "CCJUSDT", "CEGUSDT",
    "CIENUSDT", "CLUSDT", "COHRUSDT", "COINUSDT", "COPPERUSDT", "COSTUSDT", "CRCLUSDT", "CRDOUSDT",
    "CRMLUSDT", "CRMUSDT", "CRWDUSDT", "CRWVUSDT", "CSCOUSDT", "CSOPSAMSUNG2LUSDT", "CSOPSKHYNIX2LUSDT",
    "CVNAUSDT", "CXMTUSDT", "CYPHUSDT", "DDOGUSDT", "DEFIUSDT", "DELLUSDT", "DISUSDT", "DJTUSDT",
    "DKNGUSDT", "DRAMUSDT", "EBAYUSDT", "EIDOUSDT", "EQTUSDT", "ETHUSDT_261225", "ETHUSDT_270326",
    "ETNUSDT", "EWJUSDT", "EWTUSDT", "EWYUSDT", "EWZSUSDT", "EWZUSDT", "FLEXUSDT", "FLNCUSDT",
    "FRHCUSDT", "FWDIUSDT", "GDXUSDT", "GEVUSDT", "GIGADEVUSDT", "GLWUSDT", "GMEUSDT", "GOOGLUSDT",
    "GPROUSDT", "GSUSDT", "GTLBUSDT", "HANMIUSDT", "HDUSDT", "HIMSUSDT", "HK0625USDT", "HK0700USDT",
    "HK0992USDT", "HK1810USDT", "HOODUSDT", "HPEUSDT", "HUTUSDT", "HYUNDAIUSDT", "IBITUSDT",
    "IBKRUSDT", "IBMUSDT", "IGVUSDT", "INTCUSDT", "INTWUSDT", "IONQUSDT", "IRENUSDT", "IWMUSDT",
    "JNJUSDT", "JPMUSDT", "KLACUSDT", "KODEX200USDT", "KORUUSDT", "KOUSDT", "KSTRUSDT", "KUAISHOUUSDT",
    "LGELECTRONICSUSDT", "LITEUSDT", "LLYUSDT", "LRCXUSDT", "LYTEUSDT", "MARAUSDT", "MCDUSDT",
    "MDBUSDT", "MDTUSDT", "MEITUANUSDT", "MELIUSDT", "METAUSDT", "MINIMAXUSDT", "MOONSHOTUSDT",
    "MPUSDT", "MRKUSDT", "MRNAUSDT", "MRVLUSDT", "MSFTUSDT", "MSTRUSDT", "MSTUUSDT", "MUUSDT",
    "MUUUSDT", "MVLLUSDT", "NATGASUSDT", "NAVERUSDT", "NBISUSDT", "NETUSDT", "NFLXUSDT", "NIOUSDT",
    "NKEUSDT", "NOKUSDT", "NOWUSDT", "NUUSDT", "NVDAUSDT", "NVDLUSDT", "NVOUSDT", "OKLOUSDT",
    "ONDSUSDT", "OPENAIUSDT", "ORCLUSDT", "OURAUSDT", "OXYUSDT", "PANWUSDT", "PATHUSDT", "PAYPUSDT",
    "PDDUSDT", "PENGUSDT", "PFEUSDT", "PLTRUSDT", "POPMARTUSDT", "PREDICTUSDT", "PYPLUSDT", "QCOMUSDT",
    "QNTXUSDT", "QQQUSDT", "RAMUSDT", "RDDTUSDT", "RDWUSDT", "RIVNUSDT", "RKLBUSDT", "RUMUSDT",
    "SAMSUNGEMUSDT", "SAMSUNGUSDT", "SECZUSDT", "SHAZUSDT", "SHOPUSDT", "SKDDUSDT", "SKHYNIXUSDT",
    "SKHYUSDT", "SKUUUSDT", "SMCIUSDT", "SMHUSDT", "SMRUSDT", "SNDKUSDT", "SNOWUSDT", "SNPSUSDT",
    "SNXXUSDT", "SOFIUSDT", "SONYUSDT", "SOXLUSDT", "SOXSUSDT", "SOXXUSDT", "SPCXUSD1", "SPCXUSDT",
    "SPYUSDT", "SQQQUSDT", "STMUSDT", "STRCUSDT", "STXXUSDT", "TBTUSDT", "TEAMUSDT", "TEMUSDT",
    "TENCENTUSDT", "TERUSDT", "TMFUSDT", "TQQQUSDT", "TSLAUSDT", "TSLLUSDT", "TSMUSDT", "TTWOUSDT",
    "TWSTUSDT", "TXNUSDT", "TZAUSDT", "UBERUSDT", "UNHUSDT", "UNITREEUSDT", "URNMUSDT", "USARUSDT",
    "USDBRLUSDT", "USDEXUSDT", "UVXYUSDT", "VKTXUSDT", "VRTUSDT", "VSTUSDT", "VUSDT", "WDCUSDT",
    "WENUSDT", "WMTUSDT", "XAGUSDT", "XAUUSDT", "XBIUSDT", "XLEUSDT", "XOMUSDT", "XPDUSDT",
    "XPTUSDT", "ZCSHUSDT", "ZHIPUUSDT", "ZHONGJIUSDT", "ZMUSDT", "ZSUSDT"
}

# Корни токенизированных акций и ETF (отсекают как <ROOT>USDT, так и <ROOT>BUSDT на Spot/Vision):
STOCK_TICKER_ROOTS = {s[:-4] for s in TRADFI_EXCLUSION_SET if s.endswith("USDT")} | {
    "NVDA", "TSLA", "AAPL", "MSFT", "AMZN", "GOOG", "GOOGL", "META", "MSTR",
    "COIN", "QQQ", "SPY", "SOXL", "SOXS", "INTC", "INTW", "SNDK", "CRCL",
    "SPCX", "SKHY", "SKHYNIX", "KORU", "AMD", "PLTR", "HOOD", "NFLX", "BABA",
    "MU", "BNC", "AKE", "TQQQ", "SQQQ", "LRCX", "QCOM", "ASML", "SMH", "AVGO", "PANW", "UNITREE"
}

# Черный список: стейблкоины, фиат, золото/металлы, хаки и все 255 синтетических акций/TradFi
EXCLUDED_TICKERS = TRADFI_EXCLUSION_SET | {
    # Стейблкоины, синтетический доллар, фиат и золото
    "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "BUSDUSDT", "EURUSDT", "EURIUSDT", "AEURUSDT",
    "DAIUSDT", "USTCUSDT", "USD1USDT", "USDEUSDT", "RLUSDUSDT", "RWUSDUSDT", "UUSDT",
    "BFUSDUSDT", "PAXGUSDT", "XAUUSDT", "XAUTUSDT", "XAGUSDT",
    "COINBUSDT", "AKEUSDT",
    # Хакнутые/делистнутые/проблемные токены
    "INITUSDT", "CRVUSDT", "MEGAUSDT", "AVAUSDT", "SOLVUSDT", "BIRBUSDT",
    "COCOSUSDT", "RNDRUSDT", "GALUSDT", "POLYUSDT"
}
# FIX: новые листинги убраны из радара (ENABLE_NEW_LISTINGS=true вернёт их)
ENABLE_NEW_LISTINGS = os.getenv("ENABLE_NEW_LISTINGS", "false").lower() == "true"
MAX_SPREAD_PCT = float(os.getenv("MAX_SPREAD_PCT", "0.0030"))  # 0.30% max spread (учитывает тик-шаг дешевых мемов на Spot/Vision зеркале)
SCAN_INTERVAL_SECONDS = int(os.getenv("SCAN_INTERVAL_SECONDS", "12"))
PAIR_COOLDOWN_MINUTES = int(os.getenv("PAIR_COOLDOWN_MINUTES", "10"))

# ==============================================================================
# 7. TELEGRAM NOTIFICATIONS (FAIL-SAFE OPTIONAL)
# ==============================================================================
TELEGRAM_BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
TELEGRAM_CHAT_ID = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
ENABLE_TELEGRAM = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)

# ==============================================================================
# 8. SERVER / RENDER SETTINGS
# ==============================================================================
PORT = int(os.getenv("PORT", "8501"))
RENDER = bool(os.getenv("RENDER"))


# ==============================================================================
# 9. SMART MONEY 1H ENGINE v7 DUAL-ML (sm_live.py + sm_ml_v7.py + sm_exit_ml_v7.py) — Entry-ML + Exit-ML
#    23-мес строгий Walk-Forward OOS: 2% риск -> $1,092 (4/4 пол. +, 3.7 сд/д); 4.5% разгон -> до +650% за 30д.
# Используем _V6/_V7 ключи, чтобы устаревшие переменные в Render Dashboard не перебили параметры.
# ==============================================================================
SM_ENGINE_ENABLED = os.getenv("SM_ENGINE_ENABLED", "true").lower() == "true"
SM_ENGINE_ONLY = os.getenv("SM_ENGINE_ONLY", "true").lower() == "true"     # true: старый сканер выключен, торгует только SM-движок
SM_ALLOW_LIVE = os.getenv("SM_ALLOW_LIVE", "false").lower() == "true"      # без этого флага движок работает ТОЛЬКО при PAPER_TRADING=true
SM_TIMEFRAME = os.getenv("SM_TIMEFRAME_V6", "1h").strip().lower()          # основной таймфрейм 1H (часовые свечи)
SM_TRADE_24H = os.getenv("SM_TRADE_24H_V6", "true").lower() == "true"      # true: торговля 24/7 без ночного пропуска
SM_MARGIN_PCT = float(os.getenv("SM_MARGIN_PCT", "0.04"))                  # совместимость
SM_LEVERAGE = int(os.getenv("SM_LEVERAGE_V6", "50"))                       # 50x Cross Margin
# V24-Apex 3TF: разгон 10.0% <-> 7.5% (Anti-Chop 0.75x) + Soft-DD (22%->0.60x, 35%->0.35x) + 1H Dual-EMA(50|150) + 4H Don20 (1.5%) + 1D Don14 (3.0%).
SM_RISK_PCT = float(os.getenv("SM_RISK_PCT_V24", "0.100"))                  # V24-Apex: базовый риск 10.0% единого депозита на 1 полный SL
SM_ANTI_CHOP_ENABLED = os.getenv("SM_ANTI_CHOP_ENABLED_V8", "true").lower() == "true"
SM_ANTI_CHOP_RISK_MULT = float(os.getenv("SM_ANTI_CHOP_RISK_MULT_V20", "0.75"))     # V24-Apex: мягкий Anti-Chop 10.0% -> 7.5%
SM_ANTI_CHOP_LOSS_STREAK = int(os.getenv("SM_ANTI_CHOP_LOSS_STREAK_V8", "2"))         # >= 2 убыточных сделок подряд -> Anti-Chop
SM_ANTI_CHOP_DD_PCT = float(os.getenv("SM_ANTI_CHOP_DD_PCT_V8", "0.15"))              # просадка >= 15% от пика -> Anti-Chop
SM_ANTI_CHOP_RECOVER_WINS = int(os.getenv("SM_ANTI_CHOP_RECOVER_WINS_V18", "1"))      # V18: 1 плюс (>=0.50R) возвращает полный риск
SM_ANTI_CHOP_MIN_RISK = float(os.getenv("SM_ANTI_CHOP_MIN_RISK_V24", "0.075"))        # V24-Apex: пол 7.5% в Anti-Chop
SM_ANTI_CHOP_WIN_MIN_R = float(os.getenv("SM_ANTI_CHOP_WIN_MIN_R_V23", "0.50"))      # V23: мин. R-профит, чтобы считать сделку победой (копеечный БУ+ не сбрасывает Anti-Chop!)
SM_DEEP_BRAKE_DD1 = float(os.getenv("SM_DEEP_BRAKE_DD1_V24", "0.22"))                # V24-Apex Soft-DD: DD >= 22% от пика -> 0.60x риска (6.0%) + выкл α24-Boost
SM_DEEP_BRAKE_MULT1 = float(os.getenv("SM_DEEP_BRAKE_MULT1_V24", "0.60"))
SM_DEEP_BRAKE_DD2 = float(os.getenv("SM_DEEP_BRAKE_DD2_V24", "0.35"))                # V24-Apex Soft-DD: DD >= 35% -> 0.35x риска (3.5%)
SM_DEEP_BRAKE_MULT2 = float(os.getenv("SM_DEEP_BRAKE_MULT2_V24", "0.35"))
SM_ML_TIERED_RISK_ENABLED = os.getenv("SM_ML_TIERED_RISK_ENABLED_V12", "false").lower() == "true"  # выкл: ровный риск 7.0% без 4-кратного перекоса
SM_ML_TIER_LOW_MAX = float(os.getenv("SM_ML_TIER_LOW_MAX_V9", "0.25"))                 # ML 22..25% -> 4.0% (не пропускаем ракеты вроде BLESS, но страхуемся)
SM_ML_TIER_LOW_RISK = float(os.getenv("SM_ML_TIER_LOW_RISK_V9", "0.040"))
SM_ML_TIER_HIGH_MIN = float(os.getenv("SM_ML_TIER_HIGH_MIN_V9", "0.30"))               # ML >= 30% -> 10.0% (выжимаем максимум с элитных сетапов)
SM_ML_TIER_HIGH_RISK = float(os.getenv("SM_ML_TIER_HIGH_RISK_V9", "0.100"))
SM_NOTIONAL_PCT = float(os.getenv("SM_NOTIONAL_PCT_V6", "0.50"))           # совместимость
SM_MAX_NOTIONAL_PCT = float(os.getenv("SM_MAX_NOTIONAL_PCT_V7", "4.00"))   # потолок нотионала на 1 сделку (4.0x депозита)
SM_NOTIONAL_USDT = float(os.getenv("SM_NOTIONAL_USDT_V6", "0"))            # 0 = риск-нормализованный сайзинг
SM_REINVEST = os.getenv("SM_REINVEST", "true").lower() == "true"
SM_MIN_MARGIN_USDT = float(os.getenv("SM_MIN_MARGIN_USDT", "0.05"))
SM_MAX_SLOTS = int(os.getenv("SM_MAX_SLOTS_V20", "8"))                     # V20 Boost: макс. 8 одновременных позиций
SM_MAX_SAME_SIDE = int(os.getenv("SM_MAX_SAME_SIDE_V20", "4"))             # V20 Boost: макс. 4 позиции в одну сторону
SM_MAX_PER_BAR = int(os.getenv("SM_MAX_PER_BAR_V20", "2"))                 # V20 Boost: макс. 2 лучших α24-лидера в сторону на 1H свече
SM_TREND_SLOTS_ENABLED = os.getenv("SM_TREND_SLOTS_ENABLED_V19", "false").lower() == "true"
SM_TREND_BTC_MIN_24H = float(os.getenv("SM_TREND_BTC_MIN_24H_V13", "0.040"))  # |BTC 24h| >= 4.0% по тренду и без Anti-Chop -> TREND-15
SM_TREND_MAX_SLOTS = int(os.getenv("SM_TREND_MAX_SLOTS_V13", "15"))           # макс. 15 позиций в сильный тренд
SM_TREND_MAX_SAME_SIDE = int(os.getenv("SM_TREND_MAX_SAME_SIDE_V13", "8"))    # макс. 8 в сторону тренда BTC
SM_TREND_MAX_PER_BAR = int(os.getenv("SM_TREND_MAX_PER_BAR_V13", "2"))        # макс. 2 лучших α24-лидера на 1H свече в тренд
SM_MAX_UNSHIELDED = int(os.getenv("SM_MAX_UNSHIELDED_V20", "4"))              # V20 Boost: макс. 4 сделки одновременно БЕЗ безубытка
SM_DEAD_MAX_UNSHIELDED = int(os.getenv("SM_DEAD_MAX_UNSHIELDED_V20", "3"))    # V20 Boost: в тихий рынок (|BTC 24h| < 2.5%) макс. 3 сделки без безубытка
SM_STARTUP_STALE_BAR_MAX_SEC = int(os.getenv("SM_STARTUP_STALE_BAR_MAX_SEC_V18", "300"))  # V18: при старте сервера позже 5 мин от закрытия 1H бара не открываем устаревшие сигналы
SM_COOLDOWN_BARS = int(os.getenv("SM_COOLDOWN_BARS_V6", "4"))              # 4 x 1H = 4 часа кулдаун по монете после закрытия
SM_MAX_DD_STOP = float(os.getenv("SM_MAX_DD_STOP_V6", "0.0"))              # 0.0 = выкл (чтобы рабочая просадка не замораживала входы)

# Параметры входа (1H Donchian 24 + EMA20/50/200 + RVOL >= 1.5 + CLV >= 0.55 + Bot #1 Quant ML v7):
SM_DON_N = int(os.getenv("SM_DON_N_V7", "24"))                             # пробой 24-часового максимума/минимума
SM_DON_MIN_RVOL = float(os.getenv("SM_DON_MIN_RVOL_V6", "1.5"))            # всплеск объёма >= 1.5x от средней за 20ч
SM_DON_MAX_RVOL = float(os.getenv("SM_DON_MAX_RVOL_V10", "50.0"))           # глобальный потолок климакса RVOL (отсекает выносы вроде 429x, <=0 выкл)
SM_FUNDING_GUARD_MAX = float(os.getenv("SM_FUNDING_GUARD_MAX_V10", "0.00015"))  # макс. платный фандинг в нашу сторону (+0.015%/8ч, <=0 выкл)
SM_MAX_SPREAD_PCT = float(os.getenv("SM_MAX_SPREAD_PCT_V10", "0.0020"))     # макс. спред стакана Bitget перед рыночным входом (0.20%, <=0 выкл)
SM_OI_GUARD_ENABLED = os.getenv("SM_OI_GUARD_ENABLED_V10", "true").lower() == "true"
SM_OI_4H_MIN_CHG = float(os.getenv("SM_OI_4H_MIN_CHG_V10", "-0.020"))       # блок Don24 при падении OI за 4ч < -2.0% (сквиз без притока денег)
SM_OI_BOOST_MIN_CHG = float(os.getenv("SM_OI_BOOST_MIN_CHG_V10", "0.030"))  # усиление риска при росте OI за 4ч >= +3.0%
SM_OI_BOOST_MULT = float(os.getenv("SM_OI_BOOST_MULT_V16", "1.0"))          # V16: 1.0 = выкл (ровный риск без раздувания стопов до 8.5%)
SM_OI_BOOST_MAX_RISK = float(os.getenv("SM_OI_BOOST_MAX_RISK_V17", "0.110")) # жёсткий потолок риска при ручном OI-усилении (11.0%)
SM_DON_MIN_CLV = float(os.getenv("SM_DON_MIN_CLV_V6", "0.55"))             # плотное закрытие свечи >= 0.55
SM_MIN_ALPHA24 = float(os.getenv("SM_MIN_ALPHA24_V15", "-1.0"))           # V15: выкл (<= -0.9), чтобы не резать ранние трендовые входы с высоким ML; > -0.9 включает фильтр и сортировку α24
SM_SORT_BY_ALPHA24 = os.getenv("SM_SORT_BY_ALPHA24_V19", "true").lower() == "true"  # V19: сортировка кандидатов (после ML>=0.22) по относительной силе α24 вместо переобученного хвоста ML
SM_BTC_EMA_MAX_EXT = float(os.getenv("SM_BTC_EMA_MAX_EXT_V19", "0.002"))            # V19 Anti-Chase: блок 1H Don24, если side*(BTC_EMA20/EMA50-1) > +0.2% (>=9.0 выкл)
SM_ALPHA_BOOST_PCT = float(os.getenv("SM_ALPHA_BOOST_PCT_V21", "0.25"))             # V21: +25% к риску на сильных лидерах (α24 >= +8%), -12.5% на слабых (< +2.5%); 0 = выкл
SM_ALPHA_BOOST_HIGH = float(os.getenv("SM_ALPHA_BOOST_HIGH_V21", "0.08"))
SM_ALPHA_BOOST_LOW = float(os.getenv("SM_ALPHA_BOOST_LOW_V21", "0.025"))
SM_ALPHA_BOOST_MAX_RISK = float(os.getenv("SM_ALPHA_BOOST_MAX_RISK_V24", "0.150"))
SM_BTC_MAX_1H_MOVE = float(os.getenv("SM_BTC_MAX_1H_MOVE_V22", "0.012"))            # V22-Turbo: блок 1H Don24, если |BTC 1H| > 1.2% (новостные шпильки; >=9.0 выкл)
SM_BTC_CORR_MAX = float(os.getenv("SM_BTC_CORR_MAX_V22", "0.65"))                  # V22-Turbo: при 24h корреляции монеты с BTC > 0.65 снижаем риск на 40%
SM_BTC_CORR_RISK_MULT = float(os.getenv("SM_BTC_CORR_RISK_MULT_V22", "0.60"))      # 0.60 = -40% риска на BTC-клонах (1.0 = выкл)
SM_ML_V7_ENABLED = os.getenv("SM_ML_V7_ENABLED", "true").lower() == "true" # Bot #1: 3-летний Dual-XGBoost JSON на 38 признаках
SM_ML_V7_MIN_PROB = float(os.getenv("SM_ML_V7_MIN_PROB_V9", "0.22"))          # порог входа 22% (слабая зона 22-25% идёт с половинным риском 4%)
SM_ML_V7_MODEL_PATH = os.getenv("SM_ML_V7_MODEL_PATH_JSON", "models/sm_1h_v7_xgb.json")

# Bot #2: Exit-ML v7 (Triple-XGBoost JSON: Loss-Cut + Peak-Reg Exit-Now-vs-Hold + P(4R)):
SM_EXIT_ML_ENABLED = os.getenv("SM_EXIT_ML_ENABLED_V16", "false").lower() == "true"  # V16: выкл (на 9 мес OOS чистые правила BE/Lock2/TP4R лучше Exit-ML в 2.6-2.9x)
SM_EXIT_ML_CUT_R = float(os.getenv("SM_EXIT_ML_CUT_R_V7E", "-0.20"))               # резать минус до полного SL, если E[gain] < -0.20R
SM_EXIT_ML_PEAK_ENABLED = os.getenv("SM_EXIT_ML_PEAK_ENABLED_V7D", "true").lower() == "true"
SM_EXIT_ML_PEAK_MIN_R = float(os.getenv("SM_EXIT_ML_PEAK_MIN_R_V7E", "1.20"))       # ловим развороты на пике начиная с +1.20R
SM_EXIT_ML_PEAK_REG_THR = float(os.getenv("SM_EXIT_ML_PEAK_REG_THR_V7E", "-0.05"))  # забираем пик, если прямой E_hold < -0.05R
SM_EXIT_ML_PEAK_MARGIN = float(os.getenv("SM_EXIT_ML_PEAK_MARGIN_V7D", "0.35"))      # фолбэк EV[держать] < R_now - 0.35R
SM_EXIT_ML_EXTEND_R = float(os.getenv("SM_EXIT_ML_EXTEND_R", "0.15"))               # фолбэк-порог для продления 7R
SM_EXIT_ML_EXTEND_MIN_P = float(os.getenv("SM_EXIT_ML_EXTEND_MIN_P_V7D", "0.65"))    # тянем до 7R, если R>=3.5R и P(TP)>=65%
SM_EXIT_ML_EXTEND_TRIGGER_R = float(os.getenv("SM_EXIT_ML_EXTEND_TRIGGER_R", "3.50"))
SM_EXIT_ML_EXTEND_LOCK_R = float(os.getenv("SM_EXIT_ML_EXTEND_LOCK_R", "3.20"))     # замок профита +3.2R при продлении
SM_EXIT_ML_EXTEND_TP_R = float(os.getenv("SM_EXIT_ML_EXTEND_TP_R", "7.0"))          # новая цель ранера +7.0R
SM_EXIT_ML_MIN_AGE_H = float(os.getenv("SM_EXIT_ML_MIN_AGE_H_V7B", "1.0"))          # проверяем сделки начиная с 1ч возраста
SM_EXIT_ML_INTERVAL_MIN = int(os.getenv("SM_EXIT_ML_INTERVAL_MIN_V7D", "5"))        # пересмотр каждые 5 мин на свежей цене (0 доп. запросов)
SM_EXIT_ML_MODEL_PATH = os.getenv("SM_EXIT_ML_MODEL_PATH_JSON", "models/sm_1h_exit_v7_xgb.json")
SM_USE_BTC_REGIME = os.getenv("SM_USE_BTC_REGIME_V6", "false").lower() == "true"
SM_BOS_N = int(os.getenv("SM_BOS_N_V5", "48"))
SM_MIN_SCORE = int(os.getenv("SM_MIN_SCORE_V5", "5"))
SM_BOS_MIN_RVOL = float(os.getenv("SM_BOS_MIN_RVOL_V5", "1.8"))
SM_BOS_MIN_ADX = float(os.getenv("SM_BOS_MIN_ADX_V5", "20.0"))
SM_BOS_MIN_CLV = float(os.getenv("SM_BOS_MIN_CLV_V5", "0.65"))
SM_BOS_MAX_EXT21 = float(os.getenv("SM_BOS_MAX_EXT21_V5", "0.05"))
SM_ENABLE_PULLBACK = os.getenv("SM_ENABLE_PULLBACK_V5", "true").lower() == "true"
SM_PB_MIN_RVOL = float(os.getenv("SM_PB_MIN_RVOL_V5", "1.2"))
SM_PB_MIN_ADX = float(os.getenv("SM_PB_MIN_ADX_V5", "22.0"))
SM_PB_MIN_CLV = float(os.getenv("SM_PB_MIN_CLV_V5", "0.65"))

SM_MIN_ATR = float(os.getenv("SM_MIN_ATR", "0.008"))
SM_MAX_ATR = float(os.getenv("SM_MAX_ATR", "0.05"))
SM_MIN_QV24 = float(os.getenv("SM_MIN_QV24_V20", "150000"))               # V20: мин. оборот 24h ($150K для охвата 210–240 чистых перпов Bitget; спред режется <=0.20%)

# Стоп / Тейк / Замок прибыли / TTL (чистый асимметричный выход SL + TP 4.0R без раннего БУ и без TTL):
SM_SL_ATR = float(os.getenv("SM_SL_ATR_V6", "2.5"))                        # 2.5 * ATR14 (1H)
SM_SL_MIN = float(os.getenv("SM_SL_MIN_V6", "0.025"))                      # мин. 2.5%
SM_SL_MAX = float(os.getenv("SM_SL_MAX_V6", "0.10"))                       # макс. 10.0%
SM_TP1_R = float(os.getenv("SM_TP1_R_V21", "6.0"))                          # V21 Rocket Trail: финальный тейк-профит 6.0R (в связке с плавающим трейлом с +2.5R)
SM_PARTIAL_TP_R = float(os.getenv("SM_PARTIAL_TP_R_V12", "2.0"))           # Гибрид TP1: фиксируем 50% позиции живыми деньгами на +2.0R
SM_PARTIAL_TP_SHARE = float(os.getenv("SM_PARTIAL_TP_SHARE_V13", "0.0"))   # 0.0 = 100% @ 4.0R (макс. разгон на α24-лидерах; 0.50 = гибрид)
SM_BE_TRIGGER_R = float(os.getenv("SM_BE_TRIGGER_R_V20", "1.0"))           # V20 Boost: +1.0R -> перенос стопа в чистый плюс (+0.25R)
SM_SAFE_LOCK_R = float(os.getenv("SM_SAFE_LOCK_R_V20", "0.25"))            # V20 Boost: замок стопа +0.25R (выше всех комиссий)
SM_LOCK2_TRIGGER_R = float(os.getenv("SM_LOCK2_TRIGGER_R_V20", "2.0"))     # V20 Boost: при >= +2.0R поднимаем замок SL до +1.0R!
SM_LOCK2_LOCK_R = float(os.getenv("SM_LOCK2_LOCK_R_V20", "1.0"))           # V20 Boost: гарантированный минимум +1.0R для каждой ракеты!
SM_LOCK3_TRIGGER_R = float(os.getenv("SM_LOCK3_TRIGGER_R_V20", "3.0"))     # V20 Boost: Stage-3 Profit-Lock при >= +3.0R -> замок +2.2R!
SM_LOCK3_LOCK_R = float(os.getenv("SM_LOCK3_LOCK_R_V20", "2.2"))           # V20 Boost: не отдаём крупный плюс (+3R+) обратно к +1R
SM_PROFIT_TRAIL_TRIGGER_R = float(os.getenv("SM_PROFIT_TRAIL_TRIGGER_R_V21", "2.5"))  # V21: с +2.5R включается плавающий трейл (пик - 0.8R)
SM_PROFIT_TRAIL_DIST_R = float(os.getenv("SM_PROFIT_TRAIL_DIST_R_V21", "0.8"))        # V21: шаг плавающего стопа 0.8R от пика (на +3.9R стоп уже +3.1R)
SM_FAST_FAIL_ENABLED = os.getenv("SM_FAST_FAIL_ENABLED_V22", "true").lower() == "true"  # V22-Turbo: срез фейковых пробоев строго по закрытию 1H свечи
SM_FAST_FAIL_MAX_HOURS = float(os.getenv("SM_FAST_FAIL_MAX_HOURS_V22", "3.2"))          # первые 3 закрытых 1H свечи (3.2ч с запасом на лаг скана)
SM_FAST_FAIL_MAX_MFE_R = float(os.getenv("SM_FAST_FAIL_MAX_MFE_R_V22", "0.25"))         # сделка не доходила до +0.25R
SM_FAST_FAIL_CUT_R = float(os.getenv("SM_FAST_FAIL_CUT_R_V22", "-0.50"))                # закрытие 1H <= -0.50R -> закрываем на полстопа

# V23 Shadow No-Skim Multi-Engine (отключен по умолчанию в пользу V24-Apex 3TF Unified Pool)
SM_V23_SHADOW_ENABLED = os.getenv("SM_V23_SHADOW_ENABLED_V24", "false").lower() == "true"

# V24-Apex 3TF Unified Pool (единый баланс без карманов и без простоев):
#   1) 1H Dual-EMA(50|150) Turbo (10.0%, Soft-DD 22/35%, α24-Boost до 15%)
#   2) 1D Don14 Swing (3.0%, до 4 слотов, BTC 1D >/< EMA20, >= $5M)
#   3) 4H Don20 Swing (1.5%, до 3 слотов, BTC 4H >/< EMA50, >= $1M, 0 доп. HTTP-запросов)
#   Саморегуляция: при общем незащищённом тепле >= 28% свинг-движки 4H/1D уступают 100% капитала 1H ралли.
SM_V24_UNIFIED_ENABLED = os.getenv("SM_V24_UNIFIED_ENABLED_V24", "true").lower() == "true"
SM_V24_DUAL_EMA_FAST = int(os.getenv("SM_V24_DUAL_EMA_FAST_V24", "50"))
SM_V24_DUAL_EMA_SLOW = int(os.getenv("SM_V24_DUAL_EMA_SLOW_V24", "150"))
SM_V24_SWING_HEAT_CAP = float(os.getenv("SM_V24_SWING_HEAT_CAP_V24", "0.28"))
SM_V24_1D_ENABLED = os.getenv("SM_V24_1D_ENABLED_V24", "true").lower() == "true"
SM_V24_1D_RISK_PCT = float(os.getenv("SM_V24_1D_RISK_PCT_V24", "0.030"))
SM_V24_1D_MAX_SLOTS = int(os.getenv("SM_V24_1D_MAX_SLOTS_V24", "4"))
SM_V24_1D_MAX_NOTIONAL_PCT = float(os.getenv("SM_V24_1D_MAX_NOTIONAL_PCT_V24", "2.0"))
SM_V24_4H_ENABLED = os.getenv("SM_V24_4H_ENABLED_V24", "true").lower() == "true"
SM_V24_4H_DON_N = int(os.getenv("SM_V24_4H_DON_N_V24", "20"))
SM_V24_4H_RISK_PCT = float(os.getenv("SM_V24_4H_RISK_PCT_V24", "0.015"))
SM_V24_4H_MAX_SLOTS = int(os.getenv("SM_V24_4H_MAX_SLOTS_V24", "3"))
SM_V24_4H_MIN_QV24 = float(os.getenv("SM_V24_4H_MIN_QV24_V24", "1000000"))
SM_V24_4H_MIN_RVOL = float(os.getenv("SM_V24_4H_MIN_RVOL_V24", "1.3"))
SM_V24_4H_MAX_NOTIONAL_PCT = float(os.getenv("SM_V24_4H_MAX_NOTIONAL_PCT_V24", "2.0"))
SM_V24_4H_TP_R = float(os.getenv("SM_V24_4H_TP_R_V24", "5.0"))
SM_V24_4H_BE_R = float(os.getenv("SM_V24_4H_BE_R_V24", "1.2"))
SM_V24_4H_SAFE_LOCK_R = float(os.getenv("SM_V24_4H_SAFE_LOCK_R_V24", "0.30"))
SM_V24_4H_TRAIL_TRIGGER_R = float(os.getenv("SM_V24_4H_TRAIL_TRIGGER_R_V24", "2.5"))
SM_V24_4H_TRAIL_DIST_R = float(os.getenv("SM_V24_4H_TRAIL_DIST_R_V24", "0.9"))
SM_V23_REBALANCE_DAYS = int(os.getenv("SM_V23_REBALANCE_DAYS_V23", "7"))
SM_V23_LOOKBACK_DAYS = int(os.getenv("SM_V23_LOOKBACK_DAYS_V23", "30"))
SM_V23_LEADER_WEIGHT = float(os.getenv("SM_V23_LEADER_WEIGHT_V23", "0.90"))
SM_V23_PULSE_WEIGHT = float(os.getenv("SM_V23_PULSE_WEIGHT_V23", "0.05"))
SM_V23_EMA200_RISK_PCT = float(os.getenv("SM_V23_EMA200_RISK_PCT_V23", "0.050"))
SM_V23_1D_DON_N = int(os.getenv("SM_V23_1D_DON_N_V23", "14"))
SM_V23_1D_RISK_PCT = float(os.getenv("SM_V23_1D_RISK_PCT_V23", "0.060"))
SM_V23_1D_MIN_QV = float(os.getenv("SM_V23_1D_MIN_QV_V23", "5000000"))
SM_V23_1D_MAX_SLOTS = int(os.getenv("SM_V23_1D_MAX_SLOTS_V23", "5"))
SM_V23_1D_TP_R = float(os.getenv("SM_V23_1D_TP_R_V23", "5.0"))
SM_V23_1D_BE_R = float(os.getenv("SM_V23_1D_BE_R_V23", "1.5"))
SM_V23_1D_SAFE_LOCK_R = float(os.getenv("SM_V23_1D_SAFE_LOCK_R_V23", "0.30"))
SM_V23_1D_TRAIL_TRIGGER_R = float(os.getenv("SM_V23_1D_TRAIL_TRIGGER_R_V23", "2.5"))
SM_V23_1D_TRAIL_DIST_R = float(os.getenv("SM_V23_1D_TRAIL_DIST_R_V23", "1.0"))
SM_SAFE_BUFFER_PCT = float(os.getenv("SM_SAFE_BUFFER_PCT_V6", "0.0020"))
SM_SAFE_FRAC = float(os.getenv("SM_SAFE_FRAC_V6", "0.0"))                  # отключён
SM_TTL_HOURS = int(os.getenv("SM_TTL_HOURS_V6", "0"))                      # 0 = TTL отключён (держим до SL или TP 4.0R)

SM_UNIVERSE = int(os.getenv("SM_UNIVERSE_V20", "240"))                     # V20: топ-240 чистых крипто-перпов (фильтр спреда <=0.20%)
SM_TOP_N = int(os.getenv("SM_TOP_N_V20", "240"))
SM_PREFILTER_DIST_24H = float(os.getenv("SM_PREFILTER_DIST_24H_V7C", "0.045"))  # 2-й этап: свечи #51..#240 грузятся только вблизи 4.5% от 24h High/Low
SM_REGIME_DEAD = float(os.getenv("SM_REGIME_DEAD", "0.0"))
SM_MAX_DRIFT = float(os.getenv("SM_MAX_DRIFT_V6", "0.025"))                # макс. дрифт цены до 2.5% на 1H свече
SM_LOG_FILE = os.getenv("SM_LOG_FILE", "sm_signals_log.csv")
SM_ALLOW_TRADFI = os.getenv("SM_ALLOW_TRADFI_V6", "false").lower() == "true"  # false: только чистые крипто-фьючерсы (без акций)
# При SM_ALLOW_TRADFI=true исключаем только стейблы/фиат/золото/взломанные токены и индексы, а акции и мелочь оставляем
SM_HARD_EXCLUDED = ((EXCLUDED_TICKERS - TRADFI_EXCLUSION_SET) - {"MEGAUSDT", "CRVUSDT"}) | {"BTCDOMUSDT", "DEFIUSDT"}


# ------------------------------------------------------------------------------
# 9B. CALM-DAY / QUIET-BTC MODULE (sm_calm_day.py):
#   - V14: контртрендовые CALM_PUMP_FADE и CALM_MR_EXT выключены по умолчанию (убыточны без ML на 4M и Dec OOS).
#   - Защита тихих дней (|BTC 24h| < 2.5%): лимит Don24 <= 2 и фильтр climax RVOL <= 8x остаются активными.
# ------------------------------------------------------------------------------
SM_CALM_ENABLED = os.getenv("SM_CALM_ENABLED_V3", "true").lower() == "true"
SM_CALM_ML_ENABLED = os.getenv("SM_CALM_ML_ENABLED", "true").lower() == "true"
SM_CALM_ML_MODEL_PATH = os.getenv("SM_CALM_ML_MODEL_PATH", "models/sm_1h_calm_xgb.json")
SM_CALM_ML_MIN_PROB = float(os.getenv("SM_CALM_ML_MIN_PROB", "0.48"))
SM_CALM_MAX_BTC_24H = float(os.getenv("SM_CALM_MAX_BTC_24H", "0.040"))
SM_DEAD_MAX_BTC_24H = float(os.getenv("SM_DEAD_MAX_BTC_24H_V4", "0.025"))
SM_DEAD_MAX_DON_SLOTS = int(os.getenv("SM_DEAD_MAX_DON_SLOTS_V20", "4"))
SM_DEAD_DON_MAX_RVOL = float(os.getenv("SM_DEAD_DON_MAX_RVOL_V6", "8.0"))
SM_CALM_PUMP_FADE_ENABLED = os.getenv("SM_CALM_PUMP_FADE_ENABLED_V14", "false").lower() == "true"
SM_CALM_PUMP_MIN_PCT = float(os.getenv("SM_CALM_PUMP_MIN_PCT_V5", "0.15"))
SM_CALM_PUMP_Z_MIN = float(os.getenv("SM_CALM_PUMP_Z_MIN_V5", "2.0"))
SM_CALM_PUMP_RSI_MIN = float(os.getenv("SM_CALM_PUMP_RSI_MIN_V5", "75.0"))
SM_CALM_PUMP_MIN_RVOL = float(os.getenv("SM_CALM_PUMP_MIN_RVOL_V5", "2.00"))
SM_CALM_PUMP_MAX_CLV = float(os.getenv("SM_CALM_PUMP_MAX_CLV_V5", "0.42"))
SM_CALM_PUMP_MAX_BTC24 = float(os.getenv("SM_CALM_PUMP_MAX_BTC24_V5", "0.015"))
SM_CALM_PUMP_MAX_BTC4 = float(os.getenv("SM_CALM_PUMP_MAX_BTC4_V5", "0.005"))
SM_CALM_MR_ENABLED = os.getenv("SM_CALM_MR_ENABLED_V14", "false").lower() == "true"
SM_CALM_MR_MIN_QV24 = float(os.getenv("SM_CALM_MR_MIN_QV24_V4", "1000000"))
SM_CALM_MR_MIN_ATR = float(os.getenv("SM_CALM_MR_MIN_ATR_V4", "0.006"))
SM_CALM_MR_Z_MIN = float(os.getenv("SM_CALM_MR_Z_MIN_V4", "2.2"))
SM_CALM_MR_RSI_DIST = float(os.getenv("SM_CALM_MR_RSI_DIST_V4", "22.0"))
SM_CALM_MR_MIN_RVOL = float(os.getenv("SM_CALM_MR_MIN_RVOL_V4", "1.50"))
SM_CALM_MR_MIN_CLV = float(os.getenv("SM_CALM_MR_MIN_CLV_V4", "0.55"))
SM_CALM_MR_MAX_ADX = float(os.getenv("SM_CALM_MR_MAX_ADX_V4", "30.0"))
SM_CALM_MR_MAX_BTC4_AGAINST = float(os.getenv("SM_CALM_MR_MAX_BTC4_AGAINST_V4", "0.008"))
SM_CALM_MR_MAX_BTC24_AGAINST = float(os.getenv("SM_CALM_MR_MAX_BTC24_AGAINST_V10", "0.020"))
SM_CALM_MR_SL_MIN = float(os.getenv("SM_CALM_MR_SL_MIN_V4", "0.020"))
SM_CALM_MR_SL_MAX = float(os.getenv("SM_CALM_MR_SL_MAX_V4", "0.080"))
SM_CALM_DON16_ENABLED = os.getenv("SM_CALM_DON16_ENABLED", "false").lower() == "true"
SM_CALM_DON16_N = int(os.getenv("SM_CALM_DON16_N", "16"))
SM_CALM_DON16_RVOL = float(os.getenv("SM_CALM_DON16_RVOL", "1.30"))
SM_CALM_DON16_CLV = float(os.getenv("SM_CALM_DON16_CLV", "0.58"))
SM_CALM_DON16_ML_MIN = float(os.getenv("SM_CALM_DON16_ML_MIN", "0.25"))
SM_CALM_QUIET24_RVOL_MIN = float(os.getenv("SM_CALM_QUIET24_RVOL_MIN", "1.00"))
SM_CALM_QUIET24_CLV = float(os.getenv("SM_CALM_QUIET24_CLV", "0.60"))
SM_CALM_QUIET24_ML_MIN = float(os.getenv("SM_CALM_QUIET24_ML_MIN", "0.23"))
SM_CALM_PB_ENABLED = os.getenv("SM_CALM_PB_ENABLED_V4", "false").lower() == "true"
SM_CALM_PB_MIN_QV24 = float(os.getenv("SM_CALM_PB_MIN_QV24", "1000000"))
SM_CALM_PB_MIN_ADX = float(os.getenv("SM_CALM_PB_MIN_ADX", "20.0"))
SM_CALM_PB_MIN_RVOL = float(os.getenv("SM_CALM_PB_MIN_RVOL", "1.00"))
SM_CALM_PB_MIN_CLV = float(os.getenv("SM_CALM_PB_MIN_CLV", "0.60"))
SM_CALM_PB_TOUCH_TOL = float(os.getenv("SM_CALM_PB_TOUCH_TOL", "0.005"))
SM_CALM_PB_MAX_EXT20 = float(os.getenv("SM_CALM_PB_MAX_EXT20", "0.025"))
SM_CALM_MAX_SLOTS = int(os.getenv("SM_CALM_MAX_SLOTS_V5", "5"))
SM_CALM_MAX_SAME_SIDE = int(os.getenv("SM_CALM_MAX_SAME_SIDE_V5", "3"))
SM_CALM_MAX_PER_BAR = int(os.getenv("SM_CALM_MAX_PER_BAR_V5", "2"))
SM_CALM_RISK_MULT = float(os.getenv("SM_CALM_RISK_MULT_V5", "1.00"))
SM_CALM_SL_ATR = float(os.getenv("SM_CALM_SL_ATR_V3", "2.0"))
SM_CALM_SL_MIN = float(os.getenv("SM_CALM_SL_MIN_V2", "0.025"))
SM_CALM_SL_MAX = float(os.getenv("SM_CALM_SL_MAX_V2", "0.10"))
SM_CALM_TP1_R = float(os.getenv("SM_CALM_TP1_R_V4", "1.5"))
SM_CALM_BE_TRIGGER_R = float(os.getenv("SM_CALM_BE_TRIGGER_R_V4", "0.8"))
SM_CALM_SAFE_LOCK_R = float(os.getenv("SM_CALM_SAFE_LOCK_R_V4", "0.20"))
SM_CALM_LOCK2_TRIGGER_R = float(os.getenv("SM_CALM_LOCK2_TRIGGER_R_V3", "99.0"))
SM_CALM_EXIT_ML_ENABLED = os.getenv("SM_CALM_EXIT_ML_ENABLED_V3", "false").lower() == "true"
SM_CALM_TTL_HOURS = int(os.getenv("SM_CALM_TTL_HOURS_V4", "36"))


# ------------------------------------------------------------------------------
# 10. ФИЛЬТР КАЧЕСТВА ПРОБОЯ (SM15): ищем импульс из сжатия, а не касание уровня внутри боковика.
# Все пороги — ГИПОТЕЗЫ, не проверенные бэктестом. Каждая причина отказа считается и печатается в логе скана — подгоняй по данным.
# ------------------------------------------------------------------------------
SM_BREAKOUT_STRICT = os.getenv("SM_BREAKOUT_STRICT", "false").lower() == "true"   # false = пороги как в TG (BOS + оценка >= 3/7, без доп. фильтров). true = строгий фильтр импульса ниже.
SM_MIN_CLV = float(os.getenv("SM_MIN_CLV", "0.70"))              # close в верхних 30% диапазона свечи (для SHORT — в нижних)
SM_MIN_RANGE_ATR = float(os.getenv("SM_MIN_RANGE_ATR", "1.3"))   # размах сигнальной свечи >= 1.3 ATR (импульс)
SM_MIN_BODY = float(os.getenv("SM_MIN_BODY", "0.50"))            # тело >= 50% размаха свечи
SM_MAX_OPP_WICK = float(os.getenv("SM_MAX_OPP_WICK", "0.25"))    # встречный фитиль <= 25%
SM_MIN_RVOL = float(os.getenv("SM_MIN_RVOL", "1.8"))             # объём сигнальной свечи >= 1.8x средней за 20
SM_MIN_BRK_ATR = float(os.getenv("SM_MIN_BRK_ATR", "0.25"))      # close дальше уровня пробоя минимум на 0.25 ATR
SM_MAX_SQUEEZE = float(os.getenv("SM_MAX_SQUEEZE", "0.85"))      # перед пробоем TR последних 6 баров <= 0.85 от TR за 48 (было сжатие)
SM_MAX_BASE_ATR = float(os.getenv("SM_MAX_BASE_ATR", "9.0"))     # ширина 20-барной базы <= 9 ATR (не пилит по широкому коридору)

# Выход по "зависанию на нуле": через SM_STAG_MINUTES, если цена так и не дошла до SM_STAG_MFE_R * R в нашу сторону и TP1 не взят — закрываем и освобождаем слот. 0 = выкл.
SM_STAG_MINUTES = int(os.getenv("SM_STAG_MINUTES", "0"))   # 0 = выкл: как в TG, сделка живёт до TP1/стопа/TTL 24ч
SM_STAG_MFE_R = float(os.getenv("SM_STAG_MFE_R", "0.30"))


# ------------------------------------------------------------------------------
# 11. GEMINI-ФИЛЬТР SM15 (gemini_gate.py): ИИ оценивает вероятность дойти до TP1 раньше стопа. Один батч-запрос на закрытие 15m свечи.
# Ключ: переменная GEMINI_API_KEY в Render. Без ключа бот работает по правилам (как раньше).
# ------------------------------------------------------------------------------
GEMINI_API_KEY = (os.getenv("GEMINI_API_KEY") or "").strip().strip('"').strip("'")
GEMINI_GATE_ENABLED = os.getenv("GEMINI_GATE_ENABLED_V6", "false").lower() == "true"
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
GEMINI_FALLBACK_MODELS = os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.6-flash,gemini-3.5-flash").strip()   # если основной ID недоступен (404) — пробуем дальше по списку
GEMINI_MIN_PROB = float(os.getenv("GEMINI_MIN_PROB", "0.52"))   # вход, если p >= порога (безубыток при 1R:1R и комиссиях ~0.52)
GEMINI_FAIL_OPEN = os.getenv("GEMINI_FAIL_OPEN", "true").lower() == "true"   # ИИ недоступен -> входим по правилам (false = не входим)
GEMINI_THINKING = os.getenv("GEMINI_THINKING", "low").strip()    # уровень "мышления" (экономия токенов); "" = не передавать параметр
GEMINI_TIMEOUT = float(os.getenv("GEMINI_TIMEOUT", "25"))
GEMINI_MAX_CANDIDATES = int(os.getenv("GEMINI_MAX_CANDIDATES", "15"))
GEMINI_DAILY_CALL_CAP = int(os.getenv("GEMINI_DAILY_CALL_CAP", "100"))   # страховка расходов: максимум батч-вызовов в сутки (окно 08-24 = ~64 скана)

# ------------------------------------------------------------------------------
# 12. GEMINI-ВЫХОД (sm_live.review_exits): ИИ пересматривает ОТКРЫТЫЕ позиции каждые GEMINI_EXIT_INTERVAL_MIN минут (40) и может закрыть раньше TP1/стопа.
# Как в TG ("они закрывают позицию раньше"). ИИ только ЗАКРЫВАЕТ раньше; стоп/TP1/TTL/сейф остаются как страховка, ИИ их не отодвигает.
# ИИ недоступен -> ничего не происходит, позиция живёт по правилам. Каждое решение (и HOLD, и CLOSE) пишется в GEMINI_EXIT_LOG_FILE.
# ------------------------------------------------------------------------------
GEMINI_EXIT_ENABLED = os.getenv("GEMINI_EXIT_ENABLED_V6", "false").lower() == "true"
GEMINI_EXIT_INTERVAL_MIN = int(os.getenv("GEMINI_EXIT_INTERVAL_MIN", "40"))    # как часто ИИ пересматривает открытые позиции (минуты)
GEMINI_EXIT_MAX_P = float(os.getenv("GEMINI_EXIT_MAX_P", "0.35"))              # закрыть, только если ИИ сказал CLOSE И p(TP1 раньше стопа) <= порога
GEMINI_EXIT_MIN_AGE_MIN = int(os.getenv("GEMINI_EXIT_MIN_AGE_MIN", "15"))      # не трогать позицию моложе N минут (даём пережить первый ретест)
GEMINI_EXIT_MAX_POSITIONS = int(os.getenv("GEMINI_EXIT_MAX_POSITIONS", "20"))  # макс. позиций в одном батч-запросе
GEMINI_EXIT_DAILY_CALL_CAP = int(os.getenv("GEMINI_EXIT_DAILY_CALL_CAP", "40"))   # позиции живут 24/7 -> при интервале 40 мин это максимум 36 проверок в сутки
GEMINI_EXIT_LOG_FILE = os.getenv("GEMINI_EXIT_LOG_FILE", "sm_exit_ai_log.csv")
