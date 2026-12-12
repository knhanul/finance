"""v0.4 ① 테스트: OpenDART 사업보고서 원본 수집·항목 추출·재추출·관리자 API.

문서는 DART 전자공시 형식을 흉내 낸 **테스트용 가짜 문서**이며 실제 공시가 아니다(Mock 테스트).
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, update

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import BusinessReport, BusinessReportSection, Company, DataLicense, Stock, StorageObject
from app.providers.base import AuthError, NoDataError
from app.providers.dart import DartProvider
from app.services import business_reports as br
from app.storage.archive import LocalRawArchive
from tests.conftest import make_settings, no_sleep

DART = "https://opendart.fss.or.kr/api"
TODAY = date(2026, 12, 12)

DOC = """<?xml version="1.0" encoding="utf-8"?>
<DOCUMENT><DOCUMENT-NAME ACODE="11011">사업보고서</DOCUMENT-NAME><BODY>
<SECTION-1><TITLE ATOC="Y" AASSOCNOTE="D-0-1-0-0">I. 회사의 개요</TITLE>
 <SECTION-2><TITLE ATOC="Y">1. 회사의 개요</TITLE><P>가짜회사는 테스트용입니다.</P></SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y" AASSOCNOTE="D-0-2-0-0">II. 사업의 내용</TITLE>
 <SECTION-2><TITLE ATOC="Y">1. 사업의 개요</TITLE><P>당사는 가짜 반도체&amp;부품을 만듭니다.&cr;두 번째 줄</P>
  <P>향후 신규 사업으로 가짜 로봇 분야에 진출할 계획입니다.</P></SECTION-2>
 <SECTION-2><TITLE ATOC="Y">2. 주요 제품 및 서비스</TITLE>
  <SECTION-3><TITLE>가. 주요 제품 매출 현황</TITLE>
   <TABLE><TR><TH>품목</TH><TH>매출액</TH><TH>비율</TH></TR>
   <TR><TD>가짜칩</TD><TD>1,000</TD><TD>80%</TD></TR><TR><TD>가짜모듈</TD><TD>250</TD><TD>20%</TD></TR></TABLE>
  </SECTION-3>
 </SECTION-2>
 <SECTION-2><TITLE ATOC="Y">3. 원재료 및 생산설비</TITLE><P>가짜 웨이퍼</P></SECTION-2>
 <SECTION-2><TITLE ATOC="Y">4. 매출 및 수주상황</TITLE><P>수주잔고 없음</P></SECTION-2>
 <SECTION-2><TITLE ATOC="Y">5. 위험관리 및 파생거래</TITLE><P>환율 위험</P></SECTION-2>
 <SECTION-2><TITLE ATOC="Y">6. 주요계약 및 연구개발활동</TITLE><P>연구개발비 10</P></SECTION-2>
 <SECTION-2><TITLE ATOC="Y">7. 기타 참고사항</TITLE><P>신사업 검토 중</P></SECTION-2>
</SECTION-1>
<SECTION-1><TITLE ATOC="Y">IX. 계열회사 등에 관한 사항</TITLE><P>가짜자회사</P>
 <SECTION-2><TITLE>2. 타법인출자 현황(요약)</TITLE><P>출자 3건</P></SECTION-2>
</SECTION-1>
</BODY></DOCUMENT>"""

# 예전 형식: 계약·연구개발이 따로, 「주요 제품」 없음
OLD_DOC = """<?xml version="1.0" encoding="euc-kr"?>
<DOCUMENT><BODY>
<SECTION-1><TITLE>II. 사업의 내용</TITLE>
 <SECTION-2><TITLE>1. 사업의 개요</TITLE><P>예전 형식 가짜회사</P></SECTION-2>
 <SECTION-2><TITLE>2. 경영상의 주요계약</TITLE><P>계약 A</P></SECTION-2>
 <SECTION-2><TITLE>3. 연구개발활동</TITLE><P>연구 B</P></SECTION-2>
