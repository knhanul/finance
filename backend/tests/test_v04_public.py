"""v0.4 ⑤ 테스트: 공개 테마 API(권한 확인), theme-analysis AI 요청. 시세·근거는 테스트용 가짜 데이터(Mock)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.ai import jobs as ai
from app.ai.licenses import LicenseBlockedError
from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import DataLicense, Stock, Theme
from app.jobs.worker import DEFAULT_SCHEDULE
from app.services import theme_scores as ts
from app.services import themes as th
from tests.conftest import make_settings
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)
from tests.theme_fixtures import CLUSTER, LAST

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"
DOC = "dart/document"


def _lic(sf, scope: str, value: str, *datasets: str) -> None:
    with sf() as s:
        for ds in datasets:
            p, _, n = ds.partition("/")
            s.execute(update(DataLicense).where(DataLicense.provider_code == p, DataLicense.dataset == n)
                      .values({scope: value}))
        s.commit()


@pytest.fixture
def scored(tdb):  # noqa: F811
    with tdb() as s:
        hot = s.scalar(select(Theme).where(Theme.slug == "fake-hot"))
        st = s.scalar(select(Stock).where(Stock.short_code == CLUSTER[0]))
        th.add_evidence(s, hot, st, source_type="admin_note", excerpt="테스트용 가짜 근거 메모입니다")
        link = th.link_stock(s, hot, st, relation_type="direct", relevance_score=90, rationale="가짜 연결 이유")
        assert link.relevance_score == 90
        s.commit()
        ts.compute_theme_scores(s, LAST)
    return tdb


def _client(sf, tmp_path) -> TestClient:
    settings = make_settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    return TestClient(app)


def test_public_themes_gated(scored, tmp_path):
    c = _client(scored, tmp_path)
    r = c.get("/api/public/themes").json()
    assert r["blocked"] is True and PRICES in r["datasets"]  # 기본값: 공개 권한 미확인
    d = c.get("/api/public/themes/fake-hot").json()
    assert d["scores_hidden"] and d["score"] is None and d["history"] == []
    assert d["members"] and all(m["return_pct"] is None for m in d["members"])  # 구성은 보이되 시세 파생값은 숨김
    assert d["evidence_hidden"] and all(m["evidence"] == [] and m["rationale"] is None for m in d["members"])
    assert c.get("/api/public/themes/nope").status_code == 404

    _lic(scored, "public_web", "allowed", PRICES)
    r = c.get("/api/public/themes").json()
    assert r["blocked"] is False and r["hot"][0]["slug"] == "fake-hot" and r["labels"]["lifecycle"]
    assert r["graph"]["nodes"] and r["stories"] == []
    d = c.get("/api/public/themes/fake-hot").json()
    assert not d["scores_hidden"] and d["score"]["rank"] == 1 and d["history"]
    assert "stocks" not in d["score"]["metrics"]
    top = next(m for m in d["members"] if m["code"] == CLUSTER[0])
    assert top["return_pct"] is not None and top["evidence"] == [] and top["rationale"] is None

    _lic(scored, "public_web", "allowed", DOC)
    d = c.get("/api/public/themes/fake-hot").json()
    top = next(m for m in d["members"] if m["code"] == CLUSTER[0])
    assert not d["evidence_hidden"] and top["rationale"] == "가짜 연결 이유"
    assert top["evidence"][0]["excerpt"].startswith("테스트용 가짜")
    assert d["members"][0]["code"] == CLUSTER[0]  # 관련성 점수 높은 순


def test_public_themes_empty(tdb, tmp_path):  # noqa: F811
    assert _client(tdb, tmp_path).get("/api/public/themes").json() == {"blocked": False, "available": False}


def test_theme_analysis_request(scored):
    with scored() as s:
        with pytest.raises(LicenseBlockedError):
            ai.create_ai_job(s, "theme-analysis", LAST, created_by="t")
    _lic(scored, "ai_transfer", "allowed", PRICES)
    with scored() as s:
        job = ai.create_ai_job(s, "theme-analysis", LAST, created_by="t")
        req = job.request_json
        assert req["analysis_type"] == "theme-analysis" and req["metrics"]["hot"][0]["slug"] == "fake-hot"
        assert req["metrics"]["top_members"]["fake-hot"] and "evidence_excerpts" not in req
        assert DOC not in job.license_scope and req["subject"]["period_days"] == 5
        assert "투자 추천이 아님" in req["metrics"]["score_note"]
        with pytest.raises(LookupError):
            ai.create_ai_job(s, "theme-analysis", LAST.replace(day=1), created_by="t", force=True)


def test_schedule_has_theme_jobs():
    ids = {x["id"]: x for x in DEFAULT_SCHEDULE}
    assert ids["theme_scores"]["time"] == "14:40" and ids["theme_scores"]["job_type"] == "themes.scores"
    assert ids["ai_theme_analysis"]["params"] == {"job_type": "theme-analysis"}
