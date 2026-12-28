"""CLI entry point for CS2 Daily Scoring System (谷歌开发版) with optional --live intraday scanner."""
import argparse
import os
import pandas as pd

from cs2_scorer import config as C
from cs2_scorer.loader import load_universe, load_bars, load_broad_kline, load_cn_names, usable_bars, clean_bars
from cs2_scorer.scoring import build_daily_features, score_universe
from cs2_scorer.validation import run_validation
from cs2_scorer.report import export_outputs, build_short_summary
from cs2_scorer.notify import send_notification
from cs2_scorer import live as L
from cs2_scorer.shadow import run_shadow_ab


def _select_live_candidates(scored_day, max_n=30):
    """Select top wave + core leader candidates for exact intraday OHLC refinement (hybrid mode)."""
    picks = []
    if "is_wave_ign" in scored_day.columns:
        ign = scored_day[scored_day["is_wave_ign"]].sort_values(["wave_ign_score", "name"], ascending=[False, True])
        picks.extend(ign["name"].astype(str).head(15).tolist())
    if "is_wave_pre" in scored_day.columns:
        pre = scored_day[scored_day["is_wave_pre"]].sort_values(["wave_pre_score", "name"], ascending=[False, True])
        picks.extend(pre["name"].astype(str).head(15).tolist())
    if "is_core" in scored_day.columns:
        core = scored_day[scored_day["is_core"] & scored_day["leader_score"].notna()].sort_values(
            ["leader_score", "name"], ascending=[False, True]
        )
        picks.extend(core["name"].astype(str).head(10).tolist())
    return list(dict.fromkeys(picks))[:max_n]


