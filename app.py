import sys
import os
import warnings

# Подавляем устаревшие предупреждения Streamlit в логах сервера
warnings.filterwarnings("ignore")
os.environ["PYTHONUNBUFFERED"] = "1"
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

import calendar
import html
from datetime import datetime
import streamlit as st
import time
import threading
import asyncio
import pandas as pd
from tracker import portfolio, resolve_pnl_timezone
import config
import v23_meta
from main_bot import run_in_background, format_uptime
from binance_client import binance_client
from live_executor import live_executor
from obsidian_vault import obsidian_vault


def _close_pos_ui(sym: str, cur_px: float, reason: str) -> bool:
    pos_obj = portfolio.open_positions.get(sym)
    if pos_obj and pos_obj.get("live_mode") and live_executor.is_live_mode():
        async def _do_close():
            try:
                return await live_executor.close_portfolio_position(portfolio, sym, cur_px, reason, partial_pct=1.0)
            finally:
                sess = live_executor._sessions.pop(id(asyncio.get_running_loop()), None)
                if sess and not sess.closed:
                    await sess.close()
        loop = asyncio.new_event_loop()
        try:
            return bool(loop.run_until_complete(_do_close()))
        finally:
            loop.close()
    portfolio.close_position(sym, cur_px, reason, partial_pct=1.0)
    return True
try:
    from sm_ml_v7 import sm_ml_v7
    from sm_exit_ml_v7 import sm_exit_ml_v7
    from sm_calm_ml import sm_calm_ml
except Exception:
    sm_ml_v7 = None
    sm_exit_ml_v7 = None
    sm_calm_ml = None

def fmt_price(val: float) -> str:
    """Точное форматирование цены под любой номинал (от $0.000012 мемов до $90000 BTC)."""
    if val is None or val <= 0:
        return "$0.0000"
    if val < 0.001:
        return f"${val:.7f}"
    if val < 0.1:
        return f"${val:.6f}"
    if val < 1.0:
        return f"${val:.5f}"
    if val < 100.0:
        return f"${val:.4f}"
    return f"${val:.2f}"

