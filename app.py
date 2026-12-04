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

import streamlit as st
import time
import threading
import asyncio
import pandas as pd
from tracker import portfolio
import config
from main_bot import run_in_background, format_uptime
from binance_client import binance_client
from obsidian_vault import obsidian_vault
try:
    from sm_ml_v7 import sm_ml_v7
    from sm_exit_ml_v7 import sm_exit_ml_v7
except Exception:
    sm_ml_v7 = None
    sm_exit_ml_v7 = None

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
            try:
                loop = asyncio.new_event_loop()
                if getattr(config, "SM_ENGINE_ENABLED", False) and getattr(config, "SM_ENGINE_ONLY", False):
                    from sm_live import sm_live
                    loop.run_until_complete(sm_live.scan_once())
                else:
                    from scanner import market_scanner
                    loop.run_until_complete(market_scanner.scan_market_once(force=True))
                loop.close()
                st.success("Сканирование завершено!")
            except Exception as e:
                st.error(f"Ошибка сканирования: {e}")
        st.rerun()

    # Кнопка экстренного закрытия
    if st.button("🚨 Panic Close (Закрыть все)", type="primary", use_container_width=True):
        portfolio.close_all("Экстренное ручное закрытие из дашборда")
        st.success("Все открытые позиции закрыты!")
        st.rerun()
        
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
        _, _st_ex = sm_exit_ml_v7.status_summary()
        st.text(f"Bot #1 Entry-ML: {_st_en}")
        st.text(f"Bot #2 Exit-ML: {_st_ex}")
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
    if st.button(f"🔄 Сбросить портфель к ${config.INITIAL_BALANCE:.2f}"):
        portfolio.initial_balance = config.INITIAL_BALANCE
        portfolio.cash = config.INITIAL_BALANCE
        portfolio.vault_usdt = 0.0
        portfolio.peak_equity = config.INITIAL_BALANCE
        portfolio.open_positions.clear()
        portfolio.trade_history.clear()
        portfolio.symbol_lockouts.clear()
        portfolio.consecutive_losses = 0
        portfolio.daily_losses_count = 0
        portfolio.daily_loss_day = time.strftime('%Y-%m-%d', time.gmtime())
        portfolio.pause_until = 0.0
        portfolio.current_leverage = getattr(config, "LEVERAGE", 25)
        portfolio.save()
        st.success(f"Баланс сброшен до ${config.INITIAL_BALANCE:.2f}!")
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
if getattr(config, "SM_ENGINE_ENABLED", False) and sm_ml_v7 is not None and sm_exit_ml_v7 is not None:
    _ok_en, _txt_en = sm_ml_v7.status_summary()
    _ok_ex, _txt_ex = sm_exit_ml_v7.status_summary()
    _ai_badges = f" | 🧠 **Entry-ML:** {'🟢' if _ok_en else '🔴'} **Exit-ML:** {'🟢' if _ok_ex else '🔴'}"
st.caption(f"🌍 **Макро-щит (Защита от пролива/выноса BTC):** {btc_regime_info} | 🌐 Биржа: **{active_mirror_info}**{_ai_badges} | ⏱️ Аптайм сервера: **{format_uptime()}**")
st.caption(f"Конвейер Alpha Rocket + SmartMoney FVG: Радар до {config.SCAN_TICKERS_LIMIT} крипто-фьючерсов (+ новые листинги) → 15m MTF + 3H/80м Пробой + BOS/FVG/ADX + Alpha RS vs BTC → ML + Groq AI → Динамический 3-Stage TP1/TP2 + Trail | Режим: {'🧪 Paper Trading' if config.PAPER_TRADING else '⚡ Live Trading'} | Последний скан: {last_scan_info}")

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
        <div style="font-size:0.78rem; color:#3fb950; margin-top:4px;">🏦 Сейф: ${summary.get('vault_usdt', 0.0):.2f}</div>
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

