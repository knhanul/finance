"""n8n 등 외부 스케줄러 전용 작업 등록 API (POST /api/scheduler/jobs, X-Scheduler-Token)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import DataCollectionJob
from tests.conftest import make_settings

TOKEN = "scheduler-test-token-0123456789abcdef"
URL = "/api/scheduler/jobs"


def _client(sf, settings) -> TestClient:
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    return TestClient(app)


@pytest.mark.db
def test_disabled_when_token_not_configured(sf, tmp_path):
    c = _client(sf, make_settings(tmp_path))
    r = c.post(URL, headers={"X-Scheduler-Token": TOKEN}, json={"job_type": "quality.missing_scan"})
    assert r.status_code == 503


@pytest.mark.db
@pytest.mark.parametrize("headers", [{}, {"X-Scheduler-Token": ""}, {"X-Scheduler-Token": "wrong-token"}])
def test_rejects_missing_or_wrong_token(sf, tmp_path, headers):
    c = _client(sf, make_settings(tmp_path, scheduler_api_token=SecretStr(TOKEN)))
    r = c.post(URL, headers=headers, json={"job_type": "quality.missing_scan"})
    assert r.status_code == 401
    with sf() as s:
        assert s.query(DataCollectionJob).count() == 0


@pytest.mark.db
def test_valid_token_enqueues_allowed_job(sf, tmp_path):
    c = _client(sf, make_settings(tmp_path, scheduler_api_token=SecretStr(TOKEN)))
    r = c.post(URL, headers={"X-Scheduler-Token": TOKEN},
               json={"job_type": "quality.missing_scan", "params": {}, "dedupe_key": "n8n:test:1"})
    assert r.status_code == 200
    body = r.json()
    assert body["created"] is True
    assert body["job"]["job_type"] == "quality.missing_scan"
    assert body["job"]["created_by"] == "scheduler:n8n"
    with sf() as s:
        job = s.get(DataCollectionJob, body["job"]["id"])
        assert job is not None and job.status == "queued" and job.dedupe_key == "n8n:test:1"

    # 같은 dedupe_key 의 활성 작업이 있으면 새로 만들지 않는다
    again = c.post(URL, headers={"X-Scheduler-Token": TOKEN},
                   json={"job_type": "quality.missing_scan", "dedupe_key": "n8n:test:1"}).json()
    assert again["created"] is False and again["job"]["id"] == body["job"]["id"]


@pytest.mark.db
def test_valid_token_enqueues_nas_sync_with_params(sf, tmp_path):
    c = _client(sf, make_settings(tmp_path, scheduler_api_token=SecretStr(TOKEN)))
    r = c.post(URL, headers={"X-Scheduler-Token": TOKEN}, json={"job_type": "nas.sync", "params": {"limit": 20000}})
    assert r.status_code == 200 and r.json()["job"]["params"] == {"limit": 20000}


@pytest.mark.db
def test_rejects_unknown_job_type(sf, tmp_path):
    c = _client(sf, make_settings(tmp_path, scheduler_api_token=SecretStr(TOKEN)))
    r = c.post(URL, headers={"X-Scheduler-Token": TOKEN}, json={"job_type": "no.such_job"})
    assert r.status_code == 400
    with sf() as s:
        assert s.query(DataCollectionJob).count() == 0


@pytest.mark.db
def test_admin_session_alone_is_not_accepted(sf, tmp_path):
    from tests.conftest import session_cookie

    settings = make_settings(tmp_path, scheduler_api_token=SecretStr(TOKEN))
    c = _client(sf, settings)
    r = c.post(URL, headers=session_cookie(settings), json={"job_type": "quality.missing_scan"})
    assert r.status_code == 401
