"""Markdown, CSV, and JSON report builders for CS2 Daily Scoring System."""
import json
import os
import pandas as pd

from . import config as C


def _pct(v, sign=True):
    if v is None or pd.isna(v):
        return "—"
    return f"{v * 100:+.2f}%" if sign else f"{v * 100:.1f}%"


def _esc(s):
    return str(s).replace("|", "／").replace("\n", " ")


def select_top_picks(scored_day, mk_row, max_picks=5):
    """Distill all tables into a strict, regime-aware Top 3-5 actionable shortlist (>=200 RMB).

    Strictly causal: operates solely on same-day scored_day columns and mk_row.
    Returns (picks_list, headline_instruction).
    """
    reg = str(mk_row["mkt_regime"])
    if scored_day.empty or "is_wave_pool" not in scored_day.columns:
        return [], "当日无可用≥200元活跃数据。"

    w = scored_day[scored_day["is_wave_pool"]].copy()
    if w.empty:
        return [], "当日无满足流动性要求的≥200元标的。"

    up4_f = float(w["mkt_up4_frac"].iloc[0]) if pd.notna(w["mkt_up4_frac"].iloc[0]) else 0.0
    is_clx = bool(w["mkt_climax"].iloc[0])
    mr1 = float(w["mkt_r1_med"].iloc[0]) if pd.notna(w["mkt_r1_med"].iloc[0]) else 0.0
    breadth_turn = (up4_f >= 0.12) and (mr1 >= 0.01)

    if reg in ("BEAR_DEFENSE", "UNKNOWN") and not breadth_turn:
        return [], "熊市防御关门（0%新开仓）：所有买点仅作观察，不建议出手。"

    # Exclude sudden >40% 14d news/event gap items from shortlist
    if "max_r1_14" in w.columns:
        w = w[w["max_r1_14"].fillna(0) <= C.WAVE_NEWS_SPIKE_CAP].copy()
    if w.empty:
        return [], "过滤事件异动后当日无合适标的。"

    # Precompute cross-table membership sets for resonance tagging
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

    def _resonance_info(r):
        nm = str(r["name"])
        tags = []
        if r.get("is_wave_ign"):
            tags.append(str(r.get("wave_ign_type") or "Day-0首阳"))
        if r.get("is_wave_pre"):
            tags.append(f"Day-1潜伏#{int(r['wave_pre_rank'])}" if pd.notna(r.get("wave_pre_rank")) else "Day-1潜伏")
        if r.get("is_boll_coil_watch"):
            bw = r.get("boll_bw_prev")
            p60 = r.get("boll_bw_p60")
            bw_s = f"{bw*100:.1f}%(p={p60:.2f})" if pd.notna(bw) and pd.notna(p60) else "窄口"
            tags.append(f"BOLL贴中轨[{bw_s}]")
        if nm in core_top15:
            tags.append("核心龙头Top15")
        if nm in steady_top15:
            tags.append("稳健低乖离Top15")
        pat = str(r.get("pattern_text") or "无")
        if pat != "无":
            tags.append(f"形态:{pat}")
        return len(tags), " + ".join(tags)

    picks = []
    seen = set()

    def _add_row(r, pick_type, advice):
        nm = str(r["name"])
        if nm in seen or len(picks) >= max_picks:
            return
        seen.add(nm)
        cnt, reason = _resonance_info(r)
        picks.append({
            "row": r,
            "name": nm,
            "pick_type": pick_type,
            "resonance_cnt": cnt,
            "reason": reason,
            "advice": advice,
        })

    def _pref_key(frame, score_col):
        # Prefer core high-liquidity items & multi-table resonance alongside primary score
        f = frame.copy()
        f["_core_b"] = f["is_core"].astype(int)
        f["_res_b"] = (
            f["name"].astype(str).isin(core_top15).astype(int)
            + f["name"].astype(str).isin(steady_top15).astype(int)
            + (f["pat_cnt"] >= 1).astype(int)
        )
        return f.sort_values(["_res_b", "_core_b", score_col, "name"], ascending=[False, False, False, True])

    if is_clx or reg == "OVERHEAT":
        if is_clx:
            headline = f"情绪高潮（涨≥4%占{up4_f*100:.1f}%）+ 过热控仓：划掉整张 B 榜禁追首阳，仅轻仓低吸以下多表共振潜伏/BOLL极窄贴中轨标的（≤30%仓）。"
        else:
            headline = "大盘过热但单日未高潮：禁追高位连涨首阳，仅轻仓看以下 BOLL收口首阳 / 多表共振低吸标的（≤30%仓）。"

        # 1. If NOT single-day climax, allow fresh BOLL rising mid-band breakout first (max 2)
        if not is_clx:
            boll_ign = w[w["is_boll_mid_up"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
            for _, r in boll_ign.head(2).iterrows():
                _add_row(r, str(r["wave_ign_type"]), "轻仓跟进·BOLL低位收口首阳")

        # 2. Multi-table resonant Day-1 pre-ignition pullbacks (highest quality low-risk dips!)
        pre = w[w["is_wave_pre"]].copy()
        if not pre.empty:
            pre_s = _pref_key(pre, "wave_pre_score")
            # First take those with resonance >= 1 (core/steady/pattern)
            for _, r in pre_s[pre_s["_res_b"] >= 1].head(3).iterrows():
                _add_row(r, "🎯多表共振·回踩潜伏", "轻仓低吸·守10日支撑")

        # 3. Tight BOLL rising mid-band coil watch (especially with tight p60 <= 0.30 or pattern)
        if "is_boll_coil_watch" in w.columns:
            bw_c = w[w["is_boll_coil_watch"] & ((w["boll_bw_p60"] <= 0.35) | (w["pat_cnt"] >= 1))].sort_values(
                ["boll_bw_p60", "boll_bw_prev", "name"], ascending=[True, True, True]
            )
            for _, r in bw_c.head(2).iterrows():
                _add_row(r, "⚡BOLL极窄贴中轨", "提前埋伏·等放量首阳点火")

        # 4. Fill remaining slots (up to 5) with clean core steady + pattern items below ceiling, or remaining Day-1 top picks
        if len(picks) < max_picks:
            clean_pat = w[(w["is_core"]) & (w["pat_cnt"] >= 1) & (~w["above_ceiling"]) & (w["not_chasing"])].sort_values(
                ["leader_score", "score", "name"], ascending=[False, False, True]
            )
            for _, r in clean_pat.head(max_picks - len(picks)).iterrows():
                _add_row(r, "🛡️核心大票·低乖离形态", "未超上限·底仓稳健低吸")
        if len(picks) < max_picks and not pre.empty:
            for _, r in _pref_key(pre, "wave_pre_score").iterrows():
                _add_row(r, "Day-1 回踩潜伏", "轻仓低吸观察")
    else:
        # Healthy BULL_RIGHT / REPAIR_TRY / early breadth turn (non-climax): offensive wave window OPEN!
        headline = "健康右侧/修复窗口开放（非高潮）：优先执行以下双共振首阳与主升首阳，搭配回踩潜伏分批建仓。"
        # 1. Dual resonance BOLL + Wave Ignition (up to 2)
        dual = w[w["is_wave_ign"] & w["is_boll_mid_up"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        for _, r in dual.head(2).iterrows():
            _add_row(r, "🔥双共振·BOLL首阳", "最高优先·首阳追击")

        # 2. Top Day-0 W2+ breakout bars (up to 3 total Day-0s)
        ign_w2 = w[w["is_wave_ign"] & (w["wave_ign_type"] == "W2+_主升首阳")].sort_values(
            ["wave_ign_score", "name"], ascending=[False, True]
        )
        for _, r in ign_w2.head(3).iterrows():
            if len(picks) >= 3:
                break
            _add_row(r, "🚀W2+主升首阳", "放量首日·顺势追击")

        # 3. Remaining Day-0 BOLL or W1 breakouts (1 slot)
        ign_other = w[w["is_wave_ign"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        for _, r in ign_other.head(2).iterrows():
            if len(picks) >= 4:
                break
            _add_row(r, str(r["wave_ign_type"]), "首阳点火·择优跟进")

        # 4. Fill remaining slots with top resonant Day-1 pre-ignition pullbacks
        pre = w[w["is_wave_pre"]].copy()
        if not pre.empty and len(picks) < max_picks:
            for _, r in _pref_key(pre, "wave_pre_score").iterrows():
                _add_row(r, "🎯起爆前夜·回踩潜伏", "低吸埋伏·等次日点火")

    return picks, headline


def build_daily_report(scored_day, mk_row, asof_date, cn_map=None, live_meta=None):
    """Render concise, actionable Chinese Markdown daily (or live intraday) scoring report."""
    cn_map = cn_map or {}
    reg = str(mk_row["mkt_regime"])
    meta = C.REGIME_META.get(reg, C.REGIME_META["UNKNOWN"])
    dstr = str(pd.Timestamp(asof_date).date())
    is_live = live_meta is not None

    if is_live:
        ts_str = live_meta.get("scan_time", dstr)
        mode = live_meta.get("mode", "fast")
        n_q = int(live_meta.get("quoted_count", 0))
        n_ref = int(live_meta.get("refined_kline_count", 0))
        fallback_note = live_meta.get("note", "")
        L = [
            f"# CS2 盘中实时扫描报告（{C.EDITION} · 未收盘） · {ts_str}",
            "",
            f"> ⚡ **实时盘中模式（`--live --live-mode {mode}`）**：基于 `{dstr}` 盘中最新行情即时计算（**未收盘，不写入历史日K与收盘归档**）。",
            f"> 实时报价刷新：**{n_q}** 件 ｜ 实盘日K精校（真实盘中高低影线）：**{n_ref}** 件 ｜ 可评分活跃饰品：**{len(scored_day)}** 件。"
            + (f" ｜ 备注：{fallback_note}" if fallback_note else ""),
            "",
        ]
    else:
        L = [
            f"# CS2 日线每日打分报告（{C.EDITION}） · {dstr}",
            "",
            f"版本：**{C.EDITION}** (`{C.VERSION}`) ｜ 严格因果（仅用 `{dstr}` 及以前完整日 K）｜ 可评分活跃饰品：**{len(scored_day)}** 件（近14日平价≤35%、价格≥20元）。",
            "",
        ]

    def _display_name(nm):
        return cn_map.get(str(nm), str(nm))

    # Section 0: 30-Second Actionable Top 3-5 Shortlist (right at the top!)
    top_picks, pick_headline = select_top_picks(scored_day, mk_row, max_picks=5)
    L += [
        "## 零、今日 30 秒精选行动清单（自动交叉筛选，仅看这 3～5 只）",
        "",
        f"> **今日结论**：{pick_headline}",
        "",
    ]
    if not top_picks:
        L.append("_今日无建议新开仓标的，下方各表仅作观察参考。_")
    else:
        L += [
            "| 序号 | 买点类型 | 饰品（≥200元） | 现价 | 参考上限 | 止损参考 | 共振依据（命中哪些表/形态） | 操作建议 |"
            + (" 在售数 |" if is_live else ""),
            "|---:|---|---|---:|---:|---:|---|---|" + ("---:|" if is_live else ""),
        ]
        for idx, p in enumerate(top_picks, 1):
            r = p["row"]
            extra = ""
            if is_live:
                sc_v = f"{int(r['live_sell_count'])}" if pd.notna(r.get("live_sell_count")) else "—"
                extra = f" {sc_v} |"
            L.append(
                f"| **{idx}** | {p['pick_type']} | **{_esc(_display_name(r['name']))}** | {r['close']:.1f} | "
                f"{r['entry_ceiling']:.1f} | {r['stop_ref']:.1f} | {_esc(p['reason'])} | {p['advice']} |{extra}"
            )
    L.append("")

    L += [
        "## 一、大盘环境闸门（能不能买、控多大仓）",
        "",
        f"- **市场状态**：**{meta['cn']}**（`{reg}` / 权限：`{meta['gate']}`）",
        f"- **建议仓位与节奏**：{meta['position_hint']}",
        (
            f"- **全市场等权指标**：站上 MA30 **{_pct(mk_row['above_ma30'], False)}** ｜ "
            f"站上 MA60 **{_pct(mk_row['above_ma60'], False)}** ｜ 站上 MA90 **{_pct(mk_row['above_ma90'], False)}** ｜ "
            f"7日上涨占比 **{_pct(mk_row['breadth7'], False)}**"
        ),
        (
            f"- **指数动量与乖离**：7日 **{_pct(mk_row['mkt_r_7'])}** / 14日 **{_pct(mk_row['mkt_r_14'])}** / "
            f"30日 **{_pct(mk_row['mkt_r_30'])}** ｜ 偏离 MA30 **{_pct(mk_row['mkt_ma30_dev'])}** ｜ "
            f"MA30 5日斜率 **{_pct(mk_row['mkt_ma30_slope5'])}** ｜ 距90日高 **{_pct(mk_row['mkt_dd_90'])}**"
        ),
    ]
    if pd.notna(mk_row.get("broad_close")):
        L.append(
            f"- **SteamDT 官方大盘对照**：收盘 **{mk_row['broad_close']:.2f}** ｜ "
            f"MA30 `{mk_row['broad_ma30']:.2f}` / MA60 `{mk_row['broad_ma60']:.2f}` / "
            f"MA90 `{mk_row['broad_ma90']:.2f}` / MA120 `{mk_row['broad_ma120']:.2f}` ｜ "
            f"偏离 MA30 **{_pct(mk_row['broad_ma30_dev'])}**"
        )

    # Summary distribution
    grade_counts = scored_day["grade"].value_counts().to_dict()
    action_counts = scored_day["action"].value_counts().to_dict()
    L += [
        "",
        "### 当日评级分布",
        " · ".join(f"**{g}级**：{grade_counts.get(g, 0)}件" for g in ("S", "A", "B", "C", "D")),
        "",
        "### 当日操作分类",
        " · ".join(f"{k}：{v}件" for k, v in action_counts.items()),
        "",
    ]

    # Section 1.5 (Track W): >=200 RMB Wave-Ignition Dual Radar (Day -1 Pre-Ignition & Day 0 Breakout)
    w_pool = scored_day[scored_day["is_wave_pool"]].copy() if "is_wave_pool" in scored_day.columns else pd.DataFrame()
    if not w_pool.empty:
        up4_f = float(w_pool["mkt_up4_frac"].iloc[0]) if pd.notna(w_pool["mkt_up4_frac"].iloc[0]) else 0.0
        mr3 = float(w_pool["mkt_r3_med"].iloc[0]) if pd.notna(w_pool["mkt_r3_med"].iloc[0]) else 0.0
        is_clx = bool(w_pool["mkt_climax"].iloc[0])
        clx_tag = "⚠️ 情绪高潮（严禁无脑追阳，等分歧/只低吸）" if is_clx else "✅ 非高潮窗口（波段结构健康）"
        L += [
            f"## 一·五、≥200元波段起爆双雷达（共 {len(w_pool)} 件高流动≥200元饰品）",
            "",
            f"- **情绪温度计**：当日涨幅≥4%占比 **{up4_f*100:.1f}%** ｜ 200元池3日中位 **{_pct(mr3)}** ｜ 状态：**{clx_tag}**",
            "- **自动防事件噪声**：单日暴涨 >30% 自动排除在首阳追击外（过滤武库突停等一次性消息缺口），专注有机波段行情。",
            "",
            "### A. 起爆前夜潜伏榜 Top 10（Day -1 · 强势龙头回踩 MA7 + 抬高底，等次日点火）",
            "",
        ]
        w_pre = w_pool[w_pool["is_wave_pre"]].sort_values(["wave_pre_score", "name"], ascending=[False, True])
        if w_pre.empty:
            L.append("_当日无满足“强势抬高底+回踩蓄势”条件的≥200元潜伏标的。_")
        else:
            L += [
                "| 排名 | 饰品 | 潜伏分 | 收盘/现价 | 1日% | 3日% | 14日超额 | 偏离MA7 | 传统形态 | 波段指令 |"
                + (" 在售数 | 行情源 |" if is_live else ""),
                "|---:|---|---:|---:|---:|---:|---:|---:|---|---|"
                + ("---:|---|" if is_live else ""),
            ]
            for rank, (_, r) in enumerate(w_pre.head(10).iterrows(), 1):
                extra = ""
                if is_live:
                    sc_v = f"{int(r['live_sell_count'])}" if pd.notna(r.get("live_sell_count")) else "—"
                    src_v = str(r.get("live_bar_source") or "—")
                    extra = f" {sc_v} | {src_v} |"
                L.append(
                    f"| {rank} | {_esc(_display_name(r['name']))} | **{r['wave_pre_score']:.1f}** | {r['close']:.1f} | "
                    f"{_pct(r['r_1'])} | {_pct(r['r_3'])} | {_pct(r['rs_14'])} | {_pct(r['ma7_dev'])} | "
                    f"{_esc(r['pattern_text'])} | {r['wave_action']} |{extra}"
                )

        L += [
            "",
            "### B. 放量大拉首日追击榜 Top 12（Day 0 · 含主升首阳 + BOLL收口中轨向上首阳 + 双共振）",
            "",
        ]
        w_ign = w_pool[w_pool["is_wave_ign"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        if w_ign.empty:
            L.append("_当日无满足“洗盘首阳”或“BOLL收口中轨首阳”条件的≥200元点火标的。_")
        else:
            L += [
                "| 排名 | 类型 | 饰品 | 首阳分 | 收盘/现价 | 当日% | 前3日% | 光头度 | 振幅/ATR | BOLL带宽 | 传统形态 | 波段指令 |"
                + (" 在售数 | 行情源 |" if is_live else ""),
                "|---:|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|"
                + ("---:|---|" if is_live else ""),
            ]
            for rank, (_, r) in enumerate(w_ign.head(12).iterrows(), 1):
                bw_s = f"{r['boll_bw_prev']*100:.1f}%" if pd.notna(r.get("boll_bw_prev")) else "—"
                extra = ""
                if is_live:
                    sc_v = f"{int(r['live_sell_count'])}" if pd.notna(r.get("live_sell_count")) else "—"
                    src_v = str(r.get("live_bar_source") or "—")
                    extra = f" {sc_v} | {src_v} |"
                L.append(
                    f"| {rank} | {r['wave_ign_type']} | {_esc(_display_name(r['name']))} | **{r['wave_ign_score']:.1f}** | "
                    f"{r['close']:.1f} | **{_pct(r['r_1'])}** | {_pct(r['prev_r3'])} | {r['close_pos']:.2f} | "
                    f"{r['rng_vs_atr']:.2f}x | {bw_s} | {_esc(r['pattern_text'])} | {r['wave_action']} |{extra}"
                )

        # Subsection C: BOLL Squeeze + Rising Mid-Band Pre-Breakout Watchlist
        if "is_boll_coil_watch" in w_pool.columns:
            b_watch = w_pool[w_pool["is_boll_coil_watch"]].sort_values(
                ["boll_bw_p60", "boll_bw_prev", "name"], ascending=[True, True, True]
            )
            L += [
                "",
                "### C. BOLL 收口贴中轨蓄势观察 Top 10（中轨向上 + 极窄带宽踩在中轨上，等放量首阳点火）",
                "",
            ]
            if b_watch.empty:
                L.append("_当日无满足“BOLL收口+中轨向上+贴中轨蓄势”的≥200元标的。_")
            else:
                L += [
                    "| 排名 | 饰品 | 现价 | 1日% | 偏离中轨 | 带宽(60日分位) | 14日% | 传统形态 | 状态 |",
                    "|---:|---|---:|---:|---:|---:|---:|---|---|",
                ]
                for rank, (_, r) in enumerate(b_watch.head(10).iterrows(), 1):
                    bw_txt = f"{r['boll_bw_prev']*100:.1f}% (`p={r['boll_bw_p60']:.2f}`)" if pd.notna(r.get("boll_bw_p60")) else "—"
                    L.append(
                        f"| {rank} | {_esc(_display_name(r['name']))} | {r['close']:.1f} | {_pct(r['r_1'])} | "
                        f"{_pct(r['ma20_dev'])} | {bw_txt} | {_pct(r['r_14'])} | {_esc(r['pattern_text'])} | {r['wave_action']} |"
                    )
        L.append("")

    # Section 2 (Track B): Core High-Liquidity Leader Momentum & Consolidation Top 15
    core_day = scored_day[scored_day["is_core"] & scored_day["leader_score"].notna()].copy()
    L += [
        f"## 二、核心高流动性龙头蓄势榜 Top 15（Track B · 主战枪/主流手枪/手套，共 {len(core_day)} 件）",
        "",
        "聚焦高流动性核心池（价格≥50元、近14日平价≤15%），结合中长期龙头趋势 + 3日短线冷却/波动收敛 + 传统形态点火，专为右侧行情捕捉核心主线龙头。",
        "",
    ]
    if not meta["allow_new_entry"]:
        L.append("> 当前大盘处于 **熊市防御（CLOSED）**，系统关闭新开仓，以下仅作核心龙头先锋观察。")
        L.append("")
    if core_day.empty:
        L.append("_当日无满足核心高流动性池条件的标的。_")
    else:
        L += [
            "| 排名 | 评级 | 饰品 | 龙头分 | 稳健分 | 收盘价 | 10日支撑 | 14日% | 3日% | 传统买点 | 分项(趋/板/冷/弹/形/扣) | 建议状态 |",
            "|---:|:---:|---|---:|---:|---:|---:|---:|---:|---|---|---|",
        ]
        for rank, (_, r) in enumerate(core_day.sort_values(["leader_score", "score", "name"], ascending=[False, False, True]).head(15).iterrows(), 1):
            lparts = f"{r['leader_pts_trend']:.0f}/{r['leader_pts_sector']:.0f}/{r['leader_pts_cooling']:.0f}/{r['leader_pts_elasticity']:.0f}/{r['leader_pts_pattern']:.0f}/-{r['leader_pts_penalty']:.0f}"
            L.append(
                f"| {rank} | **{r['leader_grade']}** | {_esc(_display_name(r['name']))} | **{r['leader_score']:.1f}** | {r['score']:.1f} | "
                f"{r['close']:.2f} | {r['support10']:.2f} | {_pct(r['r_14'])} | {_pct(r['r_3'])} | "
                f"{_esc(r['pattern_text'])} | `{lparts}` | {r['leader_action']} |"
            )

    # Section 3 (Track C): Core Pool Traditional 4-Pattern Ignition Top 15
    L += [
        "",
        "## 三、核心池传统四类买点点火榜 Top 15（升级版每日扫盘）",
        "",
        "保留您牛市验证过的四类传统形态（双金叉、均线合一、单针承接、上影吞没），限定在高流动性核心池内按「龙头分」排序，兼顾底部起爆先锋与强势中继。",
        "",
    ]
    core_pat = core_day[core_day["pat_cnt"] >= 1].sort_values(
        ["leader_score", "pat_cnt", "name"], ascending=[False, False, True]
    )
    if core_pat.empty:
        L.append("_当日核心高流动性池无传统四类买点触发。_")
    else:
        L += [
            "| 排名 | 评级 | 饰品 | 龙头分 | 形态 | 收盘价 | 90日位置 | 14日% | 3日% | 建议状态 |",
            "|---:|:---:|---|---:|---|---:|---:|---:|---:|---|",
        ]
        for rank, (_, r) in enumerate(core_pat.head(15).iterrows(), 1):
            p90 = f"{r['pos_90']*100:.0f}%" if pd.notna(r.get("pos_90")) else "—"
            L.append(
                f"| {rank} | **{r['leader_grade']}** | {_esc(_display_name(r['name']))} | **{r['leader_score']:.1f}** | "
                f"{_esc(r['pattern_text'])} | {r['close']:.2f} | {p90} | "
                f"{_pct(r['r_14'])} | {_pct(r['r_3'])} | {r['leader_action']} |"
            )

    # Section 4 (Track A): Actionable Low-Chasing Steady Pullback Top 15
    L += [
        "",
        "## 四、全池稳健低乖离回踩榜 Top 15（Track A · 低回撤防守/二买）",
        "",
    ]
    clean_pool = scored_day[(~scored_day["above_ceiling"]) & (scored_day["not_chasing"])].sort_values(
        ["score", "pts_pattern", "name"], ascending=[False, False, True]
    )
    if clean_pool.empty:
        L.append("_当日无满足“未超上限且非追高”条件的标的，请等待回踩。_")
    else:
        L += [
            "| 排名 | 评级 | 饰品 | 稳健分 | 收盘价 | 参考支撑 | 入场上限 | 止损参考 | 14日% | 7日反弹% | 传统买点 | 建议状态 |",
            "|---:|:---:|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
        ]
        for rank, (_, r) in enumerate(clean_pool.head(15).iterrows(), 1):
            L.append(
                f"| {rank} | **{r['grade']}** | {_esc(_display_name(r['name']))} | **{r['score']:.1f}** | "
                f"{r['close']:.2f} | {r['support10']:.2f} | {r['entry_ceiling']:.2f} | {r['stop_ref']:.2f} | "
                f"{_pct(r['r_14'])} | {_pct(r['up_7'])} | {_esc(r['pattern_text'])} | {r['action']} |"
            )

    # Section 5: Sector Ranking
    L += ["", "## 五、当日强势板块 Top 10（样本≥5件）", ""]
    sec = (
        scored_day.groupby("family")
        .agg(n=("name", "size"), med_score=("score", "median"), med_r14=("r_14", "median"), med_r7=("r_7", "median"))
        .reset_index()
    )
    sec = sec[sec["n"] >= 5].sort_values(["med_score", "med_r14"], ascending=[False, False]).head(10)
    L += ["| 板块 | 样本数 | 评分中位数 | 14日涨幅中位 | 7日涨幅中位 |", "|---|---:|---:|---:|---:|"]
    for _, s in sec.iterrows():
        L.append(f"| {_esc(s['family'])} | {int(s['n'])} | {s['med_score']:.1f} | {_pct(s['med_r14'])} | {_pct(s['med_r7'])} |")

    L += [
        "",
        "## 六、评分公式与风控边界",
        "",
        "- **总分（0–100）** = 趋势动量 + 板块共振 + 位置反追高 + 波动风控 + 传统买点加分 − 追高/异常波动扣分（最多扣15分）。",
        "- **多头/修复/过热权重**：趋势 32 + 板块 18 + 位置反追高 25 + 波动收敛 15 + 传统形态 10；**熊市防御权重**：趋势 18 + 板块 12 + 位置 32 + 波动 32 + 形态 6（且关闭新买点）。",
        "- **实盘边界**：纯日线 OHLC 评分不含实时在售量与求购厚度，实盘下单前务必在悠悠/FP 核对在售挂单抛压、求购承接与 7 天冷却期风险。",
        "",
    ]
    return "\n".join(L)


def build_short_summary(scored_day, mk_row, asof_date, cn_map=None, live_meta=None):
    """Build compact text summary for push notifications (Telegram / ServerChan / Webhook)."""
    cn_map = cn_map or {}
    reg = str(mk_row["mkt_regime"])
    meta = C.REGIME_META.get(reg, C.REGIME_META["UNKNOWN"])
    dstr = str(pd.Timestamp(asof_date).date())
    header = (
        f"【CS2实时扫描·{C.EDITION}】{live_meta.get('scan_time', dstr)} (盘中未收盘/{live_meta.get('mode', 'fast')})"
        if live_meta is not None
        else f"【CS2日线打分·{C.EDITION}】{dstr}"
    )
    lines = [
        header,
        f"大盘闸门：{meta['cn']}（{meta['gate']}）",
        f"建议仓位：{meta['position_hint']}",
        f"站上MA30 {_pct(mk_row['above_ma30'], False)} | 偏离MA30 {_pct(mk_row['mkt_ma30_dev'])} | 14日 {_pct(mk_row['mkt_r_14'])}",
    ]
    if pd.notna(mk_row.get("broad_close")):
        lines.append(f"SteamDT大盘：{mk_row['broad_close']:.2f}（MA120 {mk_row['broad_ma120']:.2f}）")
    top_picks, pick_headline = select_top_picks(scored_day, mk_row, max_picks=5)
    lines.append(f"今日30秒精选：{pick_headline}")
    if top_picks:
        for i, p in enumerate(top_picks, 1):
            r = p["row"]
            nm = cn_map.get(str(r["name"]), str(r["name"]))
            lines.append(f"{i}. [{p['pick_type']}] {nm} 现价{r['close']:.0f}/上限{r['entry_ceiling']:.0f} ({p['reason']})")
    else:
        lines.append("（今日无建议开仓标的）")
    return "\n".join(lines)


def build_validation_report(val_dict):
    """Render comprehensive Markdown validation report."""
    L = [
        f"# CS2 日线打分系统验证报告（{C.EDITION} · `{val_dict['version']}`）",
        "",
        "验证口径：严格因果点时清洗（无未来函数、无插值）；次日（`t+1`）真实日 K 收盘入场，固定持有 `H` 个自然日后真实收盘退出；去重口径按同饰品 `H+1` 日冷却不重叠；同时披露 **1% 卖出费（悠悠/Buff 口径）** 与 **2.5% 手续费 + 双边 0.5% 滑点（保守口径）**。",
        "",
    ]
    for h_str, h in val_dict["horizons"].items():
        L += [
            f"## 持有周期 H = {h_str} 天（覆盖 {h['days']} 个交易日，{h['samples']:,} 样本）",
            "",
            f"- **日均横截面 RankIC**：**{h['rank_ic']:+.4f}** ｜ **RankIR**：**{h['rank_ir']:+.3f}** ｜ **IC > 0 胜率**：**{_pct(h['ic_positive_rate'], False)}**",
            f"- **五分位严格单调性**：跑赢市场中位严格递增 = **{h['monotonic_beat_mkt']}** ｜ 毛收益中位严格递增 = **{h['monotonic_gross_ret']}**",
            "- **分季度 RankIC**：" + " ｜ ".join(f"`{q['quarter']}`: **{q['rank_ic']:+.4f}** ({q['days']}日)" for q in h["quarterly"]),
            "",
            "### 1. 每日五分位单调性检验（Q1 最低分 → Q5 最高分）",
            "",
            "| 分组 | 样本数 | 评分中位 | 毛收益中位 | 扣1%费中位 | 扣1%胜率 | 跑赢当日中位 | 14日最大回撤中位(MAE) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for q in h["quintiles"]:
            L.append(
                f"| **{q['quintile']}** | {q['n']:,} | {q['score_med']:.1f} | {_pct(q['gross_med'])} | "
                f"{_pct(q['net1_med'])} | {_pct(q['win1'], False)} | **{_pct(q['beat_mkt'], False)}** | {_pct(q['mae14_med'])} |"
            )

        L += [
            "",
            "### 2. 分市场环境检验（全市场基准 vs Top10% vs 去重每日 Top5）",
            "",
            "| 市场环境 | 天数 | 基准扣1%中位 | Top10%扣1%中位 | Top10%跑赢中位 | 去重Top5笔数 | Top5扣1%中位 | Top5扣1%均值 | Top5扣1%胜率 | Top5保守3.5%中位 |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in h["regimes"]:
            L.append(
                f"| {r['regime_cn']} (`{r['regime']}`) | {r['days']} | {_pct(r['base_net1_med'])} | "
                f"{_pct(r['d10_net1_med'])} | **{_pct(r['d10_beat_mkt'], False)}** | {r['top5_n']} | "
                f"**{_pct(r['top5_net1_med'])}** | **{_pct(r['top5_net1_mean'])}** | {_pct(r['top5_win1'], False)} | {_pct(r['top5_net35_med'])} |"
            )

        L += [
            "",
            "### 3. 对原版传统四类买点（均线合一 / 双金叉 / 单针承接 / 上影吞没）的升级效果（右侧+修复期）",
            "",
            "| 方案 | 样本数 | 扣1%中位 | 扣1%均值 | 扣1%胜率 | 跑赢当日中位 | 14日MAE中位 |",
            "|---|---:|---:|---:|---:|---:|---:|",
        ]
        for u in h["traditional_upgrade"]:
            L.append(
                f"| {u['label']} | {u['n']:,} | {_pct(u['net1_med'])} | {_pct(u['net1_mean'])} | "
                f"{_pct(u['win1'], False)} | **{_pct(u['beat_mkt'], False)}** | {_pct(u['mae14_med'])} |"
            )

        lt = h.get("leader_track") or {}
        if lt.get("regimes"):
            L += [
                "",
                f"### 4. Track B 核心高流动性龙头分检验（放行期五分位严格单调 = **{lt.get('monotonic_beat_mkt_active')}**）",
                "",
                "| 市场环境 | 天数 | 核心池RankIC | 核心基准扣1% | 去重Top5笔数 | Top5扣1%中位 | Top5扣1%均值 | Top5扣1%胜率 | Top5跑赢中位 |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
            for lr in lt["regimes"]:
                ic_s = f"{lr['rank_ic']:+.4f}" if lr["rank_ic"] is not None else "—"
                L.append(
                    f"| {lr['regime_cn']} (`{lr['regime']}`) | {lr['days']} | **{ic_s}** | {_pct(lr['base_net1_med'])} | "
                    f"{lr['top5_n']} | **{_pct(lr['top5_net1_med'])}** | **{_pct(lr['top5_net1_mean'])}** | "
                    f"{_pct(lr['top5_win1'], False)} | **{_pct(lr['top5_beat_mkt'], False)}** |"
                )
        L.append("")
    return "\n".join(L)


def export_outputs(out_dir, scored_day, mk_row, asof_date, cn_map=None, val_dict=None, prefix="", archive=False, live_meta=None):
    os.makedirs(out_dir, exist_ok=True)
    cn_map = cn_map or {}
    dstr = str(pd.Timestamp(asof_date).date())
    is_live = live_meta is not None
    kind = "live" if is_live else "daily"

    # CSV
    out_df = scored_day.sort_values(["score", "name"], ascending=[False, True]).copy()
    out_df.insert(0, "cn", out_df["name"].astype(str).map(lambda x: cn_map.get(x, x)))
    cols = [
        "date", "is_wave_pool", "is_wave_pre", "wave_pre_score", "wave_pre_rank",
        "is_wave_ign", "is_boll_mid_up", "is_boll_coil_watch", "wave_ign_type", "wave_ign_score", "wave_ign_rank", "wave_action",
        "boll_bw_prev", "boll_bw_p60",
        "live_sell_count", "live_bid_price", "live_quote_time", "live_bar_source",
        "is_core", "leader_grade", "leader_score", "leader_rank", "leader_action",
        "grade", "score", "score_pct", "action", "cn", "name", "cat", "family",
        "close", "support10", "entry_ceiling", "stop_ref", "above_ceiling", "not_chasing",
        "pattern_text", "pat_cnt", "r_1", "r_3", "prev_r3", "r_7", "r_14", "r_30", "rs_14",
        "close_pos", "rng_vs_atr", "higher_low", "break5", "break10", "mkt_up4_frac", "mkt_climax",
        "up_7", "ma7_dev", "ma30_dev", "pos_90",
        "sector_r14", "atr14", "vol_ratio", "dsh_30",
        "leader_pts_trend", "leader_pts_sector", "leader_pts_cooling", "leader_pts_elasticity", "leader_pts_pattern", "leader_pts_penalty",
        "pts_trend", "pts_sector", "pts_position", "pts_volatility", "pts_pattern", "pts_penalty",
        "mkt_regime",
    ]
    export_cols = [c for c in cols if c in out_df.columns]
    csv_path = os.path.join(out_dir, f"{prefix}{kind}_scores.csv")
    out_df[export_cols].to_csv(csv_path, index=False, encoding="utf-8-sig")

    # Markdown report
    md_path = os.path.join(out_dir, f"{prefix}{kind}_score_report.md")
    md_text = build_daily_report(scored_day, mk_row, asof_date, cn_map=cn_map, live_meta=live_meta)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(md_text)

    # JSON summary
    json_path = os.path.join(out_dir, f"{prefix}{kind}_scores.json")
    top_picks, pick_headline = select_top_picks(scored_day, mk_row, max_picks=5)
    payload = {
        "edition": C.EDITION,
        "version": C.VERSION,
        "mode": kind,
        "live_meta": live_meta,
        "asof": dstr,
        "market_regime": str(mk_row["mkt_regime"]),
        "regime_meta": C.REGIME_META.get(str(mk_row["mkt_regime"]), {}),
        "market_metrics": {
            k: (None if pd.isna(v) else round(float(v), 4))
            for k, v in mk_row.items()
            if k != "mkt_regime" and not isinstance(v, str)
        },
        "scored_count": int(len(out_df)),
        "top5_headline": pick_headline,
        "top5_actionable": [
            {
                "pick_type": p["pick_type"],
                "cn": cn_map.get(p["name"], p["name"]),
                "name": p["name"],
                "close": round(float(p["row"]["close"]), 2),
                "entry_ceiling": round(float(p["row"]["entry_ceiling"]), 2),
                "stop_ref": round(float(p["row"]["stop_ref"]), 2),
                "reason": p["reason"],
                "advice": p["advice"],
            }
            for p in top_picks
        ],
        "wave_pre_top10": out_df[out_df["is_wave_pre"]].sort_values(["wave_pre_score", "name"], ascending=[False, True]).head(10)[export_cols].assign(
            date=lambda d: d["date"].astype(str)
        ).to_dict(orient="records") if "is_wave_pre" in out_df.columns else [],
        "wave_ign_top10": out_df[out_df["is_wave_ign"]].sort_values(["wave_ign_score", "name"], ascending=[False, True]).head(10)[export_cols].assign(
            date=lambda d: d["date"].astype(str)
        ).to_dict(orient="records") if "is_wave_ign" in out_df.columns else [],
        "top20_low_chase": out_df[(~out_df["above_ceiling"]) & (out_df["not_chasing"])].head(20)[export_cols].assign(
            date=lambda d: d["date"].astype(str)
        ).to_dict(orient="records"),
        "top20_overall": out_df.head(20)[export_cols].assign(date=lambda d: d["date"].astype(str)).to_dict(orient="records"),
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    paths = {"csv": csv_path, "md": md_path, "json": json_path}

    # Optional immutable daily history archive (NEVER archives incomplete live scans!)
    if archive and not is_live:
        hist_dir = os.path.join(out_dir, "history")
        os.makedirs(hist_dir, exist_ok=True)
        hist_csv = os.path.join(hist_dir, f"{prefix}daily_scores_{dstr}.csv")
        hist_md = os.path.join(hist_dir, f"{prefix}daily_score_{dstr}.md")
        if not os.path.exists(hist_csv):
            out_df[export_cols].to_csv(hist_csv, index=False, encoding="utf-8-sig")
        if not os.path.exists(hist_md):
            with open(hist_md, "w", encoding="utf-8") as f:
                f.write(md_text)
        paths["history_csv"] = hist_csv
        paths["history_md"] = hist_md

    if val_dict is not None:
        val_md_path = os.path.join(out_dir, f"{prefix}validation_report.md")
        with open(val_md_path, "w", encoding="utf-8") as f:
            f.write(build_validation_report(val_dict))
        val_json_path = os.path.join(out_dir, f"{prefix}validation_metrics.json")
        with open(val_json_path, "w", encoding="utf-8") as f:
            json.dump(val_dict, f, ensure_ascii=False, indent=2)
        paths["validation_md"] = val_md_path
        paths["validation_json"] = val_json_path

    return paths, md_text
