"""관리자 화면 인증키 입력(암호화 저장) 테스트."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select, text

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security import hash_password
from app.db.models import CredentialAuditLog, ProviderAuthToken, ProviderCredential
from app.services.credentials import effective_settings, set_credentials
from app.services.provider_runtime import build_provider
from tests.conftest import make_settings

pytestmark = [pytest.mark.mock, pytest.mark.db]

ENC_KEY = Fernet.generate_key().decode()
PLAIN = "SCREEN-ENTERED-DART-KEY-0123456789"


def _settings(tmp_path, **kw):
    base = dict(admin_password_hash=SecretStr(hash_password("very-long-password")),
                credential_encryption_key=SecretStr(ENC_KEY),
                dart_api_key=None, kis_app_key=None, kis_app_secret=None)
    base.update(kw)
    return make_settings(tmp_path, **base)


@pytest.fixture
def client_factory(sf):
    def make(settings):
        from app.api.main import create_app

        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_session_factory] = lambda: sf
        c = TestClient(app)
        tok = c.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"}).json()
        c.headers["Authorization"] = f"Bearer {tok['access_token']}"
        return c
    return make


def _dart(providers):
    return next(p for p in providers if p["code"] == "dart")


def test_put_encrypts_masks_and_audits(sf, tmp_path, client_factory):
    c = client_factory(_settings(tmp_path))
    r = c.put("/api/admin/providers/dart/credentials", json={"values": {"dart_api_key": PLAIN}})
    assert r.status_code == 200, r.text
    assert PLAIN not in r.text
    cred = r.json()["credentials"][0]
    assert cred["source"] == "db" and cred["masked"] == "SCRE********" and r.json()["configured"]

    # DB 에 평문이 없다
    with sf() as s:
        dump = s.execute(text("select ciphertext from provider_credentials")).scalar()
        assert PLAIN not in dump
        assert Fernet(ENC_KEY.encode()).decrypt(dump.encode()).decode() == PLAIN
        audit = s.scalars(select(CredentialAuditLog)).all()
        assert [(a.name, a.action, a.actor) for a in audit] == [("dart_api_key", "set", "admin")]
        assert all(PLAIN not in str(a.__dict__) for a in audit)

    # 목록 응답에도 평문 없음
    lst = c.get("/api/admin/providers")
    assert PLAIN not in lst.text and _dart(lst.json())["configured"]

    # 삭제
    d = c.delete("/api/admin/providers/dart/credentials/dart_api_key")
    assert d.status_code == 200 and d.json()["configured"] is False
    assert c.delete("/api/admin/providers/dart/credentials/dart_api_key").status_code == 404


def test_validation(sf, tmp_path, client_factory):
    c = client_factory(_settings(tmp_path))
    assert c.put("/api/admin/providers/dart/credentials", json={"values": {"kis_app_key": "x" * 20}}).status_code == 400
    assert c.put("/api/admin/providers/dart/credentials", json={"values": {"dart_api_key": "a b"}}).status_code == 400
    assert c.put("/api/admin/providers/dart/credentials", json={"values": {"dart_api_key": ""}}).status_code == 400
    assert c.put("/api/admin/providers/kis/credentials",
                 json={"values": {"kis_environment": "live"}}).status_code == 400
    ok = c.put("/api/admin/providers/kis/credentials", json={"values": {"kis_environment": "demo"}})
    assert ok.status_code == 200
    env = next(x for x in ok.json()["credentials"] if x["name"] == "kis_environment")
    assert env["masked"] == "demo" and env["source"] == "db"


def test_requires_encryption_key(sf, tmp_path, client_factory):
    c = client_factory(_settings(tmp_path, credential_encryption_key=None))
    r = c.put("/api/admin/providers/dart/credentials", json={"values": {"dart_api_key": PLAIN}})
    assert r.status_code == 503 and "CREDENTIAL_ENCRYPTION_KEY" in r.json()["detail"]
    assert _dart(c.get("/api/admin/providers").json())["credential_store_ready"] is False


def test_env_takes_precedence(sf, tmp_path):
    settings = _settings(tmp_path, dart_api_key=SecretStr("ENV-DART-KEY-123456"))
    with sf() as s:
        set_credentials(s, settings, "dart", {"dart_api_key": PLAIN}, "admin")
        eff = effective_settings(settings, s)
    assert eff.dart_api_key.get_secret_value() == "ENV-DART-KEY-123456"


def test_wrong_master_key_ignores_stored_values(sf, tmp_path):
    with sf() as s:
        set_credentials(s, _settings(tmp_path), "dart", {"dart_api_key": PLAIN}, "admin")
        other = _settings(tmp_path, credential_encryption_key=SecretStr(Fernet.generate_key().decode()))
        assert effective_settings(other, s).dart_api_key is None


def test_key_change_invalidates_kis_token(sf, tmp_path):
    settings = _settings(tmp_path)
    with sf() as s:
        s.add(ProviderAuthToken(provider_code="kis", environment="real", access_token="old",
                                expires_at=datetime.now(timezone.utc) + timedelta(hours=5),
                                issued_at=datetime.now(timezone.utc)))
        s.commit()
        set_credentials(s, settings, "kis", {"kis_app_key": "NEW-APP-KEY-123456"}, "admin")
        assert s.scalar(select(ProviderAuthToken)) is None
        assert s.get(ProviderCredential, "kis_app_key") is not None


@respx.mock
def test_provider_uses_screen_key_without_restart(sf, tmp_path):
    """화면에서 저장한 키가 다음 Provider 생성(=다음 작업)부터 실제 요청에 쓰이고, 오류 메시지에는 가려진다."""
    settings = _settings(tmp_path)
    route = respx.get("https://opendart.fss.or.kr/api/company.json").mock(return_value=httpx.Response(
        200, json={"status": "010", "message": f"등록되지 않은 키입니다 {PLAIN}"}))
    assert build_provider("dart", settings, sf).test_connection().status == "not_configured"
    with sf() as s:
        set_credentials(s, settings, "dart", {"dart_api_key": PLAIN}, "admin")
    r = build_provider("dart", settings, sf, archive=False).test_connection()
    assert route.calls[0].request.url.params["crtfc_key"] == PLAIN
    assert r.status == "auth_failed" and PLAIN not in r.message
