"""v0.5 ② 테스트: 숨은 상승주 지표·유형 조건·사유·신규 발견·사용자 검색·권한 숨김. 시세는 **가짜**(Mock)."""

from __future__ import annotations

import random
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import HiddenScan, HiddenStockScore, Stock, StockPriceDaily
from app.services import hidden as hs
from tests.conftest import make_settings, session_cookie
from tests.theme_fixtures import bdays

pytestmark = [pytest.mark.db, pytest.mark.mock]

HDAYS = bdays(__import__("datetime").date(2025, 10, 1), 270)
HLAST = HDAYS[-1]


def _pattern(kind: str, k: int, n: int, rng: random.Random) -> tuple[float, int]:
    last20 = k >= n - 20
    if kind in ("steady", "admin"):
        return 0.35 + rng.gauss(0, 0.5), 2_000_000_000
    if kind == "quiet":  # 저관심: 같은 추세, 거래대금 작음
        return 0.3 + rng.gauss(0, 0.4), 200_000_000
    if kind == "breakout":
        if k >= n - 15:
            return 1.2 + rng.gauss(0, 0.2), 6_000_000_000
        return rng.gauss(0, 0.4), 2_000_000_000 if not last20 else 6_000_000_000
    if kind == "surge":
        return (12.0 if k % 12 == 0 and k > n - 60 else rng.gauss(-0.3, 1.0)), 3_000_000_000
    return rng.gauss(0, 1.5), 1_000_000_000


KINDS = {"800001": "steady", "800002": "quiet", "800003": "breakout", "800004": "surge", "800005": "admin"}


def seed_hidden(sf, days=HDAYS) -> dict[str, int]:
    rng = random.Random(11)
    ids = {}
    with sf() as s:
        codes = list(KINDS) + [f"8001{i:02d}" for i in range(20)]
        for code in codes:
            kind = KINDS.get(code, "noise")
            st = Stock(isin=f"KRH{code}000", short_code=code, name=f"가짜숨은{code}", market="KOSPI",
                       security_type="stock", status="listed", is_administrative=kind == "admin")
            s.add(st)
            s.flush()
            ids[code] = st.id
            close = 10_000.0
            for k, d in enumerate(days):
                r, tv = _pattern(kind, k, len(days), rng)
                r = round(r, 2)
                close *= 1 + r / 100
                s.add(StockPriceDaily(stock_id=st.id, trade_date=d, provider_code="public_data", adjusted=False,
                                      close=Decimal(str(round(close, 2))), change_rate=Decimal(str(r)),
                                      trading_value=tv, market_cap=int(close * 1_000_000)))
        s.commit()
    return ids


@pytest.fixture
def hdb(sf):
    seed_hidden(sf)
    return sf


def test_conditions_and_reasons():
    cond = hs.validate_conditions({"ret_60": {"min": 10}, "leader_rank_20": {"min": 51, "allow_null": True},
                                   "fin_improving": {"eq": True}})
    assert hs.check({"ret_60": 12.0, "fin_improving": True}, cond) is not None
    assert hs.check({"ret_60": 9.0, "fin_improving": True}, cond) is None
    assert hs.check({"ret_60": 12.0, "fin_improving": True, "leader_rank_20": 10}, cond) is None
    assert hs.check({"ret_60": 12.0}, cond) is None  # 지표 없음 = 불충족
    r = hs.check({"ret_60": 12.0, "fin_improving": True, "avg_tv_20": 3e9}, {"ret_60": {"min": 10}})
    assert hs.reason_text(r[0]) == "60일 수익률 12% (기준 10% 이상)"
    assert "억원" in hs.reason_text({"metric": "avg_tv_20", "value": 3e9, "cond": {"min": 1e9}})
    assert hs.reason_text({"metric": "up_ratio_60", "value": 0.65, "cond": {"min": 0.6}}).startswith("60일 상승일 비율 65%")
    for bad in ({"nope": {"min": 1}}, {"ret_60": {"min": "x"}}, {"ret_60": {}}, {"ret_60": {"between": 1}}):
        with pytest.raises(ValueError):
            hs.validate_conditions(bad)
    with pytest.raises(ValueError):
        hs.validate_params({"types": {"unknown": {}}})
    with pytest.raises(ValueError):
        hs.validate_params({"weights": {"news": 10}})


def test_stock_metrics_basic():
    m = hs.stock_metrics([1.0] * 250, [1e9] * 250, 0.8)
    assert m["ret_20"] == pytest.approx((1.01 ** 20 - 1) * 100, abs=0.01)
    assert m["up_ratio_60"] == 1 and m["mdd_60"] == 0 and m["trend_r2_60"] == pytest.approx(1, abs=1e-6)
    assert m["ma_aligned"] is True and m["high_pct_240"] == 100 and m["surge_60"] == 0
    short = hs.stock_metrics([1.0] * 30, [1e9] * 30, 0.8)
    assert short["ret_60"] is None and "mdd_60" not in short and "high_pct_240" not in short
    gaps = hs.stock_metrics([None] * 30 + [1.0] * 30, [1e9] * 60, 0.8)
    assert gaps["ret_60"] is None and gaps["ret_20"] is not None  # 기간 내 시세 80% 미만 → 계산 안 함


