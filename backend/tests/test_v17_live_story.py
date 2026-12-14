"""장중·장 마감 이야기(토스 1분봉 스냅샷 → AI) 테스트.

시세·스냅샷은 테스트용으로 만든 가짜 데이터이며 실제 시장 데이터가 아니다.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.ai import jobs as ai
from app.ai.live import enqueue_live_story
from app.core import timeutil
from app.core.timeutil import KST
from app.db.models import AiJob, AiStory, IntradaySnapshot, MarketIndexDaily, Stock
from app.services import intraday_snapshot as snap
from app.services import intraday_story as live
from tests.test_v02 import D1, _set_license, client, mdb  # noqa: F401

pytestmark = [pytest.mark.mock, pytest.mark.db]
D2 = D1 + timedelta(days=1)  # 확정 시세(D1) 다음 거래일의 장중
ALL_DS = ("public_data/stock_price_info", "kis/domestic_quotes", "ecos/statistics", "toss/minute_bars")


def _at(h: int, m: int) -> datetime:
    return datetime(D2.year, D2.month, D2.day, h, m, tzinfo=KST)


def _rows(kospi_up: int = 20) -> list[list]:
    rows = []
    for i in range(30):  # KOSPI 100000~100029: 앞 kospi_up 개 +2%, 나머지 -1%
        r = 2.0 if i < kospi_up else -1.0
        rows.append([f"{100000 + i:06d}", r, 10000.0, 200_000, round(10000 / (1 + r / 100), 2)])
    for i in range(30):  # KOSDAQ 200000~200029: 모두 +1.5%
        rows.append([f"{200000 + i:06d}", 1.5, 5000.0, 100_000, round(5000 / 1.015, 2)])
    rows.append(["999999", None, 1000.0, 10, None])  # 종목 마스터에 없고 등락률도 없는 종목
    return rows


def _save_snapshot(sf, now: datetime, rows: list[list] | None = None) -> None:
    rows = rows if rows is not None else _rows()
    payload = {"available": True, "trade_date": now.date().isoformat(), "as_of": now.isoformat(timespec="minutes"),
               "universe_count": len(rows), "stocks": len(rows), "ranked": sum(1 for r in rows if r[1] is not None),
               "top_gainers": [], "top_losers": [], "top_volume": [], "breadth": {"up": 0, "down": 0, "flat": 0},
               "rows": rows, "sector_stats": snap.sector_stats(
                   [{"change_rate": r[1], "sectors": ["반도체" if r[0] < "100010" else "바이오"]}
                    for r in rows if r[1] is not None])}
    with sf() as s:
        row = s.get(IntradaySnapshot, 1)
        vals = {"trade_date": now.date(), "as_of": now, "computed_at": now, "elapsed_ms": 1, "payload": payload,
                "state": {}}
        if row is None:
            s.add(IntradaySnapshot(id=1, **vals))
        else:
            for k, v in vals.items():
                setattr(row, k, v)
        s.commit()


@pytest.fixture
def ldb(mdb, monkeypatch):  # noqa: F811
    """확정 시세(D1)가 있는 DB + 모든 데이터 이용 권한 허용 + 상장주식수 + 시계 고정 가능."""
    _set_license(mdb, "ai_transfer", "allowed", ALL_DS)
    _set_license(mdb, "public_web", "allowed", ALL_DS)
    with mdb() as s:
        s.execute(update(Stock).values(listed_shares=1_000_000))
        s.execute(update(Stock).where(Stock.short_code == "100000").values(listed_shares=1_000_000_000))
        s.commit()
    clock = {"now": _at(11, 2)}
    monkeypatch.setattr(timeutil, "now_kst", lambda: clock["now"])
    mdb.clock = clock
    return mdb


def _live_response(req: dict) -> dict:
    k = req["metrics"]["markets"]["KOSPI"]
    b = k["breadth"]
    return {
        "schema_version": "1.0", "job_id": req["job_id"], "analysis_type": req["analysis_type"],
        "data_as_of": req["data_as_of"],
        "title": "오른 종목이 더 많았던 장중 시장",
        "summary": f"코스피에서 오른 종목은 {b['up']}개, 내린 종목은 {b['down']}개였습니다(잠정).",
        "story": (f"추정 거래대금은 {k['trading_value_est']['total_display']}입니다. "
                  f"종목 평균 등락률은 {b['equal_weighted_change']}%로 집계됐습니다."),
        "confirmed_facts": [{"text": f"코스피 상승 종목 {b['up']}개(잠정)", "source_ids": ["s1"]}],
        "interpretations": [], "possible_causes": [],
        "uncertainties": ["원인은 아직 확인 전입니다."], "watch_points": ["장 마감까지 상승 종목 수"],
        "related_stocks": [], "related_themes": [], "sources": [], "confidence": "low",
    }


def _run_job(sf, job_id: int) -> dict:
    with sf() as s:
        job, why = ai.lease_next(s, "w1")
        assert job is not None and job.id == job_id, why
        return ai.submit_result(s, job.id, "w1", json.dumps(_live_response(job.request_json), ensure_ascii=False),
                                model="m", ai_provider="openclaw", latency_ms=1)


# ── 스냅샷·집계 ─────────────────────────────────────────────────
def test_sector_stats_min_count_and_order():
    ranked = ([{"change_rate": 1.0, "sectors": ["A"]}] * 5 + [{"change_rate": -2.0, "sectors": ["B", "A"]}] * 5
              + [{"change_rate": 9.0, "sectors": ["C"]}] * 4)
    out = snap.sector_stats(ranked)
    assert [x["name"] for x in out] == ["A", "B"]  # C 는 4종목이라 제외, 평균 내림차순
    assert out[0] == {"name": "A", "count": 10, "up": 5, "down": 5, "avg_rate": -0.5}


def test_read_summary_hides_rows_and_sector_stats(ldb):
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:
        out = snap.read_summary(s, _at(11, 3))
    assert "rows" not in out and "sector_stats" not in out and out["available"]


def test_market_view_by_market(ldb):
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:
        s.add(MarketIndexDaily(index_code="0001", trade_date=D2, provider_code="kis", name="코스피",
                               close=Decimal("2550"), change=Decimal("25"), change_rate=Decimal("0.99")))
        s.commit()
        payload, _ = live.load_snapshot(s)
        v = live.market_view(s, payload, include_index=True)
    k, q = v["markets"]["KOSPI"], v["markets"]["KOSDAQ"]
    assert k["breadth"]["up"] == 20 and k["breadth"]["down"] == 10 and q["breadth"]["up"] == 30
    assert k["breadth"]["equal_weighted_change"] == 1.0  # (20×2 − 10×1)/30
    # 상장주식수가 큰 100000(+2%)이 시가총액 가중 등락률을 끌어올린다
    assert k["breadth"]["cap_weighted_change_est"] > k["breadth"]["equal_weighted_change"]
    assert k["trading_value_est"]["total_display"] == "600억원"  # 30종목 × 10,000원 × 200,000주
    assert v["coverage"]["matched_to_kospi_kosdaq"] == 60  # 999999 는 종목 마스터에 없어 제외
    assert v["index"]["KOSPI"]["value"] == 2550.0 and "KOSDAQ" not in v["index"]  # 오늘 수집된 지수만
    assert v["sectors"]["strongest"][0]["name"] == "반도체"


def test_basis_label_and_family_order():
    assert live.basis_label("intraday-story", "2024-12-31T11:02+09:00") == "11:02 기준 장중"
    assert live.basis_label("close-story", "2024-12-30T15:30:00+09:00") == "장 마감 잠정"
    assert live.basis_label("daily-story", "2024-12-30T15:30:00+09:00") == "확정"
    keys = [live.family_sort_key(t, a) for t, a in (
        ("daily-story", "2024-12-27T15:30:00+09:00"), ("intraday-story", "2024-12-30T10:00+09:00"),
        ("intraday-story", "2024-12-30T14:00+09:00"), ("close-story", "2024-12-30T15:30:00+09:00"),
        ("daily-story", "2024-12-30T15:30:00+09:00"))]
    assert keys == sorted(keys)  # 전날 확정 < 오늘 장중 10시 < 14시 < 장 마감 < 오늘 확정


# ── 작업 생성·검증·발행·화면 ─────────────────────────────────────
def test_intraday_story_flow_publish_and_replace(ldb, client):  # noqa: F811
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:
        job = enqueue_live_story(s, "intraday-story", created_by="test", slot="11:00", now=_at(11, 2))
        again = enqueue_live_story(s, "intraday-story", created_by="test", slot="11:00", now=_at(11, 2))
        assert again.id == job.id and job.dedupe_key == "intraday-story:2024-12-31T11:00"
        req = job.request_json
    assert req["data_as_of"] == "2024-12-31T11:02+09:00" and req["subject"]["basis_label"] == "11:02 기준 장중"
    assert "toss/minute_bars" in req["license_scope"] and req["limitations"]
    assert any("단정하지 마세요" in r for r in req["research_requests"])
    assert req["comparisons"]["earlier_today"] is None
    assert req["comparisons"]["last_confirmed_day"]["KOSPI"]["trade_date"] == D1.isoformat()

    out = _run_job(ldb, job.id)
    assert out["validation"]["passed"], out["validation"]
    with ldb() as s:
        st = s.get(AiStory, out["story_id"])
        assert st.status == "published" and st.published_by == "system:auto_publish"

    home = client.get("/api/public/home").json()
    assert home["daily_story"]["id"] == out["story_id"]
    assert home["daily_story"]["basis_label"] == "11:02 기준 장중" and home["daily_story"]["state"] == "intraday"
    assert all(x["story_type"] != "intraday-story" for x in home["stories"])
    assert all(x["story_type"] != "intraday-story" for x in client.get("/api/public/stories").json())

    # 13시 슬롯: 앞선 장중 이야기와 비교값이 들어간다
    ldb.clock["now"] = _at(13, 1)
    _save_snapshot(ldb, _at(13, 1), _rows(kospi_up=10))
    with ldb() as s:
        j2 = enqueue_live_story(s, "intraday-story", created_by="test", slot="13:00", now=_at(13, 1))
        assert j2.request_json["comparisons"]["earlier_today"]["markets"]["KOSPI"]["breadth"]["up"] == 20
        assert j2.request_json["metrics"]["markets"]["KOSPI"]["breadth"]["up"] == 10
    out2 = _run_job(ldb, j2.id)
    assert client.get("/api/public/home").json()["daily_story"]["id"] == out2["story_id"]
    first = client.get(f"/api/public/stories/{out['story_id']}").json()
    assert first["replaced_by"]["id"] == out2["story_id"] and first["replaced_by"]["basis_label"] == "13:01 기준 장중"

    # 다음 날 확정 이야기가 공개되면 같은 날짜의 장중 이야기를 대신한다
    with ldb() as s:
        s.add(AiStory(story_type="daily-story", title="확정", summary="확정 요약", story="본문", body={},
                      data_as_of="2024-12-31T15:30:00+09:00", status="published", validation_passed=True,
                      license_scope=["public_data/stock_price_info"], published_at=timeutil.now_utc()
                      - timedelta(days=1)))
        s.commit()
    home = client.get("/api/public/home").json()
    assert home["daily_story"]["basis_label"] == "확정" and home["daily_story"]["state"] == "confirmed"
    assert client.get(f"/api/public/stories/{out2['story_id']}").json()["replaced_by"]["basis_label"] == "확정"


def test_close_story_and_scheduler_job(ldb, monkeypatch):
    from app.jobs.handlers import run_ai_enqueue

    ldb.clock["now"] = _at(15, 35)
    _save_snapshot(ldb, _at(15, 35))
    with ldb() as s, pytest.raises(live.LiveStoryUnavailable, match="15:41"):
        enqueue_live_story(s, "close-story", created_by="test", now=_at(15, 35))
    ldb.clock["now"] = _at(15, 45)
    _save_snapshot(ldb, _at(15, 45))

    class Ctx:
        def __init__(self, session):
            self.session = session

    import app.ai.live as live_mod

    monkeypatch.setattr(live_mod, "now_kst", lambda: _at(15, 45))  # 스케줄러 경로의 시계
    with ldb() as s:
        out = run_ai_enqueue(Ctx(s), {"job_type": "close-story"})
        job = s.get(AiJob, out["ai_job_id"])
        assert job.dedupe_key == "close-story:2024-12-31" and job.data_as_of == "2024-12-31T15:30:00+09:00"
        assert job.request_json["subject"]["basis_label"] == "장 마감 잠정"


def test_guards_switch_stale_and_market_hours(ldb):
    _save_snapshot(ldb, _at(10, 50))
    with ldb() as s:
        # 스냅샷이 12분 지났으면 만들지 않는다
        with pytest.raises(live.LiveStoryUnavailable, match="분 전"):
            enqueue_live_story(s, "intraday-story", created_by="t", slot="11:00", now=_at(11, 2))
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:
        ai.update_ai_settings(s, {"intraday_stories": False})
        with pytest.raises(LookupError, match="꺼져"):
            enqueue_live_story(s, "intraday-story", created_by="t", slot="11:00", now=_at(11, 2))
        ai.update_ai_settings(s, {"intraday_stories": True})
        with pytest.raises(ValueError, match="true/false"):
            ai.update_ai_settings(s, {"intraday_auto_publish": "yes"})
        with pytest.raises(ValueError, match="HH:MM"):
            enqueue_live_story(s, "intraday-story", created_by="t", slot="25:00", now=_at(11, 2))
    ldb.clock["now"] = _at(16, 0)
    _save_snapshot(ldb, _at(16, 0))
    with ldb() as s, pytest.raises(live.LiveStoryUnavailable, match="정규장"):
        enqueue_live_story(s, "intraday-story", created_by="t", slot="16:00", now=_at(16, 0))


def test_intraday_auto_publish_off_keeps_draft_and_stale_job_expires(ldb):
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:
        ai.update_ai_settings(s, {"intraday_auto_publish": False})
        job = enqueue_live_story(s, "intraday-story", created_by="t", slot="11:00", now=_at(11, 2))
    out = _run_job(ldb, job.id)
    with ldb() as s:
        assert s.get(AiStory, out["story_id"]).status == "draft"
        old = enqueue_live_story(s, "intraday-story", created_by="t", slot="10:00", now=_at(11, 2))
        s.execute(update(AiJob).where(AiJob.id == old.id).values(created_at=timeutil.now_utc() - timedelta(hours=2)))
        s.commit()
        leased, why = ai.lease_next(s, "w1")
        assert leased is None and why == "no_job"
        expired = s.scalar(select(AiJob).where(AiJob.id == old.id))
        assert expired.status == "failed" and "만료" in expired.error
