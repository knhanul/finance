"""v0.1 데이터베이스 모델.

설계 원칙
- 모든 수집 데이터는 제공처(provider_code), 수집시각(collected_at), 기준일(trade_date/as_of) 을 가진다.
- 제공처별 값을 덮어쓰지 않고 나란히 저장해 교차 검증과 불일치 근거 기록이 가능하도록 한다.
- 원본 응답은 storage_objects 로 추적되는 파일(로컬 스풀 → NAS)에 불변 형태로 저장한다.
- 이력성 데이터(종목명/시장/상태 변경)는 삭제하지 않고 history 테이블에 추가한다.

상세 ERD는 docs/DATABASE_SCHEMA.md 참조.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, TimestampMixin

# ════════════════════════════════════════════════════════════
# 시스템 관리
# ════════════════════════════════════════════════════════════


class DataProvider(TimestampMixin, Base):
    """데이터 제공처. 인증키는 저장하지 않는다(.env 전용)."""

    __tablename__ = "data_providers"

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    # 교차 검증 시 우선순위(낮을수록 우선)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    rate_limit_per_sec: Mapped[float | None] = mapped_column(Float)
    daily_limit: Mapped[int | None] = mapped_column(Integer)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    auth_status: Mapped[str] = mapped_column(String(32), default="unknown", server_default="unknown")
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)


class ProviderAuthToken(TimestampMixin, Base):
    """제공처 접근 토큰 캐시(KIS Access Token). 프로세스 간 공유해 불필요한 재발급을 막는다."""

    __tablename__ = "provider_auth_tokens"

    provider_code: Mapped[str] = mapped_column(ForeignKey("data_providers.code"), primary_key=True)
    environment: Mapped[str] = mapped_column(String(16), primary_key=True)
    access_token: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProviderCredential(Base):
    """관리자 화면에서 입력한 인증키(Fernet 암호문). 평문은 저장하지 않는다."""

    __tablename__ = "provider_credentials"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)  # 설정 필드명 (예: dart_api_key)
    provider_code: Mapped[str] = mapped_column(ForeignKey("data_providers.code"))
    ciphertext: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CredentialAuditLog(Base):
    """인증키 변경 이력. 값은 기록하지 않는다."""

    __tablename__ = "credential_audit_logs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32))
    name: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(16))  # set | delete
    actor: Mapped[str | None] = mapped_column(String(100))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DataLicense(TimestampMixin, Base):
    """데이터셋별 이용 권한. 기본값은 모두 'unverified' 이며 unverified/denied 는 외부 공개·AI 전달을 차단한다."""

    __tablename__ = "data_licenses"
    __table_args__ = (UniqueConstraint("provider_code", "dataset"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider_code: Mapped[str] = mapped_column(ForeignKey("data_providers.code"))
    dataset: Mapped[str] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    # 각 값: allowed | conditional | denied | unverified
    personal_use: Mapped[str] = mapped_column(String(16), default="unverified")
    long_term_storage: Mapped[str] = mapped_column(String(16), default="unverified")
    processing: Mapped[str] = mapped_column(String(16), default="unverified")
    ai_transfer: Mapped[str] = mapped_column(String(16), default="unverified")
    third_party: Mapped[str] = mapped_column(String(16), default="unverified")
    public_web: Mapped[str] = mapped_column(String(16), default="unverified")
    commercial: Mapped[str] = mapped_column(String(16), default="unverified")
    redistribution: Mapped[str] = mapped_column(String(16), default="unverified")
    terms_url: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[str | None] = mapped_column(String(100))


class ApiUsageLog(Base):
    __tablename__ = "api_usage_logs"
    __table_args__ = (Index("ix_api_usage_provider_time", "provider_code", "requested_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32))
    endpoint: Mapped[str] = mapped_column(String(200))
    tr_id: Mapped[str | None] = mapped_column(String(32))
    http_status: Mapped[int | None] = mapped_column(Integer)
    provider_status: Mapped[str | None] = mapped_column(String(64))
    ok: Mapped[bool] = mapped_column(Boolean)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[int | None] = mapped_column(BigInteger)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DataCollectionJob(Base):
    """PostgreSQL 기반 작업 대기열(SELECT … FOR UPDATE SKIP LOCKED)."""

    __tablename__ = "data_collection_jobs"
    __table_args__ = (
        Index("ix_jobs_pick", "status", "priority", "run_after"),
        # 같은 dedupe_key 의 활성 작업은 하나만 허용(중복 수집 방지)
        Index(
            "uq_jobs_active_dedupe",
            "dedupe_key",
            unique=True,
            postgresql_where=text("status IN ('queued','running')"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(64))
    provider_code: Mapped[str | None] = mapped_column(String(32))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    # queued | running | succeeded | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued", server_default="queued")
    priority: Mapped[int] = mapped_column(Integer, default=100)  # 낮을수록 먼저
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    locked_by: Mapped[str | None] = mapped_column(String(100))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CollectionError(Base):
    __tablename__ = "collection_errors"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("data_collection_jobs.id", ondelete="SET NULL"))
    provider_code: Mapped[str | None] = mapped_column(String(32))
    error_type: Mapped[str] = mapped_column(String(64))
    message: Mapped[str] = mapped_column(Text)
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DataQualityLog(Base):
    __tablename__ = "data_quality_logs"
    __table_args__ = (Index("ix_quality_target", "target_table", "target_date"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    check_type: Mapped[str] = mapped_column(String(64))  # cross_provider_mismatch, missing, anomaly …
    severity: Mapped[str] = mapped_column(String(16))  # info | warning | error
    target_table: Mapped[str] = mapped_column(String(64))
    target_key: Mapped[str | None] = mapped_column(String(200))
    target_date: Mapped[date | None] = mapped_column(Date)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    resolution: Mapped[str | None] = mapped_column(Text)  # 불일치 처리 근거
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class StorageObject(Base):
    """원본 응답 파일의 위치·해시·NAS 동기화 상태."""

    __tablename__ = "storage_objects"
    __table_args__ = (
        UniqueConstraint("relative_path"),
        Index("ix_storage_sync", "sync_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32))
    dataset: Mapped[str] = mapped_column(String(100))
    relative_path: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)  # 원본(비압축) 크기
    stored_bytes: Mapped[int] = mapped_column(BigInteger)  # 저장(압축) 크기
    content_type: Mapped[str | None] = mapped_column(String(100))
    compression: Mapped[str] = mapped_column(String(16), default="gzip")
    as_of: Mapped[date | None] = mapped_column(Date)
    request_meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    local_present: Mapped[bool] = mapped_column(Boolean, default=True)
    # pending | synced | failed | disabled
    sync_status: Mapped[str] = mapped_column(String(16), default="pending")
    sync_attempts: Mapped[int] = mapped_column(Integer, default=0)
    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sync_error: Mapped[str | None] = mapped_column(Text)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB)
    description: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ════════════════════════════════════════════════════════════
# 기업 및 종목 마스터
# ════════════════════════════════════════════════════════════


class Company(TimestampMixin, Base):
    __tablename__ = "companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    name_eng: Mapped[str | None] = mapped_column(String(300))
    dart_corp_code: Mapped[str | None] = mapped_column(String(8), unique=True)
    crno: Mapped[str | None] = mapped_column(String(20), index=True)  # 법인등록번호
    bizr_no: Mapped[str | None] = mapped_column(String(20))  # 사업자등록번호
    ceo_name: Mapped[str | None] = mapped_column(String(200))
    corp_cls: Mapped[str | None] = mapped_column(String(2))  # DART: Y 유가, K 코스닥, N 코넥스, E 기타
    induty_code: Mapped[str | None] = mapped_column(String(10))
    est_date: Mapped[date | None] = mapped_column(Date)
    acc_month: Mapped[str | None] = mapped_column(String(2))
    homepage: Mapped[str | None] = mapped_column(Text)
    profile: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    dart_modified_date: Mapped[date | None] = mapped_column(Date)

    stocks: Mapped[list[Stock]] = relationship(back_populates="company")


class CompanyIdentifier(Base):
    """기업 식별자 매핑(DART 고유번호·법인등록번호·종목코드 등)의 이력."""

    __tablename__ = "company_identifiers"
    __table_args__ = (UniqueConstraint("company_id", "id_type", "value"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    id_type: Mapped[str] = mapped_column(String(32))  # dart_corp_code | crno | bizr_no | stock_code | isin
    value: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(32))
    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Stock(TimestampMixin, Base):
    """상장 종목. ISIN을 불변 식별자로 사용하고 단축코드는 변경 이력을 남긴다."""

    __tablename__ = "stocks"
    __table_args__ = (Index("ix_stocks_short_code", "short_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    isin: Mapped[str] = mapped_column(String(12), unique=True)
    short_code: Mapped[str] = mapped_column(String(9))
    name: Mapped[str] = mapped_column(String(200))
    market: Mapped[str | None] = mapped_column(String(16))  # KOSPI | KOSDAQ | KONEX
    # stock | preferred | etf | etn | reit | spac | infra | other | unknown
    security_type: Mapped[str] = mapped_column(String(16), default="unknown")
    kis_group_code: Mapped[str | None] = mapped_column(String(4))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id"))
    listing_date: Mapped[date | None] = mapped_column(Date)
    delisting_date: Mapped[date | None] = mapped_column(Date)
    # listed | delisted | unconfirmed(시세에만 보인 과거 종목, v1.1)
    status: Mapped[str] = mapped_column(String(16), default="listed")
    is_suspended: Mapped[bool | None] = mapped_column(Boolean)
    is_administrative: Mapped[bool | None] = mapped_column(Boolean)  # 관리종목
    market_warning_code: Mapped[str | None] = mapped_column(String(4))
    listed_shares: Mapped[int | None] = mapped_column(BigInteger)
    par_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    crno: Mapped[str | None] = mapped_column(String(20))
    flags: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    source_seen: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    company: Mapped[Company | None] = relationship(back_populates="stocks")


class StockCodeHistory(Base):
    """종목명·시장·단축코드·상태 변경 이력."""

    __tablename__ = "stock_code_history"
    __table_args__ = (Index("ix_stock_hist_stock", "stock_id", "detected_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    field: Mapped[str] = mapped_column(String(32))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    effective_date: Mapped[date | None] = mapped_column(Date)  # 제공처 기준일
    source: Mapped[str] = mapped_column(String(32))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MarketCalendar(Base):
    __tablename__ = "market_calendar"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    market: Mapped[str] = mapped_column(String(16), primary_key=True, default="KRX")
    is_open: Mapped[bool] = mapped_column(Boolean)
    source: Mapped[str] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# 시세
# ════════════════════════════════════════════════════════════


class StockPriceDaily(Base):
    """일별 시세. 제공처·수정주가 여부별로 별도 행을 저장한다."""

    __tablename__ = "stock_prices_daily"
    __table_args__ = (Index("ix_prices_date", "trade_date"),)

    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    adjusted: Mapped[bool] = mapped_column(Boolean, primary_key=True)
    open: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    high: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    low: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    close: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    change: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    change_rate: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))  # %
    volume: Mapped[int | None] = mapped_column(BigInteger)  # 주
    trading_value: Mapped[int | None] = mapped_column(Numeric(24, 0))  # 원
    market_cap: Mapped[int | None] = mapped_column(Numeric(24, 0))  # 원
    listed_shares: Mapped[int | None] = mapped_column(BigInteger)
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    raw_object_id: Mapped[int | None] = mapped_column(ForeignKey("storage_objects.id"))
    quality_status: Mapped[str] = mapped_column(String(16), default="unchecked")
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ════════════════════════════════════════════════════════════
# 거시경제(ECOS)
# ════════════════════════════════════════════════════════════


class EconomicIndicatorCatalog(TimestampMixin, Base):
    """수집 대상 경제지표 정의. 코드는 ECOS StatisticItemList 로 검증 후 verified=True."""

    __tablename__ = "economic_indicator_catalog"
    __table_args__ = (UniqueConstraint("stat_code", "item_code1", "item_code2", "cycle"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)  # 내부 식별자 (예: base_rate)
    name: Mapped[str] = mapped_column(String(200))
    category: Mapped[str] = mapped_column(String(32))  # rate | fx | price | growth | money | sentiment
    stat_code: Mapped[str] = mapped_column(String(16))
    item_code1: Mapped[str] = mapped_column(String(32))
    item_code2: Mapped[str] = mapped_column(String(32), default="", server_default="")
    cycle: Mapped[str] = mapped_column(String(2))  # D M Q A SM S
    unit: Mapped[str | None] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)


class EconomicIndicatorValue(Base):
    __tablename__ = "economic_indicators"

    catalog_id: Mapped[int] = mapped_column(
        ForeignKey("economic_indicator_catalog.id", ondelete="CASCADE"), primary_key=True
    )
    period: Mapped[str] = mapped_column(String(10), primary_key=True)  # ECOS TIME (20240131, 202401, 2024Q1 …)
    value: Mapped[Decimal | None] = mapped_column(Numeric(30, 8))
    unit: Mapped[str | None] = mapped_column(String(64))
    raw_object_id: Mapped[int | None] = mapped_column(ForeignKey("storage_objects.id"))
    first_collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EconomicIndicatorRevision(Base):
    """값이 바뀐 경우 이전 값을 보존(당시 알 수 있었던 정보 재현용)."""

    __tablename__ = "economic_indicator_revisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    catalog_id: Mapped[int] = mapped_column(ForeignKey("economic_indicator_catalog.id", ondelete="CASCADE"))
    period: Mapped[str] = mapped_column(String(10))
    old_value: Mapped[Decimal | None] = mapped_column(Numeric(30, 8))
    new_value: Mapped[Decimal | None] = mapped_column(Numeric(30, 8))
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# v0.2 — 지수·시장 분석
# ════════════════════════════════════════════════════════════


class MarketIndexDaily(Base):
    """시장 지수 일봉. 등락은 직전 저장 종가 기준으로 계산해 저장한다."""

    __tablename__ = "market_index_daily"
    __table_args__ = (Index("ix_index_daily_date", "trade_date"),)

    index_code: Mapped[str] = mapped_column(String(8), primary_key=True)  # 0001 코스피 등(KIS 업종코드)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(100))
    open: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    high: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    low: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    close: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    change: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    change_rate: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))  # %
    volume: Mapped[int | None] = mapped_column(BigInteger)
    # 제공처 원값. KIS 지수 누적거래대금 단위는 실측 전(백만원 추정)이므로 분석에는 종목 합계를 쓴다.
    trading_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SectorCode(Base):
    """KIS 업종코드(idxcode.mst). 종목 마스터의 지수업종 분류코드 이름 표시용."""

    __tablename__ = "sector_codes"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    source: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class MarketSummary(Base):
    """시장 종합 분석 결과(프로그램 계산값). AI 요청의 근거 데이터가 된다."""

    __tablename__ = "market_summaries"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    market: Mapped[str] = mapped_column(String(16), primary_key=True)  # KOSPI | KOSDAQ | ALL
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    states: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    # 사용한 데이터셋(provider/dataset) — 이용 권한 판단에 사용
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    coverage: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    algorithm_version: Mapped[str] = mapped_column(String(16))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                  onupdate=func.now())


# ════════════════════════════════════════════════════════════
# v0.2 — AI 작업·콘텐츠
# ════════════════════════════════════════════════════════════


class AiPromptVersion(Base):
    """공통 금융 스킬(job_type='common')과 작업별 프롬프트의 버전."""

    __tablename__ = "ai_prompt_versions"
    __table_args__ = (UniqueConstraint("job_type", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AiJob(Base):
    """AI 작업 대기열. MacBook Worker 가 lease 를 받아 처리하고 결과를 제출한다(Pull 방식)."""

    __tablename__ = "ai_jobs"
    __table_args__ = (
        Index("ix_ai_jobs_pick", "status", "priority", "run_after"),
        Index("uq_ai_jobs_active_dedupe", "dedupe_key", unique=True,
              postgresql_where=text("status IN ('queued','leased')")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(40))
    dedupe_key: Mapped[str | None] = mapped_column(String(200))
    priority: Mapped[int] = mapped_column(Integer, default=50)
    # queued | leased | completed | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), default="queued")
    request_json: Mapped[dict[str, Any]] = mapped_column(JSONB)
    schema_version: Mapped[str] = mapped_column(String(8))
    prompt_version_ids: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    data_as_of: Mapped[str | None] = mapped_column(String(40))
    license_scope: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    lease_owner: Mapped[str | None] = mapped_column(String(100))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    run_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)


class AiJobLog(Base):
    __tablename__ = "ai_job_logs"
    __table_args__ = (Index("ix_ai_job_logs_job", "job_id"), Index("ix_ai_job_logs_event_at", "event", "at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("ai_jobs.id", ondelete="CASCADE"))
    event: Mapped[str] = mapped_column(String(32))  # created | leased | heartbeat | result | failed | expired …
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AiResponse(Base):
    """AI 응답 원문과 검증 결과. 원문은 수정하지 않는다."""

    __tablename__ = "ai_responses"
    __table_args__ = (Index("ix_ai_responses_job", "job_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("ai_jobs.id", ondelete="CASCADE"))
    raw_text: Mapped[str] = mapped_column(Text)
    parsed_json: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    validation: Mapped[dict[str, Any]] = mapped_column(JSONB)  # {passed, errors[], warnings[]}
    model: Mapped[str | None] = mapped_column(String(100))
    ai_provider: Mapped[str | None] = mapped_column(String(100))
    worker: Mapped[str | None] = mapped_column(String(100))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AiStory(Base):
    """발행 단위 콘텐츠. 검증 실패는 held, 통과는 draft(관리자 승인 후 published)."""

    __tablename__ = "ai_stories"
    __table_args__ = (Index("ix_ai_stories_status", "status", "story_type", "published_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("ai_jobs.id", ondelete="SET NULL"))
    response_id: Mapped[int | None] = mapped_column(ForeignKey("ai_responses.id", ondelete="SET NULL"))
    story_type: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(Text)
    subtitle: Mapped[str | None] = mapped_column(Text)
    summary: Mapped[str | None] = mapped_column(Text)
    story: Mapped[str | None] = mapped_column(Text)
    # confirmed_facts, interpretations, possible_causes, uncertainties, watch_points, related_stocks …
    body: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    data_as_of: Mapped[str | None] = mapped_column(String(40))
    confidence: Mapped[str | None] = mapped_column(String(16))
    # draft | held | published | unpublished | rejected
    status: Mapped[str] = mapped_column(String(16), default="draft")
    validation_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    license_scope: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    published_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())

    sources: Mapped[list[AiStorySource]] = relationship(back_populates="story", cascade="all, delete-orphan",
                                                        order_by="AiStorySource.id")


class AiStorySource(Base):
    __tablename__ = "ai_story_sources"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("ai_stories.id", ondelete="CASCADE"), index=True)
    source_key: Mapped[str] = mapped_column(String(40))  # 요청의 sources[].id 또는 응답 근거 순번
    source_type: Mapped[str] = mapped_column(String(32))  # provider | disclosure | web
    ref: Mapped[str | None] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[str | None] = mapped_column(String(40))
    # 시스템이 직접 확인한 출처(요청에 넣은 데이터·DB 공시번호)만 True. 웹 출처는 False(미확인)로 표시.
    verified: Mapped[bool] = mapped_column(Boolean, default=False)

    story: Mapped[AiStory] = relationship(back_populates="sources")


class AiStoryEvent(Base):
    """콘텐츠 수정·발행 이력(수정 전 값 보존)."""

    __tablename__ = "ai_story_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    story_id: Mapped[int] = mapped_column(ForeignKey("ai_stories.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(32))  # created | edited | published | unpublished | held | rejected
    actor: Mapped[str | None] = mapped_column(String(100))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# v0.3 — 투자자 수급·주도주
# ════════════════════════════════════════════════════════════


class InvestorFlowDaily(Base):
    """종목별 투자자 매매동향(일별). KIS investor-trade-by-stock-daily(FHPTJ04160001).

    수량(주)은 단위가 명확하므로 분석에는 `순매수 수량 × 종가` 추정 금액을 쓴다.
    제공처의 순매수 대금 원값은 단위 실측 전이므로 *_value_raw 로만 보존한다.
    """

    __tablename__ = "investor_flows_daily"
    __table_args__ = (Index("ix_investor_flows_date", "trade_date"),)

    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id"), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    close: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    foreign_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    institution_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    individual_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    foreign_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    institution_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    individual_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MarketInvestorFlow(Base):
    """시장별 투자자 매매동향(일별). KIS inquire-investor-daily-by-market(FHPTJ04040000)."""

    __tablename__ = "market_investor_flows"

    market: Mapped[str] = mapped_column(String(16), primary_key=True)  # KOSPI | KOSDAQ
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    provider_code: Mapped[str] = mapped_column(String(32), primary_key=True)
    foreign_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    institution_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    individual_net_qty: Mapped[int | None] = mapped_column(BigInteger)
    foreign_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    institution_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    individual_net_value_raw: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))
    extra: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class AnalysisAlgorithmVersion(Base):
    """분석 알고리즘 파라미터 버전(가중치·임계값). 결과 행은 사용한 버전 id 를 기록한다."""

    __tablename__ = "analysis_algorithm_versions"
    __table_args__ = (UniqueConstraint("kind", "version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))  # leader
    version: Mapped[str] = mapped_column(String(16))  # ls-1, ls-2 …
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LeaderRun(Base):
    """기준일·기간별 주도주 계산 실행 정보(벤치마크, 대상 수, 사용 데이터셋)."""

    __tablename__ = "leader_runs"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    period: Mapped[int] = mapped_column(Integer, primary_key=True)  # 1 | 5 | 20 | 60 | 120 거래일
    algorithm_version_id: Mapped[int] = mapped_column(ForeignKey("analysis_algorithm_versions.id"))
    universe: Mapped[int] = mapped_column(Integer)
    ranked: Mapped[int] = mapped_column(Integer)
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                  onupdate=func.now())


class LeaderScore(Base):
    """종목별 주도주 점수·순위(일별 저장 → 순위 이력·교체 추적·백테스트)."""

    __tablename__ = "leader_scores"
    __table_args__ = (
        Index("ix_leader_scores_rank", "trade_date", "period", "rank_all"),
        Index("ix_leader_scores_stock", "stock_id", "period", "trade_date"),
    )

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    period: Mapped[int] = mapped_column(Integer, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id"), primary_key=True)
    algorithm_version_id: Mapped[int] = mapped_column(ForeignKey("analysis_algorithm_versions.id"))
    market: Mapped[str] = mapped_column(String(16))
    size_bucket: Mapped[str] = mapped_column(String(8))  # large | mid | small
    score: Mapped[float | None] = mapped_column(Float)  # 0~100, 확보 지표만으로 재정규화
    coverage_pct: Mapped[float] = mapped_column(Float)  # 적용된 가중치 합 / 전체 가중치 합
    components: Mapped[dict[str, Any]] = mapped_column(JSONB)
    applied_weights: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rank_all: Mapped[int | None] = mapped_column(Integer)  # 최소 확보율·거래대금 미달이면 None
    rank_market: Mapped[int | None] = mapped_column(Integer)
    rank_size: Mapped[int | None] = mapped_column(Integer)
    labels: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")


class LeaderEvent(Base):
    """주도주 변화 사건(신규·강화·약화·이탈·교체). 같은 사건은 한 번만 기록한다."""

    __tablename__ = "leader_events"
    __table_args__ = (UniqueConstraint("trade_date", "period", "event_type", "stock_id",
                                       name="uq_leader_events", postgresql_nulls_not_distinct=True),
                      Index("ix_leader_events_date", "trade_date"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date)
    period: Mapped[int] = mapped_column(Integer)
    # new_leader | candidate | strengthening | weakening | exit | rotation(시장 단위 사건은 stock_id 없음)
    event_type: Mapped[str] = mapped_column(String(24))
    stock_id: Mapped[int | None] = mapped_column(ForeignKey("stocks.id"))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    ai_job_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# v0.4 사업보고서 분석
# ════════════════════════════════════════════════════════════


class BusinessReport(Base):
    """OpenDART 사업보고서 1건(최종 정정본). 원본 ZIP 은 storage_objects 에 보관하고 추출 결과만 여기 둔다."""

    __tablename__ = "business_reports"
    __table_args__ = (UniqueConstraint("rcept_no"), Index("ix_business_reports_company", "company_id", "rcept_date"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    corp_code: Mapped[str] = mapped_column(String(8))
    rcept_no: Mapped[str] = mapped_column(String(20))
    report_name: Mapped[str] = mapped_column(String(300))
    period_end: Mapped[date | None] = mapped_column(Date)  # 보고서명 "(2025.12)" 에서 읽은 사업연도 말
    rcept_date: Mapped[date] = mapped_column(Date)
    storage_object_id: Mapped[int | None] = mapped_column(ForeignKey("storage_objects.id", ondelete="SET NULL"))
    # fetched | parsed | partial | failed
    status: Mapped[str] = mapped_column(String(16), default="fetched")
    parser_version: Mapped[str | None] = mapped_column(String(16))
    sections_found: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")  # 파일 목록·인코딩 등
    error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    parsed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BusinessReportSection(Base):
    """사업보고서에서 규칙으로 추출한 항목 텍스트(사업의 개요·주요 제품·매출·원재료 등)."""

    __tablename__ = "business_report_sections"

    report_id: Mapped[int] = mapped_column(ForeignKey("business_reports.id", ondelete="CASCADE"),
                                           primary_key=True)
    section_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_titles: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    text: Mapped[str] = mapped_column(Text)
    char_count: Mapped[int] = mapped_column(Integer)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)


# ════════════════════════════════════════════════════════════
# v0.4 테마
# ════════════════════════════════════════════════════════════


class Theme(Base):
    """계층형 테마(대·중·세부). 병합·과거 테마도 지우지 않고 상태로 남긴다."""

    __tablename__ = "themes"
    __table_args__ = (UniqueConstraint("slug"), Index("ix_themes_parent", "parent_id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(80))
    name: Mapped[str] = mapped_column(String(100))
    level: Mapped[int] = mapped_column(Integer)  # 1 대분류 | 2 중분류 | 3 세부
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"))
    # active | candidate(신규 발견, 검토 전) | historical(과거 테마) | merged
    status: Mapped[str] = mapped_column(String(16), default="active")
    lifecycle_state: Mapped[str | None] = mapped_column(String(24))  # v0.4 ④에서 계산
    description: Mapped[str | None] = mapped_column(Text)
    keywords: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    aliases: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    origin: Mapped[str] = mapped_column(String(16), default="admin")  # seed | admin | ai | discovery | naver
    merged_into_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"))
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class ThemeRelationship(Base):
    """유사·연관 테마. (작은 id, 큰 id) 순서로 한 번만 저장한다."""

    __tablename__ = "theme_relationships"
    __table_args__ = (UniqueConstraint("theme_a_id", "theme_b_id", "relation_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    theme_a_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    theme_b_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    relation_type: Mapped[str] = mapped_column(String(16))  # similar | related
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeStock(Base):
    """테마–종목 연결. 해제해도 지우지 않고 status='removed' 로 남긴다."""

    __tablename__ = "theme_stocks"
    __table_args__ = (Index("ix_theme_stocks_stock", "stock_id"),)

    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"), primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"), primary_key=True)
    # direct | indirect | new_business | market_expectation | unverified
    relation_type: Mapped[str] = mapped_column(String(24))
    relevance_score: Mapped[int | None] = mapped_column(Integer)  # 0~100, 근거 없이 임의로 채우지 않음
    rationale: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | removed
    origin: Mapped[str] = mapped_column(String(16), default="admin")  # admin | ai | rule | naver(themes.naver_sync)
    first_linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class ThemeMembershipHistory(Base):
    """테마 구성 변경 이력(추가·수정·해제·병합 이동·분리 이동)."""

    __tablename__ = "theme_membership_history"
    __table_args__ = (Index("ix_theme_history_theme", "theme_id", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    stock_id: Mapped[int | None] = mapped_column(ForeignKey("stocks.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(24))  # added | updated | removed | merged_in | merged_out | split_*
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeEvidence(Base):
    """연결 근거. 사업보고서 발췌는 저장된 원문에 실제로 있는 문장만 허용한다."""

    __tablename__ = "theme_evidence"
    __table_args__ = (Index("ix_theme_evidence_link", "theme_id", "stock_id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    stock_id: Mapped[int | None] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    # business_report | disclosure | news | admin_note | ai
    source_type: Mapped[str] = mapped_column(String(24))
    source_ref: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    excerpt: Mapped[str] = mapped_column(Text)
    url: Mapped[str | None] = mapped_column(Text)
    source_date: Mapped[date | None] = mapped_column(Date)
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeLinkSuggestion(Base):
    """테마–종목 연결 제안(규칙 키워드 일치 또는 AI 분류). 관리자가 승인해야 실제 연결이 된다."""

    __tablename__ = "theme_link_suggestions"
    __table_args__ = (Index("ix_theme_suggestions_status", "status", "created_at"),
                      Index("ix_theme_suggestions_link", "theme_id", "stock_id"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(8))  # rule | ai
    relation_type: Mapped[str] = mapped_column(String(24))
    match_score: Mapped[float | None] = mapped_column(Float)  # 규칙: 키워드 일치 점수(관련성 점수 아님)
    ai_confidence: Mapped[str | None] = mapped_column(String(8))  # low | medium | high
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    reason: Mapped[str | None] = mapped_column(Text)
    rcept_no: Mapped[str | None] = mapped_column(String(20))
    ai_job_id: Mapped[int | None] = mapped_column(BigInteger)
    # pending | accepted | rejected | superseded
    status: Mapped[str] = mapped_column(String(12), default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeCandidate(Base):
    """신규 테마 후보. 시장 동반 움직임 또는 사업보고서(AI 제안)에서 나오며, 관리자 검토 후에만 테마가 된다."""

    __tablename__ = "theme_candidates"
    __table_args__ = (Index("ix_theme_candidates_status", "status", "detected_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(16))  # market | ai_report | admin
    detected_date: Mapped[date] = mapped_column(Date)
    name: Mapped[str | None] = mapped_column(String(100))  # 제안 이름(시장 탐지는 비어 있음)
    description: Mapped[str | None] = mapped_column(Text)
    parent_theme_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"))
    keywords: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    members: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    signature: Mapped[str | None] = mapped_column(String(200))
    ai_job_id: Mapped[int | None] = mapped_column(BigInteger)
    ai_result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # pending | approved | rejected
    status: Mapped[str] = mapped_column(String(12), default="pending")
    theme_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"))
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeScore(Base):
    """테마 관심도(테마 온도) 일별 결과. 확보되지 않은 지표는 빼고 재정규화하며 확보율을 남긴다."""

    __tablename__ = "theme_scores"
    __table_args__ = (Index("ix_theme_scores_date", "trade_date"),)

    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"), primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    period: Mapped[int] = mapped_column(Integer)
    algorithm_version_id: Mapped[int] = mapped_column(ForeignKey("analysis_algorithm_versions.id"))
    score: Mapped[float | None] = mapped_column(Float)
    coverage_pct: Mapped[float] = mapped_column(Float)
    rank: Mapped[int | None] = mapped_column(Integer)
    components: Mapped[dict[str, Any]] = mapped_column(JSONB)
    applied_weights: Mapped[dict[str, Any]] = mapped_column(JSONB)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)  # 평균 수익률·거래대금 비율·상승 비율·구성 종목 등
    member_count: Mapped[int] = mapped_column(Integer)
    lifecycle_state: Mapped[str | None] = mapped_column(String(24))
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ThemeLifecycleHistory(Base):
    """테마 생애주기 상태 변화(신규 등장·관심 증가·확산·강세 유지·집중 상승·둔화·관심 감소·소멸·재부상)."""

    __tablename__ = "theme_lifecycle_history"
    __table_args__ = (UniqueConstraint("theme_id", "trade_date"), Index("ix_theme_lifecycle_date", "trade_date"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    theme_id: Mapped[int] = mapped_column(ForeignKey("themes.id", ondelete="CASCADE"))
    trade_date: Mapped[date] = mapped_column(Date)
    from_state: Mapped[str | None] = mapped_column(String(24))
    to_state: Mapped[str | None] = mapped_column(String(24))
    score: Mapped[float | None] = mapped_column(Float)
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FinancialStatement(Base):
    """OpenDART 정기보고서 재무 주요계정(보고서 1건 × 연결/별도). 정정되면 접수번호가 다른 행을 새로 남긴다.

    accounts: {표준키: {"name", "amount"(당기), "cum"(당기 누적), "prev"(전기), "sj"}} — 원 단위 정수.
    시점 기준 분석은 rcept_date(접수일) ≤ 기준일인 행만 쓴다(정정 전 시점에 정정 수치를 쓰지 않기 위함).
    """

    __tablename__ = "financial_statements"
    __table_args__ = (UniqueConstraint("company_id", "bsns_year", "reprt_code", "fs_div", "rcept_no"),
                      Index("ix_fin_company_period", "company_id", "bsns_year", "reprt_code"),
                      Index("ix_fin_rcept_date", "rcept_date"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    corp_code: Mapped[str] = mapped_column(String(8))
    bsns_year: Mapped[int] = mapped_column(Integer)
    reprt_code: Mapped[str] = mapped_column(String(5))  # 11013 Q1 | 11012 반기 | 11014 Q3 | 11011 사업
    quarter: Mapped[int] = mapped_column(Integer)  # 1~4 (사업보고서 = 4)
    fs_div: Mapped[str] = mapped_column(String(3))  # CFS 연결 | OFS 별도
    rcept_no: Mapped[str] = mapped_column(String(20))
    rcept_date: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str | None] = mapped_column(String(8))
    accounts: Mapped[dict[str, Any]] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(16), default="multi_acnt")  # multi_acnt | full
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HiddenScan(Base):
    """숨은 상승주 탐색 실행 1회(기준일). 당시 조건(params)과 결과 수를 남긴다."""

    __tablename__ = "hidden_scans"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    algorithm_version_id: Mapped[int] = mapped_column(ForeignKey("analysis_algorithm_versions.id"))
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    universe: Mapped[int] = mapped_column(Integer)
    excluded: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    counts: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    meta: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class HiddenStockScore(Base):
    """종목별 숨은 상승주 지표(발견 당시 값). 유형 일치 여부·사유·신규 발견을 함께 저장한다(백테스트의 발견 목록)."""

    __tablename__ = "hidden_stock_scores"
    __table_args__ = (Index("ix_hidden_scores_stock", "stock_id", "trade_date"),)

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey("stocks.id", ondelete="CASCADE"), primary_key=True)
    score: Mapped[float | None] = mapped_column(Float)
    coverage_pct: Mapped[float] = mapped_column(Float)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSONB)
    types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    new_types: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    reasons: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")


class BacktestResult(Base):
    """알고리즘 백테스트 1회. 발견 당시 저장된 목록으로 이후 성과를 계산하며, 성공·실패 사례를 모두 items 에 남긴다."""

    __tablename__ = "backtest_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # hidden | leaders | themes
    params: Mapped[dict[str, Any]] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="done")  # done | failed
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    notes: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    versions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# v0.6 — 금융 아카이브
# ════════════════════════════════════════════════════════════


class MarketSnapshot(Base):
    """시장별 일별 상태(유사 시장·타임머신·장기 분석용). 종목 시세 합계로 계산해 지수 자료 없이도 만든다."""

    __tablename__ = "market_snapshots"

    trade_date: Mapped[date] = mapped_column(Date, primary_key=True)
    market: Mapped[str] = mapped_column(String(16), primary_key=True)  # KOSPI | KOSDAQ
    ret_cw: Mapped[float | None] = mapped_column(Float)  # 시가총액 가중 일간 수익률(%)
    ret_eq: Mapped[float | None] = mapped_column(Float)  # 종목 등락률 중앙값(%)
    up_ratio: Mapped[float | None] = mapped_column(Float)  # 상승 종목 비율(%)
    trading_value: Mapped[int | None] = mapped_column(Numeric(24, 0))  # 종목 거래대금 합계(원)
    stocks: Mapped[int] = mapped_column(Integer, default=0)
    level: Mapped[float | None] = mapped_column(Float)  # ret_cw 누적 수준(첫날 100, 지수 대용)
    features: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    version: Mapped[str] = mapped_column(String(16))
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                  onupdate=func.now())


class CompanyRelationship(Base):
    """기업 간 관계(관계도·지식 그래프). 규칙 제안은 사업보고서 원문 문장을 근거로 남기고 관리자 승인 후 공개한다."""

    __tablename__ = "company_relationships"
    __table_args__ = (UniqueConstraint("from_company_id", "to_company_id", "relation_type"),
                      Index("ix_company_rel_to", "to_company_id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    from_company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    to_company_id: Mapped[int] = mapped_column(ForeignKey("companies.id", ondelete="CASCADE"))
    # affiliate 계열회사 | investment 타법인 출자 | supplier 공급사 | customer 고객사 | competitor 경쟁사 | partner 협력
    relation_type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(12), default="suggested")  # suggested | active | rejected | removed
    origin: Mapped[str] = mapped_column(String(12), default="rule")  # rule | admin | contract(공급계약 공시)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default="[]")
    note: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupplyContractDisclosure(Base):
    """DART 「단일판매·공급계약체결」 공시 기록(relations.contract_sync).

    계약 상대방이 상장사로 확인되면 company_relationships(origin='contract')를 만들고 relationship_id 로 잇는다.
    상대방이 가려졌거나(공시유보·비공개) 비상장이면 관계 없이 이 기록만 남긴다.
    """

    __tablename__ = "supply_contract_disclosures"
    __table_args__ = (Index("ix_supply_contract_company", "company_id", "rcept_date"),
                      Index("ix_supply_contract_status", "status"))

    rcept_no: Mapped[str] = mapped_column(String(20), primary_key=True)
    corp_code: Mapped[str | None] = mapped_column(String(8))
    corp_name: Mapped[str | None] = mapped_column(String(200))
    stock_code: Mapped[str | None] = mapped_column(String(9))
    company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    report_name: Mapped[str] = mapped_column(Text)
    rcept_date: Mapped[date | None] = mapped_column(Date)
    is_correction: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    contract_name: Mapped[str | None] = mapped_column(Text)
    counterparty_name: Mapped[str | None] = mapped_column(Text)
    counterparty_company_id: Mapped[int | None] = mapped_column(ForeignKey("companies.id", ondelete="SET NULL"))
    amount: Mapped[Decimal | None] = mapped_column(Numeric(24, 0))  # 계약금액(원)
    sales_ratio: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))  # 최근 매출액 대비(%)
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    contract_date: Mapped[date | None] = mapped_column(Date)
    # linked(관계 생성·근거 추가) | existing(다른 출처 관계가 이미 있어 그대로 둠) | masked(상대방 가림)
    # | unlisted(비상장·상장사로 확인 안 됨) | self(자기 자신) | ambiguous(이름이 여러 기업과 일치) | parse_failed
    # | no_company(공시 회사가 기업 목록에 없음)
    status: Mapped[str] = mapped_column(String(16))
    relationship_id: Mapped[int | None] = mapped_column(ForeignKey("company_relationships.id", ondelete="SET NULL"))
    url: Mapped[str | None] = mapped_column(Text)
    storage_object_id: Mapped[int | None] = mapped_column(BigInteger)
    fields: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")  # 읽어낸 항목 원문
    parser_version: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


# ── v0.7 개인화 ────────────────────────────────────────────────
class User(Base):
    """누니 ID 로 로그인한 회원. 개인 설정·텔레그램 연결만 담는다(비밀번호 없음).

    이메일은 누니 ID 가 준 값을 그대로 두며 다른 회원·공개 화면에 보이지 않는다.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    nuni_sub: Mapped[str] = mapped_column(String(64), unique=True)
    nickname: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(200))
    # {"price_move_pct": 5, "alerts": {...}, "telegram": {"daily": bool, "weekly": bool, "alerts": bool}}
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    telegram_chat_id: Mapped[str | None] = mapped_column(String(32))
    telegram_linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_code_hash: Mapped[str | None] = mapped_column(String(64))  # 연결 코드는 해시만 저장
    telegram_code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WatchlistItem(Base):
    """관심 종목·관심 테마."""

    __tablename__ = "watchlist_items"
    __table_args__ = (UniqueConstraint("user_id", "item_type", "ref"), Index("ix_watchlist_ref", "item_type", "ref"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    item_type: Mapped[str] = mapped_column(String(8))  # stock | theme
    ref: Mapped[str] = mapped_column(String(80))  # 종목코드 | 테마 slug
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UserNotification(Base):
    """관심 종목·테마 변화 알림. 생성 때 공개 권한을 확인하고, 보여줄 때 다시 확인한다(datasets)."""

    __tablename__ = "user_notifications"
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key"), Index("ix_user_notif_user", "user_id", "created_at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(24))  # price_move | leader_event | hidden_new | theme_lifecycle | ...
    item_type: Mapped[str] = mapped_column(String(8))
    ref: Mapped[str] = mapped_column(String(80))
    trade_date: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(Text)
    body: Mapped[str | None] = mapped_column(Text)
    link: Mapped[str | None] = mapped_column(String(200))
    datasets: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")
    dedupe_key: Mapped[str] = mapped_column(String(120))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class FinanceReport(Base):
    """일간·주간 금융 리포트. 만든 시점의 저장 결과를 그대로 보관한다(섹션마다 datasets)."""

    __tablename__ = "finance_reports"
    __table_args__ = (UniqueConstraint("kind", "period_end"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))  # daily | weekly
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(Text)
    sections: Mapped[dict[str, Any]] = mapped_column(JSONB)
    version: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class TelegramDelivery(Base):
    """텔레그램 발송 기록(본문 없이 종류·결과만). 같은 브리핑을 두 번 보내지 않기 위해 쓴다."""

    __tablename__ = "telegram_deliveries"
    __table_args__ = (UniqueConstraint("user_id", "kind", "period"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # daily | weekly | test
    period: Mapped[str] = mapped_column(String(32))  # 기준일 등
    status: Mapped[str] = mapped_column(String(16))  # sent | failed | skipped
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ════════════════════════════════════════════════════════════
# 정식 서비스 점검 (v1.0)
# ════════════════════════════════════════════════════════════
class DataAccuracyRun(Base):
    """데이터 정확성 점검 실행 기록. 항목별 결과(상태·건수·예시)를 그대로 보관한다."""

    __tablename__ = "data_accuracy_runs"
    __table_args__ = (Index("ix_accuracy_runs_as_of", "as_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    as_of: Mapped[date] = mapped_column(Date)
    days: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))  # ok | warning | error
    checks: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RadarBar(Base):
    __tablename__ = 'radar_bars'
    stock_id: Mapped[int] = mapped_column(ForeignKey('stocks.id'), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    open: Mapped[float] = mapped_column(Float)
    high: Mapped[float] = mapped_column(Float)
    low: Mapped[float] = mapped_column(Float)
    close: Mapped[float] = mapped_column(Float)
    volume: Mapped[float] = mapped_column(Float)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RadarSignal(Base):
    __tablename__ = 'radar_signals'
    __table_args__ = (UniqueConstraint('stock_id','at','version'), Index('ix_radar_signals_at','at'))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    stock_id: Mapped[int] = mapped_column(ForeignKey('stocks.id'))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    version: Mapped[str] = mapped_column(String(32))
    score: Mapped[float] = mapped_column(Float)
    features: Mapped[dict] = mapped_column(JSONB)


class RadarResult(Base):
    __tablename__ = 'radar_results'
    signal_id: Mapped[int] = mapped_column(ForeignKey('radar_signals.id'), primary_key=True)
    horizon: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(24))
    net_return: Mapped[float | None] = mapped_column(Float)
    entry_price: Mapped[float | None] = mapped_column(Float)
    exit_price: Mapped[float | None] = mapped_column(Float)
    cost_bps: Mapped[float] = mapped_column(Float)
    evaluated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class RadarLiveLatest(Base):
    __tablename__ = 'radar_live_latest'
    code: Mapped[str] = mapped_column(String(6), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class OutlookSnapshot(Base):
    __tablename__ = 'outlook_snapshots'
    target_date: Mapped[date] = mapped_column(Date, primary_key=True)
    phase: Mapped[str] = mapped_column(String(12), primary_key=True)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    price_date: Mapped[date] = mapped_column(Date, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    datasets: Mapped[list[str]] = mapped_column(JSONB, nullable=False)


class OutlookDisclosure(Base):
    __tablename__ = 'outlook_disclosures'
    __table_args__ = (Index('ix_outlook_disclosures_date', 'received_date'),)
    receipt: Mapped[str] = mapped_column(String(20), primary_key=True)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class OutlookNews(Base):
    __tablename__ = 'outlook_news'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class PredictionObservation(Base):
    __tablename__ = 'prediction_observations'
    kind: Mapped[str] = mapped_column(String(24), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSONB)


class PredictionRun(Base):
    __tablename__ = 'prediction_runs'
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict] = mapped_column(JSONB)


class IntradaySnapshot(Base):
    """장중 시장 요약 최신 스냅샷(1행). intraday 워커가 NAS 에서 계산해 저장하고 공개 API 는 이 행만 읽는다."""
    __tablename__ = 'intraday_snapshots'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trade_date: Mapped[date] = mapped_column(Date)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSONB)
    state: Mapped[dict] = mapped_column(JSONB)
    last_error: Mapped[str | None] = mapped_column(Text)
    error_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
