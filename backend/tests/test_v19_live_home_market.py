"""홈 「시장 기상도」·「현재 시장 주도주」 장중 현재가 버전 테스트.

시세·스냅샷은 테스트용으로 만든 가짜 데이터이며 실제 시장 데이터가 아니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.timeutil import KST
from app.db.models import LeaderScore, MarketIndexDaily
from app.services import leaders
from app.services import live_market as live_mkt
from tests.test_v02 import D1, _set_license, client, mdb  # noqa: F401
from tests.test_v17_live_story import ALL_DS, D2, _at, _save_snapshot, ldb  # noqa: F401

pytestmark = [pytest.mark.mock, pytest.mark.db]


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    # 1일 기준은 지속성·수급·업종 점수가 없어 확보율이 50% → 테스트에서는 순위 하한을 낮춘다
    params = {**leaders.DEFAULT_PARAMS, "min_coverage_pct": 40}
    monkeypatch.setattr(live_mkt, "_params", lambda db: params)
    live_mkt.clear_cache()
    yield
    live_mkt.clear_cache()


def _home(client):  # noqa: F811
    return client.get("/api/public/home").json()


def test_home_market_live_during_session(client, ldb):  # noqa: F811
    _save_snapshot(ldb, _at(11, 2))
    with ldb() as s:  # 스냅샷 시각과 5분 차이로 수집된 KIS 코스피 지수 → 표시
        s.add(MarketIndexDaily(index_code="0001", trade_date=D2, provider_code="kis", name="코스피",
                               close=Decimal("2550"), change=Decimal("25"), change_rate=Decimal("0.99"),
                               collected_at=_at(10, 57)))
        s.add(MarketIndexDaily(index_code="1001", trade_date=D2, provider_code="kis", name="코스닥",
                               close=Decimal("710"), change=Decimal("3"), change_rate=Decimal("0.42"),
                               collected_at=_at(9, 55)))  # 1시간 넘게 지난 값 → 숨김
        s.commit()
    h = _home(client)
    assert h["market_live"]["label"] == "11:02 기준 장중" and h["market_live"]["state"] == "intraday"
    assert h["market_live"]["confirmed_date"] == D1.isoformat()
    k, q = h["markets"]["KOSPI"], h["markets"]["KOSDAQ"]
    assert k["live"]["label"] == "11:02 기준 장중"
    assert k["metrics"]["trade_date"] == D2.isoformat()
    assert k["metrics"]["breadth"]["up"] == 20 and k["metrics"]["breadth"]["down"] == 10
    assert k["metrics"]["trading_value"]["total_display"] == "600억원"
    assert k["metrics"]["trading_value"]["estimated"] is True
    assert k["metrics"]["trading_value"]["vs_avg_20d_ratio"] is None  # 장중에는 하루 배율을 내지 않음
    assert k["metrics"]["index"]["close"] == 2550.0
    assert q["metrics"]["index"] is None  # 오래된 지수는 빼고 시가총액 가중 등락률(추정)로 대신
    assert q["metrics"]["breadth"]["cap_weighted_change"] == 1.5
    assert {"code": "broad_rally", "label": "상승 종목 70% 이상(넓은 상승)"} in q["states"]
    assert h["trade_date"] == D1.isoformat()  # 확정 분석일은 그대로 알려 준다


def test_home_keeps_stale_snapshot_and_skips_preopen(client, ldb):  # noqa: F811
    _save_snapshot(ldb, _at(11, 2))
    ldb.clock["now"] = _at(11, 30)  # 28분 전 스냅샷 → 확정으로 돌아가지 않고 지연 표시와 함께 그대로
    h = _home(client)
    assert h["market_live"]["label"] == "11:02 기준 장중 · 갱신 지연"
    assert h["markets"]["KOSPI"]["metrics"]["trade_date"] == D2.isoformat()
    ldb.clock["now"] = _at(8, 50)
    _save_snapshot(ldb, _at(8, 49))  # 장 시작 전(NXT 프리마켓)이고 직전 거래일 스냅샷도 없음 → 확정 데이터
    h = _home(client)
    assert h["market_live"] is None and "live" not in h["markets"]["KOSPI"]


def test_home_close_basis_after_market(client, ldb):  # noqa: F811
    _save_snapshot(ldb, _at(15, 45))
    ldb.clock["now"] = _at(19, 0)
    h = _home(client)
    assert h["market_live"]["label"] == "장 마감 잠정" and h["market_live"]["state"] == "close"
    # 마감 직전 스냅샷에서 집계가 끊겼어도 확정(전날)으로 돌아가지 않고 마지막 집계를 보여 준다
    _save_snapshot(ldb, _at(15, 20))
    assert _home(client)["market_live"]["label"] == "15:20 마지막 집계"
    _save_snapshot(ldb, _at(15, 32))
    ldb.clock["now"] = _at(15, 35)
    assert _home(client)["market_live"]["label"] == "장 마감 집계 중"
    # 다음 날 아침(장 시작 전)에도 전날 마감 스냅샷을 쓴다(확정 시세는 오후에 들어옴)
    _save_snapshot(ldb, _at(15, 45))
    ldb.clock["now"] = _at(15, 45) + timedelta(hours=17)
    assert _home(client)["market_live"]["label"] == "장 마감 잠정"


def test_home_live_needs_minute_bars_permission(client, ldb):  # noqa: F811
    _save_snapshot(ldb, _at(11, 2))
    _set_license(ldb, "public_web", "denied", ("toss/minute_bars",))
    h = _home(client)
    assert h["market_live"] is None and h["markets"]["KOSPI"]["metrics"]["trade_date"] == D1.isoformat()


def _confirmed_leaders(sf) -> int:
    with sf() as s:
        leaders.compute_leaders(s, D1, periods=[1], trigger_ai=False)
        s.commit()
        return s.scalar(select(func.count()).select_from(LeaderScore))


def test_live_leaders_ranks_today_without_writing(client, ldb):  # noqa: F811
    before = _confirmed_leaders(ldb)
    _save_snapshot(ldb, _at(11, 2))
    r = client.get("/api/public/live/leaders?period=1").json()
    assert r["available"] is True and r["live"]["label"] == "11:02 기준 장중"
    assert r["trade_date"] == D2.isoformat() and r["confirmed_date"] == D1.isoformat() and r["gap_dates"] == []
    ranks = [x["rank_all"] for x in r["items"]]
    assert ranks == sorted(ranks) and ranks[0] == 1
    top = r["items"][0]
    # 오늘 +2% 오른 코스피 종목이 1위(확정 D1 에는 +3% 대형주만 높았음)
    assert top["market"] == "KOSPI" and top["stock_return_pct"] == 2.0 and top["relative_pp"] > 0
    assert all("confirmed_rank" in x for x in r["items"])
    assert r["benchmarks"]["KOSPI"]["source"] == "index_est"
    with ldb() as s:  # 저장하지 않는다
        assert s.scalar(select(func.count()).select_from(LeaderScore)) == before


def test_live_leaders_fills_one_missing_day(client, ldb):  # noqa: F811
    _confirmed_leaders(ldb)
    d3 = D2 + timedelta(days=1)  # D2 확정 시세가 아직 없음
    now = datetime(d3.year, d3.month, d3.day, 10, 30, tzinfo=KST)
    ldb.clock["now"] = now
    _save_snapshot(ldb, now)
    r = client.get("/api/public/live/leaders?period=1").json()
    assert r["available"] is True and r["gap_dates"] == [D2.isoformat()]
    assert any("전 거래일" in n for n in r["notes"])
    # 이틀 이상 비면 이어 붙이지 않음 → 확정 순위
    d5 = D2 + timedelta(days=3)
    now = datetime(d5.year, d5.month, d5.day, 10, 30, tzinfo=KST)
    ldb.clock["now"] = now
    _save_snapshot(ldb, now)
    live_mkt.clear_cache()
    assert client.get("/api/public/live/leaders?period=1").json()["available"] is False


def test_live_leaders_unavailable_without_snapshot(client, ldb):  # noqa: F811
    _confirmed_leaders(ldb)
    assert client.get("/api/public/live/leaders?period=1").json()["available"] is False
