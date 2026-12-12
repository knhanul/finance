from __future__ import annotations

from collections.abc import Iterator

from fastapi import Cookie, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.session import SESSION_COOKIE, is_admin, read_session
from app.db.session import _factory


def get_session_factory() -> sessionmaker[Session]:
    return _factory()


def get_db(sf: sessionmaker[Session] = Depends(get_session_factory)) -> Iterator[Session]:
    s = sf()
    try:
        yield s
    finally:
        s.close()


def current_user(fin_session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
                 settings: Settings = Depends(get_settings)) -> dict | None:
    """로그인한 사용자(누니 ID 세션) 또는 None. 관리자 여부는 매번 .env 목록으로 판정한다."""
    sess = read_session(settings, fin_session)
    if not sess:
        return None
    return {"sub": sess["sub"], "nickname": sess.get("nick"), "email": sess.get("email"),
            "is_admin": is_admin(settings, sess["sub"], sess.get("email"))}


def _allowed_origins(settings: Settings) -> set[str]:
    out = {o.strip().rstrip("/") for o in settings.cors_origins.split(",") if o.strip()}
    if settings.public_origin:
        out.add(settings.public_origin.rstrip("/"))
    return out


def require_admin(request: Request, user: dict | None = Depends(current_user),
                  settings: Settings = Depends(get_settings)) -> str:
    """관리자 API 공통 가드: 비로그인 401, 관리자 아닌 로그인 403.

    쿠키 인증이므로 상태를 바꾸는 요청은 Origin 이 우리 사이트일 때만 허용한다(CSRF 방지, SameSite=Lax 와 이중 방어).
    """
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SECRET_KEY 미설정: 관리자 기능 비활성")
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "로그인이 필요합니다")
    if not user["is_admin"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "관리자 권한이 없습니다")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in _allowed_origins(settings):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "허용되지 않은 출처의 요청입니다")
    # 감사 기록용 사용자 식별자(누니 회원 ID)
    return "nuni:" + user["sub"]


def require_user(request: Request, user: dict | None = Depends(current_user),
                 settings: Settings = Depends(get_settings)) -> dict:
    """개인 기능(관심 목록·알림·텔레그램) 가드: 로그인한 회원만. 쓰기 요청은 Origin 확인."""
    if not settings.secret_key:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SECRET_KEY 미설정: 로그인 기능 비활성")
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "로그인이 필요합니다")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in _allowed_origins(settings):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "허용되지 않은 출처의 요청입니다")
    return user
