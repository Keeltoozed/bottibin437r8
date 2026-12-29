import asyncio
import time
from ml_engine import ml_engine
from quant_features import extract_features_from_candles
from tracker import portfolio
from obsidian_vault import obsidian_vault
from binance_client import binance_client
from groq_engine import groq_engine
import config


async def run_suite():
    print("=" * 78)
    print("🧪 СТАРТ ПОЛНОГО КОМПЛЕКСНОГО ТЕСТИРОВАНИЯ STRUCTURAL ROCKET HUNTER (v9.4)")
    print("=" * 78)

    # Полная изоляция тестов от боевых файлов portfolio.json и Obsidian Vault!
    portfolio.persist_enabled = False
    obsidian_vault.enabled = False

    # 1. ТЕСТ CLOSED-CANDLE ML ENGINE (ЗАЩИТА ОТ 3-СЕКУНДНОЙ ПУСТОЙ СВЕЧИ)
    print("\n[ТЕСТ 1/8] Проверка Dual Quant ML Engine и защиты от незакрытой свечи...")
    assert ml_engine.model_long is not None or ml_engine.model is not None, "LONG модель не загружена"
    assert ml_engine.model_short is not None, "SHORT модель не загружена"

    now_ms = int(time.time() * 1000)
    synthetic_candles = []
    p = 100.0
    for i in range(25):
        p += 0.05
        synthetic_candles.append({
            "time": now_ms - (26 - i) * 300_000,
            "open": p - 0.05, "high": p + 0.05, "low": p - 0.06, "close": p,
            "volume": 1000.0, "quote_vol": 100_000.0
        })
    # Предпоследняя свеча [-2] — закрытый мощный Marubozu пробой на 3.5x объеме!
    synthetic_candles.append({
        "time": now_ms - 300_000,
        "open": p, "high": p * 1.015, "low": p * 0.9998, "close": p * 1.0145,
        "volume": 3500.0, "quote_vol": 350_000.0
    })
    # Последняя свеча [-1] — только что открылась 2 секунды назад с микро-объемом 50 USDT!
    synthetic_candles.append({
        "time": now_ms - 2_000,
        "open": p * 1.0145, "high": p * 1.0146, "low": p * 1.0144, "close": p * 1.0145,
        "volume": 0.5, "quote_vol": 50.0
    })

    feat_row = extract_features_from_candles(synthetic_candles, side="LONG")
    assert feat_row is not None and not feat_row.empty
    extracted_rvol = float(feat_row["rvol"].iloc[0])
    assert extracted_rvol > 2.5, f"Ожидался RVOL закрытой свечи > 2.5x, получено {extracted_rvol:.2f}x (баг незакрытой свечи!)"
    ml_ok = ml_engine.evaluate_candidate({"symbol": "TESTUSDT", "candidate_side": "LONG", "candles": synthetic_candles, "pct_5m": 1.45, "volume_surge_ratio": extracted_rvol, "rsi": 62.0})
    ml_bad = ml_engine.evaluate_candidate({"symbol": "ACEUSDT", "candidate_side": "LONG", "candles": synthetic_candles, "pct_5m": -5.78, "volume_surge_ratio": 4.88, "rsi": 35.0})
    assert ml_ok["ml_active"] and 0.1 < ml_ok["ml_probability"] < 0.99 and ml_bad["ml_probability"] < 0.30, f"Некорректный ML-скоринг: ok={ml_ok}, bad={ml_bad}"
    print(f"  ✓ ML оценивает закрытый сигнальный бар (RVOL={extracted_rvol:.2f}x, prob={ml_ok['ml_probability']*100:.1f}%), игнорируя пустую живую свечу и блокируя встречный слив ({ml_bad['ml_probability']*100:.1f}%)!")

    # 2. ТЕСТ СТРУКТУРНОГО АНАЛИЗА BINANCE И РАДАРА 180 ПАР
    print("\n[ТЕСТ 2/8] Проверка подключения к Binance, BTC-щита и радара пробоев...")
    btc_reg = await binance_client.fetch_btc_regime()
    print(f"  ✓ Статус Bitcoin: {btc_reg['status_str']}")
    tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    assert len(tickers) >= 30, f"Радар вернул слишком мало пар: {len(tickers)}"
    sol_analysis = await binance_client.fetch_candles_analysis("SOLUSDT", interval="5m", limit=200)
    assert sol_analysis is not None and "is_breakout_long" in sol_analysis and "close_strength_long" in sol_analysis
    assert "adx14" in sol_analysis and "ema200" in sol_analysis and "has_fvg_bull" in sol_analysis and "ema63" in sol_analysis
    assert "high_12h" in sol_analysis and "anti_wall_long_ok" in sol_analysis and "min_recent_5m_qvol" in sol_analysis
    assert config.ALT_FUTURES_MIN_AVG_5M_VOL >= 2500.0 and config.ENABLE_12H_WALL_GUARD is True
    assert config.INITIAL_BALANCE == 160.0 and config.LEVERAGE == 50 and config.MAX_CONCURRENT_POSITIONS == 15 and config.MAX_SAME_SIDE_POSITIONS == 15 and config.TTL_HOURS == 24
    assert binance_client.last_full_market_count >= 250, f"Полный скринер должен покрывать >= 250 пар, получено {binance_client.last_full_market_count}"
    print(f"  ✓ Скринер охватил {binance_client.last_full_market_count} пар рынка → топ-{len(tickers)} в разборе; SOLUSDT корректен (CLV={sol_analysis['close_strength_long']}, ADX={sol_analysis['adx14']}, 50x/15slots)")

    # 3. ТЕСТ ДИНАМИЧЕСКОГО 3-STAGE ВЫХОДА (TP1 + TP2 + TRAIL + СВОБОДНЫЙ СЛОТ)
    print("\n[ТЕСТ 3/8] Проверка динамического 3-ступенчатого выхода (TP1 + TP2 + Parabolic Trail + 4 слота)...")
    portfolio.open_positions.clear()
    portfolio.trade_history.clear()
    portfolio.symbol_lockouts.clear()
    portfolio.consecutive_losses = 0
    portfolio.daily_losses_count = 0
    portfolio.pause_until = 0.0
    portfolio.cash = 100.0
    portfolio.peak_equity = 100.0

    from scanner import market_scanner
    assert config.FULL_HOLD_MODE is True, "Основная стратегия по умолчанию должна быть FULL_HOLD_MODE=True (100% без вытаскиваний)!"
    fh_plan = market_scanner.compute_dynamic_exit_plan(
        {"breakout_type": "SQUEEZE_80M", "atr14_pct": 0.008, "adx14": 24.0, "has_fvg_bull": True},
        side="LONG", sl_dist=0.012
    )
    assert fh_plan["profile"] == "EXPLOSIVE_FVG" and fh_plan["tp1_r"] == 1.46 and fh_plan["tp2_r"] == 2.25 and fh_plan["tp1_share"] == 0.0 and fh_plan["tp2_share"] == 0.0

    # Проверяем основную стратегию Full-Hold 100% (Lock1 -> Lock2 -> все 100% объема ловят ракету +12%!)
    assert portfolio.open_position("FULLHOLDUSDT", "LONG", 10.0, 3.00, 9.88, 10.228, 10.360, "FullHold 100% Test", leverage=50, atr_pct=0.008, risk_usd=1.80, exit_plan=fh_plan)
    portfolio.open_positions["FULLHOLDUSDT"]["tp1_hit"] = True
    portfolio.open_positions["FULLHOLDUSDT"]["wick_sl"] = 10.048
    portfolio.open_positions["FULLHOLDUSDT"]["breakeven_set"] = True
    portfolio.open_positions["FULLHOLDUSDT"].setdefault("partial_notes", []).append("Lock1(БУ+)")
    portfolio.open_positions["FULLHOLDUSDT"]["tp2_hit"] = True
    portfolio.open_positions["FULLHOLDUSDT"]["wick_sl"] = 10.186
    portfolio.open_positions["FULLHOLDUSDT"]["partial_notes"].append("Lock2(Профит)")
    assert abs(portfolio.open_positions["FULLHOLDUSDT"]["margin_usdt"] - 3.00) < 1e-6, "В Full-Hold 100% маржи ($3.00) обязаны оставаться в сделке!"
    portfolio.close_position("FULLHOLDUSDT", 11.20, "🚀 Big-Runner Rocket Trail", partial_pct=1.0)
    fh_rec = portfolio.trade_history.pop()
    assert fh_rec["realized_pnl"] > 17.5 and "Lock1(БУ+)" in fh_rec["reason"] and "Lock2(Профит)" in fh_rec["reason"]
    print(f"  ✓ Основная стратегия Full-Hold 100% подтверждена: $3.00 @ 50x на +12% дали ${fh_rec['realized_pnl']:+.2f} ({fh_rec['roi_pct']:+.1f}%) целиком без резки объема!")
    portfolio.cash = 100.0

    # Проверяем также альтернативный режим Partial-Split (FULL_HOLD_MODE=False: 35% + 25% + 40%)
    config.FULL_HOLD_MODE = False
    dyn_plan = market_scanner.compute_dynamic_exit_plan(
        {"breakout_type": "SQUEEZE_80M", "atr14_pct": 0.008, "adx14": 24.0, "has_fvg_bull": True},
        side="LONG", sl_dist=0.012
    )
    assert dyn_plan["profile"] == "EXPLOSIVE_FVG" and dyn_plan["tp1_r"] == 1.46 and dyn_plan["tp2_r"] == 2.25 and dyn_plan["tp1_share"] == 0.35
    rug_plan = market_scanner.compute_dynamic_exit_plan(
        {"breakout_type": "RUG_SHORT", "atr14_pct": 0.015, "adx14": 22.0, "has_fvg_bear": True},
        side="SHORT", sl_dist=0.025
    )
    assert rug_plan["profile"] == "FAST_RUG_DUMP" and rug_plan["tp1_r"] == 1.25 and rug_plan["tp2_r"] == 1.95
    config.FULL_HOLD_MODE = True

    opened = portfolio.open_position(
        symbol="GUAUSDT", side="LONG", entry_price=10.0, size_usdt=16.00,
        wick_sl=9.88, tp1=10.228, tp2=10.360, groq_reason="Dynamic 3-TP BigRunner Test",
        leverage=25, atr_pct=0.008, risk_usd=4.00, exit_plan=dyn_plan
    )
    assert opened
    summary_open = portfolio.get_portfolio_summary()
    assert abs(summary_open["equity"] - 100.0) < 0.01, f"Equity при открытии должен быть $100.00, а не ${summary_open['equity']}"
    assert int(getattr(config, "TIME_STOP_MINUTES", 0)) == 0, "Time-Stop по умолчанию должен быть 0 (отключен)!"
    print(f"  ✓ Позиция открыта ({dyn_plan['profile']}): Cash=${summary_open['cash']:.2f}, Залог=${summary_open['locked_margin']:.2f}, Equity=${summary_open['equity']:.2f}")

    # Шаг 1: TP1 (+1.90R) -> забираем 35% в кэш, SL -> +0.40R
    portfolio.open_positions["GUAUSDT"]["tp1_hit"] = True
    portfolio.open_positions["GUAUSDT"]["wick_sl"] = 10.048
    portfolio.open_positions["GUAUSDT"]["breakeven_set"] = True
    portfolio.close_position("GUAUSDT", 10.228, f"🎯 TP1 {dyn_plan['tp1_r']:.2f}R: 35% в кэш", partial_pct=dyn_plan["tp1_share"])
    assert "GUAUSDT" in portfolio.open_positions and abs(portfolio.open_positions["GUAUSDT"]["margin_usdt"] - 10.40) < 0.05

    # Шаг 2: TP2 (+3.00R) -> забираем еще 25% от старта (rem_frac = 0.25/0.65) -> в ранере остается 40% ($6.40)!
    portfolio.open_positions["GUAUSDT"]["tp2_hit"] = True
    rem_frac = dyn_plan["tp2_share"] / (1.0 - dyn_plan["tp1_share"])
    portfolio.close_position("GUAUSDT", 10.360, f"🚀 TP2 {dyn_plan['tp2_r']:.2f}R: еще 25% в кэш", partial_pct=rem_frac)
    assert "GUAUSDT" in portfolio.open_positions and abs(portfolio.open_positions["GUAUSDT"]["margin_usdt"] - 6.40) < 0.05
    assert len(portfolio.trade_history) == 0, "Частичные TP1+TP2 не должны дробить сделку в статистике!"

    # Проверяем, что безрисковый Moonbag (tp1_hit=True) НЕ блокирует открытие до 4 активных ракет параллельно!
    assert portfolio.open_position("LISTAUSDT", "LONG", 1.0, 10.0, 0.985, 1.025, 1.09, "Wave 1", 25)
    assert portfolio.open_position("EVAAUSDT", "SHORT", 2.0, 10.0, 2.03, 1.95, 1.82, "Rug Short", 25)
    assert portfolio.open_position("BTWUSDT", "LONG", 0.5, 10.0, 0.492, 0.514, 0.545, "Wave 2", 25)
    assert portfolio.open_position("MMTUSDT", "LONG", 1.5, 10.0, 1.47, 1.54, 1.65, "Wave 3", 25)
    print("  ✓ Безрисковый 30% Moonbag не блокирует слоты: успешно открыты 4 активные ракеты параллельно (4+1)!")
    for s_c, p_c in [("LISTAUSDT", 1.0), ("EVAAUSDT", 2.0), ("BTWUSDT", 0.5), ("MMTUSDT", 1.5)]:
        portfolio.close_position(s_c, p_c, "Cleanup", partial_pct=1.0)
    portfolio.trade_history.clear()
    portfolio.symbol_lockouts.clear()
    portfolio.daily_losses_count = 0
    portfolio.consecutive_losses = 0

    # Шаг 3: Ракета взлетает на +12% ($11.20) и закрывается по Parabolic Trail!
    portfolio.close_position("GUAUSDT", 11.20, "🚀 Anti-Rug Rocket Trail", partial_pct=1.0)
    assert "GUAUSDT" not in portfolio.open_positions
    assert len(portfolio.trade_history) == 1, "Вся позиция (TP1 + TP2 + Trail) обязана записаться ровно как 1 сделка!"
    rec = portfolio.trade_history[0]
    assert "TP1(35%)" in rec["reason"] and "TP2(25%)" in rec["reason"], f"Неожиданная метка истории: {rec['reason']}"
    print(f"  ✓ Большая ракета схвачена 3-шаговым выходом 1 сделкой: PnL ${rec['realized_pnl']:+.2f} ({rec['roi_pct']:+.1f}%) | {rec['reason']}")
    assert portfolio.cash > 118.0, f"Баланс $100 должен мощно вырасти на большой ракете, получено ${portfolio.cash:.2f}"

    # 3B. ТЕСТ ЧЕСТНОГО CROSS MARGIN (EQUAL MARGIN + ПОТОЛОК СТОПА <=3.80% + 15 СЛОТОВ) + LIVE PNL
    assert config.SIZING_MODE == "equal_margin" and config.FIXED_MARGIN_PCT > 0 and 0.035 <= config.STOP_LOSS_MAX_PCT <= 0.045
    from exit_manager import exit_manager
    saved_cash = portfolio.cash
    portfolio.cash = 100.0
    portfolio.open_positions.clear()
    eq_m = round((portfolio.cash) * config.FIXED_MARGIN_PCT, 2)
    assert abs(eq_m - round(100.0 * config.FIXED_MARGIN_PCT, 2)) < 1e-6, f"Equal margin от $100 не совпадает с config.FIXED_MARGIN_PCT: {eq_m}"
    portfolio.open_position("POPCATUSDT", "LONG", 0.02775, eq_m, 0.027198, 0.028661, 0.029197, "EqualMargin Test", leverage=50)
    portfolio.update_position_prices({"POPCATUSDT": 0.02775 * 1.0010})  # +0.10% (+5.0% грязными @ 50x - 2.5% комиссия входа = +2.5%!)
    pop_pos = portfolio.open_positions["POPCATUSDT"]
    assert abs(pop_pos["margin_usdt"] - eq_m) < 1e-6 and pop_pos["pnl_pct"] > 2.0, f"При +0.10% на 50x нереализованный PnL должен быть зеленым (>+2%), получено {pop_pos['pnl_pct']}%"
    assert exit_manager._compute_big_runner_trail("LONG", 1.028, 1.00, 0.015, 0.006, 2.3, 1.006, trail_start_r=2.8) == 1.006, "До 2.8R трейл не должен душить позицию!"
    portfolio.open_positions.clear()

    # Проверяем честное Cross-Margin списание при стопе -3.0% на 50x ($3 маржа -> -$4.50 убытка - $0.177 комиссии = -$4.677, т.е. с кэша $100 списывается > $3.00!)
    portfolio.cash = 100.0
    portfolio.open_position("CROSSSLUSDT", "LONG", 1.00, 3.00, 0.97, 1.05, 1.10, "Honest Cross SL Test", leverage=50)
    portfolio.close_position("CROSSSLUSDT", 0.97, "🛑 Structural Stop (-3%)", partial_pct=1.0)
    assert abs(portfolio.cash - 95.3227) < 0.02, f"На честном Cross Margin стоп -3% при $150 объеме обязан оставить ~$95.32 (а не $97.00!), получено ${portfolio.cash:.4f}"
    portfolio.trade_history.pop()
    portfolio.symbol_lockouts.pop("CROSSSLUSDT", None)
    portfolio.daily_losses_count = max(0, portfolio.daily_losses_count - 1)
    portfolio.consecutive_losses = 0
    portfolio.cash = saved_cash
    print(f"  ✓ Честный Cross Margin ($3.00 / $150 @ 50x, стоп -3% списывает полные -$4.68 без читов) и live PnL (+{pop_pos['pnl_pct']:.2f}%) подтверждены!")

    # 4. ТЕСТ TIME-STOP БЕЗ ЛОЖНОЙ БЛОКИРОВКИ CIRCUIT BREAKER
    print("\n[ТЕСТ 4/8] Проверка мягкого Time-Stop (не замораживает бота на околонулевом выходе)...")
    portfolio.open_position("SUIUSDT", "LONG", 2.0, 3.0, 1.97, 2.045, 2.09, "Test TimeStop", 12)
    portfolio.close_position("SUIUSDT", 1.999, "⏱️ Time-Stop (35м без импульса)", partial_pct=1.0)
    assert portfolio.daily_losses_count == 0, "Околонулевой скретч по Time-Stop не должен тратить дневной лимит стопов!"
    print(f"  ✓ Time-Stop закрыл вялую сделку (${portfolio.trade_history[-1]['realized_pnl']:+.2f}) без срабатывания аварийного лимита стопов.")

    # 5. ТЕСТ CIRCUIT BREAKER НА РЕАЛЬНЫХ СТОП-ЛОССАХ
    print(f"\n[ТЕСТ 5/8] Проверка защиты капитала при {config.MAX_CONSECUTIVE_LOSSES} реальных стоп-лоссах подряд...")
    portfolio.consecutive_losses = 0
    portfolio.pause_until = 0.0
    for idx in range(1, config.MAX_CONSECUTIVE_LOSSES + 1):
        sym_l = f"LOSS{idx}USDT"
        portfolio.open_position(sym_l, "LONG", 1.0, 4.0, 0.988, 1.018, 1.036, f"SL{idx}", 12)
        portfolio.close_position(sym_l, 0.988, "🛑 Structural Stop", partial_pct=1.0)
        assert portfolio.consecutive_losses == idx
        if idx < config.MAX_CONSECUTIVE_LOSSES:
            assert portfolio.pause_until == 0.0, f"Пауза не должна включаться на {idx}/{config.MAX_CONSECUTIVE_LOSSES} стопе"
        else:
            assert portfolio.pause_until > time.time(), "После MAX_CONSECUTIVE_LOSSES стопов должна включиться пауза"
    print(f"  ✓ После {config.MAX_CONSECUTIVE_LOSSES} реальных стопов активирована пауза охлаждения на {int(portfolio.pause_until - time.time())} сек!")

    # 6. ТЕСТ СОГЛАСОВАННОСТИ GROQ ENGINE С RSI 78 НА ПРОБОЕ
    print("\n[ТЕСТ 6/8] Проверка одобрения пробоя с RSI=79 и Marubozu-свечой (нижний фитиль 0%)...")
    brk_ctx = {
        "symbol": "ENAUSDT", "candidate_side": "LONG", "current_price": 1.05,
        "volume_surge_ratio": 2.9, "upper_wick_pct": 0.05, "lower_wick_pct": 0.00,
        "close_strength_long": 0.95, "rsi": 79.5, "ema21_ext_pct": 0.018,
        "sl_pct_distance": 0.011, "wick_stop_loss": 1.0385, "ml_prob": 0.62
    }
    algo_res = groq_engine._algorithmic_eval(brk_ctx)
    assert algo_res["decision"] == "BUY", f"Marubozu-ракета с RSI 79.5 должна одобряться, а не отклоняться! {algo_res}"
    print(f"  ✓ Marubozu-пробой одобрен: {algo_res['decision']} (conf={algo_res['confidence']}) — {algo_res['reason']}")

    # 7. ТЕСТ US RENDER MIRROR (VISION) — 100+ ЖИВЫХ ПАР БЕЗ АКЦИЙ И СТЕЙБЛКОИНОВ + LIVE RADAR
    print("\n[ТЕСТ 7/8] Проверка зеркала US Render (vision): охват 100+ живых пар, фильтр акций/стейблов...")
    portfolio.pause_until = 0.0
    portfolio.daily_losses_count = 0
    portfolio.consecutive_losses = 0
    portfolio.open_positions.clear()
    vision_idx = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "vision")
    binance_client.active_mirror_idx = vision_idx
    binance_client._ticker24_cache = ("", 0.0, [])
    vision_tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    min_req_pairs = 25 if getattr(config, "STRICT_WHITELIST_ONLY", False) else 90
    assert len(vision_tickers) >= min_req_pairs, f"На зеркале vision должно быть >= {min_req_pairs} живых пар, получено {len(vision_tickers)}"
    bad_syms = [t["symbol"] for t in vision_tickers if t["symbol"] in ("USD1USDT", "RLUSDUSDT", "TQQQBUSDT", "NVDABUSDT", "COCOSUSDT", "XAUTUSDT")]
    assert not bad_syms, f"В радар попали мусорные пары/акции/стейблы: {bad_syms}"
    print(f"  ✓ Зеркало vision отобрало {len(vision_tickers)} чистых крипто-пар (акции *BUSDT, стейблкоины и делисты отсечены)!")

    # 8. ТЕСТ ANTI-418 FAILOVER НА BYBIT / GATE / BITGET FUTURES + 180 ПАР + НОВЫЕ ЛИСТИНГИ + 5M GUARD
    print("\n[ТЕСТ 8/8] Проверка мгновенного failover (fapi 418 -> bybit -> gate -> bitget), 180 пар, новых листингов и защиты от 429...")
    from scanner import market_scanner
    binance_client.active_mirror_idx = 0  # fapi
    binance_client._mirror_cooldowns[0] = time.time() + 160000.0  # Симулируем 45-часовой HTTP 418 shared-IP бан Render на fapi!
    binance_client._mirror_ban_type[0] = "hard"
    binance_client._ticker24_cache = ("", 0.0, [])
    binance_client._book_tickers_cache = {}
    binance_client._book_tickers_cache_time = 0.0

    bybit_tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    assert binance_client.active_mirror_name == "bybit", f"При бане fapi (418) должен включиться bybit, получено {binance_client.active_mirror_name}"
    assert config.MAX_CONCURRENT_POSITIONS == 15 and len(bybit_tickers) >= 220 and binance_client.last_full_market_count >= 350, f"Bybit должен мониторить >= 350 пар и вернуть >= 220 в разбор, получено market={binance_client.last_full_market_count}, top={len(bybit_tickers)}"
    bb_bad = [t["symbol"] for t in bybit_tickers if t["symbol"] in ("NVDAUSDT", "TSLAUSDT", "SOXLUSDT", "XAUUSDT", "PAXGUSDT", "AAPLUSDT", "TGTSTOCKUSDT")]
    assert not bb_bad, f"В радар Bybit попали RWA/акции/золото: {bb_bad}"
    bb_new = sum(1 for t in bybit_tickers if t.get("is_new_listing"))
    bb_btc = await binance_client.fetch_btc_regime()
    bb_sol = await binance_client.fetch_candles_analysis("SOLUSDT", interval="15m", limit=200)
    bb_price = await binance_client.fetch_price("SOLUSDT")
    _, _, bb_spread = await binance_client.fetch_orderbook_spread("SOLUSDT")
    assert bb_sol is not None and bb_sol["current_price"] > 0 and bb_price and bb_price > 0 and bb_spread < 0.01
    print(f"  ✓ Failover fapi(418) -> bybit сработал мгновенно: {len(bybit_tickers)} чистых крипто-фьючерсов (вкл. {bb_new} новых/innovation), SOL 15m=${bb_price:.2f} (spread {bb_spread*100:.3f}%), BTC: {bb_btc['pct_5m']:+.2f}%")

    # Проверяем цепочку резервов: Bitget (500+ перпов) -> OKX (топ-2 ликвидности + кросс-цена AKT) -> Gate (350+ перпов вместо 158!)
    bybit_idx = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "bybit")
    binance_client._mirror_cooldowns[bybit_idx] = time.time() + 1800.0
    binance_client._mirror_ban_type[bybit_idx] = "hard"
    binance_client._ticker24_cache = ("", 0.0, [])
    binance_client._book_tickers_cache = {}
    binance_client._book_tickers_cache_time = 0.0

    bg_tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    assert binance_client.active_mirror_name == "bitget", f"При бане fapi+bybit должен включиться bitget, получено {binance_client.active_mirror_name}"
    assert binance_client.last_full_market_count >= 330 and len(bg_tickers) >= 220, f"Bitget должен мониторить >= 330 чистых крипто-пар и вернуть 240, получено market={binance_client.last_full_market_count}, top={len(bg_tickers)}"
    bg_sol = await binance_client.fetch_candles_analysis("SOLUSDT", interval="15m", limit=200)
    assert bg_sol is not None and bg_sol["current_price"] > 0 and bg_sol["volume_surge_ratio"] > 0.05
    print(f"  ✓ Failover -> bitget сработал мгновенно: мониторинг {binance_client.last_full_market_count} пар (в разборе {len(bg_tickers)}), SOL 15m=${bg_sol['current_price']:.2f} (RVOL={bg_sol['volume_surge_ratio']}x)")

    bg_idx = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "bitget")
    binance_client._mirror_cooldowns[bg_idx] = time.time() + 1800.0
    binance_client._mirror_ban_type[bg_idx] = "hard"
    binance_client._ticker24_cache = ("", 0.0, [])
    okx_tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    assert binance_client.active_mirror_name == "okx", f"При бане bitget должен включиться okx, получено {binance_client.active_mirror_name}"
    assert binance_client.last_full_market_count >= 210 and len(okx_tickers) >= 200, f"OKX должен вернуть >= 210 чистых крипто-пар, получено market={binance_client.last_full_market_count}, top={len(okx_tickers)}"
    okx_sol = await binance_client.fetch_candles_analysis("SOLUSDT", interval="15m", limit=200)
    akt_cross_p = await binance_client.fetch_price("AKTUSDT")
    assert okx_sol is not None and okx_sol["current_price"] > 0 and akt_cross_p is not None and akt_cross_p > 0
    print(f"  ✓ Failover -> okx (instCategory=1) сработал: мониторинг {binance_client.last_full_market_count} пар (разбор {len(okx_tickers)}), кросс-цена AKT=${akt_cross_p:.4f}")

    okx_idx = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "okx")
    binance_client._mirror_cooldowns[okx_idx] = time.time() + 1800.0
    binance_client._mirror_ban_type[okx_idx] = "hard"
    binance_client._ticker24_cache = ("", 0.0, [])
    gate_tickers = await binance_client.fetch_top_tickers(min_vol_usdt=config.MIN_24H_VOLUME_USDT, limit=config.SCAN_TICKERS_LIMIT)
    assert binance_client.active_mirror_name == "gate", f"При бане okx должен включиться gate, получено {binance_client.active_mirror_name}"
    assert binance_client.last_full_market_count >= 250 and len(gate_tickers) >= 220, f"Gate Futures должен мониторить >= 250 пар и вернуть 240 (вместо старых 158!), получено market={binance_client.last_full_market_count}, top={len(gate_tickers)}"
    gate_sol = await binance_client.fetch_candles_analysis("SOLUSDT", interval="15m", limit=200)
    gate_akt_p = await binance_client.fetch_price("AKTUSDT")
    assert gate_sol is not None and gate_sol["current_price"] > 0 and gate_akt_p and gate_akt_p > 0
    print(f"  ✓ Failover -> gate (900 req/s) сработал: мониторинг {binance_client.last_full_market_count} пар (разбор {len(gate_tickers)}), живой mid AKT=${gate_akt_p:.4f}")

    # Проверяем 15m candle-boundary guard (защита от 12-секундного спама на Render)
    bar_s = 900 if config.SCAN_TIMEFRAME == "15m" else 300
    market_scanner._last_scanned_bar = int(time.time()) // bar_s
    portfolio.last_universe_count = len(bybit_tickers)
    before_u = portfolio.funnel_stats["universe"]
    skipped = await market_scanner.scan_market_once(force=False)
    assert skipped == [] and portfolio.funnel_stats["universe"] == before_u, "Повторный вызов внутри той же 5m свечи должен пропускаться без API-запросов!"
    print("  ✓ 5m Candle-Boundary Guard работает: повторный вызов внутри текущей 5m свечи = 0 лишних запросов (экономия веса 35x)!")

    # Снимаем тестовые кулдауны
    binance_client._mirror_cooldowns.clear()
    binance_client._mirror_ban_type.clear()
    binance_client.active_mirror_idx = 0

    # Проверка параметров SM 1H Don24 + Dual-ML v7 (защищены _V6/_V7 переменными от старых значений в Render)
    assert config.SM_TIMEFRAME == "1h" and config.SM_DON_N == 24 and config.SM_TRADE_24H is True
    assert config.SM_TP1_R == 6.0 and abs(config.SM_BE_TRIGGER_R - 1.0) < 1e-6 and abs(config.SM_SAFE_LOCK_R - 0.25) < 1e-6 and config.SM_TTL_HOURS == 0
    assert abs(config.SM_PARTIAL_TP_R - 2.0) < 1e-6 and abs(config.SM_PARTIAL_TP_SHARE - 0.0) < 1e-6
    assert config.SM_ALLOW_TRADFI is False and abs(config.SM_RISK_PCT - 0.080) < 1e-6
    assert config.SM_ANTI_CHOP_ENABLED is True and abs(config.SM_ANTI_CHOP_RISK_MULT - 0.75) < 1e-6
    assert config.SM_ANTI_CHOP_LOSS_STREAK == 2 and abs(config.SM_ANTI_CHOP_DD_PCT - 0.15) < 1e-6 and config.SM_ANTI_CHOP_RECOVER_WINS == 1
    assert config.SM_ML_TIERED_RISK_ENABLED is False and abs(config.SM_ANTI_CHOP_MIN_RISK - 0.060) < 1e-6
    assert abs(config.SM_ML_TIER_LOW_MAX - 0.25) < 1e-6 and abs(config.SM_ML_TIER_LOW_RISK - 0.040) < 1e-6
    assert abs(config.SM_ML_TIER_HIGH_MIN - 0.30) < 1e-6 and abs(config.SM_ML_TIER_HIGH_RISK - 0.100) < 1e-6
    assert abs(config.SM_MAX_NOTIONAL_PCT - 4.0) < 1e-6
    assert config.SM_MAX_SLOTS == 8 and config.SM_MAX_SAME_SIDE == 4 and config.SM_MAX_PER_BAR == 2
    assert config.SM_TREND_SLOTS_ENABLED is False and abs(config.SM_TREND_BTC_MIN_24H - 0.040) < 1e-6
    assert config.SM_TREND_MAX_SLOTS == 15 and config.SM_TREND_MAX_SAME_SIDE == 8 and config.SM_TREND_MAX_PER_BAR == 2
    assert config.SM_MAX_UNSHIELDED == 4 and config.SM_DEAD_MAX_UNSHIELDED == 3
    assert config.SM_SORT_BY_ALPHA24 is True and abs(config.SM_BTC_EMA_MAX_EXT - 0.002) < 1e-6
    assert config.SM_STARTUP_STALE_BAR_MAX_SEC == 300
    # Лёгкая проверка логики V20 (щит риска по незащищённым позициям без БУ: Quiet<=3, Active<=4)
    _orig_open_v20 = dict(portfolio.open_positions)
    try:
        def _v20_blocked(btc_tr_val: float) -> bool:
            _is_dead = abs(btc_tr_val) < config.SM_DEAD_MAX_BTC_24H
            _unsh = sum(
                1 for _p in portfolio.open_positions.values()
                if not (_p.get("breakeven_set", False) or _p.get("lock2_set", False) or _p.get("tp1_hit", False))
            )
            _eff = min(config.SM_MAX_UNSHIELDED, config.SM_DEAD_MAX_UNSHIELDED) if (_is_dead and config.SM_DEAD_MAX_UNSHIELDED > 0) else config.SM_MAX_UNSHIELDED
            return _eff > 0 and _unsh >= _eff

        portfolio.open_positions = {
            "T1USDT": {"side": "LONG", "breakeven_set": False, "lock2_set": False, "tp1_hit": False},
            "T2USDT": {"side": "LONG", "breakeven_set": False, "lock2_set": False, "tp1_hit": False},
            "T3USDT": {"side": "LONG", "breakeven_set": False, "lock2_set": False, "tp1_hit": False},
        }
        assert _v20_blocked(0.01) is True, "Quiet-BTC (|btc_tr|<2.5%) должен блокировать при 3 незащищённых позах!"
        assert _v20_blocked(0.05) is False, "Активный рынок должен разрешать 4-ю позу при 3 незащищённых!"
        portfolio.open_positions["T4USDT"] = {"side": "LONG", "breakeven_set": False, "lock2_set": False, "tp1_hit": False}
        assert _v20_blocked(0.05) is True, "Активный рынок должен блокировать 5-ю позу при 4 незащищённых!"
        portfolio.open_positions["T1USDT"]["breakeven_set"] = True
        assert _v20_blocked(0.05) is False, "После выхода T1 в БУ лимит должен разблокироваться!"
    finally:
        portfolio.open_positions = _orig_open_v20
    assert config.SM_MIN_ALPHA24 <= -0.9
    assert config.SM_UNIVERSE == 240 and config.SM_TOP_N == 240 and abs(config.SM_MIN_QV24 - 150000) < 1e-6
    assert config.SM_ML_V7_ENABLED is True and abs(config.SM_ML_V7_MIN_PROB - 0.22) < 1e-6
    assert abs(config.SM_DON_MAX_RVOL - 50.0) < 1e-6 and abs(config.SM_FUNDING_GUARD_MAX - 0.00015) < 1e-9
    assert abs(config.SM_MAX_SPREAD_PCT - 0.0020) < 1e-6 and config.SM_OI_GUARD_ENABLED is True
    assert abs(config.SM_OI_4H_MIN_CHG - (-0.020)) < 1e-6 and abs(config.SM_OI_BOOST_MIN_CHG - 0.030) < 1e-6
    assert abs(config.SM_OI_BOOST_MULT - 1.0) < 1e-6 and abs(config.SM_OI_BOOST_MAX_RISK - 0.110) < 1e-6
    assert abs(config.SM_CALM_MR_MAX_BTC24_AGAINST - 0.020) < 1e-6
    assert config.SM_EXIT_ML_ENABLED is False
    assert abs(config.SM_EXIT_ML_CUT_R - (-0.20)) < 1e-6 and abs(config.SM_EXIT_ML_MIN_AGE_H - 1.0) < 1e-6
    assert abs(config.SM_EXIT_ML_PEAK_MIN_R - 1.20) < 1e-6 and abs(config.SM_EXIT_ML_PEAK_REG_THR - (-0.05)) < 1e-6
    assert abs(config.SM_LOCK2_TRIGGER_R - 2.0) < 1e-6 and abs(config.SM_LOCK2_LOCK_R - 1.0) < 1e-6
    assert abs(config.SM_LOCK3_TRIGGER_R - 3.0) < 1e-6 and abs(config.SM_LOCK3_LOCK_R - 2.2) < 1e-6
    assert abs(config.SM_PROFIT_TRAIL_TRIGGER_R - 2.5) < 1e-6 and abs(config.SM_PROFIT_TRAIL_DIST_R - 0.8) < 1e-6
    assert abs(config.SM_ALPHA_BOOST_PCT - 0.25) < 1e-6 and abs(config.SM_ALPHA_BOOST_HIGH - 0.08) < 1e-6
    assert abs(config.SM_ALPHA_BOOST_LOW - 0.025) < 1e-6 and abs(config.SM_ALPHA_BOOST_MAX_RISK - 0.130) < 1e-6
    assert abs(config.SM_DEEP_BRAKE_DD1 - 0.30) < 1e-6 and abs(config.SM_DEEP_BRAKE_MULT1 - 0.60) < 1e-6
    assert abs(config.SM_DEEP_BRAKE_DD2 - 0.45) < 1e-6 and abs(config.SM_DEEP_BRAKE_MULT2 - 0.30) < 1e-6
    assert abs(config.SM_BTC_MAX_1H_MOVE - 0.012) < 1e-6
    assert abs(config.SM_BTC_CORR_MAX - 0.65) < 1e-6 and abs(config.SM_BTC_CORR_RISK_MULT - 0.60) < 1e-6
    assert config.SM_FAST_FAIL_ENABLED is True and abs(config.SM_FAST_FAIL_MAX_HOURS - 3.2) < 1e-6
    assert abs(config.SM_FAST_FAIL_MAX_MFE_R - 0.25) < 1e-6 and abs(config.SM_FAST_FAIL_CUT_R - (-0.50)) < 1e-6
    assert config.SM_EXIT_ML_INTERVAL_MIN == 5
    import json as _json_test
    with open("portfolio_backup_live.json", "r", encoding="utf-8") as _bfp:
        _bdata = _json_test.load(_bfp)
    _ok_imp, _msg_imp = portfolio.import_state_dict(_bdata)
    assert _ok_imp is True and len(portfolio.open_positions) == 10 and abs(portfolio.cash - 59.57) < 0.01
    portfolio.open_positions.clear()
    portfolio.trade_history.clear()
    portfolio.cash = 100.0
    from sm_ml_v7 import sm_ml_v7
    from sm_exit_ml_v7 import sm_exit_ml_v7
    _v7_bundle = sm_ml_v7.load()
    _v7_exit_bundle = sm_exit_ml_v7.load()
    assert _v7_bundle is not None and _v7_bundle.get("format") == "xgb_json_v1" and len(_v7_bundle.get("boosters", [])) >= 2
    assert _v7_exit_bundle is not None and _v7_exit_bundle.get("format") == "xgb_json_v3"
    assert len(_v7_exit_bundle.get("boosters", [])) >= 2 and len(_v7_exit_bundle.get("peak_reg_boosters", [])) >= 2 and len(_v7_exit_bundle.get("peak_boosters", [])) >= 2
    assert _v7_exit_bundle.get("lock2_aware") is True
    assert config.SM_EXIT_ML_PEAK_ENABLED is True
    assert sm_ml_v7.status_summary()[0] is True and sm_exit_ml_v7.status_summary()[0] is True
    print("  ✓ Параметры SM 1H Don24 + Dual-ML v7e JSON (Entry+Loss+PeakNow 30-feat, БУ+0.25R, Lock2 2R->+1R, TP 4R/7R, риск 8.0%, топ-170) подтверждены!")

    # Проверка Binance Demo/Live Executor (demo-fapi.binance.com, specs, Decimal-форматирование, leverageBracket, live_meta, preflight)
    from binance_executor import binance_executor
    from bitget_executor import bitget_executor
    from live_executor import live_executor
    assert config.LIVE_EXCHANGE == "bitget" and live_executor.selected_exchange() == "bitget"
    assert binance_executor.is_live_mode() is False and bitget_executor.is_live_mode() is False and live_executor.is_live_mode() is False
    # Проверяем, что при LIVE_EXCHANGE='bitget' Binance гарантированно выключен даже с ключами и SM_ALLOW_LIVE
    _old_paper, _old_allow = config.PAPER_TRADING, config.SM_ALLOW_LIVE
    config.PAPER_TRADING, config.SM_ALLOW_LIVE = False, True
    try:
        assert binance_executor.is_live_mode() is False, "При LIVE_EXCHANGE='bitget' Binance должен оставаться выключенным!"
    finally:
        config.PAPER_TRADING, config.SM_ALLOW_LIVE = _old_paper, _old_allow

    assert "demo-fapi.binance.com" in binance_executor.base_url() if config.USE_TESTNET else "fapi.binance.com" in binance_executor.base_url()
    await binance_executor.ensure_specs_loaded()
    assert len(binance_executor._specs) >= 400 and binance_executor.is_tradable("BTCUSDT") and binance_executor.is_tradable("CKBUSDT")
    assert binance_executor.get_max_leverage("CKBUSDT", default=50) <= 50
    _q_val, _q_str = binance_executor.format_qty("CKBUSDT", 1234.567)
    _p_val, _p_str = binance_executor.format_price("BTCUSDT", 95000.1234)
    assert _q_val > 0 and _p_val > 0 and isinstance(_q_str, str) and isinstance(_p_str, str)
    _pre_ok, _pre_msg = await binance_executor.preflight_check()
    assert isinstance(_pre_ok, bool) and isinstance(_pre_msg, str) and len(_pre_msg) > 0
    await binance_executor.close()
    print(f"  ✓ Binance Futures Executor ({binance_executor.base_url()}, сейчас выкл через LIVE_EXCHANGE={config.LIVE_EXCHANGE}): {len(binance_executor._specs)} контрактов")

    # Проверка Bitget USDT-M Executor (api.bitget.com, specs, Decimal-форматирование, тикер, preflight)
    _orig_bg_demo = config.BITGET_DEMO
    try:
        config.BITGET_DEMO = False
        await bitget_executor.ensure_specs_loaded(force=True)
        assert len(bitget_executor._specs) >= 400 and bitget_executor.is_tradable("BTCUSDT") and bitget_executor.is_tradable("ETHUSDT") and bitget_executor.is_tradable("STRKUSDT")
        assert all(bitget_executor.is_tradable(s) for s in ("POWERUSDT", "ESPUSDT", "FOLKSUSDT", "BGBUSDT")), "На Bitget LIVE должны торговаться все 28+ альтов!"
        _bg_q, _bg_qs = bitget_executor.format_qty("BTCUSDT", 0.012345)
        _bg_p, _bg_ps = bitget_executor.format_price("BTCUSDT", 43210.56)
        _bg_px = await bitget_executor.fetch_price("BTCUSDT")
        assert _bg_q > 0 and _bg_p > 0 and isinstance(_bg_qs, str) and isinstance(_bg_ps, str) and (_bg_px or 0) > 1000
        _bg_pre_ok, _bg_pre_msg = await bitget_executor.preflight_check()
        assert isinstance(_bg_pre_ok, bool) and isinstance(_bg_pre_msg, str)
        print(f"  ✓ Bitget Futures Executor ({bitget_executor.base_url()}, {bitget_executor.product_type()}): {len(bitget_executor._specs)} контрактов LIVE (вкл. POWER/ESP/FOLKS/BGB), BTC=${_bg_px}")

        # Проверка реалистичного Paper-режима на $20 с реальными ограничениями Bitget LIVE (плечи/мин.маржа/шаг лота)
        _ok_f, _err_f, _sim_f = bitget_executor.simulate_paper_order_constraints("FIGHTUSDT", "LONG", 0.020, 16.0, 50, 0.019, 0.024, 20.0, 20.0)
        assert _ok_f and _sim_f["leverage"] == 10 and _sim_f["max_leverage"] == 10 and abs(_sim_f["margin_usdt"] - 1.60) < 0.05, f"FIGHTUSDT должен ограничиваться 10x и маржой ~$1.60: {_err_f} {_sim_f}"
        _ok_p, _err_p, _sim_p = bitget_executor.simulate_paper_order_constraints("POWERUSDT", "LONG", 0.100, 16.0, 50, 0.095, 0.120, 20.0, 20.0)
        assert _ok_p and _sim_p["leverage"] == 20 and _sim_p["max_leverage"] == 20 and abs(_sim_p["margin_usdt"] - 0.80) < 0.05, f"POWERUSDT должен ограничиваться 20x и маржой ~$0.80: {_err_p} {_sim_p}"
        _ok_s, _err_s, _sim_s = bitget_executor.simulate_paper_order_constraints("STRKUSDT", "LONG", 0.050, 16.0, 50, 0.0475, 0.060, 20.0, 20.0)
        assert _ok_s and _sim_s["leverage"] == 50 and abs(_sim_s["margin_usdt"] - 0.32) < 0.05, f"STRKUSDT (max 75x) должен открываться на 50x с маржой ~$0.32: {_err_s} {_sim_s}"
        _eth_px = (await bitget_executor.fetch_price("ETHUSDT")) or 2500.0
        _ok_e, _err_e, _ = bitget_executor.simulate_paper_order_constraints("ETHUSDT", "LONG", _eth_px, 6.0, 50, _eth_px * 0.96, _eth_px * 1.12, 20.0, 20.0)
        assert not _ok_e, f"ETHUSDT на $6 (< 0.01 ETH) должен отклоняться в Paper Bitget-Sim!"
        _ok_lowm, _err_lowm, _ = bitget_executor.simulate_paper_order_constraints("FIGHTUSDT", "LONG", 0.020, 16.0, 50, 0.019, 0.024, 20.0, 0.20)
        assert not _ok_lowm, "При свободной Cross-марже $0.20 FIGHTUSDT (мин.маржа $0.51 @ 10x) должен отклоняться!"
        _ok_fake, _, _ = bitget_executor.simulate_paper_order_constraints("FAKECOINUSDT", "LONG", 1.0, 10.0, 50, 0.95, 1.2, 20.0, 20.0)
        assert not _ok_fake, "Отсутствующая на Bitget пара должна отклоняться!"
        print(f"  ✓ Реалистичный $20 Bitget Paper-Sim: FIGHT 10x=${_sim_f['margin_usdt']:.2f}, POWER 20x=${_sim_p['margin_usdt']:.2f}, STRK 50x=${_sim_s['margin_usdt']:.2f}, блок ETH(<0.01)/нехватки маржи/листинга OK!")

        # Проверка Bitget DEMO (paptrading=1 -> 42 контракта, DOGEUSDT есть, POWERUSDT нет)
        config.BITGET_DEMO = True
        await bitget_executor.ensure_specs_loaded()
        assert len(bitget_executor._specs) < 100 and bitget_executor.is_tradable("DOGEUSDT") and (not bitget_executor.is_tradable("POWERUSDT")), f"Bitget Demo specs неожиданные: len={len(bitget_executor._specs)}"
        print(f"  ✓ Bitget DEMO (paptrading=1): загружены реальные {len(bitget_executor._specs)} демо-контрактов (DOGEUSDT=True, POWERUSDT=False)!")
    finally:
        config.BITGET_DEMO = _orig_bg_demo
        await bitget_executor.ensure_specs_loaded(force=True)
        await bitget_executor.close()

    # Проверка фикса Bybit 'innovation' и ignore_24h_cap на Bitget
    _saved_m_idx = binance_client.active_mirror_idx
    try:
        binance_client._mirror_cooldowns.clear()
        binance_client._mirror_ban_type.clear()
        binance_client.active_mirror_idx = bybit_idx
        binance_client._valid_crypto_perps.pop("bybit", None)
        binance_client._new_crypto_perps.pop("bybit", None)
        _bybit_perps = await binance_client.fetch_valid_crypto_perps()
        _bybit_new = binance_client._new_crypto_perps.get("bybit", set())
        assert "POWERUSDT" in _bybit_perps and "FOLKSUSDT" in _bybit_perps
        assert "POWERUSDT" not in _bybit_new and "FOLKSUSDT" not in _bybit_new, f"Bybit innovation монеты не должны вечно числиться в new_crypto_perps!"

        binance_client.active_mirror_idx = bg_idx
        binance_client._ticker24_cache = ("", 0.0, [])
        _bg_all = await binance_client.fetch_top_tickers(min_vol_usdt=config.SM_MIN_QV24, limit=600, allow_tradfi=False, ignore_24h_cap=True)
        _bg_syms = {t["symbol"] for t in _bg_all}
        assert all(s in _bg_syms for s in ("POWERUSDT", "FOLKSUSDT", "STRKUSDT", "BGBUSDT")), f"В Bitget юниверсе не хватает альтов: {[s for s in ('POWERUSDT','FOLKSUSDT','STRKUSDT','BGBUSDT') if s not in _bg_syms]}"
        print("  ✓ Bybit innovation-фикс и Bitget ignore_24h_cap (POWERUSDT/FOLKSUSDT/BGBUSDT в радаре) подтверждены!")
    finally:
        binance_client.active_mirror_idx = _saved_m_idx

    # Регрессионный тест: failover bybit -> bitget посреди запроса _klines НЕ должен бросать 200-барную историю как короткую (коротких N)
    from sm_live import sm_live
    sm_live._kcache.clear()
    binance_client._mirror_cooldowns.clear()
    bybit_i = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "bybit")
    binance_client.active_mirror_idx = bybit_i
    binance_client._mirror_cooldowns[bybit_i] = time.time() + 15.0  # симулируем только что сработавший rate-limit на bybit
    binance_client._mirror_ban_type[bybit_i] = "soft"
    _strk_df = await sm_live._klines("STRKUSDT")
    assert _strk_df is not None and len(_strk_df) >= 210, f"После failover bybit->bitget должно докачиваться >=210 свечей (не 199!), получено {0 if _strk_df is None else len(_strk_df)}"
    binance_client._mirror_cooldowns.clear()
    binance_client._mirror_ban_type.clear()
    binance_client.active_mirror_idx = 0
    print(f"  ✓ Защита от пропуска сделок при смене зеркала (failover bybit->bitget): STRKUSDT докачан до {len(_strk_df)} свечей!")

    # Проверка модуля спокойных дней sm_calm_day (по умолчанию: CALM_PUMP_FADE + CALM_MR_EXT + Dead-Day Don24<=3; опционально CALM_EMA20_PB / CALM_DON16)
    import numpy as np
    import pandas as pd
    import sm_calm_day
    from sm_calm_ml import sm_calm_ml
    from smart_money_engine import compute_1h_donchian_features
    assert config.SM_CALM_ENABLED is True, f"Режим спокойной торговли должен быть включён по умолчанию, получено {config.SM_CALM_ENABLED}"
    assert config.SM_CALM_PUMP_FADE_ENABLED is False and config.SM_CALM_MR_ENABLED is False and config.SM_CALM_PB_ENABLED is False
    assert abs(config.SM_CALM_TP1_R - 1.5) < 1e-6 and abs(config.SM_CALM_BE_TRIGGER_R - 0.8) < 1e-6
    assert config.SM_CALM_TTL_HOURS == 36 and config.SM_DEAD_MAX_DON_SLOTS == 4
    assert abs(config.SM_DEAD_DON_MAX_RVOL - 8.0) < 1e-6
    assert config.SM_CALM_MAX_SLOTS == 5 and config.SM_CALM_MAX_SAME_SIDE == 3 and config.SM_CALM_MAX_PER_BAR == 2 and abs(config.SM_CALM_RISK_MULT - 1.0) < 1e-6
    _old_calm_en = config.SM_CALM_ENABLED
    _old_pump_en = config.SM_CALM_PUMP_FADE_ENABLED
    _old_mr_en = config.SM_CALM_MR_ENABLED
    _old_pb_en = config.SM_CALM_PB_ENABLED
    _old_don16_en = config.SM_CALM_DON16_ENABLED
    _old_calm_sl = config.SM_CALM_SL_ATR
    _old_calm_tp = config.SM_CALM_TP1_R
    _old_calm_be = config.SM_CALM_BE_TRIGGER_R
    _old_calm_ttl = config.SM_CALM_TTL_HOURS
    try:
        assert sm_calm_day.is_calm_regime(0.018) is True and sm_calm_day.is_calm_regime(-0.08) is False
        assert sm_calm_day.is_dead_regime(0.015) is True and sm_calm_day.is_dead_regime(0.035) is False

        _calm_bundle = sm_calm_ml.load()
        assert _calm_bundle is not None and _calm_bundle.get("format") == "xgb_json_v1"
        assert len(_calm_bundle.get("boosters", [])) == 2 and len(_calm_bundle.get("features", [])) == 45
        assert sm_calm_ml.status_summary()[0] is True

        class _MockCalmML:
            def __init__(self, p=0.55):
                self.p = p
            def predict_proba(self, *args, **kwargs):
                return self.p

        _n_bars = 260
        _ts_arr = np.arange(_n_bars, dtype=np.int64) * 3600 + 1790000000
        _close_base = np.linspace(1.00, 2.00, _n_bars)
        _high_base = _close_base * 1.005
        _low_base = _close_base * 0.995
        _qv_base = np.full(_n_bars, 100000.0)
        # Ставим локальный пик 2.08 на 238-м баре (внутри Don24, но за пределами Don16)
        _high_base[238] = 2.08
        # Бары 243..258 ниже 2.02
        _high_base[243:259] = np.minimum(_high_base[243:259], 2.02)
        _btc_syn = pd.DataFrame({"time_s": _ts_arr, "open": _close_base, "high": _high_base, "low": _low_base, "close": _close_base, "quote_vol": _qv_base})

        # 0) Основной режим CALM_MR_EXT: перепроданный всплеск в боковике (ADX <= 30, BB_Z <= -2.2, RSI <= 28, RVOL >= 1.5, бычья свеча разворота)
        _cmr = np.full(_n_bars, 1.000, dtype=np.float64) + 0.008 * np.sin(np.linspace(0, 30 * np.pi, _n_bars))
        _omr = _cmr.copy()
        _hmr = _cmr + 0.004
        _lmr = _cmr - 0.004
        _qmr = np.full(_n_bars, 80000.0)  # 24h sum >= $1M
        # Кульминация пролива на предпоследнем баре + бычий разворот на последнем баре
        _omr[-2] = _cmr[-3]
        _cmr[-2] = _cmr[-3] - 0.055
        _hmr[-2] = _omr[-2] + 0.003
        _lmr[-2] = _cmr[-2] - 0.005
        _qmr[-2] = 200000.0  # RVOL[-2] = 2.5x
        _omr[-1] = _cmr[-2]
        _cmr[-1] = _cmr[-2] + 0.025
        _hmr[-1] = _cmr[-1] + 0.002
        _lmr[-1] = _omr[-1] - 0.002  # CLV = (close - low)/(high - low) > 0.85
        _qmr[-1] = 160000.0
        _btc_flat = pd.DataFrame({
            "time_s": _ts_arr,
            "open": np.full(_n_bars, 100.0),
            "high": np.full(_n_bars, 100.2),
            "low": np.full(_n_bars, 99.8),
            "close": np.full(_n_bars, 100.0),
            "quote_vol": _qv_base,
        })
        _df_mr = pd.DataFrame({"time_s": _ts_arr, "open": _omr, "high": _hmr, "low": _lmr, "close": _cmr, "quote_vol": _qmr})
        _f_mr = compute_1h_donchian_features(_df_mr, don_n=24)
        # V14: при дефолтных флагах (False) Calm-входы не должны срабатывать
        assert sm_calm_day.passes_calm_prefilter(_cmr, _hmr, _lmr, _qmr) is False, "При дефолтных флагах V14 passes_calm_prefilter должен быть False"
        assert sm_calm_day.evaluate_calm_1h(_df_mr, _f_mr, _btc_flat, 0.5, None, mkt_er24=0.25, calm_ml_model=None) == [], "При дефолтных флагах V14 Calm-входы должны быть выключены"
        # Временно включаем для проверки обратной совместимости логики CALM_MR_EXT и CALM_PUMP_FADE
        config.SM_CALM_MR_ENABLED = True
        config.SM_CALM_PUMP_FADE_ENABLED = True
        assert sm_calm_day.passes_calm_prefilter(_cmr, _hmr, _lmr, _qmr) is True, "passes_calm_prefilter должен пропускать CALM_MR_EXT"
        _out_mr = sm_calm_day.evaluate_calm_1h(_df_mr, _f_mr, _btc_flat, 0.5, None, mkt_er24=0.25, calm_ml_model=None)
        assert len(_out_mr) == 1 and _out_mr[0]["setup"] == "CALM_MR_EXT" and _out_mr[0]["side"] == 1 and _out_mr[0]["is_calm"] is True, f"CALM_MR_EXT err: {_out_mr}"
        assert abs(_out_mr[0]["tp1_r"] - 1.5) < 1e-6 and abs(_out_mr[0]["be_trigger_r"] - 0.8) < 1e-6 and abs(_out_mr[0]["safe_lock_r"] - 0.20) < 1e-6
        assert _out_mr[0]["ttl_hours"] == 36 and _out_mr[0]["use_exit_ml"] is False and abs(_out_mr[0]["sl_min"] - 0.020) < 1e-6 and abs(_out_mr[0]["sl_max"] - 0.080) < 1e-6

        # Защита от трендового ножа (ADX > 30) -> отказ calm_mr_adx
        _cmr_trend = np.linspace(2.00, 1.30, _n_bars)
        _omr_t = _cmr_trend * 1.003; _hmr_t = _cmr_trend * 1.005; _lmr_t = _cmr_trend * 0.995
        _omr_t[-2] = _cmr_trend[-3]; _cmr_trend[-2] = _cmr_trend[-3] - 0.070; _hmr_t[-2] = _omr_t[-2]; _lmr_t[-2] = _cmr_trend[-2] - 0.005
        _omr_t[-1] = _cmr_trend[-2]; _cmr_trend[-1] = _cmr_trend[-2] + 0.025; _hmr_t[-1] = _cmr_trend[-1] + 0.002; _lmr_t[-1] = _omr_t[-1] - 0.001
        _df_mr_t = pd.DataFrame({"time_s": _ts_arr, "open": _omr_t, "high": _hmr_t, "low": _lmr_t, "close": _cmr_trend, "quote_vol": _qmr})
        _f_mr_t = compute_1h_donchian_features(_df_mr_t, don_n=24)
        _rej_mr_adx = {}
        assert sm_calm_day.evaluate_calm_1h(_df_mr_t, _f_mr_t, _btc_flat, 0.5, None, rej=_rej_mr_adx) == [] and _rej_mr_adx.get("calm_mr_adx", 0) >= 1, f"ADX > 30 должен резаться: {_rej_mr_adx}"

        # Защита от входа против резкого 4h импульса BTC (-1.5% против LONG MR) -> отказ calm_mr_btc4
        _btc_dump = _btc_flat.copy()
        _btc_dump.loc[_btc_dump.index[-1], "close"] = 98.5
        _rej_mr_b4 = {}
        assert sm_calm_day.evaluate_calm_1h(_df_mr, _f_mr, _btc_dump, 0.5, None, rej=_rej_mr_b4) == [] and _rej_mr_b4.get("calm_mr_btc4", 0) >= 1, f"BTC4h фильтр должен резать: {_rej_mr_b4}"

        # Защита от ловли отскока против 24h даунтренда BTC (btc4=-0.3%, btc24=-3.1%) -> отказ calm_mr_btc24 для LONG, но пропуск SHORT
        _btc_dn24 = _btc_flat.copy()
        _btc_dn24.loc[_btc_dn24.index[-25], "close"] = 103.2
        _btc_dn24.loc[_btc_dn24.index[-5]:_btc_dn24.index[-2], "close"] = 100.3
        _btc_dn24.loc[_btc_dn24.index[-1], "close"] = 100.0
        _rej_mr_b24 = {}
        assert sm_calm_day.evaluate_calm_1h(_df_mr, _f_mr, _btc_dn24, 0.5, None, rej=_rej_mr_b24) == [] and _rej_mr_b24.get("calm_mr_btc24", 0) >= 1, f"BTC24h фильтр должен резать LONG: {_rej_mr_b24}"
        _cmr_s = 2.0 - _cmr
        _omr_s = 2.0 - _omr
        _hmr_s = 2.0 - _lmr
        _lmr_s = 2.0 - _hmr
        _df_mr_s = pd.DataFrame({"time_s": _ts_arr, "open": _omr_s, "high": _hmr_s, "low": _lmr_s, "close": _cmr_s, "quote_vol": _qmr})
        _f_mr_s = compute_1h_donchian_features(_df_mr_s, don_n=24)
        _out_mr_s = sm_calm_day.evaluate_calm_1h(_df_mr_s, _f_mr_s, _btc_dn24, 0.5, None, mkt_er24=0.25, calm_ml_model=None)
        assert len(_out_mr_s) == 1 and _out_mr_s[0]["setup"] == "CALM_MR_EXT" and _out_mr_s[0]["side"] == -1, f"SHORT MR по тренду BTC24 должен проходить: {_out_mr_s}"

        # Низкий оборот (< $1M) не должен проходить CALM_MR_EXT
        _qmr_low = np.full(_n_bars, 20000.0); _qmr_low[-2:] = 40000.0
        _df_mr_low = pd.DataFrame({"time_s": _ts_arr, "open": _omr, "high": _hmr, "low": _lmr, "close": _cmr, "quote_vol": _qmr_low})
        _f_mr_low = compute_1h_donchian_features(_df_mr_low, don_n=24)
        assert sm_calm_day.evaluate_calm_1h(_df_mr_low, _f_mr_low, _btc_flat, 0.5, None) == [], "qv24 < $1M не должен проходить CALM_MR_EXT!"

        # 0a) CALM_PUMP_FADE: шорт выдохшегося пампа (>= +15% за 12-24ч, BB_Z >= 2.0, RSI >= 75, RVOL >= 2.0, медвежий разворот, BTC не растёт)
        _cpump = np.full(_n_bars, 1.000, dtype=np.float64)
        _cpump[-14:-2] = np.linspace(1.000, 1.180, 12)
        _cpump[-2] = 1.240  # +24% памп
        _opump = _cpump.copy(); _opump[-2] = 1.180
        _hpump = _cpump + 0.005; _lpump = _opump - 0.004
        _qpump = np.full(_n_bars, 80000.0); _qpump[-2] = 240000.0  # RVOL[-2] = 3.0x
        _opump[-1] = 1.240; _cpump[-1] = 1.210; _hpump[-1] = 1.245; _lpump[-1] = 1.205; _qpump[-1] = 180000.0  # медвежья свеча CLV ~ 0.12
        _df_pump = pd.DataFrame({"time_s": _ts_arr, "open": _opump, "high": _hpump, "low": _lpump, "close": _cpump, "quote_vol": _qpump})
        assert sm_calm_day.passes_calm_prefilter(_cpump, _hpump, _lpump, _qpump) is True, "passes_calm_prefilter должен пропускать CALM_PUMP_FADE"
        _f_pump = compute_1h_donchian_features(_df_pump, don_n=24)
        _out_pump = sm_calm_day.evaluate_calm_1h(_df_pump, _f_pump, _btc_flat, 0.5, None, mkt_er24=0.25, calm_ml_model=None)
        assert len(_out_pump) == 1 and _out_pump[0]["setup"] == "CALM_PUMP_FADE" and _out_pump[0]["side"] == -1 and _out_pump[0]["is_calm"] is True, f"CALM_PUMP_FADE err: {_out_pump}"
        assert abs(_out_pump[0]["tp1_r"] - 1.5) < 1e-6 and abs(_out_pump[0]["be_trigger_r"] - 0.8) < 1e-6 and abs(_out_pump[0]["safe_lock_r"] - 0.20) < 1e-6
        assert _out_pump[0]["ttl_hours"] == 36 and abs(_out_pump[0]["risk_mult"] - 1.0) < 1e-6

        # Защита от шорта пампа на растущем BTC (+2.5% за 24ч) -> calm_pump_btc
        _btc_rally = _btc_flat.copy()
        _btc_rally.loc[_btc_rally.index[-25], "close"] = 97.5
        _rej_pump_btc = {}
        assert sm_calm_day.evaluate_calm_1h(_df_pump, _f_pump, _btc_rally, 0.5, None, rej=_rej_pump_btc) == [] and _rej_pump_btc.get("calm_pump_btc", 0) >= 1, f"BTC ралли должно резать PumpFade: {_rej_pump_btc}"

        # 0b) Основной режим CALM_EMA20_PB (проверяем обратную совместимость при ручном включении)
        config.SM_CALM_PUMP_FADE_ENABLED = False
        config.SM_CALM_MR_ENABLED = False
        config.SM_CALM_PB_ENABLED = True
        config.SM_CALM_TP1_R = 2.0
        config.SM_CALM_BE_TRIGGER_R = 1.0
        config.SM_CALM_TTL_HOURS = 0
        _cpb = _close_base.copy()
        _opb = _cpb * 0.997
        _hpb = _cpb * 1.005
        _lpb = _cpb * 0.995
        _qpb = np.full(_n_bars, 80000.0)  # 24h sum = $1.92M >= $1M
        _hpb[238] = 2.15  # выше последнего бара (нет пробоя Don24)
        _e20_pb = float(pd.Series(_cpb[:-1]).ewm(span=20, adjust=False).mean().iloc[-1])
        _opb[-1] = _e20_pb * 0.999
        _lpb[-1] = _e20_pb * 0.996
        _cpb[-1] = _e20_pb * 1.009
        _hpb[-1] = _e20_pb * 1.010
        _qpb[-1] = 100000.0  # RVOL = 1.25
        _df_pb = pd.DataFrame({"time_s": _ts_arr, "open": _opb, "high": _hpb, "low": _lpb, "close": _cpb, "quote_vol": _qpb})
        assert sm_calm_day.passes_calm_prefilter(_cpb, _hpb, _lpb, _qpb) is True, "passes_calm_prefilter должен пропускать CALM_EMA20_PB"
        _f_pb = compute_1h_donchian_features(_df_pb, don_n=24)
        _out_pb = sm_calm_day.evaluate_calm_1h(_df_pb, _f_pb, _btc_syn, 0.5, None, mkt_er24=0.35, calm_ml_model=None)
        assert len(_out_pb) == 1 and _out_pb[0]["setup"] == "CALM_EMA20_PB" and _out_pb[0]["is_calm"] is True, f"CALM_EMA20_PB err: {_out_pb}"
        assert abs(_out_pb[0]["tp1_r"] - 2.0) < 1e-6 and abs(_out_pb[0]["sl_atr"] - 2.0) < 1e-6 and _out_pb[0]["lock2_trigger_r"] >= 90.0 and _out_pb[0]["use_exit_ml"] is False, f"CALM_EMA20_PB exit cfg err: {_out_pb}"

        # Низкий оборот (< $1M) не должен проходить CALM_EMA20_PB
        _qpb_low = np.full(_n_bars, 20000.0); _qpb_low[-1] = 25000.0
        _df_pb_low = pd.DataFrame({"time_s": _ts_arr, "open": _opb, "high": _hpb, "low": _lpb, "close": _cpb, "quote_vol": _qpb_low})
        _f_pb_low = compute_1h_donchian_features(_df_pb_low, don_n=24)
        assert sm_calm_day.evaluate_calm_1h(_df_pb_low, _f_pb_low, _btc_syn, 0.5, None, mkt_er24=0.35, calm_ml_model=None) == [], "qv24 < $1M не должен проходить CALM_EMA20_PB!"

        # Проверяем также опциональный CALM_DON16 / CALM_QUIET24 + Calm-ML v1
        config.SM_CALM_DON16_ENABLED = True
        config.SM_CALM_SL_ATR = 2.5
        config.SM_CALM_TP1_R = 4.0

        # 1) CALM_DON16: close=2.05 (>2.02 Don16, <2.08 Don24), RVOL=1.35, CLV=0.80 + реальный инференс sm_calm_ml
        _c1, _h1, _l1, _q1 = _close_base.copy(), _high_base.copy(), _low_base.copy(), _qv_base.copy()
        _c1[-1], _l1[-1], _h1[-1], _q1[-1] = 2.05, 2.01, 2.06, 135000.0
        _df1 = pd.DataFrame({"time_s": _ts_arr, "open": _c1 * 0.99, "high": _h1, "low": _l1, "close": _c1, "quote_vol": _q1})
        _p_real_calm = sm_calm_ml.predict_proba(_df1, _btc_syn, 1, 0.5, 0.35)
        assert _p_real_calm is not None and 0.0 < _p_real_calm < 1.0, f"Некорректный прогноз sm_calm_ml: {_p_real_calm}"
        _f1 = compute_1h_donchian_features(_df1, don_n=24)
        _out1 = sm_calm_day.evaluate_calm_1h(_df1, _f1, _btc_syn, 0.5, _MockCalmML(0.30), mkt_er24=0.35, calm_ml_model=_MockCalmML(0.55))
        assert len(_out1) == 1 and _out1[0]["setup"] == "CALM_DON16" and _out1[0]["is_calm"] is True, f"CALM_DON16 err: {_out1}"
        assert abs(_out1[0]["tp1_r"] - 4.0) < 1e-6 and _out1[0]["ttl_hours"] == 0 and abs(_out1[0]["sl_atr"] - 2.5) < 1e-6, f"CALM exit cfg err: {_out1}"
        assert _out1[0].get("ml_source") == "SM-Calm-ML v1 Dual-XGB (JSON)"

        # Отсев слабых сигналов при P < 0.48
        _rej_calm = {}
        _out1_rej = sm_calm_day.evaluate_calm_1h(_df1, _f1, _btc_syn, 0.5, _MockCalmML(0.30), rej=_rej_calm, mkt_er24=0.35, calm_ml_model=_MockCalmML(0.30))
        assert _out1_rej == [] and _rej_calm.get("calm_ml", 0) >= 1, f"Должен сработать отсев calm_ml: {_out1_rej}, {_rej_calm}"

        # 2) CALM_QUIET24: close=2.10 (>2.08 Don24), тихий RVOL=1.15
        _c2, _h2, _l2, _q2 = _close_base.copy(), _high_base.copy(), _low_base.copy(), _qv_base.copy()
        _c2[-1], _l2[-1], _h2[-1], _q2[-1] = 2.10, 2.04, 2.11, 115000.0
        _df2 = pd.DataFrame({"time_s": _ts_arr, "open": _c2 * 0.99, "high": _h2, "low": _l2, "close": _c2, "quote_vol": _q2})
        _f2 = compute_1h_donchian_features(_df2, don_n=24)
        _out2 = sm_calm_day.evaluate_calm_1h(_df2, _f2, _btc_syn, 0.5, _MockCalmML(0.30), mkt_er24=0.35, calm_ml_model=_MockCalmML(0.55))
        assert len(_out2) == 1 and _out2[0]["setup"] == "CALM_QUIET24" and _out2[0]["is_calm"] is True and _out2[0].get("ml_source") == "SM-Calm-ML v1 Dual-XGB (JSON)", f"CALM_QUIET24 err: {_out2}"

        # 3) Непересечение с базовым Don24 (RVOL=1.80 на пробое Don24 -> [])
        _q3 = _q2.copy(); _q3[-1] = 180000.0
        _df3 = pd.DataFrame({"time_s": _ts_arr, "open": _c2 * 0.99, "high": _h2, "low": _l2, "close": _c2, "quote_vol": _q3})
        _f3 = compute_1h_donchian_features(_df3, don_n=24)
        assert sm_calm_day.evaluate_calm_1h(_df3, _f3, _btc_syn, 0.5, _MockCalmML(0.30), mkt_er24=0.35, calm_ml_model=_MockCalmML(0.55)) == [], "Не должно дублировать базовый Don24!"

        # 4) Нет стека EMA200 (close < e200 -> []) для Don16/PB
        _c4 = np.linspace(3.00, 1.50, _n_bars); _h4 = _c4 * 1.005; _l4 = _c4 * 0.995; _c4[-1] = 1.55; _h4[-1] = 1.56
        _df4 = pd.DataFrame({"time_s": _ts_arr, "open": _c4 * 0.99, "high": _h4, "low": _l4, "close": _c4, "quote_vol": _q1})
        _f4 = compute_1h_donchian_features(_df4, don_n=24)
        assert sm_calm_day.evaluate_calm_1h(_df4, _f4, _btc_syn, 0.5, _MockCalmML(0.30), mkt_er24=0.35, calm_ml_model=_MockCalmML(0.55)) == [], "Без полного стека EMA200 вход должен быть запрещён!"

        # 5) Независимый Anti-Chop для Calm (серия стопов Don24 не урезает размер Calm-сделок при DD < 15%)
        _old_hist_ac = list(portfolio.trade_history)
        _old_peak_ac = portfolio.peak_equity
        try:
            _cur_eq_ac = portfolio.get_portfolio_summary()["equity"]
            portfolio.peak_equity = _cur_eq_ac
            portfolio.trade_history = [
                {"symbol": "A", "realized_pnl": -0.5, "is_calm": False},
                {"symbol": "B", "realized_pnl": -0.5, "is_calm": False},
            ]
            assert portfolio.get_anti_chop_state(calm_only=False)["active"] is True
            assert portfolio.get_anti_chop_state(calm_only=True)["active"] is False
        finally:
            portfolio.trade_history = _old_hist_ac
            portfolio.peak_equity = _old_peak_ac
        print(f"  ✓ CALM_PUMP_FADE + CALM_MR_EXT (SL=2.0*ATR, BE @0.8R, TP=1.5R, TTL=36ч, Don24<=3, decoupled Anti-Chop) + Calm-ML v1 (p_real={_p_real_calm*100:.1f}%) работает корректно!")
    finally:
        config.SM_CALM_ENABLED = _old_calm_en
        config.SM_CALM_PUMP_FADE_ENABLED = _old_pump_en
        config.SM_CALM_MR_ENABLED = _old_mr_en
        config.SM_CALM_PB_ENABLED = _old_pb_en
        config.SM_CALM_DON16_ENABLED = _old_don16_en
        config.SM_CALM_SL_ATR = _old_calm_sl
        config.SM_CALM_TP1_R = _old_calm_tp
        config.SM_CALM_BE_TRIGGER_R = _old_calm_be
        config.SM_CALM_TTL_HOURS = _old_calm_ttl

    # Mocked end-to-end тест BitgetFuturesExecutor.self_test_order_roundtrip (Cross Margin без holdSide, market без force, preset fallback -> tpsl -> SL update -> close)
    _orig_req = bitget_executor._request
    _saved_cfg = (
        config.PAPER_TRADING, config.SM_ALLOW_LIVE, config.LIVE_EXCHANGE,
        config.BITGET_API_KEY, config.BITGET_SECRET, config.BITGET_PASSPHRASE, config.BITGET_DEMO,
        bitget_executor.account_ready, bitget_executor.wallet_balance, bitget_executor.available_balance, bitget_executor.pos_mode,
    )
    _mock_calls = []
    _place_ord_cnt = {"n": 0}
    _placed_sl_once = {"v": False}
    _reject_sl_trig = {"v": None}
    _custom_plans = {"v": None}
    _custom_all_pos = {"v": None}
    _custom_hist = {"v": None}

    async def _fake_bg_req(method, path, params=None, signed=False, retry=1, force_no_demo=False):
        _mock_calls.append((method, path, dict(params or {})))
        if path == "/api/v2/mix/market/contracts":
            return 200, {"code": "00000", "data": [{"symbol": "DOGEUSDT", "symbolStatus": "normal", "symbolType": "perpetual", "isRwa": "NO", "pricePlace": "4", "priceEndStep": "1", "sizeMultiplier": "1", "minTradeNum": "1", "minTradeUSDT": "5", "maxLever": "75"}]}
        if path == "/api/v2/mix/account/accounts":
            return 200, {"code": "00000", "data": [{"marginCoin": "USDT", "posMode": "hedge_mode", "usdtEquity": "20.0", "crossedMaxAvailable": "20.0"}]}
        if path == "/api/v2/mix/market/ticker":
            return 200, {"code": "00000", "data": [{"symbol": "DOGEUSDT", "lastPr": "0.1500"}]}
        if path == "/api/v2/mix/account/set-margin-mode":
            return 200, {"code": "00000", "data": {"marginMode": "crossed"}}
        if path == "/api/v2/mix/account/set-leverage":
            if "holdSide" in (params or {}):
                return 400, {"code": "40019", "msg": "holdSide must not be passed in crossed mode"}
            return 200, {"code": "00000", "data": {"leverage": str((params or {}).get("leverage", "10"))}}
        if path == "/api/v2/mix/order/place-order":
            _place_ord_cnt["n"] += 1
            if "force" in (params or {}):
                return 400, {"code": "40019", "msg": "force invalid for market"}
            if "presetStopLossPrice" in (params or {}):
                return 400, {"code": "40808", "msg": "preset rejected on market"}
            return 200, {"code": "00000", "data": {"orderId": "mock_bg_ord_1"}}
        if path == "/api/v2/mix/order/detail":
            return 200, {"code": "00000", "data": {"priceAvg": "0.1500", "baseVolume": "40"}}
        if path == "/api/v2/mix/order/orders-plan-pending":
            if _custom_plans["v"] is not None:
                return 200, {"code": "00000", "data": {"entrustedList": list(_custom_plans["v"])}}
            if _placed_sl_once["v"]:
                return 200, {"code": "00000", "data": {"entrustedList": [{"orderId": "sl_plan_1", "planType": "pos_loss", "holdSide": "long", "triggerPrice": "0.1425"}]}}
            return 200, {"code": "00000", "data": {"entrustedList": []}}
        if path == "/api/v2/mix/order/place-tpsl-order":
            if _reject_sl_trig["v"] is not None and str((params or {}).get("triggerPrice") or "") == str(_reject_sl_trig["v"]):
                return 400, {"code": "40999", "msg": "mock reject new_sl"}
            if (params or {}).get("planType") in ("pos_loss", "loss_plan"):
                _placed_sl_once["v"] = True
            return 200, {"code": "00000", "data": {"orderId": f"plan_{len(_mock_calls)}"}}
        if path == "/api/v2/mix/order/cancel-plan-order":
            return 200, {"code": "00000", "data": {}}
        if path == "/api/v2/mix/position/single-position":
            return 200, {"code": "00000", "data": [{"symbol": "DOGEUSDT", "holdSide": "long", "total": "40"}]}
        if path == "/api/v2/mix/position/all-position":
            return 200, {"code": "00000", "data": list(_custom_all_pos["v"] or [])}
        if path == "/api/v2/mix/order/close-positions":
            return 200, {"code": "00000", "data": {}}
        if path == "/api/v2/mix/position/history-position":
            return 200, {"code": "00000", "data": {"list": list(_custom_hist["v"] if _custom_hist["v"] is not None else [{"closeAvgPrice": "0.1501"}])}}
        return 200, {"code": "00000", "data": {}}

    try:
        bitget_executor._request = _fake_bg_req
        config.PAPER_TRADING = False
        config.SM_ALLOW_LIVE = True
        config.LIVE_EXCHANGE = "bitget"
        config.BITGET_API_KEY = "mock_k"
        config.BITGET_SECRET = "mock_s"
        config.BITGET_PASSPHRASE = "mock_p"
        config.BITGET_DEMO = True
        _rt_ok, _rt_logs = await bitget_executor.self_test_order_roundtrip("DOGEUSDT", 6.0)
        assert _rt_ok is True, f"Mocked Bitget roundtrip failed: {_rt_logs}"
        _lev_calls = [p for (_, pt, p) in _mock_calls if pt == "/api/v2/mix/account/set-leverage"]
        _ord_calls = [p for (_, pt, p) in _mock_calls if pt == "/api/v2/mix/order/place-order"]
        _tpsl_calls = [p for (_, pt, p) in _mock_calls if pt == "/api/v2/mix/order/place-tpsl-order"]
        _cls_calls = [p for (_, pt, p) in _mock_calls if pt == "/api/v2/mix/order/close-positions"]
        assert _lev_calls and all("holdSide" not in p for p in _lev_calls), f"Cross set-leverage не должен передавать holdSide: {_lev_calls}"
        assert len(_ord_calls) == 2 and all("force" not in p and p.get("marginMode") == "crossed" and p.get("tradeSide") == "open" for p in _ord_calls)
        assert any(p.get("planType") == "pos_loss" for p in _tpsl_calls) and any(p.get("planType") == "pos_profit" for p in _tpsl_calls)
        assert len(_cls_calls) == 1

        # 1) Rollback защитного SL при отказе нового SL в update_exchange_sl_tp
        _custom_plans["v"] = [{"orderId": "sl_prev", "planType": "pos_loss", "holdSide": "long", "triggerPrice": "0.1425"}]
        _reject_sl_trig["v"] = "0.148"
        _ok_rb = await bitget_executor.update_exchange_sl_tp("DOGEUSDT", "LONG", new_sl=0.148)
        assert _ok_rb is False, "При отказе нового SL update_exchange_sl_tp должен вернуть False!"
        _sl_restore_calls = [p for (_, pt, p) in _mock_calls if pt == "/api/v2/mix/order/place-tpsl-order" and p.get("planType") in ("pos_loss", "loss_plan")]
        assert _sl_restore_calls and _sl_restore_calls[-1].get("triggerPrice") == "0.1425", f"Не восстановился прежний SL 0.1425: {_sl_restore_calls[-2:]}"
        _reject_sl_trig["v"] = None

        # 2) Авто-дотягивание $4.60 -> >=$5.05 в open_market_with_sl_tp
        _ok_bmp, _err_bmp, _info_bmp = await bitget_executor.open_market_with_sl_tp("DOGEUSDT", "LONG", 4.60, 10, 0.14, 0.17)
        assert _ok_bmp and (_info_bmp["qty"] * _info_bmp["fill_price"]) >= 5.05, f"Ожидалось дотягивание до >=$5.05: {_err_bmp} {_info_bmp}"

        # 3) Фильтр устаревшего history-position + восстановление реального SL/TP при reconcile_positions
        _custom_hist["v"] = [{"closeAvgPrice": "0.9999", "utime": str(int((time.time() - 7200) * 1000))}]
        _px_fresh = await bitget_executor._fetch_last_exit_fill("DOGEUSDT", min_ts_ms=int((time.time() - 60) * 1000))
        assert _px_fresh is not None and abs(_px_fresh - 0.1500) < 1e-6, f"Устаревшая запись закрытия не должна использоваться: {_px_fresh}"

        _saved_pf_rec = (
            portfolio.persist_enabled, dict(portfolio.open_positions), list(portfolio.trade_history),
            portfolio.cash, portfolio.initial_balance, portfolio.peak_equity,
            dict(portfolio.symbol_lockouts), portfolio.consecutive_losses, portfolio.daily_losses_count,
        )
        try:
            portfolio.persist_enabled = False
            portfolio.open_positions = {}
            portfolio.trade_history = []
            _custom_all_pos["v"] = [{"symbol": "DOGEUSDT", "holdSide": "long", "total": "40", "openPriceAvg": "0.1400", "leverage": "10", "marginSize": "0.56", "unrealizedPL": "0.40"}]
            _custom_plans["v"] = [
                {"orderId": "sl_real", "planType": "pos_loss", "holdSide": "long", "triggerPrice": "0.1420"},
                {"orderId": "tp_real", "planType": "pos_profit", "holdSide": "long", "triggerPrice": "0.1800"},
            ]
            await bitget_executor.reconcile_positions(portfolio)
            assert "DOGEUSDT" in portfolio.open_positions
            _imp = portfolio.open_positions["DOGEUSDT"]
            assert abs(_imp["wick_sl"] - 0.1420) < 1e-6 and abs(_imp["tp1"] - 0.1800) < 1e-6
            assert _imp["breakeven_set"] is True and abs(_imp["risk_dist"] - 0.01) < 1e-6
            assert portfolio.cash <= 20.0
        finally:
            (
                portfolio.persist_enabled, portfolio.open_positions, portfolio.trade_history,
                portfolio.cash, portfolio.initial_balance, portfolio.peak_equity,
                portfolio.symbol_lockouts, portfolio.consecutive_losses, portfolio.daily_losses_count,
            ) = _saved_pf_rec
        print("  ✓ Bitget Cross Margin Roundtrip + защита от голого SL + auto-bump $5.05 + sync реальных SL/TP при рестарте подтверждены!")
    finally:
        bitget_executor._request = _orig_req
        (
            config.PAPER_TRADING, config.SM_ALLOW_LIVE, config.LIVE_EXCHANGE,
            config.BITGET_API_KEY, config.BITGET_SECRET, config.BITGET_PASSPHRASE, config.BITGET_DEMO,
            bitget_executor.account_ready, bitget_executor.wallet_balance, bitget_executor.available_balance, bitget_executor.pos_mode,
        ) = _saved_cfg

    # Проверка календаря PnL, агрегации зелёных/красных дней, часовых поясов и сохранения >100 сделок
    import calendar as _cal_mod
    from tracker import compute_daily_pnl_stats, portfolio as _pf_cal

    _ts_kyiv_next = float(_cal_mod.timegm((2026, 12, 6, 23, 30, 0, 0, 0, 0)))  # 2026-12-07 01:30 Europe/Kyiv
    _ts_day1 = float(_cal_mod.timegm((2026, 12, 4, 12, 0, 0, 0, 0)))
    _ts_day2 = float(_cal_mod.timegm((2026, 12, 5, 15, 0, 0, 0, 0)))
    _cal_trades = [
        {"symbol": "AAAUSDT", "realized_pnl": 5.0, "closed_at_ts": _ts_day1, "closed_at": "2026-12-04 12:00:00"},
        {"symbol": "BBBUSDT", "realized_pnl": -1.0, "closed_at_ts": _ts_day1 + 3600, "closed_at": "2026-12-04 13:00:00"},
        {"symbol": "CCCUSDT", "realized_pnl": -3.0, "closed_at_ts": _ts_day2, "closed_at": "2026-12-05 15:00:00"},
        {"symbol": "DDDUSDT", "realized_pnl": 0.0, "closed_at": "2026-12-06 10:00:00"},  # legacy без closed_at_ts -> flat
        {"symbol": "EEEUSDT", "realized_pnl": 6.0, "closed_at_ts": _ts_kyiv_next, "closed_at": "2026-12-06 23:30:00"},
    ]
    _kyiv_st = compute_daily_pnl_stats(_cal_trades, initial_balance=20.0, tz_name="Europe/Kyiv")
    _ks = _kyiv_st["summary"]
    assert _ks["green_days"] == 2 and _ks["red_days"] == 1 and _ks["flat_days"] == 1 and _ks["total_days"] == 4, f"Unexpected Kyiv summary: {_ks}"
    assert abs(_ks["total_pnl"] - 7.0) < 1e-6
    assert abs(_kyiv_st["days_by_date"]["2026-12-04"]["pnl_pct"] - 20.0) < 1e-6
    assert abs(_kyiv_st["days_by_date"]["2026-12-07"]["end_equity"] - 27.0) < 1e-6
    assert _kyiv_st["days_by_date"]["2026-12-06"]["status"] == "flat"
    assert _ks["best_day"] == {"date": "2026-12-07", "pnl_usd": 6.0}
    assert _ks["worst_day"] == {"date": "2026-12-05", "pnl_usd": -3.0}
    assert _ks["current_streak_type"] == "green" and _ks["current_streak_len"] == 1

    _utc_st = compute_daily_pnl_stats(_cal_trades, initial_balance=20.0, tz_name="UTC")
    assert "2026-12-06" in _utc_st["days_by_date"] and "2026-12-07" not in _utc_st["days_by_date"]
    assert abs(_utc_st["days_by_date"]["2026-12-06"]["pnl_usd"] - 6.0) < 1e-6

    _saved_hist_cal = _pf_cal.trade_history
    try:
        _pf_cal.trade_history = [{"symbol": f"T{i}USDT", "realized_pnl": 0.5, "closed_at": "2026-12-07 10:00:00"} for i in range(150)]
        _exp_cal = _pf_cal.export_state_dict()
        assert len(_exp_cal["trade_history"]) == 150, f"Ожидалось 150 сделок в экспорте, получено {len(_exp_cal['trade_history'])}"
    finally:
        _pf_cal.trade_history = _saved_hist_cal
    print("  ✓ Календарь PnL (зелёные/красные дни, Europe/Kyiv vs UTC, legacy closed_at, история >100 сделок) подтверждён!")

    # Проверка двустороннего Anti-Chop риска (8.0% ⇄ 4.0%: падение при пиле и возврат при восстановлении)
    from tracker import compute_anti_chop_state
    _saved_ac_cfg = (
        config.SM_ANTI_CHOP_ENABLED, config.SM_RISK_PCT, config.SM_ANTI_CHOP_RISK_MULT,
        config.SM_ANTI_CHOP_LOSS_STREAK, config.SM_ANTI_CHOP_DD_PCT, config.SM_ANTI_CHOP_RECOVER_WINS,
        config.SM_ANTI_CHOP_MIN_RISK,
    )
    _saved_ac_pf = (_pf_cal.cash, _pf_cal.peak_equity, list(_pf_cal.trade_history), len(_pf_cal.open_positions))
    try:
        config.SM_ANTI_CHOP_ENABLED = True
        config.SM_RISK_PCT = 0.080
        config.SM_ANTI_CHOP_RISK_MULT = 0.50
        config.SM_ANTI_CHOP_LOSS_STREAK = 2
        config.SM_ANTI_CHOP_DD_PCT = 0.15
        config.SM_ANTI_CHOP_RECOVER_WINS = 2
        config.SM_ANTI_CHOP_MIN_RISK = 0.030

        st_0 = compute_anti_chop_state([], 20.0, 20.0)
        assert st_0["active"] is False and abs(st_0["risk_pct"] - 0.080) < 1e-6

        st_1l = compute_anti_chop_state([{"realized_pnl": -1.5}], 18.5, 20.0)
        assert st_1l["active"] is False and abs(st_1l["risk_pct"] - 0.080) < 1e-6

        st_2l = compute_anti_chop_state([{"realized_pnl": -1.4}, {"realized_pnl": -1.3}], 17.3, 20.0)
        assert st_2l["active"] is True and abs(st_2l["risk_pct"] - 0.040) < 1e-6

        # После 2L (DD < 15%) первый же плюс сразу возвращает риск обратно на 8.0%
        st_rec1 = compute_anti_chop_state(
            [{"realized_pnl": -1.4}, {"realized_pnl": -1.3}, {"realized_pnl": 1.2}], 18.5, 20.0
        )
        assert st_rec1["active"] is False and abs(st_rec1["risk_pct"] - 0.080) < 1e-6

        # При просадке >= 15% даже после 1 плюса остаётся 4.0%, но 2 плюса подряд переключают обратно на 8.0%
        st_dd_1w = compute_anti_chop_state([{"realized_pnl": -5.0}, {"realized_pnl": 0.5}], 15.0, 20.0)
        assert st_dd_1w["active"] is True and abs(st_dd_1w["risk_pct"] - 0.040) < 1e-6

        st_dd_2w = compute_anti_chop_state(
            [{"realized_pnl": -5.0}, {"realized_pnl": 0.5}, {"realized_pnl": 0.6}], 16.1, 20.0
        )
        assert st_dd_2w["active"] is False and abs(st_dd_2w["risk_pct"] - 0.080) < 1e-6

        # Если после возврата на 8% при DD >= 15% снова случается минус — возвращается защита 4%, а при выходе DD < 15% снова 8%
        st_dd_back = compute_anti_chop_state(
            [{"realized_pnl": -5.0}, {"realized_pnl": 0.5}, {"realized_pnl": 0.6}, {"realized_pnl": -0.8}], 15.3, 20.0
        )
        assert st_dd_back["active"] is True and abs(st_dd_back["risk_pct"] - 0.040) < 1e-6

        st_dd_healed = compute_anti_chop_state(
            [{"realized_pnl": -5.0}, {"realized_pnl": 0.5}, {"realized_pnl": 0.6}, {"realized_pnl": -0.8}, {"realized_pnl": 2.7}], 18.0, 20.0
        )
        assert st_dd_healed["active"] is False and abs(st_dd_healed["risk_pct"] - 0.080) < 1e-6

        _pf_cal.trade_history = [{"realized_pnl": -1.5}, {"realized_pnl": -1.5}]
        _pf_cal.cash = 17.0
        _pf_cal.peak_equity = 20.0
        _pf_st = _pf_cal.get_anti_chop_state()
        assert _pf_st["active"] is True and abs(_pf_st["risk_pct"] - 0.040) < 1e-6

        config.SM_ANTI_CHOP_ENABLED = False
        _pf_off = _pf_cal.get_anti_chop_state()
        assert _pf_off["active"] is False and abs(_pf_off["risk_pct"] - 0.080) < 1e-6

        # Проверка Умного ML-риска (4%/8%/10% ⇄ 3%/4%/5% при Anti-Chop и возврате)
        from tracker import compute_smart_ml_risk
        config.SM_ANTI_CHOP_ENABLED = True
        _saved_tiered = config.SM_ML_TIERED_RISK_ENABLED
        try:
            config.SM_ML_TIERED_RISK_ENABLED = True
            r_low = compute_smart_ml_risk(0.229, st_0)
            r_mid = compute_smart_ml_risk(0.266, st_0)
            r_hi = compute_smart_ml_risk(0.320, st_0)
            assert abs(r_low["risk_pct"] - 0.040) < 1e-6 and r_low["tier_tag"] == "ML22-25%"
            assert abs(r_mid["risk_pct"] - 0.080) < 1e-6 and r_mid["tier_tag"] == "ML25-30%"
            assert abs(r_hi["risk_pct"] - 0.100) < 1e-6 and "ML>=30%" in r_hi["tier_tag"]

            c_low = compute_smart_ml_risk(0.229, st_2l)
            c_mid = compute_smart_ml_risk(0.266, st_2l)
            c_hi = compute_smart_ml_risk(0.320, st_2l)
            assert abs(c_low["risk_pct"] - 0.030) < 1e-6
            assert abs(c_mid["risk_pct"] - 0.040) < 1e-6
            assert abs(c_hi["risk_pct"] - 0.050) < 1e-6

            rec_mid = compute_smart_ml_risk(0.266, st_dd_2w)
            rec_hi = compute_smart_ml_risk(0.320, st_dd_2w)
            assert abs(rec_mid["risk_pct"] - 0.080) < 1e-6 and abs(rec_hi["risk_pct"] - 0.100) < 1e-6

            config.SM_ML_TIERED_RISK_ENABLED = False
            assert abs(compute_smart_ml_risk(0.229, st_0)["risk_pct"] - 0.080) < 1e-6
            assert abs(compute_smart_ml_risk(0.229, st_2l)["risk_pct"] - 0.040) < 1e-6
        finally:
            config.SM_ML_TIERED_RISK_ENABLED = _saved_tiered
    finally:
        (
            config.SM_ANTI_CHOP_ENABLED, config.SM_RISK_PCT, config.SM_ANTI_CHOP_RISK_MULT,
            config.SM_ANTI_CHOP_LOSS_STREAK, config.SM_ANTI_CHOP_DD_PCT, config.SM_ANTI_CHOP_RECOVER_WINS,
            config.SM_ANTI_CHOP_MIN_RISK,
        ) = _saved_ac_cfg
        _pf_cal.cash, _pf_cal.peak_equity, _pf_cal.trade_history, _ = _saved_ac_pf
    # Проверка нового дефолтного ровного риска 8.0% ⇄ 6.0% (V20 Boost, возврат после 1 плюса, без тиров ML)
    from tracker import compute_smart_ml_risk as _cs_flat
    _st_flat_ok = compute_anti_chop_state([], 20.0, 20.0)
    _st_flat_ac = compute_anti_chop_state([{"realized_pnl": -1.6}, {"realized_pnl": -1.6}], 16.8, 20.0)
    _st_flat_rec = compute_anti_chop_state([{"realized_pnl": -1.6}, {"realized_pnl": -1.6}, {"realized_pnl": 1.0}], 17.8, 20.0)
    assert abs(_cs_flat(0.23, _st_flat_ok)["risk_pct"] - 0.080) < 1e-6
    assert abs(_cs_flat(0.35, _st_flat_ok)["risk_pct"] - 0.080) < 1e-6
    assert abs(_cs_flat(0.23, _st_flat_ac)["risk_pct"] - 0.060) < 1e-4
    assert abs(_cs_flat(0.35, _st_flat_ac)["risk_pct"] - 0.060) < 1e-4
    assert _st_flat_rec["active"] is False and abs(_cs_flat(0.23, _st_flat_rec)["risk_pct"] - 0.080) < 1e-6
    print("  ✓ Двусторонний Anti-Chop (вкл. ровный 8.0% ⇄ 6.0% V20 Boost, возврат 1 плюс и legacy-тиры) подтверждён!")

    # Проверка sticky Bitget 429 retry (без мгновенного сброса на OKX) и авто-восстановления скорости сканера
    class _FakeResp:
        def __init__(self, status, payload, headers=None):
            self.status = status
            self._payload = payload
            self.headers = headers or {}
        async def json(self):
            return self._payload
        async def __aenter__(self):
            return self
        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeSession:
        def __init__(self, responses):
            self._responses = list(responses)
            self.urls = []
        def get(self, url, params=None):
            self.urls.append(url)
            return self._responses.pop(0)

    _orig_get_session = binance_client.get_session
    _saved_bc = (
        binance_client.preferred_mirror_name,
        dict(binance_client._mirror_min_interval),
        dict(binance_client._mirror_ok_streak),
        dict(binance_client._mirror_cooldowns),
        dict(binance_client._mirror_ban_type),
        binance_client.active_mirror_idx,
    )
    try:
        bg_i = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "bitget")
        okx_i = next(i for i, m in enumerate(binance_client.mirrors) if m["name"] == "okx")
        binance_client._mirror_cooldowns.clear()
        binance_client._mirror_ban_type.clear()
        binance_client.preferred_mirror_name = "bitget"
        binance_client.active_mirror_idx = bg_i
        binance_client._mirror_min_interval["bitget"] = binance_client._mirror_base_interval["bitget"]
        binance_client._mirror_ok_streak.clear()

        ok_bg = {"code": "00000", "data": [{"lastPr": "100.0", "bidPr": "99.9", "askPr": "100.1"}]}
        fs1 = _FakeSession([_FakeResp(429, {}), _FakeResp(429, {}), _FakeResp(200, ok_bg)])
        async def _fake_sess_1():
            return fs1
        binance_client.get_session = _fake_sess_1
        res1 = await binance_client._request_with_fallback("price", {"symbol": "BTCUSDT"})
        assert res1 and float(res1["price"]) > 0
        assert binance_client.active_mirror_name == "bitget", f"После 2x 429 должен остаться Bitget, получено {binance_client.active_mirror_name}"
        assert all("bitget.com" in u for u in fs1.urls) and len(fs1.urls) == 3
        assert binance_client._mirror_min_interval["bitget"] <= 0.35

        # 10 успешных запросов плавно возвращают скорость сканера обратно вниз к базовой
        slowed_gap = binance_client._mirror_min_interval["bitget"]
        fs2 = _FakeSession([_FakeResp(200, ok_bg) for _ in range(10)])
        async def _fake_sess_2():
            return fs2
        binance_client.get_session = _fake_sess_2
        for _ in range(10):
            await binance_client._request_with_fallback("price", {"symbol": "BTCUSDT"})
        assert binance_client._mirror_min_interval["bitget"] < slowed_gap, "После 10 успешных запросов интервал должен восстановиться!"

        # После 3 подряд 429 на Bitget (при недоступных fapi/bybit) должен корректно сработать резерв (OKX)
        binance_client._mirror_cooldowns[0] = time.time() + 60.0
        binance_client._mirror_cooldowns[1] = time.time() + 60.0
        ok_okx = {"code": "0", "data": [{"last": "100.0", "bidPx": "99.9", "askPx": "100.1"}]}
        fs3 = _FakeSession([_FakeResp(429, {}), _FakeResp(429, {}), _FakeResp(429, {}), _FakeResp(200, ok_okx)])
        async def _fake_sess_3():
            return fs3
        binance_client.get_session = _fake_sess_3
        res3 = await binance_client._request_with_fallback("price", {"symbol": "BTCUSDT"})
        assert res3 and binance_client.active_mirror_idx == okx_i
    finally:
        binance_client.get_session = _orig_get_session
        (
            binance_client.preferred_mirror_name,
            binance_client._mirror_min_interval,
            binance_client._mirror_ok_streak,
            binance_client._mirror_cooldowns,
            binance_client._mirror_ban_type,
            binance_client.active_mirror_idx,
        ) = _saved_bc
    print("  ✓ Sticky Bitget 429-retry (без ложного ухода на OKX) и авто-восстановление скорости подтверждены!")

    # Проверка [V10] Bitget/Bybit нормализации (fundingRate, openInterest, spread_pct) и 5 защит + OI Boost в sm_live
    _norm_bg = binance_client._normalize_bitget_response("ticker24", {
        "code": "00000",
        "data": [
            {"symbol": "BTCUSDT", "lastPr": "45000", "usdtVolume": "100000000", "change24h": "0.02", "high24h": "46000", "low24h": "44000", "bidPr": "44990", "askPr": "45010", "fundingRate": "0.0001", "holdingAmount": "36200", "ts": str(int(time.time() * 1000))},
            {"symbol": "BADUSDT", "lastPr": "1.0", "usdtVolume": "5000000", "bidPr": "0.99", "askPr": "1.01", "fundingRate": "", "holdingAmount": "", "ts": str(int(time.time() * 1000))},
        ],
    })
    assert _norm_bg and len(_norm_bg) == 2 and _norm_bg[0]["fundingRate"] == "0.0001" and _norm_bg[0]["openInterest"] == "36200"
    _norm_by = binance_client._normalize_bybit_response("ticker24", {
        "retCode": 0,
        "result": {"list": [{"symbol": "ETHUSDT", "lastPrice": "3000", "turnover24h": "50000000", "price24hPcnt": "0.01", "bid1Price": "2999", "ask1Price": "3001", "fundingRate": "-0.0002", "openInterest": "850000"}]},
    })
    assert _norm_by and len(_norm_by) == 1 and _norm_by[0]["fundingRate"] == "-0.0002" and _norm_by[0]["openInterest"] == "850000"

    import sm_live as _sml_mod
    _sm = _sml_mod.SmartMoneyLive()
    _sm_now = int(time.time() // 3600 * 3600)
    _sm._record_oi_snapshots({"CFGUSDT": {"open_interest": 10000.0}, "BRUSDT": {"open_interest": 10000.0}}, _sm_now - 4 * 3600, {"CFGUSDT", "BRUSDT"})
    _sm._record_oi_snapshots({"CFGUSDT": {"open_interest": 9274.0}, "BRUSDT": {"open_interest": 10500.0}}, _sm_now, {"CFGUSDT", "BRUSDT"})
    assert abs((await _sm._fetch_oi4_change("CFGUSDT", _sm_now)) - (-0.0726)) < 1e-4
    assert abs((await _sm._fetch_oi4_change("BRUSDT", _sm_now)) - 0.05) < 1e-4
    # Fail-open при недоступной истории OI
    _sm._oi4_cache[("FAILOPENUSDT", _sm_now)] = None
    assert await _sm._fetch_oi4_change("FAILOPENUSDT", _sm_now) is None

    _df_sm = pd.DataFrame({
        "time_s": [_sm_now], "open": [1.0], "high": [1.1], "low": [0.99], "close": [1.05],
        "volume": [1000.0], "quote_vol": [5000000.0], "atr_pct": [0.03], "rvol": [3.0],
        "clv": [0.85], "rsi": [65.0], "adx": [28.0], "alpha4": [0.02], "range_atr": [1.5],
        "brk_up_atr": [0.5], "brk_dn_atr": [0.0], "squeeze": [0.8], "base_atr": [2.0],
    })
    _cand_base = {"sym": "TESTUSDT", "side": 1, "score": 7, "atr": 0.03, "close": 1.05, "taker_delta4": 0.1,
                  "rvol": 3.0, "clv": 0.85, "ml_p": 0.28, "is_calm": False, "setup": "1H_DON24", "f": _df_sm}
    _orig_extra = _sm._extra
    _orig_fetch_px = binance_client.fetch_price
    _orig_paper_bg = _sm._is_realistic_paper_bitget
    _orig_oi_mult = config.SM_OI_BOOST_MULT
    async def _mock_extra(sym): return {"funding": np.nan, "open_interest": np.nan}
    async def _mock_px(sym): return 1.051
    _sm._extra = _mock_extra
    binance_client.fetch_price = _mock_px
    _sm._is_realistic_paper_bitget = lambda: False
    try:
        portfolio.open_positions.clear(); portfolio.trade_history.clear(); portfolio.cash = 100.0
        portfolio.peak_equity = 100.0; portfolio.calm_peak_equity = 100.0
        _sm.stats = {"scans": 0, "signals": 0, "opened": 0, "errors": 0}
        # 1) Climax RVOL 429x блокируется глобальным потолком SM_DON_MAX_RVOL=50x даже в активный день (|BTC 24h|=4%)
        _c_climax = dict(_cand_base, sym="CFGUSDT", rvol=429.0)
        await _sm._try_open(_c_climax, -0.04, ticker_info={"funding_rate": 0.00005, "spread_pct": 0.0005})
        assert "CFGUSDT" not in portfolio.open_positions
        # 2) Перегретый платный фандинг (+0.03% > 0.015%) блокируется
        await _sm._try_open(dict(_cand_base, sym="FUNDHOTUSDT"), -0.04, ticker_info={"funding_rate": 0.0003, "spread_pct": 0.0005})
        assert "FUNDHOTUSDT" not in portfolio.open_positions
        # 3) Широкий спред (> 0.20%) блокируется
        await _sm._try_open(dict(_cand_base, sym="WIDESPRUSDT"), -0.04, ticker_info={"funding_rate": 0.00005, "spread_pct": 0.0045})
        assert "WIDESPRUSDT" not in portfolio.open_positions
        # 4) Падающий OI (-7.26%) блокируется
        await _sm._try_open(dict(_cand_base, sym="CFGUSDT"), -0.04, ticker_info={"funding_rate": 0.00005, "spread_pct": 0.0005})
        assert "CFGUSDT" not in portfolio.open_positions
        # 5) V20 Boost дефолт (SM_OI_BOOST_MULT=1.0): растущий OI (+5.0%) проходит с ровным риском 8.0% без раздувания
        await _sm._try_open(dict(_cand_base, sym="BRUSDT", ml_p=0.28), 0.04, ticker_info={"funding_rate": 0.00005, "spread_pct": 0.0005})
        assert "BRUSDT" in portfolio.open_positions and "8.0%" in portfolio.open_positions["BRUSDT"]["groq_reason"] and "⚡OI4h" not in portfolio.open_positions["BRUSDT"]["groq_reason"]
        # Опциональный режим OI Boost (1.25x: 8.0% -> 10.0%, потолок 11.0%)
        config.SM_OI_BOOST_MULT = 1.25
        _sm.bar_opened.clear()
        _sm._record_oi_snapshots({"TOPMLUSDT": {"open_interest": 1000.0}}, _sm_now - 4 * 3600, {"CFGUSDT", "BRUSDT", "TOPMLUSDT"})
        _sm._record_oi_snapshots({"TOPMLUSDT": {"open_interest": 1060.0}}, _sm_now, {"CFGUSDT", "BRUSDT", "TOPMLUSDT"})
        await _sm._try_open(dict(_cand_base, sym="TOPMLUSDT", ml_p=0.35), 0.04, ticker_info={"funding_rate": -0.0003, "spread_pct": 0.0005})
        assert "TOPMLUSDT" in portfolio.open_positions and "10.0%" in portfolio.open_positions["TOPMLUSDT"]["groq_reason"]
        # 6) V20 щит риска: при 4 незащищённых позах (BRUSDT, TOPMLUSDT, FILLUNSH1USDT, FILLUNSH2USDT без БУ) 5-я FAILOPENUSDT блокируется; после выхода BRUSDT в БУ открывается с ровным риском 8.0%
        assert portfolio.open_position("FILLUNSH1USDT", "LONG", 1.0, 2.0, 0.9, 1.3, 1.5, "fill", leverage=10)
        assert portfolio.open_position("FILLUNSH2USDT", "LONG", 1.0, 2.0, 0.9, 1.3, 1.5, "fill", leverage=10)
        _sm._oi4_cache[("FAILOPENUSDT", _sm_now)] = None
        await _sm._try_open(dict(_cand_base, sym="FAILOPENUSDT", side=-1, ml_p=0.28), 0.04, ticker_info={"funding_rate": 0.0003, "spread_pct": 0.0005})
        assert "FAILOPENUSDT" not in portfolio.open_positions, "V20 должен блокировать 5-ю позу при 4 незащищённых без БУ!"
        portfolio.open_positions["BRUSDT"]["breakeven_set"] = True
        await _sm._try_open(dict(_cand_base, sym="FAILOPENUSDT", side=-1, ml_p=0.28), 0.04, ticker_info={"funding_rate": 0.0003, "spread_pct": 0.0005})
        assert "FAILOPENUSDT" in portfolio.open_positions and "8.0%" in portfolio.open_positions["FAILOPENUSDT"]["groq_reason"]
    finally:
        config.SM_OI_BOOST_MULT = _orig_oi_mult
        _sm._extra = _orig_extra
        binance_client.fetch_price = _orig_fetch_px
        _sm._is_realistic_paper_bitget = _orig_paper_bg
        portfolio.open_positions.clear(); portfolio.trade_history.clear(); portfolio.cash = 100.0
        portfolio.peak_equity = 100.0; portfolio.calm_peak_equity = 100.0
    print("  ✓ Защиты V10/V20 (RVOL<=50x, Funding<=0.015%, Spread<=0.20%, OI4h>=-2%, щит 4 без БУ, OI Boost выкл / опц. 1.25x->10.0%) подтверждены!")

    # Проверка трекинга mfe_at_ts (bars_since_mfe для Exit-ML по тикам и 5m свечам LONG/SHORT)
    _saved_mfe_pf = (portfolio.persist_enabled, dict(portfolio.open_positions), float(portfolio.cash))
    try:
        portfolio.persist_enabled = False
        portfolio.open_positions.clear()
        portfolio.cash = 100.0
        assert portfolio.open_position("MFELONGUSDT", "LONG", 10.0, 2.0, 9.0, 14.0, 15.0, "test", leverage=10)
        assert portfolio.open_position("MFESHORTUSDT", "SHORT", 10.0, 2.0, 11.0, 6.0, 5.0, "test", leverage=10)
        _pos_l = portfolio.open_positions["MFELONGUSDT"]
        _pos_s = portfolio.open_positions["MFESHORTUSDT"]
        assert _pos_l["mfe_at_ts"] == _pos_l["opened_at"]
        assert _pos_s["mfe_at_ts"] == _pos_s["opened_at"]

        _old_ts = time.time() - 3600.0
        _pos_l["opened_at"] = _old_ts
        _pos_l["mfe_at_ts"] = _old_ts
        _pos_s["opened_at"] = _old_ts
        _pos_s["mfe_at_ts"] = _old_ts

        portfolio.update_position_prices({"MFELONGUSDT": 11.0, "MFESHORTUSDT": 11.0})
        assert _pos_l["highest_price"] == 11.0 and _pos_l["mfe_at_ts"] > _old_ts
        assert _pos_s["highest_price"] == 11.0 and _pos_s["lowest_price"] == 10.0 and _pos_s["mfe_at_ts"] == _old_ts

        _t_long_peak1 = _pos_l["mfe_at_ts"]
        assert portfolio.update_position_extremes(_pos_l, 12.5, 9.5, now_ts=_t_long_peak1 + 600.0) is True
        assert _pos_l["highest_price"] == 12.5 and _pos_l["lowest_price"] == 9.5
        assert _pos_l["mfe_at_ts"] == _t_long_peak1 + 600.0

        assert portfolio.update_position_extremes(_pos_l, 12.0, 9.2, now_ts=_t_long_peak1 + 1200.0) is False
        assert _pos_l["highest_price"] == 12.5 and _pos_l["lowest_price"] == 9.2
        assert _pos_l["mfe_at_ts"] == _t_long_peak1 + 600.0

        assert portfolio.update_position_extremes(_pos_s, 11.5, 8.5, now_ts=_old_ts + 900.0) is True
        assert _pos_s["highest_price"] == 11.5 and _pos_s["lowest_price"] == 8.5
        assert _pos_s["mfe_at_ts"] == _old_ts + 900.0

        assert portfolio.update_position_extremes(_pos_s, 11.8, 9.0, now_ts=_old_ts + 1500.0) is False
        assert _pos_s["highest_price"] == 11.8 and _pos_s["lowest_price"] == 8.5
        assert _pos_s["mfe_at_ts"] == _old_ts + 900.0
    finally:
        portfolio.persist_enabled, portfolio.open_positions, portfolio.cash = _saved_mfe_pf
    print("  ✓ Трекер mfe_at_ts (bars_since_mfe для Exit-ML по тикам и 5m свечам LONG/SHORT) подтверждён!")

    # Проверка Anti-Chop по реализованному пику (плавающий спайк не раздувает peak_equity) и Гибрида 50%@2R+50%@4R
    _saved_hyb_pf = (
        portfolio.persist_enabled,
        dict(portfolio.open_positions),
        list(portfolio.trade_history),
        float(portfolio.cash),
        float(portfolio.peak_equity),
    )
    try:
        portfolio.persist_enabled = False
        portfolio.open_positions.clear()
        portfolio.trade_history.clear()
        portfolio.cash = 20.0
        portfolio.peak_equity = 20.0

        # 1) Anti-Chop: временный плавающий спайк до $26 не поднимает peak_equity выше $20
        assert portfolio.open_position("ACPEAKUSDT", "LONG", 10.0, 2.0, 9.0, 12.0, 14.0, "test", leverage=10)
        portfolio.open_positions["ACPEAKUSDT"]["unrealized_pnl"] = 6.0
        _sum_hi = portfolio.get_portfolio_summary()
        assert _sum_hi["equity"] == 26.0 and _sum_hi["realized_equity"] == 20.0
        assert abs(portfolio.peak_equity - 20.0) < 1e-6
        # Откат до $19.85 (всего -0.75% от старта $20) НЕ должен ложно включать Anti-Chop
        portfolio.open_positions["ACPEAKUSDT"]["unrealized_pnl"] = -0.15
        _st_ok = portfolio.get_anti_chop_state()
        assert _st_ok["active"] is False and _st_ok["dd_pct"] < 0.02
        # Реальная плавающая просадка >= 15% ниже реализованного пика ($16.50 <= $20 * 0.85) ДОЛЖНА включить Anti-Chop
        portfolio.open_positions["ACPEAKUSDT"]["unrealized_pnl"] = -3.50
        _st_dd = portfolio.get_anti_chop_state()
        assert _st_dd["active"] is True and _st_dd["dd_pct"] >= 0.15

        # 2) Жизненный цикл Гибрида 50%@2R + 50%@4R для LONG и SHORT (прокол пика + полный выход без пыли)
        portfolio.open_positions.clear()
        portfolio.trade_history.clear()
        portfolio.cash = 20.0
        portfolio.peak_equity = 20.0
        _hyb_plan_l = {"profile": "SMART_MONEY_TG_1H_DON24", "tp1_r": 2.0, "tp1_share": 0.50, "tp1_lock_r": 1.0, "tp2_r": 4.0, "tp2_share": 0.50, "tp2_lock_r": 1.0}
        assert portfolio.open_position("HYBLONGUSDT", "LONG", 10.0, 2.0, 9.0, 12.0, 14.0, "hybrid-l", leverage=10, exit_plan=_hyb_plan_l)
        portfolio.close_position("HYBLONGUSDT", 12.0, "🎯 TP1 2.00R (+200.0%): 50% в кэш", partial_pct=0.50)
        assert "HYBLONGUSDT" in portfolio.open_positions
        _hl = portfolio.open_positions["HYBLONGUSDT"]
        assert abs(_hl["margin_usdt"] - 1.0) < 1e-4 and _hl["realized_pnl_accum"] > 1.9
        _sum_after_tp1 = portfolio.get_portfolio_summary()
        assert _sum_after_tp1["realized_equity"] > 21.5 and portfolio.peak_equity > 21.5
        portfolio.close_position("HYBLONGUSDT", 14.0, "🚀 TP2 4.00R (+400.0%): еще 50% в кэш", partial_pct=1.0)
        assert "HYBLONGUSDT" not in portfolio.open_positions and len(portfolio.trade_history) == 1
        _rec_l = portfolio.trade_history[-1]
        assert abs(_rec_l["exit_price"] - 13.0) < 1e-4 and _rec_l["realized_pnl"] > 5.8

        _hyb_plan_s = {"profile": "SMART_MONEY_TG_1H_DON24", "tp1_r": 2.0, "tp1_share": 0.50, "tp1_lock_r": 1.0, "tp2_r": 4.0, "tp2_share": 0.50, "tp2_lock_r": 1.0}
        assert portfolio.open_position("HYBSHORTUSDT", "SHORT", 10.0, 2.0, 11.0, 8.0, 6.0, "hybrid-s", leverage=10, exit_plan=_hyb_plan_s)
        portfolio.close_position("HYBSHORTUSDT", 8.0, "🎯 TP1 2.00R (+200.0%): 50% в кэш", partial_pct=0.50)
        assert "HYBSHORTUSDT" in portfolio.open_positions and abs(portfolio.open_positions["HYBSHORTUSDT"]["margin_usdt"] - 1.0) < 1e-4
        portfolio.close_position("HYBSHORTUSDT", 6.0, "🚀 TP2 4.00R (+400.0%): еще 50% в кэш", partial_pct=1.0)
        assert "HYBSHORTUSDT" not in portfolio.open_positions and len(portfolio.trade_history) == 2
        _rec_s = portfolio.trade_history[-1]
        assert abs(_rec_s["exit_price"] - 7.0) < 1e-4 and _rec_s["realized_pnl"] > 5.8
    finally:
        (
            portfolio.persist_enabled,
            portfolio.open_positions,
            portfolio.trade_history,
            portfolio.cash,
            portfolio.peak_equity,
        ) = _saved_hyb_pf
    print("  ✓ Фикс Anti-Chop по реализованному пику и Гибрид 50%@2R + 50%@4R (LONG/SHORT) подтверждены!")

    # Проверка фильтра и сортировки Alpha24-лидеров (alpha24 >= +3%, rank = alpha24 не перезаписывается ML)
    import sm_live as _sml_mod
    def _mk_brk_df(r24_target: float, rvol_mult: float) -> pd.DataFrame:
        n_b = 260
        t0_b = 1796000000
        ts_b = np.arange(t0_b, t0_b + n_b * 3600, 3600)
        closes = np.linspace(80.0, 100.0, n_b)
        # Ensure exact 24h return c[-1]/c[-25] - 1 == r24_target while staying strictly above Don24 high & EMAs
        closes[-25:] = np.linspace(100.0, 100.0 * (1.0 + r24_target * 0.6), 25)
        closes[-1] = closes[-25] * (1.0 + r24_target)
        highs = closes * 1.003
        lows = closes * 0.997
        # Keep prior 24h highs below final close breakout
        highs[-25:-1] = np.minimum(highs[-25:-1], closes[-1] * 0.995)
        lows[-1] = closes[-1] * 0.99
        highs[-1] = closes[-1] * 1.001
        opens = closes * 0.996
        qv = np.full(n_b, 50000.0)
        qv[-1] = 50000.0 * rvol_mult
        return pd.DataFrame({"time_s": ts_b, "open": opens, "high": highs, "low": lows, "close": closes, "volume": qv / closes, "quote_vol": qv, "tbq": qv * 0.6})

    _orig_ml_pred = _sml_mod.sm_ml_v7.predict_proba
    _orig_ml_on = config.SM_ML_V7_ENABLED
    _orig_min_a24 = config.SM_MIN_ALPHA24
    _orig_sort_a24 = config.SM_SORT_BY_ALPHA24
    _orig_btc_ext = config.SM_BTC_EMA_MAX_EXT
    try:
        assert config.SM_MIN_ALPHA24 <= -0.9, f"expected V19 SM_MIN_ALPHA24 <= -0.9, got {config.SM_MIN_ALPHA24}"
        assert config.SM_SORT_BY_ALPHA24 is True and abs(config.SM_BTC_EMA_MAX_EXT - 0.002) < 1e-6
        config.SM_ML_V7_ENABLED = True
        _ml_map = {"ALPHALOWUSDT": 0.40, "ALPHAMIDUSDT": 0.35, "ALPHATOPUSDT": 0.24}
        _df_map_a = {
            "ALPHALOWUSDT": _mk_brk_df(0.010, 5.0),
            "ALPHAMIDUSDT": _mk_brk_df(0.045, 4.0),
            "ALPHATOPUSDT": _mk_brk_df(0.090, 2.0),
        }
        _cur_sym_a = {"s": ""}
        def _fake_pred(df_, btc_, side_, br_):
            for _k, _v in _df_map_a.items():
                if df_ is _v:
                    return _ml_map[_k]
            return 0.30
        _sml_mod.sm_ml_v7.predict_proba = _fake_pred
        _btc_a = _mk_brk_df(0.02, 1.5)
        # 1) V19 Anti-Chase (дефолт SM_BTC_EMA_MAX_EXT = 0.002): растущий BTC блокирует все 3 LONG
        _rej_chase = {}
        _cands_chase = _sm._heavy(list(_df_map_a.items()), _btc_a, btc_tr=0.0, rej=_rej_chase, mkt_breadth=0.6, calm_active=False)
        assert len(_cands_chase) == 0 and _rej_chase.get("btc_chase") == 3, f"expected btc_chase=3, got cands={len(_cands_chase)}, rej={_rej_chase}"

        # 2) V19 дефолт сортировки (SM_SORT_BY_ALPHA24 = True, без фильтра btc_chase): все 3 проходят и сортируются по alpha24 descending
        config.SM_BTC_EMA_MAX_EXT = 99.0
        _rej_v19 = {}
        _cands_v19 = _sm._heavy(list(_df_map_a.items()), _btc_a, btc_tr=0.0, rej=_rej_v19, mkt_breadth=0.6, calm_active=False)
        _cands_v19.sort(key=lambda c: (not bool(c.get("is_calm", False)), c.get("rank", 0.0), c["score"], c["atr"]), reverse=True)
        assert _rej_v19.get("alpha24", 0) == 0, f"expected no alpha24 rejects under V19 default, got {_rej_v19}"
        assert [c["sym"] for c in _cands_v19] == ["ALPHATOPUSDT", "ALPHAMIDUSDT", "ALPHALOWUSDT"], f"unexpected V19 order: {[c['sym'] for c in _cands_v19]}"
        for _c in _cands_v19:
            assert abs(_c["rank"] - _c["alpha24"]) < 1e-4, f"expected rank=alpha24 under V19, got {_c}"

        # 3) Явный режим сортировки по ML (SM_SORT_BY_ALPHA24 = False, SM_MIN_ALPHA24 = -1.0)
        config.SM_SORT_BY_ALPHA24 = False
        _rej_ml = {}
        _cands_ml = _sm._heavy(list(_df_map_a.items()), _btc_a, btc_tr=0.0, rej=_rej_ml, mkt_breadth=0.6, calm_active=False)
        _cands_ml.sort(key=lambda c: (not bool(c.get("is_calm", False)), c.get("rank", 0.0), c["score"], c["atr"]), reverse=True)
        assert [c["sym"] for c in _cands_ml] == ["ALPHALOWUSDT", "ALPHAMIDUSDT", "ALPHATOPUSDT"], f"unexpected ML order: {[c['sym'] for c in _cands_ml]}"
        for _c in _cands_ml:
            assert abs(_c["rank"] - _c["ml_p"]) < 1e-6, f"expected rank=ml_p when sort_by_alpha24=False, got {_c}"

        # 4) Опциональный режим порога Alpha24 (SM_MIN_ALPHA24 = 0.030): отсекает ALPHALOWUSDT, сортирует по alpha24
        config.SM_MIN_ALPHA24 = 0.030
        _rej_a = {}
        _cands_a = _sm._heavy(list(_df_map_a.items()), _btc_a, btc_tr=0.0, rej=_rej_a, mkt_breadth=0.6, calm_active=False)
        _cands_a.sort(key=lambda c: (not bool(c.get("is_calm", False)), c.get("rank", 0.0), c["score"], c["atr"]), reverse=True)
        assert _rej_a.get("alpha24") == 1, f"expected alpha24 reject=1, got {_rej_a}"
        assert [c["sym"] for c in _cands_a] == ["ALPHATOPUSDT", "ALPHAMIDUSDT"], f"unexpected order: {[c['sym'] for c in _cands_a]}"
        assert abs(_cands_a[0]["rank"] - _cands_a[0]["alpha24"]) < 1e-4 and _cands_a[0]["alpha24"] > _cands_a[1]["alpha24"]
        assert abs(_cands_a[0]["ml_p"] - 0.24) < 1e-6 and abs(_cands_a[1]["ml_p"] - 0.35) < 1e-6
    finally:
        _sml_mod.sm_ml_v7.predict_proba = _orig_ml_pred
        config.SM_ML_V7_ENABLED = _orig_ml_on
        config.SM_MIN_ALPHA24 = _orig_min_a24
        config.SM_SORT_BY_ALPHA24 = _orig_sort_a24
        config.SM_BTC_EMA_MAX_EXT = _orig_btc_ext
    print("  ✓ V19 Anti-Chase BTC, сортировка по Alpha24 и опциональный фильтр/ML-ранкинг подтверждены!")

    # Проверка динамического расширения TREND-15 (|BTC 24h|>=4%, по тренду BTC, без Anti-Chop)
    _saved_tr_pf = (
        portfolio.persist_enabled,
        dict(portfolio.open_positions),
        list(portfolio.trade_history),
        float(portfolio.cash),
        float(portfolio.peak_equity),
    )
    _tr_orig_extra = _sm._extra
    _tr_orig_px = binance_client.fetch_price
    _tr_orig_bg = _sm._is_realistic_paper_bitget
    _tr_orig_on = config.SM_TREND_SLOTS_ENABLED
    _tr_orig_slots = (config.SM_MAX_SLOTS, config.SM_MAX_SAME_SIDE, config.SM_MAX_PER_BAR)
    try:
        config.SM_MAX_SLOTS, config.SM_MAX_SAME_SIDE, config.SM_MAX_PER_BAR = 6, 3, 1
        config.SM_TREND_SLOTS_ENABLED = True
        portfolio.persist_enabled = False
        _sm._extra = _mock_extra
        binance_client.fetch_price = _mock_px
        _sm._is_realistic_paper_bitget = lambda: False

        def _reset_tr(hist=None):
            portfolio.open_positions.clear()
            portfolio.trade_history = list(hist or [])
            portfolio.cash = 100.0
            portfolio.peak_equity = 100.0
            _sm.last_signal_bar.clear()
            _sm.bar_opened.clear()
            _sm.calm_bar_opened.clear()

        def _mk_tr_cand(sym_t: str, side_t: int):
            _sm._oi4_cache[(sym_t, _sm_now)] = None
            return dict(_cand_base, sym=sym_t, side=side_t, alpha24=0.06, ml_p=0.28)

        _tkr_ok = {"funding_rate": 0.0, "spread_pct": 0.0005}
        # 1) Обычный день (BTC +2.5%): 1-й LONG открывается, 2-й LONG на той же свече блокируется (макс 1/бар)
        _reset_tr()
        await _sm._try_open(_mk_tr_cand("TRN1USDT", 1), 0.025, ticker_info=_tkr_ok)
        await _sm._try_open(_mk_tr_cand("TRN2USDT", 1), 0.025, ticker_info=_tkr_ok)
        assert "TRN1USDT" in portfolio.open_positions and "TRN2USDT" not in portfolio.open_positions
        assert "🔥TREND-" not in portfolio.open_positions["TRN1USDT"]["groq_reason"]

        # 2) Контртренд в сильный день (BTC +4.5%, SHORT): 2-й SHORT блокируется (TREND-15 только ПО тренду BTC)
        _reset_tr()
        await _sm._try_open(_mk_tr_cand("TRCT1USDT", -1), 0.045, ticker_info=_tkr_ok)
        await _sm._try_open(_mk_tr_cand("TRCT2USDT", -1), 0.045, ticker_info=_tkr_ok)
        assert "TRCT1USDT" in portfolio.open_positions and "TRCT2USDT" not in portfolio.open_positions

        # 3) Трендовый день ПРИ активном Anti-Chop (2 стопа подряд): 2-й LONG блокируется (Anti-Chop отключает TREND-15)
        _reset_tr(hist=[{"realized_pnl": -2.0}, {"realized_pnl": -2.0}])
        await _sm._try_open(_mk_tr_cand("TRAC1USDT", 1), 0.045, ticker_info=_tkr_ok)
        await _sm._try_open(_mk_tr_cand("TRAC2USDT", 1), 0.045, ticker_info=_tkr_ok)
        assert "TRAC1USDT" in portfolio.open_positions and "TRAC2USDT" not in portfolio.open_positions

        # 4) Сильный трендовый день ПО тренду BTC и БЕЗ Anti-Chop: 2 LONG на одной свече + 7-я поза поверх лимита 6
        _reset_tr()
        await _sm._try_open(_mk_tr_cand("TROK1USDT", 1), 0.045, ticker_info=_tkr_ok)
        await _sm._try_open(_mk_tr_cand("TROK2USDT", 1), 0.045, ticker_info=_tkr_ok)
        assert "TROK1USDT" in portfolio.open_positions and "TROK2USDT" in portfolio.open_positions
        assert "🔥TREND-15" in portfolio.open_positions["TROK1USDT"]["groq_reason"]
        # Забиваем ещё 4 позиции (итого 6): пока они без БУ, V18 блокирует 7-ю; после выхода в БУ 7-я открывается (eff_max_slots=15)
        for _idx in range(4):
            _s_fill = f"TRFILL{_idx}USDT"
            assert portfolio.open_position(_s_fill, "SHORT", 1.0, 2.0, 1.1, 0.7, 0.6, "fill", leverage=10)
        assert len(portfolio.open_positions) == 6
        _sm.bar_opened.clear()
        await _sm._try_open(_mk_tr_cand("TROK7USDT", 1), 0.045, ticker_info=_tkr_ok)
        assert "TROK7USDT" not in portfolio.open_positions, "V18 должен блокировать 7-ю позу, пока открытые позиции без БУ!"
        for _p in portfolio.open_positions.values():
            _p["breakeven_set"] = True
        _sm.bar_opened.clear()
        await _sm._try_open(_mk_tr_cand("TROK7USDT", 1), 0.045, ticker_info=_tkr_ok)
        assert "TROK7USDT" in portfolio.open_positions and len(portfolio.open_positions) == 7
    finally:
        config.SM_MAX_SLOTS, config.SM_MAX_SAME_SIDE, config.SM_MAX_PER_BAR = _tr_orig_slots
        config.SM_TREND_SLOTS_ENABLED = _tr_orig_on
        _sm._extra = _tr_orig_extra
        binance_client.fetch_price = _tr_orig_px
        _sm._is_realistic_paper_bitget = _tr_orig_bg
        (
            portfolio.persist_enabled,
            portfolio.open_positions,
            portfolio.trade_history,
            portfolio.cash,
            portfolio.peak_equity,
        ) = _saved_tr_pf
        _sm.last_signal_bar.clear()
        _sm.bar_opened.clear()
        _sm.calm_bar_opened.clear()
    print("  ✓ Динамическое расширение TREND-15 (|BTC 24h|>=4%, по тренду BTC, выкл в Anti-Chop, 6→15 слотов) подтверждено!")

    # Проверка Stage-3 Profit-Lock (Lock3 @ 3.0R -> +2.2R) для LONG и SHORT
    _saved_l3_pf = (portfolio.persist_enabled, dict(portfolio.open_positions), list(portfolio.trade_history), float(portfolio.cash))
    _orig_book_l3 = binance_client.fetch_all_book_tickers
    _orig_hl_l3 = binance_client.fetch_recent_high_low
    try:
        portfolio.persist_enabled = False
        portfolio.open_positions.clear(); portfolio.trade_history.clear(); portfolio.cash = 100.0
        _ep_l3 = {
            "profile": "SMART_MONEY_TG_1H_DON24", "tp1_r": 4.0, "tp1_share": 1.0, "tp1_lock_r": 0.0,
            "tp2_r": 5.0, "tp2_share": 0.0, "tp2_lock_r": 0.0, "trail_r": 99.0,
            "early_be_r": 1.0, "safe_lock_r": 0.25, "safe_buf_pct": 0.0020,
            "lock2_trigger_r": 2.0, "lock2_lock_r": 1.0,
            "lock3_trigger_r": 3.0, "lock3_lock_r": 2.2,
            "profit_trail_trigger_r": 99.0,
            "ttl_hours": 0, "stag_min": 0,
        }
        assert portfolio.open_position("L3LONGUSDT", "LONG", 10.0, 2.0, 9.0, 14.0, 15.0, "l3", leverage=10, exit_plan=dict(_ep_l3))
        assert portfolio.open_position("L3SHORTUSDT", "SHORT", 10.0, 2.0, 11.0, 6.0, 5.0, "l3", leverage=10, exit_plan=dict(_ep_l3))

        async def _fake_books_l3(max_age=1.5):
            return None
        async def _fake_hl_l3(sym, limit=2, since_ms=None):
            return None
        binance_client.fetch_all_book_tickers = _fake_books_l3
        binance_client.fetch_recent_high_low = _fake_hl_l3
        _em_l3 = ExitManager()
        _em_l3._last_hl_sync = time.time()

        # Шаг 1: касание +3.1R -> SL переходит в +2.2R (LONG: 12.2, SHORT: 7.8)
        binance_client._book_tickers_cache = {"L3LONGUSDT": (13.1, 13.1), "L3SHORTUSDT": (6.9, 6.9)}
        binance_client._book_tickers_cache_time = time.time()
        _orig_sleep_l3 = asyncio.sleep
        async def _stop_after_one(_s):
            _em_l3.is_running = False
        asyncio.sleep = _stop_after_one
        try:
            await _em_l3.run_loop()
            _pl = portfolio.open_positions["L3LONGUSDT"]
            _ps = portfolio.open_positions["L3SHORTUSDT"]
            assert _pl.get("lock3_set") is True and abs(_pl["wick_sl"] - 12.2) < 1e-6 and "Lock3(+2.2R)" in _pl["partial_notes"]
            assert _ps.get("lock3_set") is True and abs(_ps["wick_sl"] - 7.8) < 1e-6 and "Lock3(+2.2R)" in _ps["partial_notes"]
            # Шаг 2: откат до +2.1R -> обе закрываются по Profit-Lock Shield около +2.2R, а не +1.0R
            binance_client._book_tickers_cache = {"L3LONGUSDT": (12.1, 12.1), "L3SHORTUSDT": (7.9, 7.9)}
            binance_client._book_tickers_cache_time = time.time()
            _em_l3._last_hl_sync = time.time()
            await _em_l3.run_loop()
            assert "L3LONGUSDT" not in portfolio.open_positions and "L3SHORTUSDT" not in portfolio.open_positions
            _l3_recs = {t["symbol"]: t for t in portfolio.trade_history}
            assert "Profit-Lock Shield" in _l3_recs["L3LONGUSDT"]["reason"] and "Lock3(+2.2R)" in _l3_recs["L3LONGUSDT"]["reason"]
            assert "Profit-Lock Shield" in _l3_recs["L3SHORTUSDT"]["reason"] and "Lock3(+2.2R)" in _l3_recs["L3SHORTUSDT"]["reason"]
            assert abs(_l3_recs["L3LONGUSDT"]["exit_price"] - 12.2) < 0.08
            assert abs(_l3_recs["L3SHORTUSDT"]["exit_price"] - 7.8) < 0.08
        finally:
            asyncio.sleep = _orig_sleep_l3
    finally:
        binance_client.fetch_all_book_tickers = _orig_book_l3
        binance_client.fetch_recent_high_low = _orig_hl_l3
        portfolio.persist_enabled, portfolio.open_positions, portfolio.trade_history, portfolio.cash = _saved_l3_pf
    print("  ✓ Stage-3 Profit-Lock (Lock3 @ 3.0R -> +2.2R, LONG/SHORT) подтверждён!")

    # Проверка V21 Rocket Trail (@2.5R, шаг 0.8R, TP 6.0R) и α24-Conviction Boost (+25% / -12.5%)
    _saved_v21_pf = (
        portfolio.persist_enabled,
        dict(portfolio.open_positions),
        list(portfolio.trade_history),
        float(portfolio.cash),
        float(portfolio.peak_equity),
    )
    _v21_orig_extra = _sm._extra
    _v21_orig_px = binance_client.fetch_price
    _v21_orig_bg = _sm._is_realistic_paper_bitget
    _v21_orig_book = binance_client.fetch_all_book_tickers
    _v21_orig_hl = binance_client.fetch_recent_high_low
    try:
        portfolio.persist_enabled = False
        portfolio.open_positions.clear(); portfolio.trade_history.clear()
        portfolio.cash = 100.0; portfolio.peak_equity = 100.0
        _sm.last_signal_bar.clear(); _sm.bar_opened.clear(); _sm.calm_bar_opened.clear()
        _sm._extra = _mock_extra
        binance_client.fetch_price = _mock_px
        _sm._is_realistic_paper_bitget = lambda: False

        _tkr_v21 = {"funding_rate": 0.0, "spread_pct": 0.0005}
        for _sym_v, _a24_v in [("A24HIUSDT", 0.10), ("A24MIDUSDT", 0.05), ("A24LOUSDT", 0.01)]:
            _sm._oi4_cache[(_sym_v, _sm_now)] = None
            _sm.bar_opened.clear()
            await _sm._try_open(dict(_cand_base, sym=_sym_v, alpha24=_a24_v, ml_p=0.28), 0.04, ticker_info=_tkr_v21)

        _p_hi = portfolio.open_positions["A24HIUSDT"]
        _p_mid = portfolio.open_positions["A24MIDUSDT"]
        _p_lo = portfolio.open_positions["A24LOUSDT"]
        assert "10.0%" in _p_hi["groq_reason"] and "⚡α24+25%" in _p_hi["groq_reason"], _p_hi["groq_reason"]
        assert "8.0%" in _p_mid["groq_reason"] and "α24" not in _p_mid["groq_reason"].split("(риск")[1], _p_mid["groq_reason"]
        assert "7.0%" in _p_lo["groq_reason"] and "α24-12%" in _p_lo["groq_reason"], _p_lo["groq_reason"]
        assert abs(_p_hi["exit_plan"]["tp1_r"] - 6.0) < 1e-6
        assert abs(_p_hi["exit_plan"]["profit_trail_trigger_r"] - 2.5) < 1e-6
        assert abs(_p_hi["exit_plan"]["profit_trail_dist_r"] - 0.8) < 1e-6

        # Проверка плавающего Rocket Trail (LONG: явный V21 exit_plan, SHORT: legacy позиция без profit_trail_trigger_r)
        portfolio.open_positions.clear(); portfolio.trade_history.clear(); portfolio.cash = 100.0
        _ep_v21 = {
            "profile": "SMART_MONEY_TG_1H_DON24", "tp1_r": 6.0, "tp1_share": 1.0, "tp1_lock_r": 0.0,
            "tp2_r": 7.5, "tp2_share": 0.0, "tp2_lock_r": 0.0, "trail_r": 99.0,
            "early_be_r": 1.0, "safe_lock_r": 0.25, "safe_buf_pct": 0.0020,
            "lock2_trigger_r": 2.0, "lock2_lock_r": 1.0,
            "lock3_trigger_r": 3.0, "lock3_lock_r": 2.2,
            "profit_trail_trigger_r": 2.5, "profit_trail_dist_r": 0.8,
            "ttl_hours": 0, "stag_min": 0,
        }
        _ep_legacy = {k: v for k, v in _ep_v21.items() if k not in ("profit_trail_trigger_r", "profit_trail_dist_r")}
        assert portfolio.open_position("PTLONGUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "v21", leverage=10, exit_plan=dict(_ep_v21))
        assert portfolio.open_position("PTSHORTUSDT", "SHORT", 10.0, 2.0, 11.0, 4.0, 2.5, "v21_leg", leverage=10, exit_plan=dict(_ep_legacy))

        async def _fake_books_v21(max_age=1.5):
            return None
        async def _fake_hl_v21(sym, limit=2, since_ms=None):
            return None
        binance_client.fetch_all_book_tickers = _fake_books_v21
        binance_client.fetch_recent_high_low = _fake_hl_v21
        _em_v21 = ExitManager()
        _orig_sleep_v21 = asyncio.sleep
        async def _stop_after_one_v21(_s):
            _em_v21.is_running = False
        asyncio.sleep = _stop_after_one_v21
        try:
            # Шаг 1: +2.6R -> SL в +1.8R (LONG: 11.8, SHORT: 8.2)
            binance_client._book_tickers_cache = {"PTLONGUSDT": (12.6, 12.6), "PTSHORTUSDT": (7.4, 7.4)}
            binance_client._book_tickers_cache_time = time.time()
            _em_v21._last_hl_sync = time.time()
            await _em_v21.run_loop()
            _pl = portfolio.open_positions["PTLONGUSDT"]
            _ps = portfolio.open_positions["PTSHORTUSDT"]
            assert _pl.get("profit_trail_set") is True and abs(_pl["wick_sl"] - 11.8) < 1e-6 and "Trail(+1.8R)" in _pl["partial_notes"]
            assert _ps.get("profit_trail_set") is True and abs(_ps["wick_sl"] - 8.2) < 1e-6 and "Trail(+1.8R)" in _ps["partial_notes"]

            # Шаг 2: +2.65R (рост < 0.10R) -> анти-спам удерживает SL на 11.8 / 8.2
            binance_client._book_tickers_cache = {"PTLONGUSDT": (12.65, 12.65), "PTSHORTUSDT": (7.35, 7.35)}
            binance_client._book_tickers_cache_time = time.time()
            _em_v21._last_hl_sync = time.time()
            await _em_v21.run_loop()
            assert abs(_pl["wick_sl"] - 11.8) < 1e-6 and abs(_ps["wick_sl"] - 8.2) < 1e-6

            # Шаг 3: +3.92R (как BANKUSDT) -> SL подтягивается в +3.12R (LONG: 13.12, SHORT: 6.88), тег Trail(...) не дублируется
            binance_client._book_tickers_cache = {"PTLONGUSDT": (13.92, 13.92), "PTSHORTUSDT": (6.08, 6.08)}
            binance_client._book_tickers_cache_time = time.time()
            _em_v21._last_hl_sync = time.time()
            await _em_v21.run_loop()
            assert abs(_pl["wick_sl"] - 13.12) < 1e-6 and abs(_ps["wick_sl"] - 6.88) < 1e-6
            assert [n for n in _pl["partial_notes"] if n.startswith("Trail(")] == ["Trail(+3.1R)"]
            assert [n for n in _ps["partial_notes"] if n.startswith("Trail(")] == ["Trail(+3.1R)"]

            # Шаг 4: откат до +3.0R -> обе закрываются по Profit-Lock Shield около +3.12R
            binance_client._book_tickers_cache = {"PTLONGUSDT": (13.0, 13.0), "PTSHORTUSDT": (7.0, 7.0)}
            binance_client._book_tickers_cache_time = time.time()
            _em_v21._last_hl_sync = time.time()
            await _em_v21.run_loop()
            assert "PTLONGUSDT" not in portfolio.open_positions and "PTSHORTUSDT" not in portfolio.open_positions
            _v21_recs = {t["symbol"]: t for t in portfolio.trade_history}
            assert "Profit-Lock Shield" in _v21_recs["PTLONGUSDT"]["reason"] and "Trail(+3.1R)" in _v21_recs["PTLONGUSDT"]["reason"]
            assert "Profit-Lock Shield" in _v21_recs["PTSHORTUSDT"]["reason"] and "Trail(+3.1R)" in _v21_recs["PTSHORTUSDT"]["reason"]
            assert abs(_v21_recs["PTLONGUSDT"]["exit_price"] - 13.12) < 0.08
            assert abs(_v21_recs["PTSHORTUSDT"]["exit_price"] - 6.88) < 0.08
        finally:
            asyncio.sleep = _orig_sleep_v21
    finally:
        _sm._extra = _v21_orig_extra
        binance_client.fetch_price = _v21_orig_px
        _sm._is_realistic_paper_bitget = _v21_orig_bg
        binance_client.fetch_all_book_tickers = _v21_orig_book
        binance_client.fetch_recent_high_low = _v21_orig_hl
        (
            portfolio.persist_enabled,
            portfolio.open_positions,
            portfolio.trade_history,
            portfolio.cash,
            portfolio.peak_equity,
        ) = _saved_v21_pf
        _sm.last_signal_bar.clear(); _sm.bar_opened.clear(); _sm.calm_bar_opened.clear()
    print("  ✓ V21 Rocket Trail (@2.5R шаг 0.8R, TP 6.0R, анти-спам, legacy) + α24-Boost (+25% / -12.5%) подтверждены!")

    # Проверка V22-Turbo (BTC 1H Shock Guard <= 1.2%, DeepBrake 30%/45%, FastFail 1H Close)
    _saved_v22_pf = (
        portfolio.persist_enabled,
        dict(portfolio.open_positions),
        list(portfolio.trade_history),
        float(portfolio.cash),
        float(portfolio.peak_equity),
    )
    _v22_orig_ml = _sml_mod.sm_ml_v7.predict_proba
    _v22_orig_extra = _sm._extra
    _v22_orig_px = binance_client.fetch_price
    _v22_orig_bg = _sm._is_realistic_paper_bitget
    _v22_orig_btc_ext = config.SM_BTC_EMA_MAX_EXT
    try:
        # 1) BTC 1H Shock Guard (|BTC 1H| > 1.2% блокирует Don24)
        config.SM_BTC_EMA_MAX_EXT = 99.0
        _sml_mod.sm_ml_v7.predict_proba = lambda df_, btc_, side_, br_: 0.30
        _df_v22_brk = _mk_brk_df(0.06, 3.0)
        _btc_shock = _mk_brk_df(0.02, 1.5).copy()
        _btc_shock.iloc[-1, _btc_shock.columns.get_loc("close")] = float(_btc_shock["close"].iloc[-2]) * 1.018
        _rej_sh = {}
        _c_sh = _sm._heavy([("SHKUSDT", _df_v22_brk)], _btc_shock, btc_tr=0.0, rej=_rej_sh, mkt_breadth=0.6, calm_active=False)
        assert len(_c_sh) == 0 and _rej_sh.get("btc_1h_shock", 0) >= 1, f"expected btc_1h_shock block, got {_c_sh}, {_rej_sh}"
        _btc_calm1h = _mk_brk_df(0.02, 1.5).copy()
        _btc_calm1h.iloc[-1, _btc_calm1h.columns.get_loc("close")] = float(_btc_calm1h["close"].iloc[-2]) * 1.008
        _rej_ok1h = {}
        _c_ok1h = _sm._heavy([("OK1HUSDT", _df_v22_brk)], _btc_calm1h, btc_tr=0.0, rej=_rej_ok1h, mkt_breadth=0.6, calm_active=False)
        assert len(_c_ok1h) == 1 and _rej_ok1h.get("btc_1h_shock", 0) == 0, f"expected pass <=1.2%, got {_c_ok1h}, {_rej_ok1h}"
        assert "corr_btc" in _c_ok1h[0] and -1.0 <= _c_ok1h[0]["corr_btc"] <= 1.0, f"expected valid corr_btc, got {_c_ok1h[0]}"

        # 2) DeepBrake (DD 35% -> 4.8% без α24-Boost; DD 50% -> 2.4% без α24-Boost)
        portfolio.persist_enabled = False
        _sm._extra = _mock_extra
        binance_client.fetch_price = _mock_px
        _sm._is_realistic_paper_bitget = lambda: False
        _tkr_v22 = {"funding_rate": 0.0, "spread_pct": 0.0005}

        portfolio.open_positions.clear(); portfolio.trade_history.clear()
        portfolio.cash = 65.0; portfolio.peak_equity = 100.0
        _sm.bar_opened.clear(); _sm.last_signal_bar.clear()
        _sm._oi4_cache[("DB35USDT", _sm_now)] = None
        await _sm._try_open(dict(_cand_base, sym="DB35USDT", alpha24=0.10, ml_p=0.28), 0.04, ticker_info=_tkr_v22)
        _r35 = portfolio.open_positions["DB35USDT"]["groq_reason"]
        assert "4.8%" in _r35 and "🪂DeepBrake" in _r35 and "⚡α24+" not in _r35, _r35

        portfolio.open_positions.clear(); portfolio.trade_history.clear()
        portfolio.cash = 50.0; portfolio.peak_equity = 100.0
        _sm.bar_opened.clear(); _sm.last_signal_bar.clear()
        _sm._oi4_cache[("DB50USDT", _sm_now)] = None
        await _sm._try_open(dict(_cand_base, sym="DB50USDT", alpha24=0.10, ml_p=0.28), 0.04, ticker_info=_tkr_v22)
        _r50 = portfolio.open_positions["DB50USDT"]["groq_reason"]
        assert "2.4%" in _r50 and "🪂DeepBrake" in _r50 and "⚡α24+" not in _r50, _r50

        # 3) FastFail 1H Close (review_fast_fail_1h)
        portfolio.open_positions.clear(); portfolio.trade_history.clear(); portfolio.cash = 100.0
        _ep_ff = {"profile": "SMART_MONEY_TG_1H_DON24", "tp1_r": 6.0}
        _now_ff = time.time()
        assert portfolio.open_position("FFLUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "ff", leverage=10, exit_plan=dict(_ep_ff))
        assert portfolio.open_position("FFSUSDT", "SHORT", 10.0, 2.0, 11.0, 4.0, 2.5, "ff", leverage=10, exit_plan=dict(_ep_ff))
        assert portfolio.open_position("FFMFEUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "ff", leverage=10, exit_plan=dict(_ep_ff))
        assert portfolio.open_position("FFOLDUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "ff", leverage=10, exit_plan=dict(_ep_ff))
        assert portfolio.open_position("FFSHDUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "ff", leverage=10, exit_plan=dict(_ep_ff))
        assert portfolio.open_position("FFCLMUSDT", "LONG", 10.0, 2.0, 9.0, 16.0, 17.5, "ff", leverage=10, exit_plan=dict(_ep_ff), live_meta={"is_calm": True})
        portfolio.open_positions["FFLUSDT"].update(opened_at=_now_ff - 1.5 * 3600, highest_price=10.10, lowest_price=9.40)
        portfolio.open_positions["FFSUSDT"].update(opened_at=_now_ff - 2.0 * 3600, highest_price=10.60, lowest_price=9.90)
        portfolio.open_positions["FFMFEUSDT"].update(opened_at=_now_ff - 1.5 * 3600, highest_price=10.35, lowest_price=9.40)
        portfolio.open_positions["FFOLDUSDT"].update(opened_at=_now_ff - 4.0 * 3600, highest_price=10.10, lowest_price=9.40)
        portfolio.open_positions["FFSHDUSDT"].update(opened_at=_now_ff - 1.5 * 3600, highest_price=10.10, lowest_price=9.40, breakeven_set=True)
        portfolio.open_positions["FFCLMUSDT"].update(opened_at=_now_ff - 1.5 * 3600, highest_price=10.10, lowest_price=9.40)
        _dfs_ff = {
            "FFLUSDT": pd.DataFrame({"close": [9.45]}),
            "FFSUSDT": pd.DataFrame({"close": [10.55]}),
            "FFMFEUSDT": pd.DataFrame({"close": [9.45]}),
            "FFOLDUSDT": pd.DataFrame({"close": [9.45]}),
            "FFSHDUSDT": pd.DataFrame({"close": [9.45]}),
            "FFCLMUSDT": pd.DataFrame({"close": [9.45]}),
        }
        _cut_cnt = await _sm.review_fast_fail_1h(_dfs_ff)
        assert _cut_cnt == 2, f"expected 2 FastFail cuts, got {_cut_cnt}"
        assert "FFLUSDT" not in portfolio.open_positions and "FFSUSDT" not in portfolio.open_positions
        assert all(s in portfolio.open_positions for s in ("FFMFEUSDT", "FFOLDUSDT", "FFSHDUSDT", "FFCLMUSDT"))
        _ff_recs = {t["symbol"]: t for t in portfolio.trade_history}
        assert "V22 FastFail 1H" in _ff_recs["FFLUSDT"]["reason"] and "V22 FastFail 1H" in _ff_recs["FFSUSDT"]["reason"]

        # 4) BTC-Corr Guard (corr_btc > 0.65 -> x0.60 риска; <= 0.65 или Calm -> без изменений)
        portfolio.open_positions.clear(); portfolio.trade_history.clear()
        portfolio.cash = 160.0; portfolio.peak_equity = 160.0
        for _csym, _ccorr, _ccalm in [("CORRHIUSDT", 0.85, False), ("CORRLOUSDT", 0.40, False), ("CORRCLMUSDT", 0.90, True)]:
            _sm.bar_opened.clear(); _sm.calm_bar_opened.clear(); _sm.last_signal_bar.clear()
            _sm._oi4_cache[(_csym, _sm_now)] = None
            _c_cor = dict(_cand_base, sym=_csym, corr_btc=_ccorr, is_calm=_ccalm)
            if _ccalm:
                _c_cor["tp1_r"] = 1.5
            await _sm._try_open(_c_cor, 0.04, ticker_info=_tkr_v22)
        _r_chi = portfolio.open_positions["CORRHIUSDT"]["groq_reason"]
        _r_clo = portfolio.open_positions["CORRLOUSDT"]["groq_reason"]
        _r_ccl = portfolio.open_positions["CORRCLMUSDT"]["groq_reason"]
        assert "4.8%" in _r_chi and "🔗BTC-Corr(0.85→x0.60)" in _r_chi, _r_chi
        assert "8.0%" in _r_clo and "BTC-Corr" not in _r_clo, _r_clo
        assert "8.0%" in _r_ccl and "BTC-Corr" not in _r_ccl, _r_ccl
    finally:
        _sml_mod.sm_ml_v7.predict_proba = _v22_orig_ml
        _sm._extra = _v22_orig_extra
        binance_client.fetch_price = _v22_orig_px
        _sm._is_realistic_paper_bitget = _v22_orig_bg
        config.SM_BTC_EMA_MAX_EXT = _v22_orig_btc_ext
        (
            portfolio.persist_enabled,
            portfolio.open_positions,
            portfolio.trade_history,
            portfolio.cash,
            portfolio.peak_equity,
        ) = _saved_v22_pf
        _sm.last_signal_bar.clear(); _sm.bar_opened.clear(); _sm.calm_bar_opened.clear()
    print("  ✓ V22-Turbo (BTC 1H Shock Guard <=1.2%, DeepBrake 30%/45%, FastFail 1H Close) подтверждён!")

    await binance_client.close()
    print("\n" + "=" * 78)
    print("🎉 ВСЕ 8 СИСТЕМ STRUCTURAL ROCKET HUNTER ПРОШЛИ ПРОВЕРКУ НА 100%!")
    print("=" * 78)


if __name__ == "__main__":
    asyncio.run(run_suite())
