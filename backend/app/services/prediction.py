"""Versioned settings, bounded research and prospective outcome report."""
from collections import defaultdict
from datetime import datetime, timedelta, time
from hashlib import sha256
import json
from sqlalchemy import select, func, tuple_, text
from sqlalchemy.dialects.postgresql import insert
from app.core.timeutil import KST
from app.db.models import (MarketIndexDaily, SystemSetting, RadarBar, RadarSignal, RadarResult, Stock, StockPriceDaily, MarketCalendar, OutlookSnapshot, PredictionObservation, PredictionRun)
from app.services.prediction_math import DEFAULT, EPISODE_MINUTES, episodes, weighted, replay, metrics, learn, net
from app.services.outlook import allowed, DS_PRICES

DS='kis/domestic_quotes'
KEY='prediction.radar.weights'

def config(db):
    row=db.get(SystemSetting,KEY)
    return row.value if row else {'weights':DEFAULT,'threshold':60,'cost':25,'slip':5,'version':'radar-1.0'}

def save_config(db, data, actor):
    weighted(dict.fromkeys(DEFAULT,0),data['weights'])
    data={**data,'version':'radar-'+sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()[:16],'actor':actor}
    db.execute(insert(SystemSetting).values(key=KEY,value=data,description='Radar versioned settings').on_conflict_do_update(index_elements=['key'],set_={'value':data,'updated_at':func.now()}))
    db.execute(insert(SystemSetting).values(key=KEY+'.'+data['version'],value=data,description='Immutable radar version').on_conflict_do_nothing())
    db.commit(); return data

def record_rotation(db, now, rotation):
    # Only historical observations actually made by worker, not recreated from today's membership.
    if not allowed(db,DS): return
    ids=rotation.get('_stock_ids',{})
    at=now.replace(second=0,microsecond=0)

    def recent(kind,key):
        # 같은 관측은 평가 구간(30분)에 한 번만 기록한다(매분 중복 관측 방지).
        return db.scalar(select(PredictionObservation.at).where(PredictionObservation.kind==kind,PredictionObservation.key==key,PredictionObservation.at>at-timedelta(minutes=EPISODE_MINUTES),PredictionObservation.at<=at).limit(1)) is not None
    for x in rotation['leaders']:
        if x['code'] not in ids or recent('leader',x['code']): continue
        db.execute(insert(PredictionObservation).values(kind='leader',at=at,key=x['code'],payload={'ids':[ids[x['code']]],'codes':[x['code']],'version':'rotation-v1','data':x}).on_conflict_do_nothing())
    for x in rotation['rotation']:
        codes=x.get('observed_codes',[])
        if x['state']!='expanding' or not codes or any(c not in ids for c in codes): continue
        key=sha256(x['name'].encode()).hexdigest()[:32]
        if recent('theme_rotation',key): continue
        db.execute(insert(PredictionObservation).values(kind='theme_rotation',at=at,key=key,payload={'ids':[ids[c] for c in codes],'codes':codes,'version':'rotation-v1','data':x}).on_conflict_do_nothing())


