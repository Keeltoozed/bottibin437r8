"""
Реалистичный бэктест с НАСТРОЙКАМИ ТВОЕГО БОТА (из config.py / .env):
  - Стартовый баланс: $100 (как в portfolio.json)
  - Плечо: 50x (LEVERAGE=50)
  - Равная маржа: 4.2% депо (FIXED_MARGIN_PCT_15=0.042), риск-потолок 4.2%
  - Режим: FULL_HOLD_MODE=True (100% объема в сделке, Lock1/Lock2 -> Trail)
  - TP1: +1.46R, TP2: +2.21R (TARGET_1_R/TARGET_2_R)
  - ML-модель: crypto_alpha_model.joblib (реальные вероятности, ML_MIN_FILTER_PROB=0.000 -> мягкий ранжир)
  - BTC EMA63 макро-фильтр: включен
  - Анти-спайк 5m: <= 3.50%
  - Рынок: все ликвидные перпеты Binance Futures ($1.5M+ 24h объем), 14 дней, 5m свечи
  - Комиссии: 0.06% вход + 0.06% выход = 0.12% + проскальзывание (как в боте)
  - Zero Lookahead Bias: сигнал по закрытой свече, вход на открытии следующей
Запуск: python3 realistic_backtest_live.py
"""
import time
import datetime
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import warnings
warnings.filterwarnings("ignore")

import config
from realistic_backtest_7d import (
    get_7d_data, precompute_indicators, simulate_strategy,
    simulate_15m_smart_money, get_honest_alt_7d_data
)


