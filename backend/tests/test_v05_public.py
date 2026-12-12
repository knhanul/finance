"""v0.5 ④ 테스트: 공개 숨은 상승주 API(권한·사용자 조건), 기업 상세(섹션별 권한), hidden-growth AI 요청.
시세·재무·사업보고서는 모두 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

from datetime import date

import pytest
from sqlalchemy import select

from app.ai import jobs as ai
from app.ai.licenses import LicenseBlockedError
from app.ai.requests import BUILDERS, JOB_TYPE_LABELS
from app.db.models import (
    BusinessReport,
    BusinessReportSection,
    Company,
    FinancialStatement,
    Stock,
)
from app.services import backtest as bt
from app.services import hidden as hs
from tests.test_v04_public import _client, _lic
from tests.test_v05_hidden import HDAYS, HLAST, seed_hidden

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"
FIN = "dart/financial_statements"
DOC = "dart/document"
COMP = "dart/company"
EOK = 100_000_000
REPORTS = {1: ("11013", "0515"), 2: ("11012", "0814"), 3: ("11014", "1114"), 4: ("11011", "0310")}


def _fin_rows(s, cid: int) -> None:
    rev = {2024: [100, 210, 330, 460], 2025: [120, 250, 390, 560]}
    op = {2024: [-5, -8, -6, 2], 2025: [6, 14, 24, 40]}
    for y in (2024, 2025):
        for q in (1, 2, 3, 4):
            rc, md = REPORTS[q]
            ry = y + 1 if q == 4 else y
            acc = {"revenue": {"cum": rev[y][q - 1] * EOK, "amount": None},
                   "operating_income": {"cum": op[y][q - 1] * EOK, "amount": None},
                   "net_income": {"cum": op[y][q - 1] * EOK, "amount": None},
                   "total_assets": {"amount": 1000 * EOK}, "total_liabilities": {"amount": 400 * EOK},
                   "total_equity": {"amount": 600 * EOK}, "capital": {"amount": 50 * EOK}}
            s.add(FinancialStatement(company_id=cid, corp_code="00800001", bsns_year=y, reprt_code=rc, quarter=q,
                                     fs_div="CFS", rcept_no=f"{ry}{md}000001",
                                     rcept_date=date(ry, int(md[:2]), int(md[2:])), currency="KRW", accounts=acc))


@pytest.fixture
def pdb(sf):
    seed_hidden(sf)
    with sf() as s:
        comp = Company(name="가짜숨은회사", dart_corp_code="00800001", ceo_name="가짜대표", homepage="example.invalid")
        s.add(comp)
        s.flush()
        st = s.scalar(select(Stock).where(Stock.short_code == "800001"))
        st.company_id = comp.id
        _fin_rows(s, comp.id)
        rep = BusinessReport(company_id=comp.id, corp_code="00800001", rcept_no="20260310000009",
                             report_name="사업보고서 (2025.12)", rcept_date=date(2026, 3, 10))
        s.add(rep)
        s.flush()
        s.add(BusinessReportSection(report_id=rep.id, section_key="overview", text="가짜 회사 개요 문장입니다. " * 80,
                                    char_count=1600))
        s.commit()
        hs.run_scan(s, HDAYS[-2], trigger_ai=False)
        hs.run_scan(s, HLAST, trigger_ai=False)
    return sf


def test_public_hidden_gated_and_search(pdb, tmp_path):
    c = _client(pdb, tmp_path)
    r = c.get("/api/public/hidden").json()
    assert r["blocked"] is True and set(r["datasets"]) == {PRICES, FIN}  # 재무가 쓰였으면 재무 권한도 필요
    _lic(pdb, "public_web", "allowed", PRICES)
    assert c.get("/api/public/hidden").json()["blocked"] is True
    _lic(pdb, "public_web", "allowed", FIN)
    r = c.get("/api/public/hidden?type=steady").json()
    assert r["blocked"] is False and r["items"][0]["code"] == "800001"
    assert r["items"][0]["reasons"]["steady"] and "steady" in r["labels"]["types"]
    assert "steady" in r["default_conditions"] and r["backtests"] == {}
    assert c.get("/api/public/hidden?type=bad").status_code == 400
    assert c.get("/api/public/hidden?sort=bad").status_code == 400
    body = {"conditions": {"ret_60": {"min": 5}, "mdd_60": {"max": 15}}, "sort": "ret_60", "limit": 5}
    r = c.post("/api/public/hidden/search", json=body).json()
    assert r["total"] >= 1 and len(r["items"]) <= 5 and r["items"][0]["matched"]
    assert all(i["metrics"]["ret_60"] >= 5 for i in r["items"])
    assert c.post("/api/public/hidden/search", json={"conditions": {"nope": {"min": 1}}}).status_code == 400
    many = {k: {"min": 0} for k in list(hs.METRICS)[:21]}
    assert c.post("/api/public/hidden/search", json={"conditions": many}).status_code == 400
    # 백테스트 요약은 결과가 있으면 함께
    with pdb() as s:
        bt.run_backtest(s, "hidden", {"type": "steady", "start": HDAYS[-2], "end": HLAST},
                        by="t")
    r = c.get("/api/public/hidden").json()
    assert "steady" in r["backtests"]


def test_public_hidden_empty(sf, tmp_path):
    r = _client(sf, tmp_path).get("/api/public/hidden").json()
    assert r == {"blocked": False, "available": False, "labels": hs.labels()}


def test_public_stock_sections(pdb, tmp_path):
    c = _client(pdb, tmp_path)
    assert c.get("/api/public/stocks/999999").status_code == 404
    assert c.get("/api/public/stocks/..%2Fx").status_code == 404
    r = c.get("/api/public/stocks/800001").json()
    # 권한 미확인: 기본 식별 정보만, 시세·재무·탐색·사업보고서·기업개황은 숨김
    assert r["stock"]["name"] == "가짜숨은800001" and r["price"] is None and r["financials"] is None
    assert r["hidden"] is None and r["report"] is None and r["company"] is None
    assert set(r["hidden_sections"]) == {"company", "price", "financials", "hidden", "report"}
    _lic(pdb, "public_web", "allowed", FIN)
    r = c.get("/api/public/stocks/800001").json()
    # 시세 권한이 없으면 PER·PBR(시가총액 기반)만 빼고 재무 공개
    f = r["financials"]
    assert f is not None and "per" not in f["metrics"] and f["datasets"] == [FIN]
    assert f["metrics"]["period"] == "2025 4Q" and f["metrics"]["improving"] is True
    assert f["annual"][-1]["operating_income"] == 40 * EOK
    _lic(pdb, "public_web", "allowed", PRICES, DOC, COMP)
    r = c.get("/api/public/stocks/800001").json()
    assert r["hidden_sections"] == {}
    assert r["price"]["series"][-1]["date"] == HLAST.isoformat() and r["price"]["market_cap"]
    assert r["financials"]["metrics"]["per"] is not None
    assert "steady" in r["hidden"]["types"] and r["hidden"]["history"]
    assert r["report"]["sections"][0]["truncated"] is True and len(r["report"]["sections"][0]["excerpt"]) == 900
    assert r["report"]["url"].endswith("20260310000009") and r["company"]["ceo_name"] == "가짜대표"


def test_hidden_growth_request(pdb):
    assert "hidden-growth" in BUILDERS and JOB_TYPE_LABELS["hidden-growth"] == "숨은 상승주 해설"
    with pdb() as s:
        with pytest.raises(LicenseBlockedError):
            ai.create_ai_job(s, "hidden-growth", HLAST, created_by="t")
        _lic(pdb, "ai_transfer", "allowed", PRICES, FIN)
        job = ai.create_ai_job(s, "hidden-growth", HLAST, created_by="t")
        req = job.request_json
        assert req["analysis_type"] == "hidden-growth" and set(req["license_scope"]) == {PRICES, FIN}
        assert "steady" in req["metrics"]["top_by_type"] and req["subject"]["prev_scan_date"]
        it = req["metrics"]["top_by_type"]["steady"][0]
        assert it["code"] == "800001" and it["reasons"]["steady"]
        with pytest.raises(LookupError):
            ai.create_ai_job(s, "hidden-growth", date(2020, 1, 2), created_by="t", force=True)
