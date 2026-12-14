"""Strict KRX public quote frame parsing; no execution/account data."""
from datetime import datetime
from math import isfinite


def parse_frame(frame, now):
    parts=frame.split('|',3)
    if len(parts)!=4 or parts[0]!='0' or parts[1] not in ('H0STCNT0','H0STASP0'):
        return []
    try:
        count=int(parts[2]); fields=parts[3].split('^')
        if not 0<count<=100 or len(fields)%count: return []
        width=len(fields)//count
        if width not in ({46,47} if parts[1]=='H0STCNT0' else {59,63}): return []
    except ValueError: return []
    out=[]
    for i in range(count):
        f=fields[i*width:(i+1)*width]
        try:
            if len(f[0])!=6 or not f[0].isdigit(): continue
            at=datetime.strptime(now.strftime('%Y%m%d')+f[1],'%Y%m%d%H%M%S').replace(tzinfo=now.tzinfo)
            if not -2 <= (now-at).total_seconds() <= 30 or not '090000'<=f[1]<'153000': continue
            if parts[1]=='H0STCNT0':
                if f[33]!=now.strftime('%Y%m%d'): continue
                d=dict(price=float(f[2]),volume=float(f[12]),cumulative_volume=float(f[13]),turnover=float(f[14]),strength=float(f[18])); kind='trade'
                if d['price']<=0 or d['volume']<=0: continue
            else:
                d=dict(ask=float(f[3]),bid=float(f[13]),ask_qty=float(f[43]),bid_qty=float(f[44])); kind='quote'
                if not 0<d['bid']<d['ask']: continue
            if not all(isfinite(v) and v>=0 for v in d.values()): continue
            out.append((f[0],kind,at,d))
        except (ValueError,IndexError): continue
    return out


def pressure(trade, quote):
    if not trade or not quote: return None
    total=quote['bid_qty']+quote['ask_qty']
    if total<=0: return None
    imbalance=(quote['bid_qty']-quote['ask_qty'])/total
    spread=100*(quote['ask']-quote['bid'])/((quote['ask']+quote['bid'])/2)
    return {'imbalance':round(imbalance,4),'spread_pct':round(spread,4),'strength':trade['strength'],
            'watch':imbalance>=.2 and trade['strength']>=120 and spread<=.5}
