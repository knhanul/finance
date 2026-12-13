"""PostgreSQL 실DB + Mock 외부 API 통합 테스트."""

from __future__ import annotations

import gzip
import io
import zipfile
from datetime import date, datetime, timedelta

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.core.timeutil import KST
from app.db.models import (
    ApiUsageLog,
    Company,
    DataCollectionJob,
    DataQualityLog,
    MarketCalendar,
    Stock,
    StockCodeHistory,
    StockPriceDaily,
    StorageObject,
)
from app.jobs import queue
from app.jobs.worker import run_one, scheduler_tick
from app.providers.public_data import BASE_URL as PD_BASE
from app.providers.public_data import EP_LISTED, EP_STOCK_PRICE
from app.services import daily_prices, stock_master
from app.services.provider_runtime import build_provider
from app.storage.archive import sync_pending_to_nas
from tests.conftest import make_settings

pytestmark = [pytest.mark.mock, pytest.mark.db]


def _pd(items, total):
    return {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                         "body": {"numOfRows": 1000, "pageNo": 1, "totalCount": total, "items": {"item": items}}}}


LISTED = [
    {"basDt": "20241230", "srtnCd": "A005930", "isinCd": "KR7005930003", "mrktCtg": "KOSPI", "itmsNm": "삼성전자",
     "crno": "1301110006246", "corpNm": "삼성전자(주)"},
    {"basDt": "20241230", "srtnCd": "A035720", "isinCd": "KR7035720002", "mrktCtg": "KOSPI", "itmsNm": "카카오",
     "crno": "1101111129497", "corpNm": "(주)카카오"},
]


def _corp_zip():
    xml = ("<result><list><corp_code>00126380</corp_code><corp_name>삼성전자</corp_name><corp_eng_name>SEC"
           "</corp_eng_name><stock_code>005930</stock_code><modify_date>20240101</modify_date></list></result>")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", xml.encode())
    return buf.getvalue()


# ── 작업 대기열 ─────────────────────────────────────────────────
def test_queue_dedupe_claim_fail_retry(sf):
    with sf() as s:
        j1, c1 = queue.enqueue(s, "nas.sync", {}, dedupe_key="k1")
        j2, c2 = queue.enqueue(s, "nas.sync", {}, dedupe_key="k1")
        assert c1 and not c2 and j1.id == j2.id
        job = queue.claim(s, "w1")
        assert job.id == j1.id and job.status == "running" and job.attempts == 1
        assert queue.claim(s, "w2") is None  # 다른 대기 작업 없음
        queue.fail(s, job, "boom", retryable=True)
        assert job.status == "queued" and job.run_after > datetime.now(KST)
        job.attempts = job.max_attempts
        queue.fail(s, job, "boom2", retryable=True)
        assert job.status == "failed"
        # 실패 후 같은 dedupe_key 로 새 작업 등록 가능
        _, c3 = queue.enqueue(s, "nas.sync", {}, dedupe_key="k1")
        assert c3


def test_queue_skip_locked_two_sessions(sf):
    with sf() as s:
        queue.enqueue(s, "nas.sync", {}, priority=1)
        queue.enqueue(s, "nas.sync", {}, priority=2)
    s1, s2 = sf(), sf()
    try:
        a = queue.claim(s1, "w1")
        b = queue.claim(s2, "w2")
        assert a and b and a.id != b.id
    finally:
        s1.close()
        s2.close()