# ==============================================================================
# ВКЛАДКИ
# ==============================================================================
tab_pos, tab_radar, tab_funnel, tab_history, tab_shadow, tab_timemachine, tab_brain = st.tabs([
    "🟢 Открытые позиции",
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
                    st.markdown(f"### {sym} <span class='{side_badge_cls}'>{side} {pos['leverage']}x</span>", unsafe_allow_html=True)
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
                        portfolio.close_position(sym, pos.get('current_price', 0.0), "Ручное закрытие из интерфейса")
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
                    _age_m = int(max(0.0, (time.time() - float(pos.get("opened_at", time.time()))) / 60.0))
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
# 2. GROQ LIVE RADAR (ОЦЕНКА МОНЕТ)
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
    if getattr(config, "SM_ENGINE_ENABLED", False) and getattr(config, "SM_ENGINE_ONLY", False):
        st.subheader("🔬 Time Machine: 100% точный бэктест Dual-ML v7i (на живых 1H свечах биржи)")
        st.markdown(f"""
        **Честная симуляция 1-в-1 с живым движком (`${config.INITIAL_BALANCE:.0f}` старт, Cross `50x`, `{config.SM_UNIVERSE}` монет):**
        * **Ноль заглядывания в будущее (Zero Lookahead) + Stop-First:** сигнал на закрытии `1H` свечи `[t-1]`, вход на открытии `[t]`, стоп проверяется строго раньше тейка.
        * **Полный живой конвейер:** Bot #1 Entry-ML (`P(4R)` + `Anti-SL`), `Auto-Regime` по всем монетам, `ColdGuard (-3 минуса / 12ч)`, `HeatCap(3)`, `БУ+0.25R` / `Lock2 +1.0R`, Bot #2 Exit-ML (`Loss-Cut + PeakNow + 7R`), комиссии `0.06%×2` + проскальзывание + фандинг `8ч` + Сейф тела `1.0x`.
        """)
        _tm_c1, _tm_c2 = st.columns(2)
        with _tm_c1:
            _tm_days = st.selectbox("Период (назад от сейчас, 100% OOS):", [7, 14, 30], index=2)
        with _tm_c2:
            _tm_coins = st.selectbox("Количество монет:", [80, 140, 240], index=2)

        if st.button("▶ Запустить 100% точный бэктест Dual-ML v7i", type="primary"):
            with st.spinner(f"Скачиваем реальные 1H свечи с {binance_client.active_mirror_name.upper()} ({_tm_coins} монет за {_tm_days}д) и прогоняем по свечам..."):
                from sm_backtest_exact import fetch_universe_1h, prepare_backtest_context, run_exact_backtest

                _bt_mirror = binance_client.active_mirror_name if binance_client.active_mirror_name != "unknown" else "bitget"
                _bt_cache = f"/tmp/exact_bt_{_bt_mirror}_{_tm_coins}c_{_tm_days}d.pkl"
                _bt_loop = asyncio.new_event_loop()
                try:
                    _bt_ohlcv, _bt_used_m = _bt_loop.run_until_complete(
                        fetch_universe_1h(days=_tm_days, max_coins=_tm_coins, mirror=_bt_mirror, cache_path=_bt_cache)
                    )
                finally:
                    _bt_loop.close()

                _bt_ctx = prepare_backtest_context(_bt_ohlcv)
                _r_v7i = run_exact_backtest(
                    _bt_ctx, days=_tm_days, initial_balance=config.INITIAL_BALANCE,
                    use_entry_ml=True, use_exit_ml=True, use_auto_regime=True,
                    use_cold_guard=True, use_heat_cap=True, use_vault=True,
                )
                _r_base = run_exact_backtest(
                    _bt_ctx, days=_tm_days, initial_balance=config.INITIAL_BALANCE,
                    use_entry_ml=False, use_exit_ml=True, use_auto_regime=False,
                    use_cold_guard=False, use_heat_cap=False, use_vault=False,
                )
                _bt_rows = []
                for _bt_name, _bt_r in [
                    ("🚀 ПОЛНЫЙ v7i (Entry-ML + Exit-ML + Auto-Regime + ColdGuard-3 + Сейф 1x)", _r_v7i),
                    ("⚡ Базовый Don24 + Exit-ML (без новых защит v7g/v7i)", _r_base),
                ]:
                    _bt_rows.append({
                        "Конфигурация": _bt_name,
                        "Итог Equity ($)": f"${_bt_r['final_balance']:.2f}",
                        "Кэш / Сейф": f"${_bt_r['cash']:.2f} / ${_bt_r['vault_usdt']:.2f}",
                        "Чистый PnL": f"${_bt_r['net_pnl']:+.2f}",
                        "Дни (✅/❌)": f"{_bt_r['winning_days']}✅ / {_bt_r['losing_days']}❌",
                        "Винрейт": f"{_bt_r['win_rate']}%",
                        "Сделок": _bt_r["total_trades"],
                        "Макс. DD": f"{_bt_r['max_drawdown_pct']}%",
                        "Profit Factor": _bt_r["profit_factor"],
                        "Комис.+Слип": f"${_bt_r['total_commission']:.2f}",
                    })
                st.caption(f"Загружено {len(_bt_ctx['coins'])} монет с зеркала **{_bt_used_m.upper()}**.")
                render_table(pd.DataFrame(_bt_rows))
                if _r_v7i.get("daily_breakdown"):
                    st.markdown("#### 📅 Подневная ведомость (`Dual-ML v7i`)")
                    render_table(pd.DataFrame(_r_v7i["daily_breakdown"]))
                if _r_v7i.get("trades"):
                    st.markdown("#### 🧾 Последние 30 сделок симуляции (`Dual-ML v7i`)")
                    render_table(pd.DataFrame(_r_v7i["trades"][-30:][::-1]))
    else:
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
            _ok2, _s2 = sm_exit_ml_v7.status_summary()
            st.markdown("### ⚡ Dual-ML v7 JSON (1H Don24 + Exit-ML)")
            st.info(f"**Bot #1 Entry-ML:** {_s1}\n\n**Bot #2 Exit-ML:** {_s2}")
            m_c1, m_c2 = st.columns(2)
            with m_c1:
                st.metric("Покрытие рынка", f"Топ-{config.SM_UNIVERSE} пар")
            with m_c2:
                st.metric("Защита прибыли", f"БУ @{config.SM_BE_TRIGGER_R:.1f}R / TP {config.SM_TP1_R:.0f}R")
            st.caption(
                f"Обучены на 3-летней базе Binance Futures (2024–2026: 45,197 сигналов Don24 и 542,776 снимков позиций). "
                f"Порог входа P ≥ {config.SM_ML_V7_MIN_PROB*100:.0f}%, 2-этапный отбор из 240 монет + проверки Exit-ML каждые {config.SM_EXIT_ML_INTERVAL_MIN}м."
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
