import os
import json
import math
import re
import time
import threading
from datetime import datetime, timezone, timedelta
import requests
from typing import Dict, List, Any, Optional, Tuple
import config
import v23_meta
from obsidian_vault import obsidian_vault

try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

PORTFOLIO_FILE = "portfolio.json"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def resolve_pnl_timezone(tz_name: str = "Europe/Kyiv", fallback_utc_offset: float = 2.0):
    """Возвращает объект tzinfo для группировки сделок по календарным дням."""
    if str(tz_name or "").strip().upper() == "UTC":
        return timezone.utc
    if ZoneInfo is not None and tz_name:
        try:
            return ZoneInfo(tz_name)
        except Exception:
            pass
    return timezone(timedelta(hours=float(fallback_utc_offset)))


def compute_daily_pnl_stats(
    trade_history: List[Dict[str, Any]],
    initial_balance: float = 20.0,
    tz_name: str = "Europe/Kyiv",
    fallback_utc_offset: float = 2.0,
) -> Dict[str, Any]:
    """Группирует закрытые сделки по календарным дням (зелёные/красные дни, % к балансу, винрейт, серии)."""
    tz = resolve_pnl_timezone(tz_name=tz_name, fallback_utc_offset=fallback_utc_offset)
    grouped: Dict[str, Dict[str, Any]] = {}

    for tr in trade_history or []:
        if not isinstance(tr, dict):
            continue
        date_key: Optional[str] = None
        ts_raw = tr.get("closed_at_ts")
        if ts_raw is not None:
            try:
                ts_val = float(ts_raw)
                if math.isfinite(ts_val) and ts_val > 0:
                    date_key = datetime.fromtimestamp(ts_val, tz).strftime("%Y-%m-%d")
            except (TypeError, ValueError, OverflowError, OSError):
                date_key = None
        if not date_key:
            closed_s = str(tr.get("closed_at") or "").strip()[:10]
            if _DATE_RE.match(closed_s):
                date_key = closed_s
        if not date_key:
            continue

        try:
            pnl = float(tr.get("realized_pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            pnl = 0.0
        if not math.isfinite(pnl):
            pnl = 0.0
        sym = str(tr.get("symbol") or "N/A")

        bucket = grouped.get(date_key)
        if bucket is None:
            bucket = {
                "raw_pnl": 0.0,
                "trades": 0,
                "wins": 0,
                "losses": 0,
                "flat": 0,
                "best_trade": (sym, pnl),
                "worst_trade": (sym, pnl),
                "trade_items": [],
            }
            grouped[date_key] = bucket

        bucket["raw_pnl"] += pnl
        bucket["trades"] += 1
        if pnl > 0:
            bucket["wins"] += 1
        elif pnl < 0:
            bucket["losses"] += 1
        else:
            bucket["flat"] += 1
        if pnl > bucket["best_trade"][1]:
            bucket["best_trade"] = (sym, pnl)
        if pnl < bucket["worst_trade"][1]:
            bucket["worst_trade"] = (sym, pnl)
        bucket["trade_items"].append(tr)

    running_eq = float(initial_balance if initial_balance and initial_balance > 0 else 20.0)
    days: List[Dict[str, Any]] = []
    days_by_date: Dict[str, Dict[str, Any]] = {}

    for date_key in sorted(grouped.keys()):
        b = grouped[date_key]
        raw_pnl = b["raw_pnl"]
        start_equity = round(running_eq, 2)
        pnl_usd = round(raw_pnl, 2)
        pnl_pct = round((pnl_usd / max(running_eq, 1.0)) * 100.0, 2)
        running_eq = max(0.0, running_eq + raw_pnl)
        end_equity = round(running_eq, 2)
        status = "green" if pnl_usd > 0 else ("red" if pnl_usd < 0 else "flat")
        trades = b["trades"]
        win_rate = round((b["wins"] / trades) * 100.0, 1) if trades > 0 else 0.0

        day_obj = {
            "date": date_key,
            "month": date_key[:7],
            "pnl_usd": pnl_usd,
            "pnl_pct": pnl_pct,
            "trades": trades,
            "wins": b["wins"],
            "losses": b["losses"],
            "flat": b["flat"],
            "win_rate": win_rate,
            "start_equity": start_equity,
            "end_equity": end_equity,
            "status": status,
            "best_trade": (b["best_trade"][0], round(b["best_trade"][1], 2)),
            "worst_trade": (b["worst_trade"][0], round(b["worst_trade"][1], 2)),
            "trade_items": b["trade_items"],
        }
        days.append(day_obj)
        days_by_date[date_key] = day_obj

    green_days = sum(1 for d in days if d["status"] == "green")
    red_days = sum(1 for d in days if d["status"] == "red")
    flat_days = sum(1 for d in days if d["status"] == "flat")
    decided_days = green_days + red_days
    day_win_rate = round((green_days / decided_days) * 100.0, 1) if decided_days > 0 else 0.0
    total_pnl = round(sum(d["pnl_usd"] for d in days), 2)

    best_day_obj = max(days, key=lambda d: d["pnl_usd"]) if days else None
    worst_day_obj = min(days, key=lambda d: d["pnl_usd"]) if days else None
    best_day = {"date": best_day_obj["date"], "pnl_usd": best_day_obj["pnl_usd"]} if best_day_obj else None
    worst_day = {"date": worst_day_obj["date"], "pnl_usd": worst_day_obj["pnl_usd"]} if worst_day_obj else None

    non_flat = [d for d in days if d["status"] in ("green", "red")]
    if non_flat:
        streak_type: Optional[str] = non_flat[-1]["status"]
        streak_len = 0
        for d in reversed(non_flat):
            if d["status"] == streak_type:
                streak_len += 1
            else:
                break
    else:
        streak_type = "flat" if days else None
        streak_len = len(days) if days else 0

    return {
        "days": days,
        "days_by_date": days_by_date,
        "months": sorted({d["month"] for d in days}, reverse=True),
        "summary": {
            "green_days": green_days,
            "red_days": red_days,
            "flat_days": flat_days,
            "total_days": len(days),
            "day_win_rate": day_win_rate,
            "total_pnl": total_pnl,
            "best_day": best_day,
            "worst_day": worst_day,
            "current_streak_type": streak_type,
            "current_streak_len": streak_len,
        },
    }


def _is_real_recovery_win(tr: Dict[str, Any], min_r: float) -> bool:
    """True только для полноценного плюса (>= min_r * risk_usd); копеечный БУ+ не сбрасывает Anti-Chop."""
    try:
        pnl = float(tr.get("realized_pnl", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(pnl) or pnl <= 0.0:
        return False
    raw_risk = tr.get("risk_usd")
    if raw_risk is not None:
        try:
            rv = float(raw_risk)
            if math.isfinite(rv) and rv > 0.0:
                return pnl >= min_r * rv
        except (TypeError, ValueError):
            pass
    reason = str(tr.get("reason") or "")
    if "Shield(БУ+)" in reason and not any(k in reason for k in ("Lock2", "Lock3", "Trail(", "TP1", "TP2")):
        return False
    return True


def compute_anti_chop_state(
    trade_history: List[Dict[str, Any]],
    equity: float,
    peak_equity: float,
    base_risk_override: Optional[float] = None,
) -> Dict[str, Any]:
    """Двусторонний адаптивный риск Anti-Chop без зависимости от рестартов (V23: игнорирует копеечный БУ+)."""
    base_risk = float(base_risk_override) if base_risk_override is not None else float(getattr(config, "SM_RISK_PCT", 0.070))
    enabled = bool(getattr(config, "SM_ANTI_CHOP_ENABLED", True))
    mult = float(getattr(config, "SM_ANTI_CHOP_RISK_MULT", 0.75))
    ac_floor = float(getattr(config, "SM_ANTI_CHOP_MIN_RISK", 0.050))
    if base_risk_override is not None:
        ac_floor = min(ac_floor, round(base_risk * mult, 6))
    loss_thr = max(1, int(getattr(config, "SM_ANTI_CHOP_LOSS_STREAK", 2)))
    dd_thr = float(getattr(config, "SM_ANTI_CHOP_DD_PCT", 0.15))
    recover_wins = max(1, int(getattr(config, "SM_ANTI_CHOP_RECOVER_WINS", 2)))
    win_min_r = float(getattr(config, "SM_ANTI_CHOP_WIN_MIN_R", 0.50))

    consec_losses = 0
    consec_wins = 0
    streak_dir = 0
    for tr in reversed(trade_history or []):
        if not isinstance(tr, dict):
            continue
        try:
            pnl = float(tr.get("realized_pnl", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(pnl) or pnl == 0.0:
            continue
        # Копеечный выход по БУ+ (< min_r * R) не засчитываем за победу и не рвём серию стопов
        if pnl > 0.0 and not _is_real_recovery_win(tr, win_min_r):
            continue
        if streak_dir == 0:
            streak_dir = 1 if pnl > 0.0 else -1
        if streak_dir < 0:
            if pnl < 0.0:
                consec_losses += 1
            else:
                break
        else:
            if pnl > 0.0:
                consec_wins += 1
            else:
                break

    eq = max(0.0, float(equity or 0.0))
    peak = max(float(peak_equity or 0.0), eq)
    dd_pct = ((peak - eq) / peak) if peak > 0 else 0.0

    active = False
    reason = "норма"
    if enabled:
        if consec_losses >= loss_thr:
            active = True
            reason = f"{consec_losses} стопа подряд"
        elif dd_pct >= dd_thr and consec_wins < recover_wins:
            active = True
            reason = f"DD {dd_pct * 100:.1f}%"
        elif dd_pct >= dd_thr and consec_wins >= recover_wins:
            active = False
            reason = f"возврат ({consec_wins}W подряд)"

    risk_pct = round(max(ac_floor, base_risk * mult), 6) if active else base_risk
    return {
        "enabled": enabled,
        "active": active,
        "risk_pct": risk_pct,
        "base_risk_pct": base_risk,
        "consec_losses": consec_losses,
        "consec_wins": consec_wins,
        "dd_pct": dd_pct,
        "reason": reason,
    }


def compute_smart_ml_risk(
    ml_prob: Optional[float],
    anti_chop_state: Dict[str, Any],
) -> Dict[str, Any]:
    """Адаптивный сайзинг: при выключенных тирах ровный риск (7.0% ⇄ 5.25% в Anti-Chop), при включённых — тиры ML."""
    base_risk = float(anti_chop_state.get("base_risk_pct", getattr(config, "SM_RISK_PCT", 0.070)))
    tiered_on = bool(getattr(config, "SM_ML_TIERED_RISK_ENABLED", False))
    low_max = float(getattr(config, "SM_ML_TIER_LOW_MAX", 0.25))
    low_risk = float(getattr(config, "SM_ML_TIER_LOW_RISK", 0.040))
    high_min = float(getattr(config, "SM_ML_TIER_HIGH_MIN", 0.30))
    high_risk = float(getattr(config, "SM_ML_TIER_HIGH_RISK", 0.100))
    ac_mult = float(getattr(config, "SM_ANTI_CHOP_RISK_MULT", 0.75))
    ac_floor = float(getattr(config, "SM_ANTI_CHOP_MIN_RISK", 0.050))

    p_val: Optional[float] = None
    if tiered_on and ml_prob is not None:
        try:
            cand = float(ml_prob)
            if math.isfinite(cand):
                p_val = cand
        except (TypeError, ValueError):
            p_val = None

    if p_val is not None:
        if p_val < low_max:
            tier_base_risk = low_risk
            tier_tag = "ML22-25%"
        elif p_val >= high_min:
            tier_base_risk = high_risk
            tier_tag = "🚀ML>=30%"
        else:
            tier_base_risk = base_risk
            tier_tag = "ML25-30%"
    else:
        tier_base_risk = base_risk
        tier_tag = ""

    ac_active = bool(anti_chop_state.get("active", False))
    eff_risk = round(max(ac_floor, tier_base_risk * ac_mult), 6) if ac_active else round(tier_base_risk, 6)
    return {
        "risk_pct": eff_risk,
        "tier_base_risk": round(tier_base_risk, 6),
        "tier_tag": tier_tag,
        "anti_chop_active": ac_active,
        "anti_chop_reason": str(anti_chop_state.get("reason", "")),
    }

class PortfolioTracker:
    """
    Управление состоянием портфеля, открытыми позициями и статистикой воронки (Rocket Hunter Edition).
    Ключевые улучшения учета:
      - Корректный расчет Equity = Свободный Cash + Залоговая маржа в сделках + Нереализованный PnL.
      - Честный институциональный учет сделок: частичные тейки (TP1 30%, TP2 30%) сразу зачисляют деньги в Cash,
        но агрегируются в ОДНУ итоговую сделку в истории при полном закрытии позиции (без раздувания винрейта 3 к 1!).
      - Умный карантин: легкий выход по Time-Stop в околонулевой брейкивен не блокирует торговлю Circuit Breaker'ом.
    """
    def __init__(self):
        self.persist_enabled: bool = True
        self.initial_balance = config.INITIAL_BALANCE
        self.cash = self.initial_balance
        self.open_positions: Dict[str, Dict[str, Any]] = {}
        self.trade_history: List[Dict[str, Any]] = []
        self.funnel_stats: Dict[str, int] = {
            "universe": 0,
            "gate_failed": 0,
            "cooldown_blocked": 0,
            "btc_blocked": 0,
            "hard_gates": 0,
            "groq_evaluated": 0,
            "groq_skip": 0,
            "low_conf": 0,
            "passed": 0,
            "filled": 0
        }
        self.recent_evaluations: List[Dict[str, Any]] = []
        self.shadow_trades: List[Dict[str, Any]] = []
        self.live_ml_ranking: List[Dict[str, Any]] = []
        self.symbol_lockouts: Dict[str, float] = {}
        self.consecutive_losses: int = 0
        self.daily_losses_count: int = 0
        self.daily_loss_day: str = time.strftime('%Y-%m-%d', time.gmtime())
        self.pause_until: float = 0.0
        self.is_paused = False
        self.current_leverage = getattr(config, "LEVERAGE", 12)
        self.peak_equity = float(self.initial_balance)
        self.v23_meta: Dict[str, Any] = v23_meta.default_v23_state(self.initial_balance)
        self.last_universe_count: int = 0
        self.btc_regime_str = "🟡 Анализ рынка BTC..."
        self.last_scan_str = "Ожидание..."
        self.load()

    def reset_v23_meta(self, cap: float):
        """Сбрасывает карманы и теневые трекеры V23 к стартовому балансу."""
        self.v23_meta = v23_meta.default_v23_state(cap)

    def export_state_dict(self) -> Dict[str, Any]:
        """Собирает полное состояние портфеля в словарь для сохранения или скачивания бэкапа."""
        return {
            "cash": round(self.cash, 4),
            "initial_balance": self.initial_balance,
            "current_leverage": self.current_leverage,
            "open_positions": self.open_positions,
            "trade_history": self.trade_history[-2000:],
            "funnel_stats": self.funnel_stats,
            "recent_evaluations": self.recent_evaluations[-30:],
            "shadow_trades": self.shadow_trades[-50:],
            "symbol_lockouts": self.symbol_lockouts,
            "consecutive_losses": self.consecutive_losses,
            "daily_losses_count": self.daily_losses_count,
            "daily_loss_day": self.daily_loss_day,
            "pause_until": self.pause_until,
            "is_paused": self.is_paused,
            "peak_equity": getattr(self, "peak_equity", self.cash),
            "v23_meta": getattr(self, "v23_meta", v23_meta.default_v23_state(self.initial_balance)),
            "last_updated": time.time(),
        }

    def export_state_json(self) -> str:
        """Возвращает JSON-бэкап портфеля с открытыми позициями и историей."""
        return json.dumps(self.export_state_dict(), indent=2, ensure_ascii=False)

    def import_state_dict(self, state: Dict[str, Any]) -> Tuple[bool, str]:
        """Восстанавливает открытые сделки, кэш и историю из загруженного JSON-бэкапа."""
        if not isinstance(state, dict) or "cash" not in state:
            return False, "Неверный файл: отсутствует поле cash"
        open_pos = state.get("open_positions", {})
        if not isinstance(open_pos, dict):
            return False, "Неверный файл: некорректный формат open_positions"
        try:
            self.cash = float(state["cash"])
            self.initial_balance = float(state.get("initial_balance", self.initial_balance))
            raw_lev = int(state.get("current_leverage", getattr(config, "LEVERAGE", 50)))
            self.current_leverage = raw_lev if 5 <= raw_lev <= 100 else getattr(config, "LEVERAGE", 50)
            self.open_positions = open_pos
            self.trade_history = list(state.get("trade_history", []) or [])
            if isinstance(state.get("funnel_stats"), dict):
                self.funnel_stats = state["funnel_stats"]
            self.recent_evaluations = list(state.get("recent_evaluations", []) or [])
            self.shadow_trades = list(state.get("shadow_trades", []) or [])
            self.symbol_lockouts = dict(state.get("symbol_lockouts", {}) or {})
            self.consecutive_losses = int(state.get("consecutive_losses", 0) or 0)
            self.daily_losses_count = int(state.get("daily_losses_count", 0) or 0)
            self.daily_loss_day = str(state.get("daily_loss_day") or time.strftime("%Y-%m-%d", time.gmtime()))
            self.pause_until = float(state.get("pause_until", 0.0) or 0.0)
            self.is_paused = bool(state.get("is_paused", False))
            self.peak_equity = float(state.get("peak_equity", self.cash) or self.cash)
            locked_m = sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in self.open_positions.values())
            self.v23_meta = v23_meta.ensure_v23_state(state.get("v23_meta"), self.cash + locked_m)
            self.save()
            return True, f"Восстановлено {len(self.open_positions)} открытых сделок, кэш ${self.cash:.2f}"
        except Exception as e:
            return False, f"Ошибка восстановления: {type(e).__name__}: {e}"

    def save(self):
        """Сохраняет текущее состояние на диск в portfolio.json (если включена персистентность)."""
        if not getattr(self, "persist_enabled", True):
            return
        state = self.export_state_dict()
        try:
            with open(PORTFOLIO_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2, ensure_ascii=False)
        except Exception as e:
            print(f"⚠️ Ошибка сохранения portfolio.json: {e}", flush=True)

    def load(self):
        """Загружает сохраненное состояние из portfolio.json."""
        if not os.path.exists(PORTFOLIO_FILE):
            return
        try:
            with open(PORTFOLIO_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
                self.cash = float(state.get("cash", self.initial_balance))
                self.open_positions = state.get("open_positions", {})
                self.trade_history = state.get("trade_history", [])
                self.funnel_stats = state.get("funnel_stats", self.funnel_stats)
                self.recent_evaluations = state.get("recent_evaluations", [])
                self.shadow_trades = state.get("shadow_trades", [])
                self.symbol_lockouts = state.get("symbol_lockouts", {})
                self.consecutive_losses = state.get("consecutive_losses", 0)
                self.daily_losses_count = state.get("daily_losses_count", 0)
                self.daily_loss_day = state.get("daily_loss_day", time.strftime('%Y-%m-%d', time.gmtime()))
                self.pause_until = state.get("pause_until", 0.0)
                self.is_paused = state.get("is_paused", False)
                self.peak_equity = float(state.get("peak_equity", self.cash))
                if not self.open_positions and not self.trade_history:
                    self.initial_balance = float(config.INITIAL_BALANCE)
                    self.cash = float(config.INITIAL_BALANCE)
                    self.peak_equity = float(config.INITIAL_BALANCE)
                    self.v23_meta = v23_meta.default_v23_state(self.initial_balance)
                else:
                    locked_m = sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in self.open_positions.values())
                    self.v23_meta = v23_meta.ensure_v23_state(state.get("v23_meta"), self.cash + locked_m)
                if not getattr(config, "ENABLE_CIRCUIT_BREAKER", False):
                    self.pause_until = 0.0
                    self.is_paused = False
                raw_lev = int(state.get("current_leverage", getattr(config, "LEVERAGE", 50)))
                self.current_leverage = raw_lev if 5 <= raw_lev <= 100 else getattr(config, "LEVERAGE", 50)
                print(f"✅ Портфель загружен: кэш ${self.cash:.2f}, открытых позиций: {len(self.open_positions)}, плечо: {self.current_leverage}x", flush=True)
        except Exception as e:
            print(f"⚠️ Ошибка чтения portfolio.json: {e}", flush=True)

    def is_daily_limit_reached(self) -> bool:
        """Проверяет дневной лимит убыточных сделок (Circuit Breaker). Если DAILY_LOSS_LIMIT <= 0 — отключен."""
        if not getattr(config, "ENABLE_CIRCUIT_BREAKER", False):
            return False
        if getattr(self, "circuit_breaker_override", False):
            return False
        limit = int(getattr(config, "DAILY_LOSS_LIMIT", 0) or 0)
        if limit <= 0:
            return False
        today_utc = time.strftime('%Y-%m-%d', time.gmtime())
        if self.daily_loss_day != today_utc:
            self.daily_loss_day = today_utc
            self.daily_losses_count = 0
            self.save()
        return self.daily_losses_count >= limit

    def add_evaluation(self, eval_data: Dict[str, Any]):
        """Добавляет свежую оценку Groq в ленту радара."""
        self.recent_evaluations.insert(0, eval_data)
        if len(self.recent_evaluations) > 50:
            self.recent_evaluations = self.recent_evaluations[:50]
        self.save()

    def update_live_ml_ranking(self, ranked_items: List[Dict[str, Any]]):
        """Обновляет живой рейтинг структурных кандидатов по оценке квантовой модели ML."""
        self.live_ml_ranking = ranked_items[:25]

    def open_position(
        self,
        symbol: str,
        side: str,
        entry_price: float,
        size_usdt: float,
        wick_sl: float,
        tp1: float,
        tp2: float,
        groq_reason: str,
        leverage: int = config.LEVERAGE,
        atr_pct: float = 0.006,
        risk_usd: float = 0.50,
        exit_plan: Optional[Dict[str, Any]] = None,
        tp3: Optional[float] = None,
        live_meta: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Открывает новую позицию с параметрами структурного стопа и ATR для Chandelier-трейлинга."""
        if symbol in self.open_positions:
            return False
        at_risk_cnt = sum(1 for p in self.open_positions.values() if not (p.get("tp1_hit", False) or p.get("breakeven_set", False)))
        max_total = config.MAX_CONCURRENT_POSITIONS + int(getattr(config, "MAX_RISK_FREE_RUNNERS", 2))
        if at_risk_cnt >= config.MAX_CONCURRENT_POSITIONS or len(self.open_positions) >= max_total:
            return False
        if self.cash < size_usdt or size_usdt <= 0:
            return False

        margin_usdt = round(size_usdt, 4)
        notional_value = round(margin_usdt * leverage, 4)
        coins_qty = round(notional_value / max(entry_price, 1e-9), 6)
        _is_sm = str((exit_plan or {}).get("profile", "")).startswith("SMART_MONEY_TG")
        _sl_floor = float(getattr(config, "SM_SL_MIN", 0.02)) if _is_sm else config.STOP_LOSS_MIN_PCT
        risk_dist = max(abs(entry_price - wick_sl), entry_price * _sl_floor)

        self.cash -= margin_usdt

        opened_at = time.time()

        pos = {
            "id": f"{symbol}_{int(opened_at)}",
            "symbol": symbol,
            "side": side,
            "entry_price": entry_price,
            "current_price": entry_price,
            "margin_usdt": margin_usdt,
            "initial_margin_usdt": margin_usdt,
            "notional_value": notional_value,
            "coins_qty": coins_qty,
            "leverage": leverage,
            "wick_sl": wick_sl,
            "original_sl": wick_sl,
            "risk_dist": risk_dist,
            "risk_usd": risk_usd,
            "atr_pct": atr_pct,
            "tp1": tp1,
            "tp2": tp2,
            "tp3": tp3,
            "exit_plan": exit_plan or {
                "profile": "STANDARD_3H",
                "tp1_r": float(getattr(config, "TARGET_1_R", 1.50)),
                "tp1_share": 0.45,
                "tp1_lock_r": 0.30,
                "tp2_r": 2.25,
                "tp2_share": 0.25,
                "tp2_lock_r": 1.15,
            },
            "tp1_hit": False,
            "tp2_hit": False,
            "breakeven_set": False,
            "highest_price": entry_price,
            "lowest_price": entry_price,
            "mfe_at_ts": opened_at,
            "unrealized_pnl": 0.0,
            "pnl_pct": 0.0,
            "realized_pnl_accum": 0.0,
            "gross_pnl_accum": 0.0,
            "fees_accum": 0.0,
            "weighted_exit_num": 0.0,
            "weighted_exit_den": 0.0,
            "partial_notes": [],
            "groq_reason": groq_reason,
            "opened_at": opened_at,
            "opened_at_str": time.strftime("%Y-%m-%d %H:%M:%S")
        }
        if isinstance(live_meta, dict) and live_meta:
            pos.update(live_meta)

        self.open_positions[symbol] = pos
        self.funnel_stats["filled"] += 1
        self.save()

        try:
            obsidian_vault.log_trade_entry({
                "symbol": symbol,
                "side": side,
                "entry_price": entry_price,
                "stop_loss": wick_sl,
                "tp1": tp1,
                "tp2": tp2,
                "margin": margin_usdt,
                "leverage": leverage,
                "reason": groq_reason
            })
        except Exception as e:
            print(f"⚠️ [Obsidian Log Error] {e}", flush=True)

        self._send_telegram_async(
            f"🚀 *ROCKET OPEN: {side} {symbol}* ({leverage}x)\n"
            f"• Вход: `${entry_price}` | Маржа: `${margin_usdt:.2f}` (Риск 1R: `${risk_usd:.2f}`)\n"
            f"• SL: `${wick_sl}` | TP1: `${tp1}` | TP2: `${tp2}`\n"
            f"• Тезис: _{groq_reason}_"
        )
        return True

    def _send_telegram_async(self, text: str):
        """Неблокирующая отправка уведомлений в Telegram (если настроены токен и chat_id)."""
        if not getattr(self, "persist_enabled", True) or not getattr(config, "ENABLE_TELEGRAM", False):
            return
        token = getattr(config, "TELEGRAM_BOT_TOKEN", "")
        chat_id = getattr(config, "TELEGRAM_CHAT_ID", "")
        if not token or not chat_id:
            return

        def _worker():
            try:
                requests.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
                    timeout=5
                )
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def update_leverage(self, new_leverage: int):
        """Обновляет плечо для открытых позиций."""
        for symbol, pos in self.open_positions.items():
            pos["leverage"] = new_leverage
            pos["notional_value"] = round(pos["margin_usdt"] * new_leverage, 2)
            pos["coins_qty"] = round(pos["notional_value"] / max(pos["entry_price"], 1e-9), 6)

            entry = pos["entry_price"]
            cur_price = pos.get("current_price", entry)
            raw_pct = (cur_price - entry) / entry if pos["side"] == "LONG" else (entry - cur_price) / entry
            pos["pnl_pct"] = round(raw_pct * new_leverage * 100, 2)
            pos["unrealized_pnl"] = round(pos["margin_usdt"] * (raw_pct * new_leverage), 3)
        self.save()

    @staticmethod
    def update_position_extremes(
        pos: Dict[str, Any],
        high_px: float,
        low_px: Optional[float] = None,
        now_ts: Optional[float] = None,
    ) -> bool:
        """Обновляет highest_price/lowest_price и сдвигает mfe_at_ts строго при новом благоприятном экстремуме (MFE)."""
        ts = float(now_ts if now_ts is not None else time.time())
        entry = float(pos.get("entry_price") or high_px or 0.0)
        side = str(pos.get("side", "LONG") or "LONG")
        pos.setdefault("mfe_at_ts", float(pos.get("opened_at", ts)))
        lo_px = high_px if low_px is None else low_px
        prev_hi = float(pos.get("highest_price", entry) or entry)
        prev_lo = float(pos.get("lowest_price", entry) or entry)
        mfe_updated = False
        if high_px and high_px > 0 and high_px > prev_hi:
            pos["highest_price"] = float(high_px)
            if side == "LONG":
                pos["mfe_at_ts"] = ts
                mfe_updated = True
        if lo_px and lo_px > 0 and lo_px < prev_lo:
            pos["lowest_price"] = float(lo_px)
            if side != "LONG":
                pos["mfe_at_ts"] = ts
                mfe_updated = True
        return mfe_updated

    def update_position_prices(self, price_map: Dict[str, float]):
        """Обновляет текущие цены открытых позиций, экстремумы MFE и чистый нереализованный PnL."""
        now_ts = time.time()
        for symbol, pos in list(self.open_positions.items()):
            cur_price = price_map.get(symbol)
            if not cur_price or cur_price <= 0:
                continue

            pos["current_price"] = cur_price
            entry = pos["entry_price"]
            lev = pos["leverage"]

            self.update_position_extremes(pos, cur_price, cur_price, now_ts=now_ts)

            if pos["side"] == "LONG":
                raw_pct = (cur_price - entry) / entry
            else:
                raw_pct = (entry - cur_price) / entry

            gross_unrealized = pos["margin_usdt"] * (raw_pct * lev)
            # В живом нереализованном PnL учитываем только уже уплаченную комиссию входа (0.05% Taker, как на бирже),
            # не вычитая заранее будущую комиссию закрытия и проскальзывание (при закрытии close_position честно спишет все 0.12%).
            est_fees = pos["margin_usdt"] * lev * 0.0005
            net_unrealized = gross_unrealized - est_fees
            pos["pnl_pct"] = round((net_unrealized / max(pos["margin_usdt"], 1e-9)) * 100, 2)
            pos["unrealized_pnl"] = round(net_unrealized, 3)

    def close_position(self, symbol: str, exit_price: float, reason: str, partial_pct: float = 1.0):
        """
        Закрывает позицию (частично на TP1/TP2 или полностью).
        Частичные фиксации мгновенно возвращают маржу и прибыль в Cash, а итоговая запись
        в trade_history создается как ЕДИНАЯ консолидированная сделка при окончательном выходе!
        """
        if symbol not in self.open_positions:
            return

        pos = self.open_positions[symbol]
        lev = pos["leverage"]
        entry = pos["entry_price"]

        if pos["side"] == "LONG":
            raw_pct = (exit_price - entry) / entry
        else:
            raw_pct = (entry - exit_price) / entry

        partial_pct = min(max(partial_pct, 0.01), 1.0)
        closed_margin = pos["margin_usdt"] * partial_pct
        gross_pnl = closed_margin * (raw_pct * lev)

        # Честный учет комиссий и проскальзывания (0.06% на вход + 0.06% на выход = 0.12% от закрываемого номинала)
        notional_entry = closed_margin * lev
        notional_exit = (pos["coins_qty"] * partial_pct) * exit_price
        fees_and_slippage = round((notional_entry * 0.0006) + (notional_exit * 0.0006), 4)

        realized_pnl = round(gross_pnl - fees_and_slippage, 4)
        return_to_cash = round(closed_margin + realized_pnl, 4)
        # Честный Cross Margin учет: если убыток по широкому стопу превысил залог сделки (напр. -$4.50 при марже $3.00),
        # разница (-$1.50) честно списывается со свободного кэша портфеля, 1-в-1 как на фьючерсах Binance/Bybit!
        self.cash = round(max(0.0, self.cash + return_to_cash), 4)

        # Накапливаем финансовый итог внутри позиции
        pos["realized_pnl_accum"] = pos.get("realized_pnl_accum", 0.0) + realized_pnl
        pos["gross_pnl_accum"] = pos.get("gross_pnl_accum", 0.0) + gross_pnl
        pos["fees_accum"] = pos.get("fees_accum", 0.0) + fees_and_slippage
        pos["weighted_exit_num"] = pos.get("weighted_exit_num", 0.0) + (closed_margin * exit_price)
        pos["weighted_exit_den"] = pos.get("weighted_exit_den", 0.0) + closed_margin

        # ЧАСТИЧНОЕ ЗАКРЫТИЕ (TP1 / TP2): оставляем позицию открытой для ранера!
        if partial_pct < 0.99:
            pos["margin_usdt"] = round(max(pos["margin_usdt"] - closed_margin, 0.0001), 4)
            pos["notional_value"] = round(pos["margin_usdt"] * lev, 4)
            pos["coins_qty"] = round(pos["coins_qty"] * (1.0 - partial_pct), 6)

            init_pct = int(round((closed_margin / max(pos.get("initial_margin_usdt", closed_margin), 1e-9)) * 100))
            short_tag = f"TP1({init_pct}%)" if "TP1" in reason else (f"TP2({init_pct}%)" if "TP2" in reason else f"Part({init_pct}%)")
            notes = pos.setdefault("partial_notes", [])
            notes.append(short_tag)

            if realized_pnl > 0 or "TP" in reason:
                self.consecutive_losses = 0

            self.save()
            slice_roi = round((realized_pnl / max(closed_margin, 1e-9)) * 100, 1)
            print(
                f"🎯 [PARTIAL FILL] {symbol} по ${exit_price:.4f} | Зафиксировано в кэш: ${realized_pnl:+.2f} ({slice_roi:+.1f}%) | "
                f"В ранере осталось маржи: ${pos['margin_usdt']:.2f} | {reason}",
                flush=True
            )
            return

        # ПОЛНОЕ (ФИНАЛЬНОЕ) ЗАКРЫТИЕ ПОЗИЦИИ -> 1 СДЕЛКА В СТАТИСТИКЕ!
        initial_mg = max(pos.get("initial_margin_usdt", closed_margin), 1e-9)
        total_realized = round(pos["realized_pnl_accum"], 3)
        total_gross = round(pos["gross_pnl_accum"], 3)
        total_fees = round(pos["fees_accum"], 4)
        w_den = max(pos.get("weighted_exit_den", closed_margin), 1e-9)
        blended_exit = config.round_price(pos.get("weighted_exit_num", closed_margin * exit_price) / w_den)
        total_roi_pct = round((total_realized / initial_mg) * 100, 2)

        notes = pos.get("partial_notes", [])
        full_reason = f"{' + '.join(notes)} ➔ {reason}" if notes else reason

        trade_record = {
            "symbol": symbol,
            "side": pos["side"],
            "entry_price": entry,
            "exit_price": blended_exit,
            "last_exit_price": exit_price,
            "margin_usdt": round(initial_mg, 2),
            "initial_margin_usdt": round(initial_mg, 2),
            "partial_pct": 1.0,
            "leverage": lev,
            "gross_pnl": total_gross,
            "fees_paid": total_fees,
            "realized_pnl": total_realized,
            "roi_pct": total_roi_pct,
            "reason": full_reason,
            "opened_at": pos["opened_at_str"],
            "closed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "closed_at_ts": time.time(),
            "duration_sec": int(time.time() - pos["opened_at"]),
            "live_mode": bool(pos.get("live_mode", False)),
            "is_calm": bool(pos.get("is_calm", False)),
            "risk_usd": round(float(pos.get("risk_usd", 0.0) or 0.0), 3),
            "engine_tag": str(pos.get("engine_tag") or ("calm" if pos.get("is_calm") else "v22")),
        }
        self.trade_history.append(trade_record)
        del self.open_positions[symbol]
        if (
            bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))
            and hasattr(self, "v23_meta")
            and isinstance(self.v23_meta, dict)
            and trade_record["engine_tag"] in v23_meta.ENGINES
        ):
            v23_meta.credit_sleeve_pnl(self.v23_meta, trade_record["engine_tag"], total_realized)

        # Умная защита от тильта и серийных убытков:
        # Околонулевой/TTL выход не считается за аварийный стоп-лосс,
        # а реальный полный стоп (~>=1.5% депо или Structural Stop) активирует 90-мин карантин монеты!
        full_stop_usd = max(0.20, self.get_portfolio_summary()["equity"] * 0.015)
        is_non_stop_exit = ("Time-Stop" in full_reason) or ("TTL" in full_reason) or ("Cleanup" in full_reason)
        is_full_stop = ("Structural Stop" in full_reason) or ((not is_non_stop_exit) and (total_realized <= -full_stop_usd))
        
        if is_full_stop:
            self.consecutive_losses += 1
            today_utc = time.strftime('%Y-%m-%d', time.gmtime())
            if self.daily_loss_day != today_utc:
                self.daily_loss_day = today_utc
                self.daily_losses_count = 0
            self.daily_losses_count += 1
            self.circuit_breaker_override = False

            # Карантин после полного стопа (120 мин по умолчанию): защищает от повторного входа в запиленную монету,
            # но не блокирует монету на весь день, если позже начнется новая волна.
            q_mins = int(getattr(config, "LOSS_SYMBOL_QUARANTINE_MINUTES", 120))
            self.symbol_lockouts[symbol] = time.time() + (q_mins * 60)
            _d_lim = int(getattr(config, "DAILY_LOSS_LIMIT", 0) or 0)
            _d_lim_str = f"Дневных стопов: {self.daily_losses_count}/{_d_lim}" if _d_lim > 0 else f"Стоп #{self.daily_losses_count} за день (дневной лимит выкл)"
            print(
                f"🔒 [КАРАНТИН] {symbol} после полного стопа ${total_realized:+.2f}. ({_d_lim_str})",
                flush=True
            )

            if getattr(config, "ENABLE_CIRCUIT_BREAKER", False):
                if self.is_daily_limit_reached():
                    print(f"🛑 [CIRCUIT BREAKER] Дневной лимит ({config.DAILY_LOSS_LIMIT} стопа) достигнут! Защита капитала до завтра.", flush=True)

                max_streak = getattr(config, "MAX_CONSECUTIVE_LOSSES", 2)
                if self.consecutive_losses >= max_streak:
                    pause_sec = getattr(config, "CONSECUTIVE_LOSS_PAUSE_SECONDS", 2700)
                    if pause_sec > 0:
                        self.pause_until = time.time() + pause_sec
                        print(f"🛑 [CIRCUIT BREAKER] {self.consecutive_losses} стопа подряд! Пауза на {pause_sec // 60} мин.", flush=True)
            else:
                self.pause_until = 0.0
        elif total_realized <= -0.08:
            # Промежуточный минус: 30 минут карантина на монету
            self.symbol_lockouts[symbol] = time.time() + (30 * 60)
        elif total_realized <= 0.0:
            # Легкий околонулевой скретч / Time-Stop: 10 минут паузы только по этой монете
            self.symbol_lockouts[symbol] = time.time() + (10 * 60)
        else:
            self.consecutive_losses = 0

        self.save()

        try:
            obsidian_vault.log_trade_exit({
                "symbol": symbol,
                "side": pos["side"],
                "entry_price": entry,
                "exit_price": blended_exit,
                "realized_pnl": total_realized,
                "realized_pnl_pct": total_roi_pct,
                "exit_reason": full_reason
            })
        except Exception as e:
            print(f"⚠️ [Obsidian Exit Log Error] {e}", flush=True)

        print(
            f"🏁 [POSITION CLOSED] {symbol} (средний выход ${blended_exit:.4f}) | "
            f"Итоговый PnL: ${total_realized:+.2f} ({total_roi_pct:+.1f}%) | {full_reason}",
            flush=True
        )
        self._send_telegram_async(
            f"🏁 *POSITION CLOSED: {pos['side']} {symbol}*\n"
            f"• Итоговый PnL: `{total_realized:+.2f} USDT` (`{total_roi_pct:+.1f}%`)\n"
            f"• Вход: `${entry}` ➔ Средний выход: `${blended_exit}`\n"
            f"• Причина: _{full_reason}_"
        )

    def close_all(self, reason: str = "Ручное закрытие (Panic Close)"):
        """Экстренно закрывает все открытые позиции."""
        for symbol, pos in list(self.open_positions.items()):
            self.close_position(symbol, pos.get("current_price", pos["entry_price"]), reason, partial_pct=1.0)

    def reset_daily_loss(self):
        """Сбрасывает блокировку Circuit Breaker по запросу пользователя."""
        self.circuit_breaker_override = True
        self.daily_losses_count = 0
        self.consecutive_losses = 0
        self.pause_until = 0.0
        self.save()
        print("🔓 [CIRCUIT BREAKER] Блокировка снята пользователем. Торговля разблокирована!", flush=True)

    def get_daily_loss(self) -> float:
        """Суммарный убыток за сегодня в USD."""
        if getattr(self, "circuit_breaker_override", False):
            return 0.0
        today_str = time.strftime("%Y-%m-%d")
        is_live_cfg = (not getattr(config, "PAPER_TRADING", True)) and bool(getattr(config, "SM_ALLOW_LIVE", False))
        daily_losses = [
            abs(t["realized_pnl"])
            for t in self.trade_history
            if t.get("closed_at", "").startswith(today_str)
            and t["realized_pnl"] < 0
            and ((not is_live_cfg) or bool(t.get("live_mode", False)))
        ]
        return round(sum(daily_losses), 2)

    def update_shadow_outcomes(self, shadow_data: Dict[str, Any]):
        """Отслеживает MFE/MAE отклонённых сетапов в Shadow Tracker."""
        now = time.time()
        for item in self.shadow_trades:
            sym = item.get("symbol")
            rej_p = item.get("rejected_at_price", 0.0)
            if not sym or rej_p <= 0 or sym not in shadow_data:
                continue

            val = shadow_data[sym]
            if isinstance(val, dict):
                cur_p = val.get("current", rej_p)
                max_h = val.get("high", cur_p)
                min_l = val.get("low", cur_p)
            else:
                cur_p = float(val)
                max_h = cur_p
                min_l = cur_p

            side = item.get("side", "LONG")
            ts = item.get("timestamp", now)
            elapsed_min = int((now - ts) / 60)
            item["elapsed_min"] = elapsed_min

            if side == "LONG":
                cur_delta = (cur_p - rej_p) / rej_p * 100.0
                peak_favorable = (max_h - rej_p) / rej_p * 100.0
                peak_adverse = (min_l - rej_p) / rej_p * 100.0
            else:
                cur_delta = (rej_p - cur_p) / rej_p * 100.0
                peak_favorable = (rej_p - min_l) / rej_p * 100.0
                peak_adverse = (rej_p - max_h) / rej_p * 100.0

            item["current_price"] = cur_p
            item["price_change_pct"] = round(cur_delta, 2)
            item["max_profit_pct"] = round(max(item.get("max_profit_pct", 0.0), peak_favorable), 2)
            item["max_loss_pct"] = round(min(item.get("max_loss_pct", 0.0), peak_adverse), 2)

            if elapsed_min >= 10 and "change_15m_pct" not in item:
                item["change_15m_pct"] = round(cur_delta, 2)
            if elapsed_min >= 50 and "change_1h_pct" not in item:
                item["change_1h_pct"] = round(cur_delta, 2)
            if elapsed_min >= 110 and "change_2h_pct" not in item:
                item["change_2h_pct"] = round(cur_delta, 2)
            if elapsed_min >= 170 and "change_3h_pct" not in item:
                item["change_3h_pct"] = round(cur_delta, 2)
            if elapsed_min >= 230 and "change_4h_pct" not in item:
                item["change_4h_pct"] = round(cur_delta, 2)
            if elapsed_min >= 290 and "change_5h_pct" not in item:
                item["change_5h_pct"] = round(cur_delta, 2)

            if item["max_loss_pct"] <= -1.0:
                item["outcome"] = f"🛡️ Спас от стопа ({item['max_loss_pct']:.2f}%)"
            elif item["max_profit_pct"] >= 2.0:
                item["outcome"] = f"⚠️ Упущена ракета (пик {item['max_profit_pct']:+.2f}%)"
            elif cur_delta <= -0.4:
                item["outcome"] = f"🛡️ Спас от минуса ({cur_delta:+.2f}%)"
            else:
                item["outcome"] = f"⚖️ Флэт (пик: {item['max_profit_pct']:+.2f}%, спад: {item['max_loss_pct']:.2f}%)"

        self.save()

    def get_shadow_stats(self) -> Dict[str, Any]:
        total = len(self.shadow_trades)
        if total == 0:
            return {"total": 0, "saved": 0, "missed": 0, "flat": 0, "accuracy": 0.0}

        saved = sum(1 for t in self.shadow_trades if t.get("max_loss_pct", 0) <= -1.0 or t.get("price_change_pct", 0) <= -0.4)
        missed = sum(1 for t in self.shadow_trades if t.get("max_profit_pct", 0) >= 2.0 and t.get("max_loss_pct", 0) > -1.0)
        flat = total - saved - missed
        decided = saved + missed
        acc = round((saved / decided * 100), 1) if decided > 0 else 100.0

        return {
            "total": total,
            "saved": saved,
            "missed": missed,
            "flat": flat,
            "accuracy": acc
        }

    def get_daily_pnl_stats(self, tz_name: str = "Europe/Kyiv", fallback_utc_offset: float = 2.0) -> Dict[str, Any]:
        """Агрегированная статистика закрытых сделок по дням для календаря и таблицы доходности."""
        return compute_daily_pnl_stats(
            self.trade_history,
            self.initial_balance,
            tz_name=tz_name,
            fallback_utc_offset=fallback_utc_offset,
        )

    def get_anti_chop_state(self, calm_only: bool = False, engine_tag: Optional[str] = None) -> Dict[str, Any]:
        """Рассчитывает текущее состояние двустороннего Anti-Chop риска без зависимости от рестартов."""
        summary = self.get_portfolio_summary()
        eq = float(summary.get("equity", self.cash))
        realized_eq = float(summary.get("realized_equity", eq))
        peak = max(float(getattr(self, "peak_equity", realized_eq) or realized_eq), realized_eq)
        base_override: Optional[float] = None
        v23_on = bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))
        v24_on = (not v23_on) and bool(getattr(config, "SM_V24_UNIFIED_ENABLED", True))
        if calm_only:
            hist = [t for t in self.trade_history if isinstance(t, dict) and t.get("is_calm")]
        elif v23_on and engine_tag and engine_tag in v23_meta.ENGINES:
            hist = [
                t for t in self.trade_history
                if isinstance(t, dict) and str(t.get("engine_tag") or ("calm" if t.get("is_calm") else "v22")) == engine_tag
            ]
            v23_st = v23_meta.ensure_v23_state(getattr(self, "v23_meta", None), realized_eq)
            eq = float(v23_st["sleeve_equity"].get(engine_tag, realized_eq) or realized_eq)
            peak = max(float(v23_st["sleeve_peak"].get(engine_tag, eq) or eq), eq)
            if engine_tag == "ema200":
                base_override = float(getattr(config, "SM_V23_EMA200_RISK_PCT", 0.050))
            elif engine_tag == "swing1d":
                base_override = float(getattr(config, "SM_V23_1D_RISK_PCT", 0.060))
        elif v24_on and engine_tag in ("v22", "swing1d", "swing4h"):
            eq = realized_eq
            peak = max(float(getattr(self, "peak_equity", realized_eq) or realized_eq), realized_eq)
            if engine_tag == "v22":
                hist = [
                    t for t in self.trade_history
                    if isinstance(t, dict)
                    and not t.get("is_calm")
                    and str(t.get("engine_tag") or "v22") == "v22"
                ]
            elif engine_tag == "swing1d":
                hist = [t for t in self.trade_history if isinstance(t, dict) and str(t.get("engine_tag") or "") == "swing1d"]
                base_override = float(getattr(config, "SM_V24_1D_RISK_PCT", 0.030))
            else:
                hist = [t for t in self.trade_history if isinstance(t, dict) and str(t.get("engine_tag") or "") == "swing4h"]
                base_override = float(getattr(config, "SM_V24_4H_RISK_PCT", 0.015))
        else:
            hist = self.trade_history
        return compute_anti_chop_state(hist, eq, peak, base_risk_override=base_override)

    def get_portfolio_summary(self) -> Dict[str, Any]:
        """Возвращает агрегированную сводку (с честным учетом залоговой маржи в Equity!)."""
        locked_margin = sum(p.get("margin_usdt", 0.0) for p in self.open_positions.values())
        unrealized_sum = sum(p.get("unrealized_pnl", 0.0) for p in self.open_positions.values())
        realized_open_partials = sum(p.get("realized_pnl_accum", 0.0) for p in self.open_positions.values())
        realized_equity = round(self.cash + locked_margin, 2)
        equity = round(realized_equity + unrealized_sum, 2)
        if realized_equity > getattr(self, "peak_equity", 0.0):
            self.peak_equity = realized_equity
        total_realized_pnl = sum(t["realized_pnl"] for t in self.trade_history) + realized_open_partials

        total_trades = len(self.trade_history)
        wins = sum(1 for t in self.trade_history if t["realized_pnl"] > 0)
        win_rate = round((wins / total_trades * 100), 1) if total_trades > 0 else 0.0
        daily_loss = self.get_daily_loss()

        return {
            "cash": round(self.cash, 2),
            "locked_margin": round(locked_margin, 2),
            "realized_equity": realized_equity,
            "equity": equity,
            "unrealized_pnl": round(unrealized_sum, 2),
            "total_realized_pnl": round(total_realized_pnl, 2),
            "open_positions_count": len(self.open_positions),
            "max_positions": config.MAX_CONCURRENT_POSITIONS,
            "total_trades": total_trades,
            "wins": wins,
            "losses": total_trades - wins,
            "win_rate": win_rate,
            "daily_loss": daily_loss,
            "circuit_breaker": ((float(getattr(config, "MAX_DAILY_LOSS_USD", 0.0) or 0.0) > 0.0) and (daily_loss >= config.MAX_DAILY_LOSS_USD)) or self.is_daily_limit_reached(),
            "is_paused": self.is_paused
        }

portfolio = PortfolioTracker()
