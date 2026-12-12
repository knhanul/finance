"""v0.5 ③ 테스트: 백테스트(발견 당시 목록, 이후 성과, 시세 끊김 포함, pending, 실패 사례 저장). 가짜 시세(Mock)."""

from __future__ import annotations

import math

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import BacktestResult, Stock, StockPriceDaily
from app.services import backtest as bt
from app.services import hidden as hs
from app.services import theme_scores as ts
from tests.conftest import make_settings, session_cookie
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)
from tests.test_v05_hidden import HDAYS, HLAST, seed_hidden
from tests.theme_fixtures import DAYS, LAST

pytestmark = [pytest.mark.db, pytest.mark.mock]


@pytest.fixture
def scanned(sf):
    seed_hidden(sf)
    with sf() as s:
        for d in HDAYS[-14:-9]:
            hs.run_scan(s, d, trigger_ai=False)
    return sf


def _rate_sum(s, code: str, days) -> float:
    sid = s.scalar(select(Stock.id).where(Stock.short_code == code))
    rates = dict(s.execute(select(StockPriceDaily.trade_date, StockPriceDaily.change_rate)
                           .where(StockPriceDaily.stock_id == sid)).all())
    return (math.prod(1 + float(rates[d]) / 100 for d in days) - 1) * 100


def test_validate():
    with pytest.raises(ValueError):
        bt.validate("nope", {})
    with pytest.raises(ValueError):
        bt.validate("hidden", {"start": HLAST, "end": HDAYS[0]})
    with pytest.raises(ValueError):
        bt.validate("hidden", {"start": HDAYS[0], "end": HLAST, "type": "bad"})
    with pytest.raises(ValueError):
        bt.validate("leaders", {"start": HDAYS[0], "end": HLAST, "top_n": 0})
    assert bt.validate("themes", {"start": HDAYS[0], "end": HLAST})["top_n"] == 5


def test_hidden_backtest(scanned):
    with scanned() as s:
        r = bt.run_backtest(s, "hidden", {"start": HDAYS[-14], "end": HDAYS[-10], "type": "steady",
                                          "horizons": [5, 20]}, by="t")
        sm = r.summary
        assert sm["signals"] >= 5 and sm["signal_dates"] == 5
        assert sm["backfilled_dates"] == 5 and any("일괄 계산" in n for n in r.notes)  # 테스트 탐색은 나중에 계산됨
        assert sm["horizons"]["5"]["n"] == sm["evaluated"] and sm["horizons"]["5"]["pending"] == 0
        assert sm["horizons"]["20"]["n"] == 0 and sm["horizons"]["20"]["pending"] == sm["evaluated"]  # 아직 안 지남
        assert r.versions == ["hs-1"] and r.datasets == ["public_data/stock_price_info"]
        it = next(i for i in r.items if i["code"] == "800001" and i["date"] == HDAYS[-14].isoformat())
        expect = _rate_sum(s, "800001", HDAYS[-13:-8])
        assert it["h"]["5"]["ret"] == pytest.approx(expect, abs=0.02) and it["h"]["5"]["excess"] is not None
        assert "first_half" in sm["horizons"]["5"] and any("생존자" in n for n in r.notes)


def test_delisted_stock_kept(scanned):
    with scanned() as s:
        sid = s.scalar(select(Stock.id).where(Stock.short_code == "800001"))
        s.execute(delete(StockPriceDaily).where(StockPriceDaily.stock_id == sid,
                                                StockPriceDaily.trade_date > HDAYS[-12]))
        s.commit()
        r = bt.run_backtest(s, "hidden", {"start": HDAYS[-14], "end": HDAYS[-14], "type": "steady",
                                          "horizons": [5]})
        it = next(i for i in r.items if i["code"] == "800001")
        assert it["h"]["5"]["ended_early"] is True and it["h"]["5"]["days"] == 2
        assert it["h"]["5"]["ret"] == pytest.approx(_rate_sum(s, "800001", HDAYS[-13:-11]), abs=0.02)
        assert r.summary["horizons"]["5"]["ended_early"] >= 1
        d = bt.detail(s, r.id, horizon=5, order="worst")
        assert d["items"] and d["series"][0]["date"] == HDAYS[-14].isoformat()
        assert bt.detail(s, 9999) is None


def test_theme_backtest_uses_stored_members(tdb):  # noqa: F811
    with tdb() as s:
        for d in DAYS[25:40]:
            ts.compute_theme_scores(s, d)
        r = bt.run_backtest(s, "themes", {"start": DAYS[25], "end": DAYS[39], "top_n": 1, "horizons": [5]})
        assert r.summary["signals"] > 0 and r.summary["horizons"]["5"]["n"] > 0
        assert all("위" in i["label"] for i in r.items)
        assert r.summary["horizons"]["5"]["pending"] == 0
        r2 = bt.run_backtest(s, "themes", {"start": LAST, "end": LAST, "top_n": 1, "horizons": [5]})
        assert r2.summary["horizons"]["5"]["n"] == 0  # 계산 결과 없는 날


def test_latest_summaries_job_and_admin(scanned, tmp_path):
    settings = make_settings(tmp_path)
    from app.jobs.handlers import REGISTRY, JobContext

    with scanned() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=scanned)
        out = REGISTRY["analysis.backtest"].run(ctx, {"kind": "hidden", "type": "steady",
                                                      "start": HDAYS[-14].isoformat(), "end": HDAYS[-10].isoformat()})
        assert out["evaluated"] > 0
        summ = bt.latest_hidden_summaries(s)
        assert summ["steady"]["horizons"]["5"]["n"] > 0
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: scanned
    c = TestClient(app)
    assert c.get("/api/admin/backtests").status_code == 401
    h = session_cookie(settings)
    body = {"kind": "hidden", "type": "low_attention", "start": HDAYS[-14].isoformat(), "end": HDAYS[-10].isoformat(),
            "horizons": [5]}
    r = c.post("/api/admin/backtests", headers=h, json=body).json()
    assert r["kind_label"] == "숨은 상승주" and r["summary"]["horizons"]["5"]["n"] > 0
    assert c.post("/api/admin/backtests", headers=h, json={**body, "kind": "x"}).status_code == 400
    lst = c.get("/api/admin/backtests", headers=h).json()
    assert len(lst["items"]) == 2 and lst["hidden_types"]["steady"]
    d = c.get(f"/api/admin/backtests/{r['id']}?order=best", headers=h).json()
    assert d["horizon"] == 5 and d["items"]
    assert c.get("/api/admin/backtests/9999", headers=h).status_code == 404
    with scanned() as s:
        assert s.scalar(select(BacktestResult.created_by).where(BacktestResult.id == r["id"])).startswith("nuni:")
