from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security import hash_password
from tests.conftest import make_settings

pytestmark = [pytest.mark.mock, pytest.mark.db]


@pytest.fixture
def client(sf, tmp_path):
    from app.api.main import create_app

    settings = make_settings(tmp_path, admin_password_hash=SecretStr(hash_password("very-long-password")),
                             kis_app_key=None)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    return TestClient(app)


def _login(client) -> dict:
    r = client.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health(client, sf):
    from app.api.deps import get_db

    def _db():
        s = sf()
        try:
            yield s
        finally:
            s.close()

    client.app.dependency_overrides[get_db] = _db
    assert client.get("/api/health").json()["status"] == "ok"


def test_admin_requires_auth(client):
    assert client.get("/api/admin/providers").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "x"}).status_code == 401


def test_providers_masked_and_test_not_configured(client):
    h = _login(client)
    data = client.get("/api/admin/providers", headers=h).json()
    by = {p["code"]: p for p in data}
    assert set(by) == {"kis", "public_data", "dart", "ecos"}
    assert by["kis"]["configured"] is False
    dart_cred = by["dart"]["credentials"][0]
    assert dart_cred["configured"] and dart_cred["masked"] == "DART********"
    assert "DARTKEY1234567890ABCDEF" not in str(data)
    r = client.post("/api/admin/providers/kis/test", headers=h).json()
    assert r["status"] == "not_configured"
    after = {p["code"]: p for p in client.get("/api/admin/providers", headers=h).json()}
    assert after["kis"]["auth_status"] == "not_configured"


def test_jobs_create_and_reject_unknown(client):
    h = _login(client)
    assert client.post("/api/admin/jobs", headers=h, json={"job_type": "rm -rf"}).status_code == 400
    r = client.post("/api/admin/jobs", headers=h, json={"job_type": "nas.sync", "dedupe_key": "x"}).json()
    assert r["created"] is True
    r2 = client.post("/api/admin/jobs", headers=h, json={"job_type": "nas.sync", "dedupe_key": "x"}).json()
    assert r2["created"] is False
    jid = r["job"]["id"]
    assert client.post(f"/api/admin/jobs/{jid}/cancel", headers=h).json()["status"] == "cancelled"
    assert client.post(f"/api/admin/jobs/{jid}/retry", headers=h).json()["status"] == "queued"
    listing = client.get("/api/admin/jobs", headers=h).json()
    assert listing["counts"]["queued"] == 1


def test_licenses_default_unverified_and_patch(client):
    h = _login(client)
    rows = client.get("/api/admin/licenses", headers=h).json()
    assert rows and all(r["ai_transfer"] == "unverified" and r["public_web"] == "unverified" for r in rows)
    r = client.patch(f"/api/admin/licenses/{rows[0]['id']}", headers=h, json={"personal_use": "allowed"}).json()
    assert r["personal_use"] == "allowed" and r["verified_by"] == "admin"
    assert client.patch(f"/api/admin/licenses/{rows[0]['id']}", headers=h,
                        json={"personal_use": "maybe"}).status_code == 422


def test_schedule_validation(client):
    h = _login(client)
    sched = client.get("/api/admin/schedule", headers=h).json()
    assert any(e["id"] == "prices" for e in sched)
    bad = [{"id": "x", "time": "25:00", "job_type": "nas.sync"}]
    assert client.put("/api/admin/schedule", headers=h, json=bad).status_code == 422
    ok = [{"id": "x", "time": "03:00", "days": "daily", "job_type": "nas.sync"}]
    assert client.put("/api/admin/schedule", headers=h, json=ok).json()[0]["id"] == "x"


def test_misc_admin_endpoints(client):
    h = _login(client)
    for path in ("/api/admin/usage", "/api/admin/stocks", "/api/admin/stocks/summary", "/api/admin/quality",
                 "/api/admin/storage", "/api/admin/job-types", "/api/admin/economic/catalog",
                 "/api/admin/collection-errors"):
        assert client.get(path, headers=h).status_code == 200, path
