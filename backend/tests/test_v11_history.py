"""v1.1 과거 이력 구축: 상장폐지(마스터 미등록) 종목 보강, 원본 재처리, 분석 이력 일괄 계산.

모두 가짜 데이터(Mock)다. 외부 API·AI 는 호출하지 않는다.
"""

from __future__ import annotations

import json
import os
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import DataCollectionJob, HiddenScan, LeaderRun, MarketCalendar, Stock, StockPriceDaily
from app.jobs import queue
from app.jobs.handlers import REGISTRY, JobContext, collection_blocked
from app.jobs.worker import run_one
from app.providers.base import RawPayload
from app.services import daily_prices
from app.services import history_backfill as hb
from app.services.stock_master import ensure_from_price_rows, infer_security_type
from app.storage.archive import LocalRawArchive
from tests.conftest import USER_SUB, make_settings, session_cookie
from tests.test_v05_hidden import HDAYS, seed_hidden

pytestmark = [pytest.mark.db, pytest.mark.mock]

LISTED = ("KR7900001009", "900001", "가짜상장")
GONE = ("KR7900002007", "900002", "가짜폐지")
GONE_PREF = ("KR7900003005", "900005", "가짜폐지우")


def test_infer_security_type():
    assert infer_security_type("삼성전자우", "005935") == "preferred"
    assert infer_security_type("현대차2우B", "005387") == "preferred"
    assert infer_security_type("미래에셋대우", "006800") == "unknown"  # '우'로 끝나도 보통주 코드
    assert infer_security_type("가짜기업스팩1호", "900010") == "spac"
    assert infer_security_type("가짜기업", "900020") == "unknown"


def _item(isin: str, code: str, name: str, d: date, close: int) -> dict:
    return {"basDt": d.strftime("%Y%m%d"), "srtnCd": code, "isinCd": isin, "itmsNm": name, "mrktCtg": "KOSDAQ",
            "clpr": str(close), "vs": "10", "fltRt": "1.0", "mkp": str(close), "hipr": str(close),
            "lopr": str(close), "trqu": "1000", "trPrc": str(close * 1000), "lstgStCnt": "100000",
            "mrktTotAmt": str(close * 100000)}


def _raw(items: list[dict], total: int | None = None) -> bytes:
    return json.dumps({"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                                    "body": {"numOfRows": 1000, "pageNo": 1, "totalCount": total or len(items),
                                             "items": {"item": items[0] if len(items) == 1 else items}}}},
                      ensure_ascii=False).encode()


def _seed_listed(sf) -> None:
    with sf() as s:
        s.add(Stock(isin=LISTED[0], short_code=LISTED[1], name=LISTED[2], market="KOSDAQ", status="listed",
                    source_seen={"public_data": "2026-01-01"}))
        s.commit()


def test_collect_keeps_prices_of_unknown_stocks(sf):
    _seed_listed(sf)
    d = date(2022, 3, 2)

    class FakeProvider:
        def stock_prices(self, bas_dt):
            from app.providers.public_data import normalize_price_item

            return [normalize_price_item(_item(*x, bas_dt, 1000 + i)) for i, x in enumerate((LISTED, GONE, GONE_PREF))]

    with sf() as s:
        res = daily_prices.collect_public_data_prices(s, FakeProvider(), d)
        assert res["skipped_unknown_stock"] == 0 and res["written"] == 3 and res["new_unconfirmed_stocks"] == 2
        gone = s.scalar(select(Stock).where(Stock.isin == GONE[0]))
        assert gone.status == "unconfirmed" and gone.security_type == "unknown"
        assert gone.flags["source"] == "price_history" and gone.flags["first_price_date"] == "2022-03-02"
        assert s.scalar(select(Stock.security_type).where(Stock.isin == GONE_PREF[0])) == "preferred"
        # 다음 날 다시 보이면 관측 기간만 늘어난다(중복 생성 없음)
        from app.providers.public_data import normalize_price_item

        r2 = ensure_from_price_rows(s, [normalize_price_item(_item(*GONE, date(2022, 3, 3), 990))])
        s.commit()
        assert r2 == {"created": 0, "touched": 1}
        s.refresh(gone)
        assert gone.flags["last_price_date"] == "2022-03-03"
        # 현재 상장 목록 화면 등은 listed 만 보므로 미확인 종목은 섞이지 않는다
        assert s.scalar(select(func.count()).select_from(Stock).where(Stock.status == "listed")) == 1


def _save_raw(arch: LocalRawArchive, d: date, items: list[dict], **meta) -> None:
    arch.save("public_data", RawPayload("stock_price_info", _raw(items), "application/json", as_of=d,
                                        request_meta={"operation": "getStockPriceInfo_V2", "pageNo": 1,
                                                      "basDt": d.strftime("%Y%m%d"), **meta}))