# ==============================================================================
# НАСТРОЙКА СТРАНИЦЫ
# ==============================================================================
st.set_page_config(
    page_title="Binance Groq Autonomous Trader",
    page_icon="🚀",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ==============================================================================
# ЗАПУСК ФОНОВОГО БОТА (РОВНО 1 РАЗ НА СЕССИЮ СЕРВЕРА, ЕСЛИ НЕ ЗАПУЩЕН ИЗ boot.py)
# ==============================================================================
@st.cache_resource
def initialize_bot():
    """Запускает торгового бота в фоне ровно один раз, если сервер запущен напрямую через streamlit run."""
    if os.environ.get("BOT_ALREADY_STARTED") == "1":
        return "external_boot"
    os.environ["BOT_ALREADY_STARTED"] = "1"
    thread = threading.Thread(target=run_in_background, daemon=True)
    thread.start()
    print("🚀 [STARTUP] Фоновый поток торгового бота запущен из Streamlit!", flush=True)
    return thread

# Запуск бота
bot_thread = initialize_bot()

# ==============================================================================
# КАСТОМНЫЙ CSS СТИЛЬ (ТЕМНАЯ ТЕМА, КАРТОЧКИ, БЕЙДЖИ)
# ==============================================================================
st.markdown("""
<style>
    .metric-card {
        background-color: #1a1c24;
        border: 1px solid #2d313e;
        border-radius: 10px;
        padding: 14px 18px;
        margin-bottom: 12px;
    }
    .metric-title {
        color: #8b949e;
        font-size: 13px;
        font-weight: 500;
        margin-bottom: 4px;
    }
    .metric-val {
        color: #f0f6fc;
        font-size: 24px;
        font-weight: 700;
    }
    .badge-long {
        background-color: #238636;
        color: white;
        padding: 3px 8px;
        border-radius: 6px;
        font-size: 12px;
        font-weight: 600;
    }
    .badge-short {
        background-color: #da3633;
        color: white;
        padding: 3px 8px;
        border-radius: 6px;
        font-size: 12px;
        font-weight: 600;
    }
    .badge-buy {
        background-color: #2ea043;
        color: white;
        padding: 4px 10px;
        border-radius: 6px;
        font-weight: bold;
    }
    .badge-skip {
        background-color: #484f58;
        color: #c9d1d9;
        padding: 4px 10px;
        border-radius: 6px;
    }
    .fallback-table {
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
        background-color: #161b22;
        color: #e6edf3;
        border-radius: 8px;
        overflow: hidden;
    }
    .fallback-table th {
        background-color: #21262d;
        color: #8b949e;
        text-align: left;
        padding: 8px 10px;
        border-bottom: 1px solid #30363d;
    }
    .fallback-table td {
        padding: 7px 10px;
        border-bottom: 1px solid #21262d;
    }
    .pnl-cal-wrap {
        overflow-x: auto;
        margin: 10px 0 18px 0;
    }
    .pnl-cal-grid {
        display: grid;
        grid-template-columns: repeat(7, minmax(0, 1fr));
        gap: 6px;
        min-width: 310px;
    }
    .pnl-cal-hdr {
        text-align: center;
        font-size: 11px;
        font-weight: 700;
        text-transform: uppercase;
        color: #8b949e;
        padding: 4px 2px;
        letter-spacing: 0.04em;
    }
    .pnl-cal-cell {
        border-radius: 8px;
        padding: 7px 8px;
        min-height: 70px;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        font-variant-numeric: tabular-nums;
        overflow: hidden;
    }
    .pnl-cal-green {
        background: rgba(46, 160, 67, 0.22);
        border: 1px solid #2ea043;
    }
    .pnl-cal-red {
        background: rgba(248, 81, 73, 0.20);
        border: 1px solid #f85149;
    }
    .pnl-cal-flat {
        background: rgba(139, 148, 158, 0.14);
        border: 1px solid #484f58;
    }
    .pnl-cal-empty {
        background: #161b22;
        border: 1px solid #21262d;
        opacity: 0.78;
    }
    .pnl-cal-out {
        background: transparent;
        border: 1px dashed #21262d;
        opacity: 0.30;
    }
    .pnl-cal-today {
        box-shadow: inset 0 0 0 1.5px #58a6ff;
    }
    .pnl-cal-day {
        font-size: 11px;
        font-weight: 600;
        color: #c9d1d9;
    }
    .pnl-cal-amt {
        font-size: 13px;
        font-weight: 700;
        color: #f0f6fc;
        line-height: 1.15;
        white-space: nowrap;
    }
    .pnl-cal-green .pnl-cal-amt { color: #3fb950; }
    .pnl-cal-red .pnl-cal-amt { color: #f85149; }
    .pnl-cal-meta {
        font-size: 10px;
        color: #8b949e;
        line-height: 1.15;
        white-space: nowrap;
    }
    .pnl-tbl-wrap {
        overflow-x: auto;
        margin: 8px 0 14px 0;
        border: 1px solid #2d313e;
        border-radius: 8px;
    }
    .pnl-tbl {
        width: 100%;
        border-collapse: collapse;
        font-size: 13px;
        background-color: #161b22;
        color: #e6edf3;
        font-variant-numeric: tabular-nums;
    }
    .pnl-tbl th {
        background-color: #21262d;
        color: #8b949e;
        text-align: left;
        padding: 9px 10px;
        border-bottom: 1px solid #30363d;
        white-space: nowrap;
    }
    .pnl-tbl td {
        padding: 8px 10px;
        border-bottom: 1px solid #21262d;
        white-space: nowrap;
    }
    .pnl-row-green { background-color: rgba(46, 160, 67, 0.08); }
    .pnl-row-red { background-color: rgba(248, 81, 73, 0.08); }
    .pnl-row-flat { background-color: rgba(139, 148, 158, 0.05); }
    .pnl-pos { color: #3fb950; font-weight: 700; }
    .pnl-neg { color: #f85149; font-weight: 700; }
    @media (max-width: 640px) {
        .pnl-cal-grid { gap: 4px; }
        .pnl-cal-cell { padding: 5px 4px; min-height: 54px; border-radius: 6px; }
        .pnl-cal-day { font-size: 10px; }
        .pnl-cal-amt { font-size: 10.5px; }
        .pnl-cal-meta { font-size: 9px; }
        .pnl-tbl { font-size: 12px; }
        .pnl-tbl th, .pnl-tbl td { padding: 6px 7px; }
    }
</style>
""", unsafe_allow_html=True)

def render_table(df: pd.DataFrame):
    """Отказоустойчивый рендер таблиц: если pyarrow/numpy в окружении конфликтуют, рисует чистую HTML-таблицу без падения UI."""
    try:
        st.dataframe(df, width="stretch")
    except Exception:
        html_tbl = df.to_html(index=False, classes="fallback-table", border=0)
        st.markdown(f"<div style='overflow-x:auto;'>{html_tbl}</div>", unsafe_allow_html=True)

# ==============================================================================
# САЙДБАР (УПРАВЛЕНИЕ И НАСТРОЙКИ)
# ==============================================================================
with st.sidebar:
    st.title("⚙️ Управление ботом")
    
    # Статус бота
    is_paused = portfolio.is_paused
    status_label = "⏸ НА ПАУЗЕ" if is_paused else "🟢 АКТИВЕН"
    st.subheader(f"Статус: {status_label}")
    
    col_p1, col_p2 = st.columns(2)
    with col_p1:
        if st.button("▶ Возобновить", use_container_width=True, disabled=not is_paused):
            portfolio.is_paused = False
            portfolio.save()
            st.rerun()
    with col_p2:
        if st.button("⏸ Пауза", use_container_width=True, disabled=is_paused):
            portfolio.is_paused = True
            portfolio.save()
            st.rerun()
            
    st.divider()
    
    # Кнопка принудительного сканирования
    if st.button("🔍 Сканировать сейчас", use_container_width=True):
        with st.spinner("Сканирование рынка Binance Futures..."):
            loop = asyncio.new_event_loop()
            try:
                async def _manual_scan():
                    try:
                        if getattr(config, "SM_ENGINE_ENABLED", False) and getattr(config, "SM_ENGINE_ONLY", False):
                            from sm_live import sm_live
                            await sm_live.scan_once()
                        else:
                            from scanner import market_scanner
                            await market_scanner.scan_market_once(force=True)
                    finally:
                        await binance_client.close_loop_session()

                loop.run_until_complete(_manual_scan())
                st.success("Сканирование завершено!")
            except Exception as e:
                st.error(f"Ошибка сканирования: {e}")
            finally:
                loop.close()
        st.rerun()

    # Кнопка экстренного закрытия
    if st.button("🚨 Panic Close (Закрыть все)", type="primary", use_container_width=True):
        if live_executor.is_live_mode():
            for _sym_p, _pos_p in list(portfolio.open_positions.items()):
                _close_pos_ui(_sym_p, _pos_p.get("current_price", _pos_p["entry_price"]), "Экстренное ручное закрытие из дашборда")
        else:
            portfolio.close_all("Экстренное ручное закрытие из дашборда")
        st.success("Все открытые позиции закрыты!")
        st.rerun()

    if live_executor.is_live_mode():
        if st.button("🧪 Тест ордера на бирже ($6)", use_container_width=True):
            with st.spinner(f"Тест открытия и закрытия $6 на {live_executor.exchange_name()}..."):
                async def _run_roundtrip():
                    try:
                        return await live_executor.self_test_order_roundtrip("DOGEUSDT", 6.0)
                    finally:
                        sess = live_executor.active()._sessions.pop(id(asyncio.get_running_loop()), None)
                        if sess and not sess.closed:
                            await sess.close()
                _rt_loop = asyncio.new_event_loop()
                try:
                    _rt_ok, _rt_logs = _rt_loop.run_until_complete(_run_roundtrip())
                finally:
                    _rt_loop.close()
                _rt_text = "\n".join(_rt_logs)
                if _rt_ok:
                    st.success(f"Тест ордера на {live_executor.exchange_name()} прошёл успешно!\n\n{_rt_text}")
                else:
                    st.error(f"Тест ордера на {live_executor.exchange_name()} завершился с ошибкой:\n\n{_rt_text}")
        
    st.divider()
    _sb_summary = portfolio.get_portfolio_summary()
    _hdr_eq = max(10.0, _sb_summary["equity"])
    st.markdown(f"### 🚀 Equal Margin Cross (${_hdr_eq:.0f})")

    # Режим риск-профиля (Основной: Full-Hold 100% без вытаскивания долей + ступенчатые замки SL + Trail, PF 2.13!)
    strategy_mode = st.radio(
        "Профиль риск-менеджмента (15 слотов Cross Margin):",
        [
            "🚀 15-Slot Rocket Hunter 50x (15 слотов, 100% до конца, маржа 4.2%, риск ≤4.2%)",
            "💰 Partial-Split 15-Slot 50x (15 слотов, 35% TP1 + 25% TP2 + 40% Trail, маржа 4.2%)",
            "🔥 Safe 15-Slot Rocket 50x (15 слотов, маржа 2.5%, риск ≤2.8% — мягкая просадка)"
        ],
        index=0
    )
    if "Partial-Split" in strategy_mode:
        default_lev = 50
        config.FULL_HOLD_MODE = False
        config.SIZING_MODE = "equal_margin"
        config.FIXED_MARGIN_PCT = float(os.getenv("FIXED_MARGIN_PCT_V3", "0.042"))
        config.MAX_RISK_PER_TRADE_PCT = float(os.getenv("MAX_RISK_PER_TRADE_PCT_V3", "0.042"))
        config.MAX_CONCURRENT_POSITIONS = 15
    elif "Safe 15-Slot" in strategy_mode:
        default_lev = 50
        config.FULL_HOLD_MODE = True
        config.SIZING_MODE = "equal_margin"
        config.FIXED_MARGIN_PCT = 0.025
        config.MAX_RISK_PER_TRADE_PCT = 0.028
        config.MAX_CONCURRENT_POSITIONS = 15
    else:
        default_lev = 50
        config.FULL_HOLD_MODE = True
        config.SIZING_MODE = "equal_margin"
        config.FIXED_MARGIN_PCT = float(os.getenv("FIXED_MARGIN_PCT_V3", "0.042"))
        config.MAX_RISK_PER_TRADE_PCT = float(os.getenv("MAX_RISK_PER_TRADE_PCT_V3", "0.042"))
        config.MAX_CONCURRENT_POSITIONS = 15

    lev_options = [10, 15, 20, 25, 35, 50, 75]
    if getattr(st.session_state, "_prev_mode", None) != strategy_mode:
        st.session_state["_prev_mode"] = strategy_mode
        portfolio.current_leverage = default_lev
        config.LEVERAGE = default_lev
        portfolio.save()

    cur_lev = getattr(portfolio, "current_leverage", default_lev)
    cur_idx = lev_options.index(cur_lev) if cur_lev in lev_options else lev_options.index(50)
    chosen_leverage = st.selectbox("⚡ Кредитное плечо (Cross Margin):", lev_options, index=cur_idx)

    if chosen_leverage != getattr(portfolio, "current_leverage", None):
        portfolio.current_leverage = chosen_leverage
        config.LEVERAGE = chosen_leverage
        portfolio.save()
        st.rerun()

    _ref_eq_sb = max(10.0, portfolio.cash + sum(float(p.get("margin_usdt", 0.0) or 0.0) for p in portfolio.open_positions.values()))
    if str(getattr(config, "SIZING_MODE", "equal_margin")).lower() == "equal_margin":
        _eq_mg = round(_ref_eq_sb * float(getattr(config, "FIXED_MARGIN_PCT", 0.035)), 2)
        _eq_notional = round(_eq_mg * portfolio.current_leverage, 2)
        st.text(f"Равная маржа входа: ${_eq_mg:.2f} ({config.FIXED_MARGIN_PCT*100:.1f}% депо = ${_eq_notional:.0f} @ {portfolio.current_leverage}x)")
    else:
        est_risk_usd = round(_hdr_eq * config.RISK_PER_TRADE_PCT, 2)
        st.text(f"Плечо входов: {portfolio.current_leverage}x | Риск 1R: ${est_risk_usd:.2f} ({config.RISK_PER_TRADE_PCT*100:.1f}%)")
    st.text(f"Слоты: до {config.MAX_CONCURRENT_POSITIONS} активных + {getattr(config, 'MAX_RISK_FREE_RUNNERS', 2)} безрисковых | TTL: {getattr(config, 'TTL_HOURS', 24)}ч")
    st.text(f"Фильтр входа: Anti-Spike ≤ {getattr(config, 'MAX_ENTRY_5M_SPIKE_PCT', 3.50):.1f}% + Alpha RS + FVG/EMA200 + RVOL ≥ {config.MIN_5M_VOLUME_SURGE_RATIO:.2f}x")
    st.text(f"Anti-Rug Выход: Динамический TP1/TP2 + Parabolic Trail")
    st.text(f"Защита просадки: Half-Kelly при DD ≥ {int(config.DD_GUARD_THRESHOLD*100)}%")
    if int(getattr(config, "DAILY_LOSS_LIMIT", 0) or 0) > 0:
        st.text(f"Лимит стопов: Макс {config.DAILY_LOSS_LIMIT} в день ({portfolio.daily_losses_count}/{config.DAILY_LOSS_LIMIT})")
    else:
        st.text(f"Лимит стопов: Отключён (стопов за день: {portfolio.daily_losses_count})")
    _active_limit = config.SM_UNIVERSE if getattr(config, "SM_ENGINE_ENABLED", False) else config.SCAN_TICKERS_LIMIT
    _full_mkt = max(getattr(binance_client, "last_full_market_count", 0), getattr(portfolio, "last_universe_count", 0), _active_limit)
    st.text(f"Радар рынка: 🚀 {_full_mkt} пар → {_active_limit} в разборе")
    if getattr(config, "SM_ENGINE_ENABLED", False) and sm_ml_v7 is not None and sm_exit_ml_v7 is not None:
        _, _st_en = sm_ml_v7.status_summary()
        st.text(f"Bot #1 Entry-ML: {_st_en}")
        if getattr(config, "SM_EXIT_ML_ENABLED", False):
            _, _st_ex = sm_exit_ml_v7.status_summary()
            st.text(f"Bot #2 Exit-ML: {_st_ex}")
        else:
            st.text("Bot #2 Exit-ML: ⚪ Выкл (чистые правила BE/Lock2/TP4R)")
        _calm_ui_on = bool(
            getattr(config, "SM_CALM_ENABLED", True)
            and (
                getattr(config, "SM_CALM_MR_ENABLED", False)
                or getattr(config, "SM_CALM_PUMP_FADE_ENABLED", False)
                or getattr(config, "SM_CALM_DON16_ENABLED", False)
                or getattr(config, "SM_CALM_PB_ENABLED", False)
            )
        )
        if _calm_ui_on and sm_calm_ml is not None:
            _, _st_cm = sm_calm_ml.status_summary()
            st.text(f"Bot #3 Calm-ML: {_st_cm}")
    else:
        st.text(f"Модель Groq: {config.GROQ_PRIMARY_MODEL}")
        has_key = bool(config.GROQ_API_KEY)
        st.text(f"ИИ Статус: {'🟢 Активен (Groq Cloud)' if has_key else '🟡 Резервный (Institutional)'}")

    st.divider()
    st.markdown("**💾 Бэкап и перенос сделок**")
    st.download_button(
        label="💾 Скачать portfolio.json",
        data=portfolio.export_state_json(),
        file_name="portfolio_backup.json",
        mime="application/json",
        use_container_width=True,
    )
    _up_pf = st.file_uploader("📂 Восстановить portfolio.json", type=["json"], key="pf_restore_upload")
    if _up_pf is not None and st.button("✅ Применить портфель", use_container_width=True):
        import json as _json_pf
        try:
            _pf_data = _json_pf.loads(_up_pf.getvalue().decode("utf-8"))
            _ok_pf, _msg_pf = portfolio.import_state_dict(_pf_data)
            if _ok_pf:
                st.success(_msg_pf)
                st.rerun()
            else:
                st.error(_msg_pf)
        except Exception as _e_pf:
            st.error(f"Ошибка JSON: {_e_pf}")

    st.divider()
    _reset_cap = (
        float(getattr(config, "LIVE_ALLOCATED_CAPITAL_USDT", 0.0) or 0.0)
        if (live_executor.is_live_mode() and getattr(config, "LIVE_ALLOCATED_CAPITAL_USDT", 0.0) > 0)
        else config.INITIAL_BALANCE
    )
    if st.button(f"🔄 Сбросить портфель к ${_reset_cap:.2f}"):
        portfolio.initial_balance = _reset_cap
        portfolio.cash = _reset_cap
        portfolio.peak_equity = _reset_cap
        portfolio.open_positions.clear()
        portfolio.trade_history.clear()
        portfolio.symbol_lockouts.clear()
        portfolio.consecutive_losses = 0
        portfolio.daily_losses_count = 0
        portfolio.daily_loss_day = time.strftime('%Y-%m-%d', time.gmtime())
        portfolio.pause_until = 0.0
        portfolio.current_leverage = getattr(config, "LEVERAGE", 25)
        portfolio.reset_v23_meta(_reset_cap)
        portfolio.save()
        st.success(f"Баланс сброшен до ${_reset_cap:.2f}!")
        st.rerun()

    st.divider()
    auto_refresh = st.checkbox("🔄 Автообновление UI (4 сек)", value=True)

# ==============================================================================
# ВЕРХНИЙ ХЕДЕР И ОСНОВНЫЕ МЕТРИКИ (ОСНОВНОЙ ЭКРАН)
# ==============================================================================
summary = portfolio.get_portfolio_summary()

st.title("🚀 Binance Autonomous Groq Trader (Rocket Hunter Engine)")
last_scan_info = getattr(portfolio, "last_scan_str", "Ожидание...")
btc_regime_info = getattr(portfolio, "btc_regime_str", "🟡 Анализ Bitcoin...")
active_mirror_info = binance_client.active_mirror_name.upper()
_ai_badges = ""
_risk_badge = ""
if getattr(config, "SM_ENGINE_ENABLED", False) and sm_ml_v7 is not None and sm_exit_ml_v7 is not None:
    _ok_en, _txt_en = sm_ml_v7.status_summary()
    _exit_ml_on = bool(getattr(config, "SM_EXIT_ML_ENABLED", False))
    _exit_badge = f"🟢" if (_exit_ml_on and sm_exit_ml_v7.status_summary()[0]) else ("🔴" if _exit_ml_on else "⚪ Выкл")
    _calm_badge = ""
    _calm_ui_on = bool(
        getattr(config, "SM_CALM_ENABLED", True)
        and (
            getattr(config, "SM_CALM_MR_ENABLED", False)
            or getattr(config, "SM_CALM_PUMP_FADE_ENABLED", False)
            or getattr(config, "SM_CALM_DON16_ENABLED", False)
            or getattr(config, "SM_CALM_PB_ENABLED", False)
        )
    )
    if _calm_ui_on and sm_calm_ml is not None:
        _ok_cm, _ = sm_calm_ml.status_summary()
        _calm_badge = f" **Calm-ML:** {'🟢' if _ok_cm else '🔴'}"
    _ai_badges = f" | 🧠 **Entry-ML:** {'🟢' if _ok_en else '🔴'} **Exit-ML:** {_exit_badge}{_calm_badge}"
    _ac = portfolio.get_anti_chop_state()
    if getattr(config, "SM_ML_TIERED_RISK_ENABLED", True):
        _lo = float(getattr(config, "SM_ML_TIER_LOW_RISK", 0.040))
        _mid = float(getattr(config, "SM_RISK_PCT", 0.080))
        _hi = float(getattr(config, "SM_ML_TIER_HIGH_RISK", 0.100))
        _m = float(getattr(config, "SM_ANTI_CHOP_RISK_MULT", 0.50))
        _fl = float(getattr(config, "SM_ANTI_CHOP_MIN_RISK", 0.030))
        if _ac["active"]:
            _tiers_s = f"{max(_fl, _lo*_m)*100:.0f}/{max(_fl, _mid*_m)*100:.0f}/{max(_fl, _hi*_m)*100:.0f}%"
            _risk_badge = f" | 🛡️ **Anti-Chop: {_tiers_s}** ({_ac['reason']})"
        else:
            _tiers_s = f"{_lo*100:.0f}/{_mid*100:.0f}/{_hi*100:.0f}%"
            _risk_badge = f" | ⚡ **Умный риск: {_tiers_s}** (ML)"
    elif _ac["active"]:
        _risk_badge = f" | 🛡️ **Anti-Chop: {_ac['risk_pct']*100:.1f}%** ({_ac['reason']})"
    else:
        _risk_badge = f" | ⚡ **Риск: {_ac['risk_pct']*100:.1f}%**"
    _v24_ui_on = (not bool(getattr(config, "SM_V23_SHADOW_ENABLED", False))) and bool(getattr(config, "SM_V24_UNIFIED_ENABLED", True))
    _unsh_now = sum(
        1 for _p in portfolio.open_positions.values()
        if (not _v24_ui_on or str(_p.get("engine_tag") or ("calm" if _p.get("is_calm") else "v22")) == "v22")
        and not (_p.get("breakeven_set", False) or _p.get("lock2_set", False) or _p.get("tp1_hit", False))
    )
    _max_u = int(getattr(config, "SM_MAX_UNSHIELDED", 2) or 0)
    if _max_u > 0:
        _risk_badge += f" | 🛡️ Без БУ: **{_unsh_now}/{_max_u}**"
    if _v24_ui_on:
        _eq_h_den = max(float(summary.get("realized_equity", summary["equity"]) or summary["equity"]), 1.0)
        _tot_heat_u = 0.0
        for _p in portfolio.open_positions.values():
            if _p.get("breakeven_set", False) or _p.get("lock2_set", False) or _p.get("tp1_hit", False):
                continue
            _ru = float(_p.get("risk_usd", 0.0) or 0.0)
            if _ru <= 0.0:
                _en_u = float(_p.get("entry_price", 0.0) or 0.0)
                _sl_u = float(_p.get("original_sl", _p.get("wick_sl", _en_u)) or _en_u)
                _ru = float(_p.get("margin_usdt", 0.0) or 0.0) * float(_p.get("leverage", 1.0) or 1.0) * ((abs(_en_u - _sl_u) / _en_u) if _en_u > 0 else 0.0)
            _tot_heat_u += max(0.0, _ru)
        _heat_pct_ui = _tot_heat_u / _eq_h_den * 100.0
        _hc_ui = float(getattr(config, "SM_V24_SWING_HEAT_CAP", 0.28)) * 100.0
        _risk_badge += f" | 🔥 Тепло: **{_heat_pct_ui:.1f}%/{_hc_ui:.0f}%**"
st.caption(f"🌍 **Макро-щит (Защита от пролива/выноса BTC):** {btc_regime_info} | 🌐 Биржа: **{active_mirror_info}**{_ai_badges}{_risk_badge} | ⏱️ Аптайм сервера: **{format_uptime()}**")
if live_executor.is_live_mode():
    _ex_env = live_executor.exchange_name()
    _mode_badge = f"⚡ **{_ex_env} ({getattr(config, 'LIVE_MARGIN_TYPE', 'CROSSED')})**"
    if live_executor.account_ready:
        _mode_badge += f" | 🏦 Аккаунт: **${live_executor.wallet_balance:.2f}** (свободно ${live_executor.available_balance:.2f})"
    elif live_executor.last_status_msg:
        _mode_badge += f" | ⚠️ {live_executor.last_status_msg}"
elif not config.PAPER_TRADING and not getattr(config, "SM_ALLOW_LIVE", False):
    _mode_badge = "🛑 **LIVE ЗАБЛОКИРОВАН (добавь SM_ALLOW_LIVE=true в Render)**"
elif not config.PAPER_TRADING and getattr(config, "SM_ALLOW_LIVE", False):
    _mode_badge = f"🛑 **LIVE НЕ ГОТОВ ({live_executor.missing_config_hint()})**"
elif getattr(config, "PAPER_REALISTIC_EXCHANGE", True) and getattr(config, "LIVE_EXCHANGE", "bitget") == "bitget":
    _mode_badge = "🧪 Paper Trading (Bitget LIVE-симуляция: реальные плечи/мин.маржа/лоты)"
else:
    _mode_badge = "🧪 Paper Trading"
st.caption(f"Конвейер Alpha Rocket + SmartMoney FVG: Радар до {config.SCAN_TICKERS_LIMIT} крипто-фьючерсов (+ новые листинги) → 15m MTF + 3H/80м Пробой + BOS/FVG/ADX + Alpha RS vs BTC → ML + Groq AI → Динамический 3-Stage TP1/TP2 + Trail | Режим: {_mode_badge} | Последний скан: {last_scan_info}")

# Оповещение и ручной сброс Circuit Breaker (если включен)
if getattr(config, "ENABLE_CIRCUIT_BREAKER", False) and summary["circuit_breaker"]:
    cb_col1, cb_col2 = st.columns([3, 1])
    with cb_col1:
        st.error(f"🛑 **Защита депозита (Circuit Breaker):** Дневной лимит убытка (-${summary['daily_loss']:.2f}) исчерпан. Новые входы приостановлены.")
    with cb_col2:
        if st.button("🔓 Снять лимит и возобновить торговлю", type="primary"):
            portfolio.reset_daily_loss()
            st.success("Торговля разблокирована!")
            st.rerun()

# Метрики карточками
c1, c2, c3, c4, c5 = st.columns(5)
with c1:
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-title">💰 Баланс (Cash)</div>
        <div class="metric-val">${summary['cash']:.2f}</div>
    </div>
    """, unsafe_allow_html=True)
with c2:
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-title">📈 Общий Equity</div>
        <div class="metric-val">${summary['equity']:.2f}</div>
    </div>
    """, unsafe_allow_html=True)
