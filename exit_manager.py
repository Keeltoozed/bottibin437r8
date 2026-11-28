import asyncio
import time
from typing import Dict, Any
import config
from binance_client import binance_client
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
                await binance_client.fetch_all_book_tickers()
                books_now = getattr(binance_client, "_book_tickers_cache", {}) or {}
                for sym in symbols:
                    ba = books_now.get(sym)
                    if ba and ba[0] > 0 and ba[1] > 0:
                        price_map[sym] = (ba[0] + ba[1]) * 0.5
                    else:
                        p = await binance_client.fetch_price(sym)
                        if p and p > 0:
                            price_map[sym] = p

                # Каждые 20с дополнительно подтягиваем High/Low свечи по активным сделкам, чтобы не пропустить быстрый прокол Lock1/Lock2 между тиками!
                if (now - getattr(self, "_last_hl_sync", 0.0)) >= 20.0:
                    self._last_hl_sync = now
                    for sym in symbols:
                        pos_hl = portfolio.open_positions.get(sym)
                        if not pos_hl:
                            continue
                        hl = await binance_client.fetch_recent_high_low(sym, limit=2)
                        if hl:
                            _, bar_h, bar_l = hl
                            if bar_h > pos_hl.get("highest_price", pos_hl["entry_price"]):
                                pos_hl["highest_price"] = bar_h
                            if bar_l < pos_hl.get("lowest_price", pos_hl["entry_price"]):
                                pos_hl["lowest_price"] = bar_l

                if price_map:
                    portfolio.update_position_prices(price_map)
                    # Честная проверка порога Cross-Margin ликвидации аккаунта (0.5% Maintenance Margin от суммарного номинала):
                    tot_notional = sum(float(p.get("margin_usdt", 0.0)) * float(p.get("leverage", 1)) for p in portfolio.open_positions.values())
                    cur_eq_chk = portfolio.get_portfolio_summary()["equity"]
                    if tot_notional > 0 and cur_eq_chk <= tot_notional * 0.005:
                        print(f"💥 [CROSS LIQUIDATION] Equity (${cur_eq_chk:.2f}) упал ниже поддерживающей маржи (${tot_notional*0.005:.2f})!", flush=True)
                        for l_sym, l_pos in list(portfolio.open_positions.items()):
                            portfolio.close_position(l_sym, l_pos.get("current_price", l_pos["entry_price"]), reason="💥 Cross-Margin Liquidation", partial_pct=1.0)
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
                    side = pos.get("side", "LONG")
                    atr_pct = float(pos.get("atr_pct", 0.006))
                    risk_dist = max(float(pos.get("risk_dist", abs(entry - pos.get("original_sl", wick_sl)))), entry * 0.005)
                    elapsed_sec = now - float(pos.get("opened_at", now))

                    # Индивидуальный динамический профиль выхода конкретно под эту сделку
                    ep = pos.get("exit_plan") or {}
                    tp1_r_val = float(ep.get("tp1_r", getattr(config, "TARGET_1_R", 1.72)))
                    tp1_share = float(ep.get("tp1_share", tp1_part))
                    tp1_lock = float(ep.get("tp1_lock_r", post_tp1_lock_r))
                    tp2_r_val = float(ep.get("tp2_r", 1.65))
                    tp2_share = float(ep.get("tp2_share", 0.0))
                    tp2_lock = float(ep.get("tp2_lock_r", 0.95))
                    trail_r_val = float(ep.get("trail_r", 2.50))
                    eff_early_be_r = min(early_be_r, float(ep.get("early_be_r", 99.0)))
                    fee_plus_dist = max(entry * 0.0026, 0.15 * risk_dist)

                    if should_log:
                        print(
                            f"📊 [RUNNER TRACKER] {sym} ({side} {pos['leverage']}x | {ep.get('profile', 'STD')}): {config.round_price(cur_price)} (Вход: {config.round_price(entry)}) | "
                            f"PnL: {pos['pnl_pct']:+.2f}% (${pos['unrealized_pnl']:+.2f}) | "
                            f"SL: {config.round_price(wick_sl)} | TP1: {config.round_price(tp1)} | TP2: {config.round_price(tp2)}",
                            flush=True
                        )

                    # ==========================================================
                    # ЛОГИКА СОПРОВОЖДЕНИЯ ДЛЯ LONG (ДИНАМИЧЕСКИЙ 3-STAGE ВЫХОД)
                    # ==========================================================
                    if side == "LONG":
                        highest = max(pos.get("highest_price", cur_price), cur_price)
                        mfe_dist = max(0.0, highest - entry)
                        mfe_pct = mfe_dist / max(entry, 1e-9)
                        mfe_r = mfe_dist / risk_dist
                        cur_r = (cur_price - entry) / risk_dist

                        # 0. FIRST-BAR DEAD-WEIGHT EXIT: если за первые 15 мин цена сразу упала >1%
                        #    И ни разу не была в плюсе (MFE<0.1R) — выходим, не ждём полного стопа.
                        #    LISTA #2/-0.37%, #4/-0.66% → НЕ закрываем. LISTA #6/-1.99% → ЗАКРЫВАЕМ.
                        _fb_min   = float(getattr(config, "FIRST_BAR_EXIT_MINUTES", 15)) * 60
                        _fb_thr   = float(getattr(config, "FIRST_BAR_EXIT_ADVERSE_PCT", 1.0)) / 100.0
                        if (not pos.get("tp1_hit") and not pos.get("breakeven_set") and
                                elapsed_sec <= _fb_min and mfe_r < 0.10 and
                                (entry - cur_price) / max(entry, 1e-9) >= _fb_thr):
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⚡ First-Bar Exit (цена -{(entry-cur_price)/entry*100:.1f}% без отскока)",
                                partial_pct=1.0
                            )
                            continue

                        # 1. СТОП-ЛОСС / БЕЗРИСКОВЫЙ ЗАМОК / ШИРОКИЙ BIG-RUNNER ТРЕЙЛ
                        if cur_price <= wick_sl:
                            if pos.get("tp1_hit") and mfe_r >= trail_r_val:
                                reason_label = f"🚀 Big-Runner Rocket Trail ({pos['pnl_pct']:+.1f}%)"
                            elif pos.get("breakeven_set"):
                                reason_label = f"🛡️ Profit-Lock Shield ({pos['pnl_pct']:+.1f}%)"
                            else:
                                reason_label = f"🛑 Structural Stop ({pos['pnl_pct']:+.1f}%)"
                            portfolio.close_position(sym, cur_price, reason=reason_label, partial_pct=1.0)
                            continue

                        if not pos["tp1_hit"] and not pos.get("breakeven_set") and (
                            (early_be_pct < 5.0 and mfe_pct >= early_be_pct) or (eff_early_be_r < 90.0 and mfe_r >= eff_early_be_r)
                        ):
                            be_price = config.round_price(max(entry * (1.0 + early_be_lock), entry + fee_plus_dist))
                            if be_price > pos["wick_sl"]:
                                pos["wick_sl"] = be_price
                                pos["breakeven_set"] = True
                                pos.setdefault("partial_notes", []).append("Shield(БУ+)")
                                portfolio.save()
                                print(f"🛡️ [ML SHIELD] {sym}: MFE {mfe_r:.2f}R ≥ {eff_early_be_r:.2f}R | Стоп перенесен в чистый плюс {pos['wick_sl']}!", flush=True)

                        # Stage 1 (TP1 / Lock1): перенос SL в плюс (учитывает и пик свечи highest в Full-Hold, чтобы не пропустить быстрый сквиз типа ELSA +3.84%!)
                        hit_tp1_l = (cur_price >= tp1) or (tp1_share <= 0.001 and highest >= tp1)
                        if not pos["tp1_hit"] and hit_tp1_l:
                            pos["tp1_hit"] = True
                            pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp1_lock * risk_dist))
                            pos["breakeven_set"] = True
                            if tp1_share > 0.001:
                                part_label = int(round(tp1_share * 100))
                                portfolio.close_position(
                                    sym, cur_price,
                                    reason=f"🎯 TP1 {tp1_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): {part_label}% в кэш",
                                    partial_pct=tp1_share
                                )
                                continue
                            pos.setdefault("partial_notes", []).append("Lock1(БУ+)")
                            portfolio.save()
                            print(f"🛡️ [STEP-LOCK 1] {sym}: пробит {tp1_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL в плюс {pos['wick_sl']}!", flush=True)

                        # Stage 2 (TP2 / Lock2): вторая ступень замка профита (+1.1R..+1.55R) на все 100% (или добор кэша в Partial)
                        hit_tp2_l = (cur_price >= tp2) or (tp2_share <= 0.001 and highest >= tp2)
                        if pos["tp1_hit"] and not pos.get("tp2_hit", False) and hit_tp2_l:
                            pos["tp2_hit"] = True
                            pos["wick_sl"] = config.round_price(max(pos["wick_sl"], entry + tp2_lock * risk_dist))
                            if tp2_share > 0.001:
                                rem_frac = min(0.95, tp2_share / max(1.0 - tp1_share, 0.05))
                                tp2_label = int(round(tp2_share * 100))
                                portfolio.close_position(
                                    sym, cur_price,
                                    reason=f"🚀 TP2 {tp2_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): еще {tp2_label}% в кэш",
                                    partial_pct=rem_frac
                                )
                                continue
                            pos.setdefault("partial_notes", []).append("Lock2(Профит)")
                            portfolio.save()
                            print(f"🔒 [STEP-LOCK 2] {sym}: пробит {tp2_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL поднят до {pos['wick_sl']}!", flush=True)

                        # Stage 3 (Trail): Широкий Big-Runner Ratchet (включается только от +3.1R!)
                        if pos["tp1_hit"]:
                            trail_sl = self._compute_big_runner_trail("LONG", highest, entry, risk_dist, atr_pct, mfe_r, pos["wick_sl"], trail_start_r=trail_r_val)
                            trailing_sl_price = config.round_price(trail_sl)
                            if trailing_sl_price > pos["wick_sl"]:
                                pos["wick_sl"] = trailing_sl_price
                                portfolio.save()

                        if time_stop_sec > 0 and not pos["tp1_hit"] and elapsed_sec >= time_stop_sec:
                            if cur_r < 0.45:
                                portfolio.close_position(
                                    sym, cur_price,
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
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⏱️ Stagnation {stag_bars}b (MFE {mfe_r:.2f}R < {stag_min_mfe_r}R за {int(elapsed_sec//60)}м)",
                                partial_pct=1.0
                            )
                            continue

                        # Жесткий TTL (по умолчанию 24ч): закрывает зависшую без TP1/Shield сделку и освобождает слот для свежей ракеты!
                        if ttl_sec > 0 and not pos["tp1_hit"] and not pos.get("breakeven_set", False) and elapsed_sec >= ttl_sec:
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⏱️ TTL {int(ttl_sec//3600)}ч (высвобождение слота)",
                                partial_pct=1.0
                            )
                            continue

                    # ==========================================================
                    # ЛОГИКА СОПРОВОЖДЕНИЯ ДЛЯ SHORT (ДИНАМИЧЕСКИЙ 3-STAGE ВЫХОД)
                    # ==========================================================
                    else:
                        lowest = min(pos.get("lowest_price", cur_price), cur_price)
                        mfe_dist = max(0.0, entry - lowest)
                        mfe_pct = mfe_dist / max(entry, 1e-9)
                        mfe_r = mfe_dist / risk_dist
                        cur_r = (entry - cur_price) / risk_dist

                        # 0. FIRST-BAR DEAD-WEIGHT EXIT для SHORT: цена сразу выросла >1%, MFE≈0
                        _fb_min_s  = float(getattr(config, "FIRST_BAR_EXIT_MINUTES", 15)) * 60
                        _fb_thr_s  = float(getattr(config, "FIRST_BAR_EXIT_ADVERSE_PCT", 1.0)) / 100.0
                        if (not pos.get("tp1_hit") and not pos.get("breakeven_set") and
                                elapsed_sec <= _fb_min_s and mfe_r < 0.10 and
                                (cur_price - entry) / max(entry, 1e-9) >= _fb_thr_s):
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⚡ First-Bar Exit SHORT (цена +{(cur_price-entry)/entry*100:.1f}% без отскока)",
                                partial_pct=1.0
                            )
                            continue

                        # 1. СТОП-ЛОСС / БЕЗРИСКОВЫЙ ЗАМОК / ШИРОКИЙ BIG-RUNNER ТРЕЙЛ
                        if cur_price >= wick_sl:
                            if pos.get("tp1_hit") and mfe_r >= trail_r_val:
                                reason_label = f"🚀 Big-Runner Dump Trail ({pos['pnl_pct']:+.1f}%)"
                            elif pos.get("breakeven_set"):
                                reason_label = f"🛡️ Profit-Lock Shield ({pos['pnl_pct']:+.1f}%)"
                            else:
                                reason_label = f"🛑 Structural Stop ({pos['pnl_pct']:+.1f}%)"
                            portfolio.close_position(sym, cur_price, reason=reason_label, partial_pct=1.0)
                            continue

                        if not pos["tp1_hit"] and not pos.get("breakeven_set") and (
                            (early_be_pct < 5.0 and mfe_pct >= early_be_pct) or (eff_early_be_r < 90.0 and mfe_r >= eff_early_be_r)
                        ):
                            be_price = config.round_price(min(entry * (1.0 - early_be_lock), entry - fee_plus_dist))
                            if be_price < pos["wick_sl"]:
                                pos["wick_sl"] = be_price
                                pos["breakeven_set"] = True
                                pos.setdefault("partial_notes", []).append("Shield(БУ+)")
                                portfolio.save()
                                print(f"🛡️ [ML SHIELD] {sym}: MFE {mfe_r:.2f}R ≥ {eff_early_be_r:.2f}R | Стоп перенесен в чистый плюс {pos['wick_sl']}!", flush=True)

                        # Stage 1 (TP1 / Lock1): перенос SL в плюс (учитывает и пик шорта lowest в Full-Hold, чтобы не пропустить быстрый пролив!)
                        hit_tp1_s = (cur_price <= tp1) or (tp1_share <= 0.001 and lowest <= tp1)
                        if not pos["tp1_hit"] and hit_tp1_s:
                            pos["tp1_hit"] = True
                            pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp1_lock * risk_dist))
                            pos["breakeven_set"] = True
                            if tp1_share > 0.001:
                                part_label = int(round(tp1_share * 100))
                                portfolio.close_position(
                                    sym, cur_price,
                                    reason=f"🎯 TP1 {tp1_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): {part_label}% в кэш",
                                    partial_pct=tp1_share
                                )
                                continue
                            pos.setdefault("partial_notes", []).append("Lock1(БУ+)")
                            portfolio.save()
                            print(f"🛡️ [STEP-LOCK 1] {sym}: пробит {tp1_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL в плюс {pos['wick_sl']}!", flush=True)

                        # Stage 2 (TP2 / Lock2): вторая ступень замка профита на все 100% (или добор кэша в Partial)
                        hit_tp2_s = (cur_price <= tp2) or (tp2_share <= 0.001 and lowest <= tp2)
                        if pos["tp1_hit"] and not pos.get("tp2_hit", False) and hit_tp2_s:
                            pos["tp2_hit"] = True
                            pos["wick_sl"] = config.round_price(min(pos["wick_sl"], entry - tp2_lock * risk_dist))
                            if tp2_share > 0.001:
                                rem_frac = min(0.95, tp2_share / max(1.0 - tp1_share, 0.05))
                                tp2_label = int(round(tp2_share * 100))
                                portfolio.close_position(
                                    sym, cur_price,
                                    reason=f"🚀 TP2 {tp2_r_val:.2f}R (+{pos['pnl_pct']:.1f}%): еще {tp2_label}% в кэш",
                                    partial_pct=rem_frac
                                )
                                continue
                            pos.setdefault("partial_notes", []).append("Lock2(Профит)")
                            portfolio.save()
                            print(f"🔒 [STEP-LOCK 2] {sym}: пробит {tp2_r_val:.2f}R ({pos['pnl_pct']:+.1f}%) | 100% объема в ракете, SL поднят до {pos['wick_sl']}!", flush=True)

                        # Stage 3 (Trail): Широкий Big-Runner Ratchet для шорт-ранера (от +3.1R!)
                        if pos["tp1_hit"]:
                            trail_sl = self._compute_big_runner_trail("SHORT", lowest, entry, risk_dist, atr_pct, mfe_r, pos["wick_sl"], trail_start_r=trail_r_val)
                            trailing_sl_price = config.round_price(trail_sl)
                            if trailing_sl_price < pos["wick_sl"]:
                                pos["wick_sl"] = trailing_sl_price
                                portfolio.save()

                        if time_stop_sec > 0 and not pos["tp1_hit"] and elapsed_sec >= time_stop_sec:
                            if cur_r < 0.45:
                                portfolio.close_position(
                                    sym, cur_price,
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
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⏱️ Stagnation {stag_bars_s}b SHORT (MFE {mfe_r:.2f}R < {stag_min_mfe_r_s}R за {int(elapsed_sec//60)}м)",
                                partial_pct=1.0
                            )
                            continue

                        if ttl_sec > 0 and not pos["tp1_hit"] and not pos.get("breakeven_set", False) and elapsed_sec >= ttl_sec:
                            portfolio.close_position(
                                sym, cur_price,
                                reason=f"⏱️ TTL {int(ttl_sec//3600)}ч (высвобождение слота)",
                                partial_pct=1.0
                            )
                            continue

                await asyncio.sleep(2.0)
            except Exception as e:
                print(f"⚠️ Ошибка в ExitManager: {e}", flush=True)
                await asyncio.sleep(2.0)

exit_manager = ExitManager()
