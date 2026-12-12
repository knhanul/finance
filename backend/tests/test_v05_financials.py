"""v0.5 ① 테스트: 재무 주요계정 수집·분기 단독 계산·시점 기준·정정·지표. 응답은 가짜 OpenDART(respx)."""

from __future__ import annotations

from datetime import date

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import FinancialStatement
from app.providers.dart import DartProvider
from app.services import financials as fin
from tests.conftest import make_settings, no_sleep, session_cookie
from tests.test_v04 import DART, _seed_companies

pytestmark = [pytest.mark.db, pytest.mark.mock]

RCEPT = {"11013": "0515", "11012": "0814", "11014": "1114", "11011": "0310"}
# 가짜회사1(00000001) 누적 매출·영업이익(억원 단위 → 원으로 변환). 연도별 [Q1누적, H1누적, 9M누적, 연간]
REV = {2024: [100, 210, 330, 460], 2025: [120, 250, 390, 560]}
OP = {2024: [-5, -8, -6, 2], 2025: [6, 14, 24, 40]}
EOK = 100_000_000


def _amt(v: int | None) -> str:
    return "-" if v is None else f"{v * EOK:,}"


def _rows(corp: str, year: int, rc: str, fs_div: str = "CFS", rcept_suffix: str = "000001") -> list[dict]:
    q = fin.REPORTS[rc]
    yr = year + 1 if rc == "11011" else year
    rno = f"{yr}{RCEPT[rc]}{rcept_suffix}"
    cum_r, cum_o = REV[year][q - 1], OP[year][q - 1]
    prev_r = REV[year][q - 2] if q > 1 else 0
    prev_o = OP[year][q - 2] if q > 1 else 0
    base = {"rcept_no": rno, "bsns_year": str(year), "corp_code": corp, "reprt_code": rc, "fs_div": fs_div,
            "currency": "KRW"}
    isq = rc not in ("11011", "11013")
    return [
        {**base, "sj_div": "BS", "account_nm": "자산총계", "thstrm_amount": _amt(1000 + q * 10), "ord": "5"},
        {**base, "sj_div": "BS", "account_nm": "부채총계", "thstrm_amount": _amt(400), "ord": "8"},
        {**base, "sj_div": "BS", "account_nm": "자본금", "thstrm_amount": _amt(50), "ord": "9"},
        {**base, "sj_div": "BS", "account_nm": "자본총계", "thstrm_amount": _amt(600 + q * 10), "ord": "11"},
        {**base, "sj_div": "IS", "account_nm": "매출액", "thstrm_amount": _amt(cum_r - prev_r if isq else cum_r),
         "thstrm_add_amount": _amt(cum_r) if isq else "", "ord": "12"},
        {**base, "sj_div": "IS", "account_nm": "영업이익(손실)", "thstrm_amount": _amt(cum_o - prev_o if isq else cum_o),
         "thstrm_add_amount": _amt(cum_o) if isq else "", "ord": "13"},
        {**base, "sj_div": "IS", "account_nm": "당기순이익(손실)", "thstrm_amount": _amt((cum_o - prev_o) if isq else cum_o),
         "thstrm_add_amount": _amt(cum_o) if isq else "", "ord": "15"},
    ]


def _mock(overrides: dict | None = None):
    calls = []

    def handler(request):
        p = request.url.params
        calls.append(dict(p))
        year, rc = int(p["bsns_year"]), p["reprt_code"]
        key = (year, rc)
        if overrides and key in overrides:
            rows = overrides[key]
        elif year not in REV:
            return httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."})
        else:
            rows = _rows("00000001", year, rc) + _rows("00000001", year, rc, "OFS")
            if rc == "11011":
                rows += [{**r, "corp_code": "00000002"} for r in _rows("00000001", year, rc)]
        corps = p["corp_code"].split(",")
        return httpx.Response(200, json={"status": "000", "message": "정상",
                                         "list": [r for r in rows if r["corp_code"] in corps]})

    respx.get(f"{DART}/fnlttMultiAcnt.json").mock(side_effect=handler)
    return calls


