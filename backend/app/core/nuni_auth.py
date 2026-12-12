"""누니 ID(id.nuni.co.kr) OIDC 로그인 클라이언트.

- 카카오 로그인은 누니 ID 가 맡는다. 이 서비스는 누니 ID 의 OIDC 클라이언트(`nuni-finance-web`)일 뿐이다.
- 흐름: Authorization Code + PKCE(S256) + state + nonce → 토큰 교환 → id_token(RS256)을 JWKS 로 검증.
- moa·rent(누니 임대관리)와 같은 검증 방식이다(rent 의 app/nuni_auth.py 를 FastAPI 설정에 맞게 옮김).
- 토큰·시크릿은 로그에 남기지 않는다. refresh token 은 쓰지 않으므로 받자마자 폐기한다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from app.core.config import Settings

# 누니 회원 ID(sub)는 UUID 형식이다.
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class NuniError(Exception):
    """누니 ID 연동 오류. code 는 화면 안내용 짧은 코드, detail 은 서버 로그용(비밀값 없음)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code = code
        self.detail = detail


def configured(settings: Settings) -> bool:
    """클라이언트 ID·시크릿·redirect URI 가 모두 있어야 로그인을 연다."""
    return bool(settings.nuni_id_issuer and settings.nuni_id_client_id and settings.nuni_id_client_secret
                and settings.nuni_id_redirect_uri)


def _secret(settings: Settings) -> str:
    return settings.nuni_id_client_secret.get_secret_value() if settings.nuni_id_client_secret else ""


# ── 로그인 진행 중 상태(state·nonce·PKCE verifier) 를 담는 서명 쿠키 ─────────
def _flow_key(settings: Settings) -> bytes:
    base = settings.secret_key.get_secret_value() if settings.secret_key else _secret(settings)
    return hashlib.sha256(b"finance-oidc-flow:" + base.encode()).digest()


def sign_flow(obj: dict[str, Any], settings: Settings) -> str:
    p = b64u(json.dumps(obj, separators=(",", ":")).encode())
    sig = b64u(hmac.new(_flow_key(settings), b"flow:" + p.encode(), hashlib.sha256).digest())
    return f"{p}.{sig}"