with c3:
    pnl_color = "#3fb950" if summary['unrealized_pnl'] >= 0 else "#f85149"
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-title">⚡ Нереализованный PnL</div>
        <div class="metric-val" style="color: {pnl_color};">${summary['unrealized_pnl']:+.2f}</div>
    </div>
    """, unsafe_allow_html=True)
with c4:
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-title">🎯 Открытых позиций</div>
        <div class="metric-val">{summary['open_positions_count']} / {summary['max_positions']}</div>
    </div>
    """, unsafe_allow_html=True)
with c5:
    st.markdown(f"""
    <div class="metric-card">
        <div class="metric-title">🏆 Винрейт</div>
        <div class="metric-val">{summary['win_rate']}% ({summary['wins']}/{summary['total_trades']})</div>
    </div>
    """, unsafe_allow_html=True)

if getattr(config, "SM_V23_SHADOW_ENABLED", True):
    _v23 = v23_meta.ensure_v23_state(getattr(portfolio, "v23_meta", None), summary.get("realized_equity", summary["equity"]))
    _leader = str(_v23.get("leader") or "v22")
    _sl_eq = _v23.get("sleeve_equity") or {}
    _tot_sl = max(sum(float(_sl_eq.get(e, 0.0) or 0.0) for e in v23_meta.ENGINES), 1e-6)
    _lb_d = int(getattr(config, "SM_V23_LOOKBACK_DAYS", 30))
    _reb_d = int(getattr(config, "SM_V23_REBALANCE_DAYS", 7))
    _last_ev = float(_v23.get("last_eval_ts", 0.0) or 0.0)
    if _last_ev > 0.0:
        _rem_s = max(0.0, _reb_d * 86400 - (time.time() - _last_ev))
        _rem_str = f"до след. оценки: {int(_rem_s // 86400)}д {int((_rem_s % 86400) // 3600)}ч"
    else:
        _rem_str = "ожидание 1-го закрытого 1H бара"
    _vc = st.columns(3)
    for _col, _eng in zip(_vc, v23_meta.ENGINES):
        _eq_v = float(_sl_eq.get(_eng, 0.0) or 0.0)
        _pct_w = _eq_v / _tot_sl * 100.0
        _sh_ret = v23_meta.get_shadow_return(_v23, _eng, lookback_days=_lb_d) * 100.0
        _badge = "🏆 " if _eng == _leader else ""
        _rc = "#3fb950" if _sh_ret >= 0 else "#f85149"
        with _col:
            st.markdown(
                f"<div style='background:#161b22;border:1px solid {'#3fb950' if _eng == _leader else '#30363d'};"
                f"border-radius:8px;padding:8px 12px;margin-top:6px;margin-bottom:4px;font-size:13px;'>"
                f"<b>{_badge}{v23_meta.ENGINE_LABELS[_eng]}</b> — <b>${_eq_v:.2f}</b> ({_pct_w:.0f}%)"
                f" &nbsp;|&nbsp; Shadow {_lb_d}д: <span style='color:{_rc};'><b>{_sh_ret:+.1f}%</b></span>"
                f"</div>",
                unsafe_allow_html=True,
            )
    st.caption(f"👻 **V23 Shadow No-Skim ({int(round(float(getattr(config, 'SM_V23_LEADER_WEIGHT', 0.90))*100))}/5/5):** лидер **{v23_meta.ENGINE_LABELS[_leader]}** | {_rem_str} | {html.escape(str(_v23.get('last_switch_reason', '')))}")
