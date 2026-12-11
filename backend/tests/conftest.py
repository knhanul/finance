"""테스트 공통 설정.

- 외부 API 호출은 모두 respx/httpx MockTransport 로 대체한다(=Mock 테스트, 실제 연동 검증 아님).
- DB 테스트는 TEST_DATABASE_URL 의 PostgreSQL 을 사용한다. 없으면 건너뛴다.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://nuni@localhost:55432/nuni_test")


def make_settings(tmp_path: Path | None = None, **kw) -> Settings:
    base = dict(
        app_env="test",
        database_url=TEST_DB,
        kis_app_key=SecretStr("TESTAPPKEY1234567890"),
        kis_app_secret=SecretStr("TESTAPPSECRET1234567890"),
        public_data_service_key=SecretStr("PUBLICKEY%2B1234567890%3D%3D"),
        dart_api_key=SecretStr("DARTKEY1234567890ABCDEF"),
        ecos_api_key=SecretStr("ECOSKEY1234567890ABC"),
        secret_key=SecretStr("test-secret-key-for-hmac-signing-only"),
        http_backoff_base_seconds=0.0,
        http_backoff_max_seconds=0.0,
        data_root=tmp_path or Path("/tmp/nuni-test-data"),
    )
    base.update(kw)
    return Settings(_env_file=None, **base)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def _db_available() -> bool:
    try:
        eng = create_engine(TEST_DB)
        with eng.connect() as c:
            c.execute(text("select 1"))
        return True
    except Exception:
        return False


DB_AVAILABLE = _db_available()


@pytest.fixture(scope="session")
def engine():
    if not DB_AVAILABLE:
        pytest.skip("TEST_DATABASE_URL PostgreSQL 에 연결할 수 없음")
    from alembic import command
    from alembic.config import Config

    eng = create_engine(TEST_DB)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    cfg.attributes["database_url"] = TEST_DB
    command.upgrade(cfg, "head")  # 실제 마이그레이션으로 스키마 생성
    return eng


@pytest.fixture
def sf(engine):
    """테스트마다 모든 테이블을 비운다."""
    with engine.begin() as c:
        tables = [r[0] for r in c.execute(text(
            "select tablename from pg_tables where schemaname='public' and tablename <> 'alembic_version'"))]
        c.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    from app.services.seed import seed_reference_data

    with factory() as s:
        seed_reference_data(s)
    return factory


def no_sleep(_: float) -> None:
    return None
