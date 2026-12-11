from __future__ import annotations

import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel

from app.api.deps import require_admin
from app.core.config import Settings, get_settings
from app.core.security import issue_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

_failures: dict[str, list[float]] = defaultdict(list)
MAX_FAILURES, WINDOW = 5, 300.0


class LoginIn(BaseModel):
    username: str
    password: str


@router.post("/login")
def login(body: LoginIn, request: Request, settings: Settings = Depends(get_settings)) -> dict:
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    _failures[ip] = [t for t in _failures[ip] if now - t < WINDOW]
    if len(_failures[ip]) >= MAX_FAILURES:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요")
    if not settings.secret_key or not settings.admin_password_hash:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE,
                            "SECRET_KEY / ADMIN_PASSWORD_HASH 가 설정되지 않았습니다")
    ok = body.username == settings.admin_username and verify_password(
        body.password, settings.admin_password_hash.get_secret_value())
    if not ok:
        _failures[ip].append(now)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "아이디 또는 비밀번호가 올바르지 않습니다")
    _failures.pop(ip, None)
    ttl = settings.admin_token_ttl_minutes * 60
    return {"access_token": issue_token(body.username, settings.secret_key.get_secret_value(), ttl),
            "token_type": "bearer", "expires_in": ttl}


@router.get("/me")
def me(user: str = Depends(require_admin)) -> dict:
    return {"username": user}