def test_parsers():
    assert fin.parse_amount("1,234") == 1234 and fin.parse_amount("-") is None and fin.parse_amount("(5)") == -5
    assert fin.parse_amount("-1,000") == -1000 and fin.parse_amount("") is None
    assert fin.rcept_date("20250515000001") == date(2025, 5, 15) and fin.rcept_date("x") is None
    assert fin.period_end(2025, 2, "12") == date(2025, 6, 30) and fin.period_end(2025, 2, "03") is None
    acc = fin.accounts_from_rows(_rows("1", 2025, "11012"), 2)
    assert acc["revenue"]["cum"] == 250 * EOK and acc["revenue"]["amount"] == 130 * EOK
    assert acc["total_equity"]["cum"] == acc["total_equity"]["amount"]
    # 반기 보고서에 누적 칸이 비면 누적을 추정하지 않는다
    rows = [{**r, "thstrm_add_amount": ""} for r in _rows("1", 2025, "11012")]
    assert fin.accounts_from_rows(rows, 2)["revenue"]["cum"] is None
    cf = fin.cashflow_from_rows([{"sj_div": "CF", "account_id": "ifrs-full_CashFlowsFromUsedInOperatingActivities",
                                  "account_nm": "영업활동현금흐름", "thstrm_amount": "300"},
                                 {"sj_div": "CF", "account_id": "-", "account_nm": "유형자산의 취득",
                                  "thstrm_amount": "(120)"}])
    assert cf["ocf"]["cum"] == 300 and cf["capex"]["cum"] == -120


@respx.mock
def test_collect_quarters_and_metrics(settings, sf):
    _seed_companies(sf)
    calls = _mock()
    p = DartProvider(settings, sleep=no_sleep)
    with sf() as s:
        out = fin.collect_financials(s, p, years=[2023, 2024, 2025])
        assert out["calls"] == 12 and out["companies"] == 3
        assert len(calls[0]["corp_code"].split(",")) == 3  # 한 번에 여러 회사
        assert out["stored"] == 4 * 2 * 2 + 2  # 가짜회사1 연결·별도 8분기 + 가짜회사2 사업보고서 2건
        again = fin.collect_financials(s, p, years=[2024, 2025])
        assert again["stored"] == 0 and again["unchanged"] > 0
        cid = 1
        rows = fin.quarterly_series(fin.statements_as_of(s, [cid], None)[cid]["CFS"])
        q = {r["label"]: r for r in rows}
        assert q["2025 2Q"]["q_revenue"] == 130 * EOK  # 반기 누적 − 1분기 누적
        assert q["2025 4Q"]["q_revenue"] == 170 * EOK  # 연간 − 3분기 누적
        assert q["2024 4Q"]["q_operating_income"] == 8 * EOK
        m = fin.compute_metrics(rows, market_cap=5000 * EOK)
        assert m["period"] == "2025 4Q" and m["ttm_revenue"] == 560 * EOK
        assert m["q_revenue_yoy"] == round((170 - 130) / 130 * 100, 1)
        assert m["ttm_operating_income_growth"] == round((40 - 2) / 2 * 100, 1)
        assert m["q_operating_income_yoy"] == round((16 - 8) / 8 * 100, 1) and m["improving"] is True
        assert m["op_margin"] == round(40 / 560 * 100, 1) and m["debt_ratio"] == round(400 / 640 * 100, 1)
        assert m["per"] == round(5000 / 40, 1) and m["pbr"] == round(5000 / 640, 2)
        assert m["ttm_fcf"] is None  # 현금흐름 미수집 → 계산 안 함
        # 2024 3Q 시점: 2024년 3분기 영업이익 −6 누적 → 3분기 단독 +2, 1~3분기 연속 적자 아님
        m24 = fin.metrics_for(s, [cid], date(2024, 11, 20))[cid]
        assert m24["period"] == "2024 3Q" and m24["ttm_revenue"] is None  # 2023년 자료 없음 → 4분기 합 불가
        # 공시 전 날짜에는 그 보고서를 쓰지 않는다
        assert fin.metrics_for(s, [cid], date(2025, 3, 9))[cid]["period"] == "2024 3Q"
        assert fin.metrics_for(s, [cid], date(2025, 3, 10))[cid]["period"] == "2024 4Q"
        assert fin.metrics_for(s, [cid], date(2024, 5, 1)) == {}
        cov = fin.coverage(s)
        assert cov["listed_with_corp_code"] == 3 and cov["periods"][0]["year"] == 2025