# ── 종목 마스터 / 시세 / 품질 ─────────────────────────────────────
@respx.mock
def test_master_sync_history_and_dart_link(sf, tmp_path):
    settings = make_settings(tmp_path)
    route = respx.get(f"{PD_BASE}/{EP_LISTED}")
    route.mock(return_value=httpx.Response(200, json=_pd(LISTED, 2)))
    respx.get("https://opendart.fss.or.kr/api/corpCode.xml").mock(return_value=httpx.Response(200, content=_corp_zip()))
    with sf() as s:
        r = stock_master.sync_from_public_data(s, build_provider("public_data", settings, sf), date(2024, 12, 30))
        assert r == {"items": 2, "created": 2, "updated": 0, "missing": 0}
        # 종목명 변경 + 한 종목이 목록에서 사라짐
        changed = [dict(LISTED[0], itmsNm="삼성전자(신)", basDt="20241231")]
        route.mock(return_value=httpx.Response(200, json=_pd(changed, 1)))
        p = build_provider("public_data", settings, sf)
        r2 = stock_master.sync_from_public_data(s, p, date(2024, 12, 31))
        assert r2["missing"] == 1 and r2["updated"] == 1
        hist = s.scalars(select(StockCodeHistory)).all()
        assert [(h.field, h.old_value, h.new_value) for h in hist] == [("name", "삼성전자", "삼성전자(신)")]
        kakao = s.scalar(select(Stock).where(Stock.short_code == "035720"))
        assert kakao.status == "listed" and kakao.flags["missing_from_public_data"] == "2024-12-31"

        link = stock_master.link_dart_corp_codes(s, build_provider("dart", settings, sf))
        assert link["stocks_linked"] == 1
        comp = s.scalar(select(Company))
        assert comp.dart_corp_code == "00126380" and comp.crno == "1301110006246"

        # 원본 응답이 해시와 함께 로컬 스풀에 보관되었는지
        objs = s.scalars(select(StorageObject)).all()
        assert objs and all(o.sync_status == "disabled" for o in objs)
        o = objs[0]
        data = gzip.decompress((tmp_path / o.relative_path).read_bytes())
        import hashlib

        assert hashlib.sha256(data).hexdigest() == o.sha256
        # 사용량 기록
        assert s.scalar(select(func.count()).select_from(ApiUsageLog)) >= 3
        # 원본 메타데이터에 비밀키 없음
        assert all("serviceKey" not in o.request_meta and "crtfc_key" not in o.request_meta for o in objs)


@respx.mock
def test_prices_cross_validate_and_missing(sf, tmp_path):
    settings = make_settings(tmp_path)
    respx.get(f"{PD_BASE}/{EP_LISTED}").mock(return_value=httpx.Response(200, json=_pd(LISTED, 2)))
    price_items = [
        {"basDt": "20241230", "srtnCd": "005930", "isinCd": "KR7005930003", "itmsNm": "삼성전자", "mrktCtg": "KOSPI",
         "clpr": "53000", "vs": "-100", "fltRt": "-.19", "mkp": "53100", "hipr": "53500", "lopr": "52800",
         "trqu": "1000", "trPrc": "53000000", "lstgStCnt": "100", "mrktTotAmt": "5300000"},
    ]
    respx.get(f"{PD_BASE}/{EP_STOCK_PRICE}").mock(return_value=httpx.Response(200, json=_pd(price_items, 1)))
    with sf() as s:
        stock_master.sync_from_public_data(s, build_provider("public_data", settings, sf), date(2024, 12, 30))
        res = daily_prices.collect_public_data_prices(s, build_provider("public_data", settings, sf), date(2024, 12, 30))
        assert res["written"] == 1
        row = s.scalar(select(StockPriceDaily))
        assert str(row.close) == "53000.0000" and row.volume == 1000 and str(row.change_rate) == "-0.1900"
        assert s.get(MarketCalendar, (date(2024, 12, 30), "KRX")).is_open

        # KIS 값이 다르면 불일치 기록
        sid = row.stock_id
        daily_prices.upsert_prices(s, [{"isin": "KR7005930003", "trade_date": date(2024, 12, 30),
                                        "close": "53100", "volume": "1000"}],
                                   provider_code="kis", adjusted=False, stock_id_for={"KR7005930003": sid})
        r = daily_prices.cross_validate(s, date(2024, 12, 30))
        assert r == {"compared": 1, "mismatched": 1}
        log = s.scalar(select(DataQualityLog))
        assert log.details["close"] == {"public_data": "53000.0000", "kis": "53100.0000"} and log.resolution

        # 카카오는 개장일에 시세가 없음 → 누락
        missing = daily_prices.find_missing_prices(s, date(2024, 12, 30), date(2024, 12, 30))
        assert [m["short_code"] for m in missing] == ["035720"]


