"""实时起爆雷达 • astar开发. Read-only market data, no trades."""
from pathlib import Path
import concurrent.futures as cf
import gzip, json, os, time, urllib.request
import numpy as np
import pandas as pd

cfg=json.loads(Path('astar_model.json').read_text())
def clock():
    return pd.Timestamp.now(tz='Asia/Shanghai').tz_localize(None)

def fetch(item):
    body=dict(id=item['id'],type=2,timestamp=int(time.time()),date_range=1440,platform='youpin')
    req=urllib.request.Request('https://firepulse.com.cn/v1/market/facade/quote/skin_k_chart',
        data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=12) as response:
        data=json.load(response)
    if data.get('code')!=200:
        raise ValueError(str(data.get('code')))
    return [row[:6] for row in data['data'] if isinstance(row,list) and len(row)>=6]

def collect(items,day):
    rows=[]
    times={}
    failures=0
    pending={}
    with cf.ThreadPoolExecutor(5) as workers:
        for item in items:
            pending[workers.submit(fetch,item)]=item['name']
            time.sleep(1.1)
            for job in list(pending):
                if not job.done():continue
                name=pending.pop(job)
                try:
                    rows.extend([[name,*r] for r in job.result()])
                    times[name]=clock()
                except Exception:
                    failures+=1
            if failures>=15 and not rows:
                break
            if len(times)%50==0 and times:print('Firepulse',len(times),'失败',failures,flush=True)
        for job,name in pending.items():
            try:
                rows.extend([[name,*r] for r in job.result()])
                times[name]=clock()
            except Exception:
                failures+=1
    return normalize(rows,day),times

def normalize(rows,day):
    raw=pd.DataFrame(rows,columns=['name','ts','o','c','l','h','v'])
    for col in ['ts','o','c','l','h','v']:raw[col]=pd.to_numeric(raw[col],errors='coerce')
    ts=raw.ts.where(raw.ts<1e12,raw.ts/1000)
    raw['date']=pd.to_datetime(ts,unit='s',utc=True,errors='coerce').dt.tz_convert('Asia/Shanghai').dt.tz_localize(None).dt.normalize()
    raw=raw[(raw.date<=day)&(raw.l>0)&(raw.h>=raw[['o','c']].max(axis=1))&(raw.l<=raw[['o','c']].min(axis=1))&(raw.v>=0)].dropna()
    return raw

