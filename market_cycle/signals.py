"""All decisions are made after the dated bar. No centered pivots or forward fills."""
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Rules:
    depth: float = .15
    breadth: float = .55
    window: int = 34
    warmup: int = 55
    lock: int = 7
    delay: int = 1
    fee: float = .025
    slip: float = .005
    budget: float = 100000
    part: float = .25
    slots: int = 10
    mode: str = "cycle"


def inputs(root, today):
    root = Path(root)
    bars = pd.read_csv(root/'data/broad_kline.csv', parse_dates=['date']).set_index('date')
    if len(bars)<2:
        raise ValueError('指数历史不足')
    if not bars.index.is_unique or not bars.index.is_monotonic_increasing:
        raise ValueError('指数日期重复或无序')
    files = sorted((root/'data/bars').glob('????-??.csv*'))
    if not files:
        raise ValueError('缺少饰品月表')
    data = pd.concat([pd.read_csv(f, usecols=['date','name','close','fetched'],
                                  parse_dates=['date','fetched']) for f in files], ignore_index=True)
    # Only final item prints available at this snapshot are valid settlement labels.
    data = data[(data.date < data.fetched) & (data.fetched <= today) &
                np.isfinite(data.close) & (data.close > 0)]
    if data.duplicated(['date','name']).any():
        raise ValueError('同日饰品重复')
    coverage = data.groupby('date').size()
    # The broad series has no fetched timestamp. Its last row can be provisional.
    # Require BOTH a later broad row AND substantial finalized item coverage.
    final = min(bars.index[-2], coverage[coverage >= 500].index.max(),
                today - pd.Timedelta(days=1))
    if pd.isna(final) or len(coverage[coverage >= 500]) == 0:
        raise ValueError('缺少完整饰品截面')
    x = bars.loc[:final].copy()
    if len(x) < 56 or not x.index.equals(pd.date_range(x.index[0], x.index[-1], freq='D')):
        raise ValueError('指数不足 56 日或有断档')
    if not np.isfinite(x.to_numpy()).all() or (x <= 0).any().any() or (
            x.low > x[['close','open']].min(axis=1)).any() or (
            x.high < x[['close','open']].max(axis=1)).any():
        raise ValueError('指数报价异常')
    p = data.pivot(index='date',columns='name',values='close').reindex(x.index)
    fetched = data.pivot(index='date',columns='name',values='fetched').reindex(x.index)
    # Signals for T may use item data received by T+1 only, even on a final archive.
    cutoff = pd.Series(x.index + pd.Timedelta(days=1), index=x.index)
    ret = (p / p.shift(3) - 1).where(fetched.le(cutoff, axis=0) &
                                    fetched.shift(3).le(cutoff, axis=0))
    x['n'] = ret.count(axis=1)
    x['breadth'] = (ret > 0).sum(axis=1) / x.n.where(x.n >= 500)
    x['median3'] = ret.median(axis=1).where(x.n >= 500)
    return x, p, fetched, bars.loc[(bars.index > final) & (bars.index <= today)]


def update_turn(turns, i, high, low):
    """Only on day i do we confirm a turn at i-2. Ties/outside bars are skipped."""
    if i < 4:
        return
    k = i - 2
    top = high[k] > max(high[k-2], high[k-1], high[k+1], high[k+2])
    bottom = low[k] < min(low[k-2], low[k-1], low[k+1], low[k+2])
    if top == bottom:
        return
    side, price = ('H', high[k]) if top else ('L', low[k])
    if turns and turns[-1][0] == side:
        if (price - turns[-1][2]) * (1 if top else -1) <= 0:
            return
        turns.pop()
    turns.append((side, k, price))


