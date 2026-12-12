"""v0.4 ③ 테스트: 규칙 기반 테마 제안, AI 분류(원문 대조 검증), 시장 동반 움직임 후보 탐지, AI 공통점 조사, 검토.

모든 기업·사업보고서·시세는 테스트용 가짜 데이터이며, AI 응답은 테스트에서 직접 만든 문자열이다(Mock).
"""

from __future__ import annotations

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.ai import jobs as ai
from app.ai.structured import validate_classification
from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import (
    AiJob,
    BusinessReport,
    DataLicense,
    Stock,
    Theme,
    ThemeCandidate,
    ThemeEvidence,
    ThemeLinkSuggestion,
    ThemeStock,
)
from app.services import business_reports as br
from app.services import theme_classify as tc
from app.services import theme_discovery as tdisc
from app.services import themes as th
from tests.conftest import make_settings, session_cookie
from tests.test_v04 import _doc_zip, _seed_companies
from tests.theme_fixtures import CLUSTER, LAST, seed_prices

pytestmark = [pytest.mark.db, pytest.mark.mock]


def _allow(sf, *datasets: str, scope: str = "ai_transfer") -> None:
    with sf() as s:
        for ds in datasets:
            prov, _, name = ds.partition("/")
            s.execute(update(DataLicense).where(DataLicense.provider_code == prov, DataLicense.dataset == name)
                      .values({scope: "allowed"}))
        s.commit()


@pytest.fixture
def cdb(sf):
    _seed_companies(sf)
    with sf() as s:
        for cid, corp in ((1, "00000001"), (2, "00000002")):
            rep = BusinessReport(company_id=cid, corp_code=corp, rcept_no=f"2026031600000{cid}",
                                 report_name="사업보고서 (2025.12)", rcept_date=date(2026, 3, 16))
            s.add(rep)
            s.flush()
            br.store_parsed(s, rep, _doc_zip(rep.rcept_no))
        s.commit()
    return sf


def _t(s, slug):
    return s.scalar(select(Theme).where(Theme.slug == slug))


def _st(s, code):
    return s.scalar(select(Stock).where(Stock.short_code == code))


# ── 규칙 ──────────────────────────────────────────────────────
def test_keyword_pattern():
    assert tc.keyword_pattern("AI").search("생성형 AI 서비스") and not tc.keyword_pattern("AI").search("AIR 필터")
    assert tc.keyword_pattern("반도체 장비").search("반도체장비 제조")
    assert tc.keyword_pattern("hbm").search("HBM3E")


def test_match_report_relations():
    m = tc.match_report({"overview": "가짜칩을 만든다. 가짜칩 매출", "new_business": "로봇"}, ["가짜칩"])
    assert m["relation_type"] == "direct" and m["score"] == 6.0 and m["quotes"][0]["section_key"] == "overview"
    m = tc.match_report({"overview": "무관", "new_business": "신규 사업으로 로봇 진출"}, ["로봇"])
    assert m["relation_type"] == "new_business"
    assert tc.match_report({"overview": "로봇 한 번", "raw_materials": "로봇"}, ["로봇"]) is None  # 핵심 1회뿐
    assert tc.match_report({"overview": "x"}, []) is None


