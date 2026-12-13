"""v1.0 ① 통합 테스트·데이터 정확성 점검.

가짜 시세(25종목·270거래일, Mock)로 장 마감 후 일정 순서대로 작업을 **실제 작업 처리기(REGISTRY)** 로 돌리고,
공개 API 전부가 오류 없이 응답하는지, 화면끼리 숫자가 맞는지, 정확성 점검이 정상 데이터는 통과시키고
일부러 넣은 오류는 찾아내는지 확인한다. 외부 API·AI 는 호출하지 않는다.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import (
    AiJob,
    DataAccuracyRun,
    DataLicense,
    FinancialStatement,
    MarketCalendar,
    MarketSnapshot,
    Stock,
    StockPriceDaily,
)
from app.jobs.handlers import REGISTRY, JobContext
from app.services import accuracy, personal
from app.services import themes as th
from tests.conftest import USER_SUB, make_settings, session_cookie
from tests.test_v05_hidden import HDAYS, seed_hidden

pytestmark = [pytest.mark.db, pytest.mark.mock]

LAST = HDAYS[-1]


def _allow_all(sf) -> None:
    with sf() as s:
        s.execute(update(DataLicense).values(public_web="allowed", ai_transfer="allowed"))
        s.commit()


@pytest.fixture
def idb(sf):
    seed_hidden(sf)
    with sf() as s:
        st = {x.short_code: x for x in s.scalars(select(Stock))}
        a = th.create_theme(s, name="가짜 통합A", level=1, slug="fake-int-a")
        b = th.create_theme(s, name="가짜 통합B", level=1, slug="fake-int-b")
        for code in ("800001", "800002", "800003"):
            th.link_stock(s, a, st[code], relation_type="direct")
        for code in ("800100", "800101", "800102", "800004"):
            th.link_stock(s, b, st[code], relation_type="indirect")
        u = personal.ensure_user(s, USER_SUB, "가짜회원")
        personal.add_item(s, u, "stock", "800001")
        personal.add_item(s, u, "theme", "fake-int-a")
        s.commit()
    return sf


def _run(sf, settings, job_type: str, params: dict | None = None):
    with sf() as s:
        return REGISTRY[job_type].run(JobContext(session=s, settings=settings, session_factory=sf), params or {})


def test_pipeline_public_api_and_accuracy(idb, tmp_path):
    settings = make_settings(tmp_path)
    _allow_all(idb)
    d = LAST.isoformat()
    hist = {"start": HDAYS[-25].isoformat(), "end": d}

    # 1) 과거 이력(관리자가 처음 한 번 실행) → 장 마감 후 일정 순서
    assert _run(idb, settings, "analysis.leaders", hist)["days"] == 25
    assert _run(idb, settings, "themes.scores", hist)["days"] == 25
    assert _run(idb, settings, "analysis.hidden", {"start": HDAYS[-5].isoformat(), "end": d})["days"] == 5
    _run(idb, settings, "analysis.market_summary", {"trade_date": d})
    _run(idb, settings, "analysis.leaders", {"trade_date": d})
    _run(idb, settings, "themes.scores", {"trade_date": d})
    _run(idb, settings, "analysis.hidden", {"trade_date": d})
    snaps = _run(idb, settings, "archive.snapshots")
    assert snaps["KOSPI"]["days"] == len(HDAYS)
    ai = _run(idb, settings, "ai.enqueue", {"job_type": "market-summary", "trade_date": d})
    assert ai["status"] == "queued"  # AI Worker 가 없어도 큐에 쌓일 뿐 나머지는 계속된다
    _run(idb, settings, "alerts.generate", {"trade_date": d})
    daily = _run(idb, settings, "reports.build", {"kind": "daily", "trade_date": d})
    weekly = _run(idb, settings, "reports.build", {"kind": "weekly", "trade_date": d})
    acc = _run(idb, settings, "quality.accuracy", {"date": d})
    assert acc["status"] == "ok", acc

    # 2) 공개 API: 모든 화면이 오류 없이 응답(AI Worker 미가동 상태)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: idb
    c = TestClient(app)
    paths = ["/home", "/stories", "/market", "/indices", "/macro", "/leaders", "/leaders/800001", "/flows",
             "/themes", "/themes/fake-int-a", "/hidden", "/stocks/800001", f"/timemachine?date={d}",
             "/similar", "/history/leaders", "/history/themes", "/longterm", "/graph", "/reports",
             f"/reports/{daily['report_id']}", f"/reports/{weekly['report_id']}"]
    got = {}
    for p in paths:
        r = c.get("/api/public" + p)
        assert r.status_code == 200, (p, r.status_code, r.text[:200])
        got[p] = r.json()

    # 큰 응답은 gzip 압축(성능)
    big = c.get("/api/public/leaders", headers={"Accept-Encoding": "gzip"})
    assert big.headers.get("content-encoding") == "gzip" and len(big.content) > 1024

    # 3) 화면 사이 숫자 일치
    with idb() as s:
        ks = {r.trade_date: r for r in s.scalars(select(MarketSnapshot).where(MarketSnapshot.market == "KOSPI"))}
        top = s.scalar(select(Stock.short_code).where(Stock.short_code == got["/leaders"]["items"][0]["code"]))
    assert top is not None  # 주도주 1위 종목이 종목 마스터에 있다
    assert got["/stocks/800001"]["stock"]["code"] == "800001"
    rep = got[f"/reports/{weekly['report_id']}"]["sections"]["market"]["items"]
    kospi = next(x for x in rep if x["market"] == "KOSPI")
    lv = 1.0
    wk = got[f"/reports/{weekly['report_id']}"]
    week = [x for x in ks if wk["period_start"] <= x.isoformat() <= wk["period_end"]]
    for day in sorted(week):
        lv *= 1 + ks[day].ret_cw / 100
    assert kospi["days"] == len(week) and abs(kospi["ret_cw"] - (lv - 1) * 100) < 0.01

    # 4) 회원 대시보드·알림, 관리자 정확성 화면
    me = c.get("/api/me", headers=session_cookie(settings, USER_SUB)).json()
    assert me["stocks"][0]["code"] == "800001" and me["themes"][0]["slug"] == "fake-int-a"
    assert c.get("/api/admin/accuracy").status_code == 401
    assert c.get("/api/admin/accuracy", headers=session_cookie(settings, USER_SUB)).status_code == 403
    ov = c.get("/api/admin/accuracy", headers=session_cookie(settings)).json()
    assert ov["latest"]["status"] == "ok" and len(ov["latest"]["checks"]) == len(accuracy.CHECKS)
    with idb() as s:
        assert s.scalar(select(AiJob.status).where(AiJob.id == ai["ai_job_id"])) == "queued"


def test_accuracy_detects_injected_errors(idb, tmp_path):
    settings = make_settings(tmp_path)
    d = LAST.isoformat()
    _run(idb, settings, "analysis.leaders", {"trade_date": d})
    _run(idb, settings, "themes.scores", {"trade_date": d})
    _run(idb, settings, "archive.snapshots")
    with idb() as s:
        clean = accuracy.run_checks(s, LAST)
        assert clean.status == "ok", [c for c in clean.checks if c["status"] != "ok"]
        assert {c["key"]: c["status"] for c in clean.checks}["financial_identity"] == "skipped"

        sid = {x.short_code: x.id for x in s.scalars(select(Stock))}
        pk = dict(provider_code="public_data", adjusted=False)
        # 고가 < 저가
        s.execute(update(StockPriceDaily).where(StockPriceDaily.stock_id == sid["800001"],
                                                StockPriceDaily.trade_date == HDAYS[-3], *_pk(pk))
                  .values(high=Decimal("100"), low=Decimal("200")))
        # 종가는 그대로 두고 등락률만 틀리게(재계산 대조) + 가격제한폭 초과
        s.execute(update(StockPriceDaily).where(StockPriceDaily.stock_id == sid["800002"],
                                                StockPriceDaily.trade_date == HDAYS[-4], *_pk(pk))
                  .values(change_rate=Decimal("45")))
        # 시세가 고쳐졌는데 스냅샷은 재계산 안 됨 → 대조 실패
        s.execute(update(StockPriceDaily).where(StockPriceDaily.stock_id == sid["800003"],
                                                StockPriceDaily.trade_date == HDAYS[-2], *_pk(pk))
                  .values(change_rate=Decimal("9.5")))
        s.execute(delete(MarketSnapshot).where(MarketSnapshot.trade_date == HDAYS[-6]))
        # 휴장일로 표시된 날에 시세
        s.add(MarketCalendar(trade_date=HDAYS[-5], market="KRX", is_open=False, source="test"))
        # 상장 종목 다수가 마지막 날 시세 없음
        s.execute(delete(StockPriceDaily).where(StockPriceDaily.trade_date == LAST,
                                                StockPriceDaily.stock_id.in_(list(sid.values())[:5])))
        # 재무 항등식 불일치(단위 오류 흉내)
        s.add(FinancialStatement(company_id=_company(s), corp_code="00800001", bsns_year=LAST.year - 1,
                                 reprt_code="11011", quarter=4, fs_div="CFS", rcept_no="20990101000001",
                                 rcept_date=LAST, accounts={"total_assets": {"amount": 1000},
                                                            "total_liabilities": {"amount": 400},
                                                            "total_equity": {"amount": 6000}}))
        s.commit()
        bad = accuracy.run_checks(s, LAST)
    st = {c["key"]: c for c in bad.checks}
    assert bad.status == "error"
    assert st["price_ohlc"]["status"] == "error" and st["price_ohlc"]["samples"][0]["code"] == "800001"
    assert st["change_rate"]["status"] == "warning" and st["change_rate"]["count"] >= 2
    assert st["price_limit"]["status"] == "warning" and st["price_limit"]["samples"][0]["code"] == "800002"
    assert st["calendar"]["status"] == "error"
    assert st["coverage"]["status"] == "warning" and st["coverage"]["count_raw"] == 5
    problems = {x["problem"] for x in st["snapshots"]["samples"]}
    assert st["snapshots"]["status"] == "error" and problems == {"스냅샷 없음", "값 불일치"}
    assert st["financial_identity"]["status"] == "warning"
    assert st["leaders"]["status"] == "ok" and st["theme_scores"]["status"] == "ok"
    # 점검은 읽기 전용: 값을 고치지 않는다
    with idb() as s:
        assert s.scalar(select(StockPriceDaily.high).where(StockPriceDaily.stock_id == sid["800001"],
                                                           StockPriceDaily.trade_date == HDAYS[-3])) == 100
        assert s.scalar(select(DataAccuracyRun.id).order_by(DataAccuracyRun.id.desc())) == bad.id
    with pytest.raises(ValueError):
        with idb() as s:
            accuracy.run_checks(s, LAST, days=0)


def test_accuracy_freshness_and_admin_run(idb, tmp_path):
    settings = make_settings(tmp_path)
    with idb() as s:
        late = accuracy.run_checks(s, LAST.replace(year=LAST.year + 1), days=30, only=["freshness"])
        assert late.status == "warning" and late.checks[0]["samples"][0]["lag_days"] > 200
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: idb
    c = TestClient(app)
    h = session_cookie(settings)
    r = c.post("/api/admin/accuracy/run", headers=h, json={"as_of": LAST.isoformat(), "days": 10}).json()
    assert r["days"] == 10 and {x["key"] for x in r["checks"]} == set(accuracy.LABELS)
    assert c.get(f"/api/admin/accuracy/{r['id']}", headers=h).json()["id"] == r["id"]
    assert c.get("/api/admin/accuracy/999999", headers=h).status_code == 404
    assert c.post("/api/admin/accuracy/run", headers=h, json={"days": 0}).status_code == 422


def _pk(pk: dict) -> list:
    return [StockPriceDaily.provider_code == pk["provider_code"], StockPriceDaily.adjusted.is_(pk["adjusted"])]


def _company(s) -> int:
    from app.db.models import Company

    c = Company(name="가짜재무")
    s.add(c)
    s.flush()
    return c.id
