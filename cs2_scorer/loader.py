"""Point-in-time causal loader for fable-ML daily K-line bars and broad index."""
import glob
import os
import numpy as np
import pandas as pd

from . import config as C

BAR_COLS = ["name", "date", "open", "close", "high", "low", "fetched"]


def load_universe(repo_dir):
    path = os.path.join(repo_dir, "universe.csv")
    if not os.path.exists(path):
        raise FileNotFoundError(f"Missing universe.csv at {path}")
    u = pd.read_csv(path, encoding="utf-8-sig")
    u.columns = [c.strip() for c in u.columns]
    u = u.rename(columns={"饰品名称": "name", "品类": "cat"}).dropna(subset=["name"]).drop_duplicates("name")
    u["cat"] = u["cat"].fillna("other").astype(str)
    return u[["name", "cat"]].reset_index(drop=True)


def load_bars(repo_dir):
    bars_dir = os.path.join(repo_dir, "data", "bars")
    files = sorted(glob.glob(os.path.join(bars_dir, "*.csv")) + glob.glob(os.path.join(bars_dir, "*.csv.gz")))
    if not files:
        raise FileNotFoundError(f"No daily bar CSV/GZ files found under {bars_dir}")
    parts = [pd.read_csv(f) for f in files]
    df = pd.concat(parts, ignore_index=True)
    df["date"] = pd.to_datetime(df["date"])
    if "fetched" in df.columns:
        df["fetched"] = pd.to_datetime(df["fetched"])
    else:
        df["fetched"] = df["date"] + pd.Timedelta(days=1)
    df = df.sort_values(["name", "date"]).drop_duplicates(["name", "date"], keep="last").reset_index(drop=True)
    return df[BAR_COLS]


def load_broad_kline(repo_dir):
    path = os.path.join(repo_dir, "data", "broad_kline.csv")
    if not os.path.exists(path):
        return None
    b = pd.read_csv(path)
    b["date"] = pd.to_datetime(b["date"])
    for col in ["open", "close", "high", "low"]:
        b[col] = pd.to_numeric(b[col], errors="coerce")
    return b.dropna(subset=["date", "close"]).drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)


def load_cn_names(repo_dir):
    """Optional Chinese name lookup from firepulse_universe.json / unified_monitor.csv."""
    mapping = {}
    fp_path = os.path.join(repo_dir, "firepulse_universe.json")
    if os.path.exists(fp_path):
        import json
        try:
            with open(fp_path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("name") and item.get("cn"):
                        mapping[item["name"]] = item["cn"]
        except Exception:
            pass
    um_path = os.path.join(repo_dir, "output", "unified_monitor.csv")
    if os.path.exists(um_path):
        try:
            um = pd.read_csv(um_path, encoding="utf-8-sig")
            if "name" in um.columns and "商品" in um.columns:
                for nm, cn in zip(um["name"], um["商品"]):
                    if pd.notna(nm) and pd.notna(cn) and str(nm) not in mapping:
                        mapping[str(nm)] = str(cn)
        except Exception:
            pass
    return mapping


def usable_bars(bars, universe, drop_incomplete=True, asof=None):
    """Join universe categories and strictly exclude incomplete / future bars."""
    df = bars.merge(universe[["name", "cat"]], on="name", how="inner")
    if drop_incomplete and "fetched" in df.columns:
        df = df[df["date"] < df["fetched"]]
    if asof is not None:
        cutoff = pd.Timestamp(asof)
        df = df[df["date"] <= cutoff]
    return df.drop(columns=["fetched"], errors="ignore").reset_index(drop=True)


def clean_bars(df, min_days=C.MIN_HISTORY_DAYS, max_flat=C.MAX_FLAT_RATIO, max_same=C.MAX_SAME_RATIO, min_price=2.0):
    """Strictly causal point-in-time OHLC cleaning (no future leakage, no interpolation)."""
    cols = ["open", "close", "high", "low"]
    df = df[["name", "cat", "date"] + cols].copy()
    df = df.sort_values(["name", "date"]).drop_duplicates(["name", "date"], keep="last")
    full = []
    for name, g in df.groupby("name", sort=False, observed=True):
        g = g.set_index("date").reindex(pd.date_range(g.date.min(), g.date.max(), freq="D"))
        g["name"] = name
        g["cat"] = g["cat"].ffill()
        for col in cols:
            g[col] = pd.to_numeric(g[col], errors="coerce")
            g.loc[(g[col] <= 0) | (g[col] >= 1e6), col] = np.nan
        med = g.close.shift(1).rolling(15, min_periods=5).median()
        bad = (g.close / med > 3.0) | (g.close / med < 1.0 / 3.0)
        coherent = (g.high >= g[["open", "close"]].max(axis=1)) & (g.low <= g[["open", "close"]].min(axis=1))
        g["observed"] = g[cols].notna().all(axis=1) & ~bad & coherent
        g.loc[~g["observed"], cols] = np.nan
        g["raw_close"] = g["close"]
        count = g["observed"].cumsum()
        flat = ((g["high"] == g["low"]) & g["observed"]).cumsum() / count.replace(0, np.nan)
        same = ((g["close"] == g["close"].shift(1)) & g["observed"]).cumsum() / count.replace(0, np.nan)
        price = g["close"].expanding(min_periods=1).median()
        g["eligible"] = g["observed"] & (count >= min_days) & (flat < max_flat) & (same < max_same) & (price >= min_price)
        # Forward-fill ONLY for trailing indicator continuity; raw_close stays NaN for settlement.
        g[cols] = g[cols].ffill()
        g.index.name = "date"
        full.append(g.reset_index())
    if not full:
        raise ValueError("No valid daily K-line bars after cleaning")
    out = pd.concat(full, ignore_index=True)
    out["name"] = out["name"].astype("category")
    out["cat"] = out["cat"].astype("category")
    return out
