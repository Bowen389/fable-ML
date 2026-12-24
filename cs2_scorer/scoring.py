"""Core 5-Pillar Regime-Adaptive CS2 Daily Scoring Engine (0-100, strictly causal)."""
import numpy as np
import pandas as pd

from . import config as C
from .patterns import add_traditional_patterns, format_pattern_labels
from .regime import build_market_regime


def _days_since_max(x, w=30, min_periods=5):
    x = np.asarray(x, float)
    n = len(x)
    out = np.full(n, np.nan)
    x2 = np.where(np.isnan(x), -np.inf, x)
    if n >= w:
        sw = np.lib.stride_tricks.sliding_window_view(x2, w)
        out[w - 1 :] = (w - 1) - sw.argmax(axis=1)
    for i in range(min_periods - 1, min(w - 1, n)):
        out[i] = i - x2[: i + 1].argmax()
    return out


def build_daily_features(clean_df, broad_df=None, include_labels=False):
    """Compute strictly causal daily OHLC features, traditional patterns, and market regime."""
    df = clean_df.sort_values(["name", "date"]).reset_index(drop=True)
    key = df["name"]
    c, o, h, l = df["close"], df["open"], df["high"], df["low"]

    def gshift(s, k):
        return s.groupby(key, observed=True).shift(k)

    def groll(s, k, fn, mp=None):
        mp = mp or max(2, k // 2)
        return getattr(s.groupby(key, observed=True).rolling(k, min_periods=mp), fn)().reset_index(level=0, drop=True)

    F = {}
    lr1 = np.log(c).groupby(key, observed=True).diff()
    F["lr1"] = lr1
    F["r_1"] = c / gshift(c, 1) - 1.0
    F["max_r1_14"] = groll(F["r_1"], 14, "max", mp=5)
    for k in (3, 5, 7, 14, 30, 60):
        F[f"r_{k}"] = c / gshift(c, k) - 1.0
    F["prev_r1"] = gshift(F["r_1"], 1)
    F["prev_r3"] = gshift(F["r_3"], 1)
    F["prev_r5"] = gshift(F["r_5"], 1)

    ma5 = groll(c, 5, "mean")
    ma7 = groll(c, 7, "mean")
    ma14 = groll(c, 14, "mean")
    ma20 = groll(c, 20, "mean")
    ma30 = groll(c, 30, "mean")
    ma60 = groll(c, 60, "mean")
    ma90 = groll(c, 90, "mean")

    F["ma5"] = ma5
    F["ma20"] = ma20
    std20 = groll(c, 20, "std", mp=15)
    boll_bw = (4.0 * std20) / ma20.replace(0, np.nan)
    F["boll_bw"] = boll_bw
    F["boll_bw_prev"] = gshift(boll_bw, 1)
    F["boll_bw_5ago"] = gshift(boll_bw, 5)
    F["boll_bw_p60"] = F["boll_bw_prev"].groupby(key, observed=True).transform(
        lambda s: s.rolling(60, min_periods=20).rank(pct=True)
    )
    low_min3 = groll(l, 3, "min", mp=2)
    F["boll_touch_3d"] = ((low_min3 <= ma20 * 1.02) & (low_min3 >= ma20 * 0.93)).astype(float)
    F["ma7_dev"] = c / ma7 - 1.0
    F["ma20_dev"] = c / ma20 - 1.0
    F["ma30_dev"] = c / ma30 - 1.0
    F["ma60_dev"] = c / ma60 - 1.0
    F["ma90_dev"] = c / ma90 - 1.0
    F["ma7_30"] = ma7 / ma30 - 1.0
    F["ma14_60"] = ma14 / ma60 - 1.0
    F["ma30_90"] = ma30 / ma90 - 1.0
    F["ma20_slope5"] = ma20 / gshift(ma20, 5) - 1.0
    F["ma30_slope5"] = ma30 / gshift(ma30, 5) - 1.0
    F["ma60_slope5"] = ma60 / gshift(ma60, 5) - 1.0

    low7 = groll(l, 7, "min")
    low10 = groll(l, 10, "min", mp=5)
    high20 = groll(h, 20, "max", mp=10)
    high90 = groll(h, 90, "max", mp=30)
    low90 = groll(l, 90, "min", mp=30)
    F["up_7"] = c / low7 - 1.0
    F["support10"] = low10
    F["high20"] = high20
    F["pos_90"] = ((c - low90) / (high90 - low90).replace(0, np.nan)).clip(0.0, 1.0)

    F["vol_7"] = groll(lr1, 7, "std")
    F["vol_30"] = groll(lr1, 30, "std")
    F["vol_ratio"] = F["vol_7"] / F["vol_30"].replace(0, np.nan)

    tr = pd.concat([h - l, (h - gshift(c, 1)).abs(), (l - gshift(c, 1)).abs()], axis=1).max(axis=1)
    atr14_abs = groll(tr, 14, "mean")
    F["atr14_abs"] = atr14_abs
    F["atr14"] = atr14_abs / c

    F["upper_shadow"] = (h - np.maximum(o, c)) / c
    F["lower_shadow"] = (np.minimum(o, c) - l) / c
    F["close_pos"] = ((c - l) / (h - l).replace(0, np.nan)).clip(0.0, 1.0)
    F["rng_vs_atr"] = (h - l) / gshift(atr14_abs, 1).replace(0, np.nan)
    F["prev_ma7_dev"] = gshift(F["ma7_dev"], 1)
    F["high5_prev"] = gshift(groll(h, 5, "max", mp=3), 1)
    F["high10_prev"] = gshift(groll(h, 10, "max", mp=5), 1)
    F["break5"] = (c > F["high5_prev"]).astype(float)
    F["break10"] = (c > F["high10_prev"]).astype(float)
    low5 = groll(l, 5, "min", mp=3)
    low15_prev5 = gshift(groll(l, 10, "min", mp=5), 5)
    F["higher_low"] = (low5 > low15_prev5 * 1.005).astype(float)
    F["flat_14"] = groll((h == l).astype(float), 14, "mean")
    F["dsh_30"] = c.groupby(key, observed=True).transform(
        lambda s: pd.Series(_days_since_max(s.values, 30), index=s.index)
    )

    feat_df = pd.DataFrame({k: v.astype("float32") for k, v in F.items()})
    out = pd.concat([df[["name", "cat", "date", "open", "high", "low", "close", "raw_close", "observed", "eligible"]], feat_df], axis=1)

    # Traditional 4 buy-point families (strictly causal)
    out = add_traditional_patterns(out)

    # Weapon / glove family sector momentum (sparse family <5 falls back to category median)
    out["family"] = out["name"].astype(str).str.split(" | ", regex=False).str[0]
    elig_mask = out["eligible"]
    fam_r14 = out["r_14"].where(elig_mask).groupby([out["date"], out["family"]]).transform("median")
    fam_n = out["r_14"].where(elig_mask).groupby([out["date"], out["family"]]).transform("count")
    cat_r14 = out["r_14"].where(elig_mask).groupby([out["date"], out["cat"]], observed=True).transform("median")
    out["sector_r14"] = np.where(fam_n >= 5, fam_r14, cat_r14).astype("float32")

    # Market regime gate (strictly causal)
    mk = build_market_regime(out, broad_df=broad_df)
    out["mkt_regime"] = out["date"].map(mk["mkt_regime"])
    out["mkt_above_ma30"] = out["date"].map(mk["above_ma30"]).astype("float32")
    out["mkt_ma30_dev"] = out["date"].map(mk["mkt_ma30_dev"]).astype("float32")

    # Reference entry/stop levels (purely from t and prior)
    out["entry_ceiling"] = np.minimum(out["ma5"] + 0.5 * out["atr14_abs"], out["high20"]).astype("float32")
    out["stop_ref"] = (out["support10"] - 0.5 * out["atr14_abs"]).astype("float32")

    if include_labels:
        g_raw = out.groupby("name", sort=False, observed=True)["raw_close"]
        for H in (7, 10, 14, 21):
            out[f"fwdL_{H}"] = (g_raw.shift(-(H + 1)) / g_raw.shift(-1) - 1.0).where(out["eligible"]).astype("float32")
            dmed = out.groupby("date")[f"fwdL_{H}"].transform("median")
            out[f"exmL_{H}"] = (out[f"fwdL_{H}"] - dmed).astype("float32")
        fwd_min_14 = g_raw.transform(lambda s: s.shift(-1).rolling(14, min_periods=14).min().shift(-13))
        out["maeL_14"] = (fwd_min_14 / g_raw.shift(-1) - 1.0).where(out["eligible"]).astype("float32")

    return out, mk


def _grade(score):
    if pd.isna(score):
        return ""
    for cutoff, letter in C.GRADE_THRESHOLDS:
        if score >= cutoff:
            return letter
    return "D"


def score_universe(feat):
    """Apply the transparent 5-pillar regime-adaptive daily scoring formula (0-100).

    Strictly causal: cross-sectional percentile ranks are computed within each single date
    over liquid tradeable items (`eligible`, `flat_14 <= MAX_RECENT_FLAT_14`, `close >= MIN_PRICE`).
    """
    u = feat[feat["eligible"] & (feat["flat_14"] <= C.MAX_RECENT_FLAT_14) & (feat["close"] >= C.MIN_PRICE)].copy()
    if u.empty:
        return u

    def cs_pct(col, asc=True):
        return u.groupby("date")[col].rank(pct=True, ascending=asc)

    # Pillar 1: Trend & Medium Momentum (0-1)
    p_r14 = cs_pct("r_14", asc=True)
    p_ma7_30 = cs_pct("ma7_30", asc=True)
    p_ma20_sl = cs_pct("ma20_slope5", asc=True)
    p_ma30_90 = cs_pct("ma30_90", asc=True)
    f_trend_uni = (0.40 * p_r14 + 0.30 * p_ma7_30 + 0.30 * p_ma20_sl).fillna(0.5)
    f_trend_up = (0.30 * p_r14 + 0.20 * p_ma7_30 + 0.20 * p_ma20_sl + 0.30 * p_ma30_90).fillna(0.5)

    # Pillar 2: Sector Resonance (0-1)
    p_sec14 = cs_pct("sector_r14", asc=True)
    p_sec_pos = (u["sector_r14"] > 0).astype(float)
    f_sector = (0.75 * p_sec14 + 0.25 * p_sec_pos).fillna(0.5)

    # Pillar 3: Position & 7-Day Trade-Lock Anti-Chasing Safety (0-1)
    p_dsh30 = cs_pct("dsh_30", asc=True)
    p_no_spike7 = cs_pct("up_7", asc=False)
    p_no_ext7 = cs_pct("ma7_dev", asc=False)
    p_no_upshad = cs_pct("upper_shadow", asc=False)
    f_position = (0.35 * p_dsh30 + 0.30 * p_no_spike7 + 0.20 * p_no_ext7 + 0.15 * p_no_upshad).fillna(0.5)

    # Pillar 4: Volatility Contraction & Risk Quality (0-1)
    p_low_atr = cs_pct("atr14", asc=False)
    p_low_vol30 = cs_pct("vol_30", asc=False)
    p_vol_conv = cs_pct("vol_ratio", asc=False)
    f_vol_uni = (0.40 * p_low_atr + 0.35 * p_low_vol30 + 0.25 * p_vol_conv).fillna(0.5)
    f_vol_up = (0.30 * p_low_atr + 0.25 * p_low_vol30 + 0.45 * p_vol_conv).fillna(0.5)

    # Pillar 5: Traditional 4-Pattern Confirmation (0-1, gated by non-chasing!)
    not_chasing = (
        (u["up_7"] <= C.PAT_MAX_UP7)
        & (u["ma7_dev"] <= C.PAT_MAX_MA7_DEV)
        & (u["upper_shadow"] <= C.PAT_MAX_UPPER_SHADOW)
    ).astype(float)
    pat_raw = (
        0.45 * u["pat_dgc"]
        + 0.35 * u["pat_ma_conv"]
        + 0.20 * u["pat_pin"]
        + 0.10 * u["pat_engulf"]
    ).clip(0.0, 1.0)
    constructive = ((u["ma30_dev"] > 0) & (u["ma7_30"] > 0) & (not_chasing > 0)).astype(float)
    f_pattern = (0.25 * constructive + 0.75 * pat_raw * not_chasing).clip(0.0, 1.0)

    # Risk & chasing penalty (0-15 points)
    pen_spike7 = np.where(u["up_7"] > 0.20, 8.0, np.where(u["up_7"] > 0.12, 4.0, 0.0))
    pen_ma7 = np.where(u["ma7_dev"] > 0.10, 5.0, 0.0)
    pen_upshad = np.where(u["upper_shadow"] > 0.05, 4.0, 0.0)
    pen_atr = np.where(u["atr14"] > 0.10, 5.0, 0.0)
    penalty = np.clip(pen_spike7 + pen_ma7 + pen_upshad + pen_atr, 0.0, 15.0)

    is_up = u["mkt_regime"].isin(["BULL_RIGHT", "REPAIR_TRY", "OVERHEAT"])
    wu, wd = C.WEIGHTS_UP, C.WEIGHTS_DEFENSE

    pts_trend = np.where(is_up, wu["trend"] * f_trend_up, wd["trend"] * f_trend_uni)
    pts_sector = np.where(is_up, wu["sector"] * f_sector, wd["sector"] * f_sector)
    pts_position = np.where(is_up, wu["position"] * f_position, wd["position"] * f_position)
    pts_vol = np.where(is_up, wu["volatility"] * f_vol_up, wd["volatility"] * f_vol_uni)
    pts_pattern = np.where(is_up, wu["pattern"] * f_pattern, wd["pattern"] * f_pattern)

    total = np.clip(pts_trend + pts_sector + pts_position + pts_vol + pts_pattern - penalty, 0.0, 100.0)

    u["pts_trend"] = np.round(pts_trend, 2)
    u["pts_sector"] = np.round(pts_sector, 2)
    u["pts_position"] = np.round(pts_position, 2)
    u["pts_volatility"] = np.round(pts_vol, 2)
    u["pts_pattern"] = np.round(pts_pattern, 2)
    u["pts_penalty"] = np.round(penalty, 2)
    u["score"] = np.round(total, 2)
    u["score_pct"] = u.groupby("date")["score"].rank(pct=True).round(4)
    u["grade"] = u["score"].map(_grade)
    u["not_chasing"] = not_chasing.astype(bool)
    u["above_ceiling"] = u["close"] > u["entry_ceiling"]
    u["pattern_text"] = u.apply(format_pattern_labels, axis=1)

    # Action tag combining Market Regime Gate + Score + Position ceiling
    def _action(row):
        reg = row["mkt_regime"]
        sc = row["score"]
        pct = row["score_pct"]
        above_ceil = row["above_ceiling"]
        clean_pat = (row["pat_cnt"] >= 1) and row["not_chasing"]
        if reg in ("BEAR_DEFENSE", "UNKNOWN"):
            return "熊市防御·禁新开仓"
        if sc < 55.0 or pct < 0.75:
            return "评分不足·观察"
        if reg == "OVERHEAT":
            if above_ceil or not row["not_chasing"]:
                return "大盘过热·严禁追高"
            return "过热控仓·低乖离观察"
        if above_ceil:
            return "高分超上限·等回踩"
        if clean_pat and sc >= 65.0:
            return "右侧优选·传统形态共振"
        if sc >= 65.0 and pct >= 0.90:
            return "右侧优选·Top10%"
        return "次优候选·轻仓跟踪"

    u["action"] = u.apply(_action, axis=1)

    # ==========================================================================
    # TRACK B: Core High-Liquidity Leader Momentum & Consolidation Score (0-100)
    # ==========================================================================
    u["is_core"] = (
        (u["family"].isin(C.CORE_FAMILIES) | u["cat"].astype(str).eq("gloves_MW_FT"))
        & (u["flat_14"] <= C.CORE_MAX_FLAT_14)
        & (u["close"] >= C.CORE_MIN_PRICE)
    )
    for col in ("leader_pts_trend", "leader_pts_sector", "leader_pts_cooling", "leader_pts_elasticity", "leader_pts_pattern", "leader_pts_penalty", "leader_score", "leader_pct", "leader_rank"):
        u[col] = np.nan
    u["leader_grade"] = ""
    u["leader_action"] = "非核心高流动性池"

    core_idx = u.index[u["is_core"]]
    if len(core_idx):
        sub = u.loc[core_idx]
        def cs_core(col, asc=True):
            return sub.groupby("date")[col].rank(pct=True, ascending=asc)

        lw = C.LEADER_WEIGHTS
        f_ltrend = (
            0.25 * cs_core("r_14", True)
            + 0.20 * cs_core("ma7_30", True)
            + 0.20 * cs_core("ma14_60", True)
            + 0.20 * cs_core("ma30_90", True)
            + 0.15 * cs_core("ma60_slope5", True)
        ).fillna(0.5)
        f_lsec = (0.75 * cs_core("sector_r14", True) + 0.25 * (sub["sector_r14"] > 0).astype(float)).fillna(0.5)
        f_lcool = (
            0.25 * cs_core("r_3", False)
            + 0.25 * cs_core("ma7_dev", False)
            + 0.20 * cs_core("dsh_30", True)
            + 0.18 * cs_core("vol_ratio", False)
            + 0.12 * cs_core("upper_shadow", False)
        ).fillna(0.5)
        atr_c = sub["atr14"].fillna(0.04)
        f_lelast = np.where(
            atr_c <= 0.085,
            1.0 - np.abs(atr_c - 0.045) / 0.09,
            np.clip(1.0 - (atr_c - 0.085) / 0.08, 0.1, 0.6),
        )
        clean_ign = ((sub["r_3"] <= 0.12) & (sub["ma7_dev"] <= 0.09) & (sub["upper_shadow"] <= 0.04)).astype(float)
        lpat_raw = (
            0.50 * sub["pat_dgc"]
            + 0.45 * sub["pat_ma_conv"]
            + 0.35 * sub["pat_pin"]
            + 0.15 * sub["pat_engulf"]
        ).clip(0.0, 1.0)
        bull_base = ((sub["ma7_30"] > 0) & (sub["r_14"] > 0) & (clean_ign > 0)).astype(float)
        f_lpat = np.clip(0.25 * bull_base + 0.75 * lpat_raw * clean_ign, 0.0, 1.0)

        lpen = np.clip(
            np.where(sub["r_3"] > 0.18, 6.0, np.where(sub["r_3"] > 0.12, 3.0, 0.0))
            + np.where(sub["ma7_dev"] > 0.12, 5.0, 0.0)
            + np.where(sub["upper_shadow"] > 0.05, 4.0, 0.0),
            0.0, 12.0,
        )

        lp_t = lw["trend"] * f_ltrend
        lp_s = lw["sector"] * f_lsec
        lp_c = lw["cooling"] * f_lcool
        lp_e = lw["elasticity"] * f_lelast
        lp_p = lw["pattern"] * f_lpat
        ltot = np.clip(lp_t + lp_s + lp_c + lp_e + lp_p - lpen, 0.0, 100.0)

        u.loc[core_idx, "leader_pts_trend"] = np.round(lp_t, 2)
        u.loc[core_idx, "leader_pts_sector"] = np.round(lp_s, 2)
        u.loc[core_idx, "leader_pts_cooling"] = np.round(lp_c, 2)
        u.loc[core_idx, "leader_pts_elasticity"] = np.round(lp_e, 2)
        u.loc[core_idx, "leader_pts_pattern"] = np.round(lp_p, 2)
        u.loc[core_idx, "leader_pts_penalty"] = np.round(lpen, 2)
        u.loc[core_idx, "leader_score"] = np.round(ltot, 2)
        u.loc[core_idx, "leader_pct"] = u.loc[core_idx].groupby("date")["leader_score"].rank(pct=True).round(4)
        u.loc[core_idx, "leader_rank"] = u.loc[core_idx].groupby("date")["leader_score"].rank(ascending=False, method="min")
        u.loc[core_idx, "leader_grade"] = u.loc[core_idx, "leader_score"].map(_grade)

        def _l_action(row):
            reg = row["mkt_regime"]
            sc = row["leader_score"]
            pct = row["leader_pct"]
            pat = row["pat_cnt"] >= 1
            bottom_launch = pd.notna(row.get("pos_90")) and row["pos_90"] <= 0.65
            if reg in ("BEAR_DEFENSE", "UNKNOWN"):
                if pat and pct >= 0.85 and bottom_launch:
                    return "底部先锋·熊市仅观察"
                return "熊市防御·禁新开仓"
            if sc < 55.0 or pct < 0.70:
                return "龙头分不足·观察"
            if row["r_3"] > 0.12 or row["ma7_dev"] > 0.09:
                return "强龙头短线过热·等回踩"
            if reg == "OVERHEAT":
                return "过热控仓·核心龙头低吸" if not row["above_ceiling"] else "大盘过热·等龙头回踩"
            if pat and pct >= 0.85:
                return "核心龙头·传统形态点火"
            if pct >= 0.90:
                return "核心龙头·Top10%蓄势"
            return "核心龙头·次优跟踪"

        u.loc[core_idx, "leader_action"] = u.loc[core_idx].apply(_l_action, axis=1)

    # ==========================================================================
    # TRACK W: >=200 RMB Wave-Ignition Dual Radar (Day -1 Pre-Ignition & Day 0 Breakout)
    # Strictly causal: cross-sectional ranks computed per single date within >=200 liquid pool.
    # ==========================================================================
    u["is_wave_pool"] = (
        (u["close"] >= C.WAVE_MIN_PRICE)
        & (u["flat_14"] <= C.WAVE_MAX_FLAT_14)
    )
    for col in (
        "rs_1", "rs_14", "mkt_up4_frac", "mkt_r1_med", "mkt_r3_med",
        "wave_pre_score", "wave_pre_rank", "wave_ign_score", "wave_ign_rank",
    ):
        u[col] = np.nan
    u["mkt_climax"] = False
    u["is_wave_pre"] = False
    u["is_wave_ign"] = False
    u["is_boll_mid_up"] = False
    u["is_boll_coil_watch"] = False
    u["wave_ign_type"] = ""
    u["wave_action"] = "非200元波段池"

    w_idx = u.index[u["is_wave_pool"]]
    if len(w_idx):
        w = u.loc[w_idx].copy()
        mkt_r1_med = w.groupby("date")["r_1"].transform("median")
        mkt_r3_med = w.groupby("date")["r_3"].transform("median")
        mkt_r14_med = w.groupby("date")["r_14"].transform("median")
        mkt_up4_frac = (w["r_1"] >= 0.04).groupby(w["date"]).transform("mean")
        rs_1 = w["r_1"] - mkt_r1_med
        rs_14 = w["r_14"] - mkt_r14_med
        mkt_climax = (mkt_up4_frac >= C.WAVE_CLIMAX_UP4_FRAC) | (mkt_r3_med >= C.WAVE_CLIMAX_MKT_R3)

        w["rs_1"] = rs_1
        w["rs_14"] = rs_14

        def cs_w(series_or_col, asc=True):
            s = w[series_or_col] if isinstance(series_or_col, str) else series_or_col
            return s.groupby(w["date"]).rank(pct=True, ascending=asc)

        # Shared Leader Strength pillar (0-1)
        s_wleader = (
            0.30 * cs_w("rs_14", True)
            + 0.20 * cs_w("ma7_30", True)
            + 0.20 * cs_w("ma20_slope5", True)
            + 0.15 * cs_w("ma30_90", True)
            + 0.15 * cs_w("sector_r14", True)
        ).fillna(0.5)

        # --- Signal W-1: Day -1 Pre-Ignition (起爆前夜潜伏) ---
        ma7_sweet = np.clip(1.0 - np.abs(w["ma7_dev"].fillna(0) + 0.015) / 0.10, 0.0, 1.0)
        s_wpull = (
            0.35 * ma7_sweet
            + 0.25 * cs_w("r_1", False)
            + 0.20 * cs_w("r_3", False)
            + 0.20 * cs_w("vol_ratio", False)
        ).fillna(0.5)
        s_wstruct = np.clip(
            0.45 * w["higher_low"].fillna(0)
            + 0.25 * w["pat_ma_conv"].fillna(0)
            + 0.25 * w["pat_pin"].fillna(0)
            + 0.20 * w["pat_dgc"].fillna(0),
            0.0, 1.0,
        )
        no_news_gap = w["max_r1_14"].fillna(0) <= C.WAVE_NEWS_SPIKE_CAP
        is_pre = (
            no_news_gap
            & ((rs_14 > 0.03) | (w["ma7_30"] > 0.02))
            & (w["ma20_dev"] > -0.04)
            & (w["higher_low"] == 1)
            & (w["r_1"] >= -0.10) & (w["r_1"] <= 0.03)
            & (w["ma7_dev"] >= -0.10) & (w["ma7_dev"] <= 0.045)
            & (w["upper_shadow"] <= 0.04)
            & (w["atr14"] >= 0.025) & (w["atr14"] <= 0.14)
        )
        pre_score = np.where(is_pre, np.round(100.0 * (0.45 * s_wleader + 0.35 * s_wpull + 0.20 * s_wstruct), 2), np.nan)

        # --- Signal W-0: Day 0 Wave Ignition (放量大拉首日) + BOLL Squeeze Rising Mid-Band ---
        is_ign_core = (
            no_news_gap
            & (w["r_1"] >= 0.05) & (w["r_1"] <= C.WAVE_IGN_MAX_R1)
            & (w["close_pos"] >= 0.75)
            & (w["rng_vs_atr"] >= 1.15)
            & (w["prev_r1"] <= 0.045)
            & (w["prev_r3"] <= 0.08)
            & (w["prev_ma7_dev"] <= 0.07)
            & (w["ma7_dev"] <= 0.17)
            & (w["atr14"] >= 0.02) & (w["atr14"] <= 0.14)
            & ((w["higher_low"] == 1) | (rs_14 > 0.02) | (w["pat_dgc"] == 1) | (rs_1 >= 0.06))
        )
        sqz_narrow = (w["boll_bw_prev"] < w["boll_bw_5ago"]) & (
            (w["boll_bw_prev"] <= 0.25) | (w["boll_bw_p60"] <= 0.45)
        )
        is_boll_mid_up = (
            no_news_gap
            & sqz_narrow
            & (w["boll_touch_3d"] == 1)
            & (w["close"] > w["ma20"])
            & (w["ma20_slope5"] > 0)
            & (w["r_1"] >= 0.04) & (w["r_1"] <= C.WAVE_IGN_MAX_R1)
            & (w["close"] > w["open"])
            & (w["close_pos"] >= 0.70)
            & (w["rng_vs_atr"] >= 1.15)
        )
        # Pre-breakout BOLL coil watch: tight BOLL + rising MA20 + resting right on mid-band (not yet spiked)
        is_boll_coil_watch = (
            no_news_gap
            & sqz_narrow
            & (w["ma20_slope5"] > 0)
            & (w["ma20_dev"] >= -0.03) & (w["ma20_dev"] <= 0.04)
            & (w["r_1"] >= -0.06) & (w["r_1"] < 0.04)
            & (w["upper_shadow"] <= 0.04)
            & (w["atr14"] >= 0.02) & (w["atr14"] <= 0.14)
        )
        is_ign = is_ign_core | is_boll_mid_up

        s_ign_bar = (
            0.25 * cs_w("r_1", True)
            + 0.25 * cs_w("rng_vs_atr", True)
            + 0.25 * w["close_pos"].fillna(0.5)
            + 0.25 * (0.5 * w["break5"].fillna(0) + 0.5 * w["break10"].fillna(0))
        ).fillna(0.5)
        s_ign_fresh = (
            0.45 * cs_w("prev_r3", False)
            + 0.35 * w["higher_low"].fillna(0)
            + 0.20 * np.clip(w["pat_dgc"].fillna(0) + 0.7 * w["pat_ma_conv"].fillna(0), 0.0, 1.0)
        ).fillna(0.5)
        s_boll_tight = (1.0 - w["boll_bw_p60"].fillna(0.5)).clip(0.0, 1.0)

        raw_ign_core = 100.0 * (0.40 * s_wleader + 0.30 * s_ign_bar + 0.30 * s_ign_fresh)
        raw_boll_only = 100.0 * (0.35 * s_wleader + 0.35 * s_ign_bar + 0.30 * s_boll_tight)
        ign_score = np.where(
            is_ign_core & is_boll_mid_up,
            np.round(np.clip(raw_ign_core + 5.0, 0.0, 100.0), 2),
            np.where(
                is_ign_core,
                np.round(raw_ign_core, 2),
                np.where(is_boll_mid_up, np.round(raw_boll_only, 2), np.nan),
            ),
        )
        ign_type = np.where(
            is_ign_core & is_boll_mid_up, "🔥双共振·BOLL首阳",
            np.where(
                is_ign_core,
                np.where((w["higher_low"] == 1) & ((rs_14 > 0) | (w["ma7_30"] > 0)), "W2+_主升首阳", "W1_底部反转首阳"),
                np.where(is_boll_mid_up, "W1_BOLL收口首阳", ""),
            ),
        )

        u.loc[w_idx, "rs_1"] = rs_1.astype("float32")
        u.loc[w_idx, "rs_14"] = rs_14.astype("float32")
        u.loc[w_idx, "mkt_up4_frac"] = mkt_up4_frac.astype("float32")
        u.loc[w_idx, "mkt_r1_med"] = mkt_r1_med.astype("float32")
        u.loc[w_idx, "mkt_r3_med"] = mkt_r3_med.astype("float32")
        u.loc[w_idx, "mkt_climax"] = mkt_climax.astype(bool)
        u.loc[w_idx, "is_wave_pre"] = is_pre.astype(bool)
        u.loc[w_idx, "is_wave_ign"] = is_ign.astype(bool)
        u.loc[w_idx, "is_boll_mid_up"] = is_boll_mid_up.astype(bool)
        u.loc[w_idx, "is_boll_coil_watch"] = is_boll_coil_watch.astype(bool)
        u.loc[w_idx, "wave_pre_score"] = pre_score
        u.loc[w_idx, "wave_ign_score"] = ign_score
        u.loc[w_idx, "wave_ign_type"] = ign_type
        u.loc[w_idx, "wave_pre_rank"] = u.loc[w_idx].groupby("date")["wave_pre_score"].rank(ascending=False, method="first")
        u.loc[w_idx, "wave_ign_rank"] = u.loc[w_idx].groupby("date")["wave_ign_score"].rank(ascending=False, method="first")

        def _w_action(row):
            reg = row["mkt_regime"]
            clx = bool(row["mkt_climax"])
            breadth_turn = pd.notna(row["mkt_up4_frac"]) and (row["mkt_up4_frac"] >= 0.12) and (row["mkt_r1_med"] >= 0.01)
            if not row["is_wave_pre"] and not row["is_wave_ign"] and not row["is_boll_coil_watch"]:
                return "非起爆节点·观察"
            if reg in ("BEAR_DEFENSE", "UNKNOWN") and not breadth_turn:
                return "熊市关门·仅观察"
            if clx or reg == "OVERHEAT":
                if row["is_wave_ign"] and row["is_boll_mid_up"] and not clx:
                    return "过热期·BOLL收口首阳轻仓"
                if row["is_wave_pre"] and row["wave_pre_rank"] <= 10:
                    return "情绪偏热·仅轻仓低吸潜伏"
                if row["is_boll_coil_watch"]:
                    return "BOLL收口贴中轨·等首阳"
                return "情绪高潮/过热·禁追首阳"
            if row["is_wave_ign"]:
                if row["wave_ign_type"] == "🔥双共振·BOLL首阳":
                    return "双共振首阳·最高优先"
                if row["wave_ign_type"] in ("W2+_主升首阳", "W1_BOLL收口首阳") and row["wave_ign_rank"] <= 5:
                    return "波段首阳·优先追击"
                if row["wave_ign_rank"] <= 10:
                    return "放量首阳点火·择优跟进"
                return "首阳候选·观察"
            if row["is_wave_pre"]:
                if row["wave_pre_rank"] <= 5:
                    return "起爆前夜Top5·低吸潜伏"
                if row["wave_pre_rank"] <= 10:
                    return "蓄势回踩·轻仓潜伏"
                return "潜伏观察"
            return "BOLL收口贴中轨·等首阳"

        u.loc[w_idx, "wave_action"] = u.loc[w_idx].apply(_w_action, axis=1)

    return u