def main():
    print("=" * 78)
    print("🔬 РЕАЛИСТИЧНЫЙ БЭКТЕСТ С НАСТРОЙКАМИ ТВОЕГО БОТА (14 дней, $100 старт)")
    print("=" * 78)

    # --- Настройки из твоего config.py / .env ---
    initial_balance = float(config.INITIAL_BALANCE)          # 100.0
    leverage = int(config.LEVERAGE)                          # 50
    risk_pct = float(config.RISK_PER_TRADE_PCT)              # 0.038
    equal_margin_pct = float(config.FIXED_MARGIN_PCT)        # 0.042 (читается из FIXED_MARGIN_PCT_15 в .env)
    cap_risk_pct = float(config.MAX_RISK_PER_TRADE_PCT)      # 0.042
    big_runner_mode = bool(config.FULL_HOLD_MODE)            # True
    tp1_r = float(config.TARGET_1_R)                         # 1.46
    tp1_share = float(config.TP1_PARTIAL_PCT)                # 0.00
    btc_ema63_align = bool(config.ENABLE_BTC_MACRO_ALIGNMENT)  # True
    use_ml_hybrid = bool(config.ENTER_ALL_QUANT_SIGNALS)     # True
    max_spike_5m = float(config.MAX_ENTRY_5M_SPIKE_PCT)      # 3.50
    max_slots = int(config.MAX_CONCURRENT_POSITIONS)         # 15

    print(f"\n⚙️  Параметры бота (из config/.env):")
    print(f"   Стартовый баланс:       ${initial_balance:.2f}")
    print(f"   Плечо:                  {leverage}x")
    print(f"   Риск на сделку (risk):  {risk_pct*100:.2f}% депо")
    print(f"   Равная маржа входа:     {equal_margin_pct*100:.2f}% депо (${initial_balance*equal_margin_pct:.2f})")
    print(f"   Потолок риска (cap):    {cap_risk_pct*100:.2f}% депо")
    print(f"   Режим:                  {'FULL_HOLD 100% (Lock1->Lock2->Trail)' if big_runner_mode else 'Partial-Split'}")
    print(f"   TP1 / TP2:              +{tp1_r:.2f}R / +2.21R | TP1 доля: {tp1_share*100:.0f}%")
    print(f"   BTC EMA63 фильтр:       {'вкл' if btc_ema63_align else 'выкл'}")
    print(f"   ML-модель:              {'вкл (реальные вероятности)' if use_ml_hybrid else 'выкл'}")
    print(f"   Анти-спайк 5m:         <= {max_spike_5m:.2f}%")
    print(f"   Активных слотов:        до {max_slots}")
    print(f"   ML фильтр проигнора:    {config.ML_MIN_FILTER_PROB:.3f} (мягкий ранжир)")
    print(f"   TTL сделки:             {config.TTL_HOURS}ч")

    print(f"\n📥 Загрузка 5m данных Binance Futures за 14 дней (все ликвидные пары рынка)...")
    t0 = time.time()
    data = get_7d_data(prefer_extended_universe=True, days=14, max_pairs=120)
    print(f"   Загружено пар: {len(data)} за {time.time()-t0:.1f} сек")

    print(f"\n🧠 Предрасчет индикаторов + привязка ML-модели (crypto_alpha_model.joblib)...")
    pre = precompute_indicators(data)

    print(f"\n🚀 Запуск симуляции (Anti-Rug Rocket Hunter, твой профиль)...")
    r = simulate_strategy(
        data,
        initial_balance=initial_balance,
        precomputed=pre,
        leverage=leverage,
        risk_pct=risk_pct,
        tp1_r=tp1_r,
        tp1_share=tp1_share,
        legacy_churn_mode=False,
        equal_margin_pct=equal_margin_pct,
        max_spike_5m=max_spike_5m,
        big_runner_mode=big_runner_mode,
        max_slots_override=max_slots,
        btc_ema63_align=btc_ema63_align,
        cap_risk_pct=cap_risk_pct,
        use_ml_hybrid=use_ml_hybrid,
    )

    print("\n" + "=" * 78)
    print("📊 ИТОГОВЫЙ ОТЧЕТ (твои настройки, $100 старт, 14 дней)")
    print("=" * 78)
    for k, v in r.items():
        if k == "daily_breakdown":
            continue
        print(f"   {k}: {v}")

    print(f"\n📅 Дневная разбивка:")
    for row in r["daily_breakdown"]:
        print(f"   {row['Дата']}: {row['Итог дня']} | {row['PnL за день ($)']} ({row['PnL за день (%)']}) | "
              f"сделок: {row['Закрыто сделок']} | эквити: {row['Эквити к концу дня']}")

    # --- Сравнение с реальными сделками из прикрепленного CSV ---
    csv_path = "/Users/taya/Downloads/2026-11-28T20-56_export.csv"
    if os.path.exists(csv_path):
        import pandas as pd
        df = pd.read_csv(csv_path)
        df["closed_at"] = pd.to_datetime(df["closed_at"])
        today = df[df["closed_at"].dt.date == datetime.date(2026, 11, 28)]
        print(f"\n" + "=" * 78)
        print("📎 Сравнение с реальными сделками из 2026-11-28T20-56_export.csv (28 ноя)")
        print("=" * 78)
        print(f"   Всего сделок в CSV: {len(df)} |今天: {len(today)}")
        print(f"   Суммарный realized_pnl (CSV): ${df['realized_pnl'].sum():+.2f}")
        print(f"   Суммарный ROI (CSV): {df['roi_pct'].sum():+.2f}% | средний: {df['roi_pct'].mean():+.2f}%")
        wins = (df["realized_pnl"] > 0).sum()
        losses = (df["realized_pnl"] <= 0).sum()
        print(f"   Побед: {wins} | Убытков: {losses} | WinRate: {100*wins/len(df):.1f}%")
        print(f"   Причины закрытия: {df['reason'].tolist()}")

    # --- Статус сейчас (portfolio.json) ---
    portfolio_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "portfolio.json")
    if os.path.exists(portfolio_path):
        import json
        with open(portfolio_path, encoding="utf-8") as f:
            pf = json.load(f)
        print(f"\n" + "=" * 78)
        print("💰 СТАТУС БОТА СЕЙЧАС (portfolio.json)")
        print("=" * 78)
        print(f"   Cash: ${pf['cash']:.2f} | Старт: ${pf['initial_balance']:.2f} | "
              f"Плечо: {pf['current_leverage']}x | Открытых позиций: {len(pf.get('open_positions', {}))}")
        print(f"   Дневных убытков: {pf.get('daily_losses_count', 0)} | Серийных убытков: {pf.get('consecutive_losses', 0)}")
        print(f"   Пауза: {'ДА' if pf.get('is_paused') else 'НЕТ'} | День: {pf.get('daily_loss_day')}")
        print(f"   Последнее обновление: {datetime.datetime.fromtimestamp(pf.get('last_updated', 0))}")

        net_now = pf["cash"] - pf["initial_balance"]
        print(f"\n   ➤ Чистый результат сейчас: ${net_now:+.2f} ({100*net_now/pf['initial_balance']:+.2f}%)")
        if net_now >= 0:
            print("   ➤ Статус: В НУЛЕ / ПЛЮСЕ (баланс не просел от стартовых $100)")
        else:
            print("   ➤ Статус: В МИНУСЕ (баланс ниже стартовых $100)")

    print("\n" + "=" * 78)


if __name__ == "__main__":
    main()
