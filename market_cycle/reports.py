"""Publish human-readable plans, the reproducible journal and a machine summary."""
import json
from pathlib import Path
from dataclasses import asdict
import pandas as pd
from .engine import day, after, stats, replay
from .signals import Rules, inputs, indicators
from .checks import compare, controls


def fmt(v):
    return f'{v:.2f}' if pd.notna(v) else '—'


def pct(v):
    return f'{v:+.2%}' if pd.notna(v) else '—'


def notes(x,tails,today,j,orders,r):
    d=x.iloc[-1]
    closed=x.index[-1]
    fresh=closed==after(today,-1) and pd.notna(d.breadth)
    lines=['# CS2 大盘波段 · 日报','',
           f'核对日 {day(today)}（北京时间）｜正式收盘 {day(closed)} · **{d.close:.2f}** ｜ {d.phase}','']
    if not fresh:
        lines+=['**暂停新指令。** 还没有昨日完整的指数和饰品截面。下文仅为历史模拟状态。','']
    if not tails.empty:
        lines+=[f'待确认尾行 {day(tails.index[-1])} · {tails.close.iloc[-1]:.2f} 已隔离，不参与信号、成交或估值。','']
    last=j.iloc[-1]
    action=last.signal or ('原批次按规则跟踪' if last.market else '空仓观察')
    lines += [f'截至正式收盘，模型指令为 **{action}**。本页没有连接交易账户。','',
              '| 检查项 | 最新结果 |','|---|---:|',
              f'| 55 日低点与已过天数 | {day(d.base)} · {d.bottom:.2f} · {d.age} 天 |',
              f'| 3 日上涨家数占比 | {pct(d.breadth)}（{int(d.n)} 件） |',
              f'| 3 日 / 7 日涨跌 | {pct(d.r3)} / {pct(d.r7)} |',
              f'| EMA12 / EMA20 | {d.e12:.2f} / {d.e20:.2f} |',
              f'| Vegas 144 / 169 | {d.e144:.2f} / {d.e169:.2f} |',
              f'| 近三个已确认拐点（低高低） | {fmt(d.a)} / {fmt(d.b)} / {fmt(d.c)} |',
              f'| 1.618 / 2 倍延伸观察位 | {fmt(d.ext)} / {fmt(d.ext2)} |',
              f'| 持仓净估值 / 模拟权益 | {last.market:,.2f} / {last.nav:,.2f} 元 |','']
    if d.hot:
        lines+=['七日涨幅达 10% 或收盘高出 EMA12 至少 6%，停止追买。该条件单独出现时不清仓。','']
    lines+=['## 下一步怎么做','']
    if pd.notna(d.turn):
        top=x.high.loc[d.turn:].max()
        if top>=d.c*1.06:
            levels=[top-q*(top-d.c) for q in (.236,.382,.5,.618,.786)]
            lines+=[f'从 {day(d.turn)} 的 {d.c:.2f} 到已见高点 {top:.2f}，'
                    f'若该高点成为下一次确认高点，38.2%～61.8% 回撤的观察区为 **{levels[3]:.2f}～{levels[1]:.2f}**，'
                    f'中点 {levels[2]:.2f}。允许的 23.6%～78.6% 全区间为 {levels[4]:.2f}～{levels[0]:.2f}。'
                    '创出新高后区间随之移动。','']
    lines+=['到价只观察。等新的抬高低点经过两日确认，收盘收复前两日最高价和 EMA12，三日动量为正，'
            '三日广度至少 55%，并满足趋势、冷却与持仓条件后，才允许 B 批。已有 B 批不能重复加 B。','']
    for o in orders:
        if o.canceled or o.sold:
            continue
        if not o.assets:
            lines+=[f'- {o.rule} 批模拟待买，拟在 {day(o.due)} 收盘按预算计算件数。']
        elif o.sale:
            lines+=[f'- {o.rule} 批因{ o.why }已发退出，最早于 {day(o.due_out)} 收盘卖出，有缺价则顺延。']
        else:
            lines+=[f'- {o.rule} 批 {day(o.due)} 买入，按模型最早 {day(after(o.due,r.lock))} 收盘可卖。'
                    f'当前跟踪线 **{o.guard():.2f}**。收盘不高于跟踪线，或跌破当日 EMA12 且三日收益为负，触发退出。'
                    '跟踪线随最高收盘抬升，另有时间退出。']
    return lines+['','模拟只按下一日及以后收盘计价。实际能否卖出以具体物品的解锁时间和盘口为准。','']


