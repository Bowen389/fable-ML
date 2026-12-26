"""Calendar-day, long-only paper ledger. Index is a shadow ledger, not investable."""
from dataclasses import dataclass, field
from math import floor, isfinite

import pandas as pd

from .signals import basket, Rules


def day(d):
    return d.strftime('%Y-%m-%d') if pd.notna(d) else ''


def after(d, n):
    return d + pd.Timedelta(days=n)


@dataclass
class Ticket:
    key: int
    wave: int
    rule: str
    signal: pd.Timestamp
    due: pd.Timestamp
    anchor: pd.Timestamp
    floor: float
    picks: list
    budget: float
    assets: dict = field(default_factory=dict)
    index_in: float = 0
    peak: float = 0
    sale: object = None
    due_out: object = None
    why: str = ''
    index_out: float = 0
    sold: object = None
    canceled: bool = False

    def intent(self, t, reason, r):
        if self.sale is None:
            self.sale, self.why = t, reason
            self.due_out = max(after(t,r.delay),after(self.due,r.lock))

    def enter(self, row, quotes, cash, r, fills):
        # Each order has an independent limit on spend. An unfilled slot stays cash.
        allocation = min(self.budget, cash) / r.slots
        for name in self.picks:
            price = quotes[name]
            if not isfinite(price) or price <= 0:
                fills.append([self.key,day(row.Index),'缺价撤单',name,0,None,0])
                continue
            qty = floor(allocation / (price*(1+r.slip)))
            if not qty:
                fills.append([self.key,day(row.Index),'超预算撤单',name,0,price,0])
                continue
            cost = qty * price*(1+r.slip)
            self.assets[name] = dict(qty=qty,cost=cost,last=price,proceeds=0.,exit=None)
            fills.append([self.key,day(row.Index),'买入',name,qty,price,-cost])
        if not self.assets:
            self.canceled = True
            return 0.
        self.index_in = self.peak = row.close
        return self.cost

    @property
    def cost(self):
        return sum(v['cost'] for v in self.assets.values())

    @property
    def proceeds(self):
        return sum(v['proceeds'] for v in self.assets.values())

    def mark(self, k):
        return sum(v['qty']*v['last']*k for v in self.assets.values() if v['exit'] is None)

    def settle(self, row, quotes, k, fills):
        paid, missing = 0., 0
        for name,v in self.assets.items():
            if v['exit'] is not None:
                continue
            price = quotes[name]
            if not isfinite(price) or price <= 0:
                missing += 1
                continue  # last price for mark only; retry the actual sale next day
            v['last'] = price
            if self.due_out is not None and row.Index >= self.due_out:
                v['exit'] = row.Index
                v['proceeds'] = v['qty']*price*k
                paid += v['proceeds']
                fills.append([self.key,day(row.Index),'卖出',name,v['qty'],price,v['proceeds']])
        if all(v['exit'] is not None for v in self.assets.values()):
            self.sold,self.index_out = row.Index,row.close
        return paid,missing

    def guard(self):
        draw = .04 if self.peak >= self.index_in*1.10 else .06
        return max(self.floor,self.peak*(1-draw))

    def record(self, last, r):
        k = (1-r.fee)*(1-r.slip)
        pnl = self.proceeds + self.mark(k) - self.cost
        state = ('撤销' if self.canceled else '待买' if not self.assets else '已卖' if self.sold
                 else '待卖' if self.sale else '锁定' if last.Index < after(self.due,r.lock) else '可卖')
        idx = ((self.index_out or last.close) / self.index_in * k/(1+r.slip)-1) if self.index_in else None
        return dict(id=self.key,wave=self.wave,rule=self.rule,signal=day(self.signal),
                    plan_buy=day(self.due),entry=day(self.due) if self.assets else '',
                    unlock=day(after(self.due,r.lock)) if self.assets else '',state=state,
                    sell_signal=day(self.sale),plan_sell=day(self.due_out),exit=day(self.sold),
                    reason=self.why,items=len(self.assets),amount=self.cost,pnl=pnl,
                    net=pnl/self.cost if self.cost else None,index_net=idx,
                    index_buy=self.index_in or None,index_exit=self.index_out or None,
                    guard=self.guard() if self.assets else None,
                    days=((self.sold or last.Index)-self.due).days if self.assets else None)


