"""비밀정보 마스킹, 로그 필터, 관리자 인증 토큰."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from typing import Any, Iterable

# URL 쿼리/경로·JSON에 등장할 수 있는 비밀 파라미터 이름
SECRET_PARAM_NAMES = {
    "servicekey",
    "crtfc_key",
    "appkey",
    "appsecret",
    "secretkey",
    "authorization",
    "access_token",
    "approval_key",
    "password",
    "token",
}

_QUERY_SECRET_RE = re.compile(
    r"(?i)\b(" + "|".join(sorted(SECRET_PARAM_NAMES)) + r")=([^&\s\"']+)"
)


def mask_value(value: str | None, visible: int = 4) -> str:
    """앞 `visible` 글자만 남기고 가린다. 짧은 값은 전부 가린다."""
    if not value:
        return ""
    if len(value) <= visible * 2:
        return "*" * len(value)
    return value[:visible] + "*" * 8


def mask_text(text: str, secrets_: Iterable[str] = ()) -> str:
    """문자열에서 비밀값과 비밀 파라미터를 가린다."""
    if not text:
        return text
    out = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}=***", text)
    for s in secrets_:
        if s and len(s) >= 6:
            out = out.replace(s, "***")
    return out


def mask_mapping(data: Any) -> Any:
    """dict/list 내부의 비밀 키 값을 가린다(원본은 변경하지 않음)."""
    if isinstance(data, dict):
        return {
            k: ("***" if str(k).lower() in SECRET_PARAM_NAMES else mask_mapping(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [mask_mapping(v) for v in data]
    return data


# 실행 중 추가되는 비밀값(관리자 화면에서 입력한 키 등). 모든 로그 필터가 공유한다.
_RUNTIME_SECRETS: set[str] = set()


def register_secrets(values: Iterable[str]) -> None:
    for v in values:
        if v and len(v) >= 6:
            _RUNTIME_SECRETS.add(v)


def runtime_secrets() -> list[str]:
    return list(_RUNTIME_SECRETS)


class SecretRedactingFilter(logging.Filter):
    """모든 로그 레코드에서 알려진 비밀값을 제거한다."""

    def __init__(self, secrets_: Iterable[str]):
        super().__init__()
        self._secrets = [s for s in secrets_ if s]

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - 포맷 오류는 그대로 둔다
            return True
        masked = mask_text(msg, [*self._secrets, *_RUNTIME_SECRETS])
        if masked != msg:
            record.msg = masked
            record.args = ()
        return True


def configure_logging(level: str, secrets_: Iterable[str]) -> None:
    root = logging.getLogger()
    if not any(isinstance(h, logging.StreamHandler) for h in root.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        root.addHandler(handler)
    root.setLevel(level.upper())
    f = SecretRedactingFilter(secrets_)
    for h in root.handlers:
        h.addFilter(f)
    # httpx는 요청 URL(쿼리 포함)을 INFO로 남기므로 WARNING 이상만 허용
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


# ── 비밀번호 해시 (PBKDF2-SHA256) ─────────────────────────────
_PBKDF2_ITER = 390_000


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ITER)
    # '$' 구분자는 셸·Docker Compose .env 변수 치환에 깨지므로 ':' 를 사용한다.
    return "pbkdf2_sha256:{}:{}:{}".format(
        _PBKDF2_ITER,
        base64.b64encode(salt).decode(),
        base64.b64encode(dk).decode(),
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = encoded.strip().split(":")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), base64.b64decode(salt_b64), int(iters)
        )
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except (ValueError, TypeError):
        return False


# ── 관리자 세션 토큰 (HMAC 서명) ──────────────────────────────
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def issue_token(subject: str, secret_key: str, ttl_seconds: int) -> str:
    payload = {"sub": subject, "exp": int(time.time()) + ttl_seconds}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(secret_key.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify_token(token: str, secret_key: str) -> str | None:
    try:
        body, sig = token.split(".")
    except ValueError:
        return None
    expected = _b64(hmac.new(secret_key.encode(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(_unb64(body))
    except (ValueError, json.JSONDecodeError):
        return None
    if int(payload.get("exp", 0)) < time.time():
        return None
    return str(payload.get("sub"))
