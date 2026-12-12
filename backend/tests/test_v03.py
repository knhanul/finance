"""v0.3 테스트: 투자자 수급 수집·단위 판정, 주도주 점수·순위·사건, 가중치 버전, AI 주도주 해설, 공개 권한.

시세·수급 값은 테스트용으로 만든 가짜 데이터이며 실제 시장 데이터가 아니다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, update

from app.ai import jobs as ai
from app.ai.licenses import LicenseBlockedError
from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import (
    AiJob,
    DataLicense,
    InvestorFlowDaily,
    LeaderEvent,
    LeaderScore,
    MarketIndexDaily,
    MarketInvestorFlow,
    Stock,
    StockPriceDaily,
    SystemSetting,
)
from app.providers.kis import (
    DOMAINS,
    EP_INVESTOR_BY_STOCK_DAILY,
    EP_INVESTOR_DAILY_BY_MARKET,
    KisProvider,
    normalize_investor_row,
)
from app.services import daily_prices, flows, leaders, market
from tests.conftest import make_settings, no_sleep

pytestmark = [pytest.mark.mock, pytest.mark.db]
KIS = DOMAINS["real"]
ALL_DS = ("public_data/stock_price_info", "kis/domestic_quotes", "kis/investor_flows", "ecos/statistics")


def _bdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = _bdays(date(2024, 9, 2), 45)
LAST = DAYS[-1]


def _rate(market_name: str, i: int, k: int) -> float:
    """종목 i, k번째 거래일의 가짜 등락률(%)."""
    if market_name == "KOSPI" and i == 0:
        return 2.0  # 꾸준한 강세 → 장기 주도주
    if market_name == "KOSPI" and i == 1:
        return 6.0 if k >= len(DAYS) - 3 else 0.0  # 마지막 3일 급등 → 신규 주도주
    if market_name == "KOSPI" and i == 2:
        return 1.5 if k < len(DAYS) - 3 else -6.0  # 강세였다가 마지막 3일 급락 → 이탈
    return ((i * 7 + k * 3) % 9 - 4) * 0.25  # -1% ~ +1% 순환


def _seed(sf, *, days: list[date] = DAYS, split_stock: bool = True) -> None:
    with sf() as s:
        for market_name, n in (("KOSPI", 25), ("KOSDAQ", 15)):
            for i in range(n):
                code = f"{(300000 if market_name == 'KOSPI' else 400000) + i:06d}"
                st = Stock(isin=f"KR7{code}000", short_code=code, name=f"가짜{market_name}{i}", market=market_name,
                           security_type="stock", status="listed")
                s.add(st)
                s.flush()
                close = 10_000.0
                for k, d in enumerate(days):
                    r = _rate(market_name, i, k)
                    close *= 1 + r / 100
                    shown = close
                    if split_stock and market_name == "KOSDAQ" and i == 0 and k >= 20:
                        shown = close / 5  # 1:5 액면분할 — 원주가 종가는 급락, 등락률은 기준가 대비라 0 근처
                    tv = 3_000_000_000 if (market_name == "KOSPI" and i in (0, 1, 2)) else 1_000_000_000
                    if market_name == "KOSPI" and i == 1 and k >= len(days) - 3:
                        tv = 9_000_000_000
                    if market_name == "KOSDAQ" and i == 14:
                        tv = 100_000_000  # 거래대금 1억 → 유동성 기준 미달
                    s.add(StockPriceDaily(stock_id=st.id, trade_date=d, provider_code="public_data", adjusted=False,
                                          close=Decimal(str(round(shown, 2))), change_rate=Decimal(str(r)),
                                          trading_value=tv, market_cap=int(close * 10_000_000)))
        lvl = {"0001": 2500.0, "1001": 700.0}
        for d in days:
            for code in lvl:
                lvl[code] *= 1.001
                s.add(MarketIndexDaily(index_code=code, trade_date=d, provider_code="kis",
                                       close=Decimal(str(round(lvl[code], 4)))))
        s.commit()


def _set_license(sf, scope: str, value: str, datasets=ALL_DS) -> None:
    with sf() as s:
        for ds in datasets:
            p, _, n = ds.partition("/")
            s.execute(update(DataLicense).where(DataLicense.provider_code == p, DataLicense.dataset == n)
                      .values({scope: value}))
        s.commit()


def _small_params(**kw):
    p = {**leaders.DEFAULT_PARAMS, "top_n": 3, "lookback_runs": 5, "min_history_runs": 3, "compare_runs": 3,
         "rank_move": 1, "rotation_min": 2, "periods": [1, 5, 20], "event_periods": [5, 20], "main_period": 5}
    p.update(kw)
    return p


@pytest.fixture
def ldb(sf):
    _seed(sf)
    with sf() as s:
        leaders.create_version(s, _small_params(), note="테스트", by="test", activate=True)
    return sf


# ── Provider ───────────────────────────────────────────────────
def _token(mock):
    exp = (datetime.now(timezone(timedelta(hours=9))) + timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    mock.post(f"{KIS}/oauth2/tokenP").mock(return_value=httpx.Response(200, json={
        "access_token": "tok", "expires_in": 86400, "access_token_token_expired": exp}))


def _flow_row(d: str, close: str, f: int, o: int, p: int, unit: int = 1_000_000) -> dict:
    c = int(close)
    return {"stck_bsop_date": d, "stck_clpr": close, "frgn_ntby_qty": str(f), "orgn_ntby_qty": str(o),
            "prsn_ntby_qty": str(p), "frgn_ntby_tr_pbmn": str(f * c // unit), "orgn_ntby_tr_pbmn": str(o * c // unit),
            "prsn_ntby_tr_pbmn": str(p * c // unit), "ivtr_ntby_qty": "5", "acml_tr_pbmn": "1"}


def test_normalize_investor_row():
    r = normalize_investor_row(_flow_row("20241230", "70000", 1000, -200, -800))
    assert r["trade_date"] == date(2024, 12, 30) and r["close"] == "70000"
    assert (r["foreign_net_qty"], r["institution_net_qty"], r["individual_net_qty"]) == (1000, -200, -800)
    assert r["foreign_net_value_raw"] == 70 and r["extra"] == {"ivtr_ntby_qty": 5}
    assert normalize_investor_row({"stck_bsop_date": "20241230", "frgn_ntby_qty": ""})["foreign_net_qty"] is None


@respx.mock
def test_investor_by_stock_pagination(settings):
    _token(respx)
    route = respx.get(f"{KIS}{EP_INVESTOR_BY_STOCK_DAILY[0]}").mock(side_effect=[
        httpx.Response(200, json={"rt_cd": "0", "msg_cd": "", "msg1": "", "output1": {},
                                  "output2": [_flow_row("20241230", "100", 1, 1, 1),
                                              _flow_row("20241227", "100", 2, 2, 2)]}),
        httpx.Response(200, json={"rt_cd": "0", "msg_cd": "", "msg1": "", "output1": {},
                                  "output2": [_flow_row("20241226", "100", 3, 3, 3)]}),
    ])
    p = KisProvider(settings, sleep=no_sleep)
    p.dedupe_ttl_seconds = 0
    rows = p.get_investor_by_stock_daily("005930", date(2024, 12, 26), date(2024, 12, 30))
    assert [r["trade_date"].day for r in rows] == [26, 27, 30]
    assert route.calls[0].request.headers["tr_id"] == "FHPTJ04160001"
    assert route.calls[1].request.url.params["FID_INPUT_DATE_1"] == "20241226"


@respx.mock
def test_market_flows_collect(sf, settings):
    _token(respx)
    route = respx.get(f"{KIS}{EP_INVESTOR_DAILY_BY_MARKET[0]}").mock(return_value=httpx.Response(200, json={
        "rt_cd": "0", "msg_cd": "", "msg1": "",
        "output": [{"stck_bsop_date": "20241230", "bstp_nmix_prpr": "2500", "frgn_ntby_qty": "10",
                    "orgn_ntby_qty": "-5", "prsn_ntby_qty": "-5", "frgn_ntby_tr_pbmn": "1500",
                    "orgn_ntby_tr_pbmn": "-700", "prsn_ntby_tr_pbmn": "-800"}]}))
    p = KisProvider(settings, sleep=no_sleep)
    p.dedupe_ttl_seconds = 0
    with sf() as s:
        res = flows.collect_market_flows(s, p, date(2024, 12, 30))
        assert res["rows"] == {"KOSPI": 1, "KOSDAQ": 1}
        row = s.get(MarketInvestorFlow, ("KOSDAQ", date(2024, 12, 30), "kis"))
        assert row.foreign_net_value_raw == 1500
    params = route.calls[1].request.url.params
    assert (params["FID_INPUT_ISCD"], params["FID_INPUT_ISCD_1"]) == ("1001", "KSQ")


# ── 수급 저장·단위 판정 ─────────────────────────────────────────
def _seed_flows(sf, unit: int = 1_000_000, days: list[date] = DAYS[-25:]) -> None:
    with sf() as s:
        stocks = s.scalars(select(Stock).where(Stock.market == "KOSPI")).all()
        for st in stocks:
            for d in days:
                close = s.scalar(select(StockPriceDaily.close).where(StockPriceDaily.stock_id == st.id,
                                                                     StockPriceDaily.trade_date == d))
                f = 50_000 if st.short_code == "300001" else (10_000 if int(st.short_code) % 2 else -10_000)
                c = int(close)
                s.add(InvestorFlowDaily(stock_id=st.id, trade_date=d, provider_code="kis", close=close,
                                        foreign_net_qty=f, institution_net_qty=1000, individual_net_qty=-f - 1000,
                                        foreign_net_value_raw=f * c // unit,
                                        institution_net_value_raw=1000 * c // unit,
                                        individual_net_value_raw=(-f - 1000) * c // unit))
        s.commit()


def test_value_unit_inference_and_admin_override(ldb):
    _seed_flows(ldb)
    with ldb() as s:
        inf = flows.infer_value_unit(s)
        assert inf["unit"] == "million_won" and inf["samples"] >= 30
        assert flows.value_unit(s) == {"unit": "million_won", "source": "inferred", "inference": inf}
        s.add(SystemSetting(key=flows.UNIT_SETTING, value={"unit": "won"}))
        s.commit()
        assert flows.value_unit(s) == {"unit": "won", "source": "admin"}


def test_value_unit_not_guessed_without_data(sf):
    with sf() as s:
        assert flows.infer_value_unit(s)["unit"] is None
        assert flows.market_flow_metrics(s, LAST, "KOSPI", None) is None


def test_stock_flow_table(ldb):
    _seed_flows(ldb)
    with ldb() as s:
        t = flows.stock_flow_table(s, LAST, 5)
    assert t["available"] and t["top_buy"][0]["code"] == "300001"
    top = t["top_buy"][0]
    assert top["foreign_institution_est"] > 0 and top["to_market_cap_pct"] is not None
    assert "추정" in t["method"] and "전체 시장 합계가 아님" in t["coverage_note"]


def test_market_flow_metrics_and_summary(ldb):
    with ldb() as s:
        for k, d in enumerate(DAYS[-6:]):
            s.add(MarketInvestorFlow(market="KOSPI", trade_date=d, provider_code="kis", foreign_net_value_raw=100 + k,
                                     institution_net_value_raw=-50, individual_net_value_raw=-50 - k))
        s.commit()
        m = flows.market_flow_metrics(s, LAST, "KOSPI", None)
        assert m["today"]["foreign"]["net_value"] is None and m["note"]  # 단위 미확인 → 금액 없음
        m = flows.market_flow_metrics(s, LAST, "KOSPI", "million_won")
        assert m["today"]["foreign"]["net_value"] == 105_000_000
        assert m["cumulative_5d"]["foreign"]["net_value_raw"] == sum(range(101, 106))
        assert m["cumulative_20d"] is None  # 20일 미만이면 만들지 않음
        market.compute_market_summary(s, LAST)
        from app.db.models import MarketSummary

        row = s.get(MarketSummary, (LAST, "KOSPI"))
        assert row.metrics["investor_flows"]["available"] is True
        assert "kis/investor_flows" in row.datasets
        assert s.get(MarketSummary, (LAST, "KOSDAQ")).metrics["investor_flows"]["available"] is False


# ── 점수 계산 ──────────────────────────────────────────────────
def test_percentiles_and_trend():
    p = leaders.percentiles({1: 1.0, 2: 2.0, 3: 2.0, 4: 4.0})
    assert p[1] == 12.5 and p[2] == p[3] == 50.0 and p[4] == 87.5
    slope, r2 = leaders.trend_r2([1.0] * 10)
    assert slope > 0 and r2 == pytest.approx(1.0, abs=1e-6)
    assert leaders.trend_r2([1.0, 2.0]) is None


def test_validate_params():
    with pytest.raises(ValueError):
        leaders.validate_params({"weights": {"rel_return": 1}})
    with pytest.raises(ValueError):
        leaders.validate_params({"weights": {k: 0 for k in leaders.COMPONENTS}})
    with pytest.raises(ValueError):
        leaders.validate_params({"weights": {**leaders.DEFAULT_PARAMS["weights"], "flows": -1}})
    with pytest.raises(ValueError):
        leaders.validate_params({"main_period": 7})
    assert leaders.validate_params({})["periods"] == [1, 5, 20, 60, 120]


def test_compute_leaders_scores_and_coverage(ldb):
    with ldb() as s:
        out = leaders.compute_leaders(s, LAST)
        assert set(out["periods"]) == {1, 5, 20}
        rows = {r.stock_id: r for r in s.scalars(select(LeaderScore).where(LeaderScore.period == 20))}
        codes = {st.id: st.short_code for st in s.scalars(select(Stock))}
        by_code = {codes[k]: v for k, v in rows.items()}
    top = min(rows.values(), key=lambda r: r.rank_all or 999)
    assert codes[top.stock_id] == "300000"  # 꾸준한 +2%
    # 뉴스·수급·업종 미확보 → 상대수익률·거래대금·지속성만으로 재정규화(25+25+15=65%)
    assert top.coverage_pct == 65.0
    assert set(top.applied_weights) == {"rel_return", "trading_value", "persistence"}
    assert sum(top.applied_weights.values()) == pytest.approx(100, abs=0.05)
    assert top.components["news"]["available"] is False and "임의 점수 없음" in top.components["news"]["reason"]
    assert top.components["rel_return"]["benchmark_return_pct"] is not None
    # 액면분할 종목: 원주가 종가는 1/5 이 됐지만 등락률로 계산해 수익률이 왜곡되지 않음
    split = by_code["400000"].components["rel_return"]["stock_return_pct"]
    assert -30 < split < 30
    # 유동성 미달 종목은 저장하지 않음
    assert "400014" not in by_code
    # 1일 기준은 지속성 미계산
    with ldb() as s:
        one = s.scalar(select(LeaderScore).where(LeaderScore.period == 1).limit(1))
        assert one.components["persistence"]["available"] is False
        assert all(r.size_bucket in ("large", "mid", "small") for r in s.scalars(select(LeaderScore)))


def test_flows_component_used_when_available(ldb):
    _seed_flows(ldb)
    with ldb() as s:
        leaders.compute_leaders(s, LAST, periods=[20])
        st = s.scalar(select(Stock).where(Stock.short_code == "300001"))
        row = s.get(LeaderScore, (LAST, 20, st.id))
        kq = s.scalar(select(Stock).where(Stock.short_code == "400001"))
        row_kq = s.get(LeaderScore, (LAST, 20, kq.id))
        from app.db.models import LeaderRun

        run = s.get(LeaderRun, (LAST, 20))
    assert row.components["flows"]["available"] and row.coverage_pct == 80.0
    assert row_kq.components["flows"]["available"] is False  # 수급 미수집 종목은 제외(임의 점수 없음)
    assert "kis/investor_flows" in run.datasets and "kis/domestic_quotes" in run.datasets


def test_benchmark_falls_back_to_median_without_index(sf):
    _seed(sf)
    with sf() as s:
        s.query(MarketIndexDaily).delete()
        s.commit()
        leaders.compute_leaders(s, LAST, periods=[5])
        from app.db.models import LeaderRun

        run = s.get(LeaderRun, (LAST, 5))
    assert run.meta["benchmarks"]["KOSPI"]["source"] == "median"
    assert "kis/domestic_quotes" not in run.datasets


def _run_history(sf, days: list[date]) -> list[dict]:
    with sf() as s:
        return [leaders.compute_leaders(s, d, periods=[5]) for d in days]


def test_events_new_leader_exit_rotation(ldb):
    outs = _run_history(ldb, DAYS[-12:])
    with ldb() as s:
        ev = s.execute(select(LeaderEvent.trade_date, LeaderEvent.event_type, LeaderEvent.detail)
                       .where(LeaderEvent.period == 5)).all()
    new = {(d, e["code"]) for d, t, e in ev if t == "new_leader"}
    exits = {(d, e["code"]) for d, t, e in ev if t == "exit"}
    assert any(code == "300001" for _, code in new)  # 마지막 급등 종목이 신규 주도주로
    assert any(code == "300002" for _, code in exits)  # 급락 종목이 이탈
    assert any(t == "rotation" for _, t, _ in ev)
    assert all(t != "new_leader" for d, t, _ in ev if d in DAYS[-12:-9])  # 이력 부족 구간은 판단 안 함
    # 이탈은 같은 종목에 대해 연속 기록하지 않음
    ex_dates = sorted(d for d, code in exits if code == "300002")
    assert len(ex_dates) == 1
    # AI 전달 권한이 없으면 해설 작업은 만들지 않고 사유만 남김
    assert any("ai" in o and o["ai"]["created"] is False for o in outs)
    with ldb() as s:
        assert s.scalar(select(func.count()).select_from(AiJob)) == 0


def test_events_trigger_ai_job_when_allowed(ldb):
    _set_license(ldb, "ai_transfer", "allowed")
    outs = _run_history(ldb, DAYS[-12:])
    created = [o["ai"] for o in outs if "ai" in o]
    assert created and created[-1]["created"] is True
    with ldb() as s:
        jobs = s.scalars(select(AiJob).where(AiJob.job_type == "market-leaders")).all()
        assert len({j.dedupe_key for j in jobs}) == len(jobs)  # 날짜당 한 번
        req = jobs[-1].request_json
        assert req["analysis_type"] == "market-leaders" and req["metrics"]["leaders"]
        assert req["subject"]["period_days"] == 5
        assert "kis/investor_flows" not in req["license_scope"]  # 수급 미사용 → 범위에 없음
        linked = s.scalars(select(LeaderEvent).where(LeaderEvent.ai_job_id.is_not(None))).all()
        assert linked


def test_market_leaders_requires_all_run_datasets(ldb):
    _seed_flows(ldb)
    with ldb() as s:
        leaders.compute_leaders(s, LAST, periods=[5])
    _set_license(ldb, "ai_transfer", "allowed", ("public_data/stock_price_info", "kis/domestic_quotes"))
    with ldb() as s:
        with pytest.raises(LicenseBlockedError) as e:
            ai.create_ai_job(s, "market-leaders", LAST, created_by="t")
        assert "kis/investor_flows" in str(e.value)
    _set_license(ldb, "ai_transfer", "allowed")
    with ldb() as s:
        job = ai.create_ai_job(s, "market-leaders", LAST, created_by="t")
        assert "kis/investor_flows" in job.license_scope


def test_new_version_changes_scores(ldb):
    with ldb() as s:
        leaders.compute_leaders(s, LAST, periods=[5])
        w = {k: 0 for k in leaders.COMPONENTS} | {"rel_return": 100}
        v = leaders.create_version(s, _small_params(weights=w), note="상대수익률만", by="t", activate=True)
        assert v.version == "ls-3" and leaders.active_version(s).id == v.id
        leaders.compute_leaders(s, LAST, periods=[5])
        r = s.scalar(select(LeaderScore).where(LeaderScore.period == 5, LeaderScore.rank_all == 1))
        assert r.applied_weights == {"rel_return": 100.0} and r.coverage_pct == 100.0
        assert r.score == r.components["rel_return"]["score"]
        assert r.algorithm_version_id == v.id


def test_backfill_handler(ldb, tmp_path):
    from app.jobs.handlers import REGISTRY, JobContext

    with ldb() as s:
        ctx = JobContext(session=s, settings=make_settings(tmp_path), session_factory=ldb)
        out = REGISTRY["analysis.leaders"].run(ctx, {"start": DAYS[-4].isoformat(), "end": LAST.isoformat(),
                                                     "periods": [5]})
        assert out["days"] == 4
        assert daily_prices.stored_price_dates(s, DAYS[-4], LAST) == DAYS[-4:]
        out = REGISTRY["analysis.leaders"].run(ctx, {})
        assert out["trade_date"] == LAST.isoformat()


def test_views(ldb):
    _run_history(ldb, DAYS[-8:])
    with ldb() as s:
        v = leaders.leaders_view(s, LAST, 5)
        assert v["available"] and v["items"][0]["rank_all"] == 1 and v["ref_date"]
        assert "rank_change" in v["items"][0]
        assert leaders.leaders_view(s, LAST, 5, market="KOSDAQ")["items"][0]["market"] == "KOSDAQ"
        h = leaders.rank_history(s, LAST, 5, top=3)
        assert len(h["series"]) == 3 and len(h["dates"]) == 8
        rot = leaders.rotation_view(s, LAST, 5)
        assert rot["available"] and rot["turnover_pct"] is not None
        d = leaders.stock_detail(s, "300001")
        assert d["available"] and 5 in d["periods"] and d["history"]


# ── API ────────────────────────────────────────────────────────
@pytest.fixture
def client(ldb, tmp_path):
    from app.api.main import create_app

    settings = make_settings(tmp_path, admin_password_hash=SecretStr(hash_password("very-long-password")))
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: ldb
    c = TestClient(app)
    r = c.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"})
    c.admin = {"Authorization": f"Bearer {r.json()['access_token']}"}  # type: ignore[attr-defined]
    return c


def test_admin_leader_api(client):
    assert client.get("/api/admin/leaders/overview").status_code == 401
    r = client.post("/api/admin/leaders/compute", json={"periods": [5, 20]}, headers=client.admin)
    assert r.status_code == 200 and r.json()["trade_date"] == LAST.isoformat()
    ov = client.get("/api/admin/leaders/overview", headers=client.admin).json()
    assert ov["active_version"]["version"] == "ls-2" and ov["runs"][0]["periods"] == 2
    lst = client.get("/api/admin/leaders?period=20", headers=client.admin).json()
    assert lst["items"][0]["code"] == "300000" and "history" in lst
    bad = client.post("/api/admin/leaders/versions", json={"params": {"weights": {"rel_return": 5}}},
                      headers=client.admin)
    assert bad.status_code == 400
    ok = client.post("/api/admin/leaders/versions", headers=client.admin,
                     json={"params": _small_params(), "note": "n", "activate": False}).json()
    assert ok["active"] is False
    act = client.post(f"/api/admin/leaders/versions/{ok['id']}/activate", headers=client.admin).json()
    assert act["active"] is True
    assert client.get("/api/admin/leaders/stocks/300000", headers=client.admin).json()["available"]
    assert client.get("/api/admin/leaders/stocks/999999", headers=client.admin).status_code == 404


def test_admin_flows_unit(client):
    r = client.put("/api/admin/flows/unit", json={"unit": "dollar"}, headers=client.admin)
    assert r.status_code == 400
    r = client.put("/api/admin/flows/unit", json={"unit": "million_won"}, headers=client.admin)
    assert r.json() == {"unit": "million_won", "source": "admin"}
    f = client.get("/api/admin/flows", headers=client.admin).json()
    assert f["unit"]["source"] == "admin" and f["status"]["stock_rows"] == 0
    r = client.put("/api/admin/flows/unit", json={"unit": None}, headers=client.admin)
    assert r.json()["source"] is None


def test_public_leaders_gated(client, ldb):
    with ldb() as s:
        for d in DAYS[-6:]:
            leaders.compute_leaders(s, d, periods=[5])
    r = client.get("/api/public/leaders?period=5").json()
    assert r["blocked"] is True and "public_data/stock_price_info" in r["datasets"]
    assert client.get("/api/public/leaders/300000").json()["blocked"] is True
    _set_license(ldb, "public_web", "allowed", ("public_data/stock_price_info",))
    r = client.get("/api/public/leaders?period=5").json()
    assert r["blocked"] is True and r["datasets"] == ["kis/domestic_quotes"]  # 지수(벤치마크)도 필요
    _set_license(ldb, "public_web", "allowed", ("kis/domestic_quotes",))
    r = client.get("/api/public/leaders?period=5").json()
    assert r["blocked"] is False and r["items"] and r["rotation"]["available"]
    assert r["labels"]["new_leader"] == "신규 주도주" and "meta" not in r
    d = client.get("/api/public/leaders/300000").json()
    assert d["blocked"] is False and d["periods"]["5"]["components"]["news"]["available"] is False
    assert client.get("/api/public/leaders?period=5&market=NYSE").status_code == 422
    # 권한 철회 → 즉시 비공개
    _set_license(ldb, "public_web", "unverified", ("kis/domestic_quotes",))
    assert client.get("/api/public/leaders?period=5").json()["blocked"] is True


def test_public_flows_gated(client, ldb):
    _seed_flows(ldb)
    assert client.get("/api/public/flows").json()["blocked"] is True
    _set_license(ldb, "public_web", "allowed", ("public_data/stock_price_info", "kis/investor_flows"))
    r = client.get("/api/public/flows").json()
    assert r["blocked"] is False and r["stocks_5d"]["top_buy"][0]["code"] == "300001"
    assert r["unit"]["unit"] == "million_won" and r["unit"]["source"] == "inferred"
    assert "단정하지 않는다" in r["note"]


def test_public_market_hides_flows_without_license(client, ldb):
    with ldb() as s:
        s.add(MarketInvestorFlow(market="KOSPI", trade_date=LAST, provider_code="kis", foreign_net_value_raw=1))
        s.commit()
        market.compute_market_summary(s, LAST)
    _set_license(ldb, "public_web", "allowed", ("public_data/stock_price_info",))
    m = client.get("/api/public/market").json()["markets"]["KOSPI"]["metrics"]
    assert m["investor_flows"] == {"available": False, "hidden": True, "note": "투자자 매매동향 공개 권한 확인 전"}


def test_new_schedule_entries():
    from app.jobs.worker import DEFAULT_SCHEDULE

    ids = {e["id"]: e for e in DEFAULT_SCHEDULE}
    assert ids["leaders"]["job_type"] == "analysis.leaders"
    assert ids["ai_market_leaders"]["params"] == {"job_type": "market-leaders"}
    assert ids["kis_stock_flows"]["time"] < ids["market_summary"]["time"] < ids["leaders"]["time"]


def test_seed_adds_flows_license_and_algorithm(sf):
    with sf() as s:
        lic = s.scalar(select(DataLicense).where(DataLicense.provider_code == "kis",
                                                 DataLicense.dataset == "investor_flows"))
        assert lic is not None and lic.public_web == "unverified" and lic.ai_transfer == "unverified"
        assert leaders.active_version(s).version == "ls-1"


def test_period_longer_than_history_is_skipped(ldb):
    with ldb() as s:
        leaders.create_version(s, _small_params(periods=[5, 120], event_periods=[5]), note="", by="t", activate=True)
        out = leaders.compute_leaders(s, LAST)
        from app.db.models import LeaderRun

        assert "skipped" in out["periods"][120]
        assert s.get(LeaderRun, (LAST, 120)) is None and s.get(LeaderRun, (LAST, 5)) is not None
