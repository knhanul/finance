from __future__ import annotations

from collections.abc import Iterator

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.security import verify_token
from app.db.session import _factory


def get_session_factory() -> sessionmaker[Session]:
    return _factory()


def get_db(sf: sessionmaker[Session] = Depends(get_session_factory)) -> Iterator[Session]:
    s = sf()
    try:
        yield s
    finally:
        s.close()


def require_admin(authorization: str | None = Header(default=None),
                  settings: Settings = Depends(get_settings)) -> str:
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SECRET_KEY 미설정: 관리자 기능 비활성")
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "인증 필요", headers={"WWW-Authenticate": "Bearer"})
    sub = verify_token(authorization[7:], settings.secret_key.get_secret_value())
    if not sub:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "토큰이 유효하지 않거나 만료됨")
    return sub