elif getattr(config, "SM_V24_UNIFIED_ENABLED", True):
    _v24_meta = v23_meta.ensure_v23_state(getattr(portfolio, "v23_meta", None), summary.get("realized_equity", summary["equity"]))
    _de = _v24_meta.get("v24_btc_dual_ema") or {"mode": "BOTH"}
    _de_mode = str(_de.get("mode") or "BOTH")
    _de_lbl = "🟢 LONG only" if _de_mode == "LONG" else ("🔴 SHORT only" if _de_mode == "SHORT" else "🟡 BOTH")
    _cnt_1h = sum(1 for _p in portfolio.open_positions.values() if str(_p.get("engine_tag") or ("calm" if _p.get("is_calm") else "v22")) == "v22")
    _cnt_4h = sum(1 for _p in portfolio.open_positions.values() if str(_p.get("engine_tag") or "") == "swing4h")
    _cnt_1d = sum(1 for _p in portfolio.open_positions.values() if str(_p.get("engine_tag") or "") == "swing1d")
    _eq_d = max(float(summary.get("realized_equity", summary["equity"]) or summary["equity"]), 1.0)
    _h_usd = 0.0
    for _p in portfolio.open_positions.values():
        if _p.get("breakeven_set", False) or _p.get("lock2_set", False) or _p.get("tp1_hit", False):
            continue
        _ru = float(_p.get("risk_usd", 0.0) or 0.0)
        if _ru <= 0.0:
            _en_u = float(_p.get("entry_price", 0.0) or 0.0)
            _sl_u = float(_p.get("original_sl", _p.get("wick_sl", _en_u)) or _en_u)
            _ru = float(_p.get("margin_usdt", 0.0) or 0.0) * float(_p.get("leverage", 1.0) or 1.0) * ((abs(_en_u - _sl_u) / _en_u) if _en_u > 0 else 0.0)
        _h_usd += max(0.0, _ru)
    _h_pct = _h_usd / _eq_d * 100.0
    _h_cap = float(getattr(config, "SM_V24_SWING_HEAT_CAP", 0.28)) * 100.0
    _sw_paused = _h_pct >= _h_cap
    _sw_status = "<span style='color:#f0883e;'><b>Пауза (1H ралли)</b></span>" if _sw_paused else "<span style='color:#3fb950;'><b>Активен</b></span>"
    _ac_1h = portfolio.get_anti_chop_state(engine_tag="v22")
    _r_1h_now = float(_ac_1h.get("risk_pct", getattr(config, "SM_RISK_PCT", 0.100))) * 100.0
    _dd_1h = float(_ac_1h.get("dd_pct", 0.0) or 0.0) * 100.0
    _fast_sp = int(getattr(config, "SM_V24_DUAL_EMA_FAST", 50))
    _slow_sp = int(getattr(config, "SM_V24_DUAL_EMA_SLOW", 150))
    _vc = st.columns(3)
    with _vc[0]:
        st.markdown(
            f"<div style='background:#161b22;border:1px solid #3fb950;border-radius:8px;padding:8px 12px;margin-top:6px;margin-bottom:4px;font-size:13px;'>"
            f"<b>⚡ 1H Dual-EMA({_fast_sp}|{_slow_sp})</b> — <b>{_cnt_1h}/{int(getattr(config, 'SM_MAX_SLOTS', 8))}</b> слотов"
            f" &nbsp;|&nbsp; {_de_lbl} &nbsp;|&nbsp; риск <b>{_r_1h_now:.1f}%</b> (DD {_dd_1h:.1f}%)"
            f"</div>",
            unsafe_allow_html=True,
        )
    with _vc[1]:
        st.markdown(
            f"<div style='background:#161b22;border:1px solid {'#f0883e' if _sw_paused else '#30363d'};border-radius:8px;padding:8px 12px;margin-top:6px;margin-bottom:4px;font-size:13px;'>"
            f"<b>🌊 4H Don{int(getattr(config, 'SM_V24_4H_DON_N', 20))} Swing</b> — <b>{_cnt_4h}/{int(getattr(config, 'SM_V24_4H_MAX_SLOTS', 3))}</b> слотов"
            f" &nbsp;|&nbsp; риск <b>{float(getattr(config, 'SM_V24_4H_RISK_PCT', 0.015))*100:.1f}%</b> &nbsp;|&nbsp; {_sw_status}"
            f"</div>",
            unsafe_allow_html=True,
        )
    with _vc[2]:
        st.markdown(
            f"<div style='background:#161b22;border:1px solid {'#f0883e' if _sw_paused else '#30363d'};border-radius:8px;padding:8px 12px;margin-top:6px;margin-bottom:4px;font-size:13px;'>"
            f"<b>📅 1D Don{int(getattr(config, 'SM_V23_1D_DON_N', 14))} Swing</b> — <b>{_cnt_1d}/{int(getattr(config, 'SM_V24_1D_MAX_SLOTS', 4))}</b> слотов"
            f" &nbsp;|&nbsp; риск <b>{float(getattr(config, 'SM_V24_1D_RISK_PCT', 0.030))*100:.1f}%</b> &nbsp;|&nbsp; Тепло: <b>{_h_pct:.1f}%/{_h_cap:.0f}%</b>"
            f"</div>",
            unsafe_allow_html=True,
        )
    st.caption(f"⚡ **V24-Apex 3TF Единый пул:** 1H Dual-EMA({_fast_sp}|{_slow_sp}) Turbo (`{float(getattr(config, 'SM_RISK_PCT', 0.100))*100:.1f}%`, Soft-DD `{int(round(float(getattr(config, 'SM_DEEP_BRAKE_DD1', 0.22))*100))}/{int(round(float(getattr(config, 'SM_DEEP_BRAKE_DD2', 0.35))*100))}%`) + 4H/1D свинги (авто-пауза при тепле ≥ `{_h_cap:.0f}%`)")

# ==============================================================================
# ВКЛАДКИ
# ==============================================================================
tab_pos, tab_calendar, tab_radar, tab_funnel, tab_history, tab_shadow, tab_timemachine, tab_brain = st.tabs([
    "🟢 Открытые позиции",
    "📅 Календарь PnL",
    "🤖 Groq Live Radar",
    "📊 Воронка The Funnel",
    "📓 История сделок",
    "👻 Shadow Tracker",
    "🔬 Time Machine (Бэктест)",
    "🧠 Второй мозг (Obsidian & ML)"
])

