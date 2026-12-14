"""공급계약 공시 → 기업관계(relations.contract_sync) 테스트.

- 공시 원문: tests/fixtures/dart/ 의 고정본 XML(DART 「단일판매ㆍ공급계약체결」 구조를 본뜬 가상 회사·금액)
- DART 응답은 respx 로 흉내 낸다(Mock, 실제 연동 검증 아님)
"""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db.models import Company, CompanyRelationship, Stock, SupplyContractDisclosure, SystemSetting
from app.jobs.handlers import REGISTRY, JobContext
from app.providers.dart import DartProvider
from app.services import relations as rel
from app.services import supply_contracts as sc
from tests.conftest import make_settings, no_sleep
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)

FIX = Path(__file__).parent / "fixtures" / "dart"
API = "https://opendart.fss.or.kr/api"
DOC = (FIX / "supply_contract_20251230000123.xml").read_text(encoding="utf-8")
MASKED = (FIX / "supply_contract_masked.xml").read_text(encoding="utf-8")


def _zip(xml: str, rcept_no: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{rcept_no}.xml", xml.encode("utf-8"))
    return buf.getvalue()


# ── 원문 파싱 ───────────────────────────────────────────────────
@pytest.mark.mock
def test_parse_contract_document_fixture():
    p = sc.parse_contract_document(_zip(DOC, "20251230000123"), "20251230000123")
    assert p.ok
    assert p.counterparty == "다라전자(주)"
    assert p.amount == Decimal("125300000000")  # '최근매출액' 줄과 헷갈리지 않음
    assert p.sales_ratio == Decimal("12.50")
    assert (p.start_date, p.end_date, p.contract_date) == (date(2026, 1, 2), date(2027, 6, 30), date(2025, 12, 30))
    assert p.contract_name == "ESS용 LFP 배터리 셀 공급"


@pytest.mark.mock
def test_parse_masked_and_broken():
    p = sc.parse_contract_html(MASKED)
    assert p.ok and sc.is_masked(p.counterparty) and p.fields["reserve_until"] == "2027-06-30"
    for name in ("-", "비공개", "공시유보", "A사", "해외 고객사", "***", "OOO전자", ""):
        assert sc.is_masked(name), name
    for name in ("다라전자(주)", "Tesla, Inc.", "LG에너지솔루션", "SK하이닉스 주식회사"):
        assert not sc.is_masked(name), name
    bad = sc.parse_contract_document(b"not a zip")
    assert not bad.ok and "ZIP" in bad.error
    assert not sc.parse_contract_html("<html><table><tr><td>무관한 표</td><td>1</td></tr></table></html>").ok


@pytest.mark.mock
def test_report_name_filter():
    assert sc.is_contract_report("단일판매ㆍ공급계약체결")
    assert sc.is_contract_report("[기재정정]단일판매ㆍ공급계약체결(자율공시)")
    assert sc.is_contract_report("단일판매·공급계약체결")
    assert not sc.is_contract_report("단일판매ㆍ공급계약해지")
    assert not sc.is_contract_report("유상증자결정")


# ── 반영(DB) ────────────────────────────────────────────────────
@pytest.fixture
def cdb(tdb):  # noqa: F811
    """공시 회사 가나배터리(600000)·상대 상장사 다라전자(600001)·동명 상장사 둘(600010·600011)."""
    with tdb() as s:
        st = {x.short_code: x for x in s.scalars(select(Stock))}
        for code, nm, corp in (("600000", "가나배터리", "00100001"), ("600001", "다라전자", "00100002"),
                               ("600010", "동명산업", "00100010"), ("600011", "동명산업", "00100011"),
                               ("600002", "라마소재", "00100003")):
            c = Company(name=nm, dart_corp_code=corp)
            s.add(c)
            s.flush()
            st[code].company_id, st[code].name = c.id, nm
        s.commit()
    return tdb


def _item(rno: str, corp: str = "00100001", name: str = "단일판매ㆍ공급계약체결") -> dict:
    return {"rcept_no": rno, "corp_code": corp, "corp_name": "가나배터리", "stock_code": "600000",
            "report_nm": name, "rcept_dt": rno[:8], "corp_cls": "K"}


def _mock_dart(listing: list[dict], docs: dict[str, str]):
    list_route = respx.get(f"{API}/list.json").mock(return_value=httpx.Response(200, json={
        "status": "000", "message": "정상", "page_no": 1, "total_page": 1, "list": listing}))

    def doc(req):
        rno = req.url.params["rcept_no"]
        return httpx.Response(200, content=_zip(docs[rno], rno))

    doc_route = respx.get(f"{API}/document.xml").mock(side_effect=doc)
    return list_route, doc_route


def _cid(s, code: str) -> int:
    return s.scalar(select(Stock.company_id).where(Stock.short_code == code))


@pytest.mark.db
@respx.mock
def test_contract_sync_suggests_relationship(cdb, tmp_path):
    settings = make_settings(tmp_path)
    other = DOC.replace("다라전자(주)", "Tesla, Inc.")
    ambiguous = DOC.replace("다라전자(주)", "동명산업 주식회사")
    listing = [_item("20251230000123"), _item("20251230000200"), _item("20251230000300"),
               _item("20251230000400"), _item("20251230000500", name="단일판매ㆍ공급계약해지"),
               _item("20251230000600", name="유상증자결정")]
    lst, doc = _mock_dart(listing, {"20251230000123": DOC, "20251230000200": MASKED,
                                     "20251230000300": other, "20251230000400": ambiguous})
    dart = DartProvider(settings, sleep=no_sleep)
    with cdb() as s:
        out = sc.sync(s, dart, begin=date(2025, 12, 28), end=date(2025, 12, 30))
        assert lst.calls[0].request.url.params["pblntf_ty"] == "I"
        assert doc.call_count == 4  # 해지·다른 공시는 원문을 받지 않음
        assert out["statuses"] == {"linked": 1, "masked": 1, "unlisted": 1, "ambiguous": 1}
        r = s.scalars(select(CompanyRelationship)).one()
        assert (r.from_company_id, r.to_company_id) == (_cid(s, "600000"), _cid(s, "600001"))
        assert (r.relation_type, r.origin, r.status, r.reviewed_by) == ("customer", "contract", "suggested", None)
        ev = r.evidence[0]
        assert ev["source_type"] == "disclosure" and ev["rcept_no"] == "20251230000123"
        assert ev["amount"] == 125300000000 and ev["sales_ratio"] == 12.5
        assert (ev["start_date"], ev["end_date"]) == ("2026-01-02", "2027-06-30")
        assert ev["url"] == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20251230000123"
        recs = {x.rcept_no: x for x in s.scalars(select(SupplyContractDisclosure))}
        assert set(recs) == {"20251230000123", "20251230000200", "20251230000300", "20251230000400"}
        assert recs["20251230000200"].status == "masked" and recs["20251230000200"].relationship_id is None
        assert recs["20251230000300"].counterparty_name == "Tesla, Inc." and recs["20251230000300"].status == "unlisted"
        assert recs["20251230000123"].relationship_id == r.id and recs["20251230000123"].amount == 125300000000
        # 승인은 기존처럼 관리자(근거가 공시라 사업보고서 재확인 없이 승인됨)
        assert rel.review(s, r.id, "approve", by="admin").status == "active"
        # 다시 돌려도 중복 없음(이미 받은 공시는 원문도 다시 받지 않음)
        again = sc.sync(s, dart, begin=date(2025, 12, 28), end=date(2025, 12, 30))
        assert again["statuses"] == {"skipped_known": 4} and doc.call_count == 4
        assert s.get(SystemSetting, "ops.sync.supply_contracts").value["state"] == "ok"


@pytest.mark.db
@respx.mock
def test_contract_sync_auto_active_and_evidence_append(cdb, tmp_path):
    settings = make_settings(tmp_path)
    second = DOC.replace("125,300,000,000", "30,000,000,000")
    _mock_dart([_item("20251230000123"), _item("20260105000001")], {"20251230000123": DOC, "20260105000001": second})
    with cdb() as s:
        sc.sync(s, DartProvider(settings, sleep=no_sleep), begin=date(2025, 12, 30), end=date(2026, 1, 5),
                auto_active=True)
        r = s.scalars(select(CompanyRelationship)).one()
        assert (r.status, r.reviewed_by) == ("active", "contract_sync")
        assert [e["rcept_no"] for e in r.evidence] == ["20251230000123", "20260105000001"]  # 같은 관계에 근거 누적
        assert [e["amount"] for e in r.evidence] == [125300000000, 30000000000]


@pytest.mark.db
@respx.mock
def test_contract_sync_keeps_existing_approved_relation(cdb, tmp_path):
    settings = make_settings(tmp_path)
    with cdb() as s:
        approved = CompanyRelationship(from_company_id=_cid(s, "600000"), to_company_id=_cid(s, "600001"),
                                       relation_type="customer", status="active", origin="admin",
                                       evidence=[{"source_type": "manual", "note": "관리자 입력"}],
                                       reviewed_by="admin")
        s.add(approved)
        s.commit()
        _mock_dart([_item("20251230000123")], {"20251230000123": DOC})
        out = sc.sync(s, DartProvider(settings, sleep=no_sleep), begin=date(2025, 12, 30), end=date(2025, 12, 30),
                      auto_active=True)
        assert out["statuses"] == {"existing": 1}
        s.refresh(approved)
        assert (approved.status, approved.origin, approved.reviewed_by) == ("active", "admin", "admin")
        assert approved.evidence == [{"source_type": "manual", "note": "관리자 입력"}]  # 덮어쓰지 않음
        assert s.scalar(select(SupplyContractDisclosure.relationship_id)) == approved.id


@pytest.mark.db
def test_contract_job_registered_and_params(cdb, tmp_path, monkeypatch):
    spec = REGISTRY["relations.contract_sync"]
    assert spec.provider == "dart"
    calls = {}

    class FakeDart:
        def disclosures(self, begin, end, *, corp_code=None, **filters):
            calls.setdefault("ranges", []).append((begin, end, corp_code, filters))
            return [_item("20251230000123")]

        def document(self, rcept_no, *, as_of=None):
            return _zip(DOC, rcept_no), None

    monkeypatch.setattr(JobContext, "provider", lambda self, code: FakeDart())
    settings = make_settings(tmp_path, relations_contract_auto_active=False, relations_contract_default_days=3)
    with cdb() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=cdb)
        out = spec.run(ctx, {"start": "2025-12-28", "end": "2025-12-30", "codes": ["600000"]})
        assert out["statuses"] == {"linked": 1}
        assert calls["ranges"][0] == (date(2025, 12, 28), date(2025, 12, 30), "00100001", {"pblntf_ty": "I"})
        out = spec.run(ctx, {"end": "2025-12-30"})
        assert out["begin"] == "2025-12-28"  # 기본 3일
        assert s.scalars(select(CompanyRelationship)).one().status == "suggested"  # 기본은 승인 대기
        for bad in ({"days": 0}, {"start": "2025-01-01", "end": "2025-12-30"}):
            with pytest.raises(ValueError):
                spec.run(ctx, bad)
        with pytest.raises(LookupError):
            spec.run(ctx, {"codes": ["999999"]})