def research(db, now, start, end, code, horizon, engine, optimize, cfg):
    if not allowed(db,DS): raise PermissionError('KIS 저장·가공 권한 필요')
    if end<start or (end-start).days>90 or end>=now.date(): raise ValueError('완료된 날짜 최대 91일')
    ids=list(db.scalars(select(Stock.id).where(Stock.short_code==code).limit(2)))
    if len(ids)!=1: raise ValueError('종목 미확인 또는 코드 중복: 종목 마스터 확인 필요')
    rows=list(db.scalars(select(RadarBar).where(RadarBar.at>=datetime.combine(start,time.min,KST),RadarBar.at<datetime.combine(end+timedelta(days=1),time.min,KST),RadarBar.stock_id==ids[0]).order_by(RadarBar.at).limit(40001)))
    if len(rows)>40000: raise ValueError('too many bars')
    if not rows: raise ValueError('해당 기간에 저장된 분봉 없음')
    bars=[{**{k:getattr(b,k) for k in ('open','high','low','close','volume')},'at':b.at.astimezone(KST),'collected_at':b.collected_at.astimezone(KST)} for b in rows]
    def run(w, threshold=cfg['threshold']): return replay(bars,w,horizon,cfg['cost'],cfg['slip'],threshold)
    baseline=run(cfg['weights']); result={'code':code,'start':str(start),'end':str(end),'horizon':horizon,'bars':len(bars),'config':cfg,'baseline':metrics(baseline),'warning':'저장 시점 확인된 분봉만 사용. 상대 거래량 보정 없는 연구 모형; 운영 점수와 다를 수 있음. 실제 체결·생존편향·선택편향 미해결. 연구용.'}
    # KOSPI prior-session direction, not a claim about today's market regime.
    sessions=list(db.scalars(select(MarketCalendar.trade_date).where(MarketCalendar.market=='KRX',MarketCalendar.is_open.is_(True),MarketCalendar.trade_date>=start-timedelta(days=15),MarketCalendar.trade_date<=end).order_by(MarketCalendar.trade_date)))
    prior={y:x for x,y in zip(sessions,sessions[1:])}
    index={r.trade_date:r for r in db.scalars(select(MarketIndexDaily).where(MarketIndexDaily.index_code=='0001',MarketIndexDaily.provider_code=='kis',MarketIndexDaily.trade_date.in_(sessions)))}
    regime=defaultdict(list)
    for r in baseline:
        idx=index.get(prior.get(r['at'].date()))
        state='unknown'
        if idx and idx.collected_at<=r['at'] and idx.change_rate is not None:
            state='up' if idx.change_rate>=.5 else 'down' if idx.change_rate<=-.5 else 'flat'
        regime[state].append(r)
    result['prior_kospi_regime']={k:metrics(rs) for k,rs in sorted(regime.items())}
    if optimize:
        # Boundaries fixed by observed session dates, not selected trades.
        days=sorted({b['at'].date() for b in bars})
        if len(days)<15: raise ValueError('최적화에 최소 15개 관측일 필요')
        a,b=days[int(len(days)*.6)],days[int(len(days)*.8)]
        candidates=[cfg['weights'],DEFAULT,{'volume':55,'momentum':20,'breakout':15,'vwap':10},{'volume':25,'momentum':40,'breakout':25,'vwap':10}]
        scored=[]
        for w in candidates:
            rs=run(w); train=metrics([r for r in rs if r['at'].date()<a]); val=metrics([r for r in rs if a<=r['at'].date()<b]);
            if train['evaluated']>=20 and val['evaluated']>=20: scored.append((val['mean_return'],w,train,val,rs))
        if not scored: raise ValueError('최적화 표본 부족')
        _,w,tr,va,rs=max(scored,key=lambda x:x[0]); result['optimization']={'weights':w,'train':tr,'validation':va,'test':metrics([r for r in rs if r['at'].date()>=b]),'auto_applied':False}
    if engine!='none': result['model']=learn(run(cfg['weights'],0),engine)
    return result

def daily_report(db,now,scope=None):
    if not allowed(db,DS_PRICES,*([scope] if scope else [])): return []
    snapshots=db.scalars(select(OutlookSnapshot).where(OutlookSnapshot.target_date>=now.date()-timedelta(days=90),OutlookSnapshot.generated_at<=now).order_by(OutlookSnapshot.target_date,OutlookSnapshot.generated_at)).all()
    days=list(db.scalars(select(MarketCalendar.trade_date).where(MarketCalendar.market=='KRX',MarketCalendar.is_open.is_(True),MarketCalendar.trade_date>=now.date()-timedelta(days=90),MarketCalendar.trade_date<=now.date()).order_by(MarketCalendar.trade_date)))
    buckets=defaultdict(list); seen=set(); codes=set(); observations=[]
    for s in snapshots:
        if s.target_date not in days or s.generated_at.astimezone(KST).date()>s.target_date or (s.generated_at.astimezone(KST).date()==s.target_date and s.generated_at.astimezone(KST).time()>=time(9)): continue
        p=s.payload; items=[('swing',[x['code']]) for x in p.get('swing',[])]+[('emerging',[x['code'] for x in g['members']]) for g in p.get('emerging',[])]+[('follow',[x['code']]) for x in p.get('follow',[])]
        from app.services.outlook import DS_DOCUMENT
        if DS_DOCUMENT in s.datasets and allowed(db,DS_DOCUMENT,*([scope] if scope else [])): items += [('relationship',[x['code']]) for x in p.get('relationships',[])]
        for kind,cs in items:
            cs=sorted(set(cs)); key=(s.target_date,kind,tuple(cs))
            if not cs or key in seen: continue
            seen.add(key); codes.update(cs); observations.append((s.target_date,kind,cs,p.get('version','unknown')))
    if not codes: return []
    unique_codes=set(db.scalars(select(Stock.short_code).where(Stock.short_code.in_(codes)).group_by(Stock.short_code).having(func.count()==1)))
    prices={}
    for p,c in db.execute(select(StockPriceDaily,Stock.short_code).join(Stock,Stock.id==StockPriceDaily.stock_id).where(Stock.short_code.in_(unique_codes),StockPriceDaily.trade_date.in_(days),StockPriceDaily.provider_code=='public_data',StockPriceDaily.adjusted.is_(False),StockPriceDaily.quality_status!='mismatch',StockPriceDaily.updated_at<=now)):
        prices[c,p.trade_date]=p
    for day,kind,cs,version in observations:
        i=days.index(day)
        for h in (1,3,5):
            if i+h>len(days) or days[i+h-1]>=now.date(): continue
            values=[]
            for c in cs:
                path=[prices.get((c,d)) for d in days[i:i+h]]
                if any(not p or not p.volume or not p.open or not p.close or p.open<=0 or p.close<=0 for p in path): continue
                if any(p.change_rate is None or abs(float(p.close/prev.close-1)*100-float(p.change_rate))>.5 for prev,p in zip(path,path[1:])): continue
                values.append(net(float(path[0].open),float(path[-1].close),25,5))
            buckets[kind,version,h].append({'net':sum(values)/len(values) if len(values)==len(cs) else None})
    return [{'kind':k,'version':v,'horizon':h,'unit':'sessions',**metrics(rs)} for (k,v,h),rs in sorted(buckets.items())]

