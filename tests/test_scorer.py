"""Regression, causality (zero-lookahead), and pattern-equivalence tests for cs2_scorer."""
import os
import sys
import numpy as np
import pandas as pd
import pytest

from cs2_scorer.loader import clean_bars
from cs2_scorer.patterns import compute_item_patterns
from cs2_scorer.regime import classify_regime_row
from cs2_scorer.scoring import build_daily_features, score_universe
from cs2_scorer.report import build_daily_report, export_outputs
from cs2_scorer import live as L
from cs2_scorer.shadow import run_shadow_ab, select_challenger_picks


def _make_synthetic_bars(n_items=60, n_days=140, seed=42):
    rng = np.random.default_rng(seed)
    dates = pd.date_range("2026-01-01", periods=n_days, freq="D")
    rows = []
    # Shared market factor: bear first 80 days, rally last 60 days
    mkt = np.concatenate([rng.normal(-0.004, 0.012, 80), rng.normal(0.006, 0.012, n_days - 80)])
    families = ["AK-47", "M4A1-S", "AWP", "USP-S", "★ Sport Gloves", "★ Driver Gloves"]
    for i in range(n_items):
        fam = families[i % len(families)]
        cat = "gloves_MW_FT" if fam.startswith("★") else "gun_FN"
        name = f"{fam} | Skin_{i:02d} (Factory New)"
        rets = mkt + rng.normal(0.0, 0.032, n_days)
        close = 350.0 * np.exp(np.cumsum(rets))
        open_ = np.concatenate([[close[0]], close[:-1]]) * rng.uniform(0.99, 1.01, n_days)
        high = np.maximum(open_, close) * rng.uniform(1.002, 1.035, n_days)
        low = np.minimum(open_, close) * rng.uniform(0.965, 0.998, n_days)
        for d, o, c, h, l in zip(dates, open_, close, high, low):
            rows.append({"name": name, "cat": cat, "date": d, "open": o, "close": c, "high": h, "low": l})
    return pd.DataFrame(rows)


def test_strict_causality_zero_lookahead():
    """Truncating all future bars after cutoff T must produce identical scores & regime on T."""
    raw = _make_synthetic_bars(n_items=55, n_days=130, seed=7)
    cutoff = pd.Timestamp("2026-04-15")

    # Full run with future data present
    full_clean = clean_bars(raw)
    full_feat, full_mk = build_daily_features(full_clean, include_labels=False)
    full_scored = score_universe(full_feat)
    full_t = full_scored[full_scored["date"] == cutoff].sort_values("name").reset_index(drop=True)

    # Truncated run with NO data after cutoff
    trunc_raw = raw[raw["date"] <= cutoff].copy()
    trunc_clean = clean_bars(trunc_raw)
    trunc_feat, trunc_mk = build_daily_features(trunc_clean, include_labels=False)
    trunc_scored = score_universe(trunc_feat)
    trunc_t = trunc_scored[trunc_scored["date"] == cutoff].sort_values("name").reset_index(drop=True)

    assert len(full_t) == len(trunc_t) and len(full_t) > 30
    assert full_mk.loc[cutoff, "mkt_regime"] == trunc_mk.loc[cutoff, "mkt_regime"]
    for col in [
        "score", "pts_trend", "pts_sector", "pts_position", "pts_volatility", "pts_pattern", "pts_penalty",
        "pat_cnt", "leader_score", "leader_pts_trend", "leader_pts_cooling",
        "wave_pre_score", "wave_ign_score", "rs_14", "mkt_up4_frac",
        "boll_bw_prev", "boll_bw_p60", "is_boll_mid_up", "is_boll_coil_watch",
    ]:
        np.testing.assert_allclose(full_t[col].to_numpy(float), trunc_t[col].to_numpy(float), rtol=0, atol=1e-6, equal_nan=True)
    assert list(full_t["action"]) == list(trunc_t["action"])
    assert list(full_t["leader_action"]) == list(trunc_t["leader_action"])
    assert list(full_t["wave_action"]) == list(trunc_t["wave_action"])