@pytest.mark.db
@respx.mock
def test_public_relations_hide_contract_details_without_document_permission(cdb, tmp_path):
    from tests.test_v04_public import _client, _lic

    settings = make_settings(tmp_path)
    _mock_dart([_item("20251230000123")], {"20251230000123": DOC})
    with cdb() as s:
        sc.sync(s, DartProvider(settings, sleep=no_sleep), begin=date(2025, 12, 30), end=date(2025, 12, 30),
                auto_active=True)
    _lic(cdb, "public_web", "allowed", "public_data/stock_price_info", "dart/company", "dart/financial_statements")
    c = _client(cdb, tmp_path)
    body = c.get("/api/public/stocks/600000").json()
    ev = [e for r in body.get("relations") or [] for e in r["evidence"]]
    assert ev and ev[0]["rcept_no"] == "20251230000123" and "amount" not in ev[0] and ev[0]["excerpt_hidden"]
    _lic(cdb, "public_web", "allowed", "dart/document")
    ev = [e for r in c.get("/api/public/stocks/600000").json().get("relations") or [] for e in r["evidence"]]
    assert ev[0]["amount"] == 125300000000


@pytest.mark.db
def test_migration_0021_turns_off_rule_schedules(sf, engine):
    """0021 은 저장된 내장 일정에서 규칙 분류·관계 제안만 끄고 다른 일정·데이터는 그대로 둔다."""
    import json
    from pathlib import Path as _P

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text

    from tests.conftest import TEST_DB

    cfg = Config(str(_P(__file__).parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(_P(__file__).parents[1] / "alembic"))
    cfg.attributes["database_url"] = TEST_DB
    sched = [{"id": "theme_rule_classify", "job_type": "themes.rule_classify", "enabled": True},
             {"id": "relation_suggest", "job_type": "relations.suggest", "enabled": True},
             {"id": "dart_corp", "job_type": "dart.corp_code_sync", "enabled": True}]
    command.downgrade(cfg, "0020")
    try:
        with engine.begin() as c:
            c.execute(text("DELETE FROM system_settings WHERE key = 'collection_schedule'"))
            c.execute(text("INSERT INTO system_settings (key, value) VALUES ('collection_schedule', CAST(:v AS jsonb))"),
                      {"v": json.dumps(sched)})
    finally:
        command.upgrade(cfg, "head")
    with engine.connect() as c:
        value = c.execute(text("SELECT value FROM system_settings WHERE key = 'collection_schedule'")).scalar()
        assert {e["id"]: e["enabled"] for e in value} == {"theme_rule_classify": False, "relation_suggest": False,
                                                          "dart_corp": True}
        assert c.execute(text("SELECT count(*) FROM supply_contract_disclosures")).scalar() == 0