def test_rule_classify_accept_reject(cdb):
    with cdb() as s:
        semi = _t(s, "semiconductor")
        fake = th.create_theme(s, name="가짜칩", level=2, parent_id=semi.id, keywords=["가짜"])
        child = th.create_theme(s, name="가짜 로봇 진출", level=2, parent_id=_t(s, "robot").id, keywords=["로봇"])
        s.commit()
        out = tc.rule_classify(s)
        assert out["reports"] == 2 and out["created"] == 4
        sugs = s.scalars(select(ThemeLinkSuggestion).order_by(ThemeLinkSuggestion.id)).all()
        by_theme = {(x.theme_id, x.stock_id): x for x in sugs}
        st1 = _st(s, "900001")
        assert by_theme[(fake.id, st1.id)].relation_type == "direct"
        assert by_theme[(child.id, st1.id)].relation_type == "new_business"
        assert (_t(s, "robot").id, st1.id) not in by_theme  # 하위 테마가 일치하면 상위는 빠진다
        ev = by_theme[(fake.id, st1.id)].evidence[0]
        assert ev["report_id"] and ev["quote"] and not ev["quote"].startswith("[")
        # 다시 실행하면 갱신만
        assert tc.rule_classify(s)["updated"] == 4
        # 승인: 연결 + 원문 근거 등록
        res = tc.accept_suggestion(s, by_theme[(fake.id, st1.id)], relevance_score=60, by="adm")
        s.commit()
        assert res["evidence_added"] >= 1 and res["evidence_failed"] == 0
        ln = s.get(ThemeStock, (fake.id, st1.id))
        assert ln.origin == "rule" and ln.relevance_score == 60 and ln.relation_type == "direct"
        assert s.query(ThemeEvidence).count() == res["evidence_added"]
        with pytest.raises(th.ThemeError):
            tc.accept_suggestion(s, by_theme[(fake.id, st1.id)])
        # 거절하면 같은 보고서로는 다시 제안하지 않는다
        st2 = _st(s, "900002")
        tc.reject_suggestion(s, by_theme[(fake.id, st2.id)], note="무관", by="adm")
        s.commit()
        again = tc.rule_classify(s)
        assert again["skipped_linked"] == 1 and again["skipped_rejected"] == 1
        lst = tc.list_suggestions(s)
        assert lst["total"] == 2 and lst["pending_by_source"] == {"rule": 2}


# ── AI 분류 ───────────────────────────────────────────────────
def _lease(s, job_type):
    job, _ = ai.lease_next(s, "w1", [job_type])
    s.commit()
    return job


def _resp(job, **body):
    return json.dumps({"schema_version": "1.0", "job_id": str(job.id), "analysis_type": job.job_type,
                       "data_as_of": job.request_json["data_as_of"], **body}, ensure_ascii=False)


def test_ai_classification_blocked_without_license(cdb):
    with cdb() as s:
        out = tc.enqueue_ai_classification(s, limit=5)
        assert out["created"] == 0 and "dart/document" in out["blocked"]


def test_ai_classification_end_to_end(cdb):
    _allow(cdb, "dart/document")
    with cdb() as s:
        out = tc.enqueue_ai_classification(s, limit=1)
        assert out["created"] == 1
        assert tc.enqueue_ai_classification(s, limit=5)["skipped_done"] == 1
        with pytest.raises(ValueError):
            ai.create_ai_job(s, "theme-classification", LAST, created_by="t")  # subject 필수
        job = _lease(s, "theme-classification")
        req = job.request_json
        assert req["subject"]["code"] == "900001" and "overview" in req["report_sections"]
        assert any(t["slug"] == "hbm" for t in req["theme_catalog"]) and req["license_scope"] == ["dart/document"]
        raw = _resp(job, classifications=[
            {"theme_slug": "semi-materials", "relation_type": "direct", "confidence": "medium", "reason": "칩 제조",
             "evidence": [{"section_key": "overview", "quote": "당사는 가짜 반도체&부품을 만듭니다."}]},
            {"theme_slug": "hbm", "relation_type": "direct", "confidence": "high", "reason": "x",
             "evidence": [{"section_key": "overview", "quote": "당사는 HBM 세계 1위입니다"}]},  # 원문에 없음
            {"theme_slug": "made-up", "relation_type": "direct", "confidence": "high", "reason": "x", "evidence": []},
            {"theme_slug": "robot", "relation_type": "market_expectation", "confidence": "low", "reason": "기대"},
            {"theme_slug": "ai", "relation_type": "indirect", "confidence": "low", "reason": "적극 매수",
             "evidence": [{"section_key": "overview", "quote": "두 번째 줄"}]},
        ], new_theme_proposals=[
            {"name": "가짜 로봇 부품", "parent_slug": "robot", "keywords": ["로봇 부품"], "reason": "신규 진출",
             "evidence": [{"section_key": "new_business", "quote": "향후 신규 사업으로 가짜 로봇 분야에 진출할 계획입니다."}]},
            {"name": "반도체", "reason": "중복", "evidence": []},
        ], uncertainties=["매출 비중 미확인"])
        res = ai.submit_result(s, job.id, "w1", raw, model="m", ai_provider="openclaw", latency_ms=1)
        assert res["job_status"] == "completed" and res["story_id"] is None
        assert res["applied"] == {"suggestions": 2, "candidates": 1}
        v = res["validation"]
        assert not v["passed"] and v["accepted"] == {"classifications": 2, "proposals": 1}
        codes = {e["code"] for e in v["errors"]}
        assert {"quote_not_in_source", "unknown_theme", "forbidden_expression"} <= codes
        sugs = s.scalars(select(ThemeLinkSuggestion).where(ThemeLinkSuggestion.source == "ai")).all()
        assert {x.relation_type for x in sugs} == {"direct", "market_expectation"}
        assert all(x.ai_job_id == job.id for x in sugs)
        cand = s.scalar(select(ThemeCandidate))
        assert cand.source == "ai_report" and cand.parent_theme_id == _t(s, "robot").id
        assert cand.evidence[0]["code"] == "900001"
        # 승인하면 원문 근거가 다시 검증되어 등록된다
        theme = tdisc.approve_candidate(s, cand, by="adm")
        s.commit()
        assert theme.level == 2 and theme.origin == "discovery"
        assert s.scalar(select(ThemeEvidence).where(ThemeEvidence.theme_id == theme.id)).source_type == "business_report"