def replay(x,p,fetched,r=Rules(),cache=None, start=None):
    if not (0 < r.part <= .5 and 0<=r.fee<1 and 0<=r.slip<1 and r.slots>0 and
            r.budget>0 and r.lock>=7 and r.delay>=1):
        raise ValueError('非法仓位、费用或账期')
    if cache is None:
        cache = {}
    k = (1-r.fee)*(1-r.slip)
    active, orders, fills, diary, used = [],[],[],[],set()
    cash, index_cash = r.budget,r.budget
    wave, trimmed = 0,False
    for i,t in enumerate(x.itertuples()):
        now,actions,executions = t.Index,[],[]
        missing = 0
        for o in active.copy():
            if now < o.due:
                continue
            if now == o.due:
                cost = o.enter(t,p.loc[now],cash,r,fills)
                if not cost:
                    active.remove(o)
                    executions.append('撤单'+o.rule)
                    continue
                cash -= cost
                index_cash -= cost
                executions.append('买入'+o.rule)
            pay,miss = o.settle(t,p.loc[now],k,fills)
            missing += miss
            cash += pay
            if o.sold:
                active.remove(o)
                index_cash += o.cost*t.close/o.index_in*k/(1+r.slip)
                executions.append('卖出'+o.rule)
            else:
                o.peak = max(o.peak,t.close)
        if cash < -.00001:
            raise ArithmeticError('超出现金预算')
        live = [o for o in active if o.assets and o.sale is None]
        for o in live:
            age = (now-o.due).days
            why = ''
            if r.mode == 'hold':
                continue
            if r.mode == 'ema':
                if t.e12 < t.e20:
                    why='均线转弱'
            elif r.mode == 'fixed14':
                if age+r.delay>=14:
                    why='固定14日'
            elif t.close <= o.guard():
                why = '结构或跟踪止损'
            elif t.close < t.e12 and t.r3 < 0:
                why = '跌破EMA12且3日为负'
            elif age>=13 and t.close < o.index_in*(1+r.slip)/k:
                why = '13日未覆盖成本'
            elif age+r.delay>=55:
                why = '55日到期'
            if why:
                o.intent(now,why,r)
                actions.append('退出'+o.rule+'·'+why)
        if (r.mode not in ('hold','ema','fixed14') and len(live)==2 and not actions
                and t.close>=1.10*live[0].index_in and
                (t.hot or (t.close>=t.ext and live[-1].anchor==t.turn))):
            live[0].intent(now,'双批加速止盈',r)
            actions.append('减仓'+live[0].rule+'·双批加速止盈')
            trimmed = True
        if not active:
            trimmed = False
        # At most one entry per pivot/major low; only B can add to an open A.
        allowed = (i+1>=r.warmup and (start is None or now >= start) and
                   not actions and not executions and not trimmed and
                   all(o.assets and not o.sale for o in active))
        kind,anchor,support,part = '', t.base, 0., r.part
        if allowed:
            if r.mode=='hold':
                if not orders:
                    kind,part = '持有',2*r.part
            elif r.mode=='ema':
                if not active and t.e12>t.e20 and x.e12.iloc[i-1]<=x.e20.iloc[i-1]:
                    kind,part,anchor = '均线',2*r.part,now
            elif (t.pull and r.mode!='A' and ('B',t.turn) not in used and
                  (not active or (len(active)==1 and active[0].rule=='A' and
                   t.turn>active[0].due and t.close>active[0].index_in))):
                kind,anchor,support = 'B',t.turn,t.c
            elif not active and t.repair and r.mode!='B' and ('A',t.base) not in used:
                kind,support = 'A',t.bottom
            if kind:
                if i not in cache:
                    cache[i] = basket(x,p,fetched,i)
                existing = {name for o in active for name in o.assets}
                picks = [name for name in cache[i] if name not in existing][:r.slots]
                if len(picks)==r.slots:
                    if not active:
                        wave += 1
                    used.add((kind,anchor))
                    o = Ticket(len(orders)+1,wave,kind,now,after(now,r.delay),anchor,
                               support,picks,r.budget*part)
                    orders.append(o)
                    active.append(o)
                    actions.append(('加仓' if len(active)>1 else '开仓')+kind)
                else:
                    actions.append('候选不足，暂停')
        value = sum(o.mark(k) for o in active)
        locked = sum(o.mark(k) for o in active if after(o.due,r.lock)>now)
        idxnav = index_cash+sum(o.cost*t.close/o.index_in*k/(1+r.slip)
                                 for o in active if o.index_in)
        diary.append(dict(date=now,signal=' / '.join(actions),fill=' / '.join(executions),
                          nav=cash+value,cash=cash,market=value,locked=locked,
                          exposure=value/(cash+value),index_nav=idxnav,stale_quotes=missing,
                          realized=sum(o.proceeds-o.cost for o in orders if o.sold),
                          wave=wave if active or executions else 0,
                          guard=' / '.join(f'{o.rule} {o.guard():.2f}' for o in active if o.assets)))
    journal=pd.DataFrame(diary).set_index('date')
    amounts=['nav','cash','market','locked','index_nav','realized','exposure']
    journal[amounts]=journal[amounts].astype(float)
    fields=['id','wave','rule','signal','plan_buy','entry','unlock','state','sell_signal',
            'plan_sell','exit','reason','items','amount','pnl','net','index_net','index_buy',
            'index_exit','guard','days']
    summary=pd.DataFrame([o.record(t,r) for o in orders],columns=fields)
    ledger=pd.DataFrame(fills,columns=['id','date','side','item','qty','quote','amount'])
    return journal,summary,ledger,orders


def stats(j,orders,r):
    closed = [o for o in orders if o.sold]
    rounds = sorted({o.wave for o in orders if o.assets})
    complete = [w for w in rounds if all(o.sold for o in orders if o.wave==w and o.assets)]
    gains = [sum(o.proceeds-o.cost for o in closed if o.wave==w) for w in complete]
    realized = sum(o.proceeds-o.cost for o in closed)
    pnl = j.nav.iloc[-1]-r.budget
    return dict(net=pnl/r.budget,dd=(j.nav/j.nav.cummax()-1).min(),realized=realized,
                unrealized=pnl-realized,index_net=j.index_nav.iloc[-1]/r.budget-1,
                rounds=len(rounds),finished=len(complete),wins=sum(v>0 for v in gains),
                batches=len(closed),exposure=j.exposure.mean(),days=int((j.market>0).sum()),
                gaps=int(j.stale_quotes.sum()))
