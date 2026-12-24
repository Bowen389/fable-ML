"""Built-in causal walk-forward & monotonicity validation for CS2 Daily Scoring System."""
import numpy as np
import pandas as pd

from . import config as C


def _daily_spearman(df_sub, score_col, target_col):
    sub = df_sub[["date", score_col, target_col]].dropna()
    if len(sub) < 200:
        return pd.Series(dtype=float)
    cnt = sub.groupby("date")[score_col].transform("size")
    sub = sub[cnt >= 30]
    if len(sub) < 200:
        return pd.Series(dtype=float)
    rx = sub.groupby("date")[score_col].rank()
    ry = sub.groupby("date")[target_col].rank()
    rx = rx - rx.groupby(sub["date"]).transform("mean")
    ry = ry - ry.groupby(sub["date"]).transform("mean")
    cov = (rx * ry).groupby(sub["date"]).sum()
    den = np.sqrt((rx * rx).groupby(sub["date"]).sum() * (ry * ry).groupby(sub["date"]).sum())
    return (cov / den.replace(0, np.nan)).dropna()


def _disjoint_picks(df_sub, score_col, H, top_k=5):
    picks = df_sub.sort_values(["date", score_col, "name"], ascending=[True, False, True]).groupby("date").head(top_k)
    keep = []
    next_dt = {}
    gap = pd.Timedelta(days=H + 1)
    for idx, nm, dt in zip(picks.index, picks["name"].astype(str), picks["date"]):
        if dt < next_dt.get(nm, pd.Timestamp.min):
            continue
        keep.append(idx)
        next_dt[nm] = dt + gap
    return picks.loc[keep]


