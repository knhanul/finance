"""로그인 API — 누니 ID(카카오) 로그인만 있다. 아이디/비밀번호 로그인은 없앴다.

흐름: /api/auth/nuni/login → id.nuni.co.kr(카카오) → /api/auth/nuni/callback → 세션 쿠키 → /api/auth/me
"""

from __future__ import annotations

import logging
import secrets
import time
import urllib.parse

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse

from app.api.deps import current_user
from app.core import nuni_auth as nuni
from app.core.config import Settings, get_settings
from app.core.session import FLOW_COOKIE, IDT_COOKIE, RELOGIN_COOKIE, SESSION_COOKIE, issue_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])


def _safe_next(v: str | None) -> str:
    """로그인 후 돌아갈 경로. 우리 사이트 안의 경로만 허용한다(열린 리다이렉트 방지)."""
    v = (v or "").strip()
    if not v.startswith("/") or v.startswith("//") or "\\" in v or len(v) > 200:
        return "/"
    return v


def _login_page(error: str, sub: str | None = None) -> RedirectResponse:
    q = {"error": error}
    if sub:
        q["member"] = sub
    return RedirectResponse("/login?" + urllib.parse.urlencode(q), status.HTTP_303_SEE_OTHER)


def _cookie(resp: Response, settings: Settings, name: str, value: str, max_age: int, path: str = "/") -> None:
    resp.set_cookie(name, value, max_age=max_age, path=path, httponly=True,
                    secure=settings.cookie_secure, samesite="lax")


@router.post("/login")
def password_login_removed() -> dict:
    """예전 관리자 아이디/비밀번호 로그인 — 없앴다. 항상 410."""
    raise HTTPException(status.HTTP_410_GONE,
                        "아이디/비밀번호 로그인은 사용하지 않습니다. 카카오(누니 ID)로 로그인하세요.")


@router.get("/info")
def auth_info(settings: Settings = Depends(get_settings)) -> dict:
    return {"login": "nuni-id", "provider": "kakao", "configured": nuni.configured(settings)}


@router.get("/nuni/login")
def nuni_login(request: Request, next: str | None = None, settings: Settings = Depends(get_settings)):
    if not nuni.configured(settings) or not settings.secret_key:
        return _login_page("not_configured")
    state, nonce, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    try:
        url = nuni.get_client(settings).authorize_url(
            state, nonce, verifier, force_login=request.cookies.get(RELOGIN_COOKIE) == "1")
    except nuni.NuniError:
        return _login_page("nuni_unavailable")
    resp = RedirectResponse(url, status.HTTP_303_SEE_OTHER)
    flow = nuni.sign_flow({"state": state, "nonce": nonce, "verifier": verifier, "next": _safe_next(next),
                           "exp": time.time() + 600}, settings)
    _cookie(resp, settings, FLOW_COOKIE, flow, 600, path="/api/auth/nuni")
    resp.delete_cookie(RELOGIN_COOKIE, path="/")
    return resp


@router.get("/nuni/callback")
def nuni_callback(request: Request, code: str | None = None, state: str | None = None,
                  error: str | None = None, settings: Settings = Depends(get_settings)):
    if not nuni.configured(settings) or not settings.secret_key:
        return _login_page("not_configured")
    flow = nuni.read_flow(request.cookies.get(FLOW_COOKIE), settings)

    def done(resp: Response) -> Response:
        resp.delete_cookie(FLOW_COOKIE, path="/api/auth/nuni")
        return resp

    if error:
        return done(_login_page("access_denied" if error == "access_denied" else "nuni_error"))
    if not flow or not code or not state or not secrets.compare_digest(state, str(flow.get("state", ""))):
        return done(_login_page("state"))
    try:
        claims = nuni.get_client(settings).exchange(code, flow["verifier"], flow["nonce"])
    except nuni.NuniError as e:
        log.warning("nuni-id login failed: %s %s", e.code, e.detail)
        return done(_login_page(e.code))
    resp = RedirectResponse(_safe_next(flow.get("next")), status.HTTP_303_SEE_OTHER)
    ttl = settings.session_ttl_days * 86400
    _cookie(resp, settings, SESSION_COOKIE, issue_session(settings, claims["sub"], claims.get("nickname"),
                                                          claims.get("email")), ttl)
    _cookie(resp, settings, IDT_COOKIE, claims["id_token"], ttl)
    return done(resp)


@router.get("/me")
def me(user: dict | None = Depends(current_user)) -> dict:
    """로그인 상태. 비로그인도 200 으로 {logged_in: false} 를 준다(화면 표시용)."""
    if not user:
        return {"logged_in": False, "is_admin": False}
    return {"logged_in": True, "sub": user["sub"], "nickname": user["nickname"] or "누니 회원",
            "is_admin": user["is_admin"]}


@router.post("/logout")
def logout(request: Request, response: Response, settings: Settings = Depends(get_settings)) -> dict:
    """세션 쿠키를 지우고, 누니 ID 통합 로그아웃 주소를 돌려준다(화면이 그 주소로 이동)."""
    to = "/"
    if nuni.configured(settings):
        try:
            to = nuni.get_client(settings).end_session_url(request.cookies.get(IDT_COOKIE)) or "/"
        except nuni.NuniError:
            pass
    for name in (SESSION_COOKIE, IDT_COOKIE):
        response.delete_cookie(name, path="/", secure=settings.cookie_secure, samesite="lax")
    _cookie(response, settings, RELOGIN_COOKIE, "1", 30 * 86400)
    return {"ok": True, "redirect": to}
