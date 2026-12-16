"""홈 「오늘의 인기 테마」 장중 현재가 버전, 「환율과 금리」 최신 수집값 테스트.

시세·스냅샷·지표 값은 테스트용으로 만든 가짜 데이터이며 실제 데이터가 아니다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core import timeutil
from app.core.timeutil import KST
from app.db.models import EconomicIndicatorCatalog, EconomicIndicatorValue, Stock, Theme, ThemeScore
from app.services import live_market as live_mkt
from app.services import theme_scores as ts
from tests.test_v02 import D1, _set_license, client, mdb  # noqa: F401
from tests.test_v04_public import _client
from tests.test_v04_scores import tdb  # noqa: F401
from tests.test_v17_live_story import ALL_DS, D2, _at, _save_snapshot, ldb  # noqa: F401
from tests.theme_fixtures import LAST, bdays

pytestmark = [pytest.mark.mock, pytest.mark.db]
CALM = ("600010", "600011", "600012", "600013")
NEXT = bdays(LAST + timedelta(days=1), 1)[0]  # 테마 확정일(LAST) 다음 거래일


@pytest.fixture(autouse=True)
def _fresh_cache():
    live_mkt.clear_cache()
    yield
    live_mkt.clear_cache()


def _theme_rows(sf) -> list[list]:
    """오늘 「가짜평온」 종목만 +25%, 나머지는 보합. 행: [코드, 등락률, 현재가, 거래량, 전 거래일 종가]."""
    with sf() as s:
        codes = list(s.scalars(select(Stock.short_code)))
    return [[c, 25.0 if c in CALM else 0.0, 10000.0, 600_000 if c in CALM else 200_000, 8000.0] for c in codes]


@pytest.fixture
def themed(tdb, monkeypatch):  # noqa: F811
    _set_license(tdb, "public_web", "allowed", ALL_DS)
    with tdb() as s:
        ts.compute_theme_scores(s, LAST)
        s.execute(Stock.__table__.update().values(listed_shares=1_000_000))
        s.commit()
    now = datetime(NEXT.year, NEXT.month, NEXT.day, 11, 2, tzinfo=KST)
    clock = {"now": now}
    monkeypatch.setattr(timeutil, "now_kst", lambda: clock["now"])
    tdb.clock = clock
    return tdb


def test_live_themes_reranks_without_writing(themed, tmp_path):
    with themed() as s:
        before = s.scalar(select(func.count()).select_from(ThemeScore))
        calm_id = s.scalar(select(Theme.id).where(Theme.slug == "fake-calm"))
        calm_rank = s.scalar(select(ThemeScore.rank).where(ThemeScore.theme_id == calm_id))
    assert calm_rank and calm_rank > 1
    _save_snapshot(themed, themed.clock["now"], _theme_rows(themed))
    c = _client(themed, tmp_path)
    r = c.get("/api/public/live/themes").json()
    assert r["available"] is True and r["live"]["label"] == "11:02 기준 장중"
    assert r["trade_date"] == NEXT.isoformat() and r["confirmed_date"] == LAST.isoformat()
    calm = next(x for x in r["hot"] if x["slug"] == "fake-calm")
    assert calm["confirmed_rank"] == calm_rank and calm["rank"] < calm_rank
    assert [x["rank"] for x in r["hot"]] == sorted(x["rank"] for x in r["hot"])
    with themed() as s:
        assert s.scalar(select(func.count()).select_from(ThemeScore)) == before


def test_live_themes_falls_back(themed, tmp_path):
    c = _client(themed, tmp_path)
    assert c.get("/api/public/live/themes").json()["available"] is False  # 스냅샷 없음
    _save_snapshot(themed, themed.clock["now"], _theme_rows(themed))
    _set_license(themed, "public_web", "denied", ("toss/minute_bars",))
    assert c.get("/api/public/live/themes").json()["available"] is False  # 분봉 공개 권한 없음


def _usd(sf, values: dict[str, str]) -> None:
    with sf() as s:
        cat = s.scalar(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.key == "usd_krw"))
        if cat is None:
            cat = EconomicIndicatorCatalog(key="usd_krw", name="원/미국달러(매매기준율)", category="fx",
                                           stat_code="X", item_code1="Y", cycle="D", unit="원", verified=True)
            s.add(cat)
            s.flush()
        cat.verified = True
        for period, v in values.items():
            s.add(EconomicIndicatorValue(catalog_id=cat.id, period=period, value=Decimal(v)))
        s.commit()


def test_home_macro_uses_latest_collected(client, ldb):  # noqa: F811
    # 확정 시장 분석일은 D1 이지만, 오늘(D2) 매매기준율이 이미 수집돼 있으면 그 값을 보여 준다
    _usd(ldb, {D1.strftime("%Y%m%d"): "1320.5", D2.strftime("%Y%m%d"): "1331.5",
               (D2 + timedelta(days=1)).strftime("%Y%m%d"): "1400"})  # 미래 값은 쓰지 않음
    h = client.get("/api/public/home").json()
    usd = h["macro"]["items"]["usd_krw"]
    assert usd["period"] == D2.strftime("%Y%m%d") and usd["value"] == 1331.5 and usd["change"] == 11.0
    assert h["trade_date"] == D1.isoformat()


# ── 장 마감 뒤·다음 날 아침에도 당일 잠정값 유지 ───────────────────
def _snap_result(day, hour, minute, rows):  # noqa: ANN001, ANN202
    at = datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST)
    payload = {"available": True, "trade_date": day.isoformat(), "as_of": at.isoformat(timespec="minutes"),
               "universe_count": len(rows), "stocks": len(rows), "ranked": len(rows), "note": "테스트",
               "top_gainers": [], "top_losers": [], "top_volume": [], "breadth": {"up": 0, "down": 0, "flat": 0},
               "rows": rows, "sector_stats": []}
    return at, {"payload": payload, "state": {}, "trade_date": day.isoformat(), "as_of_ts": at.timestamp(),
                "elapsed_ms": 1}


def test_previous_day_close_kept_until_confirmed(client, ldb, monkeypatch):  # noqa: F811
    from app.db.models import IntradaySnapshot
    from app.services import intraday as intraday_svc
    from app.services import intraday_snapshot as snap
    from tests.test_v17_live_story import _rows

    d3 = D2 + timedelta(days=1)
    at, res = _snap_result(D2, 15, 50, _rows())
    with ldb() as s:
        snap.save_snapshot(s, res, at)
    # 다음 날 08:01 NXT 프리마켓 스냅샷이 들어오면 전날 마지막 스냅샷은 id=2 로 옮겨진다
    at2, res2 = _snap_result(d3, 8, 1, _rows(kospi_up=5))
    with ldb() as s:
        snap.save_snapshot(s, res2, at2)
        prev = s.get(IntradaySnapshot, snap.PREV_ID)
        assert prev.trade_date == D2 and prev.payload["as_of"].startswith(f"{D2.isoformat()}T15:50")
        assert s.get(IntradaySnapshot, 1).trade_date == d3
    ldb.clock["now"] = datetime(d3.year, d3.month, d3.day, 8, 30, tzinfo=KST)
    monkeypatch.setattr(intraday_svc, "now_utc", lambda: ldb.clock["now"])
    h = client.get("/api/public/home").json()
    # 확정은 아직 D1 → 전날(D2) 마감 잠정을 계속 보여 준다(D1 확정으로 되돌아가지 않음)
    assert h["market_live"]["trade_date"] == D2.isoformat() and h["market_live"]["label"] == "장 마감 잠정"
    assert h["markets"]["KOSPI"]["metrics"]["breadth"]["up"] == 20
    summ = client.get("/api/public/intraday/summary").json()
    assert summ["trade_date"] == D2.isoformat() and summ["previous_day"] is True
    # 09:00 이 지나면 오늘(d3) 장중 값으로 넘어간다
    at3, res3 = _snap_result(d3, 9, 10, _rows(kospi_up=5))
    with ldb() as s:
        snap.save_snapshot(s, res3, at3)
    ldb.clock["now"] = at3 + timedelta(minutes=1)
    h = client.get("/api/public/home").json()
    assert h["market_live"]["trade_date"] == d3.isoformat() and h["market_live"]["label"] == "09:10 기준 장중"
    with ldb() as s:  # 같은 거래일 안에서는 id=2 를 건드리지 않는다
        assert s.get(IntradaySnapshot, snap.PREV_ID).trade_date == D2