def _run_live_pipeline(bars, uni, broad, out_dir, live_mode, live_scope, refine_n):
    """Fetch realtime intraday quotes/K-lines (without modifying data/bars/) and return live-scored outputs."""
    now = L.now_cst()
    today_ts = L.today_cst_ts(now)
    api_key = L.get_api_key()
    quotes = {}
    refined_names = set()
    notes = []
    eff_mode = live_mode

    if eff_mode != "local" and not api_key:
        eff_mode = "local"
        notes.append("未检测到 STEAMDT_API_KEY，已自动降级为 local 本地盘中暂存K线模式")
        print(f"⚠️ {notes[-1]}", flush=True)

    # Determine target universe names for live refresh
    all_names = uni["name"].astype(str).tolist()
    if live_scope == "wave":
        # Focus on active liquid >=180 RMB pool (~460 items = only 5 price/batch calls!)
        recent = bars[bars["date"] >= (bars["date"].max() - pd.Timedelta(days=14))]
        last_prices = recent.sort_values("date").groupby("name")["close"].last()
        flat_r = recent.assign(_f=(recent["high"] == recent["low"]).astype(float)).groupby("name")["_f"].mean()
        target_names = [
            n for n in all_names
            if float(last_prices.get(n, 0.0)) >= 180.0 and float(flat_r.get(n, 1.0)) <= 0.15
        ]
        if not target_names:
            target_names = all_names
    else:
        target_names = all_names

    live_bars = bars.copy()
    live_broad = broad

    if eff_mode in ("fast", "hybrid"):
        print(f"⚡ 实时扫描 ({eff_mode})：拉取 SteamDT 大盘实时K线 + {len(target_names)} 件饰品批量最新价...", flush=True)
        live_broad, b_err = L.fetch_live_broad_kline(api_key, existing_broad=broad)
        if b_err:
            notes.append(f"大盘实时K线跳过({b_err})")
        quotes, q_errs = L.fetch_price_batch(target_names, api_key)
        if q_errs:
            notes.append(f"部分批次异常({len(q_errs)}批)")
        live_bars, n_over = L.overlay_live_quotes_to_bars(live_bars, quotes, today_ts, cache_dir=out_dir)
        print(f"  -> 实时价格已覆盖 {n_over} 件（当前日期 {today_ts.date()}）", flush=True)
    elif eff_mode == "kline":
        print(f"⚡ 实时扫描 (kline)：拉取 SteamDT 大盘 + {len(target_names)} 件精确盘中日K...", flush=True)
        live_broad, b_err = L.fetch_live_broad_kline(api_key, existing_broad=broad)
        if b_err:
            notes.append(f"大盘实时K线跳过({b_err})")
        kdf, k_errs = L.fetch_item_klines(target_names, api_key)
        if k_errs:
            notes.append(f"K线部分失败({len(k_errs)}件)")
        live_bars, n_today = L.overlay_exact_klines_to_bars(live_bars, kdf, today_ts)
        refined_names = set(kdf["name"].astype(str).unique()) if not kdf.empty else set()
        print(f"  -> 精确盘中日K已更新 {len(refined_names)} 件（当日有效 {n_today} 件）", flush=True)

    # First scoring pass (include incomplete today bar!)
    df = usable_bars(live_bars, uni, drop_incomplete=False)
    clean = clean_bars(df)
    feat, mk = build_daily_features(clean, broad_df=live_broad, include_labels=False)
    scored = score_universe(feat)
    if scored.empty:
        raise SystemExit("No scorable items found in live mode.")

    target_date = scored["date"].max()
    scored_day = scored[scored["date"] == target_date].copy()

    # Hybrid pass 2: refine top candidates with exact SteamDT intraday OHLC (real upper/lower wicks!)
    if eff_mode == "hybrid" and api_key:
        cands = _select_live_candidates(scored_day, max_n=refine_n)
        if cands:
            print(f"🔎 Hybrid 精校：对 Top {len(cands)} 候选拉取 SteamDT 真实盘中 OHLC 日K...", flush=True)
            kdf, k_errs = L.fetch_item_klines(cands, api_key)
            if k_errs:
                notes.append(f"精校部分跳过({len(k_errs)}件)")
            if not kdf.empty:
                live_bars, _ = L.overlay_exact_klines_to_bars(live_bars, kdf, today_ts)
                refined_names = set(kdf["name"].astype(str).unique())
                df = usable_bars(live_bars, uni, drop_incomplete=False)
                clean = clean_bars(df)
                feat, mk = build_daily_features(clean, broad_df=live_broad, include_labels=False)
                scored = score_universe(feat)
                target_date = scored["date"].max()
                scored_day = scored[scored["date"] == target_date].copy()
                print(f"  -> 已用真实盘中日K精校 {len(refined_names)} 件候选并重算排名", flush=True)

    scored_day = L.attach_live_metadata(scored_day, quotes=quotes, refined_names=refined_names)
    live_meta = {
        "scan_time": now.strftime("%Y-%m-%d %H:%M:%S CST"),
        "mode": eff_mode,
        "scope": live_scope,
        "quoted_count": len(quotes),
        "refined_kline_count": len(refined_names),
        "note": "；".join(notes),
    }
    return scored_day, mk.loc[target_date], target_date, live_meta


