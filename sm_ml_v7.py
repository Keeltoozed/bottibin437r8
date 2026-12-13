"""
Smart Money v7 — Sign-Invariant Quant ML Ensemble (Pure Native XGBoost JSON).

Обучен на 3-летней истории Binance Futures (2024–2026, ~120 монет, >2.1M 1H-свечей),
сохраняется в нативный кросс-версионный JSON (Dual XGBoost: depthwise + lossguide),
независимый от версий Python / NumPy / scikit-learn / joblib на Render.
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

FEAT_NAMES: List[str] = [
    "s_cl_e20", "s_e20_e50", "s_e50_e200", "s_don24_brk", "s_don48_brk", "s_don96_brk",
    "s_rsi_ctr", "adx14", "atr_pct", "atr_ratio", "bb_w", "rng_atr",
    "rvol",
    "s_clv", "s_body", "s_opp_wick", "s_same_wick",
    "s_r1", "s_r4", "s_r12", "s_r24", "s_r72",
    "s_alpha4", "s_alpha24", "s_alpha72",
    "s_br24", "s_br168", "s_btr", "s_breadth", "hsin", "hcos",
]


def prepare_btc_arrays(btc_df: pd.DataFrame) -> Dict[str, Any]:
    """Предрасчёт бенчмарка BTC на 1H свечах."""
    btc_ts = btc_df["time_s"].values.astype(np.int64)
    sc = pd.Series(btc_df["close"].values.astype(np.float64))
    r1 = (sc / sc.shift(1) - 1.0).fillna(0.0).values
    r4 = (sc / sc.shift(4) - 1.0).fillna(0.0).values
    r24 = (sc / sc.shift(24) - 1.0).fillna(0.0).values
    r72 = (sc / sc.shift(72) - 1.0).fillna(0.0).values
    r168 = (sc / sc.shift(168) - 1.0).fillna(0.0).values
    e20 = sc.ewm(span=20, adjust=False).mean().values
    e50 = sc.ewm(span=50, adjust=False).mean().values
    btr = e20 / np.maximum(e50, 1e-9) - 1.0
    return {
        "map": {int(t): i for i, t in enumerate(btc_ts)},
        "r1": r1,
        "r4": r4,
        "r24": r24,
        "r72": r72,
        "r168": r168,
        "btr": btr,
    }


def compute_coin_ml_arrays(df: pd.DataFrame, btc_ctx: Dict[str, Any]) -> Dict[str, np.ndarray]:
    """Расчёт всех 38 sign-invariant признаков по 1H свечам монеты."""
    ts = df["time_s"].values.astype(np.int64)
    o = df["open"].values.astype(np.float64)
    h = df["high"].values.astype(np.float64)
    l = df["low"].values.astype(np.float64)
    c = df["close"].values.astype(np.float64)
    qv = df["quote_vol"].values.astype(np.float64)
    n = len(c)

    sc = pd.Series(c)
    sh = pd.Series(h)
    sl_s = pd.Series(l)
    sqv = pd.Series(qv)

    pc = sc.shift(1)
    tr = np.maximum(sh - sl_s, np.maximum((sh - pc).abs(), (sl_s - pc).abs()))
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().values
    atr72 = tr.ewm(alpha=1.0 / 72.0, adjust=False).mean().values
    atr_pct = atr14 / np.maximum(c, 1e-9)
    atr_ratio = atr14 / np.maximum(atr72, 1e-9)

    e20 = sc.ewm(span=20, adjust=False).mean().values
    e50 = sc.ewm(span=50, adjust=False).mean().values
    e200 = sc.ewm(span=200, adjust=False).mean().values

    d1 = sc.diff()
    up = d1.clip(lower=0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    dn = (-d1.clip(upper=0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    rsi14 = (100.0 - 100.0 / (1.0 + up / dn.replace(0, np.nan))).fillna(50.0).values / 100.0

    up_m = sh.diff()
    dn_m = -sl_s.diff()
    pdm = np.where((up_m > dn_m) & (up_m > 0), up_m, 0.0)
    mdm = np.where((dn_m > up_m) & (dn_m > 0), dn_m, 0.0)
    pdi = 100.0 * pd.Series(pdm).ewm(alpha=1.0 / 14.0, adjust=False).mean().values / np.maximum(atr14, 1e-9)
    mdi = 100.0 * pd.Series(mdm).ewm(alpha=1.0 / 14.0, adjust=False).mean().values / np.maximum(atr14, 1e-9)
    dx = 100.0 * np.abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-9)
    adx14 = pd.Series(dx).ewm(alpha=1.0 / 14.0, adjust=False).mean().values / 100.0

    d24h = sh.rolling(24).max().shift(1).values
    d24l = sl_s.rolling(24).min().shift(1).values
    d48h = sh.rolling(48).max().shift(1).values
    d48l = sl_s.rolling(48).min().shift(1).values
    d96h = sh.rolling(96).max().shift(1).values
    d96l = sl_s.rolling(96).min().shift(1).values

    ma20 = sc.rolling(20).mean().values
    sd20 = sc.rolling(20).std().values
    bb_w = (4.0 * sd20) / np.maximum(ma20, 1e-9)

    qv24 = sqv.rolling(24).sum().values
    rvol = np.clip((sqv / sqv.rolling(20).mean().shift(1)).values, 0.0, 20.0)

    # Количество сделок (trades): если зеркало не отдаёт, безопасно подставляем rvol / 1.0
    if "trades" in df.columns and np.isfinite(df["trades"].values).sum() > 25:
        trd = df["trades"].values.astype(np.float64)
        strd = pd.Series(trd)
        rtrd = np.clip((strd / strd.rolling(20).mean().shift(1)).values, 0.0, 20.0)
        avg_sz = sqv / np.maximum(strd, 1.0)
        whale = np.clip((avg_sz / avg_sz.rolling(20).mean().shift(1)).values, 0.0, 10.0)
    else:
        rtrd = rvol.copy()
        whale = np.ones(n, dtype=np.float64)

    # Taker buy quote volume (tbq / taker_buy_qv): если отсутствует -> нейтральные 0.5
    tbq_col = "taker_buy_qv" if "taker_buy_qv" in df.columns else ("tbq" if "tbq" in df.columns else None)
    if tbq_col is not None and np.isfinite(df[tbq_col].values).sum() > 25:
        tbq = np.where(np.isfinite(df[tbq_col].values), df[tbq_col].values.astype(np.float64), qv * 0.5)
        stbq = pd.Series(tbq)
        tbr1 = np.where(qv > 0, tbq / np.maximum(qv, 1e-9), 0.5)
        tbr4 = (stbq.rolling(4).sum() / sqv.rolling(4).sum().replace(0, np.nan)).fillna(0.5).values
        tbr12 = (stbq.rolling(12).sum() / sqv.rolling(12).sum().replace(0, np.nan)).fillna(0.5).values
        tbr24 = (stbq.rolling(24).sum() / sqv.rolling(24).sum().replace(0, np.nan)).fillna(0.5).values
    else:
        tbr1 = np.full(n, 0.5, dtype=np.float64)
        tbr4 = np.full(n, 0.5, dtype=np.float64)
        tbr12 = np.full(n, 0.5, dtype=np.float64)
        tbr24 = np.full(n, 0.5, dtype=np.float64)

    rng = np.where((h - l) == 0, 1e-12, h - l)
    clv = (c - l) / rng
    body = (c - o) / rng
    uwick = (h - np.maximum(o, c)) / rng
    lwick = (np.minimum(o, c) - l) / rng
    uwick3 = pd.Series(uwick).rolling(3, min_periods=1).mean().values
    lwick3 = pd.Series(lwick).rolling(3, min_periods=1).mean().values
    rng_atr = rng / np.maximum(atr14, 1e-9)

    r1 = (sc / sc.shift(1) - 1.0).fillna(0.0).values
    r4 = (sc / sc.shift(4) - 1.0).fillna(0.0).values
    r12 = (sc / sc.shift(12) - 1.0).fillna(0.0).values
    r24 = (sc / sc.shift(24) - 1.0).fillna(0.0).values
    r72 = (sc / sc.shift(72) - 1.0).fillna(0.0).values

    bmap = btc_ctx["map"]
    b_idx = np.array([bmap.get(int(t), -1) for t in ts], dtype=np.int32)
    vb = b_idx >= 0
    bi0 = np.maximum(b_idx, 0)
    br1 = np.where(vb, btc_ctx["r1"][bi0], 0.0)
    br4 = np.where(vb, btc_ctx["r4"][bi0], 0.0)
    br24 = np.where(vb, btc_ctx["r24"][bi0], 0.0)
    br72 = np.where(vb, btc_ctx["r72"][bi0], 0.0)
    br168 = np.where(vb, btc_ctx["r168"][bi0], 0.0)
    btr = np.where(vb, btc_ctx["btr"][bi0], 0.0)

    hr = (ts % 86400) / 86400.0 * 2.0 * np.pi
    return dict(
        ts=ts, O=o, H=h, L=l, C=c, qv=qv,
        atr=atr_pct, atr14=atr14, atr_ratio=atr_ratio, bb_w=bb_w, rng_atr=rng_atr,
        e20=e20, e50=e50, e200=e200, rsi=rsi14, adx=adx14,
        d24h=d24h, d24l=d24l, d48h=d48h, d48l=d48l, d96h=d96h, d96l=d96l,
        qv24=qv24, rvol=rvol, rtrd=rtrd, whale=whale,
        tbr1=tbr1, tbr4=tbr4, tbr12=tbr12, tbr24=tbr24,
        clv=clv, body=body, uwick=uwick, lwick=lwick, uwick3=uwick3, lwick3=lwick3,
        r1=r1, r4=r4, r12=r12, r24=r24, r72=r72,
        br1=br1, br4=br4, br24=br24, br72=br72, br168=br168, btr=btr,
        hsin=np.sin(hr), hcos=np.cos(hr),
    )


def build_feature_vec_at(arrs: Dict[str, np.ndarray], i: int, side: int, mkt_breadth: float) -> np.ndarray:
    """Собирает 31-мерный mirror-agnostic sign-invariant вектор OHLCV-признаков на индексе i."""
    atr14 = max(float(arrs["atr14"][i]), 1e-9)
    c_px = float(arrs["C"][i])
    vec = np.array([
        side * (c_px / max(float(arrs["e20"][i]), 1e-9) - 1.0),
        side * (float(arrs["e20"][i]) / max(float(arrs["e50"][i]), 1e-9) - 1.0),
        side * (float(arrs["e50"][i]) / max(float(arrs["e200"][i]), 1e-9) - 1.0),
        (c_px - float(arrs["d24h"][i])) / atr14 if side > 0 else (float(arrs["d24l"][i]) - c_px) / atr14,
        (c_px - float(arrs["d48h"][i])) / atr14 if side > 0 else (float(arrs["d48l"][i]) - c_px) / atr14,
        (c_px - float(arrs["d96h"][i])) / atr14 if side > 0 else (float(arrs["d96l"][i]) - c_px) / atr14,
        side * (float(arrs["rsi"][i]) - 0.5),
        float(arrs["adx"][i]),
        float(arrs["atr"][i]),
        float(arrs["atr_ratio"][i]),
        float(arrs["bb_w"][i]),
        float(arrs["rng_atr"][i]),
        float(arrs["rvol"][i]),
        float(arrs["clv"][i]) if side > 0 else (1.0 - float(arrs["clv"][i])),
        side * float(arrs["body"][i]),
        float(arrs["uwick"][i]) if side > 0 else float(arrs["lwick"][i]),
        float(arrs["lwick"][i]) if side > 0 else float(arrs["uwick"][i]),
        side * float(arrs["r1"][i]),
        side * float(arrs["r4"][i]),
        side * float(arrs["r12"][i]),
        side * float(arrs["r24"][i]),
        side * float(arrs["r72"][i]),
        side * (float(arrs["r4"][i]) - float(arrs["br4"][i])),
        side * (float(arrs["r24"][i]) - float(arrs["br24"][i])),
        side * (float(arrs["r72"][i]) - float(arrs["br72"][i])),
        side * float(arrs["br24"][i]),
        side * float(arrs["br168"][i]),
        side * float(arrs["btr"][i]),
        side * (float(mkt_breadth) - 0.5),
        float(arrs["hsin"][i]),
        float(arrs["hcos"][i]),
    ], dtype=np.float32)
    return np.nan_to_num(vec, nan=0.0, posinf=10.0, neginf=-10.0)


def extract_last_feature_vec(
    df: pd.DataFrame, btc_df: pd.DataFrame, side: int, mkt_breadth: float = 0.5
) -> Optional[np.ndarray]:
    """Быстрая выжимка вектора признаков для последней закрытой 1H свечи в живом сканере."""
    if df is None or btc_df is None or len(df) < 205:
        return None
    btc_ctx = prepare_btc_arrays(btc_df)
    arrs = compute_coin_ml_arrays(df, btc_ctx)
    return build_feature_vec_at(arrs, len(df) - 1, side, mkt_breadth)


class SmMlV7Ensemble:
    """Ленивая обёртка для инференса кросс-версионного ансамбля Dual-XGBoost JSON (SM v7)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._bundle: Optional[Dict[str, Any]] = None
        self._loaded_path: Optional[str] = None
        self._warned_missing = False
        self.last_error: Optional[str] = None
        self.loaded_file: Optional[str] = None

    def load(self, path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        target = path or getattr(config, "SM_ML_V7_MODEL_PATH", "models/sm_1h_v7_xgb.json")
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
                    print(f"⚠️ [SM-ML v7] Файл модели не найден ({target}) — вход по правилам.", flush=True)
                return None
            try:
                import xgboost as xgb

                with open(resolved, "r", encoding="utf-8") as fp:
                    data = json.load(fp)
                if not isinstance(data, dict) or data.get("format") != "xgb_json_v1" or not data.get("models"):
                    self.last_error = f"Неверный формат модели в {resolved}"
                    self.loaded_file = None
                    return None
                if len(data.get("features", [])) != len(FEAT_NAMES):
                    self.last_error = f"Устаревшая схема признаков ({len(data.get('features', []))} != {len(FEAT_NAMES)}) в {resolved}"
                    self.loaded_file = None
                    print(f"⚠️ [SM-ML v7] {self.last_error}", flush=True)
                    return None
                boosters = []
                for raw_str in data["models"]:
                    b = xgb.Booster()
                    b.load_model(bytearray(raw_str.encode("utf-8")))
                    boosters.append(b)
                self._bundle = {
                    "format": "xgb_json_v1",
                    "boosters": boosters,
                    "features": data.get("features", FEAT_NAMES),
                    "n_samples": data.get("n_samples", "?"),
                    "base_wr": data.get("base_wr", 0.0),
                    "don_n": data.get("don_n", 24),
                    "tp_r": data.get("tp_r", 4.0),
                    "trained_at": data.get("trained_at", ""),
                }
                self._loaded_path = target
                self.loaded_file = resolved
                self.last_error = None
                print(
                    f"🧠 [SM-ML v7] Загружен 3-летний ансамбль Dual-XGBoost JSON ({resolved}, "
                    f"{len(boosters)}x бустеров, обучен на {self._bundle['n_samples']} сигналах Don{self._bundle['don_n']})",
                    flush=True,
                )
                return self._bundle
            except Exception as e:
                self.last_error = f"{type(e).__name__}: {e}"
                self.loaded_file = None
                print(f"⚠️ [SM-ML v7] Ошибка загрузки модели ({resolved}): {self.last_error}", flush=True)
                return None

    def status_summary(self) -> Tuple[bool, str]:
        """Возвращает (is_ok, человекочитаемый статус для UI)."""
        if self._bundle is None:
            self.load()
        if self._bundle is not None:
            n_m = len(self._bundle.get("boosters", []))
            fname = os.path.basename(self.loaded_file or self._loaded_path or "sm_1h_v7_xgb.json")
            return True, f"🟢 Активен ({fname}, {n_m}x XGB JSON)"
        return False, f"🔴 Ошибка: {self.last_error or 'модель не загружена'}"

    def predict_proba(
        self, df: pd.DataFrame, btc_df: pd.DataFrame, side: int, mkt_breadth: float = 0.5
    ) -> Optional[float]:
        bundle = self.load()
        if bundle is None:
            return None
        vec = extract_last_feature_vec(df, btc_df, side, mkt_breadth)
        if vec is None:
            return None
        import xgboost as xgb

        dm = xgb.DMatrix(vec.reshape(1, -1))
        preds = [float(b.predict(dm)[0]) for b in bundle["boosters"]]
        p = float(np.mean(preds))
        return p if np.isfinite(p) else None


sm_ml_v7 = SmMlV7Ensemble()


def _label_outcome(
    arrs: Dict[str, np.ndarray], idx: int, side: int, tp_r: float = 4.0, max_hold: int = 240, max_ts: Optional[int] = None
) -> Optional[int]:
    n = len(arrs["O"])
    if idx + 1 >= n:
        return None
    atr = float(arrs["atr"][idx])
    if not (np.isfinite(atr) and atr > 0):
        return None
    entry = float(arrs["O"][idx + 1]) * (1.0 + side * 0.0003)
    sl_pct = float(np.clip(2.5 * atr, 0.025, 0.10))
    sl = entry * (1.0 - side * sl_pct)
    tp = entry * (1.0 + side * sl_pct * tp_r)
    end = min(n, idx + 1 + max_hold)
    H, L, C, TS = arrs["H"], arrs["L"], arrs["C"], arrs["ts"]
    cap_ts = (int(max_ts) + 48 * 3600) if max_ts is not None else None
    last_j = idx
    for j in range(idx + 1, end):
        if cap_ts is not None and int(TS[j]) > cap_ts:
            break
        last_j = j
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
    if last_j <= idx:
        return None
    ret = side * (float(C[last_j]) / entry - 1.0) - 0.0012
    return 1 if ret > 0 else 0


def train_from_cache(
    cache_path: str = "/tmp/binance_3y_1h.pkl",
    out_path: str = "models/sm_1h_v7_xgb.json",
    max_ts: Optional[int] = None,
    base_model_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Обучает финальный 3-летний ансамбль Dual-XGBoost (depthwise + lossguide, 2024–2026) и сохраняет в кросс-версионный JSON."""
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

    X_rows: List[np.ndarray] = []
    y_rows: List[int] = []
    for sym, arrs in coins_arrs.items():
        ts = arrs["ts"]
        n = len(ts)
        for i in range(205, n - 2):
            cur_ts = int(ts[i])
            if max_ts is not None and cur_ts > max_ts:
                continue
            qv24 = float(arrs["qv24"][i])
            rv = float(arrs["rvol"][i])
            atr = float(arrs["atr"][i])
            if not (np.isfinite(qv24) and qv24 >= 2_000_000.0 and np.isfinite(rv) and rv >= 1.5 and np.isfinite(atr) and atr > 0):
                continue
            cl = float(arrs["C"][i])
            e20, e50, e200 = float(arrs["e20"][i]), float(arrs["e50"][i]), float(arrs["e200"][i])
            clv = float(arrs["clv"][i])
            side = 0
            if cl > float(arrs["d24h"][i]) and cl > e20 > e50 > e200 and clv >= 0.55:
                side = 1
            elif cl < float(arrs["d24l"][i]) and cl < e20 < e50 < e200 and clv <= 0.45:
                side = -1
            if side == 0:
                continue
            y = _label_outcome(arrs, i, side, tp_r=4.0, max_hold=240, max_ts=max_ts)
            if y is None:
                continue
            mb = mkt_breadth.get(cur_ts, 0.5)
            X_rows.append(build_feature_vec_at(arrs, i, side, mb))
            y_rows.append(y)

    X = np.array(X_rows, dtype=np.float32)
    y = np.array(y_rows, dtype=np.int32)
    print(f"🧠 [SM-ML v7] Обучение на {len(y):,} сигналах Don24 (признаков={X.shape[1]}), базовая WR={y.mean()*100:.2f}%...", flush=True)

    m_dw = xgb.XGBClassifier(
        n_estimators=250, max_depth=3, learning_rate=0.03, subsample=0.8, colsample_bytree=0.7,
        min_child_weight=100, reg_lambda=15.0, tree_method="hist", eval_metric="logloss", n_jobs=4, random_state=42,
    )
    m_dw.fit(X, y)

    m_lg = xgb.XGBClassifier(
        n_estimators=220, max_depth=0, max_leaves=7, grow_policy="lossguide", tree_method="hist",
        learning_rate=0.03, subsample=0.8, colsample_bytree=0.75, min_child_weight=80, reg_lambda=12.0,
        eval_metric="logloss", n_jobs=4, random_state=99,
    )
    m_lg.fit(X, y)

    fresh_models = [
        bytes(m_dw.get_booster().save_raw(raw_format="json")).decode("utf-8"),
        bytes(m_lg.get_booster().save_raw(raw_format="json")).decode("utf-8"),
    ]
    models_out = list(fresh_models)
    ensemble_note = None
    if base_model_path and os.path.exists(base_model_path):
        with open(base_model_path, "r", encoding="utf-8") as bfp:
            base_data = json.load(bfp)
        if (
            isinstance(base_data, dict)
            and base_data.get("format") == "xgb_json_v1"
            and base_data.get("features") == FEAT_NAMES
            and base_data.get("models")
        ):
            models_out = list(base_data["models"]) + fresh_models
            ensemble_note = f"multi_universe_{len(models_out)}x"
        else:
            raise ValueError(f"Несовместимая базовая модель в {base_model_path}")

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    bundle = {
        "format": "xgb_json_v1",
        "models": models_out,
        "features": FEAT_NAMES,
        "n_samples": int(len(y)),
        "base_wr": float(y.mean()),
        "don_n": 24,
        "tp_r": 4.0,
        "max_ts": max_ts,
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
    }
    if ensemble_note:
        bundle["ensemble_note"] = ensemble_note
    with open(out_path, "w", encoding="utf-8") as fp:
        json.dump(bundle, fp, ensure_ascii=False)
    sz_kb = os.path.getsize(out_path) / 1024.0
    print(f"💾 [SM-ML v7] Сохранено в {out_path} ({sz_kb:.1f} КБ) за {time.time()-t0:.1f}с", flush=True)
    return bundle


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="SM v7 Quant ML Ensemble")
    parser.add_argument("--train", action="store_true", help="Обучить 3-летнюю модель из /tmp/binance_3y_1h.pkl")
    parser.add_argument("--cache", default="/tmp/binance_3y_1h.pkl")
    parser.add_argument("--out", default="models/sm_1h_v7_xgb.json")
    parser.add_argument("--max-ts", type=int, default=None)
    parser.add_argument("--base-model", default=None, help="Базовый ансамбль для multi-universe объединения")
    args = parser.parse_args()
    if args.train:
        train_from_cache(args.cache, args.out, max_ts=args.max_ts, base_model_path=args.base_model)
