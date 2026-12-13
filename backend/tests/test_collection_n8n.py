"""데이터 수집을 n8n 이 맡을 때(COLLECTION_SOURCE=n8n) 서버의 외부 API 수집 작업 차단.

- 수집 작업 = 외부 API(KIS·공공데이터·DART·ECOS)를 부르는 작업(JobSpec.provider 가 있는 것)
- 스케줄러는 건너뛰고, 관리자·CLI 는 등록을 거부하며, 이미 대기열에 있던 작업은 Worker 가 API 호출 없이 취소한다
- 분석·점검·리포트·NAS·백업 작업은 그대로 동작한다
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.api.deps import get_session_factory
from app.core.config import Settings, get_settings
from app.core.timeutil import KST
from app.db.models import DataCollectionJob, DataProvider
from app.jobs import queue
from app.jobs.handlers import REGISTRY, collection_blocked, is_collection
from app.jobs.worker import run_one, scheduler_tick
from tests.conftest import make_settings, session_cookie

COLLECTION = {"public_data.listed_sync", "public_data.daily_prices", "kis.master_sync", "kis.daily_prices",
              "kis.index_daily", "kis.holidays", "kis.sector_sync", "kis.market_flows", "kis.investor_flows",
              "dart.corp_code_sync", "dart.business_reports", "dart.financials", "ecos.verify_catalog", "ecos.collect"}


def _n8n(tmp_path) -> Settings:
    return make_settings(tmp_path, collection_source="n8n")


def test_default_is_n8n_and_collection_set():
    assert Settings(_env_file=None).collection_source == "n8n"
    assert {k for k in REGISTRY if is_collection(k)} == COLLECTION
    n8n = Settings(_env_file=None, collection_source="n8n")
    server = Settings(_env_file=None, collection_source="server")
    for k in REGISTRY:
        assert bool(collection_blocked(n8n, k)) == (k in COLLECTION)
        assert collection_blocked(server, k) is None
    # DB 만 읽는 작업은 막지 않는다
    for k in ("analysis.leaders", "quality.accuracy", "quality.missing_scan", "dart.business_reports_reparse",
              "reports.build", "nas.sync", "backup.nas_upload"):
        assert not is_collection(k)


@pytest.mark.db
def test_scheduler_skips_collection_but_runs_analysis(sf, tmp_path):
    mon_1600 = datetime(2026, 12, 7, 16, 0, tzinfo=KST)
    fired = scheduler_tick(sf, mon_1600, _n8n(tmp_path))
    assert "market_summary" in fired and "leaders" in fired and "data_accuracy" in fired
    assert not {"prices", "listed", "kis_master", "kis_market_flows", "kis_stock_flows", "dart_corp"} & set(fired)
    with sf() as s:
        types = {j.job_type for j in s.query(DataCollectionJob)}
    assert not types & COLLECTION
    # 서버 수집으로 돌리면 같은 날 남은 수집 일정을 등록한다
    fired2 = scheduler_tick(sf, mon_1600, make_settings(tmp_path))
    assert "prices" in fired2 and "market_summary" not in fired2


@pytest.mark.db
def test_worker_cancels_queued_collection_job_without_api_call(sf, tmp_path):
    with sf() as s:
        job, _ = queue.enqueue(s, "kis.daily_prices", {"codes": ["005930"]}, provider_code="kis")
        other, _ = queue.enqueue(s, "quality.missing_scan", {})
    assert run_one(sf, _n8n(tmp_path), job_types=["kis.daily_prices"]) == job.id
    with sf() as s:
        j = s.get(DataCollectionJob, job.id)
        assert j.status == "cancelled" and "n8n" in j.error and j.locked_by is None
        prov = s.get(DataProvider, "kis")
        assert prov.last_error_at is None and prov.last_success_at is None  # 외부 호출 흔적 없음
    # 수집이 아닌 작업은 그대로 실행
    assert run_one(sf, _n8n(tmp_path), job_types=["quality.missing_scan"]) == other.id
    with sf() as s:
        assert s.get(DataCollectionJob, other.id).status == "succeeded"


@pytest.mark.db
def test_admin_and_cli_refuse_collection_jobs(sf, tmp_path, monkeypatch):
    settings = _n8n(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    c = TestClient(app)
    h = session_cookie(settings)

    r = c.post("/api/admin/jobs", headers=h, json={"job_type": "public_data.daily_prices"})
    assert r.status_code == 409 and "n8n" in r.json()["detail"]
    assert c.post("/api/admin/jobs", headers=h, json={"job_type": "analysis.leaders"}).json()["created"]

    with sf() as s:  # 예전에 실패한 수집 작업 재실행도 막는다
        old, _ = queue.enqueue(s, "dart.financials", {}, provider_code="dart")
        s.get(DataCollectionJob, old.id).status = "failed"
        s.commit()
    assert c.post(f"/api/admin/jobs/{old.id}/retry", headers=h).status_code == 409

    types = {t["job_type"]: t["blocked"] for t in c.get("/api/admin/job-types", headers=h).json()}
    assert {k for k, v in types.items() if v} == COLLECTION
    sched = c.get("/api/admin/schedule", headers=h).json()
    assert {e["id"] for e in sched if e["blocked"]} >= {"prices", "listed", "dart_financials"}
    assert not any(e["blocked"] for e in sched if e["job_type"] == "analysis.leaders")

    # CLI(enqueue·run-job)도 거부(종료 코드 2, DB 에 닿기 전)
    from app import cli

    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    assert cli.main(["enqueue", "kis.holidays"]) == 2
    assert cli.main(["run-job", "ecos.collect", '{"key":"x","start":"2026","end":"2026"}']) == 2
