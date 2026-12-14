"""공개 화면 기본 기준일을 '현재 시점'으로 맞춘 변경 확인.

모두 가짜 데이터(Mock)다. 실제 시세로 확인한 것이 아니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.timeutil import KST
from app.db.models import MarketCalendar, MarketSummary, RadarBar, RadarSignal, Stock
from app.services import market_session, radar, radar_live

MON = date(2026, 12, 14)  # 월요일
FRI = date(2026, 12, 11)


def _at(d: date, h: int, m: int = 0) -> datetime:
    return datetime(d.year, d.month, d.day, h, m, tzinfo=KST)


# ---------- 현재 세션 계산(순수 함수) ----------

@pytest.mark.parametrize("now,phase,current", [
    (_at(MON, 8, 59), "pre", FRI),       # 장 시작 전: 직전 거래일(금)
    (_at(MON, 9, 0), "open", MON),       # 장중: 오늘
    (_at(MON, 15, 29), "open", MON),
    (_at(MON, 16, 20), "closed", MON),   # 장 마감 뒤에도 오늘
    (_at(date(2026, 12, 13), 12), "holiday", FRI),  # 일요일
])
def test_compute_phase_and_current_date(now, phase, current):
    out = market_session.compute(now, {})
    assert out["phase"] == phase and out["current_trade_date"] == current


def test_compute_uses_calendar_holiday():
    # 금요일이 휴장이면 월요일 장 전 기준일은 목요일
    out = market_session.compute(_at(MON, 8), {FRI: False, MON: True})
    assert out["current_trade_date"] == date(2026, 12, 10)
    assert market_session.compute(_at(MON, 10), {MON: False})["phase"] == "holiday"


# ---------- DB ----------

def _stock(s, code, name):
    st = Stock(isin=f"KR7{code}000", short_code=code, name=name, market="KOSPI", status="listed",
               security_type="stock", source_seen={"public_data": "2026-01-01"})
    s.add(st)
    s.flush()
    return st


def _signal(s, st, at, score):
    s.add(RadarSignal(stock_id=st.id, at=at, created_at=at, version="radar-1.0", score=score,
                      features={"bar_at": at.isoformat()}))


@pytest.mark.db
def test_radar_shows_last_session_after_close(sf, monkeypatch):
    monkeypatch.setenv("RADAR_CODES", "900401,900402")
    monkeypatch.setenv("RADAR_AUTO_DISCOVERY", "false")
    with sf() as s:
        s.add(MarketCalendar(trade_date=MON, market="KRX", is_open=True, source="test"))
        a = _stock(s, "900401", "가짜가")
        b = _stock(s, "900402", "가짜나")
        for st in (a, b):
            s.add(RadarBar(stock_id=st.id, at=_at(MON, 15, 19), open=1, high=1, low=1, close=1, volume=1,
                           collected_at=_at(MON, 15, 20)))
        _signal(s, a, _at(MON, 10, 5), 80)
        _signal(s, b, _at(MON, 14, 40), 70)
        _signal(s, b, _at(FRI, 14, 40), 99)  # 지난 거래일 신호는 섞이지 않는다
        s.commit()

        # 장 마감 뒤: 최근 10분이 비어도 그날 장 신호를 보여준다
        out = radar.dashboard(s, _at(MON, 16, 20))
        assert out["mode"] == "last_session" and out["session_date"] == "2026-12-14"
        assert [x["code"] for x in out["items"]] == ["900401", "900402"]
        assert out["discovery"]["anchor"].startswith("2026-12-14T15:19")

        # 다음 날 장 시작 전에도 마지막 거래일(월) 데이터
        tue = _at(MON + timedelta(days=1), 8, 30)
        assert radar.dashboard(s, tue)["session_date"] == "2026-12-14"

        # 장중: 최근 10분만
        live = radar.dashboard(s, _at(MON, 14, 45))
        assert live["mode"] == "live" and [x["code"] for x in live["items"]] == ["900402"]


@pytest.mark.db
def test_live_snapshot_kept_after_close(sf, monkeypatch):
    for f in ("enabled", "live_allowed", "strict"):
        monkeypatch.setattr(radar_live, f, lambda *a: True)
    monkeypatch.setattr(radar_live, "estimates_public", lambda *a: False)
    with sf() as s:
        s.add(MarketCalendar(trade_date=MON, market="KRX", is_open=True, source="test"))
        _stock(s, "900501", "가짜다")
        t = _at(MON, 15, 30)
        radar_live.save(s, "900501", "trade", t, {"price": 1000, "strength": 120})
        radar_live.save(s, "900501", "quote", t, {"bid": 999, "ask": 1000, "bid_qty": 500, "ask_qty": 400})
        s.commit()
        now = _at(MON, 16, 20)
        assert radar_live.dashboard(s, now) == []  # 기존 동작: 장외에는 비움
        at = radar_live.last_snapshot_at(s, now)
        assert at == t
        assert radar_live.dashboard(s, now, at=at)[0]["code"] == "900501"
        assert radar_live.last_snapshot_at(s, _at(MON, 10)) is None  # 장중에는 고정 스냅샷을 쓰지 않음


@pytest.mark.db
def test_public_session_endpoint(sf, monkeypatch):
    from app.api.deps import get_session_factory
    from app.api.main import create_app
    from app.api.routes import public as public_routes
    from app.core.config import get_settings
    from tests.conftest import make_settings

    with sf() as s:
        s.add(MarketCalendar(trade_date=MON, market="KRX", is_open=True, source="test"))
        s.add(MarketCalendar(trade_date=FRI, market="KRX", is_open=True, source="test"))
        for m in ("KOSPI", "KOSDAQ"):
            s.add(MarketSummary(trade_date=FRI, market=m, metrics={}, states=[], algorithm_version="t"))
        s.commit()
    import app.core.timeutil as tu
    monkeypatch.setattr(tu, "now_kst", lambda: _at(MON, 16, 20))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: make_settings()
    app.dependency_overrides[get_session_factory] = lambda: sf
    r = TestClient(app).get("/api/public/session")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["phase"] == "closed" and j["current_trade_date"] == "2026-12-14"
    assert j["confirmed_date"] == "2026-12-11" and j["confirmed_is_current"] is False
    assert public_routes  # 라우터가 등록돼 있음
