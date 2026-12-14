from datetime import datetime, date, timedelta
from types import SimpleNamespace
from app.core.timeutil import KST
from app.services import outlook
from app.ai.requests import BUILDERS


def test_snapshot_scope_filter(monkeypatch):
    row=SimpleNamespace(payload={'market':{},'relationships':[1],'disclosures':[2],'news':[3]},datasets=[outlook.DS_PRICES,outlook.DS_DOCUMENT,outlook.DS_DART,outlook.DS_NEWS])
    monkeypatch.setattr(outlook,'allowed',lambda db,ds,*scope: ds in (outlook.DS_PRICES,outlook.DS_DART))
    p,ds=outlook.filtered(None,row,'ai_transfer')
    assert p=={'market':{},'disclosures':[2]}
    assert ds==[outlook.DS_PRICES,outlook.DS_DART]
    assert row.payload['news']==[3]


def test_schedule_windows():
    day=date(2026,12,14); nxt=day+timedelta(days=1)
    db=SimpleNamespace(get=lambda *a:SimpleNamespace(is_open=True),scalar=lambda *a:nxt)
    assert outlook.target_for(db,datetime(2026,12,14,8,tzinfo=KST))==(day,'pre',True)
    assert outlook.target_for(db,datetime(2026,12,14,10,tzinfo=KST)) is None
    assert outlook.target_for(db,datetime(2026,12,14,18,tzinfo=KST))==(nxt,'post',False)
    db.get=lambda *a:None
    assert outlook.target_for(db,datetime(2026,12,14,8,tzinfo=KST)) is None


def test_builders_registered():
    assert {'outlook-pre','outlook-post'}<=set(BUILDERS)
