"""Vectorized, strictly causal implementation of the 4 traditional CS2 buy-point families.

Matches the exact definitions in fable-ML/integrations/traditional.py:
  1. 双金叉 (MACD 12/26/9 or 5/12/4 golden cross today + KDJ 9/3/3 golden cross within 3 bars)
  2. 均线合一 (MA5>MA12>MA21 or MA7>MA14>MA21 turned bullish within last 3 bars and still bullish)
  3. 上影吞没 (Previous bar upper shadow >= body and >= 1% prev close, today close > prev high)
  4. 单针承接 (2 or 3 bars ago lower shadow >= 20% body & >= 2% close & close in upper 40%, subsequent lows held entity bottom, today close >= pin close)
"""
import numpy as np


def _ema(x, span):
    k = 2.0 / (span + 1.0)
    y = np.empty_like(x, dtype=float)
    y[0] = x[0]
    for i in range(1, len(x)):
        y[i] = x[i] * k + y[i - 1] * (1.0 - k)
    return y


def _sma(x, p):
    n = len(x)
    out = np.full(n, np.nan, dtype=float)
    if n < p:
        return out
    cs = np.cumsum(np.insert(x, 0, 0.0))
    out[p - 1 :] = (cs[p:] - cs[:-p]) / p
    return out


def compute_item_patterns(oo, hh, ll, cc):
    """Return dict of boolean arrays for the 4 traditional families on a single item series."""
    n = len(cc)
    zeros = np.zeros(n, dtype=np.int8)
    if n < 36:
        return {
            "pat_dgc": zeros.copy(),
            "pat_ma_conv": zeros.copy(),
            "pat_engulf": zeros.copy(),
            "pat_pin": zeros.copy(),
            "pat_cnt": zeros.copy(),
        }

    # KDJ(9,3,3) matching traditional.py exact recursion
    lo9 = np.empty(n, dtype=float)
    hi9 = np.empty(n, dtype=float)
    for j in range(n):
        s = 0 if j < 8 else j - 8
        lo9[j] = ll[s : j + 1].min()
        hi9[j] = hh[s : j + 1].max()
    rng = hi9 - lo9
    rsv = np.where(rng > 0, 100.0 * (cc - lo9) / np.where(rng > 0, rng, 1.0), 50.0)
    kk = np.empty(n, dtype=float)
    dd = np.empty(n, dtype=float)
    kk[0] = rsv[0]
    dd[0] = kk[0]
    for i in range(1, n):
        kk[i] = kk[i - 1] * (2.0 / 3.0) + rsv[i] / 3.0
        dd[i] = dd[i - 1] * (2.0 / 3.0) + kk[i] / 3.0

    kc = np.zeros(n, dtype=bool)
    kc[1:] = (kk[1:] > dd[1:]) & (kk[:-1] <= dd[:-1])
    k3 = kc.copy()
    k3[1:] |= kc[:-1]
    k3[2:] |= kc[:-2]

    # 1. 双金叉
    dgc = np.zeros(n, dtype=bool)
    for fast, slow, sig in [(12, 26, 9), (5, 12, 4)]:
        dif = _ema(cc, fast) - _ema(cc, slow)
        dea = _ema(dif, sig)
        mc = np.zeros(n, dtype=bool)
        mc[1:] = (dif[1:] > dea[1:]) & (dif[:-1] <= dea[:-1])
        dgc |= mc & k3

    # 2. 均线合一
    mac = np.zeros(n, dtype=bool)
    for p1, p2, p3 in [(5, 12, 21), (7, 14, 21)]:
        m1, m2, m3 = _sma(cc, p1), _sma(cc, p2), _sma(cc, p3)
        valid_m = (~np.isnan(m1)) & (~np.isnan(m2)) & (~np.isnan(m3))
        bull = valid_m & (m1 > m2) & (m2 > m3)
        turn = np.zeros(n, dtype=bool)
        turn[0] = bull[0]
        turn[1:] = bull[1:] & (~bull[:-1])
        t3 = turn.copy()
        t3[1:] |= turn[:-1]
        t3[2:] |= turn[:-2]
        mac |= bull & t3

    # 3. 上影吞没
    eng = np.zeros(n, dtype=bool)
    body_prev = np.abs(cc[:-1] - oo[:-1])
    upper_prev = hh[:-1] - np.maximum(oo[:-1], cc[:-1])
    eng[1:] = (upper_prev >= body_prev) & (upper_prev >= 0.01 * cc[:-1]) & (cc[1:] > hh[:-1])

    # 4. 单针承接 (lag 2 or 3)
    pin = np.zeros(n, dtype=bool)
    nbody = np.abs(cc - oo)
    nlow = np.minimum(oo, cc) - ll
    ebot = np.minimum(oo, cc)
    nrange = np.maximum(hh - ll, 1e-9)
    pin_bar = (nlow >= 0.2 * nbody) & (nlow >= 0.02 * cc) & ((cc - ll) / nrange >= 0.6)
    for lag in (2, 3):
        held = np.ones(n - lag, dtype=bool)
        for step in range(1, lag + 1):
            held &= ll[step : n - lag + step] >= ebot[: n - lag]
        pin[lag:] |= pin_bar[: n - lag] & held & (cc[lag:] >= cc[: n - lag])

    valid = np.arange(n) >= 35
    dgc_i = (dgc & valid).astype(np.int8)
    mac_i = (mac & valid).astype(np.int8)
    eng_i = (eng & valid).astype(np.int8)
    pin_i = (pin & valid).astype(np.int8)
    return {
        "pat_dgc": dgc_i,
        "pat_ma_conv": mac_i,
        "pat_engulf": eng_i,
        "pat_pin": pin_i,
        "pat_cnt": (dgc_i + mac_i + eng_i + pin_i).astype(np.int8),
    }


def add_traditional_patterns(df):
    """Attach the 4 traditional pattern columns to a sorted (name, date) DataFrame."""
    n_total = len(df)
    buf = {k: np.zeros(n_total, dtype=np.int8) for k in ("pat_dgc", "pat_ma_conv", "pat_engulf", "pat_pin", "pat_cnt")}
    for _, grp in df.groupby("name", sort=False, observed=True):
        idx = grp.index.values
        res = compute_item_patterns(
            grp["open"].to_numpy(float),
            grp["high"].to_numpy(float),
            grp["low"].to_numpy(float),
            grp["close"].to_numpy(float),
        )
        for k in buf:
            buf[k][idx] = res[k]
    out = df.copy()
    for k, v in buf.items():
        out[k] = v
    return out


def format_pattern_labels(row):
    labels = []
    if row.get("pat_dgc"):
        labels.append("双金叉")
    if row.get("pat_ma_conv"):
        labels.append("均线合一")
    if row.get("pat_pin"):
        labels.append("单针承接")
    if row.get("pat_engulf"):
        labels.append("上影吞没")
    return "＋".join(labels) if labels else "无"
