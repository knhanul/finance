from datetime import datetime, timezone, timedelta
from app.services.radar_live_math import parse_frame, pressure
NOW=datetime(2026,12,14,10,0,5,tzinfo=timezone(timedelta(hours=9)))
def trade():
    f=['0']*46
    for i,v in {0:'005930',1:'100003',2:'70000',12:'10',13:'1000',14:'70000000',18:'130',33:'20261214'}.items(): f[i]=v
    return f

def quote():
    f=['0']*63
    for i,v in {0:'005930',1:'100004',3:'70100',13:'70000',43:'100',44:'200'}.items(): f[i]=v
    return f

def test_trade_batch():
    f=trade(); rows=parse_frame('0|H0STCNT0|002|'+'^'.join(f+f),NOW)
    assert len(rows)==2 and rows[0][3]['strength']==130

def test_quote_pressure():
    t=parse_frame('0|H0STCNT0|001|'+'^'.join(trade()),NOW)[0][3]
    q=parse_frame('0|H0STASP0|001|'+'^'.join(quote()),NOW)[0][3]
    assert pressure(t,q)['watch']

def test_reject_stale_and_bad():
    f=trade(); f[1]='095900'
    assert not parse_frame('0|H0STCNT0|001|'+'^'.join(f),NOW)
    assert not parse_frame('1|H0STCNT0|001|'+'^'.join(trade()),NOW)
    assert not parse_frame('0|H0STCNT0|002|'+'^'.join(trade()),NOW)

def test_no_liquidity():
    assert pressure({'strength':150},{'bid_qty':0,'ask_qty':0}) is None
