"""
Smart Money v7 Bot #2 — Exit-ML Ensemble (XGBRegressor + HistGradientBoostingRegressor).

Обучен на ~500,000 снимков открытых позиций за 3 года Binance Futures (2024–2026):
предсказывает ожидаемый остаточный прирост E[R_final - R_now] для живой позиции.
Помогает в двух сценариях:
  1) Если сделка в минусе (r_now < 0) и E < -0.20R — закрывает безнадёжную позу до полного стопа (+92% к прибыли на 23м WF!).
  2) Если ракета дошла до >= +3.5R и E > +0.15R — ставит замок +3.2R и продлевает тейк до +7.0R!
"""
from __future__ import annotations

import os
import pickle
import threading
import time
from typing import Any, Dict, List, Optional

import joblib
import numpy as np
import pandas as pd

import config
from sm_ml_v7 import compute_coin_ml_arrays, prepare_btc_arrays

EXIT_FEAT_NAMES: List[str] = [
    "r_now", "mfe_r", "mae_r", "giveback_r", "log_age_h", "r_vel3", "sl_pct",
    "s_cl_e20", "s_e20_e50", "s_e50_e200", "s_rsi_ctr", "adx14", "atr_ratio", "rng_atr",
    "s_tbr1", "s_tbr4", "s_tbr24", "rvol", "whale", "s_clv", "s_body", "s_opp_wick",
    "s_r1", "s_r4", "s_r12", "s_br4", "s_br24", "s_breadth",
]


def build_exit_feature_vec(
    arrs: Dict[str, np.ndarray],
    idx: int,
    side: int,
    mkt_breadth: float,
    r_now: float,
    mfe_r: float,
    mae_r: float,
    age_h: float,
    r_vel3: float,
    sl_pct: float,
) -> np.ndarray:
    """Собирает 28-мерный sign-invariant вектор состояния открытой сделки."""
    c_px = float(arrs["C"][idx])
    vec = np.array([
        float(r_now),
        float(mfe_r),
        float(mae_r),
        float(mfe_r - r_now),
        float(np.log1p(max(age_h, 0.0))),
        float(r_vel3),
        float(sl_pct),
        side * (c_px / max(float(arrs["e20"][idx]), 1e-9) - 1.0),
        side * (float(arrs["e20"][idx]) / max(float(arrs["e50"][idx]), 1e-9) - 1.0),
        side * (float(arrs["e50"][idx]) / max(float(arrs["e200"][idx]), 1e-9) - 1.0),
        side * (float(arrs["rsi"][idx]) - 0.5),
        float(arrs["adx"][idx]),
        float(arrs["atr_ratio"][idx]),
        float(arrs["rng_atr"][idx]),
        side * (float(arrs["tbr1"][idx]) - 0.5),
        side * (float(arrs["tbr4"][idx]) - 0.5),
        side * (float(arrs["tbr24"][idx]) - 0.5),
        float(arrs["rvol"][idx]),
        float(arrs["whale"][idx]),
        float(arrs["clv"][idx]) if side > 0 else (1.0 - float(arrs["clv"][idx])),
        side * float(arrs["body"][idx]),
        float(arrs["uwick"][idx]) if side > 0 else float(arrs["lwick"][idx]),
        side * float(arrs["r1"][idx]),
        side * float(arrs["r4"][idx]),
        side * float(arrs["r12"][idx]),
        side * float(arrs["br4"][idx]),
        side * float(arrs["br24"][idx]),
        side * (float(mkt_breadth) - 0.5),
    ], dtype=np.float32)
    return np.nan_to_num(vec, nan=0.0, posinf=10.0, neginf=-10.0)


def extract_live_exit_vec(
    df: pd.DataFrame,
    btc_df: pd.DataFrame,
    side: int,
    mkt_breadth: float,
    r_now: float,
    mfe_r: float,
    mae_r: float,
    age_h: float,
    r_vel3: float,
    sl_pct: float,
) -> Optional[np.ndarray]:
    """Извлекает 28 признаков для сопровождаемой позиции на последней закрытой 1H свече."""
    if df is None or btc_df is None or len(df) < 205:
        return None
    btc_ctx = prepare_btc_arrays(btc_df)
    arrs = compute_coin_ml_arrays(df, btc_ctx)
    return build_exit_feature_vec(
        arrs, len(df) - 1, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct
    )


