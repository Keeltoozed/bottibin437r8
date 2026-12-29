import asyncio
import time
from typing import Dict, Any
import config
from binance_client import binance_client
from live_executor import live_executor
from tracker import portfolio

class ExitManager:
    """
    Асимметричный трендовый менеджер выхода (Rocket Hunter Exit Engine — LONG & SHORT):
      1. Честный структурный стоп до TP1 — никаких ранних поджимов, выбивающих шумом.
      2. TP1 (+1.4R): фиксация 45% позиции (немедленно окупает комиссии и фиксирует чистый кэш на депозит),
         перенос стопа оставшихся 55% в безубыток +0.25% (сделка гарантированно прибыльна!).
      3. TP2 (+2.7R): фиксация еще 30% от начального объема (54.55% от остатка), заморозка +1.2R профита,
         остается 25% чистый Moonbag-ранер для ловли ракет +5%..+15%!
      4. Широкий Chandelier ATR-трейлинг (2.4 * ATR14, минимум 1.15%) активируется от +2.1R,
         позволяя ракете пережить нормальные 5m откаты и собрать все трендовое движение!
      5. Time-Stop (35 минут): если пробой оказался ложным и за 35 минут цена не ушла даже на +0.45R,
         сделка закрывается без ожидания полного стоп-лосса, освобождая капитал.
    """
    def __init__(self):
        self.is_running = False
        self._last_log_time = 0.0
        self._last_shadow_check = 0.0

    @staticmethod
    def _compute_big_runner_trail(side: str, extreme_price: float, entry: float, risk_dist: float, atr_pct: float, mfe_r: float, current_sl: float, trail_start_r: float = 3.1) -> float:
        """Широкий Big-Runner ATR-трейлинг: активируется от trail_start_r (2.5R на 15m SM / 3.1R на 5m), не душит ракеты до +300%..+700%+."""
        if mfe_r >= 6.6:
            band = max(1.60 * atr_pct * extreme_price, 0.80 * risk_dist)
        elif mfe_r >= 4.5:
            band = max(1.85 * atr_pct * extreme_price, 1.00 * risk_dist)
        elif mfe_r >= trail_start_r:
            band = max(2.05 * atr_pct * extreme_price, 1.18 * risk_dist)
        else:
            return current_sl

        if side == "LONG":
            floor_p = entry + 1.15 * risk_dist if mfe_r >= trail_start_r else current_sl
            return max(floor_p, extreme_price - band)
        floor_p = entry - 1.15 * risk_dist if mfe_r >= trail_start_r else current_sl
        return min(floor_p, extreme_price + band)

    async def _check_shadow_outcomes(self):
        """Проверяет свечи и экстремумы (High/Low) для теневого трекера отклонённых сетапов."""
        try:
            shadow_syms = list({t["symbol"] for t in portfolio.shadow_trades[:20] if "symbol" in t})
            if not shadow_syms:
                return
            shadow_data = {}
            for sym in shadow_syms:
                hl = await binance_client.fetch_recent_high_low(sym, limit=60)
                if hl:
                    cur, max_h, min_l = hl
                    shadow_data[sym] = {"current": cur, "high": max_h, "low": min_l}
                else:
                    p = await binance_client.fetch_price(sym)
                    if p and p > 0:
                        shadow_data[sym] = {"current": p, "high": p, "low": p}
            if shadow_data:
                portfolio.update_shadow_outcomes(shadow_data)
        except Exception:
            pass

    async def run_loop(self):
        self.is_running = True
        print(f"🛡️ [ExitManager] 6H MTF Rocket Hunter активен (TP1 {config.TARGET_1_R}R, TP1_PARTIAL {int(config.TP1_PARTIAL_PCT*100)}%, Time-Stop {config.TIME_STOP_MINUTES}м).", flush=True)
        while self.is_running:
            try:
                now = time.time()
                if (now - self._last_shadow_check) >= 45.0 and portfolio.shadow_trades:
                    self._last_shadow_check = now
                    await self._check_shadow_outcomes()

                positions = portfolio.open_positions
                if not positions:
                    await asyncio.sleep(2.0)
                    continue

                symbols = list(positions.keys())
                price_map = {}
                # Мгновенный пакетный опрос всех 15+ позиций за ОДИН запрос (0.15с вместо 5-7с последовательного цикла — не пропускает быстрые импульсы TP1/Lock1!)
                # FIX: свежие цены (кэш 1.5с вместо 30с) + проверка возраста ленты. Если лента устарела - берём цену по символу напрямую.
                await binance_client.fetch_all_book_tickers(max_age=1.5)
                books_now = getattr(binance_client, "_book_tickers_cache", {}) or {}
                feed_age = time.time() - float(getattr(binance_client, "_book_tickers_cache_time", 0.0) or 0.0)
                feed_stale = feed_age > float(getattr(config, "PRICE_FEED_MAX_AGE_SEC", 8.0))
                if feed_stale and (time.time() - getattr(self, "_last_stale_warn", 0.0)) >= 30.0:
                    self._last_stale_warn = time.time()
                    print(f"⚠️ [PRICE FEED STALE] лента цен устарела на {feed_age:.0f}с - беру цены позиций напрямую по символу!", flush=True)
                for sym in symbols:
                    ba = books_now.get(sym)
                    if (not feed_stale) and ba and ba[0] > 0 and ba[1] > 0:
                        price_map[sym] = (ba[0] + ba[1]) * 0.5
                    else:
                        p = await binance_client.fetch_price(sym)
                        if p and p > 0:
                            price_map[sym] = p
                        elif ba and ba[0] > 0 and ba[1] > 0:
                            price_map[sym] = (ba[0] + ba[1]) * 0.5

                # Каждые 20с синхронизируемся с Binance (в Live/Demo режиме) и подтягиваем High/Low свечи по активным сделкам!
                if (now - getattr(self, "_last_hl_sync", 0.0)) >= 20.0:
                    self._last_hl_sync = now
                    if live_executor.is_live_mode():
                        await live_executor.reconcile_positions(portfolio)
                        symbols = list(portfolio.open_positions.keys())
                        if not symbols:
                            await asyncio.sleep(2.0)
                            continue
                    for sym in symbols:
                        pos_hl = portfolio.open_positions.get(sym)
                        if not pos_hl:
                            continue
                        hl = await binance_client.fetch_recent_high_low(sym, limit=2, since_ms=int(float(pos_hl.get("opened_at", 0) or 0) * 1000))
                        if hl:
                            _, bar_h, bar_l = hl
                            portfolio.update_position_extremes(pos_hl, bar_h, bar_l, now_ts=time.time())

                if live_executor.is_live_mode():
                    live_syms = [s for s in symbols if portfolio.open_positions.get(s, {}).get("live_mode")]
                    if live_syms:
                        ex_prices = await live_executor.fetch_prices_map(live_syms)
                        if ex_prices:
                            price_map.update(ex_prices)

                if price_map:
                    portfolio.update_position_prices(price_map)
                    # Честная проверка порога Cross-Margin ликвидации аккаунта (0.5% Maintenance Margin от суммарного номинала):
                    mmr_pct = float(getattr(config, "PAPER_MMR_PCT", 0.005))
                    tot_notional = sum(float(p.get("notional_value") or (float(p.get("margin_usdt", 0.0)) * float(p.get("leverage", 1)))) for p in portfolio.open_positions.values())
                    cur_eq_chk = portfolio.get_portfolio_summary()["equity"]
                    if tot_notional > 0 and cur_eq_chk <= tot_notional * mmr_pct:
                        print(f"💀 [CROSS LIQUIDATION] Equity (${cur_eq_chk:.2f}) упал ниже поддерживающей маржи MMR {mmr_pct*100:.1f}% (${tot_notional*mmr_pct:.2f})!", flush=True)
                        for l_sym, l_pos in list(portfolio.open_positions.items()):
                            await live_executor.close_portfolio_position(
                                portfolio, l_sym, l_pos.get("current_price", l_pos["entry_price"]),
                                reason=f"💀 Cross-Margin Ликвидация (Equity <= MMR {mmr_pct*100:.1f}%)", partial_pct=1.0,
                            )
                        continue

                now = time.time()
                should_log = (now - self._last_log_time) >= 15.0
                if should_log:
                    self._last_log_time = now

                tp1_part = float(getattr(config, "TP1_PARTIAL_PCT", 0.60))
                post_tp1_lock_r = float(getattr(config, "POST_TP1_LOCK_R", 0.35))
                early_be_pct = float(getattr(config, "EARLY_BE_TRIGGER_PCT", 9.99))
                early_be_r = float(getattr(config, "EARLY_BE_TRIGGER_R", 99.0))
                early_be_lock = float(getattr(config, "EARLY_BE_LOCK_PCT", 0.0022))
                time_stop_sec = int(getattr(config, "TIME_STOP_MINUTES", 0)) * 60
                ttl_sec = int(getattr(config, "TTL_HOURS", 24)) * 3600

                for sym in symbols:
                    if sym not in portfolio.open_positions:
                        continue
                    pos = portfolio.open_positions[sym]
                    cur_price = pos.get("current_price", pos["entry_price"])
                    entry = pos["entry_price"]
                    wick_sl = pos["wick_sl"]
                    tp1 = pos["tp1"]
                    tp2 = pos["tp2"]
                    tp3 = pos.get("tp3")
                    side = pos.get("side", "LONG")
                    lev = float(pos.get("leverage", 1) or 1)
                    atr_pct = float(pos.get("atr_pct", 0.006))
                    risk_dist = max(float(pos.get("risk_dist", abs(entry - pos.get("original_sl", wick_sl)))), entry * 0.005)
                    elapsed_sec = now - float(pos.get("opened_at", now))

                    # Индивидуальный динамический профиль выхода конкретно под эту сделку
                    ep = pos.get("exit_plan") or {}
                    is_tg_profile = str(ep.get("profile", "")).startswith("SMART_MONEY_TG")
                    tp1_r_val = float(ep.get("tp1_r", getattr(config, "TARGET_1_R", 1.72)))
                    tp1_share = float(ep.get("tp1_share", tp1_part))
                    tp1_lock = float(ep.get("tp1_lock_r", post_tp1_lock_r))
                    tp2_r_val = float(ep.get("tp2_r", 1.65))
                    tp2_share = float(ep.get("tp2_share", 0.0))
                    tp2_lock = float(ep.get("tp2_lock_r", 0.95))
                    tp3_r_val = float(ep.get("tp3_r", ep.get("trail_r", 2.6)))
                    tp3_share = float(ep.get("tp3_share", 0.0) or 0.0)
                    tp3_lock = float(ep.get("tp3_lock_r", tp2_lock + 0.3))
                    trail_r_val = float(ep.get("trail_r", 2.50))
                    eff_early_be_r = min(early_be_r, float(ep.get("early_be_r", 99.0)))
                    fee_plus_dist = max(entry * 0.0026, 0.15 * risk_dist)
                    if tp3 is None and tp3_share > 0.001:
                        tp3 = config.round_price(entry + tp3_r_val * risk_dist if side == "LONG" else entry - tp3_r_val * risk_dist)

                    if should_log:
                        print(
                            f"📊 [RUNNER TRACKER] {sym} ({side} {pos['leverage']}x | {ep.get('profile', 'STD')}): {config.round_price(cur_price)} (Вход: {config.round_price(entry)}) | "
                            f"PnL: {pos['pnl_pct']:+.2f}% (${pos['unrealized_pnl']:+.2f}) | "
                            f"SL: {config.round_price(wick_sl)} | TP1: {config.round_price(tp1)} | TP2: {config.round_price(tp2)}"
                            + (f" | TP3: {config.round_price(tp3)}" if tp3 is not None else ""),
                            flush=True
                        )

                    # ==========================================================
                    # ЛОГИКА СОПРОВОЖДЕНИЯ ДЛЯ LONG (ДИНАМИЧЕСКИЙ 3-STAGE ВЫХОД)
                    # ==========================================================
                    if side == "LONG":
                        prev_hi = float(pos.get("highest_price", cur_price) or cur_price)
                        highest = max(prev_hi, cur_price)
                        pos["highest_price"] = highest
                        pos.setdefault("mfe_at_ts", float(pos.get("opened_at", now)))
                        if cur_price > prev_hi:
                            pos["mfe_at_ts"] = now
                        mfe_dist = max(0.0, highest - entry)
                        mfe_pct = mfe_dist / max(entry, 1e-9)
                        mfe_r = mfe_dist / risk_dist
                        cur_r = (cur_price - entry) / risk_dist

                        # Динамическая фиксация по ROI: пик профита и отдача от пика.
                        peak_pnl = float(pos.get("peak_pnl_pct", 0.0) or 0.0)
                        peak_pnl = max(peak_pnl, mfe_pct * lev * 100.0 - 0.06)
                        pos["peak_pnl_pct"] = round(peak_pnl, 4)
                        if getattr(config, "DYNAMIC_PROFIT_ENABLED", True) and not is_tg_profile:
                            lock_pct = float(getattr(config, "DYNAMIC_PROFIT_LOCK_PCT", 10.0))
                            p1_pct = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL1_PCT", 22.0))
                            p2_pct = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL2_PCT", 40.0))
                            p1_share = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL1_SHARE", 0.35))
                            p2_share = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL2_SHARE", 0.35))
                            trail_act = float(getattr(config, "DYNAMIC_TRAIL_ACTIVATE_PCT", 15.0))
                            giveback = float(getattr(config, "DYNAMIC_TRAIL_GIVEBACK", 0.35))

                            if (not pos.get("dynamic_shield_done", False)) and peak_pnl >= lock_pct:
                                be_price = config.round_price(entry + max(entry * 0.0012, 0.05 * risk_dist))
                                if be_price > pos["wick_sl"]:
                                    pos["wick_sl"] = be_price
                                    pos["dynamic_shield_done"] = True
                                    pos["breakeven_set"] = True
                                    pos.setdefault("partial_notes", []).append("DynamicShield(БУ+)")
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                    portfolio.save()
                                    print(f"🛡️ [DYNAMIC SHIELD] {sym}: пик {peak_pnl:+.1f}% ≥ {lock_pct:.1f}% | SL в БУ+ {pos['wick_sl']}", flush=True)

                            current_pnl = float(pos.get("pnl_pct", 0.0) or 0.0)
                            if (not pos.get("dynamic_tp1_done", False)) and peak_pnl >= p1_pct and current_pnl >= max(5.0, p1_pct * 0.4) and p1_share > 0.001:
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"💰 Dynamic TP1 ({p1_pct:.0f}% пик): {int(p1_share*100)}% в кэш",
                                    partial_pct=p1_share
                                ):
                                    pos["dynamic_tp1_done"] = True
                                continue

                            if (not pos.get("dynamic_tp2_done", False)) and peak_pnl >= p2_pct and current_pnl >= max(10.0, p2_pct * 0.4) and p2_share > 0.001:
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"💰 Dynamic TP2 ({p2_pct:.0f}% пик): {int(p2_share*100)}% в кэш",
                                    partial_pct=p2_share
                                ):
                                    pos["dynamic_tp2_done"] = True
                                continue

                            if (peak_pnl >= trail_act and pos.get("dynamic_shield_done", False) and
                                    current_pnl >= 0.0 and current_pnl <= peak_pnl * (1.0 - giveback)):
                                await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"🚀 Dynamic Profit Trail (пик {peak_pnl:+.1f}% → {pos['pnl_pct']:+.1f}%)",
                                    partial_pct=1.0
                                )
                                continue

                        # SMART MONEY: быстрый разворот сразу после входа — режем раньше полного стопа.
                        if (is_tg_profile and getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_GUARD", True) and
                                elapsed_sec <= int(getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_EXIT_MINUTES", 10)) * 60 and
                                (entry - cur_price) / risk_dist >= float(getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_EXIT_R", 0.60))):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⚡ Smart-Money Fast Reversal ({(entry-cur_price)/risk_dist:.2f}R против входа)",
                                partial_pct=1.0
                            )
                            continue

                        # 0. FIRST-BAR DEAD-WEIGHT EXIT (отключен при FIRST_BAR_EXIT_MINUTES <= 0):
                        _fb_min   = float(getattr(config, "FIRST_BAR_EXIT_MINUTES", 0)) * 60
                        _fb_thr   = float(getattr(config, "FIRST_BAR_EXIT_ADVERSE_PCT", 1.0)) / 100.0
                        if (_fb_min > 0 and not pos.get("tp1_hit") and not pos.get("breakeven_set") and
                                elapsed_sec <= _fb_min and mfe_r < 0.10 and
                                (entry - cur_price) / max(entry, 1e-9) >= _fb_thr):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⚡ First-Bar Exit (цена -{(entry-cur_price)/entry*100:.1f}% без отскока)",
                                partial_pct=1.0
                            )
                            continue

                        # 1. СТОП-ЛОСС / БЕЗРИСКОВЫЙ ЗАМОК / ШИРОКИЙ BIG-RUNNER ТРЕЙЛ
                        if cur_price <= wick_sl:
                            # FIX: стоп-маркет исполняется у уровня стопа (+проскальзывание), а не по цене, до которой упало за время опроса.
                            _slip = float(getattr(config, "STOP_SLIPPAGE_PCT", 0.005))
                            fill_px = max(cur_price, wick_sl * (1.0 - _slip))
                            fill_pnl = (fill_px - entry) / entry * lev * 100.0
                            _gap = (wick_sl - cur_price) / wick_sl * 100.0
                            _gap_tag = f" | GAP {_gap:.1f}% за стопом" if _gap > 1.0 else ""
                            if _gap > 1.0:
                                print(f"⚠️ [STOP GAP] {sym} LONG: цена {cur_price} ниже стопа {wick_sl} на {_gap:.1f}% - исполнено по {fill_px}", flush=True)
                            if pos.get("tp1_hit") and mfe_r >= trail_r_val:
                                reason_label = f"🚀 Big-Runner Rocket Trail ({fill_pnl:+.1f}%)"
                            elif pos.get("breakeven_set"):
                                reason_label = f"🛡️ Profit-Lock Shield ({fill_pnl:+.1f}%)"
                            else:
                                reason_label = f"🛑 Structural Stop ({fill_pnl:+.1f}%){_gap_tag}"
                            await live_executor.close_portfolio_position(portfolio, sym, fill_px, reason=reason_label, partial_pct=1.0)
                            continue

                        if not pos["tp1_hit"] and not pos.get("breakeven_set") and (
                            (early_be_pct < 5.0 and mfe_pct >= early_be_pct) or (eff_early_be_r < 90.0 and mfe_r >= eff_early_be_r)
                        ):
                            if is_tg_profile:
                                # TG-сейф: переносим SL в реальный плюс, но НЕ выше уже пройденной цены.
                                safe_lock_r = float(ep.get("safe_lock_r", getattr(config, "SMART_MONEY_TG_SAFE_LOCK_R", 0.0)))
                                safe_buf = float(ep.get("safe_buf_pct", getattr(config, "SMART_MONEY_TG_SAFE_BUFFER_PCT", 0.0012)))
                                safe_r_actual = min(safe_lock_r, max(0.0, mfe_r - 0.30))
                                be_price = config.round_price(entry + max(entry * safe_buf, safe_r_actual * risk_dist))
                            else:
                                be_price = config.round_price(max(entry * (1.0 + early_be_lock), entry + fee_plus_dist))
                            if be_price > pos["wick_sl"]:
                                pos["wick_sl"] = be_price
                                pos["breakeven_set"] = True
                                pos.setdefault("partial_notes", []).append("Shield(БУ+)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🛡️ [ML SHIELD] {sym}: MFE {mfe_r:.2f}R ≥ {eff_early_be_r:.2f}R | Стоп перенесен в чистый плюс {pos['wick_sl']}!", flush=True)

                        # Stage-2 Profit-Lock Ratchet (по умолчанию >= 2.0R -> замок стопа на +1.0R!)
                        if is_tg_profile and not pos["tp1_hit"] and not pos.get("lock2_set"):
                            l2_trig = float(ep.get("lock2_trigger_r", getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)))
                            l2_lock = float(ep.get("lock2_lock_r", getattr(config, "SM_LOCK2_LOCK_R", 1.0)))
                            if 0 < l2_trig < 90.0 and mfe_r >= l2_trig:
                                l2_price = config.round_price(entry + l2_lock * risk_dist)
                                if l2_price > pos["wick_sl"]:
                                    pos["wick_sl"] = l2_price
                                pos["breakeven_set"] = True
                                pos["lock2_set"] = True
                                pos.setdefault("partial_notes", []).append(f"Lock2(+{l2_lock:.1f}R)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🔒 [PROFIT LOCK 2R] {sym}: MFE {mfe_r:.2f}R ≥ {l2_trig:.1f}R | Замок SL → +{l2_lock:.1f}R ({pos['wick_sl']})!", flush=True)

                        # Stage-3 Profit-Lock Ratchet (по умолчанию >= 3.0R -> замок стопа на +2.2R!)
                        if is_tg_profile and not pos["tp1_hit"] and not pos.get("lock3_set"):
                            l3_trig = float(ep.get("lock3_trigger_r", getattr(config, "SM_LOCK3_TRIGGER_R", 3.0)))
                            l3_lock = float(ep.get("lock3_lock_r", getattr(config, "SM_LOCK3_LOCK_R", 2.2)))
                            if 0 < l3_trig < 90.0 and mfe_r >= l3_trig:
                                l3_price = config.round_price(entry + l3_lock * risk_dist)
                                if l3_price > pos["wick_sl"]:
                                    pos["wick_sl"] = l3_price
                                pos["breakeven_set"] = True
                                pos["lock2_set"] = True
                                pos["lock3_set"] = True
                                pos.setdefault("partial_notes", []).append(f"Lock3(+{l3_lock:.1f}R)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🔒 [PROFIT LOCK 3R] {sym}: MFE {mfe_r:.2f}R ≥ {l3_trig:.1f}R | Замок SL → +{l3_lock:.1f}R ({pos['wick_sl']})!", flush=True)

                        # V21 Rocket Profit-Trail Ratchet LONG (по умолчанию >= 2.5R -> плавающий SL = MFE - 0.8R)
                        if is_tg_profile and not pos["tp1_hit"]:
                            pt_default_trig = 99.0 if pos.get("is_calm") else float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 2.5))
                            pt_trig = float(ep.get("profit_trail_trigger_r", pt_default_trig))
                            pt_dist = float(ep.get("profit_trail_dist_r", getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8)))
                            if 0 < pt_trig < 90.0 and pt_dist > 0.0 and mfe_r >= pt_trig:
                                _safe_floor_r = float(ep.get("safe_lock_r", getattr(config, "SM_SAFE_LOCK_R", 0.25)))
                                pt_lock_r = max(_safe_floor_r, mfe_r - pt_dist)
                                pt_price = config.round_price(entry + pt_lock_r * risk_dist)
                                improv = pt_price - pos["wick_sl"]
                                if (not pos.get("profit_trail_set") and improv > 0.0) or (pos.get("profit_trail_set") and improv >= 0.10 * risk_dist):
                                    pos["wick_sl"] = pt_price
                                    pos["breakeven_set"] = True
                                    pos["lock2_set"] = True
                                    pos["profit_trail_set"] = True
                                    pos["profit_trail_lock_r"] = round(pt_lock_r, 2)
                                    _notes = pos.setdefault("partial_notes", [])
                                    _pt_note = f"Trail(+{pt_lock_r:.1f}R)"
                                    _notes[:] = [n for n in _notes if not str(n).startswith("Trail(")]
                                    _notes.append(_pt_note)
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                    portfolio.save()
                                    print(f"🚀 [ROCKET TRAIL] {sym}: MFE {mfe_r:.2f}R ≥ {pt_trig:.1f}R | Плавающий SL → +{pt_lock_r:.2f}R ({pos['wick_sl']})!", flush=True)

                        # Stage 1 (TP1 / Lock1): перенос SL в плюс и/или частичный тейк (учитывает пик highest, чтобы не пропустить быстрый сквиз)
                        hit_tp1_l = (cur_price >= tp1) or (highest >= tp1)
                        if not pos["tp1_hit"] and hit_tp1_l:
                            if tp1_share > 0.001:
                                part_label = int(round(tp1_share * 100))
                                _tp1_fill = tp1 if (tp1_share >= 0.999 or is_tg_profile) else cur_price
                                _tp1_roi = ((_tp1_fill - entry) if side == "LONG" else (entry - _tp1_fill)) / max(entry, 1e-9) * lev * 100.0
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, _tp1_fill,
                                    reason=f"🎯 TP1 {tp1_r_val:.2f}R (+{_tp1_roi:.1f}%): {part_label}% в кэш",
                                    partial_pct=tp1_share
                                ):
                                    if sym in portfolio.open_positions:
                                        pos["tp1_hit"] = True
                                        pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp1_lock * risk_dist))
                                        pos["breakeven_set"] = True
                                        if tp1_lock >= float(ep.get("lock2_lock_r", 1.0)) - 1e-6:
                                            pos["lock2_set"] = True
                                        await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                        portfolio.save()
                                continue
                            pos["tp1_hit"] = True
                            pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp1_lock * risk_dist))
                            pos["breakeven_set"] = True
                            pos.setdefault("partial_notes", []).append("Lock1(БУ+)")
                            await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                            portfolio.save()
                            print(f"🛡️ [STEP-LOCK 1] {sym}: пробит {tp1_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL в плюс {pos['wick_sl']}!", flush=True)

                        # Stage 2 (TP2 / Lock2): вторая ступень замка профита (или финальный/частичный добор кэша в Hybrid/Partial)
                        hit_tp2_l = (cur_price >= tp2) or (highest >= tp2)
                        if pos["tp1_hit"] and not pos.get("tp2_hit", False) and hit_tp2_l:
                            pos["tp2_hit"] = True
                            pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp2_lock * risk_dist))
                            if tp2_share > 0.001:
                                rem_frac = 1.0 if (tp1_share + tp2_share >= 0.999) else min(0.95, tp2_share / max(1.0 - tp1_share, 0.05))
                                tp2_label = int(round(tp2_share * 100))
                                _tp2_fill = tp2 if (rem_frac >= 0.999 or is_tg_profile) else cur_price
                                _tp2_roi = (_tp2_fill - entry) / max(entry, 1e-9) * lev * 100.0
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, _tp2_fill,
                                    reason=f"🚀 TP2 {tp2_r_val:.2f}R (+{_tp2_roi:.1f}%): еще {tp2_label}% в кэш",
                                    partial_pct=rem_frac
                                ):
                                    if sym in portfolio.open_positions:
                                        await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                        portfolio.save()
                                continue
                            pos.setdefault("partial_notes", []).append("Lock2(Профит)")
                            await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                            portfolio.save()
                            print(f"🔒 [STEP-LOCK 2] {sym}: пробит {tp2_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL поднят до {pos['wick_sl']}!", flush=True)

                        # Stage 3 (TP3): третья цель по Smart Money (например +2.6R), забираем ещё часть в кэш.
                        if tp3 is not None and tp3_share > 0.001 and pos.get("tp2_hit", False) and not pos.get("tp3_hit", False) and (
                                cur_price >= tp3 or (tp3_share <= 0.001 and highest >= tp3)):
                            pos["tp3_hit"] = True
                            pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp3_lock * risk_dist))
                            rem_frac = min(0.95, tp3_share / max(1.0 - tp1_share - tp2_share, 0.05))
                            tp3_label = int(round(tp3_share * 100))
                            if await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"🎯 TP3 {tp3_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): еще {tp3_label}% в кэш",
                                partial_pct=rem_frac
                            ):
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                            continue

                        # Stage 4 (Trail): Широкий Big-Runner Ratchet после TP3
                        if pos["tp1_hit"]:
                            trail_sl = self._compute_big_runner_trail("LONG", highest, entry, risk_dist, atr_pct, mfe_r, pos["wick_sl"], trail_start_r=trail_r_val)
                            trailing_sl_price = config.round_price(trail_sl)
                            if trailing_sl_price > pos["wick_sl"]:
                                pos["wick_sl"] = trailing_sl_price
                                if abs(trailing_sl_price - float(pos.get("_ex_sl_val") or 0.0)) / max(trailing_sl_price, 1e-9) >= 0.0025:
                                    pos["_ex_sl_val"] = trailing_sl_price
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()

                        if time_stop_sec > 0 and not pos["tp1_hit"] and elapsed_sec >= time_stop_sec:
                            if cur_r < 0.45:
                                await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"⏱️ Time-Stop ({int(elapsed_sec//60)}м без импульса)",
                                    partial_pct=1.0
                                )
                                continue

                        # Stagnation Exit (24 бара = 2ч): если за 2 часа MFE < 0.35R и позиция в минусе —
                        # зависший тухляк режется сразу, не ждем полного стопа (-100%...-200%!)
                        stag_bars = int(getattr(config, "STAGNATION_BARS", 0))
                        stag_min_mfe_r = float(getattr(config, "STAGNATION_MIN_MFE_R", 0.35))
                        stag_sec = stag_bars * 5 * 60  # 24 бара × 5m = 7200 сек
                        if (stag_bars > 0 and
                                not pos.get("tp1_hit") and not pos.get("breakeven_set", False) and
                                elapsed_sec >= stag_sec and mfe_r < stag_min_mfe_r and
                                cur_price < entry):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ Stagnation {stag_bars}b (MFE {mfe_r:.2f}R < {stag_min_mfe_r}R за {int(elapsed_sec//60)}м)",
                                partial_pct=1.0
                            )
                            continue

                        # SM15 stagnation: "болтается на нуле" — за stag_min минут цена не прошла stag_mfe_r*R в нашу сторону и TP1 не взят -> закрываем, освобождаем слот.
                        _stag_min = int(ep.get("stag_min", 0) or 0) if is_tg_profile else 0
                        if (_stag_min > 0 and not pos.get("tp1_hit") and elapsed_sec >= _stag_min * 60
                                and mfe_r < float(ep.get("stag_mfe_r", 0.30))):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ SM-Stagnation ({int(elapsed_sec//60)}м, MFE {mfe_r:.2f}R < {float(ep.get('stag_mfe_r', 0.30)):.2f}R)",
                                partial_pct=1.0
                            )
                            continue

                        # Жесткий TTL (по умолчанию 24ч, или из exit_plan; 0 = TTL отключён для 1H Don48):
                        _ep_ttl = ep.get("ttl_hours", None)
                        pos_ttl_sec = int(getattr(config, "TTL_HOURS", 24) if _ep_ttl is None else _ep_ttl) * 3600
                        if pos_ttl_sec > 0 and (getattr(config, "HARD_TTL", True) or (not pos["tp1_hit"] and not pos.get("breakeven_set", False))) and elapsed_sec >= pos_ttl_sec:
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ TTL {int(pos_ttl_sec//3600)}ч (высвобождение слота)",
                                partial_pct=1.0
                            )
                            continue

                    # ==========================================================
                    # ЛОГИКА СОПРОВОЖДЕНИЯ ДЛЯ SHORT (ДИНАМИЧЕСКИЙ 3-STAGE ВЫХОД)
                    # ==========================================================
                    else:
                        prev_lo = float(pos.get("lowest_price", cur_price) or cur_price)
                        lowest = min(prev_lo, cur_price)
                        pos["lowest_price"] = lowest
                        pos.setdefault("mfe_at_ts", float(pos.get("opened_at", now)))
                        if cur_price < prev_lo:
                            pos["mfe_at_ts"] = now
                        mfe_dist = max(0.0, entry - lowest)
                        mfe_pct = mfe_dist / max(entry, 1e-9)
                        mfe_r = mfe_dist / risk_dist
                        cur_r = (entry - cur_price) / risk_dist

                        peak_pnl = float(pos.get("peak_pnl_pct", 0.0) or 0.0)
                        peak_pnl = max(peak_pnl, mfe_pct * lev * 100.0 - 0.06)
                        pos["peak_pnl_pct"] = round(peak_pnl, 4)
                        if getattr(config, "DYNAMIC_PROFIT_ENABLED", True) and not is_tg_profile:
                            lock_pct = float(getattr(config, "DYNAMIC_PROFIT_LOCK_PCT", 10.0))
                            p1_pct = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL1_PCT", 22.0))
                            p2_pct = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL2_PCT", 40.0))
                            p1_share = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL1_SHARE", 0.35))
                            p2_share = float(getattr(config, "DYNAMIC_PROFIT_PARTIAL2_SHARE", 0.35))
                            trail_act = float(getattr(config, "DYNAMIC_TRAIL_ACTIVATE_PCT", 15.0))
                            giveback = float(getattr(config, "DYNAMIC_TRAIL_GIVEBACK", 0.35))

                            if (not pos.get("dynamic_shield_done", False)) and peak_pnl >= lock_pct:
                                be_price = config.round_price(entry - max(entry * 0.0012, 0.05 * risk_dist))
                                if be_price < pos["wick_sl"]:
                                    pos["wick_sl"] = be_price
                                    pos["dynamic_shield_done"] = True
                                    pos["breakeven_set"] = True
                                    pos.setdefault("partial_notes", []).append("DynamicShield(БУ+)")
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                    portfolio.save()
                                    print(f"🛡️ [DYNAMIC SHIELD] {sym}: пик {peak_pnl:+.1f}% ≥ {lock_pct:.1f}% | SL в БУ+ {pos['wick_sl']}", flush=True)

                            current_pnl = float(pos.get("pnl_pct", 0.0) or 0.0)
                            if (not pos.get("dynamic_tp1_done", False)) and peak_pnl >= p1_pct and current_pnl >= max(5.0, p1_pct * 0.4) and p1_share > 0.001:
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"💰 Dynamic TP1 ({p1_pct:.0f}% пик): {int(p1_share*100)}% в кэш",
                                    partial_pct=p1_share
                                ):
                                    pos["dynamic_tp1_done"] = True
                                continue

                            if (not pos.get("dynamic_tp2_done", False)) and peak_pnl >= p2_pct and current_pnl >= max(10.0, p2_pct * 0.4) and p2_share > 0.001:
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"💰 Dynamic TP2 ({p2_pct:.0f}% пик): {int(p2_share*100)}% в кэш",
                                    partial_pct=p2_share
                                ):
                                    pos["dynamic_tp2_done"] = True
                                continue

                            if (peak_pnl >= trail_act and pos.get("dynamic_shield_done", False) and
                                    current_pnl >= 0.0 and current_pnl <= peak_pnl * (1.0 - giveback)):
                                await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"🚀 Dynamic Profit Trail (пик {peak_pnl:+.1f}% → {pos['pnl_pct']:+.1f}%)",
                                    partial_pct=1.0
                                )
                                continue

                        # SMART MONEY: быстрый разворот сразу после входа — режем раньше полного стопа.
                        if (is_tg_profile and getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_GUARD", True) and
                                elapsed_sec <= int(getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_EXIT_MINUTES", 10)) * 60 and
                                (cur_price - entry) / risk_dist >= float(getattr(config, "SMART_MONEY_TG_FAST_REVERSAL_EXIT_R", 0.60))):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⚡ Smart-Money Fast Reversal ({(cur_price-entry)/risk_dist:.2f}R против входа)",
                                partial_pct=1.0
                            )
                            continue

                        # 0. FIRST-BAR DEAD-WEIGHT EXIT для SHORT (отключен при FIRST_BAR_EXIT_MINUTES <= 0):
                        _fb_min_s  = float(getattr(config, "FIRST_BAR_EXIT_MINUTES", 0)) * 60
                        _fb_thr_s  = float(getattr(config, "FIRST_BAR_EXIT_ADVERSE_PCT", 1.0)) / 100.0
                        if (_fb_min_s > 0 and not pos.get("tp1_hit") and not pos.get("breakeven_set") and
                                elapsed_sec <= _fb_min_s and mfe_r < 0.10 and
                                (cur_price - entry) / max(entry, 1e-9) >= _fb_thr_s):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⚡ First-Bar Exit SHORT (цена +{(cur_price-entry)/entry*100:.1f}% без отскока)",
                                partial_pct=1.0
                            )
                            continue

                        # 1. СТОП-ЛОСС / БЕЗРИСКОВЫЙ ЗАМОК / ШИРОКИЙ BIG-RUNNER ТРЕЙЛ
                        if cur_price >= wick_sl:
                            # FIX: стоп-маркет исполняется у уровня стопа (+проскальзывание), а не по цене, до которой выросло за время опроса.
                            _slip = float(getattr(config, "STOP_SLIPPAGE_PCT", 0.005))
                            fill_px = min(cur_price, wick_sl * (1.0 + _slip))
                            fill_pnl = (entry - fill_px) / entry * lev * 100.0
                            _gap = (cur_price - wick_sl) / wick_sl * 100.0
                            _gap_tag = f" | GAP {_gap:.1f}% за стопом" if _gap > 1.0 else ""
                            if _gap > 1.0:
                                print(f"⚠️ [STOP GAP] {sym} SHORT: цена {cur_price} выше стопа {wick_sl} на {_gap:.1f}% - исполнено по {fill_px}", flush=True)
                            if pos.get("tp1_hit") and mfe_r >= trail_r_val:
                                reason_label = f"🚀 Big-Runner Dump Trail ({fill_pnl:+.1f}%)"
                            elif pos.get("breakeven_set"):
                                reason_label = f"🛡️ Profit-Lock Shield ({fill_pnl:+.1f}%)"
                            else:
                                reason_label = f"🛑 Structural Stop ({fill_pnl:+.1f}%){_gap_tag}"
                            await live_executor.close_portfolio_position(portfolio, sym, fill_px, reason=reason_label, partial_pct=1.0)
                            continue

                        if not pos["tp1_hit"] and not pos.get("breakeven_set") and (
                            (early_be_pct < 5.0 and mfe_pct >= early_be_pct) or (eff_early_be_r < 90.0 and mfe_r >= eff_early_be_r)
                        ):
                            if is_tg_profile:
                                safe_lock_r = float(ep.get("safe_lock_r", getattr(config, "SMART_MONEY_TG_SAFE_LOCK_R", 0.0)))
                                safe_buf = float(ep.get("safe_buf_pct", getattr(config, "SMART_MONEY_TG_SAFE_BUFFER_PCT", 0.0012)))
                                safe_r_actual = min(safe_lock_r, max(0.0, mfe_r - 0.30))
                                be_price = config.round_price(entry - max(entry * safe_buf, safe_r_actual * risk_dist))
                            else:
                                be_price = config.round_price(min(entry * (1.0 - early_be_lock), entry - fee_plus_dist))
                            if be_price < pos["wick_sl"]:
                                pos["wick_sl"] = be_price
                                pos["breakeven_set"] = True
                                pos.setdefault("partial_notes", []).append("Shield(БУ+)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🛡️ [ML SHIELD] {sym}: MFE {mfe_r:.2f}R ≥ {eff_early_be_r:.2f}R | Стоп перенесен в чистый плюс {pos['wick_sl']}!", flush=True)

                        # Stage-2 Profit-Lock Ratchet SHORT (по умолчанию >= 2.0R -> замок стопа на +1.0R!)
                        if is_tg_profile and not pos["tp1_hit"] and not pos.get("lock2_set"):
                            l2_trig = float(ep.get("lock2_trigger_r", getattr(config, "SM_LOCK2_TRIGGER_R", 2.0)))
                            l2_lock = float(ep.get("lock2_lock_r", getattr(config, "SM_LOCK2_LOCK_R", 1.0)))
                            if 0 < l2_trig < 90.0 and mfe_r >= l2_trig:
                                l2_price = config.round_price(entry - l2_lock * risk_dist)
                                if l2_price < pos["wick_sl"]:
                                    pos["wick_sl"] = l2_price
                                pos["breakeven_set"] = True
                                pos["lock2_set"] = True
                                pos.setdefault("partial_notes", []).append(f"Lock2(+{l2_lock:.1f}R)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🔒 [PROFIT LOCK 2R] {sym}: MFE {mfe_r:.2f}R ≥ {l2_trig:.1f}R | Замок SL → +{l2_lock:.1f}R ({pos['wick_sl']})!", flush=True)

                        # Stage-3 Profit-Lock Ratchet SHORT (по умолчанию >= 3.0R -> замок стопа на +2.2R!)
                        if is_tg_profile and not pos["tp1_hit"] and not pos.get("lock3_set"):
                            l3_trig = float(ep.get("lock3_trigger_r", getattr(config, "SM_LOCK3_TRIGGER_R", 3.0)))
                            l3_lock = float(ep.get("lock3_lock_r", getattr(config, "SM_LOCK3_LOCK_R", 2.2)))
                            if 0 < l3_trig < 90.0 and mfe_r >= l3_trig:
                                l3_price = config.round_price(entry - l3_lock * risk_dist)
                                if l3_price < pos["wick_sl"]:
                                    pos["wick_sl"] = l3_price
                                pos["breakeven_set"] = True
                                pos["lock2_set"] = True
                                pos["lock3_set"] = True
                                pos.setdefault("partial_notes", []).append(f"Lock3(+{l3_lock:.1f}R)")
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                                print(f"🔒 [PROFIT LOCK 3R] {sym}: MFE {mfe_r:.2f}R ≥ {l3_trig:.1f}R | Замок SL → +{l3_lock:.1f}R ({pos['wick_sl']})!", flush=True)

                        # V21 Rocket Profit-Trail Ratchet SHORT (по умолчанию >= 2.5R -> плавающий SL = MFE - 0.8R)
                        if is_tg_profile and not pos["tp1_hit"]:
                            pt_default_trig = 99.0 if pos.get("is_calm") else float(getattr(config, "SM_PROFIT_TRAIL_TRIGGER_R", 2.5))
                            pt_trig = float(ep.get("profit_trail_trigger_r", pt_default_trig))
                            pt_dist = float(ep.get("profit_trail_dist_r", getattr(config, "SM_PROFIT_TRAIL_DIST_R", 0.8)))
                            if 0 < pt_trig < 90.0 and pt_dist > 0.0 and mfe_r >= pt_trig:
                                _safe_floor_r = float(ep.get("safe_lock_r", getattr(config, "SM_SAFE_LOCK_R", 0.25)))
                                pt_lock_r = max(_safe_floor_r, mfe_r - pt_dist)
                                pt_price = config.round_price(entry - pt_lock_r * risk_dist)
                                improv = pos["wick_sl"] - pt_price
                                if (not pos.get("profit_trail_set") and improv > 0.0) or (pos.get("profit_trail_set") and improv >= 0.10 * risk_dist):
                                    pos["wick_sl"] = pt_price
                                    pos["breakeven_set"] = True
                                    pos["lock2_set"] = True
                                    pos["profit_trail_set"] = True
                                    pos["profit_trail_lock_r"] = round(pt_lock_r, 2)
                                    _notes = pos.setdefault("partial_notes", [])
                                    _pt_note = f"Trail(+{pt_lock_r:.1f}R)"
                                    _notes[:] = [n for n in _notes if not str(n).startswith("Trail(")]
                                    _notes.append(_pt_note)
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                    portfolio.save()
                                    print(f"🚀 [ROCKET TRAIL] {sym}: MFE {mfe_r:.2f}R ≥ {pt_trig:.1f}R | Плавающий SL → +{pt_lock_r:.2f}R ({pos['wick_sl']})!", flush=True)

                        # Stage 1 (TP1 / Lock1): перенос SL в плюс и/или частичный тейк (учитывает пик шорта lowest, чтобы не пропустить быстрый пролив)
                        hit_tp1_s = (cur_price <= tp1) or (lowest <= tp1)
                        if not pos["tp1_hit"] and hit_tp1_s:
                            if tp1_share > 0.001:
                                part_label = int(round(tp1_share * 100))
                                _tp1_fill = tp1 if (tp1_share >= 0.999 or is_tg_profile) else cur_price
                                _tp1_roi = ((_tp1_fill - entry) if side == "LONG" else (entry - _tp1_fill)) / max(entry, 1e-9) * lev * 100.0
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, _tp1_fill,
                                    reason=f"🎯 TP1 {tp1_r_val:.2f}R (+{_tp1_roi:.1f}%): {part_label}% в кэш",
                                    partial_pct=tp1_share
                                ):
                                    if sym in portfolio.open_positions:
                                        pos["tp1_hit"] = True
                                        pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp1_lock * risk_dist))
                                        pos["breakeven_set"] = True
                                        if tp1_lock >= float(ep.get("lock2_lock_r", 1.0)) - 1e-6:
                                            pos["lock2_set"] = True
                                        await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                        portfolio.save()
                                continue
                            pos["tp1_hit"] = True
                            pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp1_lock * risk_dist))
                            pos["breakeven_set"] = True
                            pos.setdefault("partial_notes", []).append("Lock1(БУ+)")
                            await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                            portfolio.save()
                            print(f"🛡️ [STEP-LOCK 1] {sym}: пробит {tp1_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL в плюс {pos['wick_sl']}!", flush=True)

                        # Stage 2 (TP2 / Lock2): вторая ступень замка профита (или финальный/частичный добор кэша в Hybrid/Partial)
                        hit_tp2_s = (cur_price <= tp2) or (lowest <= tp2)
                        if pos["tp1_hit"] and not pos.get("tp2_hit", False) and hit_tp2_s:
                            pos["tp2_hit"] = True
                            pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp2_lock * risk_dist))
                            if tp2_share > 0.001:
                                rem_frac = 1.0 if (tp1_share + tp2_share >= 0.999) else min(0.95, tp2_share / max(1.0 - tp1_share, 0.05))
                                tp2_label = int(round(tp2_share * 100))
                                _tp2_fill = tp2 if (rem_frac >= 0.999 or is_tg_profile) else cur_price
                                _tp2_roi = (entry - _tp2_fill) / max(entry, 1e-9) * lev * 100.0
                                if await live_executor.close_portfolio_position(
                                    portfolio, sym, _tp2_fill,
                                    reason=f"🚀 TP2 {tp2_r_val:.2f}R (+{_tp2_roi:.1f}%): еще {tp2_label}% в кэш",
                                    partial_pct=rem_frac
                                ):
                                    if sym in portfolio.open_positions:
                                        await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                        portfolio.save()
                                continue
                            pos.setdefault("partial_notes", []).append("Lock2(Профит)")
                            await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                            portfolio.save()
                            print(f"🔒 [STEP-LOCK 2] {sym}: пробит {tp2_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL поднят до {pos['wick_sl']}!", flush=True)

                        # Stage 3 (TP3): третья цель по Smart Money, забираем ещё часть в кэш.
                        if tp3 is not None and tp3_share > 0.001 and pos.get("tp2_hit", False) and not pos.get("tp3_hit", False) and (
                                cur_price <= tp3 or (tp3_share <= 0.001 and lowest <= tp3)):
                            pos["tp3_hit"] = True
                            pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp3_lock * risk_dist))
                            rem_frac = min(0.95, tp3_share / max(1.0 - tp1_share - tp2_share, 0.05))
                            tp3_label = int(round(tp3_share * 100))
                            if await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"🎯 TP3 {tp3_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): еще {tp3_label}% в кэш",
                                partial_pct=rem_frac
                            ):
                                await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()
                            continue

                        # Stage 4 (Trail): Широкий Big-Runner Ratchet после TP3
                        if pos["tp1_hit"]:
                            trail_sl = self._compute_big_runner_trail("SHORT", lowest, entry, risk_dist, atr_pct, mfe_r, pos["wick_sl"], trail_start_r=trail_r_val)
                            trailing_sl_price = config.round_price(trail_sl)
                            if trailing_sl_price < pos["wick_sl"]:
                                pos["wick_sl"] = trailing_sl_price
                                if abs(trailing_sl_price - float(pos.get("_ex_sl_val") or 0.0)) / max(trailing_sl_price, 1e-9) >= 0.0025:
                                    pos["_ex_sl_val"] = trailing_sl_price
                                    await live_executor.sync_sl_if_live(pos, sym, new_sl=pos["wick_sl"])
                                portfolio.save()

                        if time_stop_sec > 0 and not pos["tp1_hit"] and elapsed_sec >= time_stop_sec:
                            if cur_r < 0.45:
                                await live_executor.close_portfolio_position(
                                    portfolio, sym, cur_price,
                                    reason=f"⏱️ Time-Stop ({int(elapsed_sec//60)}м без импульса)",
                                    partial_pct=1.0
                                )
                                continue

                        # Stagnation Exit (24 бара = 2ч) для SHORT: тухляк в плюс не пошел, режем
                        stag_bars_s = int(getattr(config, "STAGNATION_BARS", 0))
                        stag_min_mfe_r_s = float(getattr(config, "STAGNATION_MIN_MFE_R", 0.35))
                        stag_sec_s = stag_bars_s * 5 * 60
                        if (stag_bars_s > 0 and
                                not pos.get("tp1_hit") and not pos.get("breakeven_set", False) and
                                elapsed_sec >= stag_sec_s and mfe_r < stag_min_mfe_r_s and
                                cur_price > entry):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ Stagnation {stag_bars_s}b SHORT (MFE {mfe_r:.2f}R < {stag_min_mfe_r_s}R за {int(elapsed_sec//60)}м)",
                                partial_pct=1.0
                            )
                            continue

                        # SM15 stagnation: "болтается на нуле" — за stag_min минут цена не прошла stag_mfe_r*R в нашу сторону и TP1 не взят -> закрываем, освобождаем слот.
                        _stag_min = int(ep.get("stag_min", 0) or 0) if is_tg_profile else 0
                        if (_stag_min > 0 and not pos.get("tp1_hit") and elapsed_sec >= _stag_min * 60
                                and mfe_r < float(ep.get("stag_mfe_r", 0.30))):
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ SM-Stagnation ({int(elapsed_sec//60)}м, MFE {mfe_r:.2f}R < {float(ep.get('stag_mfe_r', 0.30)):.2f}R)",
                                partial_pct=1.0
                            )
                            continue

                        _ep_ttl_s = ep.get("ttl_hours", None)
                        pos_ttl_sec_s = int(getattr(config, "TTL_HOURS", 24) if _ep_ttl_s is None else _ep_ttl_s) * 3600
                        if pos_ttl_sec_s > 0 and (getattr(config, "HARD_TTL", True) or (not pos["tp1_hit"] and not pos.get("breakeven_set", False))) and elapsed_sec >= pos_ttl_sec_s:
                            await live_executor.close_portfolio_position(
                                portfolio, sym, cur_price,
                                reason=f"⏱️ TTL {int(pos_ttl_sec_s//3600)}ч (высвобождение слота)",
                                partial_pct=1.0
                            )
                            continue

                await asyncio.sleep(2.0)
            except Exception as e:
                print(f"⚠️ Ошибка в ExitManager: {e}", flush=True)
                await asyncio.sleep(2.0)

exit_manager = ExitManager()
