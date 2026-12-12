"""v0.4 ④ 테스트: 테마 관심도(온도)·생애주기·조회. 시세는 테스트용 가짜 데이터다(Mock)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import Stock, Theme, ThemeLifecycleHistory, ThemeScore
from app.jobs.handlers import REGISTRY
from app.services import theme_scores as ts
from app.services import themes as th
from tests.conftest import make_settings, session_cookie
from tests.theme_fixtures import CLUSTER, DAYS, LAST, seed_prices

pytestmark = [pytest.mark.db, pytest.mark.mock]

LP = ts.DEFAULT_PARAMS["lifecycle"]


@pytest.fixture
def tdb(sf):
    seed_prices(sf)
    with sf() as s:
        st = {x.short_code: x for x in s.scalars(select(Stock))}
        hot = th.create_theme(s, name="가짜급등", level=1, slug="fake-hot")
        sub = th.create_theme(s, name="가짜급등세부", level=2, parent_id=hot.id, slug="fake-hot-sub")
        calm = th.create_theme(s, name="가짜평온", level=1, slug="fake-calm")
        mixed = th.create_theme(s, name="가짜혼합", level=1, slug="fake-mixed")
        small = th.create_theme(s, name="가짜소형", level=1, slug="fake-small")
        for code in CLUSTER[:3]:
            th.link_stock(s, hot, st[code], relation_type="direct", relevance_score=80)
        th.link_stock(s, sub, st[CLUSTER[3]], relation_type="direct")
        for code in ("600010", "600011", "600012", "600013"):
            th.link_stock(s, calm, st[code], relation_type="indirect")
        for code in (CLUSTER[0], CLUSTER[1], "600020", "600021"):
            th.link_stock(s, mixed, st[code], relation_type="direct")
        th.link_stock(s, small, st["600025"], relation_type="direct")
        s.commit()
    return sf


def test_scores_rank_and_coverage(tdb):
    with tdb() as s:
        out = ts.compute_theme_scores(s, LAST)
        assert out["themes"] == 3 and out["skipped_small"] == 2 and out["no_members"] >= 0  # 1종목 테마(세부·소형)는 계산하지 않음
        rows = {r.theme_id: r for r in s.scalars(select(ScoreQ))}
        names = {t.id: t.slug for t in s.scalars(select(Theme))}
        by_slug = {names[k]: v for k, v in rows.items()}
        hot = by_slug["fake-hot"]
        assert hot.rank == 1 and hot.member_count == 4  # 하위 테마 구성 종목 포함
        assert by_slug["fake-calm"].score < hot.score
        # 뉴스·웹·수급 미확보 → 확보율 = (25+25+15)/100
        assert hot.coverage_pct == 65.0 and set(hot.components) == {"rel_return", "tv_growth", "up_ratio"}
        assert abs(sum(hot.applied_weights.values()) - 100) < 0.5
        assert hot.metrics["missing"]["news"] and hot.metrics["tv_ratio"] > 2
        assert hot.datasets == ["public_data/stock_price_info"]
        assert hot.metrics["stocks"][0]["code"] in CLUSTER


def test_min_coverage_blocks_score(tdb):
    with tdb() as s:
        p = {**ts.DEFAULT_PARAMS, "min_coverage": 90}
        ts.create_version(s, p, note="t", by="t", activate=True)
        ts.compute_theme_scores(s, LAST)
        assert all(r.score is None and r.rank is None for r in s.scalars(select(ScoreQ)))


def test_version_validation(tdb):
    with tdb() as s:
        with pytest.raises(ValueError):
            ts.create_version(s, {"weights": {"rel_return": 1}}, note=None, by="t", activate=False)
        w = dict.fromkeys(ts.COMPONENTS, 0) | {"news": 50}
        with pytest.raises(ValueError):
            ts.create_version(s, {"weights": w}, note=None, by="t", activate=False)
        v = ts.create_version(s, {"weights": {**ts.DEFAULT_PARAMS["weights"], "tv_growth": 50}}, note=None, by="t",
                              activate=True)
        assert v.version == "ts-2" and [x["active"] for x in ts.list_versions(s)] == [True, False]


def test_lifecycle_rules():
    def h(scores, up=0.5):
        return [(x, up) for x in scores]

    assert ts.lifecycle_state([], 50, 0.5, new_theme=True, lp=LP) == "emerging"
    assert ts.lifecycle_state([], 50, 0.5, new_theme=False, lp=LP) is None
    assert ts.lifecycle_state(h([10] * 19), 15, 0.5, new_theme=False, lp=LP) == "faded"
    assert ts.lifecycle_state(h([80] * 5 + [30] * 10), 65, 0.5, new_theme=False, lp=LP) == "resurging"
    assert ts.lifecycle_state(h([30] * 10), 75, 0.3, new_theme=False, lp=LP) == "concentrated"
    assert ts.lifecycle_state(h([40] * 5, 0.4), 55, 0.7, new_theme=False, lp=LP) == "spreading"
    assert ts.lifecycle_state(h([40] * 5), 55, 0.5, new_theme=False, lp=LP) == "rising"
    assert ts.lifecycle_state(h([75] * 14), 72, 0.5, new_theme=False, lp=LP) == "sustained"
    assert ts.lifecycle_state(h([70] * 5), 55, 0.5, new_theme=False, lp=LP) == "slowing"
    assert ts.lifecycle_state(h([55] * 5), 40, 0.5, new_theme=False, lp=LP) == "declining"
    assert ts.lifecycle_state(h([50] * 5), 52, 0.5, new_theme=False, lp=LP) is None
    assert ts.lifecycle_state(h([50] * 5), None, None, new_theme=False, lp=LP) is None


def test_backfill_job_lifecycle_and_views(tdb):
    with tdb() as s:
        ids = {t.slug: t.id for t in s.scalars(select(Theme))}
    from app.jobs.handlers import JobContext

    with tdb() as s:
        ctx = JobContext(session=s, settings=make_settings(), session_factory=tdb)
        out = REGISTRY["themes.scores"].run(ctx, {"start": DAYS[25].isoformat(), "end": LAST.isoformat()})
        assert out["days"] == 20
        # 같은 날 재계산은 덮어쓴다(중복 없음)
        ts.compute_theme_scores(s, LAST)
        assert s.scalar(select(ScoreQ).where(ScoreQ.trade_date == LAST, ScoreQ.theme_id == ids["fake-hot"]))
        assert len(list(s.scalars(select(ScoreQ).where(ScoreQ.trade_date == LAST)))) == 3
        hist = list(s.scalars(select(ThemeLifecycleHistory).where(ThemeLifecycleHistory.theme_id == ids["fake-hot"])))
        assert hist and hist[0].to_state == "emerging"  # 생성 30일 이내 신규 테마
        assert s.get(Theme, ids["fake-hot"]).lifecycle_state == \
            s.scalar(select(ScoreQ.lifecycle_state).where(ScoreQ.trade_date == LAST, ScoreQ.theme_id == ids["fake-hot"]))
        ov = ts.themes_overview(s)
        assert ov["trade_date"] == LAST.isoformat() and ov["hot"][0]["slug"] == "fake-hot"
        assert ov["hot"][0]["delta"] is not None
        # 가짜급등·가짜혼합은 2종목 공유 → 관계 간선, 상·하위(가짜급등세부)는 제외
        edges = {(e["a"], e["b"]) for e in ov["graph"]["edges"]}
        assert (min(ids["fake-hot"], ids["fake-mixed"]), max(ids["fake-hot"], ids["fake-mixed"])) in edges
        d = ts.theme_public_detail(s, "fake-hot")
        assert d["score"]["rank"] == 1 and len(d["history"]) == 20
        assert d["theme"]["children"][0]["slug"] == "fake-hot-sub"
        assert {m["code"] for m in d["members"]} == set(CLUSTER[:3])
        assert d["members"][0]["return_pct"] is not None
        assert ts.theme_public_detail(s, "nope") is None


def test_admin_scores_api(tdb, tmp_path):
    settings = make_settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: tdb
    c = TestClient(app)
    h = session_cookie(settings)
    assert c.get("/api/admin/themes/scores").status_code == 401
    r = c.get("/api/admin/themes/scores", headers=h).json()
    assert r["overview"] is None and r["versions"][0]["version"] == "ts-1"
    assert c.post("/api/admin/themes/scores/compute", headers=h, json={}).json()["themes"] == 3
    r = c.get("/api/admin/themes/scores", headers=h).json()
    assert r["overview"]["hot"][0]["slug"] == "fake-hot" and r["labels"]["lifecycle"]["emerging"]
    bad = c.post("/api/admin/themes/scores/versions", headers=h, json={"params": {"weights": {"x": 1}}})
    assert bad.status_code == 400
    ok = c.post("/api/admin/themes/scores/versions", headers=h,
                json={"params": {"weights": ts.DEFAULT_PARAMS["weights"], "min_members": 4}, "note": "t"})
    assert ok.json()["version"] == "ts-2"


ScoreQ = ThemeScore