def write_report(root,out,today,audit=False,source='local',start=None):
    if audit and start is not None:
        raise ValueError('单独起算和完整样本对照应分开运行')
    r=Rules()
    raw,p,f,tails=inputs(root,today)
    x=indicators(raw,r)
    cache={}
    j,batches,ledger,orders=replay(x,p,f,r,cache,start=start)
    perf=stats(j,orders,r)
    out=Path(out)
    out.mkdir(parents=True,exist_ok=True)
    journal=x.join(j)
    md=notes(x,tails,today,j,orders,r)
    if start is not None:
        md[2:2]=[f'本账本从 {day(start)} 的信号日空仓起步，之前的行情只用于计算指标。','']
    fresh=bool(x.index[-1]==after(today,-1) and pd.notna(x.breadth.iloc[-1]))
    if fresh:
        for o in orders:
            if not o.assets and not o.canceled:
                md.extend([f'### {o.rule} 批待买清单 · 计划收盘日 {day(o.due)}',''])
                md.extend('- '+name.replace('|','｜') for name in o.picks)
                md.append('')
    md+=['## 历史模拟','',f'{day(x.index[0])} 至 {day(x.index[-1])} 共 {len(x)} 天，含前 54 天预热。'
         f'起始 {r.budget:,.0f} 元，卖费 {r.fee:.1%}，买卖各滑点 {r.slip:.1%}。','',
         f'- 饰品组合净值收益 **{pct(perf["net"])}**，最大日收盘回撤 **{pct(perf["dd"])}**。'
         f'已实现 {perf["realized"]:+,.2f} 元，未实现 {perf["unrealized"]:+,.2f} 元（已预扣退出成本）。',
         f'- 共 {perf["rounds"]} 轮，走完 {perf["finished"]} 轮，其中 {perf["wins"]} 轮盈利。'
         f'持仓 {perf["days"]} 天，同金额同日期指数模拟 {pct(perf["index_net"])}。'
         f'持仓缺价累计 {perf["gaps"]} 件次。',
         '- 样本少，包含开发时已看过的行情。日线报价无法保证成交，指数不能直接买入。','',
         '| 批 | 信号 | 买入 | 最早解锁 | 卖出信号 | 卖出或状态 | 净损益（元） | 批次净回报 |','|---|---|---|---|---|---|---:|---:|']
    for o in orders:
        v=o.record(next(x.tail(1).itertuples()),r)
        md+=[f'| {o.wave}{o.rule} | {v["signal"]} | {v["entry"] or "—"} | {v["unlock"] or "—"} | '
             f'{v["sell_signal"] or "—"} | {v["exit"] or v["state"]} | {v["pnl"]:+,.2f} | {pct(v["net"])} |']
    detail=dict(source=source,check_date=day(today),as_of=day(x.index[-1]),rules=asdict(r),stats=perf,
                fresh=fresh,signal_start=day(start),
                last_intent=j.signal.iloc[-1] if fresh else '暂停新指令',trailing=j.guard.iloc[-1],
                pending=[dict(rule=o.rule,entry=day(o.due),items=o.picks) for o in orders
                         if fresh and not o.assets and not o.canceled])
    if audit:
        table,curves=compare(raw,p,f,r,cache)
        journal=journal.join(curves)
        table.to_csv(out/'checks.csv',index=False,float_format='%.8f',encoding='utf-8-sig')
        ctl=controls(x,p,f,cache,r,orders)
        detail['controls']=ctl
        md+=['','## 换规则或提高成本','',
             '| 情景 | 饰品组合 | 最大回撤 | 同金额指数 | 已完结轮数 |','|---|---:|---:|---:|---:|']
        for row in table.itertuples():
            md+=[f'| {row.case} | {pct(row.net)} | {pct(row.dd)} | {pct(row.index_net)} | {row.finished} |']
        md+=['','随机对照只比较这段历史，不能解释为未来胜率。随机日期只取独立完结的单批波段。','',
             '| 条件 | 次数 | 模型 | 随机中位数 | 随机第10～90百分位 |','|---|---:|---:|---:|---:|']
        for key,title in [('baskets','同日随机更换饰品'),('dates',f'同持有期随机调日期（{ctl["matched"]} 轮）')]:
            u=ctl[key]
            if u:
                md+=[f'| {title} | {u["n"]} | {pct(u["actual"])} | {pct(u["median"])} | {pct(u["p10"])} ～ {pct(u["p90"])} |']
            else:
                md+=[f'| {title} | — | 资料不足 | — | — |']
    md+=['','[逐批结果](batches.csv) · [逐件收支](fills.csv) · [每日指标与模拟净值](daily.csv) · [参数与摘要](summary.json)','',
         f'数据版本 `{source}`。本报告可由独立模块重算，无下单或消息推送功能。']
    for frame,name in [(journal.reset_index(),'daily'),(batches,'batches'),(ledger,'fills')]:
        frame.to_csv(out/(name+'.csv'),index=False,float_format='%.8f',encoding='utf-8-sig')
    (out/'summary.json').write_text(json.dumps(detail,ensure_ascii=False,indent=2,allow_nan=False,
                                               default=lambda a:a.item())+'\n',encoding='utf8')
    (out/'latest.md').write_text('\n'.join(md)+'\n',encoding='utf8')
    return md