</SECTION-1></BODY></DOCUMENT>"""


def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, b in files.items():
            zf.writestr(n, b)
    return buf.getvalue()


def _doc_zip(rcept_no: str = "20260315000001", doc: str = DOC) -> bytes:
    return _zip({f"{rcept_no}.xml": doc.encode("utf-8"),
                 f"{rcept_no}_00760.xml": b"<DOCUMENT><TITLE>audit</TITLE></DOCUMENT>"})


# ── 파서 ──────────────────────────────────────────────────────
def test_parse_sections_and_tables():
    res = br.parse_business_document(_doc_zip(), "20260315000001")
    assert res.status == "parsed" and res.meta["main_file"] == "20260315000001.xml"
    s = res.sections
    assert set(s) >= {"business_full", "overview", "products", "raw_materials", "sales", "contracts_rnd", "risk",
                      "other_reference", "affiliates", "investments", "new_business"}
    assert "가짜 반도체&부품" in s["overview"].text and "두 번째 줄" in s["overview"].text
    assert "가짜칩 | 1,000 | 80%" in s["products"].text  # 표 → 셀 구분
    assert s["products"].titles == ["2. 주요 제품 및 서비스"]  # 하위 「가. 주요 제품 매출 현황」은 중복 수집 안 함
    assert "회사의 개요" not in s["business_full"].text and "가짜자회사" not in s["business_full"].text
    assert "출자 3건" in s["investments"].text and "출자 3건" in s["affiliates"].text
    assert "로봇" in s["new_business"].text and "신사업 검토" in s["new_business"].text
    assert res.meta["missing"] == []


def test_parse_old_format_partial_and_cp949():
    raw = _zip({"20100331000002.xml": OLD_DOC.encode("cp949")})
    res = br.parse_business_document(raw, "20100331000002")
    assert res.meta["encoding"] == "cp949"
    assert res.status == "partial" and "products" in res.meta["missing"]
    c = res.sections["contracts_rnd"]
    assert c.titles == ["2. 경영상의 주요계약", "3. 연구개발활동"] and "계약 A" in c.text and "연구 B" in c.text


def test_parse_failures():
    assert br.parse_business_document(b"not a zip").status == "failed"
    assert br.parse_business_document(_zip({"a.txt": b"x"})).error == "XML 파일 없음"
    res = br.parse_business_document(_zip({"1.xml": b"<DOCUMENT><P>no titles</P></DOCUMENT>"}))
    assert res.status == "failed" and "TITLE" in res.error


def test_section_cap():
    big = DOC.replace("가짜 웨이퍼", "가" * (br.MAX_SECTION_CHARS + 10))
    s = br.parse_business_document(_doc_zip(doc=big)).sections["raw_materials"]
    assert s.truncated and len(s.text) == br.MAX_SECTION_CHARS


def test_period_end_from_name():
    assert br.period_end_from_name("사업보고서 (2025.12)") == date(2025, 12, 31)
    assert br.period_end_from_name("[기재정정]사업보고서 (2025.06)") == date(2025, 6, 30)
    assert br.period_end_from_name("사업보고서") is None


# ── Provider (Mock) ──────────────────────────────────────────
@respx.mock
def test_dart_document_and_business_report_search(settings, sf):
    archive = LocalRawArchive(settings, sf)
    p = DartProvider(settings, sleep=no_sleep, archive=archive)
    respx.get(f"{DART}/document.xml").mock(return_value=httpx.Response(200, content=_doc_zip()))
    content, sid = p.document("20260315000001", as_of=date(2026, 3, 15))
    assert content[:2] == b"PK" and sid is not None
    with sf() as s:
        obj = s.get(StorageObject, sid)
        assert obj.dataset == "document" and "crtfc_key" not in json.dumps(obj.request_meta)
        assert archive.read(obj.relative_path) == content
    route = respx.get(f"{DART}/list.json").mock(return_value=httpx.Response(200, json={
        "status": "000", "message": "정상", "total_page": 1, "list": [{"rcept_no": "1"}]}))
    assert p.business_reports("00000001", date(2025, 1, 1), TODAY) == [{"rcept_no": "1"}]
    q = route.calls[0].request.url.params
    assert (q["pblntf_detail_ty"], q["last_reprt_at"], q["corp_code"]) == ("A001", "Y", "00000001")
    respx.get(f"{DART}/document.xml").mock(return_value=httpx.Response(
        200, json={"status": "014", "message": "파일이 존재하지 않습니다"}))
    with pytest.raises(NoDataError):
        p.document("x")


# ── 수집 ──────────────────────────────────────────────────────
def _seed_companies(sf):
    with sf() as s:
        for i, (corp, code) in enumerate([("00000001", "900001"), ("00000002", "900002"), ("00000003", "900003")]):
            c = Company(name=f"가짜회사{i + 1}", dart_corp_code=corp)
            s.add(c)
            s.flush()
            s.add(Stock(isin=f"KRTEST0000{i}0", short_code=code, name=f"가짜회사{i + 1}", market="KOSPI",
                        security_type="stock", company_id=c.id))
        # 우선주·DART 미연결 기업은 대상 아님
        s.add(Stock(isin="KRTEST00009P", short_code="900005", name="가짜회사1우", market="KOSPI",
                    security_type="preferred", company_id=1))
        s.add(Company(name="미연결"))
        s.commit()


def _mock_dart(no_report_corp: str = "00000003"):
    def company(request):
        corp = request.url.params["corp_code"]
        return httpx.Response(200, json={"status": "000", "message": "정상", "corp_name": "가짜", "ceo_nm": "홍길동",
                                         "induty_code": "264", "est_dt": "19900101", "acc_mt": "12",
                                         "jurir_no": "1101110000000", "corp_code": corp})

    def listing(request):
        corp = request.url.params["corp_code"]
        if corp == no_report_corp:
            return httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."})
        n = corp[-1]
        return httpx.Response(200, json={"status": "000", "message": "정상", "total_page": 1, "list": [
            {"rcept_no": f"2025031500000{n}", "rcept_dt": "20250315", "report_nm": "사업보고서 (2024.12)"},
            {"rcept_no": f"2026031600000{n}", "rcept_dt": "20260316", "report_nm": "[기재정정]사업보고서 (2025.12)"},
        ]})

    def document(request):
        return httpx.Response(200, content=_doc_zip(request.url.params["rcept_no"]))

    respx.get(f"{DART}/company.json").mock(side_effect=company)
    respx.get(f"{DART}/list.json").mock(side_effect=listing)
    return respx.get(f"{DART}/document.xml").mock(side_effect=document)


@respx.mock
def test_collect_business_reports(settings, sf):
    _seed_companies(sf)
    doc_route = _mock_dart()
    p = DartProvider(settings, sleep=no_sleep, archive=LocalRawArchive(settings, sf))
    with sf() as s:
        assert [st.short_code for _, st in br.report_universe(s)] == ["900001", "900002", "900003"]
        out = br.collect_business_reports(s, p, today=TODAY)
    assert (out["targets"], out["fetched"], out["parsed"], out["no_report"], out["errors"]) == (3, 2, 2, 1, 0)
    with sf() as s:
        reps = s.scalars(select(BusinessReport).order_by(BusinessReport.id)).all()
        assert [r.rcept_no for r in reps] == ["20260316000001", "20260316000002"]  # 최신 정정본
        assert reps[0].period_end == date(2025, 12, 31) and reps[0].storage_object_id is not None
        assert reps[0].parser_version == br.PARSER_VERSION and "overview" in reps[0].sections_found
        comp = s.get(Company, 1)
        assert comp.induty_code == "264" and comp.est_date == date(1990, 1, 1) and comp.profile["dart"]["ceo_nm"]
        n = s.scalar(select(BusinessReportSection).where(BusinessReportSection.report_id == reps[0].id,
                                                         BusinessReportSection.section_key == "products"))
        assert n.char_count == len(n.text) and "가짜칩" in n.text
        # 다시 실행: 최근 보고서가 있으면 API 를 부르지 않는다
        again = br.collect_business_reports(s, p, today=TODAY)
        assert again["skipped_recent"] == 2 and doc_route.call_count == 2
        # refresh: 같은 접수번호도 다시 받아 추출
        ref = br.collect_business_reports(s, p, codes=["900001"], refresh=True, today=TODAY)
        assert ref["fetched"] == 1 and s.scalar(select(BusinessReport).where(BusinessReport.id == 1)).id == 1
        assert s.query(BusinessReport).count() == 2


@respx.mock
def test_collect_stops_on_quota_and_raises_on_auth(settings, sf):
    _seed_companies(sf)
    p = DartProvider(settings, sleep=no_sleep)
    respx.get(f"{DART}/company.json").mock(return_value=httpx.Response(200, json={"status": "020",
                                                                                   "message": "요청 제한"}))
    with sf() as s:
        out = br.collect_business_reports(s, p, today=TODAY)
    assert out["stopped"] == "quota" and out["errors"] == 1 and out["failures"][0]["code"] == "900001"
    respx.get(f"{DART}/company.json").mock(return_value=httpx.Response(200, json={"status": "010",
                                                                                   "message": "미등록 키"}))
    with sf() as s, pytest.raises(AuthError):
        br.collect_business_reports(s, p, today=TODAY)


@respx.mock
def test_reparse_from_archive_and_job(settings, sf, tmp_path):
    from app.jobs.handlers import REGISTRY, JobContext

    _seed_companies(sf)
    _mock_dart()
    st = make_settings(tmp_path)
    with sf() as s:
        br.collect_business_reports(s, DartProvider(st, sleep=no_sleep, archive=LocalRawArchive(st, sf)),
                                    today=TODAY)
        s.execute(update(BusinessReport).values(parser_version="br-0"))
        s.execute(update(BusinessReportSection).values(text="old"))
        s.commit()
        ctx = JobContext(session=s, settings=st, session_factory=sf)
        out = REGISTRY["dart.business_reports_reparse"].run(ctx, {})
        assert out == {"reparsed": 2, "parsed": 2, "partial": 0, "failed": 0, "missing_raw": 0}
        assert REGISTRY["dart.business_reports_reparse"].run(ctx, {})["reparsed"] == 0  # 최신 버전은 건너뜀
        assert "old" not in {x.text for x in s.scalars(select(BusinessReportSection))}
        with pytest.raises(ValueError):
            REGISTRY["dart.business_reports"].run(ctx, {"limit": 0})


def test_seed_document_license(sf):
    with sf() as s:
        lic = s.scalar(select(DataLicense).where(DataLicense.provider_code == "dart",
                                                 DataLicense.dataset == "document"))
        assert lic is not None and lic.ai_transfer == "unverified" and lic.public_web == "unverified"


def test_dart_capability_document_implemented(settings):
    caps = {c.key: c for c in DartProvider(settings).capabilities()}
    assert caps["document"].implemented


# ── 관리자 API ────────────────────────────────────────────────
@respx.mock
def test_admin_business_report_api(sf, tmp_path):
    from app.api.main import create_app

    _seed_companies(sf)
    _mock_dart()
    settings = make_settings(tmp_path, admin_password_hash=SecretStr(hash_password("very-long-password")))
    with sf() as s:
        br.collect_business_reports(s, DartProvider(settings, sleep=no_sleep), today=TODAY)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    c = TestClient(app)
    assert c.get("/api/admin/business-reports").status_code == 401
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"}).json()
    h = {"Authorization": f"Bearer {tok['access_token']}"}
    lst = c.get("/api/admin/business-reports", headers=h).json()
    assert lst["total"] == 2 and lst["coverage"]["universe"] == 3
    assert lst["coverage"]["by_status"] == {"parsed": 2} and lst["coverage"]["section_counts"]["overview"] == 2
    assert lst["items"][0]["code"] in ("900001", "900002")
    one = c.get("/api/admin/business-reports?q=900002", headers=h).json()
    assert one["total"] == 1 and one["items"][0]["company"] == "가짜회사2"
    d = c.get(f"/api/admin/business-reports/{one['items'][0]['id']}", headers=h).json()
    assert d["sections"][0]["key"] == "business_full" and d["missing"] == []
    assert d["source_url"].endswith(d["rcept_no"]) and d["induty_code"] == "264"
    assert c.get("/api/admin/business-reports/999", headers=h).status_code == 404
