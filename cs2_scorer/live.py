"""Realtime / intraday K-line fetcher for on-demand CS2 live scanning (--live).

Supports 4 modes (strictly read-only on historical data/bars/):
- fast   : SteamDT /open/cs2/v1/price/batch (100 items/call, ~10-15s full market) + broad/v1/kline,
           combined with a same-day intraday high/low session cache.
- hybrid : fast full-market scan -> fetch exact intraday OHLC via /open/cs2/item/v1/kline (type=2)
           for the top candidate items (~30-60s total) -> re-score with real intraday wicks.
- kline  : fetch exact intraday OHLC via /open/cs2/item/v1/kline (type=2) across the chosen scope
           (wave >=200 pool or all) + broad/v1/kline.
- local  : zero network calls; includes any incomplete today bar already stored in data/bars/.
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
import urllib.error
import urllib.request

import numpy as np
import pandas as pd

TZ_CST = timezone(timedelta(hours=8))
DEFAULT_BASE_URL = "https://open.steamdt.com"
PRICE_BATCH_PATH = "/open/cs2/v1/price/batch"
ITEM_KLINE_PATH = "/open/cs2/item/v1/kline"
BROAD_KLINE_PATH = "/open/cs2/broad/v1/kline"
YOUPIN_KEYS = ("悠悠", "youpin")


def now_cst():
    return datetime.now(TZ_CST)


def today_cst_ts(now=None):
    t = now or now_cst()
    return pd.Timestamp(t.strftime("%Y-%m-%d"))


def get_api_key(explicit_key=None):
    return (explicit_key or os.environ.get("STEAMDT_API_KEY", "")).strip()


def _base_url():
    return os.environ.get("STEAMDT_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _post_json(path, body, api_key, retries=3, timeout=25):
    url = _base_url() + path
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "cs2-daily-scorer-google/v3",
    }
    payload = json.dumps(body).encode("utf-8")
    last_err = ""
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                js = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
            if e.code == 429:
                if attempt + 1 < retries:
                    time.sleep(62)
                continue
            if e.code >= 500:
                if attempt + 1 < retries:
                    time.sleep(3 * (attempt + 1))
                continue
            return None, last_err
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
            if attempt + 1 < retries:
                time.sleep(3 * (attempt + 1))
            continue

        if isinstance(js, dict) and js.get("success"):
            return js.get("data"), ""
        msg = str((js or {}).get("errorMsg", ""))
        code = (js or {}).get("errorCode")
        if code == 4001 or "key" in msg.lower():
            return None, f"API key invalid ({code} {msg})"
        if any(k in msg.lower() for k in ("限", "频", "limit", "rate", "too many")):
            last_err = f"rate_limited: {code} {msg}"
            if attempt + 1 < retries:
                time.sleep(62)
            continue
        return None, f"API error: {code} {msg}"
    return None, last_err


def _pick_platform_quote(data_list):
    """Prefer Youpin (悠悠有品) quote to match fable-ML daily K-line basis; fallback to lowest valid sellPrice."""
    if not isinstance(data_list, list):
        return None
    for rec in data_list:
        if not isinstance(rec, dict):
            continue
        plat = str(rec.get("platform") or "").strip().lower()
        if any(k in plat for k in YOUPIN_KEYS):
            p = rec.get("sellPrice")
            if p is not None and float(p) > 0:
                return rec
    # Fallback: valid sellPrice from any platform
    valid = []
    for rec in data_list:
        if isinstance(rec, dict) and rec.get("sellPrice") is not None:
            try:
                sp = float(rec["sellPrice"])
                if sp > 0:
                    valid.append((sp, rec))
            except (TypeError, ValueError):
                pass
    return min(valid, key=lambda x: x[0])[1] if valid else None


def _ts_to_cst_str(ts):
    try:
        v = float(ts)
        if v > 1e12:
            v /= 1000.0
        return datetime.fromtimestamp(v, tz=TZ_CST).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def fetch_price_batch(names, api_key, chunk=100, sleep_sec=1.0, max_seconds=240):
    """Fetch live sellPrice/sellCount/biddingPrice via SteamDT price/batch (100 items per request)."""
    quotes = {}
    errors = []
    uniq = list(dict.fromkeys(str(n) for n in names if n))
    t0 = time.time()
    for i in range(0, len(uniq), chunk):
        if (time.time() - t0) > max_seconds:
            errors.append(f"time_budget({max_seconds}s) reached at {i}/{len(uniq)}")
            break
        batch = uniq[i : i + chunk]
        data, err = _post_json(PRICE_BATCH_PATH, {"marketHashNames": batch}, api_key)
        if err:
            errors.append(f"batch[{i}:{i+len(batch)}] {err}")
            if "API key invalid" in err:
                break
            continue
        for item in (data or []):
            if not isinstance(item, dict):
                continue
            mh = item.get("marketHashName")
            rec = _pick_platform_quote(item.get("dataList"))
            if not mh or not rec:
                continue
            try:
                sp = float(rec.get("sellPrice"))
                if sp <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            quotes[mh] = {
                "price": sp,
                "sell_count": rec.get("sellCount"),
                "bid_price": rec.get("biddingPrice"),
                "bid_count": rec.get("biddingCount"),
                "platform": str(rec.get("platform") or ""),
                "quote_time": _ts_to_cst_str(rec.get("updateTime")),
            }
        if i + chunk < len(uniq) and sleep_sec > 0:
            time.sleep(sleep_sec)
    return quotes, errors


def parse_steamdt_kline(data):
    """Parse SteamDT kline array/dict records into [date, open, close, high, low] DataFrame (CST date)."""
    keys_ts = ("time", "updateTime", "timestamp", "t", "ts", "date")
    keys_ohlc = {
        "open": ("open", "openIndex", "o"),
        "close": ("close", "closeIndex", "c"),
        "high": ("high", "highIndex", "h"),
        "low": ("low", "lowIndex", "l"),
    }
    rows = []
    for rec in (data or []):
        if isinstance(rec, dict):
            ts = next((rec[k] for k in keys_ts if k in rec), None)
            vals = [next((rec[k] for k in ks if k in rec), None) for ks in keys_ohlc.values()]
            rows.append([ts] + vals)
        elif isinstance(rec, (list, tuple)) and len(rec) >= 5:
            rows.append(list(rec[:5]))
    cols = ["date", "open", "close", "high", "low"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows, columns=["ts", "open", "close", "high", "low"])
    ts = pd.to_numeric(df["ts"], errors="coerce")
    if ts.notna().any() and ts.max() > 1e11:
        ts = ts // 1000
    df["date"] = pd.to_datetime(ts, unit="s", utc=True).dt.tz_convert(TZ_CST).dt.normalize().dt.tz_localize(None)
    for col in ("open", "close", "high", "low"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    return df.dropna(subset=["date", "close"]).drop_duplicates("date", keep="last").sort_values("date")[cols]


def fetch_live_broad_kline(api_key, existing_broad=None):
    """Fetch latest SteamDT broad index daily K-line (including today's intraday bar)."""
    data, err = _post_json(BROAD_KLINE_PATH, {"type": 2}, api_key)
    if err or not data:
        return existing_broad, err
    live_b = parse_steamdt_kline(data)
    if live_b.empty:
        return existing_broad, "empty broad kline"
    if existing_broad is None or existing_broad.empty:
        return live_b, ""
    merged = pd.concat([existing_broad, live_b], ignore_index=True)
    merged = merged.drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
    return merged, ""


def fetch_item_klines(names, api_key, platform=None, rate_per_min=90, max_items=None, max_seconds=90):
    """Fetch exact intraday daily K-lines (/open/cs2/item/v1/kline, type=2) for given items."""
    platform = platform or os.environ.get("PLATFORM", "ALL")
    gap = 60.0 / max(1, rate_per_min)
    uniq = list(dict.fromkeys(str(n) for n in names if n))
    if max_items is not None:
        uniq = uniq[:max_items]
    out_frames = []
    errors = []
    last_t = 0.0
    t0 = time.time()
    for nm in uniq:
        if (time.time() - t0) > max_seconds:
            errors.append(f"kline_budget({max_seconds}s) reached at {len(out_frames)}/{len(uniq)}")
            break
        wait = gap - (time.time() - last_t)
        if wait > 0:
            time.sleep(wait)
        last_t = time.time()
        data, err = _post_json(ITEM_KLINE_PATH, {"marketHashName": nm, "type": 2, "platform": platform}, api_key)
        if err:
            errors.append(f"{nm}: {err}")
            if "API key invalid" in err:
                break
            continue
        k = parse_steamdt_kline(data)
        if k.empty:
            continue
        k["name"] = nm
        out_frames.append(k[["name", "date", "open", "close", "high", "low"]])
    if not out_frames:
        return pd.DataFrame(columns=["name", "date", "open", "close", "high", "low"]), errors
    return pd.concat(out_frames, ignore_index=True), errors


def _cache_path(cache_dir, today_ts):
    return os.path.join(cache_dir, f".live_intraday_cache_{today_ts.strftime('%Y-%m-%d')}.json")


def _load_intraday_cache(cache_dir, today_ts):
    if not cache_dir:
        return {}
    p = _cache_path(cache_dir, today_ts)
    if not os.path.exists(p):
        return {}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_intraday_cache(cache_dir, today_ts, cache_obj):
    if not cache_dir:
        return
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(_cache_path(cache_dir, today_ts), "w", encoding="utf-8") as f:
            json.dump(cache_obj, f, ensure_ascii=False)
    except Exception:
        pass


def overlay_live_quotes_to_bars(bars_df, quotes, today_ts, cache_dir=None):
    """Build/update today's intraday OHLC bars from live price/batch quotes + same-day session H/L cache.

    Strictly non-destructive: returns a new DataFrame copy and never modifies historical bars (< today_ts).
    """
    df = bars_df.copy()
    if not quotes:
        return df, 0

    hist = df[df["date"] < today_ts]
    prev_close = hist.sort_values("date").groupby("name")["close"].last().to_dict() if len(hist) else {}
    cur_today = df[df["date"] == today_ts].set_index("name")[["open", "high", "low", "close"]].to_dict("index")
    cache = _load_intraday_cache(cache_dir, today_ts)

    new_rows = []
    for nm, q in quotes.items():
        price = float(q["price"])
        if price <= 0:
            continue
        ex = cur_today.get(nm)
        ca = cache.get(nm)
        p_prev = prev_close.get(nm)

        if ex is not None and pd.notna(ex.get("open")) and float(ex["open"]) > 0:
            o = float(ex["open"])
            hi = max(float(ex["high"]), o, price)
            lo = min(float(ex["low"]), o, price)
        elif ca is not None and ca.get("open"):
            o = float(ca["open"])
            hi = max(float(ca["high"]), o, price)
            lo = min(float(ca["low"]), o, price)
        else:
            o = float(p_prev) if (p_prev is not None and pd.notna(p_prev) and float(p_prev) > 0) else price
            hi = max(o, price)
            lo = min(o, price)

        cache[nm] = {"open": o, "high": hi, "low": lo, "close": price}
        new_rows.append({
            "name": nm,
            "date": today_ts,
            "open": o,
            "close": price,
            "high": hi,
            "low": lo,
            "fetched": today_ts + pd.Timedelta(days=1),  # marks bar usable inside live session only
        })

    _save_intraday_cache(cache_dir, today_ts, cache)
    if not new_rows:
        return df, 0

    live_df = pd.DataFrame(new_rows)
    # Remove old partial rows for (name, today_ts) that we just replaced
    keep_mask = ~((df["date"] == today_ts) & df["name"].isin(live_df["name"]))
    merged = pd.concat([df[keep_mask], live_df], ignore_index=True)
    merged = merged.sort_values(["name", "date"]).drop_duplicates(["name", "date"], keep="last").reset_index(drop=True)
    return merged, len(new_rows)


def overlay_exact_klines_to_bars(bars_df, kline_df, today_ts):
    """Overlay exact SteamDT intraday OHLC bars onto bars_df (preserving earlier history)."""
    if kline_df is None or kline_df.empty:
        return bars_df, 0
    k = kline_df.copy()
    k["fetched"] = k["date"] + pd.Timedelta(days=1)  # allow today's live bar during live scan
    # Only overwrite recent 5 days to preserve full historical stability
    cutoff = today_ts - pd.Timedelta(days=5)
    k = k[k["date"] >= cutoff]
    if k.empty:
        return bars_df, 0
    merged = pd.concat([bars_df, k[["name", "date", "open", "close", "high", "low", "fetched"]]], ignore_index=True)
    merged = merged.sort_values(["name", "date"]).drop_duplicates(["name", "date"], keep="last").reset_index(drop=True)
    n_today = int((k["date"] == today_ts).sum())
    return merged, n_today


def attach_live_metadata(scored_day, quotes=None, refined_names=None):
    """Attach live quote metadata (sell_count, bid_price, quote_time, bar_source) to today's scored rows."""
    quotes = quotes or {}
    refined_names = set(refined_names or [])
    out = scored_day.copy()
    out["live_sell_count"] = out["name"].astype(str).map(
        lambda x: quotes[x].get("sell_count") if x in quotes else np.nan
    )
    out["live_bid_price"] = out["name"].astype(str).map(
        lambda x: quotes[x].get("bid_price") if x in quotes else np.nan
    )
    out["live_quote_time"] = out["name"].astype(str).map(
        lambda x: quotes[x].get("quote_time", "") if x in quotes else ""
    )
    out["live_bar_source"] = out["name"].astype(str).map(
        lambda x: "SteamDT实盘K线" if x in refined_names else ("SteamDT实时价" if x in quotes else "本地暂存K线")
    )
    return out
