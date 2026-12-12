"""v0.4 ② 테스트: 테마 계층·연결·근거 검증·병합/분리·이력·관리자 API.

종목·사업보고서는 테스트용 가짜 데이터이며 실제 기업 정보가 아니다.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security import hash_password
from app.core.timeutil import today_kst
from app.db.models import (
    BusinessReport,
    Stock,
    Theme,
    ThemeEvidence,
    ThemeMembershipHistory,
    ThemeRelationship,
    ThemeStock,
)
from app.services import business_reports as br
from app.services import themes as th
from tests.conftest import make_settings
from tests.test_v04 import _doc_zip, _seed_companies

pytestmark = [pytest.mark.db]


@pytest.fixture
def tdb(sf):
    _seed_companies(sf)
    with sf() as s:
        rep = BusinessReport(company_id=1, corp_code="00000001", rcept_no="20260316000001",
                             report_name="사업보고서 (2025.12)", rcept_date=date(2026, 3, 16))
        s.add(rep)
        s.flush()
        br.store_parsed(s, rep, _doc_zip("20260316000001"))
        s.commit()
    return sf


def _st(s, code: str) -> Stock:
    return s.scalar(select(Stock).where(Stock.short_code == code))


def _t(s, slug: str) -> Theme:
    return s.scalar(select(Theme).where(Theme.slug == slug))


def test_seed_taxonomy_has_no_stock_links(sf):
    with sf() as s:
        assert _t(s, "semiconductor").level == 1 and _t(s, "hbm").level == 3
        assert _t(s, "hbm").parent_id == _t(s, "memory").id and _t(s, "memory").parent_id == _t(s, "semiconductor").id
        assert s.query(ThemeStock).count() == 0
        assert th.seed_themes(s) == 0  # 다시 실행해도 추가 없음
        tree = th.theme_tree(s)
        semi = next(n for n in tree if n["slug"] == "semiconductor")
        assert any(c["slug"] == "memory" and c["children"][0]["slug"] == "hbm" for c in semi["children"])


def test_create_and_hierarchy_rules(sf):
    with sf() as s:
        semi = _t(s, "semiconductor")
        t = th.create_theme(s, name="유리기판", level=3, parent_id=_t(s, "semi-materials").id, keywords=["유리기판", " "])
        assert t.slug == f"theme-{t.id}" and t.keywords == ["유리기판"]
        for kw, msg in [(dict(name="반도체", level=1), "같은 이름"), (dict(name="X", level=1, parent_id=semi.id), "대분류"),
                        (dict(name="X", level=2), "상위 테마가 필요"),
                        (dict(name="X", level=2, parent_id=_t(s, "memory").id), "더 높은 단계"),
                        (dict(name="X", level=1, slug="Bad Slug"), "slug"),
                        (dict(name="X", level=1, status="merged"), "status")]:
            with pytest.raises(th.ThemeError, match=msg):
                th.create_theme(s, **kw)
        # 순환·하위 단계 역전 방지
        with pytest.raises(th.ThemeError):
            th.update_theme(s, _t(s, "memory"), {"level": 3, "parent_id": _t(s, "hbm").id})
        with pytest.raises(th.ThemeError, match="하위 테마보다"):
            th.update_theme(s, _t(s, "memory"), {"level": 3, "parent_id": _t(s, "foundry").id})
        th.update_theme(s, t, {"status": "historical", "aliases": ["글라스 기판"]})
        assert t.status == "historical" and t.aliases == ["글라스 기판"]


def test_link_update_verify_unlink_history(tdb):
    with tdb() as s:
        hbm, st = _t(s, "hbm"), _st(s, "900001")
        ln = th.link_stock(s, hbm, st, relation_type="direct", relevance_score=80, rationale="HBM 생산", by="a")
        assert ln.valid_until == today_kst() + timedelta(days=th.DEFAULT_VALID_DAYS) and ln.last_verified_at
        th.link_stock(s, hbm, st, relation_type="indirect", by="a")  # 점수 비우면 미평가(None)
        assert ln.relevance_score is None
        th.verify_link(s, hbm, st, by="a")
        th.unlink_stock(s, hbm, st, reason="사업 철수", by="a")
        assert ln.status == "removed"
        th.link_stock(s, hbm, st, relation_type="new_business", by="a")  # 재연결은 added
        acts = [h.action for h in s.scalars(select(ThemeMembershipHistory).order_by(ThemeMembershipHistory.id))]
        assert acts == ["added", "updated", "verified", "removed", "added"]
        with pytest.raises(th.ThemeError):
            th.link_stock(s, hbm, st, relation_type="rumor")
        with pytest.raises(th.ThemeError):
            th.link_stock(s, hbm, st, relation_type="direct", relevance_score=101)
        with pytest.raises(th.ThemeError):
            th.link_stock(s, hbm, st, relation_type="direct", valid_until=today_kst() - timedelta(days=1))
        d = th.theme_detail(s, hbm.id)
        assert d["stocks"][0]["code"] == "900001" and d["path"][-1]["slug"] == "memory"
        assert d["history"][0]["stock"] == ("900001", "가짜회사1")
        assert th.stock_lookup(s, "900001")["themes"][0]["theme"]["slug"] == "hbm"


def test_business_report_evidence_must_be_in_source(tdb):
    with tdb() as s:
        hbm, st1, st2 = _t(s, "hbm"), _st(s, "900001"), _st(s, "900002")
        rep_id = s.scalar(select(BusinessReport.id))
        ev = th.add_evidence(s, hbm, st1, source_type="business_report", report_id=rep_id, section_key="overview",
                             excerpt="  당사는 가짜   반도체&부품을 만듭니다. ")
        assert ev.source_ref["rcept_no"] == "20260316000001" and ev.url.endswith("20260316000001")
        assert ev.source_date == date(2026, 3, 16) and ev.excerpt == "당사는 가짜 반도체&부품을 만듭니다."
        with pytest.raises(th.ThemeError, match="원문에 없습니다"):
            th.add_evidence(s, hbm, st1, source_type="business_report", report_id=rep_id, section_key="overview",
                            excerpt="당사는 세계 1위 HBM 기업입니다")
        with pytest.raises(th.ThemeError, match="이 종목의"):
            th.add_evidence(s, hbm, st2, source_type="business_report", report_id=rep_id, section_key="overview",
                            excerpt="당사는 가짜")
        with pytest.raises(LookupError):
            th.add_evidence(s, hbm, st1, source_type="business_report", report_id=rep_id, section_key="nope",
                            excerpt="당사는 가짜")
        with pytest.raises(th.ThemeError, match="주소"):
            th.add_evidence(s, hbm, st1, source_type="news", excerpt="기사 제목 가짜")
        with pytest.raises(th.ThemeError):
            th.add_evidence(s, hbm, st1, source_type="ai", excerpt="AI 가 만든 근거")
        th.add_evidence(s, hbm, None, source_type="admin_note", excerpt="테마 정의 메모")


def test_merge_moves_links_evidence_children_relations(tdb):
    with tdb() as s:
        a = th.create_theme(s, name="가짜A", level=2, parent_id=_t(s, "semiconductor").id, keywords=["a"])
        b = th.create_theme(s, name="가짜B", level=2, parent_id=_t(s, "semiconductor").id)
        child = th.create_theme(s, name="가짜A-하위", level=3, parent_id=a.id)
        other = _t(s, "robot")
        st1, st2 = _st(s, "900001"), _st(s, "900002")
        th.link_stock(s, a, st1, relation_type="direct", relevance_score=70)
        th.link_stock(s, a, st2, relation_type="indirect")
        th.link_stock(s, b, st2, relation_type="direct", relevance_score=90)  # 대상에 이미 있음 → 대상 유지
        th.add_evidence(s, a, None, source_type="admin_note", excerpt="A 메모입니다")
        th.add_relation(s, a, other, "related")
        th.add_relation(s, a, b, "similar")
        out = th.merge_themes(s, a, b, reason="중복", by="adm")
        assert out == {"links": 2, "moved": 1, "kept_existing": 1, "evidence": 1, "children": 1}
        assert a.status == "merged" and a.merged_into_id == b.id and "가짜A" in b.aliases and "a" in b.keywords
        assert s.get(ThemeStock, (b.id, st2.id)).relevance_score == 90
        assert s.get(ThemeStock, (b.id, st1.id)).relevance_score == 70
        assert s.get(ThemeStock, (a.id, st1.id)).status == "removed"
        assert child.parent_id == b.id
        assert s.scalar(select(ThemeEvidence.theme_id)) == b.id
        rels = s.scalars(select(ThemeRelationship)).all()
        assert [(r.theme_a_id, r.theme_b_id) for r in rels] == [tuple(sorted((b.id, other.id)))]
        with pytest.raises(th.ThemeError):
            th.link_stock(s, a, st1, relation_type="direct")
        with pytest.raises(th.ThemeError, match="하위 테마로"):
            th.merge_themes(s, _t(s, "memory"), _t(s, "hbm"))
        assert all(n["slug"] != a.slug for n in th.theme_tree(s)[0]["children"])


def test_split(tdb):
    with tdb() as s:
        src = _t(s, "robot")
        st1, st2 = _st(s, "900001"), _st(s, "900002")
        th.link_stock(s, src, st1, relation_type="direct")
        th.link_stock(s, src, st2, relation_type="direct")
        new, n = th.split_theme(s, src, name="가짜 로봇 부품", stock_ids=[st2.id], reason="세분화")
        assert n == 1 and new.level == 1 and new.parent_id is None
        assert s.get(ThemeStock, (new.id, st2.id)).status == "active"
        assert s.get(ThemeStock, (src.id, st2.id)).status == "removed"
        assert s.scalar(select(ThemeRelationship.relation_type)) == "related"
        with pytest.raises(th.ThemeError, match="연결되지 않은"):
            th.split_theme(s, src, name="가짜2", stock_ids=[st2.id])


@pytest.fixture
def client(tdb, tmp_path):
    from app.api.main import create_app

    settings = make_settings(tmp_path, admin_password_hash=SecretStr(hash_password("very-long-password")))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: tdb
    c = TestClient(app)
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"}).json()
    c.admin = {"Authorization": f"Bearer {tok['access_token']}"}  # type: ignore[attr-defined]
    return c


def test_admin_theme_api(client):
    h = client.admin
    assert client.get("/api/admin/themes").status_code == 401
    tree = client.get("/api/admin/themes", headers=h).json()
    assert tree["labels"]["relation_types"]["direct"] == "직접 사업 관련" and len(tree["tree"]) >= 10
    hbm = next(c for n in tree["tree"] if n["slug"] == "semiconductor" for c in n["children"]
               if c["slug"] == "memory")["children"][0]["id"]
    r = client.post(f"/api/admin/themes/{hbm}/stocks", headers=h,
                    json={"code": "900001", "relation_type": "direct", "relevance_score": 75, "rationale": "가짜 근거"})
    assert r.status_code == 200
    assert client.post(f"/api/admin/themes/{hbm}/stocks", headers=h,
                       json={"code": "999999", "relation_type": "direct"}).status_code == 404
    assert client.post(f"/api/admin/themes/{hbm}/stocks", headers=h,
                       json={"code": "900001", "relation_type": "x"}).status_code == 400
    look = client.get("/api/admin/themes/stock-lookup?code=900001", headers=h).json()
    rep = look["business_report"]["id"]
    ev = client.post(f"/api/admin/themes/{hbm}/evidence", headers=h, json={
        "code": "900001", "source_type": "business_report", "report_id": rep, "section_key": "products",
        "excerpt": "가짜칩 | 1,000 | 80%"})
    assert ev.status_code == 200
    bad = client.post(f"/api/admin/themes/{hbm}/evidence", headers=h, json={
        "code": "900001", "source_type": "business_report", "report_id": rep, "section_key": "products",
        "excerpt": "가짜칩 매출 1조"})
    assert bad.status_code == 400
    d = client.get(f"/api/admin/themes/{hbm}", headers=h).json()
    assert d["stocks"][0]["evidence_count"] == 1 and d["evidence"][0]["source_ref"]["section_key"] == "products"
    new = client.post("/api/admin/themes", headers=h, json={"name": "가짜 테마", "level": 1}).json()
    assert client.patch(f"/api/admin/themes/{new['id']}", headers=h, json={"keywords": ["가짜"]}).status_code == 200
    rel = client.post(f"/api/admin/themes/{new['id']}/relations", headers=h,
                      json={"other_id": hbm, "relation_type": "related"}).json()
    assert client.delete(f"/api/admin/themes/{hbm}/relations/{rel['id']}", headers=h).status_code == 200
    sp = client.post(f"/api/admin/themes/{hbm}/split", headers=h, json={"name": "가짜 분리", "codes": ["900001"]})
    assert sp.json()["moved"] == 1
    assert client.post(f"/api/admin/themes/{sp.json()['id']}/stocks/900001/verify", headers=h).status_code == 200
    assert client.delete(f"/api/admin/themes/{sp.json()['id']}/stocks/900001?reason=t", headers=h).status_code == 200
    m = client.post(f"/api/admin/themes/{new['id']}/merge", headers=h, json={"target_id": sp.json()["id"]})
    assert m.status_code == 200 and m.json()["links"] == 0
    assert client.get("/api/admin/themes/999999", headers=h).status_code == 404
