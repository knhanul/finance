"""FastAPI 애플리케이션."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.api.deps import get_db
from app.api.routes import admin, admin_analysis, admin_content, admin_themes, ai_worker, auth, me, public, scheduler, radar, prediction
from app.core.config import get_settings
from app.core.security import configure_logging

log = logging.getLogger(__name__)

# 모든 API 응답에 붙이는 보안 헤더. 개인·관리자·인증 응답은 브라우저·프록시가 저장하지 않게 한다.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
NO_STORE_PREFIXES = ("/api/public/prediction", "/api/public/radar", "/api/me", "/api/admin", "/api/auth", "/api/ai-worker", "/api/scheduler")


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    app = FastAPI(
        title="이야기가 있는 금융 API",
        version=__version__,
        docs_url="/api/docs" if settings.app_env != "production" else None,
        openapi_url="/api/openapi.json" if settings.app_env != "production" else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 공개 화면 JSON(주도주·숨은 상승주는 40–70KB)을 압축해 모바일 전송량을 줄인다
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):  # type: ignore[no-untyped-def]
        response = await call_next(request)
        path = request.url.path
        for k, v in SECURITY_HEADERS.items():
            # 개발용 API 문서(/api/docs)는 스크립트가 필요하므로 CSP 를 붙이지 않는다(운영에서는 꺼져 있음)
            if k == "Content-Security-Policy" and path.startswith(("/api/docs", "/api/openapi")):
                continue
            response.headers.setdefault(k, v)
        if path.startswith(NO_STORE_PREFIXES):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(ai_worker.router)
    app.include_router(admin_content.router)
    app.include_router(admin_analysis.router)
    app.include_router(admin_themes.router)
    app.include_router(scheduler.router)
    app.include_router(public.router)
    app.include_router(radar.router)
    app.include_router(prediction.router)
    app.include_router(me.router)

    def _ensure_reference() -> None:
        # 새로 추가된 외부 데이터셋(토스 1분봉 등)의 이용 권한 행을 없을 때만 넣는다. 실패해도 기동은 계속한다.
        if settings.app_env == "test":
            return
        try:
            from app.db.session import _factory
            from app.services.seed import ensure_external_datasets

            with _factory()() as s:
                n = ensure_external_datasets(s)
            if n:
                log.info("외부 데이터셋 이용 권한 %d건 추가(미확인 상태)", n)
        except Exception as e:  # noqa: BLE001
            log.warning("외부 데이터셋 권한 행 확인 실패: %s", type(e).__name__)

    app.router.on_startup.append(_ensure_reference)

    @app.get("/api/health", tags=["system"])
    def health(db: Session = Depends(get_db)) -> Any:
        # DB 에 닿지 않으면 503 — 리버스 프록시·모니터링이 장애로 판단한다(오류 상세는 노출하지 않음)
        try:
            db.execute(text("select 1"))
        except Exception:  # noqa: BLE001
            log.warning("health: DB 연결 실패")
            return JSONResponse({"status": "degraded", "db": "unavailable", "version": __version__}, status_code=503)
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