@respx.mock
def test_revision_is_point_in_time(settings, sf):
    _seed_companies(sf)
    revised = [{**r, "rcept_no": "20260420000009",
                "thstrm_amount": (_amt(600) if r["account_nm"] == "매출액" else r["thstrm_amount"])}
               for r in _rows("00000001", 2025, "11011")]
    _mock()
    p = DartProvider(settings, sleep=no_sleep)
    with sf() as s:
        fin.collect_financials(s, p, years=[2025], reprt_codes=["11011"], codes=["900001"])
    _mock({(2025, "11011"): revised})
    p = DartProvider(settings, sleep=no_sleep)  # 짧은 중복 호출 캐시를 피하려고 새 인스턴스
    with sf() as s:
        out = fin.collect_financials(s, p, years=[2025], reprt_codes=["11011"], codes=["900001"])
        assert out["stored"] == 1  # 정정본은 새 행
        assert s.scalar(select(func.count()).select_from(FinancialStatement)
                        .where(FinancialStatement.reprt_code == "11011")) == 3
        before = fin.statements_as_of(s, [1], date(2026, 4, 1))[1]["CFS"][(2025, 4)]
        after = fin.statements_as_of(s, [1], date(2026, 4, 30))[1]["CFS"][(2025, 4)]
        assert before.accounts["revenue"]["amount"] == 560 * EOK and after.accounts["revenue"]["amount"] == 600 * EOK


@respx.mock
def test_quota_stops_and_ofs_fallback(settings, sf):
    _seed_companies(sf)
    respx.get(f"{DART}/fnlttMultiAcnt.json").mock(return_value=httpx.Response(200, json={"status": "020",
                                                                                         "message": "한도"}))
    p = DartProvider(settings, sleep=no_sleep)
    with sf() as s:
        out = fin.collect_financials(s, p, years=[2025])
        assert "한도" in out["stopped"] and out["stored"] == 0
    respx.get(f"{DART}/fnlttMultiAcnt.json").mock(return_value=httpx.Response(200, json={
        "status": "000", "list": _rows("00000003", 2025, "11011", "OFS")}))
    with sf() as s:
        fin.collect_financials(s, p, years=[2025], reprt_codes=["11011"])
        m = fin.metrics_for(s, [3], None)[3]
        assert m["fs_div"] == "OFS" and m["ttm_revenue"] is None  # 앞 분기 누적 없음 → 4분기 합 불가
    with pytest.raises(ValueError):
        with sf() as s:
            fin.collect_financials(s, p, years=[2025], reprt_codes=["99999"])


def test_risk_signals_and_turnaround():
    rows = []
    for y in (2024, 2025):
        for q in (1, 2, 3, 4):
            rows.append({"year": y, "quarter": q, "label": f"{y} {q}Q", "rcept_date": "2026-01-01",
                         "q_revenue": 100 if y == 2024 else 60, "q_operating_income": -5 if y == 2024 else -1,
                         "q_net_income": -5, "q_ocf": None, "q_capex": None, "total_equity": 40, "capital": 50,
                         "total_liabilities": 120, "total_assets": 160, "current_assets": 30,
                         "current_liabilities": 50})
    m = fin.compute_metrics(rows)
    assert "부분 자본잠식" in m["signals"] and "4개 분기 연속 영업손실" in m["signals"]
    assert "부채비율 200% 초과" in m["signals"] and "분기 매출 30% 이상 감소" in m["signals"]
    assert "유동비율 100% 미만" in m["signals"] and m["improving"] is False and m["q_operating_income_yoy"] is None
    rows[-1]["q_operating_income"] = 3
    m = fin.compute_metrics(rows)
    assert m["op_turnaround"] and m["improving"]


@respx.mock
def test_job_and_admin_api(sf, tmp_path):
    _seed_companies(sf)
    _mock()
    settings = make_settings(tmp_path)
    from app.jobs.handlers import REGISTRY, JobContext

    with sf() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=sf)
        with pytest.raises(ValueError):
            REGISTRY["dart.financials"].run(ctx, {"years": [1999]})
        out = REGISTRY["dart.financials"].run(ctx, {"years": [2024, 2025], "codes": ["900001"]})
        assert out["stored"] == 16
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    c = TestClient(app)
    assert c.get("/api/admin/financials").status_code == 401
    h = session_cookie(settings)
    r = c.get("/api/admin/financials?code=900001", headers=h).json()
    f = r["company"]["financials"]
    assert f["fs_label"] == "연결" and f["other_fs"] == ["OFS"] and len(f["annual"]) == 2
    assert f["metrics"]["period"] == "2025 4Q"
    assert c.get("/api/admin/financials?code=000000", headers=h).status_code == 404