def test_classification_id_mismatch_rejects_all():
    req = {"job_id": "1", "analysis_type": "theme-classification", "data_as_of": "x",
           "report_sections": {"overview": "가나다라마"}, "theme_catalog": [{"slug": "a", "name": "A"}]}
    raw = json.dumps({"job_id": "2", "analysis_type": "theme-classification", "data_as_of": "x",
                      "classifications": [{"theme_slug": "a", "relation_type": "direct", "confidence": "low",
                                           "reason": "r", "evidence": [{"section_key": "overview", "quote": "가나다라마"}]}]})
    _, v, cleaned = validate_classification(raw, req)
    assert not v["passed"] and cleaned["classifications"] == []
    _, v, _ = validate_classification("not json", req)
    assert v["stage"] == "parse"
    _, v, _ = validate_classification(json.dumps({**json.loads(raw), "job_id": "1", "classifications": {}}), req)
    assert v["stage"] == "schema"


# ── 시장 기반 탐지 ────────────────────────────────────────────
P = {"mover_pct": 20.0}


def test_discover_cluster_then_dedupe_and_explained(sf):
    seed_prices(sf)
    with sf() as s:
        out = tdisc.discover(s, LAST, params=P, trigger_ai=False)
        assert out["movers"] == 4 and out["clusters"] == 1 and len(out["created"]) == 1
        cand = s.get(ThemeCandidate, out["created"][0])
        assert sorted(m["code"] for m in cand.members) == CLUSTER and cand.name is None
        assert cand.stats["avg_corr"] >= 0.5 and cand.stats["avg_tv_ratio"] >= 2.5
        assert all(m["relative_pp"] > 0 for m in cand.members)
        again = tdisc.discover(s, LAST, params=P, trigger_ai=False)
        assert again["duplicate"] == 1 and again["created"] == []
        # 묶음 대부분이 이미 한 테마에 있으면 후보를 만들지 않는다
        tdisc.reject_candidate(s, cand, note="중복", by="t")
        s.execute(update(ThemeCandidate).values(status="rejected"))
        robot = _t(s, "robot")
        for code in CLUSTER[:2]:
            th.link_stock(s, robot, _st(s, code), relation_type="direct")
        s.commit()
        assert tdisc.discover(s, LAST, params=P, trigger_ai=False)["explained"] == 1


def test_discover_needs_history(sf):
    seed_prices(sf)
    with sf() as s:
        out = tdisc.discover(s, date(2026, 9, 10), params=P, trigger_ai=False)
        assert out["movers"] == 0 and "note" in out


