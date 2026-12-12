"""누니 ID(카카오) 로그인과 관리자 권한 테스트 (Mock: 누니 ID 서버는 가짜 fetch 로 대체).

- 비로그인 → 관리자 API 401, 일반 회원 → 403, 관리자(knhanul@naver.com 계정의 누니 회원 ID) → 200
- 예전 아이디/비밀번호 로그인 경로는 410 으로 막혀 있음
- 로그인 시작 → 누니 ID 로 리다이렉트, 콜백 → id_token 검증 → 세션 쿠키
"""

from __future__ import annotations

import base64
import json
import time
import urllib.parse

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core import nuni_auth
from app.core.config import get_settings
from app.core.session import admin_emails, is_admin, issue_session, read_session
from tests.conftest import ADMIN_SUB, USER_SUB, make_settings, session_cookie

pytestmark = [pytest.mark.mock]

ISS = "https://id.test.example"
CID = "nuni-finance-web"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _jwk() -> dict:
    n = KEY.public_key().public_numbers()
    return {"kty": "RSA", "kid": "k1", "alg": "RS256",
            "n": _b64u(n.n.to_bytes((n.n.bit_length() + 7) // 8, "big")), "e": _b64u(n.e.to_bytes(3, "big"))}


def _id_token(**claims) -> str:
    now = int(time.time())
    p = {"iss": ISS, "sub": ADMIN_SUB, "aud": CID, "azp": CID, "iat": now, "exp": now + 300,
         "brand_id": "nuni", "nickname": "승희"}
    p.update(claims)
    h = _b64u(json.dumps({"alg": "RS256", "kid": "k1"}).encode())
    b = _b64u(json.dumps(p).encode())
    sig = KEY.sign(f"{h}.{b}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{b}.{_b64u(sig)}"


def _settings(tmp_path, **kw):
    base = dict(nuni_id_issuer=ISS, nuni_id_client_id=CID, nuni_id_client_secret=SecretStr("client-secret-for-test"),
                nuni_id_redirect_uri="http://testserver/api/auth/nuni/callback",
                nuni_id_post_logout_uri="http://testserver/", cookie_secure=False,
                public_origin="http://testserver")
    base.update(kw)
    return make_settings(tmp_path, **base)


class FakeIdp:
    """누니 ID 의 discovery·JWKS·토큰 엔드포인트 흉내."""

    def __init__(self):
        self.id_token_claims: dict = {}
        self.nonce: str | None = None
        self.calls: list[str] = []

    def __call__(self, url, data=None, headers=None, timeout=10):
        self.calls.append(url)
        if url.endswith("/.well-known/openid-configuration"):
            return 200, {"issuer": ISS, "authorization_endpoint": ISS + "/oauth/authorize",
                         "token_endpoint": ISS + "/oauth/token", "jwks_uri": ISS + "/jwks",
                         "end_session_endpoint": ISS + "/oauth/logout", "revocation_endpoint": ISS + "/oauth/revoke"}
        if url.endswith("/jwks"):
            return 200, {"keys": [_jwk()]}
        if url.endswith("/oauth/token"):
            assert headers and headers["Authorization"].startswith("Basic ")
            form = urllib.parse.parse_qs(data.decode())
            assert form["grant_type"] == ["authorization_code"] and form["code_verifier"][0]
            return 200, {"id_token": _id_token(nonce=self.nonce, **self.id_token_claims), "access_token": "at"}
        if url.endswith("/oauth/revoke"):
            return 200, {}
        return 404, {}


@pytest.fixture
def app_factory(monkeypatch):
    def make(settings, idp: FakeIdp | None = None):
        from app.api.main import create_app

        if idp is not None:
            monkeypatch.setattr(nuni_auth, "get_client", lambda s: nuni_auth.Client(s, fetch=idp))
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        return TestClient(app, follow_redirects=False)
    return make


# ── 권한 판별 단위 테스트 ──────────────────────────────────
def test_admin_email_normalization(tmp_path):
    s = make_settings(tmp_path, admin_emails="  KnHanul@Naver.com , , @bad, nobody ", admin_nuni_subs="")
    assert admin_emails(s) == {"knhanul@naver.com"}
    assert is_admin(s, USER_SUB, " KNHANUL@naver.COM ")
    assert not is_admin(s, USER_SUB, "other@naver.com")
    assert not is_admin(s, USER_SUB, "")
    assert not is_admin(s, USER_SUB, None)
    empty = make_settings(tmp_path, admin_emails=" , ", admin_nuni_subs="")
    assert admin_emails(empty) == set() and not is_admin(empty, ADMIN_SUB, "")


def test_admin_sub_list(tmp_path):
    s = make_settings(tmp_path, admin_emails="", admin_nuni_subs=f" {ADMIN_SUB.upper()} ,not-a-uuid")
    assert is_admin(s, ADMIN_SUB, None) and not is_admin(s, USER_SUB, None)


def test_session_token_tamper_and_expiry(tmp_path):
    s = make_settings(tmp_path)
    t = issue_session(s, ADMIN_SUB, "승희")
    assert read_session(s, t)["sub"] == ADMIN_SUB
    body, sig = t.split(".")
    assert read_session(s, body + "." + sig[:-2] + "AA") is None
    assert read_session(s, issue_session(s, ADMIN_SUB, ttl_seconds=-1)) is None
    other = make_settings(tmp_path, secret_key=SecretStr("another-secret-key-value-xxxxxxxx"))
    assert read_session(other, t) is None


# ── API 권한 ────────────────────────────────────────────────
def test_admin_api_401_403_200(tmp_path, app_factory):
    s = _settings(tmp_path)
    c = app_factory(s)
    # 비로그인 → 401
    assert c.get("/api/admin/licenses").status_code == 401
    assert c.get("/api/auth/me").json() == {"logged_in": False, "is_admin": False}
    # 일반 회원 → 403
    assert c.get("/api/admin/licenses", headers=session_cookie(s, USER_SUB)).status_code == 403
    me = c.get("/api/auth/me", headers=session_cookie(s, USER_SUB)).json()
    assert me["logged_in"] and me["is_admin"] is False and me["sub"] == USER_SUB
    # 관리자 → 인증 통과(DB 없이 확인 가능한 GET: 403/401 이 아니어야 함)
    me = c.get("/api/auth/me", headers=session_cookie(s, ADMIN_SUB)).json()
    assert me["is_admin"] is True
    # 검증된 이메일 knhanul@naver.com 으로 들어온 경우도 관리자
    s2 = _settings(tmp_path, admin_nuni_subs="")
    c2 = app_factory(s2)
    assert c2.get("/api/auth/me", headers=session_cookie(s2, USER_SUB, "knhanul@naver.com")).json()["is_admin"]
    assert not c2.get("/api/auth/me", headers=session_cookie(s2, USER_SUB, "x@naver.com")).json()["is_admin"]
    # 위조 쿠키 → 401
    assert c.get("/api/admin/licenses", headers={"Cookie": "fin_session=abc.def"}).status_code == 401


def test_admin_post_rejects_foreign_origin(tmp_path, app_factory):
    s = _settings(tmp_path)
    c = app_factory(s)
    h = {**session_cookie(s, ADMIN_SUB), "Origin": "https://evil.example"}
    assert c.post("/api/admin/jobs", headers=h, json={"job_type": "nas.sync"}).status_code == 403
    h_user = {**session_cookie(s, USER_SUB), "Origin": "http://testserver"}
    assert c.post("/api/admin/jobs", headers=h_user, json={"job_type": "nas.sync"}).status_code == 403


def test_password_login_removed(tmp_path, app_factory):
    c = app_factory(_settings(tmp_path))
    r = c.post("/api/auth/login", json={"username": "admin", "password": "very-long-password"})
    assert r.status_code == 410
    assert "access_token" not in r.text


# ── 로그인 흐름 ─────────────────────────────────────────────
def _login(c, idp, next_path="/admin"):
    r = c.get(f"/api/auth/nuni/login?next={urllib.parse.quote(next_path)}")
    assert r.status_code == 303
    loc = urllib.parse.urlparse(r.headers["location"])
    q = urllib.parse.parse_qs(loc.query)
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == ISS + "/oauth/authorize"
    assert q["client_id"] == [CID] and q["code_challenge_method"] == ["S256"] and q["idp_hint"] == ["kakao"]
    idp.nonce = q["nonce"][0]
    return c.get(f"/api/auth/nuni/callback?code=abc&state={q['state'][0]}")


def test_login_flow_admin(tmp_path, app_factory):
    idp = FakeIdp()
    c = app_factory(_settings(tmp_path), idp)
    r = _login(c, idp)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert c.cookies.get("fin_session")
    me = c.get("/api/auth/me").json()
    assert me == {"logged_in": True, "sub": ADMIN_SUB, "nickname": "승희", "is_admin": True}
    assert ISS + "/oauth/revoke" not in idp.calls  # refresh token 없음 → 폐기 호출 없음
    out = c.post("/api/auth/logout").json()
    assert out["redirect"].startswith(ISS + "/oauth/logout?")
    assert c.get("/api/auth/me").json()["logged_in"] is False


def test_login_flow_regular_user_is_not_admin(tmp_path, app_factory):
    idp = FakeIdp()
    idp.id_token_claims = {"sub": USER_SUB, "nickname": "손님"}
    c = app_factory(_settings(tmp_path), idp)
    r = _login(c, idp, "/")
    assert r.status_code == 303 and r.headers["location"] == "/"
    assert c.get("/api/auth/me").json()["is_admin"] is False
    assert c.get("/api/admin/licenses").status_code == 403


def test_login_rejects_bad_state_brand_and_open_redirect(tmp_path, app_factory):
    idp = FakeIdp()
    c = app_factory(_settings(tmp_path), idp)
    c.get("/api/auth/nuni/login")
    r = c.get("/api/auth/nuni/callback?code=abc&state=wrong")
    assert r.status_code == 303 and r.headers["location"].startswith("/login?error=state")
    assert not c.cookies.get("fin_session")
    # 다른 브랜드 토큰 거부
    idp.id_token_claims = {"brand_id": "other"}
    r = _login(c, idp)
    assert r.headers["location"].startswith("/login?error=token")
    # 외부 주소로 돌려보내기 거부
    idp.id_token_claims = {}
    r = _login(c, idp, "//evil.example/x")
    assert r.headers["location"] == "/"


def test_login_not_configured(tmp_path, app_factory):
    c = app_factory(make_settings(tmp_path, cookie_secure=False))
    r = c.get("/api/auth/nuni/login")
    assert r.status_code == 303 and "not_configured" in r.headers["location"]
