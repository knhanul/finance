from datetime import datetime, timedelta, timezone
import pytest
from app.services.radar_math import detect, outcome
from app.services.radar import normalize
from app.core.timeutil import KST


def bars():
    start=datetime(2026,12,14,9,tzinfo=KST)
    return [{'at':start+timedelta(minutes=i),'close':100+i*.2,'high':100+i*.2,'low':99+i*.2,'volume':100 if i<11 else 400} for i in range(16)]


def test_detect():
    f=detect(bars(),[500]*5)
    assert f['ratio']==4 and f['relative_volume']==4 and f['score']>=60
    assert f['breakout_level']<f['price']


def test_gap_and_missing():
    assert detect(bars()[:-1]) is None
    b=bars(); b[3]['at']+=timedelta(minutes=1)
    assert detect(b) is None


def test_cost():
    assert outcome(100,102,25)==1.75
    with pytest.raises(ValueError): outcome(0,1,25)


def test_normalize_completed_only():
    base={'stck_bsop_date':'20261214','stck_cntg_hour':'091500','stck_oprc':'100','stck_hgpr':'102','stck_lwpr':'99','stck_prpr':'101','cntg_vol':'100'}
    now=datetime(2026,12,14,9,16,tzinfo=KST)
    assert len(normalize([base,base,{**base,'stck_cntg_hour':'091600'},{**base,'stck_bsop_date':'20261211'}],now))==1
    assert not normalize([{**base,'cntg_vol':'NaN'}],now)