# ── Worker / 스케줄러 ───────────────────────────────────────────
def test_worker_not_configured_fails_without_retry(sf, tmp_path):
    settings = make_settings(tmp_path, public_data_service_key=None)
    with sf() as s:
        job, _ = queue.enqueue(s, "public_data.listed_sync", {"bas_dt": "2024-12-30"}, provider_code="public_data")
    assert run_one(sf, settings) == job.id
    with sf() as s:
        j = s.get(DataCollectionJob, job.id)
        assert j.status == "failed" and "PUBLIC_DATA_SERVICE_KEY" in j.error


@respx.mock
def test_worker_success_records_result(sf, tmp_path):
    settings = make_settings(tmp_path)
    respx.get(f"{PD_BASE}/{EP_LISTED}").mock(return_value=httpx.Response(200, json=_pd(LISTED, 2)))
    with sf() as s:
        job, _ = queue.enqueue(s, "public_data.listed_sync", {"bas_dt": "2024-12-30"}, provider_code="public_data")
    run_one(sf, settings)
    with sf() as s:
        j = s.get(DataCollectionJob, job.id)
        assert j.status == "succeeded" and j.result["created"] == 2


def test_scheduler_fires_once_per_day(sf):
    monday_14 = datetime(2024, 12, 30, 14, 0, tzinfo=KST)
    fired = scheduler_tick(sf, monday_14, make_settings())
    assert set(fired) == {"dart_corp", "kis_master", "kis_holidays", "kis_sectors", "listed", "prices", "nas", "backup_nas",
                          "theme_rule_classify", "theme_ai_classify", "relation_suggest"}
    assert scheduler_tick(sf, monday_14 + timedelta(minutes=1), make_settings()) == []
    saturday_23 = datetime(2025, 1, 4, 23, 40, tzinfo=KST)
    assert set(scheduler_tick(sf, saturday_23, make_settings())) == {"dart_corp", "missing", "nas", "backup_nas", "theme_rule_classify",
                                                    "theme_ai_classify", "relation_suggest", "weekly_report",
                                                    "ai_weekly_story", "telegram_weekly"}


# ── NAS 동기화 ──────────────────────────────────────────────────
def test_nas_sync_uploads_and_marks(sf, tmp_path):
    settings = make_settings(tmp_path, nas_webdav_url="https://nas.example/webdav")
    from app.providers.base import RawPayload
    from app.storage.archive import LocalRawArchive, WebDavClient

    arch = LocalRawArchive(settings, sf)
    oid = arch.save("kis", RawPayload("t", b'{"a":1}', "application/json", as_of=date(2024, 1, 2)))
    stored: dict[str, bytes] = {}

    def handler(req: httpx.Request):
        if req.method == "MKCOL":
            return httpx.Response(405)
        if req.method == "PUT":
            stored[req.url.path] = req.content
            return httpx.Response(201)
        if req.method == "HEAD":
            return httpx.Response(200, headers={"content-length": str(len(stored.get(req.url.path, b"")))})
        return httpx.Response(500)

    dav = WebDavClient(settings, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with sf() as s:
        r = sync_pending_to_nas(s, settings, client=dav)
        assert r["synced"] == 1
        o = s.get(StorageObject, oid)
        assert o.sync_status == "synced"
        assert any(p.endswith(o.relative_path) and "/webdav/finance/raw/kis/t/2024/01/02/" in p for p in stored)