def test_regime_gate_safety():
    """Verify bear market closes entry gate and high extension triggers OVERHEAT."""
    bear_row = {"above_ma30": 0.25, "mkt_ma30_dev": -0.04, "mkt_r_3": -0.01, "mkt_r3_prev": -0.005, "mkt_r_7": -0.03, "mkt_r_14": -0.06, "mkt_ma30_slope5": -0.01}
    bull_row = {"above_ma30": 0.65, "mkt_ma30_dev": 0.04, "mkt_r_3": 0.01, "mkt_r3_prev": 0.005, "mkt_r_7": 0.03, "mkt_r_14": 0.05, "mkt_ma30_slope5": 0.01}
    overheat_row = {"above_ma30": 0.85, "mkt_ma30_dev": 0.12, "mkt_r_3": 0.03, "mkt_r3_prev": 0.02, "mkt_r_7": 0.09, "mkt_r_14": 0.15, "mkt_ma30_slope5": 0.02}
    repair_row = {"above_ma30": 0.40, "mkt_ma30_dev": -0.01, "mkt_r_3": 0.015, "mkt_r3_prev": -0.02, "mkt_r_7": -0.005, "mkt_r_14": -0.04, "mkt_ma30_slope5": -0.005}

    assert classify_regime_row(bear_row) == "BEAR_DEFENSE"
    assert classify_regime_row(bull_row) == "BULL_RIGHT"
    assert classify_regime_row(overheat_row) == "OVERHEAT"
    assert classify_regime_row(repair_row) == "REPAIR_TRY"


def test_score_bounds_and_report_generation():
    raw = _make_synthetic_bars(n_items=50, n_days=120, seed=123)
    clean = clean_bars(raw)
    feat, mk = build_daily_features(clean, include_labels=False)
    scored = score_universe(feat)
    assert scored["score"].between(0.0, 100.0).all()
    assert scored["pts_penalty"].between(0.0, 15.0).all()
    core_sc = scored.loc[scored["is_core"], "leader_score"]
    assert len(core_sc) > 0 and core_sc.between(0.0, 100.0).all()

    last = scored["date"].max()
    md = build_daily_report(scored[scored["date"] == last], mk.loc[last], last)
    assert "CS2 日线每日打分报告" in md
    assert "今日 30 秒精选行动清单" in md
    assert "大盘环境闸门" in md
    assert "≥200元波段起爆双雷达" in md
    assert "核心高流动性龙头蓄势榜" in md


def test_pattern_equivalence_with_fable_traditional():
    """Verify our vectorized 4 patterns match fable-ML/integrations/traditional.py exactly."""
    fable_path = os.environ.get("FABLE_ML_PATH")
    if not fable_path or not os.path.exists(os.path.join(fable_path, "integrations", "traditional.py")):
        pytest.skip("FABLE_ML_PATH not set")
    sys.path.insert(0, fable_path)
    from integrations.traditional import signal_types, family_count

    raw = _make_synthetic_bars(n_items=10, n_days=90, seed=99)
    for _, grp in raw.groupby("name", sort=False):
        grp = grp.sort_values("date")
        oo = grp["open"].to_numpy(float)
        hh = grp["high"].to_numpy(float)
        ll = grp["low"].to_numpy(float)
        cc = grp["close"].to_numpy(float)
        vec = compute_item_patterns(oo, hh, ll, cc)
        recs = [{"open": o, "high": h, "low": l, "close": c} for o, h, l, c in zip(oo, hh, ll, cc)]
        for i in range(40, len(recs), 5):
            ref_types = signal_types(recs[: i + 1])
            ref_cnt = family_count(ref_types)
            assert int(vec["pat_cnt"][i]) == ref_cnt, f"Mismatch at i={i}: vec={vec['pat_cnt'][i]} vs ref={ref_types}"


