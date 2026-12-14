"""Causal research tools. Returns in percent; scores are not probabilities."""
from datetime import timedelta
from math import isfinite
from statistics import mean
from app.services.radar_math import detect

DEFAULT={'volume':40,'momentum':25,'breakout':20,'vwap':15}
KEYS=tuple(DEFAULT)
# 같은 종목·관측이 매분 반복 기록되면 겹치는 구간이 여러 번 평가돼 성적이 부풀려진다.
# 가장 긴 평가 구간(30분) 동안은 첫 신호만 평가한다.
EPISODE_MINUTES=30


def episodes(rows, key, at, minutes=EPISODE_MINUTES):
    """key 별로 시간순 첫 행과, 직전에 채택한 행에서 minutes 이상 지난 행만 남긴다(기록은 지우지 않음)."""
    last={}; out=[]
    for r in sorted(rows,key=at):
        k=key(r); t=at(r)
        if k in last and t-last[k]<timedelta(minutes=minutes): continue
        last[k]=t; out.append(r)
    return out

def weighted(parts, weights, relative=None):
    if set(weights)!=set(KEYS) or any(not isfinite(v) or v<0 for v in weights.values()) or sum(weights.values())<=0:
        raise ValueError('invalid weights')
    score=sum(parts[k]*weights[k] for k in KEYS)/sum(weights.values())
    if relative is not None: score=.85*score+.15*min(100,max(0,(relative-1)*50))
    return round(score,1)

def net(entry, exit, cost, slip):
    if not all(isfinite(x) for x in (entry,exit,cost,slip)) or min(entry,exit)<=0 or min(cost,slip)<0 or slip>=10000: raise ValueError('invalid execution')
    return 100*(exit*(1-slip/10000)/(entry*(1+slip/10000))-1)-cost/100

def metrics(rows):
    vals=[r['net'] for r in rows if r.get('net') is not None]
    return {'count':len(rows),'evaluated':len(vals),'excluded':len(rows)-len(vals),'win_rate':round(100*sum(x>0 for x in vals)/len(vals),2) if vals else None,'mean_return':round(mean(vals),4) if vals else None}

def replay(bars, weights, horizon=5, cost=25, slip=5, threshold=60):
    """Replay stored observed bars, never enter at signal close. No overlapping trades per stock."""
    bars=sorted(bars,key=lambda b:b['at']); lookup={b['at']:b for b in bars}; out=[]; next_at=None
    for i in range(15,len(bars)):
        window=bars[i-15:i+1]; t=window[-1]['at']; decision=t+timedelta(minutes=2)
        if not 9*60<=t.hour*60+t.minute<15*60+30: continue
        if next_at and decision<next_at: continue
        if any(b['collected_at']>decision for b in window): continue
        f=detect(window)
        if not f: continue
        score=weighted(f['components'],weights)
        if score<threshold: continue
        entry=decision+timedelta(minutes=1); end=entry+timedelta(minutes=horizon-1)
        if end.date()!=t.date() or end.hour*60+end.minute>=930: continue
        a=lookup.get(entry); z=lookup.get(end)
        value=None
        if a and z and a['volume']>0 and z['volume']>0: value=net(a['open'],z['close'],cost,slip)
        out.append({'at':decision,'end':end+timedelta(minutes=1),'net':value,'score':score,'x':[f['components'][k] for k in KEYS]})
        next_at=end+timedelta(minutes=1)
    return out

def split(rows):
    """Split entire sessions, purge overlapping labels; test never used for tuning."""
    rows=sorted(rows,key=lambda r:r['at'])
    days=sorted({r['at'].date() for r in rows})
    if len(days)<15: raise ValueError('at least 15 sessions required')
    a,b=days[int(len(days)*.6)],days[int(len(days)*.8)]
    return ([r for r in rows if r['at'].date()<a and r['end'].date()<a], [r for r in rows if a<=r['at'].date()<b and r['end'].date()<b], [r for r in rows if r['at'].date()>=b])

def learn(rows, engine='lightgbm'):
    """Research-only calibrated held-out probabilities; no automatic live deployment."""
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import brier_score_loss, log_loss
    train,val,test=split([r for r in rows if r['net'] is not None])
    if any(len(rs)<50 for rs in (train,val,test)): raise ValueError('each split needs 50 observations')
    def xy(rs): return [r['x'] for r in rs],[int(r['net']>0) for r in rs]
    x,y=xy(train); vx,vy=xy(val); tx,ty=xy(test)
    if any(len(z)<50 or len(set(z))<2 for z in (y,vy,ty)): raise ValueError('each split needs 50 observations and both classes')
    if engine=='lightgbm':
        from lightgbm import LGBMClassifier
        model=LGBMClassifier(n_estimators=50,max_depth=3,num_leaves=7,random_state=42,verbosity=-1,n_jobs=1)
    elif engine=='xgboost':
        from xgboost import XGBClassifier
        model=XGBClassifier(n_estimators=50,max_depth=3,random_state=42,n_jobs=1)
    else: raise ValueError('unknown engine')
    model.fit(x,y)
    def raw(xs): return [[float(p[1])] for p in model.predict_proba(xs)]
    calibrator=LogisticRegression().fit(raw(vx),vy)
    p=calibrator.predict_proba(raw(tx))[:,1]
    bins=[]
    for i in range(5):
        indices=[j for j,q in enumerate(p) if i/5<=q< (i+1)/5 or i==4 and q==1]
        if indices: bins.append({'count':len(indices),'predicted':float(mean(p[j] for j in indices)),'observed':mean(ty[j] for j in indices)})
    return {'engine':engine,'train':len(y),'calibration':len(vy),'test':len(ty),'brier':float(brier_score_loss(ty,p)),'log_loss':float(log_loss(ty,p,labels=[0,1])),'baseline_brier':mean((q-mean(y))**2 for q in ty),'bins':bins,'heldout_examples':[{'at':r['at'].isoformat(),'positive_net_probability':round(float(q),4),'positive_net_observed':bool(y)} for r,q,y in zip(test[-20:],p[-20:],ty[-20:])],'date_ranges':{k:[rs[0]['at'].date().isoformat(),rs[-1]['at'].date().isoformat()] for k,rs in [('train',train),('calibration',val),('test',test)]},'deployment':'research_only'}
