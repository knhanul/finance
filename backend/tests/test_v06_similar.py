"""v0.6 ② 테스트: 과거 유사 시장 검색(과거만·간격·표준화 거리·주의 사항), historical-analysis AI 요청, 공개 API.
시세·스냅샷은 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.ai import jobs as ai
from app.ai.licenses import LicenseBlockedError
from app.ai.requests import BUILDERS, JOB_TYPE_LABELS
from app.db.models import MarketSnapshot
from app.services import archive
from tests.test_v04_public import _client, _lic
from tests.test_v05_hidden import HDAYS, HLAST, seed_hidden
from tests.theme_fixtures import bdays

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"


@pytest.fixture
def adb(sf):
    seed_hidden(sf)
    with sf() as s:
        archive.compute_snapshots(s)
    return sf


def _feat(i: int) -> dict[str, float]:
    # 주기 40일의 가짜 특징값(같은 위상의 날이 가장 비슷하다)
    import math

    ph = math.sin(i * 2 * math.pi / 40)
    return {"ret_5": ph, "ret_20": 3 * ph, "ret_60": 5 * math.cos(i * 2 * math.pi / 40), "size_spread_20": 0.1 * i % 3,
            "breadth_20": 50 + 10 * ph, "vol_20": 15.0, "tv_ratio": 1.0, "dd_250": -abs(5 * ph)}


def test_similar_synthetic(sf):
    days = bdays(date(2024, 1, 2), 300)
    with sf() as s:
        for i, d in enumerate(days):
            s.add(MarketSnapshot(trade_date=d, market="KOSPI", level=100 + i, stocks=1, version="t", features=_feat(i),
                                 datasets=[PRICES]))
        s.commit()
        r = archive.similar(s, "KOSPI", days[-1], k=5)
        idx = {d.isoformat(): i for i, d in enumerate(days)}
        got = [idx[m["trade_date"]] for m in r["matches"]]
        assert len(got) == 5 and all(i <= 299 - 60 for i in got)  # 직전 60거래일 제외, 과거만
        assert all((299 - i) % 40 == 0 for i in got[:3])  # 같은 위상의 날이 가장 가깝다
        assert r["matches"][0]["distance"] == pytest.approx(0, abs=1e-6)
        assert [m["distance"] for m in r["matches"]] == sorted(m["distance"] for m in r["matches"])
        assert all(abs(a - b) >= 20 for a in got for b in got if a != b)
        m0 = r["matches"][0]
        assert m0["forward"]["5"] == pytest.approx(((100 + got[0] + 5) / (100 + got[0]) - 1) * 100, abs=0.01)
        assert r["summary"]["5"]["n"] == 5 and r["summary"]["5"]["up"] == 5
        assert r["candidates"] == 240 and len(r["notes"]) == 3  # 이력 짧음 경고 포함
        r2 = archive.similar(s, "KOSPI", days[-1] + timedelta(days=3), k=3, features=["ret_20", "breadth_20"])
        assert r2["trade_date"] == days[-1].isoformat() and r2["features_used"] == ["ret_20", "breadth_20"]
        early = archive.similar(s, "KOSPI", days[30], k=3)
        assert early["available"] and early["matches"] == [] and early["candidates"] == 0
        for bad in ({"market": "NYSE"}, {"features": ["nope"]}, {"k": 0}):
            with pytest.raises(ValueError):
                archive.similar(s, bad.get("market", "KOSPI"), None, k=bad.get("k", 5), features=bad.get("features"))
        assert archive.similar(s, "KOSDAQ", None)["available"] is False
        assert archive.similar(s, "KOSPI", date(2020, 1, 1))["available"] is False


def test_similar_real_snapshots(adb):
    with adb() as s:
        r = archive.similar(s, "KOSPI", HLAST, k=4)
        assert r["available"] and r["trade_date"] == HLAST.isoformat() and len(r["matches"]) == 4
        assert all(m["trade_date"] < HDAYS[-61].isoformat() for m in r["matches"])
        assert r["current_forward"]["5"] is None and r["datasets"] == [PRICES]
        assert any("짧습니다" in n for n in r["notes"])


def test_historical_analysis_request(adb):
    assert "historical-analysis" in BUILDERS and JOB_TYPE_LABELS["historical-analysis"] == "과거 유사 시장 해설"
    with adb() as s:
        with pytest.raises(LicenseBlockedError):
            ai.create_ai_job(s, "historical-analysis", HLAST, created_by="t")
        _lic(adb, "ai_transfer", "allowed", PRICES)
        job = ai.create_ai_job(s, "historical-analysis", HLAST, created_by="t")
        req = job.request_json
        assert req["analysis_type"] == "historical-analysis" and req["subject"]["markets"] == ["KOSPI"]
        assert req["metrics"]["markets"]["KOSPI"]["matches"] and "ret_20" in req["metrics"]["feature_labels"]
        with pytest.raises(LookupError):
            ai.create_ai_job(s, "historical-analysis", HDAYS[10], created_by="t", force=True)


def test_similar_public(adb, tmp_path):
    c = _client(adb, tmp_path)
    assert c.get("/api/public/similar").json()["blocked"] is True
    _lic(adb, "public_web", "allowed", PRICES)
    r = c.get("/api/public/similar?k=3&features=ret_20,ret_60,breadth_20").json()
    assert r["available"] and len(r["matches"]) == 3 and r["features_used"] == ["ret_20", "ret_60", "breadth_20"]
    assert "ret_5" in r["feature_defs"] and r["stories"] == []
    assert c.get("/api/public/similar?features=nope").status_code == 400
    assert c.get("/api/public/similar?market=NYSE").status_code == 422
    assert c.get("/api/public/similar?market=KOSDAQ").json()["available"] is False