def main():
    parser = argparse.ArgumentParser(description=f"CS2 Daily K-Line Scoring System ({C.EDITION})")
    parser.add_argument("--repo", default=".", help="Path to fable-ML repository root (defaults to current dir)")
    parser.add_argument("--out", default="output", help="Output directory for daily score reports & CSV/JSON")
    parser.add_argument("--prefix", default="", help="Optional filename prefix (e.g. 'google_' to avoid collisions in fable-ML/output)")
    parser.add_argument("--date", default=None, help="Optional scoring date YYYY-MM-DD (defaults to latest complete bar date)")
    parser.add_argument("--archive", action="store_true", help="Also freeze immutable EOD daily snapshot under <out>/history/ (ignored in --live mode)")
    parser.add_argument("--validate", action="store_true", help="Also run full historical causal validation & export validation_report.md")
    parser.add_argument("--shadow", action="store_true", help="Run non-invasive Shadow Challenger A/B scoreboard alongside unchanged Champion V3")
    parser.add_argument("--notify", action="store_true", help="Send push notification if TG/ServerChan/Webhook secrets are configured")

    # Realtime / intraday scanning switch (--live)
    parser.add_argument("--live", action="store_true", help="Switch ON realtime intraday K-line scanning (never pollutes data/bars/ or EOD history)")
    parser.add_argument(
        "--live-mode",
        default="hybrid",
        choices=["hybrid", "fast", "kline", "local"],
        help="Live data mode: hybrid (10s full-market price/batch + Top-N exact OHLC kline refine), fast (price/batch only), kline (full item/kline), local (offline incomplete bar)",
    )
    parser.add_argument(
        "--live-scope",
        default="wave",
        choices=["wave", "all"],
        help="Universe scope for live fetch: wave (default, ~460 active >=180 RMB items = 5 fast batches) or all (full universe)",
    )
    parser.add_argument("--live-refine-n", type=int, default=15, help="Number of top candidates to refine with exact OHLC kline in hybrid mode")
    args = parser.parse_args()

    uni = load_universe(args.repo)
    bars = load_bars(args.repo)
    broad = load_broad_kline(args.repo)
    cn_map = load_cn_names(args.repo)

    live_meta = None
    val_dict = None
    scored_all = None
    mk_all = None
    if args.live:
        scored_day, mk_row, target_date, live_meta = _run_live_pipeline(
            bars, uni, broad, args.out, args.live_mode, args.live_scope, args.live_refine_n
        )
    else:
        df = usable_bars(bars, uni, drop_incomplete=True, asof=(None if args.validate else args.date))
        clean = clean_bars(df)
        feat, mk = build_daily_features(clean, broad_df=broad, include_labels=args.validate)
        scored = score_universe(feat)
        if scored.empty:
            raise SystemExit("No scorable items found after liquidity & history filtering.")
        target_date = pd.Timestamp(args.date) if args.date else scored["date"].max()
        scored_day = scored[scored["date"] == target_date].copy()
        if scored_day.empty:
            raise SystemExit(f"No scored items on date {target_date.date()}. Latest available: {scored['date'].max().date()}")
        mk_row = mk.loc[target_date]
        val_dict = run_validation(scored, horizons=(7, 14)) if args.validate else None
        scored_all, mk_all = scored, mk

    paths, md_text = export_outputs(
        args.out, scored_day, mk_row, target_date,
        cn_map=cn_map, val_dict=val_dict, prefix=args.prefix, archive=args.archive, live_meta=live_meta,
    )

    if args.shadow and (not args.live) and scored_all is not None:
        sh_paths, _ = run_shadow_ab(
            scored_all, mk_all, args.out, target_date, cn_map=cn_map, prefix=args.prefix
        )
        paths.update(sh_paths)

    # Write directly to GitHub Actions Step Summary when running inside CI
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        try:
            with open(summary_file, "a", encoding="utf-8") as sf:
                sf.write(md_text + "\n")
        except Exception as e:
            print(f"Warning: failed writing GITHUB_STEP_SUMMARY: {e}")

    if args.notify:
        title = (
            f"CS2实时扫描({C.EDITION}) {live_meta['scan_time']}"
            if live_meta is not None
            else f"CS2日线打分({C.EDITION}) {target_date.date()}"
        )
        short = build_short_summary(scored_day, mk_row, target_date, cn_map=cn_map, live_meta=live_meta)
        sent = send_notification(title, short, md=md_text)
        print("Notify:", sent or "skipped (no secrets configured)")

    tag = f"LIVE/{live_meta['mode']}" if live_meta else "EOD"
    print(f"Done ({C.EDITION} · {tag})! Date={target_date.date()} | Regime={mk_row['mkt_regime']} | Scored={len(scored_day)}")
    for k, p in paths.items():
        print(f"  {k}: {os.path.abspath(p)}")


if __name__ == "__main__":
    main()
