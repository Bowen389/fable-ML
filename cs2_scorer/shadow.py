"""Non-invasive Shadow Challenger (修正案影子对照系统) running alongside V3 Champion.

Design principles:
1. NEVER modifies any Production Champion (V3) score, regime, report, or archive.
2. Runs strictly causally on the exact same already-computed `scored` and `mk` DataFrames.
3. Logs daily Champion Top 5 vs Challenger Top 5 into an append-only ledger
   (`output/history/google_shadow_log.csv`) and automatically settles realized
   H=7d and H=10d returns (1% sell fee) once future real closes arrive in data/bars/.
4. Outputs a concise side-by-side scoreboard (`output/google_shadow_scoreboard.md`)
   so the user can objectively verify whether Challenger beats Champion before any promotion.
"""
import os
import numpy as np
import pandas as pd

from . import config as C
from .report import select_top_picks

CHALLENGER_VERSION = "v3-challenger-bull-pullback"

# Event/Armory/Drop-rotation sudden-news keywords excluded by Challenger from Top 5 shortlist
EVENT_NOISE_KEYWORDS = (
    # Dec 2026 Armory Last-Chance collections (Spy Tech / Arabesque / Overpass 2024 / Limited)
    "AUTOEXEC", "Ghost Protocol", "Spiral Glitch", "Fatal Glitch", "Black Box",
    "Dark Operate", "Smart Gun", "Spy Prototype", "Signal Scanner", "Monarch",
    "Video Cam", "Corp Defense", "Perimeter", "Arctic Camo Panels", "Base-2", "Black Site",
    "Sovereign Flame", "Eastern Enigma", "Consequence of the Jinn", "Falak",
    "Ifrit Lattice", "Lotus Imprint", "Lapis Lazuli",
    "B the Monster", "Crakow!", "Dragon Snore", "Teal Graf",
    "Aphrodite",
    # Dec 2026 weekly drop-pool rotation news spikes
    "The End", "Nouveau Rouge",
)


def _is_event_noise(name):
    s = str(name).lower()
    return any(k.lower() in s for k in EVENT_NOISE_KEYWORDS)


def _pct(v, sign=True):
    if v is None or pd.isna(v):
        return "—"
    return f"{v * 100:+.2f}%" if sign else f"{v * 100:.1f}%"


def _esc(s):
    return str(s).replace("|", "／").replace("\n", " ")


