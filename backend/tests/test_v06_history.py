"""v0.6 ③ 테스트: 주도주·테마 변화 역사(저장된 순위만), 장기 분석(연·월 수익률·MDD), 경제지표 월간 상관(인과 아님),
공개 API 권한. 시세·지표는 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.db.models import EconomicIndicatorCatalog, EconomicIndicatorValue
from app.services import archive, leaders
from app.services import history as hist
from app.services import theme_scores as ts
from tests.test_v04_public import _client, _lic
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)
from tests.test_v05_hidden import HDAYS, seed_hidden
from tests.theme_fixtures import DAYS

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"
MACRO = "ecos/statistics"


@pytest.fixture
def hdb(sf):
    seed_hidden(sf)
    with sf() as s:
        archive.compute_snapshots(s)
    return sf


def test_leader_history(hdb):
    picks = [HDAYS[i] for i in (130, 150, 175, 200, 220, 245, 269)]
    with hdb() as s:
        for d in picks:
            leaders.compute_leaders(s, d, periods=[20])
        h = hist.leader_history(s, period=20, top=5)
        assert h["available"] and h["bucket"] == "month"
        months = [e["bucket"] for e in h["eras"]]
        assert months == sorted(months) and len(months) == len(set(months))
        assert all(len(e["top"]) == 5 and [x["rank"] for x in e["top"]] == [1, 2, 3, 4, 5] for e in h["eras"])
        # 같은 달 여러 계산이면 그 달 마지막 날
        assert h["eras"][-1]["trade_date"] == HDAYS[269].isoformat()
        top = h["reigns"][0]
        assert top["buckets"] == max(r["buckets"] for r in h["reigns"]) and top["best_rank"] >= 1
        assert sum(x["total"] for x in h["sectors"]) == 5 * len(h["eras"])
        assert h["datasets"] and PRICES in h["datasets"]
        w = hist.leader_history(s, period=20, bucket="week")
        assert len(w["eras"]) == len(picks)
        with pytest.raises(ValueError):
            hist.leader_history(s, period=20, bucket="year")
        assert hist.leader_history(s, period=60)["available"] is False


def test_theme_history(tdb):  # noqa: F811
    with tdb() as s:
        for d in DAYS[25:45]:
            ts.compute_theme_scores(s, d)
        h = hist.theme_history(s, bucket="week", top=3)
        assert h["available"] and len(h["eras"]) >= 3
        assert all(len(e["top"]) <= 3 for e in h["eras"]) and h["eras"][-1]["top"][0]["rank"] == 1
        assert h["reigns"][0]["slug"] and h["datasets"]
        assert isinstance(h["lifecycle_changes"], list)


def test_long_term_and_macro(hdb):
    with hdb() as s:
        lt = hist.market_long_term(s, "KOSPI")
        assert lt["available"] and [y["year"] for y in lt["yearly"]] == [2025, 2026]
        y25 = lt["yearly"][0]
        assert y25["partial"] is True and y25["mdd"] <= 0 and y25["days"] == sum(1 for d in HDAYS if d.year == 2025)
        assert sum(m["days"] for m in lt["monthly"]) == len(HDAYS)
        assert hist.market_long_term(s, "KOSDAQ")["available"] is False
        with pytest.raises(ValueError):
            hist.market_long_term(s, "NYSE")
        # 가짜 지표: 월간 변화가 시장 월수익률과 같이 움직이도록
        mret = {m["month"]: m["ret_cw"] for m in lt["monthly"] if m["days"] >= 15}
        cat = EconomicIndicatorCatalog(key="fake_rate", name="가짜 금리", category="rate", stat_code="X",
                                       item_code1="Y", cycle="M", unit="%", verified=True)
        s.add(cat)
        s.flush()
        lv = 3.0
        s.add(EconomicIndicatorValue(catalog_id=cat.id, period="202509", value=Decimal("3.0")))
        for m in sorted(mret):
            lv += mret[m] * 0.1
            s.add(EconomicIndicatorValue(catalog_id=cat.id, period=m.replace("-", ""), value=Decimal(str(round(lv, 6)))))
        s.commit()
        rel = hist.macro_relations(s, "KOSPI")
        it = rel["items"][0]
        assert it["months"] == len(mret) >= 12 and it["corr_same"] == pytest.approx(1.0, abs=1e-3)
        assert "원인과 결과" in rel["note"] and set(rel["datasets"]) == {PRICES, MACRO}
        assert it["series"][-1]["market_ret"] == mret[max(mret)]


def test_history_public(hdb, tmp_path):
    with hdb() as s:
        leaders.compute_leaders(s, HDAYS[-1], periods=[20])
    c = _client(hdb, tmp_path)
    assert c.get("/api/public/history/leaders?period=20").json()["blocked"] is True
    assert c.get("/api/public/longterm").json()["blocked"] is True
    assert c.get("/api/public/history/themes").json() == {"available": False, "blocked": False}
    _lic(hdb, "public_web", "allowed", PRICES)
    r = c.get("/api/public/history/leaders?period=20").json()
    assert r["available"] and r["eras"][0]["top"]
    r = c.get("/api/public/longterm").json()
    assert r["available"] and r["yearly"] and r["macro_relations"]["items"] == []
    assert c.get("/api/public/history/leaders?bucket=year").status_code == 422
