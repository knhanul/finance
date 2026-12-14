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


# 종목별 외국인·기관 장중 추정 순매수(KIS HHPTJ04160200 output2).
# 필드명은 KIS 문서 기준이며 실제 응답으로는 아직 확인하지 않았다. 없거나 숫자가 아니면 표시하지 않는다.
ESTIMATE_FIELDS={'foreign':'frgn_fake_ntby_qty','institution':'orgn_fake_ntby_qty','total':'sum_fake_ntby_qty'}


def _num(v):
    try:
        x=float(str(v).replace(',',''))
    except (TypeError,ValueError):
        return None
    return x if x==x and abs(x)<1e15 else None


def parse_estimate(payload):
    """가장 최근 집계 행의 추정 순매수 수량(주). 확정 수급이 아니다."""
    rows=[r for r in (payload or {}).get('rows') or [] if isinstance(r,dict)]
    if not rows: return None
    def order(r):
        v=_num(r.get('bsop_hour_gb'))
        return v if v is not None else -1
    latest=max(rows,key=order) if any(order(r)>=0 for r in rows) else rows[0]
    out={k:_num(latest.get(f)) for k,f in ESTIMATE_FIELDS.items()}
    if all(v is None for v in out.values()): return None
    return {**{k:(int(v) if v is not None else None) for k,v in out.items()},'unit':'주','kind':'장중 추정(확정 아님)'}