def scan(raw,day,quotes,prior_day=None,prepare=False):
    raw=raw[raw.date.between(day-pd.Timedelta(days=250),day)]
    dates=pd.date_range(raw.date.min(),day)
    def panel(key):
        return raw.pivot_table(index='date',columns='name',values=key,aggfunc='last').reindex(dates)
    c,v=panel('c'),panel('v')
    r=c/c.shift()-1
    vr=v/v.shift().rolling(20).median().replace(0,np.nan)
    dist=c/c.shift().rolling(20).max()-1
    mom=c/c.shift(7)-1
    ok=(c>=200)&(v.shift().rolling(20).median()>=10)&(v>0)&vr.notna()&dist.notna()
    quiet=r.shift().rolling(5).max()<.08
    burst=(r>=.08)&(vr>=2)&(dist>0)&quiet
    pre=ok&quiet&(r>=-.02)&(r<=.05)&(dist>=-.05)&(dist<=.02)&(vr>=1.3)&(mom>0)
    chase=ok&burst
    score=vr.clip(upper=5)+10*dist.clip(-.1,.1)+5*mom.clip(-.1,.2)
    o,h,l=map(panel,['o','h','l'])
    def cross(x,y):
     return (x>y)&(x.shift()<=y.shift())
    def recent(a,n=3):
     return a.rolling(n).max().eq(1)
    def ema(x,n):
     return x.ewm(span=n,adjust=False).mean()
    low=l.rolling(9,min_periods=1).min()
    span=h.rolling(9,min_periods=1).max()-low
    k=ema(((c-low)*100/span).where(span!=0,50),5)
    def golden(a,b,s):
     dif=ema(c,a)-ema(c,b)
     return cross(dif,ema(dif,s))
    gold=(golden(12,26,9)|golden(5,12,4))&recent(cross(k,ema(k,5)))
    def triple(a,b):
     x,y,z=[c.rolling(i).mean() for i in (a,b,21)]
     bull=(x>y)&(y>z)
     return bull&recent(bull&~bull.shift(fill_value=False))
    ma=triple(5,12)|triple(7,14)
    upper=h-np.maximum(o,c)
    engulf=((upper>=(c-o).abs())&(upper>=.01*c)).shift(fill_value=False)&(c>h.shift())
    floor=np.minimum(o,c)
    needle=((floor-l)>=.2*(c-o).abs())&((floor-l)>=.02*c)&((c-l)/(h-l)>=.6)
    def held(n):
     return needle.shift(n,fill_value=False)&(l.rolling(n).min()>=floor.shift(n))&(c>=c.shift(n))
    pin=held(2)|held(3)
    mid=c.rolling(20).mean()
    width=4*c.rolling(20).std(ddof=0)/mid
    squeeze=(width<=width.rolling(60).quantile(.25))&(width<width.shift(5))
    touch=(l<=mid)&(h>=mid)
    green=(c>o)&(c>mid)&(vr>=1.5)
    boll=squeeze.shift(fill_value=False)&touch&green
    old=gold|ma|pin|engulf
    v1=score.where(pre).rank(axis=1,ascending=False,method='first')<=5
    def prior(x,n):
     return recent(x,n).shift(fill_value=False)
    first=prior(burst.shift(4,fill_value=False),26)
    basket=(c.shift()>=30)&(v.shift().rolling(20).median()>=5)
    index=(1+r.where(basket).clip(-.15,.15).mean(axis=1)).cumprod()*100
    avg=index.rolling(20).mean()
    broad=(c>c.rolling(30).mean()).where(basket&c.rolling(30).mean().notna()).mean(axis=1)
    short=index.pct_change(3,fill_method=None)
    dd=index/index.rolling(14).max()-1
    turn=(broad.shift().rolling(14).min()<.4)&(broad>=.5)&(index>avg)&(short>0)
    start=turn&~turn.shift().rolling(14).max().eq(1)
    rev=start.rolling(7).max().eq(1)&(index>=avg)&(broad>=.45)
    up=(avg>avg.shift(5))&(index>avg)&(broad>=.55)&(short>=0)&(dd>-.03)
    pull=(avg>avg.shift(5))&(index>=avg*.97)&(broad>=.4)&(broad.rolling(14).max()>=.6)&((short<0)|(dd<=-.03))
    reg=pd.Series(np.select([rev,up,pull],['反转启动','牛市主升','牛市回调'],default=''),index=c.index)
    vol20=v.shift().rolling(20).median()
    launch=(r>=.10)&(r<=.40)&(vr>=2)
    history=launch.shift(3).rolling(28).max().eq(1)
    peak=c.shift().rolling(30).max()
    pullback=1-c.shift()/peak
    narrow=width.shift()<=.8*width.shift().rolling(20).max()
    rising=mid.shift()>mid.shift(6)
    recoil=history&narrow&rising&(pullback>=.05)&(pullback<=.25)
    breakout=(c>c.shift().rolling(5).max())&(vr>=1.5)&(c>o)
    loc=np.arange(len(c))[:,None]
    latest=np.maximum.accumulate(np.where(launch.shift(fill_value=False).to_numpy(),loc-1,-100),axis=0)
    price_peak=np.zeros(c.shape)
    band_peak=np.zeros(c.shape)
    for lag in range(1,31):
     active=loc-lag>=latest
     price_peak=np.fmax(price_peak,np.where(active,c.shift(lag).values,0))
     band_peak=np.fmax(band_peak,np.where(active,width.shift(lag).values,0))
    strict=recoil&((loc-latest)>=3)&(price_peak>=peak)&(width.shift()<=.8*band_peak)
    if prepare:
        eligible=(c.iloc[-2]>=72)&(vol20.iloc[-1]>=10)
        focus=strict.iloc[-1]|squeeze.iloc[-2]
        return list(c.columns[eligible&focus]),reg.iloc[-2]
    vol=vol20
    x={'量比':vr,'涨幅':r,'距高':dist,'量能趋势':v.rolling(3).mean()/vol,'7日涨幅':mom,'3日涨幅':c/c.shift(3)-1,'5日涨幅':c/c.shift(5)-1,'7日波动':r.rolling(7).std(),'前量':vol,'带宽':width,'带宽变化':width-width.shift(5),'中轨距离':c/mid-1,'中轨斜率':mid/mid.shift(5)-1,'强度':mom.sub(mom.median(axis=1),axis=0),'四法':old,'收口':squeeze,'前波':first}
    X=pd.DataFrame({k:x[k].iloc[-1] for k in cfg['cols']},dtype=float)
    for key in ['量比','量能趋势','前量']:X[key]=np.log1p(X[key])
    mask=((c>=80)&(vol>=10)&(v>0)&(r.rolling(5).max()<.08)).iloc[-1]
    X=X.loc[mask].replace([np.inf,-np.inf],np.nan).dropna()
    X=X.clip(cfg['lo'],cfg['hi'],axis=1)
    scores=((X-cfg['mean'])/cfg['std'])@np.array(cfg['w'])+cfg['bias']
    ranks=scores.rank(ascending=False,method='first').nsmallest(10)
    if prior_day is not None:ranks=ranks.iloc[:0]
    s=c.copy()*np.nan
    s.loc[day,scores.index]=scores
    x.update({'金叉':gold,'合一':ma,'单针':pin,'吞没':engulf,'中轨放量':boll,'V1':pre,'收盘位置':(c-l)/(h-l).replace(0,np.nan),'下影':(floor-l)/c,'上影':upper/c,'涨量配合':r*vr,'原始分':s})
    F=pd.DataFrame({k:x[k].iloc[-1] for k in cfg['cols2']},dtype=float).loc[ranks.index]
    F=F.replace([np.inf,-np.inf],np.nan).fillna(0).rank(pct=True)
    selected=(F@np.array(cfg['w2'])).rank(ascending=False,method='first')
    level=c.shift().rolling(5).max().iloc[-1]
    fresh=c.iloc[-1].notna()&c.iloc[-2].notna()
    coverage=fresh.sum()/max(1,c.iloc[-2].notna().sum())
    stage=reg.iloc[-1] if coverage>=.85 else ''
    if prior_day is not None:
        ranks,selected,stage=prior_day
    result=[]
    for n in c.columns:
        price=c.at[day,n]
        quoted=False
        if not fresh[n] and n in quotes and pd.notna(c.iloc[-2][n]):
            price=quotes[n]['price']
            quoted=True
        if not np.isfinite(price) or price<80 or not vol.at[day,n]>=10:continue
        base=bool(strict.at[day,n])
        gap=price/level[n]-1
        tags=[]
        if not quoted:
            for label,a in [('二波',strict),('BOLL',boll),('双金叉',gold),('合一',ma),('单针',pin),('吞没',engulf),('V1',v1)]:
                if a.at[day,n]:tags.append(label)
        else:
            if base:tags.append('二波底形')
            if squeeze.iloc[-2][n]:tags.append('昨收口')
        top=n in ranks
        if not (base or top or 'BOLL' in tags or '昨收口' in tags):continue
        fired=base and not quoted and breakout.at[day,n]
        state=('二波放量突破' if fired else 'BOLL中轨放量' if 'BOLL' in tags else
               '突破待核量价' if base and gap>0 else '临近突破' if base and gap>=-.02 else
               'Top10预选' if top else '收口待核中轨' if '昨收口' in tags else '潜伏')
        result.append(dict(name=n,状态=state,现价=price,前5日高收=level[n],偏离=gap,
            今日量=v.at[day,n],全天量比=vr.at[day,n],原榜=ranks.get(n),精选=selected.get(n),
            信号='+'.join(tags) or '—',交叉数=len(tags)+int(top),来源='悠悠挂牌' if quoted else 'Firepulse盘中K',
            环境=stage or '观察',追高提示='偏离超8%' if gap>.08 else '—'))
    return pd.DataFrame(result),stage,coverage,len(ranks)

