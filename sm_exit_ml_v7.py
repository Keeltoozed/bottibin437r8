"""
Smart Money v7 Bot #2 — Exit-ML Ensemble (Pure Native XGBoost JSON).

Обучен на >600,000 снимков открытых позиций за 3 года Binance Futures (2024–2026):
предсказывает ожидаемый остаточный прирост E[R_final - R_now] для живой позиции.
Помогает в двух сценариях:
  1) Если сделка в минусе (r_now < 0) и E < -0.15R — закрывает безнадёжную позу до полного стопа.
  2) Если ракета дошла до >= +3.5R и E > +0.15R — ставит замок +3.2R и продлевает тейк до +7.0R!
"""
from __future__ import annotations

import json
import os
import pickle
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import config
from sm_ml_v7 import compute_coin_ml_arrays, prepare_btc_arrays

EXIT_FEAT_NAMES: List[str] = [
    "r_now", "mfe_r", "mae_r", "giveback_r", "log_age_h", "r_vel3", "sl_pct",
    "s_cl_e20", "s_e20_e50", "s_e50_e200", "s_rsi_ctr", "adx14", "atr_ratio", "rng_atr",
    "rvol", "s_clv", "s_body", "s_opp_wick",
    "s_r1", "s_r4", "s_r12", "s_br4", "s_br24", "s_breadth",
    "giveback_frac", "log_bars_since_mfe", "r_vel1", "vol_decay", "opp_wick_3b", "s_br1",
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
    bars_since_mfe: float = 0.0,
    r_vel1: float = 0.0,
    vol_decay: float = 1.0,
) -> np.ndarray:
    """Собирает 30-мерный mirror-agnostic sign-invariant вектор OHLCV-состояния сделки и истощения пика."""
    c_px = float(arrs["C"][idx])
    gb = float(mfe_r) - float(r_now)
    gb_frac = gb / max(float(mfe_r), 0.5)
    vec = np.array([
        float(r_now),
        float(mfe_r),
        float(mae_r),
        float(gb),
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
        float(arrs["rvol"][idx]),
        float(arrs["clv"][idx]) if side > 0 else (1.0 - float(arrs["clv"][idx])),
        side * float(arrs["body"][idx]),
        float(arrs["uwick"][idx]) if side > 0 else float(arrs["lwick"][idx]),
        side * float(arrs["r1"][idx]),
        side * float(arrs["r4"][idx]),
        side * float(arrs["r12"][idx]),
        side * float(arrs["br4"][idx]),
        side * float(arrs["br24"][idx]),
        side * (float(mkt_breadth) - 0.5),
        float(gb_frac),
        float(np.log1p(max(bars_since_mfe, 0.0))),
        float(r_vel1),
        float(np.clip(vol_decay, 0.0, 5.0)),
        float(arrs["uwick3"][idx]) if side > 0 else float(arrs["lwick3"][idx]),
        side * float(arrs["br1"][idx]),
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
    bars_since_mfe: float = 0.0,
    r_vel1: float = 0.0,
    vol_decay: float = 1.0,
) -> Optional[np.ndarray]:
    """Извлекает 30 признаков для сопровождаемой позиции на последней закрытой 1H свече."""
    if df is None or btc_df is None or len(df) < 205:
        return None
    btc_ctx = prepare_btc_arrays(btc_df)
    arrs = compute_coin_ml_arrays(df, btc_ctx)
    return build_exit_feature_vec(
        arrs, len(df) - 1, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
        bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
    )


class SmExitMlV7:
    """Ленивый инференс второго ИИ-бота сопровождения сделок (Dual-XGBoost JSON Exit-ML v7)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bundle: Optional[Dict[str, Any]] = None
        self._loaded_path: Optional[str] = None
        self._warned_missing = False
        self.last_error: Optional[str] = None
        self.loaded_file: Optional[str] = None

    def load(self, path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        target = path or getattr(config, "SM_EXIT_ML_MODEL_PATH", "models/sm_1h_exit_v7_xgb.json")
        if self._bundle is not None and self._loaded_path == target:
            return self._bundle
        with self._lock:
            if self._bundle is not None and self._loaded_path == target:
                return self._bundle
            resolved = target if (target and os.path.exists(target)) else (
                os.path.basename(target) if target and os.path.exists(os.path.basename(target)) else None
            )
            if not resolved:
                self.last_error = f"Файл не найден: {target}"
                self.loaded_file = None
                if not self._warned_missing:
                    self._warned_missing = True
                    print(f"⚠️ [SM-EXIT ML v7] Файл модели не найден ({target}) — сопровождение по SL/TP.", flush=True)
                return None
            try:
                import xgboost as xgb

                with open(resolved, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                if not isinstance(data, dict) or data.get("format") not in ("xgb_json_v1", "xgb_json_v2", "xgb_json_v3") or not data.get("models"):
                    self.last_error = f"Неверный формат модели в {resolved}"
                    self.loaded_file = None
                    return None
                if len(data.get("features", [])) != len(EXIT_FEAT_NAMES):
                    self.last_error = f"Устаревшая схема признаков ({len(data.get('features', []))} != {len(EXIT_FEAT_NAMES)}) в {resolved}"
                    self.loaded_file = None
                    print(f"⚠️ [SM-EXIT ML v7] {self.last_error}", flush=True)
                    return None
                boosters = []
                for raw_str in data["models"]:
                    b = xgb.Booster()
                    b.load_model(bytearray(raw_str.encode("utf-8")))
                    boosters.append(b)
                peak_reg_boosters = []
                for raw_str in data.get("peak_reg_models", []):
                    b = xgb.Booster()
                    b.load_model(bytearray(raw_str.encode("utf-8")))
                    peak_reg_boosters.append(b)
                peak_boosters = []
                for raw_str in data.get("peak_models", []):
                    b = xgb.Booster()
                    b.load_model(bytearray(raw_str.encode("utf-8")))
                    peak_boosters.append(b)
                self._bundle = {
                    "format": data.get("format", "xgb_json_v1"),
                    "boosters": boosters,
                    "peak_reg_boosters": peak_reg_boosters,
                    "peak_boosters": peak_boosters,
                    "features": data.get("features", EXIT_FEAT_NAMES),
                    "n_snapshots": data.get("n_snapshots", "?"),
                    "n_win_snapshots": data.get("n_win_snapshots", 0),
                    "n_trades": data.get("n_trades", "?"),
                    "lock2_aware": bool(data.get("lock2_aware", False)),
                    "trained_at": data.get("trained_at", ""),
                }
                self._loaded_path = target
                self.loaded_file = resolved
                self.last_error = None
                print(
                    f"🤖 [SM-EXIT ML v7] Загружен 3-летний ансамбль сопровождения Dual-XGBoost JSON ({resolved}, "
                    f"loss={len(boosters)}/{self._bundle['n_snapshots']}, peak_reg={len(peak_reg_boosters)}, peak={len(peak_boosters)}/{self._bundle['n_win_snapshots']})",
                    flush=True,
                )
                return self._bundle
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                self.loaded_file = None
                print(f"⚠️ [SM-EXIT ML v7] Ошибка загрузки ({resolved}): {self.last_error}", flush=True)
                return None

    def status_summary(self) -> Tuple[bool, str]:
        """Возвращает (is_ok, человекочитаемый статус для UI)."""
        if self._bundle is None:
            self.load()
        if self._bundle is not None:
            n_m = len(self._bundle.get("boosters", []))
            n_pr = len(self._bundle.get("peak_reg_boosters", []))
            n_p = len(self._bundle.get("peak_boosters", []))
            fname = os.path.basename(self.loaded_file or self._loaded_path or "sm_1h_exit_v7_xgb.json")
            if n_pr > 0:
                mode_lbl = "Loss+PeakNow XGB JSON"
            elif n_p > 0:
                mode_lbl = "Loss+Peak XGB JSON"
            else:
                mode_lbl = f"{n_m}x XGB JSON"
            return True, f"🟢 Активен ({fname}, {mode_lbl})"
        return False, f"🔴 Ошибка: {self.last_error or 'модель не загружена'}"

    def _predict_boosters(
        self,
        bundle_key: str,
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
        bars_since_mfe: float = 0.0,
        r_vel1: float = 0.0,
        vol_decay: float = 1.0,
    ) -> Optional[float]:
        bundle = self.load()
        if bundle is None:
            return None
        boosters = bundle.get(bundle_key) or []
        if not boosters:
            return None
        vec = extract_live_exit_vec(
            df, btc_df, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
            bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
        )
        if vec is None:
            return None
        import xgboost as xgb

        dm = xgb.DMatrix(vec.reshape(1, -1))
        preds = [float(b.predict(dm)[0]) for b in boosters]
        pred = float(np.mean(preds))
        return pred if np.isfinite(pred) else None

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
        bars_since_mfe: float = 0.0,
        r_vel1: float = 0.0,
        vol_decay: float = 1.0,
    ) -> Optional[float]:
        """Предсказывает E[R_final - R_now]. Отрицательное при r_now < 0 -> резать."""
        return self._predict_boosters(
            "boosters", df, btc_df, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
            bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
        )

    def predict_peak_hold_gain(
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
        bars_since_mfe: float = 0.0,
        r_vel1: float = 0.0,
        vol_decay: float = 1.0,
    ) -> Optional[float]:
        """Прямой прогноз остаточного прироста E_hold[R_final - R_now] для плюсовой сделки (>= 0.8R)."""
        return self._predict_boosters(
            "peak_reg_boosters", df, btc_df, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
            bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
        )

    def predict_tp_prob(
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
        bars_since_mfe: float = 0.0,
        r_vel1: float = 0.0,
        vol_decay: float = 1.0,
    ) -> Optional[float]:
        """Предсказывает вероятность P(дойти до TP 4R раньше отката к БУ +0.25R)."""
        return self._predict_boosters(
            "peak_boosters", df, btc_df, side, mkt_breadth, r_now, mfe_r, mae_r, age_h, r_vel3, sl_pct,
            bars_since_mfe=bars_since_mfe, r_vel1=r_vel1, vol_decay=vol_decay,
        )


sm_exit_ml_v7 = SmExitMlV7()


def train_exit_model(
    cache_path: str = "/tmp/binance_3y_1h.pkl",
    out_path: str = "models/sm_1h_exit_v7_xgb.json",
    max_ts: Optional[int] = None,
    base_model_path: Optional[str] = None,
    keep_base_peak_reg: bool = False,
) -> Dict[str, Any]:
    """Обучает финального Exit-ML бота (Dual-XGBoost JSON) на снимках всех сделок 2024–2026."""
    import xgboost as xgb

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
    cap_ts = (int(max_ts) + 48 * 3600) if max_ts is not None else None

    X_loss_rows: List[np.ndarray] = []
    y_loss_rows: List[float] = []
    X_win_rows: List[np.ndarray] = []
    y_win_rows: List[int] = []
    y_win_reg_rows: List[float] = []
    n_trades = 0
    for sym, a in coins_arrs.items():
        ts = a["ts"]
        n = len(ts)
        H, L, O, C, QV = a["H"], a["L"], a["O"], a["C"], a["qv"]
        for i in range(205, n - 2):
            cur_ts = int(ts[i])
            if max_ts is not None and cur_ts > max_ts:
                continue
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
            be_sl = entry * (1.0 + side * sl_pct * 0.25)
            lock2_sl = entry * (1.0 + side * sl_pct * 1.0)
            tp4 = entry * (1.0 + side * sl_pct * 4.0)
            end = min(n, i + 241)
            cur_sl = sl
            mfe = 0.0
            mae = 0.0
            mfe_bar = i
            qv_peak = max(float(QV[i]), 1e-9)
            r_hist: List[float] = []
            bar_states: List[Tuple[int, float, float, float, int, float, int, float, float]] = []
            hit_tp = 0
            last_j = i
            r_fin = None
            for j in range(i + 1, end):
                if cap_ts is not None and int(ts[j]) > cap_ts:
                    break
                last_j = j
                hj, lj, cj = float(H[j]), float(L[j]), float(C[j])
                if (lj <= cur_sl) if side > 0 else (hj >= cur_sl):
                    fill = (min(float(O[j]), cur_sl) * 0.9985) if side > 0 else (max(float(O[j]), cur_sl) * 1.0015)
                    r_fin = (side * (fill / entry - 1.0) - 0.0012) / sl_pct
                    hit_tp = 0
                    break
                if (hj >= tp4) if side > 0 else (lj <= tp4):
                    r_fin = (4.0 * sl_pct - 0.0012) / sl_pct
                    hit_tp = 1
                    break
                r_hi = side * ((hj if side > 0 else lj) / entry - 1.0) / sl_pct
                r_lo = side * ((lj if side > 0 else hj) / entry - 1.0) / sl_pct
                r_now = side * (cj / entry - 1.0) / sl_pct
                if r_hi > mfe:
                    mfe = r_hi
                    mfe_bar = j
                mae = min(mae, r_lo)
                if mfe >= 2.0:
                    cur_sl = lock2_sl
                elif mfe >= 1.0:
                    cur_sl = be_sl
                qv_peak = max(qv_peak, float(QV[j]))
                r_prev1 = r_hist[-1] if r_hist else 0.0
                r_prev3 = r_hist[-3] if len(r_hist) >= 3 else 0.0
                r_hist.append(r_now)
                age = j - i
                bars_since_mfe = j - mfe_bar
                vol_decay = float(QV[j]) / qv_peak
                bar_states.append((j, r_now, mfe, mae, age, r_now - r_prev3, bars_since_mfe, r_now - r_prev1, vol_decay))

            if last_j <= i:
                continue
            if r_fin is None:
                r_fin = (side * (float(C[last_j]) / entry - 1.0) - 0.0012) / sl_pct

            n_trades += 1
            for j, r_now, mf, ma, age, rv3, bsm, rv1, vd in bar_states:
                if r_now >= 0.8:
                    mb = mkt_breadth.get(int(ts[j]), 0.5)
                    X_win_rows.append(
                        build_exit_feature_vec(
                            a, j, side, mb, r_now, mf, ma, age, rv3, sl_pct,
                            bars_since_mfe=bsm, r_vel1=rv1, vol_decay=vd,
                        )
                    )
                    y_win_rows.append(hit_tp)
                    y_win_reg_rows.append(float(np.clip(r_fin - r_now, -3.5, 4.0)))
                elif (n_trades % 2 == 0) and (age in (1, 2) or age % 3 == 0):
                    mb = mkt_breadth.get(int(ts[j]), 0.5)
                    X_loss_rows.append(
                        build_exit_feature_vec(
                            a, j, side, mb, r_now, mf, ma, age, rv3, sl_pct,
                            bars_since_mfe=bsm, r_vel1=rv1, vol_decay=vd,
                        )
                    )
                    y_loss_rows.append(float(np.clip(r_fin - r_now, -3.0, 5.0)))

    X_loss = np.array(X_loss_rows, dtype=np.float32)
    y_loss = np.array(y_loss_rows, dtype=np.float32)
    X_win = np.array(X_win_rows, dtype=np.float32)
    y_win = np.array(y_win_rows, dtype=np.int32)
    y_win_reg = np.array(y_win_reg_rows, dtype=np.float32)
    print(
        f"🤖 [SM-EXIT ML v7] Обучение Loss-Cut ({len(y_loss):,}) + Peak-Reg ({len(y_win_reg):,}) + P(4R) ({len(y_win):,}, TP={y_win.mean()*100:.1f}%) из {n_trades:,} сделок...",
        flush=True,
    )

    em_dw = xgb.XGBRegressor(
        n_estimators=200, max_depth=3, learning_rate=0.03, subsample=0.7, colsample_bytree=0.7,
        min_child_weight=150, reg_lambda=20.0, tree_method="hist", n_jobs=4, random_state=42,
    )
    em_dw.fit(X_loss, y_loss)

    em_lg = xgb.XGBRegressor(
        n_estimators=180, max_depth=0, max_leaves=7, grow_policy="lossguide", tree_method="hist",
        learning_rate=0.03, subsample=0.7, colsample_bytree=0.7, min_child_weight=150, reg_lambda=20.0,
        n_jobs=4, random_state=99,
    )
    em_lg.fit(X_loss, y_loss)

    pr_dw = xgb.XGBRegressor(
        n_estimators=220, max_depth=3, learning_rate=0.03, subsample=0.75, colsample_bytree=0.7,
        min_child_weight=100, reg_lambda=15.0, tree_method="hist", n_jobs=4, random_state=42,
    )
    pr_dw.fit(X_win, y_win_reg)

    pr_lg = xgb.XGBRegressor(
        n_estimators=200, max_depth=0, max_leaves=7, grow_policy="lossguide", tree_method="hist",
        learning_rate=0.03, subsample=0.75, colsample_bytree=0.7, min_child_weight=100, reg_lambda=15.0,
        n_jobs=4, random_state=99,
    )
    pr_lg.fit(X_win, y_win_reg)

    pw_dw = xgb.XGBClassifier(
        n_estimators=220, max_depth=3, learning_rate=0.03, subsample=0.75, colsample_bytree=0.7,
        min_child_weight=100, reg_lambda=15.0, tree_method="hist", eval_metric="logloss", n_jobs=4, random_state=42,
    )
    pw_dw.fit(X_win, y_win)

    pw_lg = xgb.XGBClassifier(
        n_estimators=200, max_depth=0, max_leaves=7, grow_policy="lossguide", tree_method="hist",
        learning_rate=0.03, subsample=0.75, colsample_bytree=0.7, min_child_weight=100, reg_lambda=15.0,
        eval_metric="logloss", n_jobs=4, random_state=99,
    )
    pw_lg.fit(X_win, y_win)

    fresh_loss = [
        bytes(em_dw.get_booster().save_raw(raw_format="json")).decode("utf-8"),
        bytes(em_lg.get_booster().save_raw(raw_format="json")).decode("utf-8"),
    ]
    fresh_peak_reg = [
        bytes(pr_dw.get_booster().save_raw(raw_format="json")).decode("utf-8"),
        bytes(pr_lg.get_booster().save_raw(raw_format="json")).decode("utf-8"),
    ]
    fresh_peak = [
        bytes(pw_dw.get_booster().save_raw(raw_format="json")).decode("utf-8"),
        bytes(pw_lg.get_booster().save_raw(raw_format="json")).decode("utf-8"),
    ]

    models_out = list(fresh_loss)
    peak_reg_out = list(fresh_peak_reg)
    peak_out = list(fresh_peak)
    ensemble_note = None
    if base_model_path and os.path.exists(base_model_path):
        with open(base_model_path, "r", encoding="utf-8") as bfp:
            base_data = json.load(bfp)
        if (
            isinstance(base_data, dict)
            and base_data.get("format") == "xgb_json_v3"
            and base_data.get("features") == EXIT_FEAT_NAMES
            and base_data.get("models")
            and base_data.get("peak_reg_models")
            and base_data.get("peak_models")
        ):
            models_out = list(base_data["models"]) + fresh_loss
            peak_out = list(base_data["peak_models"]) + fresh_peak
            peak_reg_out = list(base_data["peak_reg_models"]) if keep_base_peak_reg else (list(base_data["peak_reg_models"]) + fresh_peak_reg)
            ensemble_note = (
                f"multi_universe_lock2_lc{len(models_out)}x_pr{len(peak_reg_out)}x_p4r{len(peak_out)}x"
            )
        else:
            raise ValueError(f"Несовместимая базовая Exit-модель в {base_model_path}")

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    bundle = {
        "format": "xgb_json_v3",
        "models": models_out,
        "peak_reg_models": peak_reg_out,
        "peak_models": peak_out,
        "features": EXIT_FEAT_NAMES,
        "n_snapshots": int(len(y_loss)),
        "n_win_snapshots": int(len(y_win)),
        "n_trades": int(n_trades),
        "lock2_aware": True,
        "max_ts": max_ts,
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
    }
    if ensemble_note:
        bundle["ensemble_note"] = ensemble_note
    with open(out_path, "w", encoding="utf-8") as fp:
        json.dump(bundle, fp, ensure_ascii=False)
    sz_kb = os.path.getsize(out_path) / 1024.0
    print(f"💾 [SM-EXIT ML v7] Сохранено в {out_path} ({sz_kb:.1f} КБ) за {time.time()-t0:.1f}с", flush=True)
    return bundle


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SM v7 Bot #2 Exit-ML Ensemble")
    parser.add_argument("--train", action="store_true", help="Обучить 3-летнюю модель сопровождения")
    parser.add_argument("--cache", default="/tmp/binance_3y_1h.pkl")
    parser.add_argument("--out", default="models/sm_1h_exit_v7_xgb.json")
    parser.add_argument("--max-ts", type=int, default=None)
    parser.add_argument("--base-model", default=None, help="Базовая Exit-модель для multi-universe объединения")
    parser.add_argument("--keep-base-peak-reg", action="store_true", help="Сохранить валидированную голову peak_reg базовой модели")
    args = parser.parse_args()
    if args.train:
        train_exit_model(
            args.cache,
            args.out,
            max_ts=args.max_ts,
            base_model_path=args.base_model,
            keep_base_peak_reg=args.keep_base_peak_reg,
        )