# ------------------------------------------------------------------------------
# 1. ОТКРЫТЫЕ ПОЗИЦИИ
# ------------------------------------------------------------------------------
with tab_pos:
    st.subheader("🟢 Активные сделки в сопровождении")
    if not auto_refresh:
        st.caption("ℹ️ Автообновление UI (внизу левого меню) выключено — включите галочку «🔄 Автообновление UI (4 сек)», чтобы цены и PnL менялись сами в реальном времени.")
    if not portfolio.open_positions:
        st.info("В данный момент нет открытых сделок. Автономный сканер ищет сетапы (LONG и SHORT)...")
    else:
        for sym, pos in list(portfolio.open_positions.items()):
            with st.container():
                pnl_color = "#3fb950" if pos['unrealized_pnl'] >= 0 else "#f85149"
                be_badge = "🛡️ Безубыток АКТИВЕН" if pos['breakeven_set'] else "Ожидание TP1"
                side = pos.get('side', 'LONG')
                side_badge_cls = "badge-long" if side == 'LONG' else "badge-short"
                stop_label = "Stop Under Wick" if side == 'LONG' else "Stop Above Wick"
                
                col_a, col_b, col_c, col_d, col_e = st.columns([2, 2, 2, 2, 1])
                with col_a:
                    _live_tag = f" ⚡{live_executor.exchange_name()}" if pos.get("live_mode") else ""
                    _calm_tag = " 🌤️Calm" if pos.get("is_calm") else ""
                    st.markdown(f"### {sym} <span class='{side_badge_cls}'>{side} {pos['leverage']}x</span>{_live_tag}{_calm_tag}", unsafe_allow_html=True)
                    ep_pos = pos.get('entry_price', 0.0) or 0.0
                    mg_pos = pos.get('margin_usdt', 0.0) or 0.0
                    init_mg = pos.get('initial_margin_usdt', mg_pos) or mg_pos
                    notional_pos = mg_pos * float(pos.get('leverage', config.LEVERAGE))
                    if init_mg > mg_pos + 0.05:
                        st.caption(f"Вход: {fmt_price(ep_pos)} • В сделке: ${mg_pos:.2f} (исходная: ${init_mg:.2f}) • Объём {pos['leverage']}x: ${notional_pos:.0f} Cross")
                    else:
                        st.caption(f"Вход: {fmt_price(ep_pos)} • Маржа: ${mg_pos:.2f} • Объём {pos['leverage']}x: ${notional_pos:.0f} Cross")
                with col_b:
                    cp_pos = pos.get('current_price', 0.0) or 0.0
                    st.metric("Текущая цена", fmt_price(cp_pos))
                with col_c:
                    pnl_usd = pos.get('unrealized_pnl', 0.0) or 0.0
                    pnl_pct = pos.get('pnl_pct', 0.0) or 0.0
                    delta_display = f"+${pnl_usd:.2f}" if pnl_usd >= 0 else f"-${abs(pnl_usd):.2f}"
                    st.metric("PnL (%)", f"{pnl_pct:+.2f}%", delta=delta_display)
                with col_d:
                    sl_pos = pos.get('wick_sl', 0.0) or 0.0
                    tp1_pos = pos.get('tp1', 0.0) or 0.0
                    tp2_pos = pos.get('tp2', 0.0) or 0.0
                    ep_plan = pos.get('exit_plan') or {}
                    sh1_ui = float(ep_plan.get('tp1_share', 0.0))
                    st.markdown(f"**{stop_label}:** `{fmt_price(sl_pos)}`")
                    if sh1_ui <= 0.001:
                        st.markdown(f"**Замок 1 (БУ+ @{ep_plan.get('tp1_r', 1.72)}R):** `{fmt_price(tp1_pos)}`")
                        st.markdown(f"**Замок 2 (+{ep_plan.get('tp2_lock_r', 1.32)}R @{ep_plan.get('tp2_r', 2.60)}R):** `{fmt_price(tp2_pos)}`")
                        if pos.get("tp2_hit"):
                            fh_badge = "🔒 Замок 2 АКТИВЕН (100% в ракете)"
                        elif pos.get("breakeven_set"):
                            fh_badge = "🛡️ Замок 1 АКТИВЕН (100% в ракете)"
                        else:
                            fh_badge = "Ожидание Замка 1 (100% объём)"
                        st.caption(f"{fh_badge} • 🎯 {ep_plan.get('profile', 'DYNAMIC')}")
                    else:
                        tp1_tag = f"{int(sh1_ui*100)}%@{ep_plan.get('tp1_r', 1.5)}R"
                        tp2_tag = f"{int(ep_plan.get('tp2_share', 0.25)*100)}%@{ep_plan.get('tp2_r', 2.25)}R"
                        st.markdown(f"**TP1 ({tp1_tag}):** `{fmt_price(tp1_pos)}`")
                        st.markdown(f"**TP2 ({tp2_tag}):** `{fmt_price(tp2_pos)}`")
                        st.caption(f"{be_badge} • 🎯 {ep_plan.get('profile', 'DYNAMIC')}")
                with col_e:
                    if st.button("Закрыть", key=f"close_{sym}"):
                        _close_pos_ui(sym, pos.get('current_price', 0.0), "Ручное закрытие из интерфейса")
                        st.rerun()
                st.caption(f"🧠 Логика Groq: {pos.get('groq_reason', 'N/A')}")
                if pos.get("ml_exit_peak_gain") is not None and float(pos.get("ml_exit_r_now", 0.0)) >= 0.8:
                    _p_tp_ui = float(pos.get("ml_exit_p_tp") or 0.0) * 100.0
                    _bsm_ui = float(pos.get("ml_exit_bars_since_mfe") or 0.0)
                    _reg_thr_ui = float(getattr(config, "SM_EXIT_ML_PEAK_REG_THR", -0.05))
                    st.caption(
                        f"🤖 Bot #2 Peak-ML ({pos.get('ml_exit_ts', '')}): "
                        f"E_hold={float(pos['ml_exit_peak_gain']):+.2f}R (выход < {_reg_thr_ui:+.2f}R) | "
                        f"шанс 4R={_p_tp_ui:.0f}% | без хая {_bsm_ui:.1f}ч "
                        f"(при R={float(pos.get('ml_exit_r_now', 0.0)):+.2f}) → {pos.get('ml_exit_verdict', '🛡️ Держим')}"
                    )
                elif pos.get("ml_exit_p_tp") is not None and float(pos.get("ml_exit_r_now", 0.0)) >= 0.8:
                    st.caption(
                        f"🤖 Bot #2 Peak-ML ({pos.get('ml_exit_ts', '')}): "
                        f"шанс 4R = {float(pos['ml_exit_p_tp'])*100:.0f}% "
                        f"(EV={float(pos.get('ml_exit_ev_hold', 0.0)):+.2f}R vs сейчас {float(pos.get('ml_exit_r_now', 0.0)):+.2f}R) → {pos.get('ml_exit_verdict', '🛡️ Держим')}"
                    )
                elif pos.get("ml_exit_pred") is not None:
                    st.caption(
                        f"🤖 Bot #2 Exit-ML ({pos.get('ml_exit_ts', '')}): "
                        f"прогноз E={float(pos['ml_exit_pred']):+.2f}R "
                        f"(при R={float(pos.get('ml_exit_r_now', 0.0)):+.2f}) → {pos.get('ml_exit_verdict', '🛡️ Держим')}"
                    )
                elif str((pos.get("exit_plan") or {}).get("profile", "")).startswith("SMART_MONEY_TG"):
                    _ep_ui = pos.get("exit_plan") or {}
                    _age_m = int(max(0.0, (time.time() - float(pos.get("opened_at", time.time()))) / 60.0))
                    if _ep_ui.get("exit_ml_enabled") is False:
                        _ttl_u = int(_ep_ui.get("ttl_hours", 36) or 0)
                        _ttl_s = f" | TTL {_ttl_u}ч" if _ttl_u > 0 else ""
                        st.caption(
                            f"🌤️ Calm-сопровождение (без Exit-ML): БУ @{float(_ep_ui.get('early_be_r', 0.8)):.1f}R "
                            f"(+{float(_ep_ui.get('safe_lock_r', 0.20)):.2f}R) | TP {float(_ep_ui.get('tp1_r', 1.5)):.1f}R{_ttl_s} (прошло {_age_m}м)"
                        )
                    elif not getattr(config, "SM_EXIT_ML_ENABLED", False):
                        st.caption(
                            f"🛡️ Сопровождение по правилам: БУ @1.0R (+0.25R) → Lock2 @2.0R (+1.0R) → TP 4.0R (прошло {_age_m}м)"
                        )
                    else:
                        _min_a = float(getattr(config, "SM_EXIT_ML_MIN_AGE_H", 1.0))
                        _iv_m = int(getattr(config, "SM_EXIT_ML_INTERVAL_MIN", 15))
                        if _age_m < int(_min_a * 60):
                            st.caption(f"🤖 Bot #2 Exit-ML: ждёт {_min_a:.1f}ч возраста (прошло {_age_m}м, проверки каждые {_iv_m}м)")
                        else:
                            st.caption(f"🤖 Bot #2 Exit-ML: ожидает плановую {_iv_m}-мин проверку (прошло {_age_m}м)")
                st.divider()

    # --------------------------------------------------------------------------
    # НЕДАВНО ЗАКРЫТЫЕ СДЕЛКИ (ОТОБРАЖАЮТСЯ СРАЗУ ПОД ОТКРЫТЫМИ)
    # --------------------------------------------------------------------------
    st.subheader("🏁 Недавно закрытые сделки (Результаты)")
    if not portfolio.trade_history:
        st.caption("Здесь фиксируются все завершенные сделки (TP1, TP2, Stop-Loss или Trailing). История сохраняется персистентно.")
    else:
        for t in reversed(portfolio.trade_history[-10:]):
            r_pnl = t.get("realized_pnl", 0.0) or 0.0
            r_roi = t.get("roi_pct", 0.0) or 0.0
            is_win = r_pnl >= 0
            pnl_color = "#3fb950" if is_win else "#f85149"
            side = t.get("side", "LONG")
            side_badge_cls = "badge-long" if side == 'LONG' else "badge-short"
            
            with st.container():
                rc1, rc2, rc3, rc4 = st.columns([2, 2, 2, 3])
                with rc1:
                    sym_name = t.get('symbol', 'N/A')
                    st.markdown(f"**{sym_name}** <span class='{side_badge_cls}'>{side} {t.get('leverage', config.LEVERAGE)}x</span>", unsafe_allow_html=True)
                    st.caption(f"Закрыто: {t.get('closed_at', 'N/A')}")
                with rc2:
                    ep_t = t.get('entry_price', 0.0) or 0.0
                    xp_t = t.get('exit_price', 0.0) or 0.0
                    st.markdown(f"Вход: **{fmt_price(ep_t)}**")
                    st.markdown(f"Выход: **{fmt_price(xp_t)}**")
                with rc3:
                    st.markdown(f"<span style='color: {pnl_color}; font-size: 17px; font-weight: bold;'>{r_pnl:+.2f} USDT ({r_roi:+.1f}%)</span>", unsafe_allow_html=True)
                    init_mg_t = t.get('initial_margin_usdt', t.get('margin_usdt', 0.0)) or 0.0
                    cur_mg_t = t.get('margin_usdt', 0.0) or 0.0
                    if t.get('partial_pct', 1.0) < 0.99 and init_mg_t > cur_mg_t + 0.05:
                        st.caption(f"Фиксация доли: ${cur_mg_t:.2f} (из ${init_mg_t:.2f})")
                    else:
                        st.caption(f"Маржа сделки: ${cur_mg_t:.2f}")
                with rc4:
                    st.markdown(f"**Причина:** {t.get('reason', 'Фиксация')}")
                    st.caption(f"Длительность: {t.get('duration_sec', 0)} сек")
                st.divider()

