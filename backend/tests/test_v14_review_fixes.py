"""검토 보고서(REVIEW_V1_V5) 1차 수정 확인.

모두 가짜 데이터(Mock)다. KIS·DART 실제 응답으로 확인한 것이 아니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.timeutil import KST
from app.db.models import OutlookDisclosure, Stock, StockPriceDaily, SystemSetting
from app.services import ops_status, outlook, radar, radar_live
from app.services import prediction as pred
from app.services.outlook_math import event_kind
from app.services.prediction_math import episodes
from app.services.radar_live_math import parse_estimate
from tests.conftest import USER_SUB, make_settings, session_cookie

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=KST)


# ---------- R-03·P-13: 같은 구간 중복 평가 ----------

def test_episodes_keeps_first_per_window():
    rows = [("A", NOW + timedelta(minutes=m)) for m in (0, 1, 2, 29, 30, 31, 75)] + [("B", NOW)]
    kept = episodes(rows, key=lambda r: r[0], at=lambda r: r[1])
    assert [(k, int((t - NOW).total_seconds() // 60)) for k, t in kept] == [("A", 0), ("B", 0), ("A", 30), ("A", 75)]
    assert len(rows) == 8  # 원본은 그대로


def test_rotation_observation_cooldown(monkeypatch):
    calls = []
    monkeypatch.setattr(pred, "allowed", lambda *a: True)
    data = {"_stock_ids": {"A": 1}, "leaders": [{"code": "A"}],
            "rotation": [{"name": "테마", "state": "expanding", "observed_codes": ["A"]}]}
    seen = SimpleNamespace(execute=lambda s: calls.append(s), scalar=lambda s: NOW - timedelta(minutes=5))
    pred.record_rotation(seen, NOW, data)
    assert calls == []  # 30분 안에 같은 관측이 있으면 쌓지 않음
    fresh = SimpleNamespace(execute=lambda s: calls.append(s), scalar=lambda s: None)
    pred.record_rotation(fresh, NOW, data)
    assert len(calls) == 2


# ---------- O-07: 공시 분류 ----------

@pytest.mark.parametrize("title,kind", [
    ("주권매매거래정지(단일판매ㆍ공급계약체결 관련)", "위험 사건"),
    ("주권매매거래정지해제", "거래 재개"),
    ("주권 매매거래 정지 해제", "거래 재개"),
    ("[기재정정]단일판매ㆍ공급계약체결", "정정·철회 검토"),
    ("단일판매ㆍ공급계약체결", "계약·수주"),
    ("횡령ㆍ배임혐의발생", "위험 사건"),
])
def test_event_kind_order(title, kind):
    assert event_kind(title) == kind


# ---------- R-06: 장중 추정 수급 ----------

def test_parse_estimate_latest_row():
    p = {"rows": [{"bsop_hour_gb": "1", "frgn_fake_ntby_qty": "100", "orgn_fake_ntby_qty": "-5", "sum_fake_ntby_qty": "95"},
                  {"bsop_hour_gb": "3", "frgn_fake_ntby_qty": "1,200", "orgn_fake_ntby_qty": "-300",
                   "sum_fake_ntby_qty": "900"}]}
    e = parse_estimate(p)
    assert e["foreign"] == 1200 and e["institution"] == -300 and e["total"] == 900 and "확정 아님" in e["kind"]
    assert parse_estimate({"rows": [{"x": "1"}]}) is None
    assert parse_estimate(None) is None


# ---------- R-05·OPS-04: 접속키 재사용 ----------

def test_approval_key_reused_within_ttl(monkeypatch):
    posts = []

    class Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"approval_key": f"k{len(posts)}"}

    prov = SimpleNamespace(base_url="https://example.invalid", _credentials=lambda: ("APP", "SEC"),
                           client=SimpleNamespace(post=lambda *a, **k: posts.append(1) or Resp()))
    monkeypatch.setenv("RADAR_WS_APPROVAL_TTL_HOURS", "2")
    radar_live._APPROVAL.clear()
    assert radar_live.approval_key(prov, now=0) == "k1"
    assert radar_live.approval_key(prov, now=3600) == "k1" and len(posts) == 1
    assert radar_live.approval_key(prov, now=7300) == "k2"  # 유효시간이 지나면 새로 받음
    radar_live._APPROVAL.clear()
    assert radar_live.approval_key(prov, now=7301) == "k3"  # 실패 후 버리면 새로 받음


# ---------- DB: R-01 자동 선정, 종목명, 운영 상태 ----------

def _stock(s, code, name, **kw):
    st = Stock(isin=f"KR7{code}000", short_code=code, name=name, market=kw.pop("market", "KOSPI"),
               status=kw.pop("status", "listed"), security_type=kw.pop("security_type", "stock"),
               source_seen={"public_data": "2026-01-01"}, **kw)
    s.add(st)
    s.flush()
    return st


@pytest.mark.db
def test_universe_auto_discovery_uses_public_data(sf, monkeypatch):
    monkeypatch.setenv("RADAR_CODES", "")
    monkeypatch.setenv("RADAR_AUTO_DISCOVERY", "false")
    with sf() as s:
        assert radar.universe(s, NOW) == []
        assert "RADAR_AUTO_DISCOVERY=false" in radar.universe_reason(s, NOW)
        monkeypatch.setenv("RADAR_AUTO_DISCOVERY", "true")
        a, b = _stock(s, "900101", "가짜큰"), _stock(s, "900102", "가짜작은")
        etf = _stock(s, "900103", "가짜ETF", security_type="etf")
        assert "공공데이터" in radar.universe_reason(s, NOW)
        d = date(2026, 12, 11)
        for st, tv in ((a, 9_000), (b, 1_000), (etf, 99_000)):
            s.add(StockPriceDaily(stock_id=st.id, trade_date=d, provider_code="public_data", adjusted=False,
                                  close=100, trading_value=tv))
        # KIS 수정주가가 없어도 선정돼야 한다(기존 오류 원인)
        s.add(StockPriceDaily(stock_id=b.id, trade_date=NOW.date(), provider_code="public_data", adjusted=False,
                              close=100, trading_value=10**9))  # 오늘 자는 쓰지 않음
        s.commit()
        assert [x.short_code for x in radar.universe(s, NOW)] == ["900101", "900102"]
        monkeypatch.setenv("RADAR_CODES", "900102")
        monkeypatch.setenv("RADAR_MAX_CODES", "1")
        assert [x.short_code for x in radar.universe(s, NOW)] == ["900102"]


@pytest.mark.db
def test_outlook_events_have_name_and_reclassify(sf, monkeypatch):
    monkeypatch.setattr(outlook, "allowed", lambda *a: True)
    with sf() as s:
        _stock(s, "900201", "가짜전자")
        s.add(OutlookDisclosure(receipt="20261214000001", received_date=NOW.date(), observed_at=NOW - timedelta(hours=1),
                                payload={"code": "900201", "title": "주권매매거래정지(단일판매ㆍ공급계약체결 관련)",
                                         "kind": "계약", "impact": "미확정 — 옛 분류"}))
        s.commit()
        ev = outlook.events(s, NOW)
    assert ev[0]["name"] == "가짜전자" and ev[0]["kind"] == "위험 사건" and "옛 분류" not in ev[0]["impact"]


@pytest.mark.db
def test_live_dashboard_name_and_estimate(sf, monkeypatch):
    for f in ("enabled", "live_allowed", "strict", "session_open", "estimates_public"):
        monkeypatch.setattr(radar_live, f, lambda *a: True)
    with sf() as s:
        _stock(s, "900301", "가짜반도체")
        radar_live.save(s, "900301", "trade", NOW, {"price": 1000, "strength": 130})
        radar_live.save(s, "900301", "quote", NOW, {"bid": 999, "ask": 1000, "bid_qty": 800, "ask_qty": 200})
        radar_live.save(s, "900301", "estimate", NOW - timedelta(minutes=3),
                        {"rows": [{"bsop_hour_gb": "2", "frgn_fake_ntby_qty": "50", "orgn_fake_ntby_qty": "10",
                                   "sum_fake_ntby_qty": "60"}]})
        s.commit()
        items = radar_live.dashboard(s, NOW + timedelta(seconds=5))
        assert items[0]["name"] == "가짜반도체" and items[0]["estimate"]["foreign"] == 50
        monkeypatch.setattr(radar_live, "estimates_public", lambda *a: False)
        assert radar_live.dashboard(s, NOW + timedelta(seconds=5))[0]["estimate"] is None


@pytest.mark.db
def test_ops_heartbeat_workers_and_checks(sf, monkeypatch):
    monkeypatch.setenv("RADAR_CODES", "005930,000660")
    with sf() as s:
        ops_status.heartbeat(s, "radar", "skipped", reason="KIS 국내 시세 권한 미허용", now=NOW)
        ops_status.heartbeat(s, "outlook", "error", error="실패 token=abcdefSECRET123456789", now=NOW - timedelta(hours=2))
        w = {x["worker"]: x for x in ops_status.workers(s, NOW + timedelta(minutes=1))}
        assert w["radar"]["state"] == "skipped" and not w["radar"]["stale"]
        assert w["outlook"]["state"] == "stale" and "SECRET123456789" not in w["outlook"]["last_error"]
        assert w["intraday"]["state"] == "no_record"
        c = {x["id"]: x for x in ops_status.checks(s, NOW)}
        assert c["calendar"]["status"] != "ok" and c["themes"]["status"] != "ok"
        assert all(x["status"] in ("ok", "warning", "error", "off") for x in c.values())
        f = {x["key"]: x for x in ops_status.flags()}
        assert f["RADAR_CODES"]["value"] == 2
        assert s.get(SystemSetting, "ops.worker.radar") is not None
        assert s.execute(text("select count(*) from system_settings where key like 'ops.worker.%'")).scalar() == 2


@pytest.mark.db
def test_admin_ops_api(sf, tmp_path):
    from app.api.main import create_app

    settings = make_settings(tmp_path)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    c = TestClient(app)
    assert c.get("/api/admin/ops").status_code == 401
    assert c.get("/api/admin/ops", headers=session_cookie(settings, USER_SUB)).status_code == 403
    body = c.get("/api/admin/ops", headers=session_cookie(settings)).json()
    assert {"flags", "workers", "checks"} <= set(body)
    assert "APPKEY" not in str(body) and "TESTAPPKEY" not in str(body)


def test_estimates_hidden_until_switch(monkeypatch):
    monkeypatch.delenv("RADAR_LIVE_ESTIMATES_PUBLIC", raising=False)
    monkeypatch.setattr(radar_live, "license_status", lambda *a: {"kis/investor_flows": "allowed"})
    assert radar_live.estimates_public(None) is False
    monkeypatch.setenv("RADAR_LIVE_ESTIMATES_PUBLIC", "true")
    assert radar_live.estimates_public(None) is True