def indicators(raw, r=Rules()):
    x = raw.copy()
    for n in (5, 12, 20, 60, 144, 169):
        x[f'e{n}'] = x.close.ewm(span=n, adjust=False).mean()
    for n in (3, 7, 30, 60):
        x[f'r{n}'] = x.close.pct_change(n, fill_method=None)
    x['tunnel'] = (x.close > x[['e144','e169']].max(axis=1))
    x['trend'] = x.tunnel & x.tunnel.shift(1, fill_value=False) & (x.e144 > x.e144.shift(7)) & (
        x.e169 > x.e169.shift(7)) & (np.arange(len(x)) >= 168)
    x['hot'] = (x.r7 >= .10) | (x.close >= 1.06*x.e12)
    x['hi5'] = x.high.shift().rolling(5).max()
    x['hi2'] = x.high.shift().rolling(2).max()
    x['lo2'] = x.low.shift().rolling(2).min()
    turns, extra = [], []
    h,l = x.high.to_numpy(), x.low.to_numpy()
    for i, t in enumerate(x.itertuples()):
        update_turn(turns, i, h, l)
        start = max(0, i-54)
        j = start + np.argmin(l[start:i+1])
        depth = 1-l[j]/max(h[max(0,j-55):j],default=l[j])
        abc = turns[-3:] if turns and turns[-1][0]=='L' else turns[-4:-1]
        a = b = c = frac = ext = ext2 = np.nan
        k = -100
        if len(abc)==3 and [z[0] for z in abc]==['L','H','L']:
            a,b,c = [u[2] for u in abc]
            k = abc[-1][1]
            if b > a:
                frac = (b-c)/(b-a)
                if c>a and b/a>=1.06:
                    ext,ext2 = c+1.618*(b-a), c+2*(b-a)
        gate = (i+1 >= r.warmup and not t.hot and t.breadth >= r.breadth and t.close > t.e12)
        repair = (depth >= r.depth and 2 <= i-j <= r.window and
                  t.close > t.hi5 and t.r3 >= .02)
        # In a confirmed Vegas uptrend a shallower and shorter retest is permissible.
        pull = (2 <= i-k <= 8 and b >= a*1.06 and c > a and .236 <= frac <= .786 and
                min(l[k:i+1]) >= c and t.close > t.hi2 and t.r3>0 and
                (t.trend or (t.e12 > t.e20 and t.e20 > x.e20.iloc[i-3])))
        if t.hot:
            phase = '加速禁追'
        elif t.trend:
            phase = '通道上行'
        elif t.close > t.e20 and t.r7>0:
            phase = '右侧修复'
        elif t.close < t.e20 and t.r7<0:
            phase = '下行防守'
        else:
            phase = '震荡观察'
        extra.append(dict(base=x.index[j], bottom=l[j], depth=depth, age=i-j, a=a,b=b,c=c,
                          turn=x.index[k] if k>=0 else pd.NaT, retrace=frac, ext=ext, ext2=ext2,
                          repair=bool(gate and repair), pull=bool(gate and pull), phase=phase))
    return x.join(pd.DataFrame(extra,index=x.index))


def basket(x,p,fetched,i,exclude=()):
    """Liquid-price proxy only. Rank at signal time, never at execution or exit."""
    cutoff = x.index[i] + pd.Timedelta(days=1)
    data = p.iloc[i-30:i+1].where(fetched.iloc[i-30:i+1] <= cutoff)
    valid = data.notna().all() & data.iloc[-1].between(30,1500) & ~data.columns.isin(exclude)
    ret = data.loc[:,valid].pct_change(fill_method=None).iloc[1:]
    active = (ret.abs() > .0001).sum() >= 20
    # Correlation, not recent gain. Do not use unstable or nearly constant quotes.
    ret = ret.loc[:,active & (ret.abs().max() <= .30)]
    idxret = x.close.iloc[i-30:i+1].pct_change(fill_method=None).iloc[1:]
    rank = ret.corrwith(idxret).dropna().sort_values(ascending=False,kind='stable')
    seen, picks = set(), []
    for name,corr in rank.items():
        if corr <= 0:
            break
        family = name.split(' | ')[0].strip()
        if family not in seen:
            picks.append(name)
            seen.add(family)
    return picks
