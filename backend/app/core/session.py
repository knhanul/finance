"""로그인 세션 쿠키와 관리자 권한 판별.

- 세션은 서버 DB 없이 SECRET_KEY 로 서명한 쿠키(`fin_session`, HttpOnly·Secure·SameSite=Lax)로 유지한다.
- 쿠키에는 누니 회원 ID(sub)·닉네임·(있다면) 검증된 이메일과 만료 시각만 담는다.
- 관리자 여부는 쿠키에 저장하지 않고 요청마다 .env 의 ADMIN_EMAILS / ADMIN_NUNI_SUBS 로 다시 판정한다.
  → 목록에서 빼면 기존 로그인도 즉시 관리자 권한을 잃는다.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any

from app.core.config import Settings

SESSION_COOKIE = "fin_session"   # 로그인 세션
IDT_COOKIE = "fin_idt"           # 로그아웃 시 누니 ID 에 넘길 id_token_hint
FLOW_COOKIE = "fin_oidc"         # 로그인 진행 중 state·nonce·verifier
RELOGIN_COOKIE = "fin_relogin"   # 로그아웃 직후 다음 로그인은 계정 선택(prompt=login)

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _key(settings: Settings) -> bytes:
    if not settings.secret_key:
        raise RuntimeError("SECRET_KEY 미설정")
    # 다른 서명(작업 토큰 등)과 섞이지 않도록 용도 접두사로 키를 분리한다.
    return hashlib.sha256(b"finance-session:" + settings.secret_key.get_secret_value().encode()).digest()


def issue_session(settings: Settings, sub: str, nickname: str | None = None, email: str | None = None,
                  ttl_seconds: int | None = None) -> str:
    ttl = ttl_seconds if ttl_seconds is not None else settings.session_ttl_days * 86400
    payload = {"typ": "session", "sub": sub, "nick": nickname, "email": email, "exp": int(time.time()) + ttl}
    body = _b64(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    sig = _b64(hmac.new(_key(settings), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_session(settings: Settings, token: str | None) -> dict[str, Any] | None:
    """서명·만료·형식이 모두 맞을 때만 세션 내용을 돌려준다."""
    if not token or not settings.secret_key:
        return None
    try:
        body, sig = token.split(".")
        expected = _b64(hmac.new(_key(settings), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        p = json.loads(_unb64(body))
    except Exception:
        return None
    if p.get("typ") != "session" or int(p.get("exp", 0)) < time.time():
        return None
    if not _UUID_RE.match(str(p.get("sub", ""))):
        return None
    return p


# ── 관리자 목록 ─────────────────────────────────────────────
def normalize_email(v: str | None) -> str:
    return (v or "").strip().lower()


def admin_emails(settings: Settings) -> set[str]:
    """ADMIN_EMAILS: 쉼표/공백 구분, 대소문자 무시, 빈 값·'@' 없는 값은 버린다."""
    out = set()
    for x in re.split(r"[,\s]+", settings.admin_emails or ""):
        e = normalize_email(x)
        if e and "@" in e and not e.startswith("@") and not e.endswith("@"):
            out.add(e)
    return out


def admin_subs(settings: Settings) -> set[str]:
    """ADMIN_NUNI_SUBS: 관리자로 인정할 누니 회원 ID(UUID) 목록."""
    return {x.strip().lower() for x in re.split(r"[,\s]+", settings.admin_nuni_subs or "")
            if _UUID_RE.match(x.strip().lower())}


def is_admin(settings: Settings, sub: str | None, email: str | None) -> bool:
    """검증된 이메일이 ADMIN_EMAILS 에 있거나, 누니 회원 ID 가 ADMIN_NUNI_SUBS 에 있으면 관리자."""
    e = normalize_email(email)
    if e and e in admin_emails(settings):
        return True
    return bool(sub) and str(sub).lower() in admin_subs(settings)
