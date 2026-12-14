"""애플리케이션 설정.

모든 비밀정보는 환경변수(.env)로만 주입한다. 소스코드·DB·Git 저장소에 저장하지 않는다.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # ── 일반 ─────────────────────────────────────────────
    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    timezone: str = "Asia/Seoul"

    # ── 데이터베이스 ──────────────────────────────────────
    database_url: str = "postgresql+psycopg://nuni:nuni@localhost:5432/nuni"
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # ── 로그인: 누니 ID(id.nuni.co.kr) 카카오 로그인 ─────────────
    # 별도 관리자 아이디/비밀번호 로그인은 없다. 세션 쿠키 서명에 SECRET_KEY 를 쓴다.
    secret_key: SecretStr | None = None
    session_ttl_days: int = 7
    cookie_secure: bool = True          # HTTPS 운영에서는 반드시 true
    public_origin: str = "http://localhost:3000"
    nuni_id_issuer: str = "https://id.nuni.co.kr"
    nuni_id_client_id: str = ""
    nuni_id_client_secret: SecretStr | None = None
    nuni_id_redirect_uri: str = ""      # 예: https://finance.nuni.co.kr/api/auth/nuni/callback
    nuni_id_post_logout_uri: str = ""   # 예: https://finance.nuni.co.kr/
    nuni_id_brand: str = "nuni"
    nuni_id_idp_hint: str = "kakao"
    # 관리자 권한: 검증된 이메일(ADMIN_EMAILS) 또는 누니 회원 ID(ADMIN_NUNI_SUBS). 쉼표 구분.
    # 누니 ID 는 현재 id_token 에 이메일을 넣지 않으므로 실제 판별은 ADMIN_NUNI_SUBS 로 이뤄진다.
    admin_emails: str = ""
    admin_nuni_subs: str = ""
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

    # ── 네이버 증권 테마(themes.naver_sync) ──────────────────────
    # 로그인·키 없는 공개 JSON/웹 페이지를 읽는다. 개인·지인용 비공개 서비스 내부에서만 쓴다(공개 웹 게시 아님).
    # 출처 순서(쉼표 구분): mobile_api = m.stock.naver.com JSON(새 사이트), legacy_html = finance.naver.com 페이지.
    # 앞 출처가 실패하면 다음 출처로 넘어간다.
    naver_theme_sources: str = "mobile_api,legacy_html"
    naver_user_agent: str = "nuni-finance/1.0 (personal, non-commercial; theme sync once a day)"
    naver_request_interval_seconds: float = Field(default=1.5, ge=1.0, le=10.0)  # 요청 사이 대기(초)
    naver_max_retries: int = Field(default=3, ge=0, le=5)  # 요청별 재시도 횟수(넘으면 작업 중단)
    # 전날(직전 동기화)보다 테마 수·연결 수가 이 비율 이상 줄면 반영하지 않고 실패 처리한다
    naver_theme_max_drop_ratio: float = Field(default=0.3, gt=0.0, lt=1.0)

    # ── 공급계약 공시 기반 기업 관계(relations.contract_sync) ────────
    # false(기본): 관계를 승인 대기(suggested)로 만든다. true: 바로 승인(active).
    relations_contract_auto_active: bool = False
    relations_contract_default_days: int = Field(default=3, ge=1, le=90)  # 기간 미지정 시 최근 N일 공시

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
    # 외부 API 데이터 수집 주체.
    #  server(기본) — 서버 worker 가 수집한다. 실행 시각은 내장 스케줄러나 n8n(/api/scheduler/jobs)이 정한다.
    #  external     — 외부 시스템이 수집해 DB 에 직접 넣는다. 서버는 KIS·공공데이터·DART·ECOS 수집 작업을
    #                 만들거나 실행하지 않는다(분석·점검·리포트 등 DB 만 읽는 작업은 그대로).
    collection_source: Literal["server", "external"] = "server"
    backup_dir: Path = Path("/backups")  # backup 서비스가 쓰는 덤프 볼륨(api·worker 는 읽기 전용)

    # ── 장중 분봉(토스, NAS MySQL nuni_market) — 읽기 전용 ──────────────
    # nuni-trade 가 NAS 에 적재한 1분봉을 읽기만 한다. 미설정이면 장중 분봉 기능만 비활성(다른 기능 영향 없음).
    market_mysql_host: str | None = None
    market_mysql_port: int = 3306
    market_mysql_db: str = "nuni_market"
    market_mysql_user: str | None = None
    market_mysql_password: SecretStr | None = None
    market_mysql_connect_timeout: float = 3.0
    market_mysql_read_timeout: float = 8.0
    # 백그라운드 요약 집계(intraday 워커) 전용 읽기 제한 — 공개 API 제한과 분리
    market_mysql_summary_read_timeout: float = 60.0
    market_mysql_cache_seconds: float = 30.0

    # ── AI 연동 ───────────────────────────────────────────
    # MacBook AI Worker(Pull 방식) 인증 토큰. 미설정 시 /api/ai-worker/* 비활성.
    finance_worker_token: SecretStr | None = None
    # n8n 등 외부 스케줄러가 작업을 등록할 때 쓰는 토큰(X-Scheduler-Token). 미설정 시 /api/scheduler/* 비활성.
    scheduler_api_token: SecretStr | None = None
    # 2안(서버 → OpenClaw Push) 예약 항목 — 현재 미사용. Gateway 는 외부에 노출하지 않는다.
    openclaw_gateway_url: str | None = None
    openclaw_gateway_token: SecretStr | None = None

    # ── 텔레그램 금융 브리핑(v0.7) ──────────────────────────
    # 기존에 운영 중인 텔레그램 봇과 섞지 않도록 금융 브리핑 전용 봇을 새로 만들어 넣는다(BotFather).
    # 웹훅을 쓰지 않고 연결 확인 때만 getUpdates 로 읽으므로, 다른 서비스가 쓰는 봇 토큰을 넣으면 안 된다.
    finance_telegram_bot_token: SecretStr | None = None
    finance_telegram_bot_username: str = ""  # @ 없이, 예: nuni_finance_bot
    telegram_api_base: str = "https://api.telegram.org"

    # ── HTTP 공통 ────────────────────────────────────────
    http_timeout_seconds: float = 30.0
    http_max_retries: int = 4
    http_backoff_base_seconds: float = 1.0
    http_backoff_max_seconds: float = 60.0

    worker_poll_seconds: float = Field(default=5.0, ge=0.5)

    @field_validator("naver_theme_sources")
    @classmethod
    def _check_naver_sources(cls, v: str) -> str:
        names = [x.strip().lower() for x in (v or "").split(",") if x.strip()]
        allowed = ("mobile_api", "legacy_html")
        bad = [x for x in names if x not in allowed]
        if not names or bad:
            raise ValueError(f"NAVER_THEME_SOURCES 는 {', '.join(allowed)} 중에서 쉼표로 고른다"
                             f"(잘못된 값: {bad or v!r})")
        return ",".join(dict.fromkeys(names))

    def naver_theme_source_list(self) -> list[str]:
        return self.naver_theme_sources.split(",")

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