def valid_quote(q,now):
    at=pd.to_datetime(q.get('quote_time'),errors='coerce')
    return (any(k in str(q.get('platform','')).lower() for k in ('悠悠','youpin'))
            and pd.notna(at) and at.normalize()==now.normalize()
            and 0<=(now-at).total_seconds()<=1800 and q.get('price',0)>0)

def report(z,stage,coverage,items,times,day,raw,quotes,scope=None):
    out=Path('astar_output')
    out.mkdir(exist_ok=True)
    state=Path('astar_state')
    state.mkdir(exist_ok=True)
    now=clock()
    if now.normalize()!=day:raise RuntimeError('跨日，请重新扫描')
    names={i['name']:i['cn'] for i in items}
    count=raw[raw.date==day].name.nunique()
    lines=['# 实时起爆雷达（astar开发）',f'北京时间 {now:%Y-%m-%d %H:%M} · {stage or "仅观察，未放行"}',
           f'全池 {len(items)} 件 · 成功请求 {len(times)} · 今日K {count} · 昨日有K商品中今日覆盖 {coverage:.1%} · 可用补充挂牌 {len(quotes)}',
           '盘中信号可能撤销。全平台累计量代理 ÷ 前20个完整日成交量中位数，非同时刻量比。报价补充仅作观察。',
           '原榜/精选为日线模型盘中试算，未收盘时排名会变化。偏离按前5日最高收盘计算。无下单。','']
    if scope is not None:
        lines[3]=f'定向刷新 {scope} 件。环境、原榜、精选均取昨日完整日K，未作盘中全市场重排。今日仅核验二波底形、昨日BOLL收口及昨日榜单候选。无今日K的挂牌不核量。'
    if not stage:lines+=['**环境未放行，仅列观察，不登记触发。**','']
    if scope is not None:lines.append(f'定向池返回今日K {count}/{scope}，另有有效挂牌 {len(quotes)}/{scope}。突破待核量价仅说明价格越过前5日最高收盘。')
    if not count:lines+=['**接口未返回当日K，无法核验放量。**','']
    log=state/'first.csv'
    events=pd.read_csv(log) if log.exists() else pd.DataFrame()
    if z.empty:
        lines.append('本次无可展示候选。')
    else:
        z['饰品']=z.name.map(names)
        z['采集时间']=[quotes[n]['quote_time'] if src=='悠悠挂牌' else str(times[n])[:19] for n,src in zip(z.name,z.来源)]
        order=['二波放量突破','BOLL中轨放量','突破待核量价','临近突破','Top10预选','收口待核中轨','潜伏']
        z['排序']=z.状态.map(order.index)
        z=z.sort_values(['排序','交叉数','原榜','偏离'],ascending=[True,False,True,True])
        z.to_csv(out/'radar.csv',index=False,encoding='utf-8-sig')
        if stage:
            new=z[z.排序<=2].copy()
            new['日期']=str(day.date())
            if len(new):
                events=pd.concat([events,new],ignore_index=True).drop_duplicates(['日期','name','状态'])
                events=events[events.日期>=str((day-pd.Timedelta(days=90)).date())]
                events.to_csv(log,index=False)
        def fmt(a):
            return '—' if pd.isna(a) else f'{a:g}'
        for title,part in [('交叉优先',z[z.交叉数>=3].head(10)),('全部候选',z)]:
            lines+=['## '+title,'','|饰品|状态|现价|前5日高收|偏离|全天量比|原榜/精选|交叉形态|采集时间|','|---|---|---:|---:|---:|---:|---|---|---|']
            for _,a in part.iterrows():
                vr='—' if pd.isna(a.全天量比) else f'{a.全天量比:.2f}'
                lines.append(f"|{a.饰品.replace('|','／')}|{a.状态}{' ⚠' if a.偏离>.08 else ''}|{a.现价:.2f}|{a.前5日高收:.2f}|{a.偏离:+.1%}|{vr}|{fmt(a.原榜)}/{fmt(a.精选)}|{a.信号}|{a.采集时间[11:]}|")
            lines+=['','⚠ 高于前5日最高收盘超过8%。首次记录指本系统当日第一次观察到，同一商品同一类型每日一次。','']
    if len(events):events.to_csv(out/'first.csv',index=False,encoding='utf-8-sig')
    content='\n'.join(lines)
    (out/'radar.md').write_text(content)
    print(content[:1900])
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'],'a') as f:f.write(content+'\n')

