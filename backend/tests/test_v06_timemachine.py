"""v0.6 ① 테스트: 시장 스냅샷(특징값·미래 정보 없음)·경제지표 발표 시점 가정·금융 타임머신(당시/이후 구분, 권한).
시세·지표·해설은 모두 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.db.models import AiStory, EconomicIndicatorCatalog, EconomicIndicatorValue, MarketSnapshot
from app.services import archive
from app.services import hidden as hs
from app.services import timemachine as tm
from tests.test_v04_public import _client, _lic
from tests.test_v05_hidden import HDAYS, HLAST, seed_hidden

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"
MACRO = "ecos/statistics"


@pytest.fixture
def adb(sf):
    seed_hidden(sf)
    with sf() as s:
        archive.compute_snapshots(s)
    return sf


def test_snapshots_features(adb):
    with adb() as s:
        rows = archive.snapshot_rows(s, "KOSPI")
        assert len(rows) == len(HDAYS) and rows[0].trade_date == HDAYS[0]
        assert rows[0].features == {} and rows[archive.MIN_DAYS - 2].features == {}
        f = rows[-1].features
        assert set(f) == set(archive.FEATURES)  # 270일 이력 → 모든 특징값
        lv = 1.0
        for r in rows[-20:]:
            lv *= 1 + r.ret_cw / 100
        assert f["ret_20"] == pytest.approx((lv - 1) * 100, abs=1e-3)
        assert f["dd_250"] <= 0 and 0 <= f["breadth_20"] <= 100 and rows[-1].stocks == 25
        assert rows[-1].level == pytest.approx(rows[-2].level * (1 + rows[-1].ret_cw / 100), rel=1e-6)
        # 기준일 이후 자료를 넣어도 과거 특징값은 그대로(미래 정보 없음)
        before = dict(rows[100].features)
        fwd = archive.forward(rows, 100)
        assert fwd["5"] == pytest.approx((rows[105].level / rows[100].level - 1) * 100, abs=0.01)
        assert archive.forward(rows, len(rows) - 3)["5"] is None
        archive.compute_snapshots(s)  # 재실행 멱등
        assert s.get(MarketSnapshot, (rows[100].trade_date, "KOSPI")).features == before
        assert s.scalar(select(MarketSnapshot).where(MarketSnapshot.market == "KOSDAQ")) is None
        info = archive.range_info(s)
        assert info["KOSPI"]["days"] == len(HDAYS) and info["KOSDAQ"]["days"] == 0


def test_macro_release_lag(adb):
    assert tm.period_end("202602", "M") == date(2026, 2, 28)
    assert tm.period_end("2025Q4", "Q") == date(2025, 12, 31)
    assert tm.period_end("2025Q1", "Q") == date(2025, 3, 31)
    assert tm.period_end("20260105", "D") == date(2026, 1, 5)
    assert tm.period_end("2025", "A") == date(2025, 12, 31) and tm.period_end("x", "M") is None
    with adb() as s:
        cat = EconomicIndicatorCatalog(key="fake_cpi", name="가짜 물가", category="price", stat_code="X",
                                       item_code1="Y", cycle="M", unit="%", verified=True)
        s.add(cat)
        s.flush()
        for p, v in (("202511", 2.0), ("202512", 2.1), ("202601", 2.3)):
            s.add(EconomicIndicatorValue(catalog_id=cat.id, period=p, value=Decimal(str(v))))
        s.commit()
        got = {x["key"]: x for x in tm.macro_as_of(s, date(2026, 2, 20))}
        # 1월치는 2/20 기준 아직 발표 전으로 가정(1/31+35일), 12월치가 최신
        assert got["fake_cpi"]["period"] == "202512" and got["fake_cpi"]["change"] == pytest.approx(0.1)
        assert tm.macro_as_of(s, date(2025, 12, 1)) == []


def test_timemachine_then_and_after(adb):
    d = HDAYS[-40]
    with adb() as s:
        hs.run_scan(s, d, trigger_ai=False)
        now = datetime.now(UTC)
        for title, created in (("당시 해설", datetime.combine(d, datetime.min.time(), UTC) + timedelta(hours=8)),
                               ("나중 해설", now)):
            s.add(AiStory(story_type="daily-story", title=title, status="published", published_at=created,
                          data_as_of=f"{d.isoformat()}T15:30:00+09:00", license_scope=[PRICES], created_at=created))
        s.commit()
        out = tm.timemachine(s, d + timedelta(days=1) if (d + timedelta(days=1)) not in HDAYS else d)
        assert out["trade_date"] == d.isoformat() and out["latest"] == HLAST.isoformat()
        assert out["markets"]["KOSPI"]["snapshot"]["features"]["ret_20"] is not None
        assert out["hidden"]["trade_date"] == d.isoformat() and "steady" in out["hidden"]["counts"]
        assert out["leaders"] is None and out["themes"] is None  # 저장된 결과 없음 → 지어내지 않음
        written = {x["story"].title: x["written"] for x in out["_stories"]}
        assert written == {"당시 해설": "at_the_time", "나중 해설": "later"}
        a = out["after"]["markets"]["KOSPI"]
        assert a["forward"]["5"] is not None and a["forward"]["60"] is None and a["to_latest"] is not None
        assert a["series"][0]["date"] < d.isoformat() < a["series"][-1]["date"]
        assert tm.timemachine(s, date(2020, 1, 1)) is None


def test_timemachine_public(adb, tmp_path):
    with adb() as s:
        at = datetime.combine(HLAST, datetime.min.time(), UTC) + timedelta(hours=9)
        s.add(AiStory(story_type="daily-story", title="당시 해설", status="published", published_at=at, created_at=at,
                      data_as_of=f"{HLAST.isoformat()}T15:30:00+09:00", license_scope=[PRICES]))
        s.commit()
    c = _client(adb, tmp_path)
    r = c.get("/api/public/timemachine").json()
    assert r["available"] and r["trade_date"] == HLAST.isoformat()
    assert r["markets"] == {} and "market_KOSPI" in r["hidden_sections"] and r["after"]["markets"] == {}
    assert r["stories"] == [] and r["macro"]["items"] == []
    _lic(adb, "public_web", "allowed", PRICES, MACRO)
    r = c.get(f"/api/public/timemachine?date={HDAYS[-30].isoformat()}").json()
    assert "KOSPI" in r["markets"] and r["after"]["markets"]["KOSPI"]["forward"]["20"] is not None
    assert r["macro"]["items"] == [] and r["hidden_sections"] == {}
    r = c.get(f"/api/public/timemachine?date={HLAST.isoformat()}").json()
    assert r["stories"][0]["written"] == "at_the_time"
    assert c.get("/api/public/timemachine?date=2020-01-01").json()["available"] is False
    assert c.get("/api/public/timemachine?date=bad").status_code == 422


def test_snapshot_job_and_admin(adb, tmp_path):
    from app.core.config import get_settings
    from app.jobs.handlers import REGISTRY, JobContext
    from app.jobs.worker import DEFAULT_SCHEDULE
    from tests.conftest import make_settings, session_cookie

    settings = make_settings(tmp_path)
    with adb() as s:
        out = REGISTRY["archive.snapshots"].run(JobContext(session=s, settings=settings, session_factory=adb), {})
        assert out["KOSPI"]["days"] == len(HDAYS)
    assert any(x["job_type"] == "archive.snapshots" for x in DEFAULT_SCHEDULE)
    c = _client(adb, tmp_path)
    c.app.dependency_overrides[get_settings] = lambda: settings
    assert c.get("/api/admin/archive").status_code == 401
    h = session_cookie(settings)
    assert c.get("/api/admin/archive", headers=h).json()["snapshots"]["KOSPI"]["with_features"] > 0
    assert c.post("/api/admin/archive/snapshots", headers=h).json()["KOSPI"]["days"] == len(HDAYS)