def test_reprocess_recovers_skipped_rows_from_raw(sf, tmp_path):
    settings = make_settings(tmp_path)
    _seed_listed(sf)
    arch = LocalRawArchive(settings, sf)
    days = [date(2022, 3, 2), date(2022, 3, 3), date(2022, 3, 4)]
    for i, d in enumerate(days):
        _save_raw(arch, d, [_item(*LISTED, d, 1000 + i), _item(*GONE, d, 500 + i)])
    # 처음 수집 때처럼 마스터 종목만 저장된 상태를 흉내 낸다
    with sf() as s:
        idx = daily_prices._stock_index(s)
        from app.providers.public_data import normalize_price_item

        for d in days:
            daily_prices.upsert_prices(s, [normalize_price_item(_item(*LISTED, d, 1))], provider_code="public_data",
                                       adjusted=False, stock_id_for=idx)
    # 마지막 날 파일 하나를 훼손 → 해시 불일치로 건너뛴다
    with sf() as s:
        from app.db.models import StorageObject

        bad = s.scalars(select(StorageObject).where(StorageObject.as_of == days[2])).one()
        path = tmp_path / bad.relative_path
    os.chmod(path, 0o644)
    path.write_bytes(b"\x1f\x8b" + path.read_bytes()[2:-4] + b"\0\0\0\0")
    _save_raw(arch, days[2], [_item(*GONE, days[2], 777)], likeSrtnCd=GONE[1])  # 종목 단건 조회 파일

    assert collection_blocked(make_settings(tmp_path, collection_source="external"), "reprocess.public_prices") is None
    with sf() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=sf)
        r1 = REGISTRY["reprocess.public_prices"].run(ctx, {"start": "2022-03-01", "end": "2022-03-31",
                                                            "max_days": 2})
    assert r1["days"] == 2 and r1["created_stocks"] == 1 and r1["next_start"] == "2022-03-04"
    assert r1["skipped_unknown_stock"] == 0 and r1["written"] == 4
    with sf() as s:
        nxt = s.scalars(select(DataCollectionJob).where(DataCollectionJob.job_type == "reprocess.public_prices")).one()
        assert nxt.params["start"] == "2022-03-04" and nxt.priority == 200
    assert run_one(sf, settings) == nxt.id
    with sf() as s:
        job = s.get(DataCollectionJob, nxt.id)
        assert job.status == "succeeded", job.error
        r2 = job.result
        assert r2["bad_files"] + r2["hash_mismatch"] >= 1 and r2["written"] == 1 and r2["next_start"] is None
        gone = s.scalar(select(Stock).where(Stock.isin == GONE[0]))
        closes = dict(s.execute(select(StockPriceDaily.trade_date, StockPriceDaily.close)
                                .where(StockPriceDaily.stock_id == gone.id)).all())
        assert {d: int(c) for d, c in closes.items()} == {days[0]: 500, days[1]: 501, days[2]: 777}
        # 원래 저장돼 있던 값도 원본 값으로 맞춰진다
        lst = s.scalar(select(Stock.id).where(Stock.isin == LISTED[0]))
        assert int(s.scalar(select(StockPriceDaily.close).where(StockPriceDaily.stock_id == lst,
                                                                StockPriceDaily.trade_date == days[0]))) == 1000
        # 전체 시장 파일이 있는 날만 개장일로 기록(훼손된 날은 단건 파일뿐이라 기록하지 않음)
        cal = set(s.scalars(select(MarketCalendar.trade_date)))
        assert cal == {days[0], days[1]}
        n_prices = s.scalar(select(func.count()).select_from(StockPriceDaily))
    # 다시 돌려도 결과가 같다
    with sf() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=sf)
        again = REGISTRY["reprocess.public_prices"].run(ctx, {"start": "2022-03-01", "end": "2022-03-31"})
        assert again["created_stocks"] == 0
        assert s.scalar(select(func.count()).select_from(StockPriceDaily)) == n_prices


def _drain(sf, settings, limit: int = 50) -> int:
    n = 0
    while run_one(sf, settings) is not None:
        n += 1
        assert n < limit
    return n


@pytest.fixture
def hdb(sf):
    seed_hidden(sf)
    return sf