def test_discovery_ai_and_approval(sf):
    seed_prices(sf)
    _allow(sf, "public_data/stock_price_info")
    with sf() as s:
        out = tdisc.discover(s, LAST, params=P)
        assert out["ai"][0]["ai_job_id"]
        cand = s.get(ThemeCandidate, out["created"][0])
        job = _lease(s, "theme-discovery")
        assert job.request_json["subject"]["candidate_id"] == str(cand.id)
        assert "business_summaries" not in job.request_json  # 사업보고서 권한 없음 → 제외
        assert job.request_json["excluded_datasets"][0]["dataset"] == "dart/document"
        raw = _resp(job, is_theme_likely="yes", proposed_name="가짜 유리기판", proposed_description="공통 사업",
                    parent_slug="semi-materials", keywords=["유리기판"], common_points=[
                        {"text": "네 종목 모두 유리기판 사업을 한다",
                         "evidence": [{"type": "web", "url": "https://example.com/a", "title": "유리기판 기사"}]},
                        {"text": "매출이 999% 늘었다",
                         "evidence": [{"type": "web", "url": "https://example.com/b", "title": "기사"}]},
                        {"text": "근거 없음", "evidence": []},
                        {"text": "123456 도 관련", "evidence": [{"type": "web", "url": "https://e.com", "title": "t"}]},
                    ], uncertainties=["사업 비중 미확인"])
        res = ai.submit_result(s, job.id, "w1", raw, model="m", ai_provider="openclaw", latency_ms=1)
        assert res["applied"] == {"updated": 1} and res["validation"]["accepted"] == {"common_points": 1}
        s.refresh(cand)
        assert cand.name == "가짜 유리기판" and cand.parent_theme_id == _t(s, "semi-materials").id
        assert len(cand.ai_result["common_points"]) == 1
        # 일부 종목만 새 테마로 승인(관계는 기본 '관련성 미확인')
        theme = tdisc.approve_candidate(s, cand, codes=CLUSTER[:3], by="adm")
        s.commit()
        assert theme.name == "가짜 유리기판" and theme.level == 3 and theme.parent_id == _t(s, "semi-materials").id
        links = s.scalars(select(ThemeStock).where(ThemeStock.theme_id == theme.id)).all()
        assert len(links) == 3 and {x.relation_type for x in links} == {"unverified"}
        with pytest.raises(th.ThemeError):
            tdisc.reject_candidate(s, cand)


def test_admin_review_api(cdb, tmp_path):
    settings = make_settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: cdb
    c = TestClient(app)
    h = session_cookie(settings)
    with cdb() as s:
        th.create_theme(s, name="가짜칩", level=2, parent_id=_t(s, "semiconductor").id, keywords=["가짜"])
        s.commit()
    assert c.post("/api/admin/themes/run", json={"action": "rule_classify"}).status_code == 401
    r = c.post("/api/admin/themes/run", json={"action": "rule_classify"}, headers=h).json()
    assert r["created"] >= 2
    lst = c.get("/api/admin/themes/suggestions", headers=h).json()
    sid = lst["items"][0]["id"]
    assert lst["items"][0]["evidence"] and lst["items"][0]["theme"]["name"]
    assert c.post(f"/api/admin/themes/suggestions/{sid}/accept", headers=h, json={"relevance_score": 50}).json()[
        "evidence_added"] >= 1
    assert c.post(f"/api/admin/themes/suggestions/{sid}/accept", headers=h, json={}).status_code == 400
    sid2 = lst["items"][1]["id"]
    assert c.post(f"/api/admin/themes/suggestions/{sid2}/reject", headers=h, json={"note": "x"}).status_code == 200
    assert c.post("/api/admin/themes/run", json={"action": "ai_classify"}, headers=h).json()["blocked"]
    assert c.post("/api/admin/themes/run", json={"action": "nope"}, headers=h).status_code == 400
    assert c.get("/api/admin/themes/candidates", headers=h).json() == {"items": []}
    assert c.post("/api/admin/themes/candidates/999/approve", headers=h, json={}).status_code == 404
    with cdb() as s:
        assert s.scalar(select(AiJob.id)) is None
