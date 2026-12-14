"""Pure, causal intraday features. Scores are not probabilities."""
from datetime import datetime, timedelta
from statistics import median
from math import isfinite

VERSION = 'radar-1.0'
HORIZONS = (5, 30)


def detect(bars, baselines=None):
    """bars: chronological completed one-minute bars; no gap in last 15 minutes."""
    if len(bars) < 16:
        return None
    b = bars[-16:]
    if any(y['at']-x['at'] != timedelta(minutes=1) for x,y in zip(b,b[1:])):
        return None
    if any(x['close'] <= 0 or x['volume'] < 0 for x in b):
        return None
    p = b[-1]['close']
    recent = sum(x['volume'] for x in b[-5:])
    previous = sum(x['volume'] for x in b[-15:-5])/2
    if previous <= 0:
        return None
    ratio = recent/previous
    ret = (p/b[-6]['close']-1)*100
    high = max(x['high'] for x in b[-11:-1])
    low = min(x['low'] for x in b[-11:-1])
    v = sum(x['volume'] for x in b)
    vwap = sum(x['close']*x['volume'] for x in b)/v if v else p
    rel = recent/median(baselines) if baselines and len(baselines)>=5 and median(baselines)>0 else None
    parts = {'volume': min(100,max(0,(ratio-1)*50)), 'momentum': min(100,max(0,ret*40)),
             'breakout': 100 if p>high else 50 if p>high*.995 else 0,
             'vwap': min(100,max(0,(p/vwap-1)*10000))}
    score = round(sum(parts[k]*w for k,w in [('volume',.4),('momentum',.25),('breakout',.2),('vwap',.15)]),1)
    if rel is not None:
        score=round(.85*score+.15*min(100,max(0,(rel-1)*50)),1)
    return {'score':score,'ratio':round(ratio,2),'return_5m':round(ret,3),'relative_volume':round(rel,2) if rel is not None else None,
            'vwap_proxy':round(vwap,2),'breakout_level':high,'invalid_level':low,'components':parts,
            'price':p,'volume_5m':recent,'turnover_proxy':sum(x['close']*x['volume'] for x in b[-5:])}


def outcome(entry, exit_price, cost_bps):
    if entry<=0 or exit_price<=0 or not all(isfinite(x) for x in (entry,exit_price,cost_bps)) or cost_bps<0:
        raise ValueError('invalid prices/cost')
    return round((exit_price/entry-1)*100-cost_bps/100,4)