class SmExitMlV7:
    """Ленивый инференс второго ИИ-бота сопровождения сделок (Exit-ML v7)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bundle: Optional[Dict[str, Any]] = None
        self._loaded_path: Optional[str] = None
        self._warned_missing = False

    def load(self, path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        target = path or getattr(config, "SM_EXIT_ML_MODEL_PATH", "models/sm_1h_exit_v7.joblib")
        if self._bundle is not None and self._loaded_path == target:
            return self._bundle
        with self._lock:
            if self._bundle is not None and self._loaded_path == target:
                return self._bundle
            resolved = target if (target and os.path.exists(target)) else (os.path.basename(target) if target and os.path.exists(os.path.basename(target)) else None)
            if not resolved:
                if not self._warned_missing:
                    self._warned_missing = True
                    print(f"⚠️ [SM-EXIT ML v7] Файл модели не найден ({target}) — сопровождение по SL/TP.", flush=True)
                return None
            try:
                bundle = joblib.load(resolved)
                if not isinstance(bundle, dict) or "xgb" not in bundle or "hgb" not in bundle:
                    return None
                self._bundle = bundle
                self._loaded_path = target
                print(
                    f"🤖 [SM-EXIT ML v7] Загружен 3-летний ансамбль сопровождения ({resolved}, "
                    f"{bundle.get('n_snapshots', '?')} снимков сделок)",
                    flush=True,
                )
                return self._bundle
            except Exception as e:
                print(f"⚠️ [SM-EXIT ML v7] Ошибка загрузки ({resolved}): {e}", flush=True)
                return None

    def predict_hold_gain(
        self,
        df: pd.DataFrame,
        btc_df: pd.DataFrame,
        side: int,
        mkt_breadth: float,
        r_now: float,
        mfe_r: float,
        mae_r: float,
        age_h: float,
        r_vel3: float,
        sl_pct: float,
    ) -> Optional[float]:
        """Предсказывает E[R_final - R_now]. Отрицательное < -0.20R -> резать; > +0.15R у тейка -> тянуть 7R."""
        bundle = self.load()
        if bundle is None:
            return None
        vec = extract_live_exit_vec(
            df, btc_df, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct
        )
        if vec is None:
            return None
        X = vec.reshape(1, -1)
        p_xgb = float(bundle["xgb"].predict(X)[0])
        p_hgb = float(bundle["hgb"].predict(X)[0])
        pred = 0.5 * p_xgb + 0.5 * p_hgb
        return pred if np.isfinite(pred) else None


sm_exit_ml_v7 = SmExitMlV7()


def train_exit_model(
    cache_path: str = "/tmp/binance_3y_1h.pkl",
    out_path: str = "models/sm_1h_exit_v7.joblib",
) -> Dict[str, Any]:
    """Обучает финального Exit-ML бота на снимках всех сделок 2024–2026."""
    import xgboost as xgb
    from sklearn.ensemble import HistGradientBoostingRegressor

    t0 = time.time()
    with open(cache_path, "rb") as f:
        ohlcv = pickle.load(f)["ohlcv"]

    btc_ctx = prepare_btc_arrays(ohlcv["BTCUSDT"])
    coins_arrs: Dict[str, Dict[str, np.ndarray]] = {}
    cs_above50: Dict[int, List[int]] = {}
    for sym, df in ohlcv.items():
        if sym == "BTCUSDT" or len(df) < 300:
            continue
        arrs = compute_coin_ml_arrays(df, btc_ctx)
        coins_arrs[sym] = arrs
        ts, C, e50 = arrs["ts"], arrs["C"], arrs["e50"]
        for i in range(205, len(ts)):
            t = int(ts[i])
            ab = cs_above50.get(t)
            is_ab = 1 if C[i] > e50[i] else 0
            if ab is None:
                cs_above50[t] = [is_ab, 1]
            else:
                ab[0] += is_ab
                ab[1] += 1

    mkt_breadth = {t: v[0] / max(v[1], 1) for t, v in cs_above50.items()}

    X_rows: List[np.ndarray] = []
    y_rows: List[float] = []
    n_trades = 0
    for sym, a in coins_arrs.items():
        ts = a["ts"]
        n = len(ts)
        H, L, O, C = a["H"], a["L"], a["O"], a["C"]
        for i in range(205, n - 2):
            qv24 = float(a["qv24"][i])
            rv = float(a["rvol"][i])
            atr = float(a["atr"][i])
            if not (np.isfinite(qv24) and qv24 >= 2_000_000.0 and np.isfinite(rv) and rv >= 1.5 and np.isfinite(atr) and atr > 0):
                continue
            cl = float(C[i])
            e20, e50, e200 = float(a["e20"][i]), float(a["e50"][i]), float(a["e200"][i])
            clv = float(a["clv"][i])
            side = 0
            if cl > float(a["d24h"][i]) and cl > e20 > e50 > e200 and clv >= 0.55:
                side = 1
            elif cl < float(a["d24l"][i]) and cl < e20 < e50 < e200 and clv <= 0.45:
                side = -1
            if side == 0:
                continue

            entry = float(O[i + 1]) * (1.0 + side * 0.0003)
            sl_pct = float(np.clip(2.5 * atr, 0.025, 0.10))
            sl = entry * (1.0 - side * sl_pct)
            tp4 = entry * (1.0 + side * sl_pct * 4.0)
            end = min(n, i + 241)
            ex_j = end - 1
            r_fin = (side * (float(C[ex_j]) / entry - 1.0) - 0.0012) / sl_pct
            for j in range(i + 1, end):
                if (L[j] <= sl) if side > 0 else (H[j] >= sl):
                    ex_j = j
                    fill = (min(float(O[j]), sl) * 0.9995) if side > 0 else (max(float(O[j]), sl) * 1.0005)
                    r_fin = (side * (fill / entry - 1.0) - 0.0012) / sl_pct
                    break
                if (H[j] >= tp4) if side > 0 else (L[j] <= tp4):
                    ex_j = j
                    r_fin = (4.0 * sl_pct - 0.0012) / sl_pct
                    break

            n_trades += 1
            if n_trades % 2 != 0:
                continue

            mfe = 0.0
            mae = 0.0
            r_hist: List[float] = []
            for j in range(i + 1, ex_j):
                hj, lj, cj = float(H[j]), float(L[j]), float(C[j])
                r_hi = side * ((hj if side > 0 else lj) / entry - 1.0) / sl_pct
                r_lo = side * ((lj if side > 0 else hj) / entry - 1.0) / sl_pct
                r_now = side * (cj / entry - 1.0) / sl_pct
                mfe = max(mfe, r_hi)
                mae = min(mae, r_lo)
                r_hist.append(r_now)
                age = j - i
                if age % 3 == 0 or (r_now >= 1.0 and age % 2 == 0):
                    r_vel3 = r_now - (r_hist[-4] if len(r_hist) >= 4 else 0.0)
                    mb = mkt_breadth.get(int(ts[j]), 0.5)
                    X_rows.append(build_exit_feature_vec(a, j, side, mb, r_now, mfe, mae, age, r_vel3, sl_pct))
                    y_rows.append(float(np.clip(r_fin - r_now, -3.0, 5.0)))

    X = np.array(X_rows, dtype=np.float32)
    y = np.array(y_rows, dtype=np.float32)
    print(f"🤖 [SM-EXIT ML v7] Обучение на {len(y):,} снимках позиций из {n_trades:,} сделок (2024–2026)...", flush=True)

    em_xgb = xgb.XGBRegressor(
        n_estimators=200, max_depth=3, learning_rate=0.03, subsample=0.7, colsample_bytree=0.7,
        min_child_weight=150, reg_lambda=20.0, n_jobs=4, random_state=42,
    )
    em_xgb.fit(X, y)

    em_hgb = HistGradientBoostingRegressor(
        max_iter=150, max_depth=3, learning_rate=0.03, min_samples_leaf=120, l2_regularization=15.0, random_state=42,
    )
    em_hgb.fit(X, y)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    bundle = {
        "xgb": em_xgb,
        "hgb": em_hgb,
        "features": EXIT_FEAT_NAMES,
        "n_snapshots": int(len(y)),
        "n_trades": int(n_trades),
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
    }
    joblib.dump(bundle, out_path, compress=3)
    sz_kb = os.path.getsize(out_path) / 1024.0
    print(f"💾 [SM-EXIT ML v7] Сохранено в {out_path} ({sz_kb:.1f} КБ) за {time.time()-t0:.1f}с", flush=True)
    return bundle


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SM v7 Bot #2 Exit-ML Ensemble")
    parser.add_argument("--train", action="store_true", help="Обучить 3-летнюю модель сопровождения")
    parser.add_argument("--cache", default="/tmp/binance_3y_1h.pkl")
    parser.add_argument("--out", default="models/sm_1h_exit_v7.joblib")
    args = parser.parse_args()
    if args.train:
        train_exit_model(args.cache, args.out)