def report(db,now,scope=None):
    output=daily_report(db,now,scope)
    if allowed(db,DS,*([scope] if scope else [])):
        buckets=defaultdict(list)
        # 겹치는 구간의 반복 신호·관측은 첫 건만 평가한다(이전에 쌓인 기록 포함, 삭제 없음).
        sigs=db.execute(select(RadarSignal,RadarResult).join(RadarResult,RadarResult.signal_id==RadarSignal.id).where(RadarSignal.at>=now-timedelta(days=90))).all()
        kept={s.id for s,_ in episodes({s.id:(s,None) for s,_ in sigs}.values(),key=lambda x:(x[0].stock_id,x[0].version),at=lambda x:x[0].at)}
        for s,r in sigs:
            if s.id in kept: buckets['radar',s.version,r.horizon].append({'net':r.net_return if r.status=='evaluated' else None})
        observations=list(db.scalars(select(PredictionObservation).where(PredictionObservation.at>=now-timedelta(days=30)).order_by(PredictionObservation.at.desc()).limit(5000)))
        observations=episodes(observations,key=lambda o:(o.kind,o.key),at=lambda o:o.at)
        pairs=set()
        for obs in observations:
            at=obs.at.astimezone(KST).replace(second=0,microsecond=0)+timedelta(minutes=1)
            for sid in obs.payload.get('ids',[]):
                for offset in (0,4,29): pairs.add((sid,at+timedelta(minutes=offset)))
        bar_lookup={}; pairs=sorted(pairs)
        for i in range(0,len(pairs),2000):
            for a in db.scalars(select(RadarBar).where(tuple_(RadarBar.stock_id,RadarBar.at).in_(pairs[i:i+2000]))):
                bar_lookup[a.stock_id,a.at]=a
        for obs in observations:
            at=obs.at.astimezone(KST).replace(second=0,microsecond=0)+timedelta(minutes=1)
            members=obs.payload.get('ids',[])
            if not members: continue
            for h in (5,30):
                end=at+timedelta(minutes=h-1)
                if end+timedelta(minutes=35)>now or end.date()!=at.date() or end.time()>=time(15,30): continue
                vals=[]
                for sid in members:
                    a=bar_lookup.get((sid,at)); z=bar_lookup.get((sid,end))
                    if a and z and a.volume>0 and z.volume>0: vals.append(net(a.open,z.close,25,5))
                buckets[obs.kind,obs.payload.get('version','rotation-v1'),h].append({'net':sum(vals)/len(vals) if len(vals)==len(members) else None})
        output += [{'kind':k,'version':v,'horizon':h,'unit':'minutes',**metrics(rs)} for (k,v,h),rs in sorted(buckets.items())]
    return output


REPORT_KEY='prediction.public_report'

def public_report(db,now):
    row=db.get(SystemSetting,REPORT_KEY)
    if not row: return {'report':[],'as_of':None,'stale':True}
    value=row.value
    as_of=datetime.fromisoformat(value['as_of'])
    rows=[]
    for r in value['report']:
        datasets=[DS] if r['unit']=='minutes' else [DS_PRICES]
        if r['kind']=='relationship':
            from app.services.outlook import DS_DOCUMENT
            datasets.append(DS_DOCUMENT)
        if all(allowed(db,d,'public_web') for d in datasets): rows.append(r)
    return {'report':rows,'as_of':value['as_of'],'stale':now-as_of>timedelta(minutes=20)}

def refresh_public(db,now):
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(710020)')): return False
    value={'as_of':now.isoformat(),'report':report(db,now,'public_web')}
    db.execute(insert(SystemSetting).values(key=REPORT_KEY,value=value,description='Public research scorecard cache').on_conflict_do_update(index_elements=['key'],set_={'value':value,'updated_at':func.now()}))
    db.commit(); return True