def select_challenger_picks(scored_day, mk_row, max_picks=5):
    """Shadow Challenger Top 5 selector:
    1. Splits OVERHEAT into:
       - OVERHEAT_CLIMAX (true short-term euphoria: up4% >= 35% or 3d median >= +4% -> keep strict defense!)
       - BULL_PULLBACK   (bull extension cooled off: 3d median <= +2% AND up4% < 25% -> unlock 50-70% right-side
                          entries, allowing BOTH fresh Day-0 breakouts AND resonant Day-1 pullbacks!)
    2. Filters known Armory / drop-rotation sudden-news items out of Top 5 shortlist.
    3. Strictly causal: uses only same-day scored_day & mk_row.
    """
    reg = str(mk_row["mkt_regime"])
    if scored_day.empty or "is_wave_pool" not in scored_day.columns:
        return [], reg, "当日无可用≥200元活跃数据。"

    w = scored_day[scored_day["is_wave_pool"]].copy()
    if w.empty:
        return [], reg, "当日无满足流动性要求的≥200元标的。"

    up4_f = float(w["mkt_up4_frac"].iloc[0]) if pd.notna(w["mkt_up4_frac"].iloc[0]) else 0.0
    mr1 = float(w["mkt_r1_med"].iloc[0]) if pd.notna(w["mkt_r1_med"].iloc[0]) else 0.0
    mr3 = float(w["mkt_r3_med"].iloc[0]) if pd.notna(w["mkt_r3_med"].iloc[0]) else 0.0
    is_clx = bool(w["mkt_climax"].iloc[0])
    breadth_turn = (up4_f >= 0.12) and (mr1 >= 0.01)

    if reg in ("BEAR_DEFENSE", "UNKNOWN") and not breadth_turn:
        return [], "BEAR_DEFENSE", "熊市防御关门（0%新开仓）：与现行方案一致，空仓观察。"

    # Remove >40% 14d gap AND known Armory/drop-pool news noise
    if "max_r1_14" in w.columns:
        w = w[w["max_r1_14"].fillna(0) <= C.WAVE_NEWS_SPIKE_CAP].copy()
    w = w[~w["name"].astype(str).map(_is_event_noise)].copy()
    if w.empty:
        return [], reg, "过滤消息噪点后当日无合适标的。"

    # Challenger regime refinement: distinguish true euphoria vs bull pullback!
    if reg == "OVERHEAT":
        if is_clx or mr3 >= 0.04:
            ch_reg = "OVERHEAT_CLIMAX"
        elif mr3 <= 0.02 and up4_f < 0.25:
            ch_reg = "BULL_PULLBACK"
        else:
            ch_reg = "OVERHEAT_MILD"
    else:
        ch_reg = reg

    core_top15 = set(
        scored_day[scored_day["is_core"] & scored_day["leader_score"].notna()]
        .sort_values(["leader_score", "score", "name"], ascending=[False, False, True])
        .head(15)["name"].astype(str)
    )
    steady_top15 = set(
        scored_day[(~scored_day["above_ceiling"]) & (scored_day["not_chasing"])]
        .sort_values(["score", "pts_pattern", "name"], ascending=[False, False, True])
        .head(15)["name"].astype(str)
    )

    def _reason(r):
        nm = str(r["name"])
        tags = []
        if r.get("is_wave_ign"):
            tags.append(str(r.get("wave_ign_type") or "Day-0首阳"))
        if r.get("is_wave_pre"):
            tags.append(f"Day-1潜伏#{int(r['wave_pre_rank'])}" if pd.notna(r.get("wave_pre_rank")) else "Day-1潜伏")
        if r.get("is_boll_coil_watch"):
            bw, p60 = r.get("boll_bw_prev"), r.get("boll_bw_p60")
            bw_s = f"{bw*100:.1f}%(p={p60:.2f})" if pd.notna(bw) and pd.notna(p60) else "窄口"
            tags.append(f"BOLL贴中轨[{bw_s}]")
        if nm in core_top15:
            tags.append("核心龙头Top15")
        if nm in steady_top15:
            tags.append("稳健低乖离Top15")
        pat = str(r.get("pattern_text") or "无")
        if pat != "无":
            tags.append(f"形态:{pat}")
        return " + ".join(tags)

    def _pref_pre(frame):
        f = frame.copy()
        f["_core_b"] = f["is_core"].astype(int)
        f["_res_b"] = (
            f["name"].astype(str).isin(core_top15).astype(int)
            + f["name"].astype(str).isin(steady_top15).astype(int)
            + (f["pat_cnt"] >= 1).astype(int)
        )
        return f.sort_values(["_res_b", "_core_b", "wave_pre_score", "name"], ascending=[False, False, False, True])

    picks, seen = [], set()

    def _add(r, pick_type, advice):
        nm = str(r["name"])
        if nm in seen or len(picks) >= max_picks:
            return
        seen.add(nm)
        picks.append({
            "row": r,
            "name": nm,
            "pick_type": pick_type,
            "reason": _reason(r),
            "advice": advice,
        })

    if ch_reg == "OVERHEAT_CLIMAX":
        headline = f"真·短线高潮（涨≥4%占{up4_f*100:.1f}%、3日中位{_pct(mr3)}）：与现行一致严禁追阳，仅留极少滞涨低吸（≤30%仓）。"
        pre = w[w["is_wave_pre"]]
        if not pre.empty:
            ps = _pref_pre(pre)
            for _, r in ps[ps["_res_b"] >= 1].head(3).iterrows():
                _add(r, "🎯多表共振·回踩潜伏", "轻仓低吸·守10日支撑")
        bw_c = w[w["is_boll_coil_watch"] & ((w["boll_bw_p60"] <= 0.35) | (w["pat_cnt"] >= 1))].sort_values(
            ["boll_bw_p60", "boll_bw_prev", "name"], ascending=[True, True, True]
        )
        for _, r in bw_c.head(2).iterrows():
            _add(r, "⚡BOLL极窄贴中轨", "提前埋伏·等首阳")
        if len(picks) < max_picks and not pre.empty:
            for _, r in _pref_pre(pre).iterrows():
                _add(r, "Day-1 回踩潜伏", "轻仓观察")
    elif ch_reg == "OVERHEAT_MILD":
        headline = f"牛市偏热但未高潮（涨≥4%占{up4_f*100:.1f}%、3日中位{_pct(mr3)}）：放行 BOLL收口首阳 + 明星多表低吸（30%–50%仓）。"
        boll_ign = w[w["is_boll_mid_up"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        for _, r in boll_ign.head(2).iterrows():
            _add(r, str(r["wave_ign_type"]), "轻仓跟进·BOLL收口首阳")
        pre = w[w["is_wave_pre"]]
        if not pre.empty:
            for _, r in _pref_pre(pre).head(3).iterrows():
                _add(r, "🎯多表共振·回踩潜伏", "低吸埋伏·守10日支撑")
        bw_c = w[w["is_boll_coil_watch"] & ((w["boll_bw_p60"] <= 0.35) | (w["pat_cnt"] >= 1))].sort_values(
            ["boll_bw_p60", "boll_bw_prev", "name"], ascending=[True, True, True]
        )
        for _, r in bw_c.head(2).iterrows():
            _add(r, "⚡BOLL极窄贴中轨", "提前埋伏·等首阳")
    else:
        # BULL_PULLBACK or BULL_RIGHT or REPAIR_TRY (non-climax): OPEN offensive + dip blend!
        if ch_reg == "BULL_PULLBACK":
            headline = f"🔥牛市主升回踩买点（3日中位{_pct(mr3)}、情绪{up4_f*100:.1f}%降温）：解除过热锁仓，开放50%–70%右侧仓位，B榜抗跌首阳 + A榜明星回踩同步放行！"
        else:
            headline = "健康右侧/修复窗口开放：双共振首阳 + W2+主升首阳 + 明星回踩潜伏同步放行（50%–70%仓）。"

        # 1. Dual resonance BOLL + Wave Ignition (up to 2)
        dual = w[w["is_wave_ign"] & w["is_boll_mid_up"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        for _, r in dual.head(2).iterrows():
            _add(r, "🔥双共振·BOLL首阳", "最高优先·首阳追击")

        # 2. Core high-liquidity Day-0 W2+ breakouts (up to 2 slots so dips still get 3 slots in pullback!)
        ign_w2 = w[w["is_wave_ign"] & (w["wave_ign_type"] == "W2+_主升首阳")].copy()
        if not ign_w2.empty:
            ign_w2["_core_b"] = ign_w2["is_core"].astype(int)
            ign_w2 = ign_w2.sort_values(["_core_b", "wave_ign_score", "name"], ascending=[False, False, True])
            cap_ign = 2 if ch_reg == "BULL_PULLBACK" else 3
            for _, r in ign_w2.head(cap_ign).iterrows():
                if len(picks) >= cap_ign:
                    break
                _add(r, "🚀抗跌主升首阳", "牛市回踩首阳·右侧跟进")

        # 3. Top resonant Core Day-1 pullbacks (star leaders resting right on MA7!)
        pre = w[w["is_wave_pre"]]
        if not pre.empty and len(picks) < max_picks:
            for _, r in _pref_pre(pre).head(3).iterrows():
                _add(r, "🎯明星龙头·回踩MA7", "牛市黄金坑·低吸建仓")

        # 4. Tight BOLL coil if still space
        if len(picks) < max_picks:
            bw_c = w[w["is_boll_coil_watch"] & ((w["boll_bw_p60"] <= 0.35) | (w["pat_cnt"] >= 1))].sort_values(
                ["boll_bw_p60", "boll_bw_prev", "name"], ascending=[True, True, True]
            )
            for _, r in bw_c.head(max_picks - len(picks)).iterrows():
                _add(r, "⚡BOLL极窄贴中轨", "埋伏首阳点火")

    return picks, ch_reg, headline


def run_shadow_ab(scored_all, mk, out_dir, target_date, cn_map=None, prefix="google_", backfill_days=25):
    """Maintain append-only daily A/B log (Champion vs Challenger), settle realized 7d/10d P&L,
    and render `output/<prefix>shadow_scoreboard.md`. Strictly read-only on production files.
    """
    cn_map = cn_map or {}
    hist_dir = os.path.join(out_dir, "history")
    os.makedirs(hist_dir, exist_ok=True)
    log_path = os.path.join(hist_dir, f"{prefix}shadow_log.csv")

    if os.path.exists(log_path):
        ledger = pd.read_csv(log_path)
        ledger["date"] = pd.to_datetime(ledger["date"])
    else:
        ledger = pd.DataFrame(columns=[
            "date", "track", "rank", "regime", "pick_type", "name", "cn",
            "entry_ref", "r1_day", "reason",
        ])

    existing_dates = set(ledger["date"].dt.strftime("%Y-%m-%d")) if not ledger.empty else set()

    # Determine dates to record: backfill recent `backfill_days` complete dates on first run + target_date
    all_dates = sorted(scored_all["date"].unique())
    start_dt = pd.Timestamp(target_date) - pd.Timedelta(days=backfill_days)
    cand_dates = [d for d in all_dates if start_dt <= d <= pd.Timestamp(target_date)]

    new_rows = []
    latest_champ, latest_chall = [], []
    latest_ch_reg, latest_ch_head, latest_cp_head = "", "", ""

    for dt in cand_dates:
        dstr = str(pd.Timestamp(dt).date())
        day_df = scored_all[scored_all["date"] == dt]
        if day_df.empty or dt not in mk.index:
            continue
        mk_row = mk.loc[dt]
        cp_picks, cp_head = select_top_picks(day_df, mk_row, max_picks=5)
        ch_picks, ch_reg, ch_head = select_challenger_picks(day_df, mk_row, max_picks=5)

        if dt == pd.Timestamp(target_date):
            latest_champ, latest_chall = cp_picks, ch_picks
            latest_ch_reg, latest_ch_head, latest_cp_head = ch_reg, ch_head, cp_head

        if dstr in existing_dates:
            continue
        for rank, p in enumerate(cp_picks, 1):
            r = p["row"]
            new_rows.append({
                "date": dt, "track": "champion", "rank": rank,
                "regime": str(mk_row["mkt_regime"]), "pick_type": p["pick_type"],
                "name": p["name"], "cn": cn_map.get(p["name"], p["name"]),
                "entry_ref": round(float(r["close"]), 2),
                "r1_day": round(float(r["r_1"]), 4) if pd.notna(r.get("r_1")) else np.nan,
                "reason": p["reason"],
            })
        for rank, p in enumerate(ch_picks, 1):
            r = p["row"]
            new_rows.append({
                "date": dt, "track": "challenger", "rank": rank,
                "regime": ch_reg, "pick_type": p["pick_type"],
                "name": p["name"], "cn": cn_map.get(p["name"], p["name"]),
                "entry_ref": round(float(r["close"]), 2),
                "r1_day": round(float(r["r_1"]), 4) if pd.notna(r.get("r_1")) else np.nan,
                "reason": p["reason"],
            })

    if new_rows:
        ledger = pd.concat([ledger, pd.DataFrame(new_rows)], ignore_index=True)
        ledger["date"] = pd.to_datetime(ledger["date"])
        ledger = ledger.drop_duplicates(["date", "track", "name"], keep="first").sort_values(["date", "track", "rank"]).reset_index(drop=True)
        out_log = ledger.copy()
        out_log["date"] = out_log["date"].dt.strftime("%Y-%m-%d")
        out_log.to_csv(log_path, index=False, encoding="utf-8-sig")

    # Settle realized forward returns strictly from real prices in scored_all (t+1 open -> t+1+H close, 1% sell fee)
    # Also compute mark-to-market latest return (signal close -> latest available close) for unsettled recent picks!
    px = scored_all[["name", "date", "open", "close", "raw_close"]].sort_values(["name", "date"]).copy()
    px_map = {str(nm): g.set_index("date") for nm, g in px.groupby("name", observed=True)}
    last_dt = pd.Timestamp(target_date)

    settled = []
    for _, row in ledger.iterrows():
        nm = str(row["name"])
        dt = pd.Timestamp(row["date"])
        g = px_map.get(nm)
        rec = dict(row)
        rec["ret_7d_1pct"] = np.nan
        rec["ret_10d_1pct"] = np.nan
        rec["ret_mtm"] = np.nan
        rec["peak_7_14_1pct"] = np.nan
        if g is not None and len(g):
            fut = g[g.index > dt]
            if len(fut):
                # Next-day real open entry (or entry_ref fallback)
                ent_o = float(fut["open"].iloc[0]) if pd.notna(fut["open"].iloc[0]) and float(fut["open"].iloc[0]) > 0 else float(row["entry_ref"])
                # MTM from signal close to latest available close
                last_c = float(fut["close"].iloc[-1])
                rec["ret_mtm"] = last_c / float(row["entry_ref"]) - 1.0
                # Exact 7d / 10d settled close (t+8 / t+11 from signal date, i.e., 7d / 10d after t+1 entry)
                d7 = dt + pd.Timedelta(days=8)
                d10 = dt + pd.Timedelta(days=11)
                if d7 in g.index and pd.notna(g.loc[d7, "raw_close"]):
                    rec["ret_7d_1pct"] = C.net_return_1pct(float(g.loc[d7, "raw_close"]) / ent_o - 1.0)
                if d10 in g.index and pd.notna(g.loc[d10, "raw_close"]):
                    rec["ret_10d_1pct"] = C.net_return_1pct(float(g.loc[d10, "raw_close"]) / ent_o - 1.0)
                # Peak close within [t+8, t+15] (honoring 7-day trade lock!)
                w7_14 = g[(g.index >= d7) & (g.index <= dt + pd.Timedelta(days=15))]["raw_close"].dropna()
                if len(w7_14) >= 1 and (last_dt - dt).days >= 8:
                    rec["peak_7_14_1pct"] = C.net_return_1pct(float(w7_14.max()) / ent_o - 1.0)
        settled.append(rec)

    sdf = pd.DataFrame(settled)
    dstr = str(last_dt.date())

    # Build concise Markdown scoreboard
    L = [
        f"# CS2 影子修正案 A/B 对照榜（谷歌开发版） · {dstr}",
        "",
        f"> **严格隔离原则**：现行方案（**Champion · V3 原版**）保持零改动；修正案（**Challenger · `{CHALLENGER_VERSION}`**）每天同步跑批并记录不可变快照，自动结算次日开盘买入扣 1% 费的真实 7 日 / 10 日收益，**等累计实盘数据明显跑赢现行方案再考虑替代**。",
        "",
        "### 修正案相对现行 V3 的 2 项唯一改动",
        "1. **拆分牛市过热状态**：当大盘处于多头但近 3 日已回踩降温（3 日中位 `≤+2%` 且情绪 `<25%`）时，判为 **`BULL_PULLBACK`（牛市主升回踩买点）**，解除过热锁仓并同步放行 B 榜抗跌首阳 + A 榜明星回踩（真高潮日如 `12-25` 仍严格封锁）。",
        "2. **永久过滤突发消息/掉落池余波噪点**：在 Top 5 精选中屏蔽武库突停与 12-17 掉落池轮换余波（如 `AWP 剧终`、`AK 新红浪潮` 等），把名额留给纯有机主力单品。",
        "",
        "---",
        "",
        f"## 一、累计实盘结算对比（Champion 现行 vs Challenger 修正案，截至 `{dstr}`）",
        "",
        "| 方案 | 累计推荐笔数 | 7日已结算笔数 | 7日净收益中位 / 均值 | 7日胜率 | 10日净收益中位 / 均值 | 10日胜率 | 锁仓后7-14日峰值中位 | 全部浮盈率(MTM) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for tr, label in [("champion", "**Champion（现行 V3）**"), ("challenger", "**Challenger（牛市回踩修正案）**")]:
        sub = sdf[sdf["track"] == tr]
        r7 = sub["ret_7d_1pct"].dropna()
        r10 = sub["ret_10d_1pct"].dropna()
        pk = sub["peak_7_14_1pct"].dropna()
        mtm = sub["ret_mtm"].dropna()
        s7 = f"{_pct(r7.median())} / {_pct(r7.mean())}" if len(r7) else "待结算"
        w7 = _pct((r7 > 0).mean(), False) if len(r7) else "—"
        s10 = f"{_pct(r10.median())} / {_pct(r10.mean())}" if len(r10) else "待结算"
        w10 = _pct((r10 > 0).mean(), False) if len(r10) else "—"
        spk = _pct(pk.median()) if len(pk) else "—"
        wmtm = f"{_pct((mtm > 0).mean(), False)} (均{_pct(mtm.mean())})" if len(mtm) else "—"
        L.append(f"| {label} | {len(sub)} | {len(r7)} | {s7} | {w7} | {s10} | {w10} | {spk} | {wmtm} |")

    # Also compare specifically on days where Champion & Challenger DISAGREED!
    diff_rows = []
    for dt, g in sdf.groupby("date"):
        cp_set = set(g[g["track"] == "champion"]["name"])
        ch_set = set(g[g["track"] == "challenger"]["name"])
        if cp_set != ch_set:
            diff_rows.append((dt, g[g["track"] == "champion"], g[g["track"] == "challenger"]))
    if diff_rows:
        cp_only = pd.concat([c[~c["name"].isin(h["name"])] for _, c, h in diff_rows], ignore_index=True)
        ch_only = pd.concat([h[~h["name"].isin(c["name"])] for _, c, h in diff_rows], ignore_index=True)
        L += [
            "",
            f"### 分歧日纯差异标的对比（共 {len(diff_rows)} 天存在选股差异：仅比较彼此**不同**的那部分标的）",
            "",
            "| 差异归属 | 差异笔数 | 7日已结算 | 7日净均值 / 胜率 | 全部浮盈均值(MTM) / 胜率 |",
            "|---|---:|---:|---:|---:|",
        ]
        for label, dsub in [("仅现行 V3 选中（修正案剔除）", cp_only), ("仅修正案新增（现行未放行）", ch_only)]:
            r7 = dsub["ret_7d_1pct"].dropna()
            mtm = dsub["ret_mtm"].dropna()
            s7 = f"{_pct(r7.mean())} / {_pct((r7 > 0).mean(), False)}" if len(r7) else "待结算"
            sm = f"{_pct(mtm.mean())} / {_pct((mtm > 0).mean(), False)}" if len(mtm) else "—"
            L.append(f"| {label} | {len(dsub)} | {len(r7)} | {s7} | {sm} |")

    L += [
        "",
        "---",
        "",
        f"## 二、当日（`{dstr}`）现行 vs 修正案 Top 5 并排对照",
        "",
        f"- **现行 V3 判定**：`{mk.loc[last_dt, 'mkt_regime']}` ｜ {latest_cp_head}",
        f"- **修正案判定**：**`{latest_ch_reg}`** ｜ {latest_ch_head}",
        "",
        "| 排名 | Champion 现行 V3（不动） | 现价 | Challenger 修正案（影子对照） | 现价 | 修正案买点类型 |",
        "|---:|---|---:|---|---:|---|",
    ]
    for i in range(max(len(latest_champ), len(latest_chall))):
        cp_nm = _esc(cn_map.get(latest_champ[i]["name"], latest_champ[i]["name"])) if i < len(latest_champ) else "—"
        cp_p = f"{latest_champ[i]['row']['close']:.1f}" if i < len(latest_champ) else "—"
        ch_nm = _esc(cn_map.get(latest_chall[i]["name"], latest_chall[i]["name"])) if i < len(latest_chall) else "—"
        ch_p = f"{latest_chall[i]['row']['close']:.1f}" if i < len(latest_chall) else "—"
        ch_t = latest_chall[i]["pick_type"] if i < len(latest_chall) else "—"
        L.append(f"| {i+1} | {cp_nm} | {cp_p} | **{ch_nm}** | {ch_p} | {ch_t} |")

    L.append("")
    sb_path = os.path.join(out_dir, f"{prefix}shadow_scoreboard.md")
    with open(sb_path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))
    return {"shadow_md": sb_path, "shadow_log": log_path}, "\n".join(L)
