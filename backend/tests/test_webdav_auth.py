"""NAS WebDAV Basic/Digest 인증 협상 테스트(MockTransport, DB 불필요)."""

from __future__ import annotations

import base64
import io

import httpx
from pydantic import SecretStr

from app.storage.archive import WebDavClient
from tests.conftest import make_settings

DIGEST_CHALLENGE = 'Digest realm="iptime", nonce="abc123", qop="auth", algorithm=MD5'


def _settings(tmp_path):
    return make_settings(tmp_path, nas_webdav_url="http://nas.test:9800/dav/VOL1/Nuni-service",
                         nas_webdav_username="u", nas_webdav_password=SecretStr("p"),
                         nas_verify_tls=False)


def test_digest_challenge_then_authenticated_propfind(tmp_path):
    seen: list[str | None] = []

    def handler(req: httpx.Request):
        auth = req.headers.get("authorization")
        seen.append(auth)
        if auth and auth.startswith("Digest ") and 'username="u"' in auth and "response=" in auth:
            return httpx.Response(207)
        return httpx.Response(401, headers={"WWW-Authenticate": DIGEST_CHALLENGE})

    dav = WebDavClient(_settings(tmp_path))
    dav.client = httpx.Client(transport=httpx.MockTransport(handler), auth=dav.auth)
    assert dav.ping() == {"ok": True, "status": 207}
    assert seen[0] is None and seen[1].startswith("Digest ")
    assert dav.auth.scheme == "digest"
    # 이후 요청은 저장된 챌린지로 처음부터 Digest 헤더를 보낸다
    assert dav.ping() == {"ok": True, "status": 207}
    assert seen[2].startswith("Digest ")


def test_basic_challenge_then_basic_auth(tmp_path):
    seen: list[str | None] = []
    expected = "Basic " + base64.b64encode(b"u:p").decode()

    def handler(req: httpx.Request):
        auth = req.headers.get("authorization")
        seen.append(auth)
        if auth == expected:
            return httpx.Response(207)
        return httpx.Response(401, headers={"WWW-Authenticate": 'Basic realm="nas"'})

    dav = WebDavClient(_settings(tmp_path))
    dav.client = httpx.Client(transport=httpx.MockTransport(handler), auth=dav.auth)
    assert dav.ping() == {"ok": True, "status": 207}
    assert seen == [None, expected]
    assert dav.ping()["ok"]
    assert seen[2] == expected


def test_digest_put_and_stream_upload(tmp_path):
    stored: dict[str, bytes] = {}
    unauth_with_body = 0

    def handler(req: httpx.Request):
        nonlocal unauth_with_body
        auth = req.headers.get("authorization") or ""
        if not auth.startswith("Digest "):
            if req.method == "PUT":
                unauth_with_body += 1
            return httpx.Response(401, headers={"WWW-Authenticate": DIGEST_CHALLENGE})
        if req.method == "MKCOL":
            return httpx.Response(405)
        if req.method == "PUT":
            stored[req.url.path] = req.read()
            return httpx.Response(201)
        if req.method == "PROPFIND":
            return httpx.Response(207)
        return httpx.Response(500)

    dav = WebDavClient(_settings(tmp_path))
    dav.client = httpx.Client(transport=httpx.MockTransport(handler), auth=dav.auth)
    dav.put("raw/a.json.gz", b"hello")
    assert stored["/dav/VOL1/Nuni-service/finance/raw/a.json.gz"] == b"hello"

    dav2 = WebDavClient(_settings(tmp_path))
    dav2.client = httpx.Client(transport=httpx.MockTransport(handler), auth=dav2.auth)
    payload = b"B" * 3000
    dav2.put_stream("backups/x.dump", io.BytesIO(payload), len(payload))
    assert stored["/dav/VOL1/Nuni-service/finance/backups/x.dump"] == payload
    assert unauth_with_body == 0
