"""v0.6 ④ 테스트: 기업 관계 제안(사업보고서 원문 근거)·승인·직접 추가, 지식 그래프, 공개 API 권한.
기업·보고서 본문은 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import BusinessReport, BusinessReportSection, Company, CompanyRelationship, Stock
from app.jobs.handlers import REGISTRY, JobContext
from app.services import graph as graph_svc
from app.services import relations as rel
from tests.conftest import make_settings, session_cookie
from tests.test_v04_public import _client, _lic
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)

pytestmark = [pytest.mark.db, pytest.mark.mock]

DOC = "dart/document"
AFF_TEXT = ("가짜지주(주)의 계열회사는 다음과 같습니다. 상장 계열회사로 가짜전자, 가짜소재 주식회사가 있으며 "
            "비상장 계열회사는 12개입니다. 가짜전자우 는 보통주와 다릅니다.")
INV_TEXT = "당사는 가짜바이오에 지분을 출자하고 있습니다. 동명회사 와의 관계는 없습니다."


@pytest.fixture
def gdb(tdb):  # noqa: F811
    with tdb() as s:
        st = {x.short_code: x for x in s.scalars(select(Stock))}
        names = {"600000": "가짜지주", "600001": "가짜전자", "600002": "가짜소재", "600010": "가짜바이오",
                 "600011": "동명회사", "600012": "동명회사", "600003": "가짜부품"}
        for code, nm in names.items():
            c = Company(name=nm)
            s.add(c)
            s.flush()
            st[code].company_id = c.id
            st[code].name = nm
        for code in ("600000", "600001", "600010"):
            st[code].flags = {"지수업종중분류": "0013"}
        rep = BusinessReport(company_id=st["600000"].company_id, corp_code="00000001", rcept_no="20260310000001",
                             report_name="사업보고서 (2025.12)", rcept_date=date(2026, 3, 10), status="parsed")
        s.add(rep)
        s.flush()
        for key, text in (("affiliates", AFF_TEXT), ("investments", INV_TEXT)):
            s.add(BusinessReportSection(report_id=rep.id, section_key=key, text=text, char_count=len(text)))
        s.commit()
    return tdb


def _ids(s) -> dict[str, int]:
    return {x.short_code: x.company_id for x in s.scalars(select(Stock)) if x.company_id}


def test_suggest_review_manual(gdb):
    with gdb() as s:
        out = rel.suggest_from_reports(s)
        assert out == {"reports": 1, "sections": 2, "suggested": 3}
        cid = _ids(s)
        got = {(r.to_company_id, r.relation_type): r for r in s.scalars(select(CompanyRelationship))}
        assert set(got) == {(cid["600001"], "affiliate"), (cid["600002"], "affiliate"),
                            (cid["600010"], "investment")}  # 같은 이름 둘(동명회사)은 제외, 자기 자신 제외
        ev = got[(cid["600002"], "affiliate")].evidence[0]
        assert ev["rcept_no"] == "20260310000001" and "가짜소재" in ev["excerpt"] and len(ev["excerpt"]) <= 300
        assert all(r.status == "suggested" for r in got.values())
        assert rel.suggest_from_reports(s)["suggested"] == 0  # 다시 돌려도 중복 없음
        r1 = got[(cid["600001"], "affiliate")]
        assert rel.review(s, r1.id, "approve", by="t").status == "active"
        with pytest.raises(rel.RelationError):
            rel.review(s, r1.id, "approve", by="t")
        rel.review(s, got[(cid["600002"], "affiliate")].id, "reject", by="t")
        # 원문이 바뀌면 승인 거부
        sec = s.get(BusinessReportSection, (ev["report_id"], "investments"))
        sec.text = "내용 변경"
        s.commit()
        with pytest.raises(rel.RelationError):
            rel.review(s, got[(cid["600010"], "investment")].id, "approve", by="t")
        # 직접 추가: 원문에 없는 문장 거부, 메모 없는 추가 거부, 원문 문장은 허용
        with pytest.raises(rel.RelationError):
            rel.add_manual(s, from_code="600000", to_code="600003", relation_type="customer", by="t",
                           excerpt="원문에 없는 문장", report_id=ev["report_id"], section_key="affiliates")
        with pytest.raises(rel.RelationError):
            rel.add_manual(s, from_code="600000", to_code="600003", relation_type="customer", by="t")
        with pytest.raises(rel.RelationError):
            rel.add_manual(s, from_code="600000", to_code="600001", relation_type="affiliate", by="t", note="중복 시도 메모")
        m = rel.add_manual(s, from_code="600003", to_code="600000", relation_type="customer", by="t",
                           excerpt="비상장  계열회사는 12개입니다.", report_id=ev["report_id"], section_key="affiliates")
        assert m.status == "active" and m.evidence[0]["excerpt"] == "비상장 계열회사는 12개입니다."
        lst = rel.company_relations(s, cid["600000"])
        assert {(x["other"]["code"], x["direction"]) for x in lst} == {("600001", "out"), ("600003", "in")}


def test_graph_neighborhood(gdb):
    with gdb() as s:
        rel.suggest_from_reports(s)
        for r in s.scalars(select(CompanyRelationship)):
            rel.review(s, r.id, "approve", by="t")
        g = graph_svc.neighborhood(s, "theme:fake-hot", 1)
        ids = {n["id"] for n in g["nodes"]}
        assert g["center"] == "theme:fake-hot" and "theme:fake-hot-sub" in ids
        assert {"stock:600000", "stock:600001", "stock:600002"} <= ids
        types = {(e["source"], e["target"], e["type"]) for e in g["edges"]}
        assert ("stock:600000", "theme:fake-hot", "member") in types
        assert ("theme:fake-hot", "theme:fake-hot-sub", "parent") in types
        # 이미 실린 두 종목 사이 기업 관계는 1단계에서도 보인다
        assert ("stock:600000", "stock:600001", "company") in types
        g2 = graph_svc.neighborhood(s, "stock:600000", 2)
        ids2 = {n["id"] for n in g2["nodes"]}
        assert {"sector:0013", "stock:600010", "theme:fake-mixed"} <= ids2 and len(ids2) <= graph_svc.MAX_NODES
        assert next(n for n in g2["nodes"] if n["id"] == "stock:600000")["depth"] == 0
        sec = graph_svc.neighborhood(s, "sector:0013", 1)
        assert {n["id"] for n in sec["nodes"]} == {"sector:0013", "stock:600000", "stock:600001", "stock:600010"}
        for bad in ("x:1", "stock:", "theme"):
            with pytest.raises(graph_svc.GraphError):
                graph_svc.neighborhood(s, bad, 1)
        with pytest.raises(graph_svc.GraphError):
            graph_svc.neighborhood(s, "stock:600000", 3)
        with pytest.raises(LookupError):
            graph_svc.neighborhood(s, "theme:nope", 1)
        assert graph_svc.neighborhood(s, None, 1)["center"].startswith("theme:")


def test_public_graph_and_company_relations_gated(gdb, tmp_path):
    with gdb() as s:
        rel.suggest_from_reports(s)
        for r in s.scalars(select(CompanyRelationship)):
            rel.review(s, r.id, "approve", by="t")
    c = _client(gdb, tmp_path)
    g = c.get("/api/public/graph?center=stock:600000&depth=1").json()
    comp = [e for e in g["edges"] if e["type"] == "company"]
    assert comp and all(ev["excerpt"] is None and ev["excerpt_hidden"] and "report_id" not in ev
                        for e in comp for ev in e["evidence"])  # 문서 공개 권한 전: 근거 문장 숨김
    assert c.get("/api/public/graph?center=bad").status_code == 400
    assert c.get("/api/public/graph?center=theme:none").status_code == 404
    assert c.get("/api/public/graph?depth=3").status_code == 422
    d = c.get("/api/public/stocks/600000").json()
    assert {x["other"]["code"] for x in d["relations"]} == {"600001", "600002", "600010"}
    assert all(ev["excerpt"] is None for x in d["relations"] for ev in x["evidence"])
    _lic(gdb, "public_web", "allowed", DOC)
    g = c.get("/api/public/graph?center=stock:600000").json()
    assert all(ev["excerpt"] for e in g["edges"] if e["type"] == "company" for ev in e["evidence"])
    # 승인 안 된 제안은 공개되지 않음
    with gdb() as s:
        for r in s.scalars(select(CompanyRelationship)):
            r.status = "suggested"
        s.commit()
    assert c.get("/api/public/stocks/600000").json()["relations"] == []


def test_admin_relations_api_and_job(gdb, tmp_path):
    settings = make_settings(tmp_path)
    with gdb() as s:
        out = REGISTRY["relations.suggest"].run(JobContext(session=s, settings=settings, session_factory=gdb),
                                                {"codes": ["600001"]})
        assert out["suggested"] == 0  # 600001 기업은 보고서 없음
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: gdb
    c = TestClient(app)
    assert c.get("/api/admin/relations").status_code == 401
    h = session_cookie(settings)
    assert c.post("/api/admin/relations-suggest", headers=h).json()["suggested"] == 3
    r = c.get("/api/admin/relations", headers=h).json()
    assert r["counts"] == {"suggested": 3} and len(r["items"]) == 3 and r["types"]["affiliate"] == "계열회사"
    rid = r["items"][0]["id"]
    assert c.post(f"/api/admin/relations/{rid}", headers=h, json={"action": "approve"}).json()["status"] == "active"
    assert c.post(f"/api/admin/relations/{rid}", headers=h, json={"action": "zzz"}).status_code == 400
    assert c.post("/api/admin/relations/99999", headers=h, json={"action": "reject"}).status_code == 404
    bad = c.post("/api/admin/relations", headers=h, json={"from_code": "600000", "to_code": "600003",
                                                          "relation_type": "supplier"})
    assert bad.status_code == 400
    ok = c.post("/api/admin/relations", headers=h, json={"from_code": "600000", "to_code": "600003",
                                                         "relation_type": "supplier", "note": "IR 자료 2026.03 확인"})
    assert ok.json()["status"] == "active"
    assert c.post("/api/admin/relations", headers=h, json={"from_code": "999999", "to_code": "600003",
                                                           "relation_type": "supplier", "note": "메모입니다"}
                  ).status_code == 404
    act = c.get("/api/admin/relations?status=active&code=600000", headers=h).json()
    assert len(act["items"]) == 2