def test_live_synthetic_bar_and_intraday_cache(tmp_path):
    """Verify fast live quote overlay tracks intraday high/low across repeated scans without touching history."""
    base = pd.DataFrame([
        {"name": "AK-47 | Asiimov (Factory New)", "date": pd.Timestamp("2026-12-23"),
         "open": 2500.0, "close": 2600.0, "high": 2620.0, "low": 2480.0, "fetched": pd.Timestamp("2026-12-24")},
    ])
    today_ts = pd.Timestamp("2026-12-24")

    # Scan 1 at noon: pumps to 2900 (+11.5%)
    q1 = {"AK-47 | Asiimov (Factory New)": {"price": 2900.0, "sell_count": 42, "bid_price": 2850.0, "quote_time": "2026-12-24 12:00"}}
    m1, n1 = L.overlay_live_quotes_to_bars(base, q1, today_ts, cache_dir=str(tmp_path))
    assert n1 == 1 and len(m1) == 2
    r1 = m1[m1["date"] == today_ts].iloc[0]
    assert r1["open"] == 2600.0 and r1["high"] == 2900.0 and r1["low"] == 2600.0 and r1["close"] == 2900.0

    # Scan 2 at evening: pulls back to 2700 -> cache MUST remember intraday high=2900 (upper shadow preserved!)
    q2 = {"AK-47 | Asiimov (Factory New)": {"price": 2700.0, "sell_count": 55, "bid_price": 2650.0, "quote_time": "2026-12-24 20:00"}}
    m2, n2 = L.overlay_live_quotes_to_bars(base, q2, today_ts, cache_dir=str(tmp_path))
    assert n2 == 1
    r2 = m2[m2["date"] == today_ts].iloc[0]
    assert r2["open"] == 2600.0 and r2["high"] == 2900.0 and r2["close"] == 2700.0
    # Historical bar untouched
    assert float(m2[m2["date"] == pd.Timestamp("2026-12-23")]["close"].iloc[0]) == 2600.0


def test_live_exact_kline_overlay_and_output_isolation(tmp_path):
    """Verify exact OHLC kline overlay replaces synthetic wicks and live outputs stay isolated from EOD history."""
    raw = _make_synthetic_bars(n_items=40, n_days=100, seed=55)
    last_hist = raw["date"].max()
    today_ts = last_hist + pd.Timedelta(days=1)
    raw["fetched"] = raw["date"] + pd.Timedelta(days=1)

    target_nm = raw["name"].iloc[0]
    kdf = pd.DataFrame([{
        "name": target_nm, "date": today_ts,
        "open": 400.0, "high": 460.0, "low": 395.0, "close": 445.0,
    }])
    overlaid, n_today = L.overlay_exact_klines_to_bars(raw, kdf, today_ts)
    assert n_today == 1
    row = overlaid[(overlaid["name"] == target_nm) & (overlaid["date"] == today_ts)].iloc[0]
    assert row["high"] == 460.0 and row["low"] == 395.0 and row["close"] == 445.0

    # Export EOD vs LIVE to same out_dir and verify live never overwrites EOD or creates history/
    clean = clean_bars(raw.drop(columns=["fetched"]))
    feat, mk = build_daily_features(clean, include_labels=False)
    scored = score_universe(feat)
    last_d = scored["date"].max()
    day_df = L.attach_live_metadata(scored[scored["date"] == last_d], quotes={target_nm: {"price": 445.0, "sell_count": 12}}, refined_names={target_nm})

    live_meta = {"scan_time": "2026-12-24 13:15:00 CST", "mode": "hybrid", "quoted_count": 1, "refined_kline_count": 1, "note": ""}
    paths, md = export_outputs(str(tmp_path), day_df, mk.loc[last_d], last_d, prefix="google_", archive=True, live_meta=live_meta)
    assert os.path.basename(paths["md"]) == "google_live_score_report.md"
    assert os.path.basename(paths["csv"]) == "google_live_scores.csv"
    assert "盘中实时扫描报告" in md
    assert "未收盘" in md
    assert not os.path.exists(os.path.join(str(tmp_path), "history"))
    assert not os.path.exists(os.path.join(str(tmp_path), "google_daily_score_report.md"))


def test_shadow_challenger_isolation_and_scoreboard(tmp_path):
    """Shadow Challenger must run strictly causally without mutating Champion outputs."""
    raw = _make_synthetic_bars(n_items=50, n_days=120, seed=321)
    clean = clean_bars(raw)
    feat, mk = build_daily_features(clean, include_labels=False)
    scored = score_universe(feat)
    last_d = scored["date"].max()

    scored_before = scored.copy(deep=True)
    sh_paths, sb_md = run_shadow_ab(scored, mk, str(tmp_path), last_d, prefix="google_", backfill_days=15)
    assert os.path.exists(sh_paths["shadow_md"])
    assert os.path.exists(sh_paths["shadow_log"])
    assert "影子修正案 A/B 对照榜" in sb_md
    assert "Champion" in sb_md and "Challenger" in sb_md
    # Verify scored DataFrame was never mutated
    pd.testing.assert_frame_equal(scored, scored_before)
    # Verify production daily report was NOT created or touched
    assert not os.path.exists(os.path.join(str(tmp_path), "google_daily_score_report.md"))
