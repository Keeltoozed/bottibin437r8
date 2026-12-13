"""
Smart Money Calm-Day ML v1 — 3-летний ансамбль для спокойных дней (|BTC 24h| < 4.0%).

Отдельная от sm_ml_v7 модель (Dual-XGBoost JSON: depthwise + lossguide) с 45 pure-OHLCV
sign-invariant признаками (31 базовый из sm_ml_v7 + 14 признаков сжатия, эффективности хода
Kaufman ER, краткосрочных пробоев Don16/Don72, наклонов EMA и волатильности/чопа BTC и рынка).
Обучается строго на спокойных днях (|BTC 24h| < 4%) на реальной для спокойного рынка цели:
вероятность P(достигнуть +1.5R раньше SL за 96ч) — в зоне срабатывания БУ +0.25R и Exit-ML пик.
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
from sm_ml_v7 import (
    FEAT_NAMES,
    build_feature_vec_at,
    compute_coin_ml_arrays,
    prepare_btc_arrays,
)

CALM_EXTRA_FEATS: List[str] = [
    "s_don16_brk",
    "s_don72_brk",
    "sqz_6_48",
    "base20_atr",
    "qv6_ratio",
    "er12",
    "er24",
    "er72",
    "s_e20_slp",
    "s_e50_slp",
    "abs_br24",
    "btc_atr_pct",
    "btc_er24",
    "mkt_er24",
]

CALM_FEAT_NAMES: List[str] = list(FEAT_NAMES) + CALM_EXTRA_FEATS


def prepare_calm_btc_arrays(btc_df: pd.DataFrame) -> Dict[str, Any]:
    """Предрасчёт бенчмарка BTC с волатильностью ATR% и коэффициентом эффективности ER24."""
    btc_ctx = prepare_btc_arrays(btc_df)
    sc = pd.Series(btc_df["close"].values.astype(np.float64))
    sh = pd.Series(btc_df["high"].values.astype(np.float64))
    sl = pd.Series(btc_df["low"].values.astype(np.float64))
    pc = sc.shift(1)
    tr_raw = np.maximum(sh - sl, np.maximum((sh - pc).abs(), (sl - pc).abs()))
    btc_ctx["atr_pct"] = (tr_raw.ewm(alpha=1.0 / 14.0, adjust=False).mean() / sc.clip(lower=1e-9)).fillna(0.01).values
    bdiff = sc.diff().abs()
    btc_ctx["er24"] = ((sc - sc.shift(24)).abs() / bdiff.rolling(24).sum().replace(0, np.nan)).fillna(0.30).values
    return btc_ctx


def compute_calm_coin_arrays(df: pd.DataFrame, btc_ctx: Dict[str, Any]) -> Dict[str, np.ndarray]:
    """Расчёт базовых массивов sm_ml_v7 и 14 дополнительных признаков спокойного рынка."""
    arrs = compute_coin_ml_arrays(df, btc_ctx)
    sh = pd.Series(arrs["H"])
    sl = pd.Series(arrs["L"])
    sc = pd.Series(arrs["C"])
    sqv = pd.Series(arrs["qv"])
    pc = sc.shift(1)

    arrs["d16h"] = sh.rolling(16).max().shift(1).values
    arrs["d16l"] = sl.rolling(16).min().shift(1).values
    arrs["d72h"] = sh.rolling(72).max().shift(1).values
    arrs["d72l"] = sl.rolling(72).min().shift(1).values

    tr_s = np.maximum(sh - sl, np.maximum((sh - pc).abs(), (sl - pc).abs()))
    arrs["sqz_6_48"] = (tr_s.rolling(6).mean() / tr_s.rolling(48).mean().replace(0, np.nan)).fillna(1.0).values
    arrs["base20_atr"] = (
        (sh.rolling(20).max().shift(1) - sl.rolling(20).min().shift(1)) / np.maximum(arrs["atr14"], 1e-9)
    ).fillna(5.0).values
    arrs["qv6_ratio"] = (sqv.rolling(6).sum() / (sqv.rolling(24).sum().replace(0, np.nan) / 4.0)).fillna(1.0).values

    cdiff = sc.diff().abs()
    arrs["er12"] = ((sc - sc.shift(12)).abs() / cdiff.rolling(12).sum().replace(0, np.nan)).fillna(0.30).values
    arrs["er24"] = ((sc - sc.shift(24)).abs() / cdiff.rolling(24).sum().replace(0, np.nan)).fillna(0.30).values
    arrs["er72"] = ((sc - sc.shift(72)).abs() / cdiff.rolling(72).sum().replace(0, np.nan)).fillna(0.30).values

    se20 = pd.Series(arrs["e20"])
    se50 = pd.Series(arrs["e50"])
    arrs["e20_slp"] = (se20 / se20.shift(6).replace(0, np.nan) - 1.0).fillna(0.0).values
    arrs["e50_slp"] = (se50 / se50.shift(12).replace(0, np.nan) - 1.0).fillna(0.0).values

    bmap = btc_ctx["map"]
    b_idx = np.array([bmap.get(int(t), -1) for t in arrs["ts"]], dtype=np.int32)
    vb = b_idx >= 0
    bi0 = np.maximum(b_idx, 0)
    btc_atr_arr = btc_ctx.get("atr_pct")
    btc_er_arr = btc_ctx.get("er24")
    arrs["batr"] = np.where(vb, btc_atr_arr[bi0], 0.01) if btc_atr_arr is not None else np.full(len(arrs["ts"]), 0.01)
    arrs["ber24"] = np.where(vb, btc_er_arr[bi0], 0.30) if btc_er_arr is not None else np.full(len(arrs["ts"]), 0.30)
    return arrs


def build_calm_feature_vec_at(
    arrs: Dict[str, np.ndarray],
    i: int,
    side: int,
    mkt_breadth: float = 0.5,
    mkt_er24: float = 0.30,
) -> np.ndarray:
    """Собирает 45-мерный mirror-agnostic вектор признаков (31 базовых + 14 Calm-Day)."""
    base = build_feature_vec_at(arrs, i, side, mkt_breadth)
    atr14 = max(float(arrs["atr14"][i]), 1e-9)
    c_px = float(arrs["C"][i])
    d16 = (c_px - float(arrs["d16h"][i])) / atr14 if side > 0 else (float(arrs["d16l"][i]) - c_px) / atr14
    d72 = (c_px - float(arrs["d72h"][i])) / atr14 if side > 0 else (float(arrs["d72l"][i]) - c_px) / atr14
    extra = np.array(
        [
            d16,
            d72,
            float(arrs["sqz_6_48"][i]),
            float(arrs["base20_atr"][i]),
            float(arrs["qv6_ratio"][i]),
            float(arrs["er12"][i]),
            float(arrs["er24"][i]),
            float(arrs["er72"][i]),
            side * float(arrs["e20_slp"][i]),
            side * float(arrs["e50_slp"][i]),
            abs(float(arrs["br24"][i])),
            float(arrs["batr"][i]),
            float(arrs["ber24"][i]),
            float(mkt_er24),
        ],
        dtype=np.float32,
    )
    vec = np.concatenate([base, extra])
    return np.nan_to_num(vec, nan=0.0, posinf=10.0, neginf=-10.0)


def extract_last_calm_feature_vec(
    df: pd.DataFrame,
    btc_df: pd.DataFrame,
    side: int,
    mkt_breadth: float = 0.5,
    mkt_er24: float = 0.30,
) -> Optional[np.ndarray]:
    """Быстрая выжимка 45-мерного вектора Calm-ML на последней закрытой 1H свече."""
    if df is None or btc_df is None or len(df) < 205 or len(btc_df) < 30:
        return None
    btc_ctx = prepare_calm_btc_arrays(btc_df)
    arrs = compute_calm_coin_arrays(df, btc_ctx)
    return build_calm_feature_vec_at(arrs, len(df) - 1, side, mkt_breadth, mkt_er24)


class SmCalmMlEnsemble:
    """Ленивая обёртка для инференса кросс-версионного ансамбля Calm Dual-XGBoost JSON."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bundle: Optional[Dict[str, Any]] = None
        self._loaded_path: Optional[str] = None
        self._warned_missing = False
        self.last_error: Optional[str] = None
        self.loaded_file: Optional[str] = None

    def load(self, path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        target = path or getattr(config, "SM_CALM_ML_MODEL_PATH", "models/sm_1h_calm_xgb.json")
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
                    print(f"⚠️ [SM-CALM-ML] Файл модели не найден ({target}) — фолбэк на SM-ML v7.", flush=True)
                return None
            try:
                import xgboost as xgb

                with open(resolved, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                if not isinstance(data, dict) or data.get("format") != "xgb_json_v1" or not data.get("models"):
                    self.last_error = f"Неверный формат модели в {resolved}"
                    self.loaded_file = None
                    return None
                if len(data.get("features", [])) != len(CALM_FEAT_NAMES):
                    self.last_error = (
                        f"Неверная схема признаков ({len(data.get('features', []))} != {len(CALM_FEAT_NAMES)}) в {resolved}"
                    )
                    self.loaded_file = None
                    print(f"⚠️ [SM-CALM-ML] {self.last_error}", flush=True)
                    return None
                boosters = []
                for raw_str in data["models"]:
                    b = xgb.Booster()
                    b.load_model(bytearray(raw_str.encode("utf-8")))
                    boosters.append(b)
                self._bundle = {
                    "format": "xgb_json_v1",
                    "boosters": boosters,
                    "features": data.get("features", CALM_FEAT_NAMES),
                    "n_samples": data.get("n_samples", "?"),
                    "base_wr": data.get("base_wr", 0.0),
                    "target_r": data.get("target_r", 1.5),
                    "max_hold": data.get("max_hold", 96),
                    "trained_at": data.get("trained_at", ""),
                }
                self._loaded_path = target
                self.loaded_file = resolved
                self.last_error = None
                print(
                    f"🌤️ [SM-CALM-ML] Загружен 3-летний ансамбль Calm Dual-XGBoost JSON ({resolved}, "
                    f"{len(boosters)} бустера, обучен на {self._bundle['n_samples']} спокойных сигналах, цель +{self._bundle['target_r']}R)",
                    flush=True,
                )
                return self._bundle
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                self.loaded_file = None
                print(f"⚠️ [SM-CALM-ML] Ошибка загрузки модели ({resolved}): {self.last_error}", flush=True)
                return None

    def status_summary(self) -> Tuple[bool, str]:
        """Возвращает (is_ok, человекочитаемый статус для UI)."""
        if self._bundle is None:
            self.load()
        if self._bundle is not None:
            n_m = len(self._bundle.get("boosters", []))
            fname = os.path.basename(self.loaded_file or self._loaded_path or "sm_1h_calm_xgb.json")
            return True, f"🟢 Активен ({fname}, {n_m}x XGB JSON)"
        return False, f"🔴 Ошибка: {self.last_error or 'модель не загружена'}"

    def predict_proba(
        self,
        df: pd.DataFrame,
        btc_df: pd.DataFrame,
        side: int,
        mkt_breadth: float = 0.5,
        mkt_er24: float = 0.30,
    ) -> Optional[float]:
        bundle = self.load()
        if bundle is None:
            return None
        vec = extract_last_calm_feature_vec(df, btc_df, side, mkt_breadth, mkt_er24)
        if vec is None:
            return None
        import xgboost as xgb

        dm = xgb.DMatrix(vec.reshape(1, -1))
        preds = [float(b.predict(dm)[0]) for b in bundle["boosters"]]
        p = float(np.mean(preds))
        return p if np.isfinite(p) else None


sm_calm_ml = SmCalmMlEnsemble()


def _label_hit_r(
    arrs: Dict[str, np.ndarray],
    idx: int,
    side: int,
    target_r: float = 1.5,
    sl_atr: float = 2.5,
    sl_min: float = 0.025,
    sl_max: float = 0.10,
    max_hold: int = 96,
    max_ts: Optional[int] = None,
) -> Optional[int]:
    """Метка: 1, если цена достигла +target_r * SL раньше стопа за max_hold баров (строгий приоритет SL)."""
    n = len(arrs["O"])
    if idx + 1 >= n:
        return None
    atr = float(arrs["atr"][idx])
    if not (np.isfinite(atr) and atr > 0):
        return None
    entry = float(arrs["O"][idx + 1]) * (1.0 + side * 0.0003)
    sl_pct = float(np.clip(sl_atr * atr, sl_min, sl_max))
    sl = entry * (1.0 - side * sl_pct)
    tp = entry * (1.0 + side * sl_pct * target_r)
    end = min(n, idx + 1 + max_hold)
    H, L, TS = arrs["H"], arrs["L"], arrs["ts"]
    cap_ts = (int(max_ts) + 48 * 3600) if max_ts is not None else None
    for j in range(idx + 1, end):
        if cap_ts is not None and int(TS[j]) > cap_ts:
            break
        if side > 0:
            if L[j] <= sl:
                return 0
            if H[j] >= tp:
                return 1
        else:
            if H[j] >= sl:
                return 0
            if L[j] <= tp:
                return 1
    return 0


def train_calm_from_cache(
    cache_path: str = "/tmp/binance_3y_1h.pkl",
    out_path: str = "models/sm_1h_calm_xgb.json",
    max_ts: Optional[int] = None,
) -> Dict[str, Any]:
    """Обучает 3-летний ансамбль Calm Dual-XGBoost (depthwise + lossguide, 2024–2026) на 45 признаках."""
    import xgboost as xgb

    t0 = time.time()
    with open(cache_path, "rb") as f:
        ohlcv = pickle.load(f)["ohlcv"]

    btc_ctx = prepare_calm_btc_arrays(ohlcv["BTCUSDT"])
    coins_arrs: Dict[str, Dict[str, np.ndarray]] = {}
    cs_above50: Dict[int, List[int]] = {}
    cs_er24: Dict[int, List[float]] = {}

    for sym, df in ohlcv.items():
        if sym == "BTCUSDT" or len(df) < 300:
            continue
        arrs = compute_calm_coin_arrays(df, btc_ctx)
        coins_arrs[sym] = arrs
        ts, C, e50, er24 = arrs["ts"], arrs["C"], arrs["e50"], arrs["er24"]
        for i in range(205, len(ts)):
            t = int(ts[i])
            ab = cs_above50.get(t)
            is_ab = 1 if C[i] > e50[i] else 0
            if ab is None:
                cs_above50[t] = [is_ab, 1]
            else:
                ab[0] += is_ab
                ab[1] += 1
            ev = float(er24[i]) if np.isfinite(er24[i]) else 0.30
            ee = cs_er24.get(t)
            if ee is None:
                cs_er24[t] = [ev, 1]
            else:
                ee[0] += ev
                ee[1] += 1

    mkt_breadth = {t: v[0] / max(v[1], 1) for t, v in cs_above50.items()}
    mkt_er24 = {t: v[0] / max(v[1], 1) for t, v in cs_er24.items()}

    X_rows: List[np.ndarray] = []
    y_rows: List[int] = []
    for sym, arrs in coins_arrs.items():
        ts = arrs["ts"]
        n = len(ts)
        for i in range(205, n - 4):
            t = int(ts[i])
            if max_ts is not None and t > max_ts:
                continue
            br24 = float(arrs["br24"][i])
            if not (np.isfinite(br24) and abs(br24) < 0.040):
                continue
            qv24 = float(arrs["qv24"][i])
            rv = float(arrs["rvol"][i])
            atr = float(arrs["atr"][i])
            if not (np.isfinite(qv24) and qv24 >= 300_000.0 and np.isfinite(rv) and np.isfinite(atr) and atr > 0):
                continue
            cl = float(arrs["C"][i])
            e20, e50, e200 = float(arrs["e20"][i]), float(arrs["e50"][i]), float(arrs["e200"][i])
            full_l = cl > e20 > e50 > e200
            full_s = cl < e20 < e50 < e200
            if not (full_l or full_s):
                continue
            side = 1 if full_l else -1
            clv = float(arrs["clv"][i])
            clv_s = clv if side > 0 else (1.0 - clv)
            b24 = (cl > float(arrs["d24h"][i])) if side > 0 else (cl < float(arrs["d24l"][i]))
            b16 = (cl > float(arrs["d16h"][i])) if side > 0 else (cl < float(arrs["d16l"][i]))

            is_calm_base = b24 and rv >= 1.5 and clv_s >= 0.55
            is_calm_u1 = (b16 and rv >= 1.30 and clv_s >= 0.58) or (b24 and 1.00 <= rv < 1.50 and clv_s >= 0.60)
            if not (is_calm_base or is_calm_u1):
                continue

            y = _label_hit_r(arrs, i, side, target_r=1.5, sl_atr=2.5, sl_min=0.025, sl_max=0.10, max_hold=96, max_ts=max_ts)
            if y is None:
                continue
            mb = mkt_breadth.get(t, 0.5)
            mer = mkt_er24.get(t, 0.30)
            X_rows.append(build_calm_feature_vec_at(arrs, i, side, mb, mer))
            y_rows.append(y)

    X = np.array(X_rows, dtype=np.float32)
    y = np.array(y_rows, dtype=np.int32)
    print(
        f"🌤️ [SM-CALM-ML] Обучение на {len(y):,} спокойных сигналах (2024–2026), "
        f"признаков={X.shape[1]}, базовая WR(+1.5R)={y.mean()*100:.2f}%...",
        flush=True,
    )

    m_dw = xgb.XGBClassifier(
        n_estimators=250,
        max_depth=3,
        learning_rate=0.03,
        subsample=0.8,
        colsample_bytree=0.7,
        min_child_weight=100,
        reg_lambda=15.0,
        tree_method="hist",
        eval_metric="logloss",
        n_jobs=4,
        random_state=42,
    )
    m_dw.fit(X, y)

    m_lg = xgb.XGBClassifier(
        n_estimators=220,
        max_depth=0,
        max_leaves=7,
        grow_policy="lossguide",
        tree_method="hist",
        learning_rate=0.03,
        subsample=0.8,
        colsample_bytree=0.75,
        min_child_weight=80,
        reg_lambda=12.0,
        eval_metric="logloss",
        n_jobs=4,
        random_state=99,
    )
    m_lg.fit(X, y)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    bundle = {
        "format": "xgb_json_v1",
        "models": [
            bytes(m_dw.get_booster().save_raw(raw_format="json")).decode("utf-8"),
            bytes(m_lg.get_booster().save_raw(raw_format="json")).decode("utf-8"),
        ],
        "features": CALM_FEAT_NAMES,
        "n_samples": int(len(y)),
        "base_wr": float(y.mean()),
        "target_r": 1.5,
        "max_hold": 96,
        "max_ts": max_ts,
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
    }
    with open(out_path, "w", encoding="utf-8") as fp:
        json.dump(bundle, fp, ensure_ascii=False)
    sz_kb = os.path.getsize(out_path) / 1024.0
    print(f"💾 [SM-CALM-ML] Сохранено в {out_path} ({sz_kb:.1f} КБ) за {time.time()-t0:.1f}с", flush=True)
    return bundle


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SM Calm-Day Quant ML Ensemble")
    parser.add_argument("--train", action="store_true", help="Обучить 3-летнюю Calm-Day модель из /tmp/binance_3y_1h.pkl")
    parser.add_argument("--cache", default="/tmp/binance_3y_1h.pkl")
    parser.add_argument("--out", default="models/sm_1h_calm_xgb.json")
    parser.add_argument("--max-ts", type=int, default=None)
    args = parser.parse_args()
    if args.train:
        train_calm_from_cache(args.cache, args.out, max_ts=args.max_ts)
