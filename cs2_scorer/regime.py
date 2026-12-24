"""Strictly causal Market Regime Gate (大盘环境闸门) for CS2 daily scoring."""
import numpy as np
import pandas as pd

from . import config as C


def classify_regime_row(row):
    """Classify a single day's market regime using only t and prior daily data."""
    a30 = row.get("above_ma30")
    dev30 = row.get("mkt_ma30_dev")
    r3 = row.get("mkt_r_3")
    r3_prev = row.get("mkt_r3_prev")
    r7 = row.get("mkt_r_7")
    r14 = row.get("mkt_r_14")
    sl30 = row.get("mkt_ma30_slope5")

    if pd.isna(a30) or pd.isna(dev30):
        return "UNKNOWN"
    if dev30 >= C.OVERHEAT_MA30_DEV or (pd.notna(r14) and r14 >= C.OVERHEAT_R14):
        return "OVERHEAT"
    if a30 >= C.BULL_ABOVE_MA30 and dev30 > 0 and pd.notna(sl30) and sl30 > 0:
        return "BULL_RIGHT"
    if (
        (a30 >= C.REPAIR_ABOVE_MA30 and pd.notna(r3) and r3 > 0 and pd.notna(r3_prev) and r3 > r3_prev)
        or (a30 >= C.BULL_ABOVE_MA30 and pd.notna(r7) and r7 > 0)
    ):
        return "REPAIR_TRY"
    return "BEAR_DEFENSE"


def build_market_regime(feat, broad_df=None):
    """Compute strictly causal daily market breadth, equal-weight index, and regime gate."""
    elig = feat[feat["eligible"]].copy()
    elig["lrc"] = elig["lr1"].clip(-0.2, 0.2)
    mk = elig.groupby("date").agg(
        mkt_lr=("lrc", "mean"),
        breadth7=("r_7", lambda s: float((s > 0).mean())),
        above_ma30=("ma30_dev", lambda s: float((s > 0).mean())),
        above_ma60=("ma60_dev", lambda s: float((s > 0).mean())),
        above_ma90=("ma90_dev", lambda s: float((s > 0).mean())),
        mkt_med_r3=("r_3", "median"),
        mkt_med_r7=("r_7", "median"),
        mkt_med_r14=("r_14", "median"),
        mkt_med_r30=("r_30", "median"),
        n_items=("name", "size"),
    )
    mk["mkt_idx"] = np.exp(mk["mkt_lr"].fillna(0.0).cumsum())
    for k in (3, 7, 14, 30, 60):
        mk[f"mkt_r_{k}"] = mk["mkt_idx"] / mk["mkt_idx"].shift(k) - 1.0
    mk["mkt_r3_prev"] = mk["mkt_r_3"].shift(3)
    mk["mkt_ma30"] = mk["mkt_idx"].rolling(30, min_periods=10).mean()
    mk["mkt_ma60"] = mk["mkt_idx"].rolling(60, min_periods=20).mean()
    mk["mkt_ma30_dev"] = mk["mkt_idx"] / mk["mkt_ma30"] - 1.0
    mk["mkt_ma30_slope5"] = mk["mkt_ma30"] / mk["mkt_ma30"].shift(5) - 1.0
    mk["mkt_dd_90"] = mk["mkt_idx"] / mk["mkt_idx"].rolling(90, min_periods=20).max() - 1.0
    mk["mkt_vol_14"] = mk["mkt_lr"].rolling(14, min_periods=7).std()
    mk["mkt_regime"] = mk.apply(classify_regime_row, axis=1)

    if broad_df is not None and len(broad_df):
        b = broad_df.sort_values("date").copy()
        for w in (30, 60, 90, 120):
            b[f"broad_ma{w}"] = b["close"].rolling(w, min_periods=max(10, w // 2)).mean()
        b["broad_ma30_dev"] = b["close"] / b["broad_ma30"] - 1.0
        b["broad_ma60_slope5"] = b["broad_ma60"] / b["broad_ma60"].shift(5) - 1.0
        b = b.set_index("date")[["close", "broad_ma30", "broad_ma60", "broad_ma90", "broad_ma120", "broad_ma30_dev", "broad_ma60_slope5"]]
        b = b.rename(columns={"close": "broad_close"})
        mk = mk.join(b, how="left")

    return mk
