"""Counterfactual comparisons. No search or adjustment to the strategy."""
from dataclasses import replace
import random

import numpy as np
import pandas as pd

from .signals import basket, indicators
from .engine import replay, stats


def controls(x,p,fetched,cache,r,orders,draws=1000):
    """Replace the top-ranked families on the same dates, or shift entire waves.

    Use each family's highest positive-correlation item from the signal date.
    Random dates use only fully completed one-batch waves (keep their duration).
    Missing-label comparisons are not silently dropped.
    """
    rng = random.Random(389)
    k = (1-r.slip)*(1-r.fee)
    closed = [o for o in orders if o.sold]
    complete = [o for o in closed if sum(z.wave==o.wave and not z.canceled for z in orders)==1]
    start = r.warmup-1
    end = len(x)-1
    slot = r.budget*r.part/r.slots
    prices = p.to_numpy()
    pool = {}

    def candidates(i):
        if i not in pool:
            if i not in cache:
                cache[i]=basket(x,p,fetched,i)
            pool[i]=list(p.columns.get_indexer(cache[i]))
        return pool[i]

    def profit(i,j,names):
        cost=prices[i,names]*(1+r.slip)
        value=prices[j,names]*k
        if not np.isfinite(cost).all() or not np.isfinite(value).all():
            return np.nan
        return np.sum(np.floor(slot/cost)*(value-cost))

    def describe(arr,score):
        a=np.asarray(arr)
        if not len(a) or not np.isfinite(a).all():
            return None
        return dict(n=len(a),actual=score/r.budget,median=np.median(a)/r.budget,
                    p10=np.quantile(a,.10)/r.budget,p90=np.quantile(a,.90)/r.budget,
                    below=float((a<score).mean()))

    variations=[]
    for _ in range(draws):
        pnl,prior=0.,[]
        for o in orders:
            if not o.assets:
                continue
            taken = {a for w,exit_i,arms in prior if w==o.wave and
                     (exit_i is None or exit_i>o.signal) for a in arms}
            cand=[v for v in candidates(x.index.get_loc(o.signal)) if v not in taken]
            if len(cand)<r.slots:
                pnl=np.nan
                break
            names=rng.sample(cand,r.slots)
            prior.append((o.wave,o.sold,names))
            pnl+=profit(x.index.get_loc(o.due),x.index.get_loc(o.sold) if o.sold else end,names)
        variations.append(pnl)
    actual=sum(o.proceeds+o.mark(k)-o.cost for o in orders if o.assets)
    # Same lengths, same chronological order, no overlap, fully closed waves only.
    # Draw random idle-day allocations across the observed trading calendar.
    lengths=[(o.sold-o.due).days for o in complete]
    spare=end-start-sum(lengths)-len(lengths)*r.delay-(len(lengths)-1)
    time_trials=[]
    attempted=0
    if lengths and spare>=0:
        while len(time_trials)<draws and attempted<10*draws:
            attempted+=1
            cuts=sorted(rng.sample(range(spare+len(lengths)),len(lengths)))
            pnl,idx=0.,start
            for pos,hold in enumerate(lengths):
                i=idx+cuts[pos]-pos
                names=candidates(i)[:r.slots]
                if len(names)<r.slots or not np.isfinite(x.breadth.iloc[i]):
                    pnl=None
                    break
                pnl+=profit(i+r.delay,i+r.delay+hold,names)
                idx+=hold+r.delay+1
            if pnl is not None:
                time_trials.append(pnl)
    return dict(baskets=describe(variations,actual),matched=len(complete),attempted=attempted,
                dates=describe(time_trials,sum(o.proceeds-o.cost for o in complete)))


def compare(raw,p,fetched,r,cache):
    options=[
        ('综合波段',{}),('只做首段 A',dict(mode='A')),('只做回踩 B',dict(mode='B')),
        ('同规则入场 · 持有14日',dict(mode='fixed14')),
        ('EMA12/20 交叉',dict(mode='ema')),('起始半仓持有',dict(mode='hold')),
        ('卖费1% · 单侧滑点0.5%',dict(fee=.01)),
        ('卖费5% · 单侧滑点1%',dict(fee=.05,slip=.01)),
        ('买卖各晚1天',dict(delay=2)),('锁定8天',dict(lock=8)),
        ('广度50%',dict(breadth=.50)),('广度60%',dict(breadth=.60)),
        ('修复窗口21日',dict(window=21)),('下跌门槛20%',dict(depth=.20)),
        ('每批5件',dict(slots=5)),('每批20件',dict(slots=20))]
    rows=[]
    curves={}
    s=indicators(raw,r)
    for label,kw in options:
        alt=replace(r,**kw)
        x=indicators(raw,alt) if set(kw)&{'breadth','window','depth'} else s
        j,_,_,o=replay(x,p,fetched,alt,cache)
        rows.append(dict(case=label,**stats(j,o,alt)))
        if alt.mode in ('hold','ema','fixed14'):
            curves[alt.mode]=j.nav
    return pd.DataFrame(rows),pd.DataFrame(curves)
