"""애플리케이션 설정.

모든 비밀정보는 환경변수(.env)로만 주입한다. 소스코드·DB·Git 저장소에 저장하지 않는다.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── 일반 ─────────────────────────────────────────────
    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    timezone: str = "Asia/Seoul"

    # ── 데이터베이스 ──────────────────────────────────────
    database_url: str = "postgresql+psycopg://nuni:nuni@localhost:5432/nuni"

    # ── 관리자 인증 (초기 비공개 서비스) ─────────────────────
    admin_username: str = "admin"
    # `python -m app.cli hash-password` 로 생성한 값
    admin_password_hash: SecretStr | None = None
    secret_key: SecretStr | None = None
    admin_token_ttl_minutes: int = 720
    cors_origins: str = "http://localhost:3000"

    # 관리자 화면에서 입력한 인증키를 DB 에 암호화 저장할 때 쓰는 Fernet 키
    # 생성: python -m app.cli gen-encryption-key  (분실 시 화면 입력 키는 다시 입력해야 함)
    credential_encryption_key: SecretStr | None = None

    # ── 한국투자증권 Open API ─────────────────────────────
    kis_app_key: SecretStr | None = None
    kis_app_secret: SecretStr | None = None
    # real(실전) | demo(모의). 시세 조회만 사용하며 주문 API는 사용하지 않는다.
    kis_environment: Literal["real", "demo"] = "real"
    kis_rate_limit_per_sec: float | None = None  # 미지정 시 실전 18/s, 모의 1.8/s (공식 한도보다 낮게)

    # ── 공공데이터포털 ────────────────────────────────────
    # 공공데이터포털의 "일반 인증키(Decoding)" 값을 사용한다. Encoding 값이 들어오면 자동으로 디코딩한다.
    public_data_service_key: SecretStr | None = None
    public_data_rate_limit_per_sec: float = 5.0
    public_data_daily_limit: int = 10000

    # ── 금융감독원 OpenDART ───────────────────────────────
    dart_api_key: SecretStr | None = None
    dart_rate_limit_per_sec: float = 5.0
    dart_daily_limit: int = 20000

    # ── 한국은행 ECOS ────────────────────────────────────
    ecos_api_key: SecretStr | None = None
    ecos_rate_limit_per_sec: float = 5.0
    ecos_daily_limit: int = 100000

    # ── 저장소 ──────────────────────────────────────────
    # 원본 데이터 로컬 스풀(서버 SSD). NAS 연결이 끊겨도 여기에 먼저 저장된다.
    data_root: Path = Path("./var/data")
    nas_webdav_url: str | None = None
    nas_webdav_username: str | None = None
    nas_webdav_password: SecretStr | None = None
    nas_base_path: str = "finance"
    nas_verify_tls: bool = True

    # ── AI 연동 ───────────────────────────────────────────
    # MacBook AI Worker(Pull 방식) 인증 토큰. 미설정 시 /api/ai-worker/* 비활성.
    finance_worker_token: SecretStr | None = None
    # 2안(서버 → OpenClaw Push) 예약 항목 — 현재 미사용. Gateway 는 외부에 노출하지 않는다.
    openclaw_gateway_url: str | None = None
    openclaw_gateway_token: SecretStr | None = None

    # ── HTTP 공통 ────────────────────────────────────────
    http_timeout_seconds: float = 30.0
    http_max_retries: int = 4
    http_backoff_base_seconds: float = 1.0
    http_backoff_max_seconds: float = 60.0

    worker_poll_seconds: float = Field(default=5.0, ge=0.5)

    def secret_values(self) -> list[str]:
        """로그 마스킹 대상 비밀값 목록."""
        values: list[str] = []
        for _name, field in self:
            if isinstance(field, SecretStr):
                v = field.get_secret_value()
                if v and len(v) >= 6:
                    values.append(v)
        return values


@lru_cache
def get_settings() -> Settings:
    return Settings()