def read_flow(value: str | None, settings: Settings) -> dict[str, Any] | None:
    try:
        p, s = str(value or "").split(".")
        expected = b64u(hmac.new(_flow_key(settings), b"flow:" + p.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(s, expected):
            return None
        o = json.loads(unb64u(p))
        return o if o.get("exp", 0) > time.time() else None
    except Exception:
        return None


Fetch = Callable[..., tuple[int, dict]]


def http_json(url: str, data: bytes | None = None, headers: dict | None = None, timeout: int = 10) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:  # 네트워크 오류 — 예외 이름만 남긴다
        raise NuniError("nuni_unavailable", type(e).__name__) from None


class Client:
    """누니 ID OIDC 클라이언트. discovery·JWKS 는 메모리에 캐시한다."""

    def __init__(self, settings: Settings, fetch: Fetch = http_json):
        self.s = settings
        self.issuer = settings.nuni_id_issuer.rstrip("/")
        self.fetch = fetch
        self._d: dict | None = None
        self._dt = 0.0
        self._jwks: dict[str, Any] = {}
        self._jt = 0.0

    def discovery(self) -> dict:
        if self._d and time.time() - self._dt < 3600:
            return self._d
        st, d = self.fetch(self.issuer + "/.well-known/openid-configuration")
        if st != 200 or not d.get("authorization_endpoint") or d.get("issuer") != self.issuer:
            raise NuniError("nuni_unavailable", "discovery")
        self._d, self._dt = d, time.time()
        return d

    def _key_for(self, kid: str | None):
        stale = time.time() - self._jt
        if not self._jwks or (kid not in self._jwks and stale > 60) or stale > 600:
            st, j = self.fetch(self.discovery()["jwks_uri"])
            if st != 200:
                raise NuniError("token", "jwks")
            self._jwks = {
                k["kid"]: rsa.RSAPublicNumbers(int.from_bytes(unb64u(k["e"]), "big"),
                                               int.from_bytes(unb64u(k["n"]), "big")).public_key()
                for k in j.get("keys", []) if k.get("kty") == "RSA" and k.get("kid")
            }
            self._jt = time.time()
        return self._jwks.get(kid or "")

    def verify_id_token(self, tok: str, nonce: str | None = None, access_token: str | None = None) -> dict:
        """서명·발급자·대상·만료·nonce·브랜드를 모두 확인하고 필요한 값만 돌려준다."""
        parts = str(tok or "").split(".")
        if len(parts) != 3:
            raise NuniError("token", "malformed")
        try:
            h = json.loads(unb64u(parts[0]))
            p = json.loads(unb64u(parts[1]))
            sig = unb64u(parts[2])
        except Exception:
            raise NuniError("token", "malformed") from None
        if h.get("alg") != "RS256":
            raise NuniError("token", "alg")
        key = self._key_for(h.get("kid"))
        if not key:
            raise NuniError("token", "kid")
        try:
            key.verify(sig, f"{parts[0]}.{parts[1]}".encode(), padding.PKCS1v15(), hashes.SHA256())
        except Exception:
            raise NuniError("token", "signature") from None
        now = time.time()
        cid = self.s.nuni_id_client_id
        if p.get("iss") != self.issuer:
            raise NuniError("token", "iss")
        aud = p.get("aud") if isinstance(p.get("aud"), list) else [p.get("aud")]
        if cid not in aud or (len(aud) > 1 and p.get("azp") != cid):
            raise NuniError("token", "aud")
        if not isinstance(p.get("exp"), (int, float)) or p["exp"] + 60 < now:
            raise NuniError("token", "expired")
        if isinstance(p.get("iat"), (int, float)) and p["iat"] - 60 > now:
            raise NuniError("token", "iat")
        if nonce is not None and (not p.get("nonce") or p["nonce"] != nonce):
            raise NuniError("token", "nonce")
        if not UUID_RE.match(str(p.get("sub", "")).lower()):
            raise NuniError("token", "sub")
        if p.get("brand_id") != self.s.nuni_id_brand:
            raise NuniError("token", "brand")
        at_hash = b64u(hashlib.sha256(access_token.encode()).digest()[:16]) if access_token else None
        if at_hash and p.get("at_hash") and p["at_hash"] != at_hash:
            raise NuniError("token", "at_hash")
        nick = next((str(p[k]).strip()[:40] for k in ("nickname", "preferred_username")
                     if isinstance(p.get(k), str) and p[k].strip()), None)
        # 누니 ID 는 현재 이메일을 보내지 않는다(개인정보 최소화 설계). 나중에 검증된 email 이 오면 그대로 쓴다.
        email = p.get("email") if isinstance(p.get("email"), str) and p.get("email_verified") is True else None
        return {"sub": str(p["sub"]).lower(), "nickname": nick, "email": email}

    def authorize_url(self, state: str, nonce: str, verifier: str, force_login: bool = False) -> str:
        q = {
            "response_type": "code", "client_id": self.s.nuni_id_client_id,
            "redirect_uri": self.s.nuni_id_redirect_uri, "scope": "openid", "state": state, "nonce": nonce,
            "code_challenge": b64u(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256",
        }
        if self.s.nuni_id_idp_hint:
            q["idp_hint"] = self.s.nuni_id_idp_hint  # 누니 ID 화면에서 바로 카카오로 보낸다
        if force_login:
            q["prompt"] = "login"
        return self.discovery()["authorization_endpoint"] + "?" + urllib.parse.urlencode(q)

    def _basic(self) -> dict:
        cid = urllib.parse.quote(self.s.nuni_id_client_id, safe="")
        sec = urllib.parse.quote(_secret(self.s), safe="")
        basic = base64.b64encode(f"{cid}:{sec}".encode()).decode()
        return {"Content-Type": "application/x-www-form-urlencoded", "Authorization": "Basic " + basic}

    def exchange(self, code: str, verifier: str, nonce: str) -> dict:
        d = self.discovery()
        hdr = self._basic()
        body = urllib.parse.urlencode({"grant_type": "authorization_code", "code": code,
                                       "redirect_uri": self.s.nuni_id_redirect_uri, "code_verifier": verifier}).encode()
        st, t = self.fetch(d["token_endpoint"], body, hdr)
        if st != 200 or not t.get("id_token"):
            raise NuniError("token", f"HTTP {st} {str(t.get('error', ''))[:40]}")
        claims = self.verify_id_token(t["id_token"], nonce, t.get("access_token"))
        if t.get("refresh_token"):  # refresh token 은 쓰지 않음 → 바로 폐기
            try:
                self.fetch(d.get("revocation_endpoint") or self.issuer + "/oauth/revoke",
                           urllib.parse.urlencode({"token": t["refresh_token"],
                                                   "token_type_hint": "refresh_token"}).encode(), hdr)
            except Exception:
                pass
        claims["id_token"] = t["id_token"]
        return claims

    def end_session_url(self, id_token_hint: str | None) -> str | None:
        d = self.discovery()
        if not d.get("end_session_endpoint"):
            return None
        q = {"client_id": self.s.nuni_id_client_id, "post_logout_redirect_uri": self.s.nuni_id_post_logout_uri}
        if id_token_hint:
            q["id_token_hint"] = id_token_hint
        return d["end_session_endpoint"] + "?" + urllib.parse.urlencode(q)


# 프로세스당 하나만 만든다(설정이 바뀌면 다시 만든다).
_client: Client | None = None
_client_key: tuple | None = None


def get_client(settings: Settings) -> Client:
    global _client, _client_key
    key = (settings.nuni_id_issuer, settings.nuni_id_client_id, settings.nuni_id_redirect_uri, id(settings))
    if _client is None or _client_key != key:
        _client, _client_key = Client(settings), key
    return _client
