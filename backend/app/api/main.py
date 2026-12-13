"""FastAPI 애플리케이션."""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import __version__
from app.api.deps import get_db
from app.api.routes import admin, admin_analysis, admin_content, admin_themes, ai_worker, auth, me, public
from app.core.config import get_settings
from app.core.security import configure_logging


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
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(ai_worker.router)
    app.include_router(admin_content.router)
    app.include_router(admin_analysis.router)
    app.include_router(admin_themes.router)
    app.include_router(public.router)
    app.include_router(me.router)

    @app.get("/api/health", tags=["system"])
    def health(db: Session = Depends(get_db)) -> dict:
        db.execute(text("select 1"))
        return {"status": "ok", "version": __version__}

    return app


app = create_app()