def test_scan_types_and_new(hdb):
    with hdb() as s:
        prev_day = HDAYS[-2]
        hs.run_scan(s, prev_day, trigger_ai=False)
        out = hs.run_scan(s, HLAST, trigger_ai=False)
        assert out["excluded"]["administrative"] == 1 and out["universe"] == 24
        rows = {st.short_code: r for r, st in s.execute(select(HiddenStockScore, Stock)
                                                        .join(Stock, Stock.id == HiddenStockScore.stock_id)
                                                        .where(HiddenStockScore.trade_date == HLAST))}
        assert "800005" not in rows
        assert "steady" in rows["800001"].types and "near_high" in rows["800001"].types
        assert "steady" not in rows["800002"].types and "low_attention" in rows["800002"].types
        assert "breakout" in rows["800003"].types
        assert not {"steady", "low_attention"} & set(rows["800004"].types)  # 급등 잦은 종목 제외
        assert any("60일 수익률" in x for x in rows["800001"].reasons["steady"])
        assert rows["800001"].metrics["excess_60"] is not None and rows["800001"].score is not None
        assert rows["800001"].coverage_pct == pytest.approx(85.0)  # 수급(10)·뉴스(5) 미확보
        assert "earnings" not in rows["800001"].types and "fin_improving" not in rows["800001"].metrics
        # 직전 탐색에서도 같은 유형이면 신규 아님
        assert "steady" not in rows["800001"].new_types
        scan = s.get(HiddenScan, HLAST)
        assert scan.datasets == ["public_data/stock_price_info"] and scan.meta["prev_date"] == prev_day.isoformat()
        assert s.get(HiddenScan, prev_day).meta["prev_date"] is None


def test_new_discovery_and_ai_blocked(hdb):
    with hdb() as s:
        strict = {**hs.DEFAULT_PARAMS["types"], "steady": {"ret_60": {"min": 999}}}
        hs.create_version(s, {"types": strict}, note="t", by="t", activate=True)
        hs.run_scan(s, HDAYS[-2], trigger_ai=False)
        hs.create_version(s, {"types": hs.DEFAULT_PARAMS["types"]}, note="t", by="t", activate=True)
        out = hs.run_scan(s, HLAST)
        assert out["new"]["steady"] >= 1
        assert out["ai"]["created"] is False  # 권한 미확인 → AI 작업 없음
        row = s.scalar(select(HiddenStockScore).join(Stock, Stock.id == HiddenStockScore.stock_id)
                       .where(HiddenStockScore.trade_date == HLAST, Stock.short_code == "800001"))
        assert "steady" in row.new_types


def test_results_search_and_hide(hdb):
    with hdb() as s:
        hs.run_scan(s, HLAST, trigger_ai=False)
        r = hs.results(s, HLAST, type_="steady")
        assert r["items"][0]["code"] == "800001" and r["counts"]["steady"] >= 1
        r = hs.results(s, HLAST, conditions={"ret_60": {"min": 5}, "mdd_60": {"max": 15}}, sort="ret_60")
        vals = [i["metrics"]["ret_60"] for i in r["items"]]
        assert vals == sorted(vals, reverse=True) and all(v >= 5 for v in vals) and r["items"][0]["matched"]
        r = hs.results(s, HLAST, sort="mdd_60")
        mdds = [i["metrics"].get("mdd_60") for i in r["items"] if i["metrics"].get("mdd_60") is not None]
        assert mdds == sorted(mdds)  # 낮을수록 위
        r = hs.results(s, HLAST, hide_metrics={"flow_20_pct"}, hide_types={"flows"})
        assert all("flow_20_pct" not in i["metrics"] for i in r["items"]) and "flows" not in r["counts"]
        with pytest.raises(PermissionError):
            hs.results(s, HLAST, conditions={"flow_20_pct": {"min": 0}}, hide_metrics={"flow_20_pct"})
        with pytest.raises(ValueError):
            hs.results(s, HLAST, type_="flows", hide_types={"flows"})
        with pytest.raises(ValueError):
            hs.results(s, HLAST, sort="nope")
        assert hs.stock_history(s, r["items"][0] and s.scalar(select(Stock.id).where(Stock.short_code == "800001")))


def test_job_and_admin(hdb, tmp_path):
    settings = make_settings(tmp_path)
    from app.jobs.handlers import REGISTRY, JobContext

    with hdb() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=hdb)
        out = REGISTRY["analysis.hidden"].run(ctx, {"start": HDAYS[-3].isoformat(), "end": HLAST.isoformat()})
        assert out["days"] == 3
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: hdb
    c = TestClient(app)
    assert c.get("/api/admin/hidden").status_code == 401
    h = session_cookie(settings)
    r = c.get("/api/admin/hidden?type=steady", headers=h).json()
    assert r["results"]["items"][0]["code"] == "800001" and r["versions"][0]["version"] == "hs-1"
    assert c.get("/api/admin/hidden?type=bad", headers=h).status_code == 400
    assert c.post("/api/admin/hidden/compute", headers=h, json={}).json()["universe"] == 24
    assert c.post("/api/admin/hidden/versions", headers=h, json={"params": {"types": {"x": {}}}}).status_code == 400
    ok = c.post("/api/admin/hidden/versions", headers=h, json={"params": {"min_window_ratio": 0.9}, "note": "t"})
    assert ok.json()["version"] == "hs-2"