def main():
    items=[i for i in json.loads(Path('firepulse_universe.json').read_text()) if i['id'] and i['name'] not in cfg['exclude']]
    day=clock().normalize()
    yesterday=day-pd.Timedelta(days=1)
    rows=[]
    for item in items:
        path=Path('research_cache')/(str(item['id'])+'.json.gz')
        if not path.exists():continue
        with gzip.open(path) as f:data=json.load(f)['data']
        rows.extend([[item['name'],*r[:6]] for r in data if isinstance(r,list) and len(r)>=6])
    hist=normalize(rows,yesterday)
    prior_day=scope=None
    if hist[hist.date==yesterday].name.nunique()>=.85*len(items):
        prev,_,_,_=scan(hist,yesterday,{})
        ranked=prev.dropna(subset=['原榜']).set_index('name') if len(prev) else pd.DataFrame(columns=['原榜','精选'])
        focus,stage=scan(hist,day,{},prepare=True)
        prior_day=(ranked.原榜,ranked.精选,stage)
        targets=set(focus)|set(ranked.index)
        scope=len(targets)
        print('昨日缓存有效，定向扫描',scope,flush=True)
        live_rows,times=collect([i for i in items if i['name'] in targets],day)
        raw=pd.concat([hist,live_rows[live_rows.date==day]],ignore_index=True)
    else:
        print('昨日缓存不足，按全池模式采集',flush=True)
        raw,times=collect(items,day)
    if raw.empty or raw[raw.date==day-pd.Timedelta(days=1)].name.nunique()<.85*len(items):
        raise RuntimeError('昨日有效日K不足全池85%，拒绝使用过期数据')
    missing=raw[raw.date==day-pd.Timedelta(days=1)]
    missing=missing[(missing.c>=75)&~missing.name.isin(raw[raw.date==day].name)]
    if scope is not None:missing=missing[missing.name.isin(targets)]
    quotes={}
    if len(missing) and os.getenv('STEAMDT_API_KEY'):
        from cs2_scorer import live
        q,_=live.fetch_price_batch(missing.name.tolist(),live.get_api_key(),max_seconds=90)
        quotes={n:a for n,a in q.items() if valid_quote(a,clock())}
    z,stage,coverage,_=scan(raw,day,quotes,prior_day)
    report(z,stage,coverage,items,times,day,raw,quotes,scope)
    if not raw.date.eq(day).any() and not quotes:raise RuntimeError('无当天行情，请检查数据源')

if __name__=='__main__':main()
