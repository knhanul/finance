"""Comparable-window leadership and theme rotation, not cash-flow measurements."""
from datetime import timedelta
from collections import defaultdict


def rotation(series, memberships, anchor):
    metrics = {}
    for code, bars in series.items():
        lookup = {b['at']: b for b in bars}
        times = [anchor-timedelta(minutes=i) for i in range(15,-1,-1)]
        if not all(t in lookup for t in times):
            continue
        b = [lookup[t] for t in times]
        if any(x['close'] <= 0 or x['volume'] < 0 for x in b):
            continue
        old, new = b[1:6], b[-5:]
        a = sum(x['close']*x['volume'] for x in old)
        z = sum(x['close']*x['volume'] for x in new)
        if a <= 0: continue
        metrics[code] = {'prior_turnover':a,'turnover':z,'acceleration':round(z/a,3),
                         'return_5m':round((b[-1]['close']/b[-6]['close']-1)*100,3)}
    # Same intersection of observed stocks in both windows, ties use code for stability.
    before = sorted(metrics,key=lambda k:(-metrics[k]['prior_turnover'],k))
    after = sorted(metrics,key=lambda k:(-metrics[k]['turnover'],k))
    ranks = {k:i+1 for i,k in enumerate(before)}
    for i,k in enumerate(after):
        metrics[k].update(code=k,rank=i+1,previous_rank=ranks[k],rank_gain=ranks[k]-i-1)
    themes=[]
    for name, members in memberships.items():
        members=set(members); observed=members & metrics.keys()
        if len(observed)<3 or len(observed)/len(members)<.5: continue
        values=[metrics[k] for k in observed]
        prior=sum(v['prior_turnover'] for v in values); current=sum(v['turnover'] for v in values)
        total_prior=sum(v['prior_turnover'] for v in metrics.values()); total_current=sum(v['turnover'] for v in metrics.values())
        if not total_current: continue
        delta=100*(current/total_current-prior/total_prior)
        breadth=sum(v['return_5m']>0 for v in values)/len(values)
        themes.append({'name':name,'observed':len(values),'members':len(members),'observed_codes':sorted(observed),'share_change_pp':round(delta,3),'acceleration':round(current/prior,3),'breadth':round(breadth*100,1),'state':'expanding' if delta>0 and current>prior and breadth>=.6 else 'weakening' if delta<0 and current<prior else 'mixed'})
    leaders=sorted(metrics.values(),key=lambda v:(-v['rank_gain'],-v['acceleration'],v['code']))
    return {'anchor':anchor.isoformat(),'comparable_count':len(metrics),'leaders':[v for v in leaders if v['rank_gain']>0 and v['acceleration']>1 and v['return_5m']>0][:20], 'rotation':sorted(themes,key=lambda v:-v['share_change_pp'])[:20]}