def run_validation(scored_df, horizons=(7, 14)):
    """Compute rigorous validation metrics (next-day real close entry, H+1 cooldown, dual fees)."""
    report = {"version": C.VERSION, "horizons": {}}

    for H in horizons:
        tcol = f"fwdL_{H}"
        excol = f"exmL_{H}"
        sub = scored_df[scored_df[tcol].notna()].copy()
        if sub.empty:
            continue

        ics = _daily_spearman(sub, "score", tcol)
        # Quarterly RankIC
        sub["qtr"] = sub["date"].dt.to_period("Q").astype(str)
        quarterly = []
        for q, g in sub.groupby("qtr"):
            if g["date"].nunique() < 10:
                continue
            qic = _daily_spearman(g, "score", tcol)
            if len(qic):
                quarterly.append({"quarter": q, "days": int(len(qic)), "rank_ic": round(float(qic.mean()), 4)})

        # Quintile monotonicity (within each day)
        sub["q5"] = sub.groupby("date")["score"].transform(lambda s: pd.qcut(s.rank(method="first"), 5, labels=[1, 2, 3, 4, 5]))
        quintiles = []
        for qv, g in sub.groupby("q5", observed=True):
            ret = g[tcol]
            net1 = C.net_return_1pct(ret)
            ex = g[excol]
            quintiles.append({
                "quintile": f"Q{qv}",
                "n": int(len(g)),
                "score_med": round(float(g["score"].median()), 1),
                "gross_med": round(float(ret.median()), 4),
                "net1_med": round(float(net1.median()), 4),
                "win1": round(float((net1 > 0).mean()), 4),
                "beat_mkt": round(float((ex > 0).mean()), 4),
                "mae14_med": round(float(g["maeL_14"].median()), 4) if "maeL_14" in g else None,
            })

        # Check strict monotonicity on beat_mkt & gross_med & mae14
        beats = [q["beat_mkt"] for q in quintiles]
        grosses = [q["gross_med"] for q in quintiles]
        mono_beat = all(beats[i] <= beats[i + 1] for i in range(len(beats) - 1))
        mono_gross = all(grosses[i] <= grosses[i + 1] for i in range(len(grosses) - 1))

        # Regime breakdown (All-market baseline vs D10 vs Disjoint Top-5)
        sub["d10"] = sub.groupby("date")["score"].transform(lambda s: s >= s.quantile(0.90))
        regimes = []
        for reg in ("BULL_RIGHT", "REPAIR_TRY", "OVERHEAT", "BEAR_DEFENSE"):
            ga = sub[sub["mkt_regime"] == reg]
            if len(ga) < 50:
                continue
            gt = ga[ga["d10"]]
            dj = _disjoint_picks(ga, "score", H=H, top_k=5)
            ra = C.net_return_1pct(ga[tcol])
            rt = C.net_return_1pct(gt[tcol])
            rdj1 = C.net_return_1pct(dj[tcol])
            rdj35 = C.net_return_conservative(dj[tcol])
            regimes.append({
                "regime": reg,
                "regime_cn": C.REGIME_META[reg]["cn"],
                "days": int(ga["date"].nunique()),
                "base_net1_med": round(float(ra.median()), 4),
                "base_win1": round(float((ra > 0).mean()), 4),
                "d10_net1_med": round(float(rt.median()), 4),
                "d10_win1": round(float((rt > 0).mean()), 4),
                "d10_beat_mkt": round(float((gt[excol] > 0).mean()), 4),
                "top5_n": int(len(dj)),
                "top5_net1_med": round(float(rdj1.median()), 4),
                "top5_net1_mean": round(float(rdj1.mean()), 4),
                "top5_win1": round(float((rdj1 > 0).mean()), 4),
                "top5_net35_med": round(float(rdj35.median()), 4),
            })

        # Traditional 4-pattern upgrade test in active UP/REPAIR regimes
        up = sub[sub["mkt_regime"].isin(["BULL_RIGHT", "REPAIR_TRY"])].copy()
        up["top25"] = up.groupby("date")["score"].transform(lambda s: s >= s.quantile(0.75))
        up["top10"] = up.groupby("date")["score"].transform(lambda s: s >= s.quantile(0.90))
        upgrades = []
        for lbl, mask in [
            ("全市场基准 (右侧+修复)", np.ones(len(up), dtype=bool)),
            ("原版传统四类买点 (未过滤)", up["pat_cnt"] >= 1),
            ("传统买点 + 新评分前25%", (up["pat_cnt"] >= 1) & up["top25"]),
            ("传统双金叉/均线合一 + 新评分前25%", ((up["pat_dgc"] == 1) | (up["pat_ma_conv"] == 1)) & up["top25"]),
            ("纯新评分前10% (不限形态)", up["top10"]),
        ]:
            g = up[mask]
            if not len(g):
                continue
            n1 = C.net_return_1pct(g[tcol])
            upgrades.append({
                "label": lbl,
                "n": int(len(g)),
                "net1_med": round(float(n1.median()), 4),
                "net1_mean": round(float(n1.mean()), 4),
                "win1": round(float((n1 > 0).mean()), 4),
                "beat_mkt": round(float((g[excol] > 0).mean()), 4),
                "mae14_med": round(float(g["maeL_14"].median()), 4) if "maeL_14" in g else None,
            })

        # Track B (Core Leader Score) validation inside Core Liquid Pool
        core_sub = sub[sub["is_core"] & sub["leader_score"].notna()].copy()
        leader_regimes = []
        leader_quintiles = []
        leader_mono = False
        if len(core_sub) >= 200:
            for reg in ("BULL_RIGHT", "REPAIR_TRY", "OVERHEAT", "BEAR_DEFENSE"):
                gc = core_sub[core_sub["mkt_regime"] == reg]
                if len(gc) < 50:
                    continue
                lic = _daily_spearman(gc, "leader_score", tcol)
                dj = _disjoint_picks(gc, "leader_score", H=H, top_k=5)
                bc = C.net_return_1pct(gc[tcol])
                rdj1 = C.net_return_1pct(dj[tcol])
                rdj35 = C.net_return_conservative(dj[tcol])
                leader_regimes.append({
                    "regime": reg,
                    "regime_cn": C.REGIME_META[reg]["cn"],
                    "days": int(gc["date"].nunique()),
                    "rank_ic": round(float(lic.mean()), 4) if len(lic) else None,
                    "base_net1_med": round(float(bc.median()), 4),
                    "top5_n": int(len(dj)),
                    "top5_net1_med": round(float(rdj1.median()), 4),
                    "top5_net1_mean": round(float(rdj1.mean()), 4),
                    "top5_win1": round(float((rdj1 > 0).mean()), 4),
                    "top5_beat_mkt": round(float((dj[excol] > 0).mean()), 4),
                    "top5_net35_med": round(float(rdj35.median()), 4),
                })
            up_c = core_sub[core_sub["mkt_regime"].isin(["BULL_RIGHT", "REPAIR_TRY", "OVERHEAT"])].copy()
            if len(up_c) >= 200:
                up_c["q5"] = up_c.groupby("date")["leader_score"].transform(lambda s: pd.qcut(s.rank(method="first"), 5, labels=[1, 2, 3, 4, 5]))
                for qv, gq in up_c.groupby("q5", observed=True):
                    n1 = C.net_return_1pct(gq[tcol])
                    leader_quintiles.append({
                        "quintile": f"Q{qv}",
                        "n": int(len(gq)),
                        "score_med": round(float(gq["leader_score"].median()), 1),
                        "net1_med": round(float(n1.median()), 4),
                        "net1_mean": round(float(n1.mean()), 4),
                        "win1": round(float((n1 > 0).mean()), 4),
                        "beat_mkt": round(float((gq[excol] > 0).mean()), 4),
                    })
                l_beats = [x["beat_mkt"] for x in leader_quintiles]
                leader_mono = all(l_beats[i] <= l_beats[i + 1] for i in range(len(l_beats) - 1))

        report["horizons"][str(H)] = {
            "days": int(len(ics)),
            "samples": int(len(sub)),
            "rank_ic": round(float(ics.mean()), 4) if len(ics) else None,
            "rank_ir": round(float(ics.mean() / (ics.std() + 1e-9)), 3) if len(ics) else None,
            "ic_positive_rate": round(float((ics > 0).mean()), 4) if len(ics) else None,
            "monotonic_beat_mkt": mono_beat,
            "monotonic_gross_ret": mono_gross,
            "quarterly": quarterly,
            "quintiles": quintiles,
            "regimes": regimes,
            "traditional_upgrade": upgrades,
            "leader_track": {
                "monotonic_beat_mkt_active": leader_mono,
                "regimes": leader_regimes,
                "active_quintiles": leader_quintiles,
            },
        }
    return report
