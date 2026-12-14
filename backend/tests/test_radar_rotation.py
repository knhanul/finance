from datetime import datetime, timedelta, timezone
from app.services.radar_rotation import rotation

A=datetime(2026,12,14,1,0,tzinfo=timezone.utc)
def bars(old,new):
    return [{'at':A-timedelta(minutes=15-i),'close':100+i,'volume':old if i<11 else new} for i in range(16)]

def test_rank_gain_and_theme():
    r=rotation({'a':bars(10,100),'b':bars(20,20),'c':bars(30,60)}, {'T':['a','b','c']},A)
    assert r['comparable_count']==3
    assert r['leaders'][0]['code']=='a' and r['leaders'][0]['rank_gain']==2
    assert r['rotation'][0]['observed']==3

def test_missing_or_future_bar():
    r=rotation({'a':bars(10,100)[:-1], 'b':bars(20,20)}, {'T':['a','b']},A)
    assert r['comparable_count']==1 and not r['rotation'] and not r['leaders']

def test_theme_expansion_and_coverage():
    s={k:bars(10,100) for k in 'abc'} | {'d':bars(100,10)}
    r=rotation(s, {'T':['a','b','c'],'insufficient':['a','b','c','x','y','z','w']},A)
    assert len(r['rotation'])==1 and r['rotation'][0]['state']=='expanding'
    assert r['rotation'][0]['share_change_pp']>0
