from datetime import datetime, timedelta
from types import SimpleNamespace
from app.core.timeutil import KST
from app.services import prediction as p
from app.api.routes.prediction import Settings
from app.services.prediction_math import DEFAULT


def test_public_cache_rechecks_dataset_permission(monkeypatch):
    now=datetime(2026,12,14,10,tzinfo=KST)
    row=SimpleNamespace(value={'as_of':(now-timedelta(minutes=25)).isoformat(),'report':[{'kind':'radar','unit':'minutes'},{'kind':'swing','unit':'sessions'},{'kind':'relationship','unit':'sessions'}]})
    db=SimpleNamespace(get=lambda *a:row)
    monkeypatch.setattr(p,'allowed',lambda db,ds,*scope: ds==p.DS_PRICES)
    out=p.public_report(db,now)
    assert out['stale'] and out['report']==[{'kind':'swing','unit':'sessions'}]
    monkeypatch.setattr(p,'allowed',lambda *a:False)
    assert p.public_report(db,now)['report']==[]


def test_rotation_observations_freeze_members(monkeypatch):
    calls=[]; db=SimpleNamespace(execute=lambda stmt:calls.append(stmt.compile().params),scalar=lambda stmt:None)
    monkeypatch.setattr(p,'allowed',lambda *a:True)
    now=datetime(2026,12,14,10,0,23,tzinfo=KST)
    p.record_rotation(db,now,{'_stock_ids':{'A':1,'B':2,'C':3},'leaders':[{'code':'A'}],'rotation':[{'name':'테마','state':'expanding','observed_codes':['A','B','C']},{'name':'약화','state':'weakening','observed_codes':['A']}]})
    assert len(calls)==2 and calls[0]['payload']['ids']==[1] and calls[1]['payload']['ids']==[1,2,3]
    assert calls[0]['at'].second==0


def test_default_settings_and_empty_cache():
    db=SimpleNamespace(get=lambda *a:None)
    assert p.config(db)['weights']==DEFAULT
    assert p.public_report(db,datetime.now(KST))['report']==[]
    assert Settings().model_dump()['slip']==5