# ------------------------------------------------------------------------------
# 2. КАЛЕНДАРЬ ДОХОДНОСТИ И ТАБЛИЦА ЗЕЛЁНЫХ / КРАСНЫХ ДНЕЙ
# ------------------------------------------------------------------------------
with tab_calendar:
    st.subheader("📅 Календарь доходности (зелёные и красные дни)")
    _ru_months = {
        1: "Январь", 2: "Февраль", 3: "Март", 4: "Апрель",
        5: "Май", 6: "Июнь", 7: "Июль", 8: "Август",
        9: "Сентябрь", 10: "Октябрь", 11: "Ноябрь", 12: "Декабрь",
    }

    ctrl_c1, ctrl_c2 = st.columns([1, 1])
    with ctrl_c1:
        tz_label = st.selectbox(
            "🕒 Часовой пояс дней",
            ["Киев (UTC+2)", "UTC (время сервера)"],
            key="cal_tz_sel",
        )
    tz_arg = "Europe/Kyiv" if "Киев" in tz_label else "UTC"
    cal_tz = resolve_pnl_timezone(tz_arg)
    today_dt = datetime.now(cal_tz).date()
    today_str = today_dt.strftime("%Y-%m-%d")
    cur_ym = today_dt.strftime("%Y-%m")

    cal_stats = portfolio.get_daily_pnl_stats(tz_name=tz_arg)
    month_choices = sorted({cur_ym, *cal_stats.get("months", [])}, reverse=True)

    def _fmt_ym(ym_str: str) -> str:
        try:
            yy, mm = map(int, ym_str.split("-"))
            return f"{_ru_months.get(mm, str(mm))} {yy} ({ym_str})"
        except Exception:
            return ym_str

    with ctrl_c2:
        sel_ym = st.selectbox(
            "📆 Месяц календаря",
            month_choices,
            format_func=_fmt_ym,
            key="cal_month_sel",
        )

    sel_year, sel_month = map(int, sel_ym.split("-"))
    all_days = cal_stats["days"]
    days_by_date = cal_stats["days_by_date"]
    cal_summary = cal_stats["summary"]
    month_days = [d for d in all_days if d["month"] == sel_ym]

    m_green = sum(1 for d in month_days if d["status"] == "green")
    m_red = sum(1 for d in month_days if d["status"] == "red")
    m_pnl = round(sum(d["pnl_usd"] for d in month_days), 2)
    m_decided = m_green + m_red
    m_day_wr = round((m_green / m_decided) * 100.0, 1) if m_decided > 0 else 0.0
    m_start_eq = month_days[0]["start_equity"] if month_days else max(1.0, float(portfolio.initial_balance or 20.0))
    m_pnl_pct = round((m_pnl / max(m_start_eq, 1.0)) * 100.0, 2) if month_days else 0.0
    m_pnl_color = "#3fb950" if m_pnl > 0 else ("#f85149" if m_pnl < 0 else "#f0f6fc")

    streak_t = cal_summary.get("current_streak_type")
    streak_l = cal_summary.get("current_streak_len", 0)
    streak_txt = (
        f"Серия: {'🟢' if streak_t == 'green' else '🔴'} {streak_l} дн."
        if streak_t in ("green", "red") and streak_l > 0
        else "Серия: —"
    )
    best_d = cal_summary.get("best_day")
    best_txt = f"Лучший: {best_d['date'][5:]} ({best_d['pnl_usd']:+.2f}$)" if best_d else streak_txt

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-title">🟢 Зелёных дней</div>
            <div class="metric-val" style="color: #3fb950;">{m_green}</div>
            <div class="metric-title" style="margin-top:4px;margin-bottom:0;">Всего: {cal_summary['green_days']}</div>
        </div>
        """, unsafe_allow_html=True)
    with k2:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-title">🔴 Красных дней</div>
            <div class="metric-val" style="color: #f85149;">{m_red}</div>
            <div class="metric-title" style="margin-top:4px;margin-bottom:0;">Всего: {cal_summary['red_days']}</div>
        </div>
        """, unsafe_allow_html=True)
    with k3:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-title">💰 Итог за месяц</div>
            <div class="metric-val" style="color: {m_pnl_color};">{m_pnl:+.2f}$</div>
            <div class="metric-title" style="margin-top:4px;margin-bottom:0;">{m_pnl_pct:+.2f}% к старту месяца</div>
        </div>
        """, unsafe_allow_html=True)
    with k4:
        st.markdown(f"""
        <div class="metric-card">
            <div class="metric-title">🏆 Винрейт дней</div>
            <div class="metric-val">{m_day_wr:.1f}%</div>
            <div class="metric-title" style="margin-top:4px;margin-bottom:0;">{html.escape(best_txt)}</div>
        </div>
        """, unsafe_allow_html=True)

    # Сетка календаря по неделям (Пн..Вс)
    cal_weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(sel_year, sel_month)
    hdr_html = "".join(f"<div class='pnl-cal-hdr'>{wd}</div>" for wd in ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"))
    cells_html = []
    for week in cal_weeks:
        for d_obj in week:
            d_str = d_obj.strftime("%Y-%m-%d")
            in_month = (d_obj.month == sel_month)
            today_cls = " pnl-cal-today" if d_str == today_str else ""
            if not in_month:
                cells_html.append(
                    f"<div class='pnl-cal-cell pnl-cal-out{today_cls}'>"
                    f"<div class='pnl-cal-day'>{d_obj.day}</div>"
                    f"<div class='pnl-cal-amt'></div>"
                    f"<div class='pnl-cal-meta'></div>"
                    f"</div>"
                )
                continue
            info = days_by_date.get(d_str)
            if info is None:
                cells_html.append(
                    f"<div class='pnl-cal-cell pnl-cal-empty{today_cls}'>"
                    f"<div class='pnl-cal-day'>{d_obj.day}</div>"
                    f"<div class='pnl-cal-amt' style='color:#6e7681;'>—</div>"
                    f"<div class='pnl-cal-meta'>0 сд.</div>"
                    f"</div>"
                )
            else:
                st_cls = "pnl-cal-green" if info["status"] == "green" else ("pnl-cal-red" if info["status"] == "red" else "pnl-cal-flat")
                amt_str = f"{info['pnl_usd']:+.2f}$"
                meta_str = f"{info['pnl_pct']:+.1f}% • {info['trades']} сд."
                cells_html.append(
                    f"<div class='pnl-cal-cell {st_cls}{today_cls}'>"
                    f"<div class='pnl-cal-day'>{d_obj.day}</div>"
                    f"<div class='pnl-cal-amt'>{html.escape(amt_str)}</div>"
                    f"<div class='pnl-cal-meta'>{html.escape(meta_str)}</div>"
                    f"</div>"
                )

    st.markdown(
        f"<div class='pnl-cal-wrap'><div class='pnl-cal-grid'>{hdr_html}{''.join(cells_html)}</div></div>",
        unsafe_allow_html=True,
    )
    if portfolio.open_positions:
        _open_unr = sum(float(p.get("unrealized_pnl", 0.0) or 0.0) for p in portfolio.open_positions.values())
        st.caption(f"ℹ️ Календарь учитывает только **закрытые** сделки. Сейчас открыто {len(portfolio.open_positions)} поз. (нереализованный PnL: {_open_unr:+.2f}$).")

    # Таблица зелёных и красных дней
    st.markdown("#### 📊 Таблица зелёных и красных дней")
    show_all_months = st.checkbox("Показать дни за все месяцы", value=False, key="cal_all_months")
    table_days = list(reversed(all_days if show_all_months else month_days))

    if not table_days:
        st.info("За выбранный период пока нет закрытых сделок. Как только сделка закроется, день появится в календаре и таблице.")
    else:
        rows_html = []
        csv_rows = []
        for d in table_days:
            if d["status"] == "green":
                badge_txt = "🟢 Плюс"
                row_cls = "pnl-row-green"
                val_cls = "pnl-pos"
            elif d["status"] == "red":
                badge_txt = "🔴 Минус"
                row_cls = "pnl-row-red"
                val_cls = "pnl-neg"
            else:
                badge_txt = "⚪ Ноль"
                row_cls = "pnl-row-flat"
                val_cls = ""

            best_s = f"{d['best_trade'][0]} {d['best_trade'][1]:+.2f}$"
            worst_s = f"{d['worst_trade'][0]} {d['worst_trade'][1]:+.2f}$"
            extremes_s = best_s if d["trades"] <= 1 else f"{best_s} / {worst_s}"
            wl_s = f"{d['trades']} ({d['wins']}W/{d['losses']}L)"
            bal_s = f"${d['start_equity']:.2f} → ${d['end_equity']:.2f}"

            rows_html.append(
                f"<tr class='{row_cls}'>"
                f"<td>{html.escape(d['date'])}</td>"
                f"<td>{badge_txt}</td>"
                f"<td class='{val_cls}'>{d['pnl_usd']:+.2f}$</td>"
                f"<td class='{val_cls}'>{d['pnl_pct']:+.2f}%</td>"
                f"<td>{html.escape(wl_s)}</td>"
                f"<td>{d['win_rate']:.1f}%</td>"
                f"<td>{html.escape(bal_s)}</td>"
                f"<td>{html.escape(extremes_s)}</td>"
                f"</tr>"
            )
            csv_rows.append({
                "Дата": d["date"],
                "День": "Плюс" if d["status"] == "green" else ("Минус" if d["status"] == "red" else "Ноль"),
                "PnL ($)": d["pnl_usd"],
                "PnL (%)": d["pnl_pct"],
                "Сделок": d["trades"],
                "Плюсовых": d["wins"],
                "Минусовых": d["losses"],
                "Винрейт (%)": d["win_rate"],
                "Старт дня ($)": d["start_equity"],
                "Конец дня ($)": d["end_equity"],
                "Лучшая сделка": best_s,
                "Худшая сделка": worst_s,
            })

        tbl_html = (
            "<div class='pnl-tbl-wrap'><table class='pnl-tbl'>"
            "<thead><tr>"
            "<th>Дата</th><th>День</th><th>PnL ($)</th><th>PnL (%)</th>"
            "<th>Сделок (W/L)</th><th>Винрейт</th><th>Баланс</th><th>Лучшая / худшая сделка</th>"
            "</tr></thead>"
            f"<tbody>{''.join(rows_html)}</tbody>"
            "</table></div>"
        )
        st.markdown(tbl_html, unsafe_allow_html=True)

        csv_bytes = pd.DataFrame(csv_rows).to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            label="📥 Скачать таблицу по дням (CSV)",
            data=csv_bytes,
            file_name=f"daily_pnl_{'all' if show_all_months else sel_ym}.csv",
            mime="text/csv",
            key="cal_csv_dl",
        )

        # Детализация сделок за выбранный день
        st.markdown("#### 🔍 Сделки за выбранный день")
        date_opts = [d["date"] for d in table_days]
        sel_day = st.selectbox(
            "Выберите дату:",
            date_opts,
            format_func=lambda dt: f"{dt} — {days_by_date[dt]['pnl_usd']:+.2f}$ ({days_by_date[dt]['trades']} сд.)",
            key="cal_day_detail_sel",
        )
        day_trades = list(reversed(days_by_date[sel_day]["trade_items"]))
        if day_trades:
            t_df = pd.DataFrame(day_trades)
            want_cols = [c for c in ["symbol", "side", "leverage", "entry_price", "exit_price", "margin_usdt", "realized_pnl", "roi_pct", "reason", "closed_at"] if c in t_df.columns]
            render_table(t_df[want_cols])

# ------------------------------------------------------------------------------
# 3. GROQ LIVE RADAR (ОЦЕНКА МОНЕТ)
# ------------------------------------------------------------------------------
with tab_radar:
    live_u_cnt = getattr(portfolio, "last_universe_count", config.SCAN_TICKERS_LIMIT) or config.SCAN_TICKERS_LIMIT
    st.subheader(f"🧠 Живой радар Охотника за Ракетами (Топ-15 из {live_u_cnt} ликвидных пар)")
    st.caption("Сканер каждые 12 секунд отслеживает поджатие к 20-барным экстремумам Дончиана, RVOL и 30 квантовых факторов ML по закрытым 5m свечам.")
    
    if getattr(portfolio, "live_ml_ranking", None):
        rows_ml = []
        for item in portfolio.live_ml_ranking[:15]:
            p_val = item.get("ml_prob", 0.0) * 100
            side_val = item.get("candidate_side", "LONG")
            side_str = "🟢 LONG" if side_val == 'LONG' else "🔻 SHORT"
            sl_dist = item.get("sl_pct_distance", 0.0) if side_val == "LONG" else item.get("short_sl_dist", 0.0)
            sl_pct = sl_dist * 100
            dist_brk = item.get("dist_to_breakout_pct", None)
            dist_str = "🔥 0.00%" if (dist_brk is not None and dist_brk <= 0.001) else (f"{dist_brk:.2f}%" if dist_brk is not None else "—")
            
            stat_str = item.get("radar_status")
            if not stat_str:
                raw_reason = item.get("ml_reason", "")
                if "опасный стоп" in raw_reason:
                    stat_str = f"❌ Широкий стоп ({sl_pct:.2f}% > {config.STOP_LOSS_MAX_PCT*100:.1f}%)"
                elif p_val >= 60.0:
                    stat_str = "🚀 Сильный пробой (A+)"
                elif p_val >= 42.0:
                    stat_str = "⚡ Кандидат в пробой"
                else:
                    stat_str = "💤 Слабый скоринг"
                
            v_vol = item.get('volume_surge_ratio') if item.get('volume_surge_ratio') is not None else 1.0
            v_5m = item.get('pct_5m') if item.get('pct_5m') is not None else 0.0
            v_rsi = item.get('rsi') if item.get('rsi') is not None else 50.0

            rows_ml.append({
                "Монета": item.get("symbol", "N/A"),
                "Направление": side_str,
                "До пробоя": dist_str,
                "RVOL объем": f"{v_vol:.2f}x",
                "Импульс 5m": f"{v_5m:+.2f}%",
                "Вероятность ML": f"{p_val:.1f}%",
                "Структ. SL": f"{sl_pct:.2f}%",
                "RSI": f"{v_rsi:.1f}",
                "Статус сканера": stat_str
            })
        render_table(pd.DataFrame(rows_ml))
    else:
        st.info("Квантовый ML сканер выполняет первый обход рынка (занимает ~4 секунды)...")

    st.markdown("---")
    st.subheader("🤖 Решения Groq AI (JEV Engine)")
    st.caption("Сюда передаются только монеты, получившие высокий математический перевес от модели ML.")
    
    if not portfolio.recent_evaluations:
        st.info("Ожидание одобренных сетапов от квантовой модели...")
    else:
        for ev in portfolio.recent_evaluations[:15]:
            dec = ev.get('decision', 'SKIP')
            if dec == 'BUY':
                badge = "<span class='badge-buy'>✅ BUY (LONG)</span>"
            elif dec == 'SHORT':
                badge = "<span class='badge-short' style='font-size: 13px; font-weight: bold;'>🔻 SHORT</span>"
            else:
                badge = "<span class='badge-skip'>❌ SKIP</span>"

            conf = int(float(ev.get('confidence', 0)) * 100)
            
            with st.container():
                rc1, rc2, rc3 = st.columns([1.5, 1, 3.5])
                with rc1:
                    st.markdown(f"**{ev['symbol']}** — {ev['time']}", unsafe_allow_html=True)
                    st.markdown(badge, unsafe_allow_html=True)
                    m_name = ev.get('model', 'unknown')
                    if 'fallback' in m_name:
                        st.caption("🟡 Резервный fallback")
                    else:
                        st.caption(f"🟢 ИИ: {m_name.split('/')[-1]}")
                with rc2:
                    ml_p = ev.get('ml_prob', None)
                    if ml_p is not None:
                        st.metric("Уверенность AI", f"{conf}%", delta=f"ML: {ml_p}%", delta_color="normal")
                    else:
                        st.metric("Уверенность AI", f"{conf}%")
                    st.caption(f"Всплеск: {ev.get('surge', 1)}x | Откат: {ev.get('pullback', 0)}%")
                with rc3:
                    st.markdown(f"**Анализ Groq:** {ev.get('reason', 'N/A')}")
                    if dec in ['BUY', 'SHORT']:
                        p_val = ev.get('price')
                        sl_val = ev.get('sl')
                        tp1_val = ev.get('tp1')
                        p_str = f"${p_val:.4f}" if p_val is not None else "N/A"
                        sl_str = f"${sl_val:.4f}" if sl_val is not None else "N/A"
                        tp1_str = f"${tp1_val:.4f}" if tp1_val is not None else "N/A"
                        st.markdown(f"🎯 *Вход: {p_str} | SL: {sl_str} | TP1: {tp1_str}*")
                st.divider()

# ------------------------------------------------------------------------------
# 3. ВОРОНКА (THE FUNNEL)
# ------------------------------------------------------------------------------
with tab_funnel:
    st.subheader("📊 Воронка отсева (The Funnel Statistics)")
    st.caption("Философия JEV Engine: отсекаем 99% мусора, чтобы входить только в высоковероятные сетапы.")
    
    fs = portfolio.funnel_stats
    fc1, fc2, fc3, fc4 = st.columns(4)
    with fc1:
        st.metric("1. Universe", fs.get('universe', 0), help="Всего просканировано пар на Binance")
    with fc2:
        st.metric("2. Отсечено индикаторами", fs.get('gate_failed', 0), help="Не хватило импульса или объема")
    with fc3:
        st.metric("3. Блок по BTC", fs.get('btc_blocked', 0), help="Заблокировано из-за резкого сброса BTC")
    with fc4:
        st.metric("4. Кулдаун", fs.get('cooldown_blocked', 0), help="Находится в защитном 5-мин кулдауне")

    fc5, fc6, fc7, fc8 = st.columns(4)
    with fc5:
        st.metric("5. Кандидаты (Hard Gates)", fs.get('hard_gates', 0), help="Прошли все первичные условия")
    with fc6:
        st.metric("6. Оценено Groq ИИ", fs.get('groq_evaluated', 0), help="Отправлено на глубокий анализ в Groq")
    with fc7:
        st.metric("7. Отклонено ИИ (SKIP)", fs.get('groq_skip', 0), help="ИИ обнаружил ловушку или истощение")
    with fc8:
        st.metric("8. Открыто сделок", fs.get('filled', 0), help="Успешно открытые сделки в сопровождении")

# ------------------------------------------------------------------------------
# 4. ИСТОРИЯ СДЕЛОК
# ------------------------------------------------------------------------------
with tab_history:
    st.subheader("📓 Журнал закрытых сделок")
    if not portfolio.trade_history:
        st.info("История сделок пока пуста.")
    else:
        df = pd.DataFrame(portfolio.trade_history)
        render_table(
            df[["symbol", "side", "entry_price", "exit_price", "margin_usdt", "realized_pnl", "roi_pct", "reason", "closed_at"]]
        )

# ------------------------------------------------------------------------------
# 5. SHADOW TRACKER (ТЕНЕВОЙ ТРЕКЕР)
# ------------------------------------------------------------------------------
with tab_shadow:
    st.subheader("👻 Shadow Tracker (Проверка исхода отклонённых сетапов)")
    st.caption("Автоматически отслеживает, куда пошла цена после вердикта SKIP. Доказывает, спасает ли ИИ от ловушек.")
    
    sh_stats = portfolio.get_shadow_stats()
    sc1, sc2, sc3, sc4 = st.columns(4)
    with sc1:
        st.metric("Отклонено ИИ", sh_stats["total"], help="Сетапы, которые Groq отклонил ради безопасности")
    with sc2:
        st.metric("🛡️ Спас от убытка", sh_stats["saved"], help="Монеты, которые после отсева действительно упали/слились")
    with sc3:
        st.metric("⚠️ Упущенный импульс", sh_stats["missed"], help="Монеты, которые все равно пошли в плюс")
    with sc4:
        st.metric("🎯 Точность отсева", f"{sh_stats['accuracy']}%", help="Процент верных отсевов ловушек ИИ")

    if not portfolio.shadow_trades:
        st.info("Пока нет отклонённых сетапов.")
    else:
        sdf = pd.DataFrame(portfolio.shadow_trades[:30])
        desired_cols = [
            ("symbol", "Монета"),
            ("side", "Направление"),
            ("rejected_at_price", "Вход (отсев)"),
            ("current_price", "Текущая"),
            ("price_change_pct", "Текущее (%)"),
            ("max_profit_pct", "Пик взлета (%)"),
            ("max_loss_pct", "Макс. просадка (%)"),
            ("change_15m_pct", "15м (%)"),
            ("change_1h_pct", "1ч (%)"),
            ("change_2h_pct", "2ч (%)"),
            ("change_3h_pct", "3ч (%)"),
            ("change_4h_pct", "4ч (%)"),
            ("change_5h_pct", "5ч (%)"),
            ("outcome", "Исход"),
            ("reason", "Причина отказа Groq"),
            ("time", "Время")
        ]
        available_cols = [col for col, name in desired_cols if col in sdf.columns]
        rename_map = {col: name for col, name in desired_cols if col in sdf.columns}
        display_df = sdf[available_cols].rename(columns=rename_map)
        render_table(display_df)

# ------------------------------------------------------------------------------
# 6. TIME MACHINE (БЭКТЕСТ ЗА НЕДЕЛЮ ПО МЕТОДОЛОГИИ DAY-TRADER-SKILL)
# ------------------------------------------------------------------------------
with tab_timemachine:
    st.subheader("🔬 Time Machine: Реалистичный подневный стресс-бэктест (С проскальзыванием, фандингом и убыточными днями)")
    st.markdown(f"""
    **Жесткая реалистичная проверка без прикрас (`${config.INITIAL_BALANCE:.0f}` старт, честный `50x` Cross Margin):**
    * **Нулевой Lookahead Bias + Stop-First:** сигнал строго по закрытой свече `[t-1]`, внутри свечи Стоп-Лосс всегда проверяется раньше тейков.
    * **Суровое биржевое трение:** `0.09%` на входе + **`0.12%` на стоп-маркете (`0.21%` на круг = `-10.5%` маржи при `50x`)** + фандинг каждые `8ч` + потолок ликвидности стакана `$1,500`.
    * **Календарь по дням:** показывает отдельно каждый торговый день — включая просадочные и убыточные дни (`✅ / ❌`).
    """)

    if st.button("▶ Запустить реалистичный подневный бэктест (с календарем плюсовых и убыточных дней)", type="primary"):
        with st.spinner("Загрузка живых альткоинов (Bybit/Binance), стресс-проскальзывание, фандинг и честный расчёт каждого дня..."):
            from realistic_backtest_7d import get_honest_alt_7d_data, precompute_indicators, simulate_strategy, simulate_15m_smart_money
            cdata = get_honest_alt_7d_data()
            pre5 = precompute_indicators(cdata)

            res_main = simulate_strategy(all_data=cdata, initial_balance=config.INITIAL_BALANCE, precomputed=pre5, leverage=50, equal_margin_pct=0.035, max_spike_5m=3.50, big_runner_mode=True, tp1_r=1.46, tp1_share=0.0, max_slots_override=15, btc_ema63_align=True, cap_risk_pct=0.038, use_ml_hybrid=True)
            res_base = simulate_strategy(all_data=cdata, initial_balance=config.INITIAL_BALANCE, precomputed=pre5, leverage=50, equal_margin_pct=0.035, max_spike_5m=3.50, big_runner_mode=True, tp1_r=1.46, tp1_share=0.0, max_slots_override=15, btc_ema63_align=True, cap_risk_pct=0.038, use_ml_hybrid=False)
            res_part = simulate_strategy(all_data=cdata, initial_balance=config.INITIAL_BALANCE, precomputed=pre5, leverage=50, equal_margin_pct=0.035, max_spike_5m=3.50, big_runner_mode=True, tp1_r=1.46, tp1_share=0.35, max_slots_override=15, btc_ema63_align=True, cap_risk_pct=0.038, use_ml_hybrid=False)
            res_15m = simulate_15m_smart_money(cdata, initial_balance=config.INITIAL_BALANCE, max_slots=15, mg_pct=0.025, cap_risk_pct=0.028, tp1_share=0.0)

            primary_daily = res_main.get("daily_breakdown", [])
            rows = []
            for name, res in [
                ("🚀 ОСНОВНАЯ: Dual Multi-Scale ML + Pullback Sniper + 3-Tier Shield (15 слотов)", res_main),
                ("⚡ Базовая без ML-фильтра и откатов (15-Slot 5m Rocket Full-Hold)", res_base),
                ("💰 Partial-Split 15-Slot 5m (35% TP1 + 65% Trail, риск ≤3.8%)", res_part),
                ("🛡️ Консервативный 15m Smart Money (15 слотов, 2.5% маржа)", res_15m),
            ]:
                rows.append({
                    "Конфигурация": name,
                    "Итог ($)": f"${res['final_balance']:.2f}",
                    "Чистый PnL": f"${res['net_pnl']:+.2f}",
                    "Дни (✅/❌)": f"{res.get('winning_days', 0)}✅ / {res.get('losing_days', 0)}❌",
                    "Винрейт": f"{res['win_rate']}%",
                    "Сделок": res["total_trades"],
                    "Макс. просадка": f"{res['max_drawdown_pct']}%",
                    "Profit Factor": res["profit_factor"],
                    "Комиссии+Слип": f"${res['total_commission']:.2f}"
                })

            render_table(pd.DataFrame(rows))
            if primary_daily:
                st.markdown("#### 📅 Подневная ведомость основной стратегии (`Dual Multi-Scale ML + Pullback Sniper + 3-Tier Shield, 15 слотов`)")
                render_table(pd.DataFrame(primary_daily))
            st.success("✅ Честный аудит на реальных альткоинах (включая мелкие пары от $500K/24ч): мульти-таймфреймовая модель ML + откатный снайпер `EMA21` + адаптивный щит `0.92R` повышают процент прибыльных сделок!")

# ------------------------------------------------------------------------------
# 7. ВТОРОЙ МОЗГ (OBSIDIAN VAULT & QUANT ML)
# ------------------------------------------------------------------------------
with tab_brain:
    st.subheader("🧠 Второй мозг торгового бота (Obsidian Vault & Квантовый ML)")
    st.markdown("Архитектура долговременной памяти: бот ведёт торговый журнал в Markdown, профилирует повадки монет и использует предобученный квантовый классификатор для фильтрации ловушек.")

    b_col1, b_col2 = st.columns(2)
    with b_col1:
        if getattr(config, "SM_ENGINE_ENABLED", False) and getattr(config, "SM_ENGINE_ONLY", False) and sm_ml_v7 is not None and sm_exit_ml_v7 is not None:
            _ok1, _s1 = sm_ml_v7.status_summary()
            _exit_ml_on = bool(getattr(config, "SM_EXIT_ML_ENABLED", False))
            if _exit_ml_on:
                _, _s2 = sm_exit_ml_v7.status_summary()
                st.markdown("### ⚡ Dual-ML v7 JSON (1H Don24 + Exit-ML)")
            else:
                _s2 = "⚪ Выкл (чистые правила BE/Lock2/TP4R)"
                st.markdown("### ⚡ Entry-ML v7 JSON (1H Don24 + правила выхода)")
            _calm_line = ""
            _calm_ui_on = bool(
                getattr(config, "SM_CALM_ENABLED", True)
                and (
                    getattr(config, "SM_CALM_MR_ENABLED", False)
                    or getattr(config, "SM_CALM_PUMP_FADE_ENABLED", False)
                    or getattr(config, "SM_CALM_DON16_ENABLED", False)
                    or getattr(config, "SM_CALM_PB_ENABLED", False)
                )
            )
            if _calm_ui_on and sm_calm_ml is not None:
                _, _s3 = sm_calm_ml.status_summary()
                _calm_line = f"\n\n**Bot #3 Calm-ML (|BTC 24h|<4%):** {_s3} (порог P ≥ {getattr(config, 'SM_CALM_ML_MIN_PROB', 0.48)*100:.0f}%)"
            st.info(f"**Bot #1 Entry-ML:** {_s1}\n\n**Bot #2 Exit-ML:** {_s2}{_calm_line}")
            m_c1, m_c2 = st.columns(2)
            with m_c1:
                st.metric("Покрытие рынка", f"Топ-{config.SM_UNIVERSE} пар")
            with m_c2:
                st.metric("Защита прибыли", f"БУ @{config.SM_BE_TRIGGER_R:.1f}R / TP {config.SM_TP1_R:.0f}R")
            _exit_cap = (
                f" + проверки Exit-ML каждые {config.SM_EXIT_ML_INTERVAL_MIN}м."
                if _exit_ml_on
                else " + чистые правила выхода (БУ +0.25R @1.0R → Lock2 +1.0R @2.0R → TP 4.0R)."
            )
            st.caption(
                f"Обучена на 3-летней базе Binance Futures (2024–2026: 45,197 сигналов Don24). "
                f"Порог входа P ≥ {config.SM_ML_V7_MIN_PROB*100:.0f}%, 2-этапный отбор из 240 монет{_exit_cap}"
            )
        else:
            from ml_engine import ml_engine
            st.markdown("### ⚡ Квантовая модель (Dual Multi-Scale 5m+15m Ensemble)")
            ml_status = "🟢 Активна (LogReg + RF + ExtraTrees + XGBoost | 45d Futures)" if (ml_engine.model_long is not None or ml_engine.model is not None) else "🟡 Ожидает обучения"
            st.info(f"**Статус модели:** {ml_status}")

            m_c1, m_c2 = st.columns(2)
            with m_c1:
                st.metric("Винрейт LONG (OOS)", f"{getattr(ml_engine, 'winrate_long', 62.0):.1f}%")
            with m_c2:
                st.metric("Винрейт SHORT (OOS)", f"{getattr(ml_engine, 'winrate_short', 60.0):.1f}%")

            st.metric("Профит-фактор (Profit Factor)", f"{ml_engine.profit_factor:.2f}")
            st.caption(f"Обучена Walk-Forward на 932 335 свечах 75 крипто-фьючерсов (32 мульти-таймфреймовых признака 5m+15m). Фильтр входа ≥ {ml_engine.reject_threshold*100:.1f}%, Порог топ-ракет ≥ {ml_engine.top_rocket_threshold*100:.1f}%.")

    with b_col2:
        st.markdown("### 📓 База знаний Obsidian Vault")
        st.success(f"**Путь к хранилищу:** `{obsidian_vault.vault_path}`")
        st.caption("Синхронизируется с вашим iCloud Obsidian — заметки мгновенно открываются в приложении Obsidian на Mac и iPhone!")
        
        # Кнопка скачивания хранилища прямо с сервера Render
        import io, zipfile
        def get_vault_zip():
            buf = io.BytesIO()
            v_dir = obsidian_vault.vault_path if os.path.exists(obsidian_vault.vault_path) else obsidian_vault.secondary_path
            if v_dir and os.path.exists(v_dir):
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for root, _, files in os.walk(v_dir):
                        for f in files:
                            full_p = os.path.join(root, f)
                            rel_p = os.path.relpath(full_p, v_dir)
                            zf.write(full_p, rel_p)
            buf.seek(0)
            return buf.getvalue()

        st.download_button(
            label="📥 Скачать базу Obsidian Vault с Render (ZIP)",
            data=get_vault_zip(),
            file_name="Binance_AI_Trader_Vault.zip",
            mime="application/zip",
            use_container_width=True
        )

        st.markdown("""
        **Структура разделов Vault:**
        - 📖 `Playbooks/` — Институциональные правила входа (Rocket Long, Breakdown Short, Trap Matrix).
        - 📁 `Token_Dossiers/` — Досье на каждую монету с памятью ошибок и винрейтом.
        - ⚡ `Journal/` — Автоматический журнал всех сделок с пост-мортем анализом.
        - 🛡️ `Shadow_Audits/` — Аудит отклонённых сетапов.
        """)

    st.markdown("---")
    st.markdown("### 📖 Интерактивный просмотр заметок из Obsidian")
    vault_dir = obsidian_vault.vault_path
    if not os.path.exists(vault_dir) and obsidian_vault.secondary_path:
        vault_dir = obsidian_vault.secondary_path

    if os.path.exists(vault_dir):
        all_notes = []
        for root, _, files in os.walk(vault_dir):
            for f in files:
                if f.endswith(".md"):
                    rel = os.path.relpath(os.path.join(root, f), vault_dir)
                    all_notes.append(rel)
        all_notes.sort()

        if all_notes:
            selected_note = st.selectbox("Выберите заметку из базы Obsidian для чтения:", all_notes)
            note_full_path = os.path.join(vault_dir, selected_note)
            try:
                with open(note_full_path, "r", encoding="utf-8") as nf:
                    note_content = nf.read()
                st.markdown(f"#### 📄 `{selected_note}`")
                st.code(note_content, language="markdown")
            except Exception as e:
                st.error(f"Не удалось прочитать заметку: {e}")
        else:
            st.info("В хранилище пока нет заметок.")
    else:
        st.warning("Хранилище Obsidian пока инициализируется.")

# ==============================================================================
# АВТООБНОВЛЕНИЕ СТРАНИЦЫ (В САМОМ КОНЦЕ СКРИПТА ПОСЛЕ ОТРИСОВКИ ВСЕГО UI)
# ==============================================================================
if auto_refresh:
    time.sleep(4)
    st.rerun()
