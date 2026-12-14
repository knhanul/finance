"""Provider 인스턴스 생성과 DB 기반 부가 기능(사용량 기록, 토큰 저장)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.timeutil import KST, now_kst, now_utc
from app.db.models import ApiUsageLog, DataProvider, ProviderAuthToken
from app.providers.base import BaseProvider
from app.providers.dart import DartProvider
from app.providers.ecos import EcosProvider
from app.providers.kis import KisProvider
from app.providers.naver import NaverFinanceProvider
from app.providers.public_data import PublicDataProvider
from app.storage.archive import LocalRawArchive

PROVIDER_CLASSES: dict[str, type[BaseProvider]] = {
    "kis": KisProvider,
    "public_data": PublicDataProvider,
    "dart": DartProvider,
    "ecos": EcosProvider,
    "naver": NaverFinanceProvider,
}

# 교차 검증 우선순위: 공공데이터(확정 종가) → KIS
DEFAULT_PRIORITY = {"public_data": 10, "kis": 20, "dart": 30, "ecos": 40, "naver": 50}


class DbUsageRecorder:
    def __init__(self, session_factory: sessionmaker[Session], job_id: int | None = None):
        self.sf = session_factory
        self.job_id = job_id
        self._count_cache: dict[str, tuple[datetime, int]] = {}

    def record(self, **kw) -> None:
        with self.sf() as s:
            s.add(ApiUsageLog(job_id=self.job_id, **kw))
            s.commit()
        code = kw["provider_code"]
        if code in self._count_cache:
            ts, n = self._count_cache[code]
            self._count_cache[code] = (ts, n + 1)

    def count_today(self, provider_code: str) -> int:
        """KST 기준 오늘 호출 수. 30초간 캐시해 DB 부하를 줄인다."""
        cached = self._count_cache.get(provider_code)
        now = now_utc()
        if cached and now - cached[0] < timedelta(seconds=30):
            return cached[1]
        start = now_kst().replace(hour=0, minute=0, second=0, microsecond=0)
        with self.sf() as s:
            n = s.scalar(
                select(func.count()).select_from(ApiUsageLog).where(
                    ApiUsageLog.provider_code == provider_code, ApiUsageLog.requested_at >= start
                )
            ) or 0
        self._count_cache[provider_code] = (now, n)
        return n


class DbTokenStore:
    def __init__(self, session_factory: sessionmaker[Session]):
        self.sf = session_factory

    def load(self, provider_code: str, environment: str):
        with self.sf() as s:
            row = s.get(ProviderAuthToken, (provider_code, environment))
            if row is None:
                return None
            exp = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=KST)
            return row.access_token, exp

    def save(self, provider_code: str, environment: str, token: str, expires_at: datetime) -> None:
        with self.sf() as s:
            stmt = insert(ProviderAuthToken).values(
                provider_code=provider_code, environment=environment, access_token=token,
                expires_at=expires_at, issued_at=now_utc(),
            ).on_conflict_do_update(
                index_elements=["provider_code", "environment"],
                set_={"access_token": token, "expires_at": expires_at, "issued_at": now_utc()},
            )
            s.execute(stmt)
            s.commit()


def build_provider(code: str, settings: Settings, session_factory: sessionmaker[Session], *,
                   job_id: int | None = None, archive: bool = True) -> BaseProvider:
    """DB 에 저장된(관리자 화면 입력) 키를 반영한 설정으로 Provider 를 만든다.

    작업마다 새로 만들므로 화면에서 키를 바꾸면 재시작 없이 다음 작업부터 적용된다.
    """
    from app.services.credentials import effective_settings

    with session_factory() as s:
        settings = effective_settings(settings, s)
    cls = PROVIDER_CLASSES[code]
    kw: dict = {"usage": DbUsageRecorder(session_factory, job_id)}
    if archive:
        kw["archive"] = LocalRawArchive(settings, session_factory)
    with session_factory() as s:
        row = s.get(DataProvider, code)
        if row is not None:
            if row.daily_limit is not None:
                kw["daily_limit"] = row.daily_limit
    if code == "kis":
        kw["token_store"] = DbTokenStore(session_factory)
    provider = cls(settings, **kw)
    if row is not None and row.rate_limit_per_sec:
        from app.providers.base import TokenBucket

        provider.bucket = TokenBucket(row.rate_limit_per_sec)
    return provider


def provider_enabled(session: Session, code: str) -> bool:
    row = session.get(DataProvider, code)
    return bool(row is None or row.enabled)
