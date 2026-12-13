from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


@lru_cache
def get_engine(url: str | None = None) -> Engine:
    s = get_settings()
    # api 는 동기 엔드포인트를 스레드풀에서 처리하므로 기본(5)보다 넉넉히. 끊긴 연결은 미리 확인·재활용
    return create_engine(url or s.database_url, pool_pre_ping=True, future=True, pool_size=s.db_pool_size,
                         max_overflow=s.db_max_overflow, pool_recycle=1800)


@lru_cache
def _factory(url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(url), expire_on_commit=False, future=True)


def SessionLocal() -> Session:  # noqa: N802 - 관용적 이름 유지
    return _factory()()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
