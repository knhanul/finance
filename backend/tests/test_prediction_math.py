from datetime import datetime,timedelta
import pytest
from app.core.timeutil import KST
from app.services.prediction_math import DEFAULT, weighted, net, replay, split, learn, metrics


def bars(late=False):
    start=datetime(2026,11,2,9,tzinfo=KST)
    return [dict(at=start+timedelta(minutes=i),collected_at=start+timedelta(minutes=i+1+(2 if late else 0)),open=100+i,close=100+i,high=100+i,low=100+i,volume=100+i*10) for i in range(50)]


def test_cost_and_weights():
    assert weighted(dict.fromkeys(DEFAULT,50),DEFAULT)==50
    assert net(100,100,25,5)<-.25
    with pytest.raises(ValueError): weighted(dict.fromkeys(DEFAULT,50),dict.fromkeys(DEFAULT,0))


def test_late_data_excluded():
    assert not replay(bars(True),DEFAULT,threshold=0)
    assert replay(bars(),DEFAULT,threshold=0)


def test_future_entry_and_no_overlap():
    b=bars(); r=replay(b,DEFAULT,threshold=0)
    assert r[0]['net']==net(b[18]['open'],b[22]['close'],25,5)
    assert all(a['end']<=z['at'] for a,z in zip(r,r[1:]))


def test_split_and_missing():
    t=datetime(2026,11,1,9,tzinfo=KST)
    rs=[{'at':t+timedelta(days=i),'end':t+timedelta(days=i,minutes=5),'net':1} for i in range(20)]
    a,b,c=split(rs); assert a[-1]['end']<b[0]['at']<c[0]['at']
    assert metrics([{'net':None},{'net':1}])['excluded']==1
    with pytest.raises(ValueError): learn(rs)

@pytest.mark.parametrize('engine',['lightgbm','xgboost'])
def test_model(engine):
    t=datetime(2026,11,1,9,tzinfo=KST)
    rs=[{'at':t+timedelta(days=i,minutes=j*5),'end':t+timedelta(days=i,minutes=j*5+4),'net':(-1 if j%2 else 1),'x':[j%2, j, 0, 1]} for i in range(30) for j in range(12)]
    result=learn(rs,engine); assert result['test']>=50 and 0<=result['brier']<=1 and result['deployment']=='research_only'