def test_history_backfill_runs_in_chunks_and_completes(hdb, tmp_path):
    settings = make_settings(tmp_path)
    days = HDAYS[-7:]
    with hdb() as s:
        st = hb.start(s, start=days[0], chunk_days=3, by="test")
        assert st["total"] == 7 and st["end"] == days[-1].isoformat()
        with pytest.raises(hb.BackfillConflict):
            hb.start(s, start=days[0])
    assert _drain(hdb, settings) == 3  # 3 + 3 + 1 일
    with hdb() as s:
        run = hb.load(s)
        assert run["status"] == "completed" and run["done"] == 7 and run["error_count"] == 0, run["errors"]
        assert run["final"]["snapshots"]["KOSPI"]["days"] == len(HDAYS)
        runs = sorted(s.scalars(select(LeaderRun.trade_date).distinct()))
        assert runs == days
        assert sorted(s.scalars(select(HiddenScan.trade_date).distinct())) == days
        cov = {x["step"]: x for x in hb.coverage(s)["steps"]}
        assert cov["market_summary"]["days"] == 7 and cov["theme_scores"]["days"] >= 0
        assert cov["snapshots"]["days"] == len(HDAYS)
        from app.db.models import AiJob

        assert s.scalar(select(func.count()).select_from(AiJob)) == 0  # 과거 계산은 AI 해설을 만들지 않는다


def test_history_backfill_pause_resume_cancel_and_errors(hdb, tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    days = HDAYS[-4:]
    calls = []

    def boom(s, d):
        calls.append(d)
        if d == days[1]:
            raise RuntimeError("가짜 실패")

    monkeypatch.setitem(hb.STEPS, "market_summary", boom)
    with hdb() as s:
        hb.start(s, start=days[0], steps=["market_summary"], chunk_days=1, snapshots=False)
    assert run_one(hdb, settings) is not None
    with hdb() as s:
        assert hb.set_status(s, "pause")["status"] == "paused"
        with pytest.raises(hb.BackfillConflict):
            hb.set_status(s, "pause")
    _drain(hdb, settings)  # 대기 중이던 다음 묶음은 일시정지라 아무것도 하지 않는다
    with hdb() as s:
        assert hb.load(s)["done"] == 1
        hb.set_status(s, "resume")
    _drain(hdb, settings)
    with hdb() as s:
        run = hb.load(s)
        assert run["status"] == "completed" and run["done"] == 4 and calls == days
        assert run["error_count"] == 1 and run["errors"][0]["date"] == days[1].isoformat()
        assert "가짜 실패" in run["errors"][0]["error"]
        with pytest.raises(hb.BackfillConflict):
            hb.set_status(s, "cancel")
        hb.start(s, start=days[0], steps=["market_summary"], chunk_days=1, snapshots=False)
        assert hb.set_status(s, "cancel")["status"] == "cancelled"
    _drain(hdb, settings)
    with hdb() as s:
        assert hb.load(s)["done"] == 0


def test_history_admin_api(hdb, tmp_path):
    settings = make_settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: hdb
    c = TestClient(app)
    admin = session_cookie(settings)
    assert c.get("/api/admin/history").status_code == 401
    assert c.get("/api/admin/history", headers=session_cookie(settings, USER_SUB)).status_code == 403
    st = c.get("/api/admin/history", headers=admin).json()
    assert st["run"] is None and st["coverage"]["prices"]["days"] == len(HDAYS)
    assert [x["step"] for x in st["steps"]] == list(hb.STEPS)
    assert c.post("/api/admin/history/backfill", headers=admin,
                  json={"start": "2010-01-01", "end": "2010-02-01"}).status_code == 400
    assert c.post("/api/admin/history/backfill", headers=admin,
                  json={"start": HDAYS[-2].isoformat(), "steps": ["nope"]}).status_code == 400
    r = c.post("/api/admin/history/backfill", headers=admin, json={"start": HDAYS[-2].isoformat()})
    assert r.status_code == 200 and r.json()["total"] == 2
    assert c.post("/api/admin/history/backfill", headers=admin,
                  json={"start": HDAYS[-2].isoformat()}).status_code == 409
    st = c.get("/api/admin/history", headers=admin).json()
    assert st["run"]["status"] == "running" and st["active_job"]["status"] == "queued"
    assert c.post("/api/admin/history/backfill/action", headers=admin, json={"action": "pause"}).json()["status"] \
        == "paused"
    rp = c.post("/api/admin/history/reprocess", headers=admin, json={"start": "2022-01-01", "end": "2022-12-31"})
    assert rp.status_code == 200 and rp.json()["created"] is True
    again = c.post("/api/admin/history/reprocess", headers=admin, json={"start": "2022-01-01", "end": "2022-12-31"})
    assert again.json()["created"] is False
    assert c.get("/api/admin/history", headers=admin).json()["reprocess_job"]["status"] == "queued"
    with hdb() as s:
        assert queue.claim(s, "t", ["history.backfill"]) is not None
