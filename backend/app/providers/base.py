"""금융 데이터 Provider 공통 인터페이스.

모든 제공처 모듈은 BaseProvider 를 상속하며 다음을 공통으로 제공받는다.
- 초당 호출 제한(토큰 버킷)과 일일 호출 한도 확인
- 재시도 가능한 오류에 대한 지수 백오프(+지터) 자동 재시도
- 동일 요청의 짧은 시간 내 중복 호출 방지(응답 캐시)
- API 사용량 기록(UsageRecorder)
- 원본 응답 보관(RawArchive)
- 로그·오류 메시지의 비밀정보 마스킹
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

import httpx

from app.core.config import Settings
from app.core.security import mask_text

log = logging.getLogger(__name__)


# ── 오류 ────────────────────────────────────────────────────────
class ProviderError(Exception):
    retryable: bool = False

    def __init__(self, provider: str, message: str, *, code: str | None = None, retryable: bool | None = None):
        self.provider = provider
        self.code = code
        if retryable is not None:
            self.retryable = retryable
        super().__init__(f"[{provider}] {message}" + (f" (code={code})" if code else ""))


class NotConfiguredError(ProviderError):
    """인증키가 설정되지 않음."""


class AuthError(ProviderError):
    """인증 실패(키 오류, 토큰 만료 등)."""


class RateLimitError(ProviderError):
    retryable = True


class QuotaExceededError(ProviderError):
    """일일 호출 한도 초과. 자동 재시도하지 않는다."""


class NoDataError(ProviderError):
    """정상 응답이지만 해당 조건의 데이터가 없음."""


class TransientError(ProviderError):
    retryable = True


class ResponseFormatError(ProviderError):
    """응답 구조가 문서와 다름."""


# ── 보조 타입 ───────────────────────────────────────────────────
@dataclass(frozen=True)
class Capability:
    key: str
    name: str
    endpoint: str
    implemented: bool
    notes: str = ""


@dataclass
class ConnectionTestResult:
    provider: str
    ok: bool
    status: str  # ok | not_configured | auth_failed | error
    message: str
    checked_endpoint: str | None = None
    latency_ms: int | None = None
    sample: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "ok": self.ok,
            "status": self.status,
            "message": self.message,
            "checked_endpoint": self.checked_endpoint,
            "latency_ms": self.latency_ms,
            "sample": self.sample,
        }


@dataclass
class RawPayload:
    """원본 응답(보관용)."""

    dataset: str
    content: bytes
    content_type: str
    as_of: date | None = None
    request_meta: dict[str, Any] = field(default_factory=dict)


class UsageRecorder(Protocol):
    def record(
        self,
        *,
        provider_code: str,
        endpoint: str,
        tr_id: str | None,
        http_status: int | None,
        provider_status: str | None,
        ok: bool,
        duration_ms: int,
        attempt: int,
        error: str | None,
    ) -> None: ...

    def count_today(self, provider_code: str) -> int: ...


class NullUsageRecorder:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.records.append(kwargs)

    def count_today(self, provider_code: str) -> int:
        return sum(1 for r in self.records if r["provider_code"] == provider_code)


class RawArchive(Protocol):
    def save(self, provider_code: str, payload: RawPayload) -> int | None: ...


# ── 호출 제한 ───────────────────────────────────────────────────
class TokenBucket:
    """스레드 안전 토큰 버킷. rate = 초당 허용 호출 수."""

    def __init__(self, rate: float, burst: int | None = None, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.rate = rate
        self.capacity = max(1, burst if burst is not None else int(rate) or 1)
        self._tokens = float(self.capacity)
        self._clock = clock
        self._sleep = sleep
        self._last = clock()
        self._lock = threading.Lock()

    def acquire(self) -> float:
        """토큰 하나를 얻을 때까지 대기. 대기한 시간(초)을 반환."""
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock()
                self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= 1:
                    self._tokens -= 1
                    return waited
                need = (1 - self._tokens) / self.rate
            self._sleep(need)
            waited += need


def backoff_delay(attempt: int, base: float, cap: float) -> float:
    """지수 백오프 + full jitter."""
    exp = min(cap, base * (2 ** (attempt - 1)))
    return random.uniform(exp / 2, exp)


# ── 기반 클래스 ─────────────────────────────────────────────────
class BaseProvider(ABC):
    code: str = ""
    name: str = ""
    official_docs: str = ""

    #: 응답 캐시(중복 요청 방지) TTL(초). 0이면 비활성.
    dedupe_ttl_seconds: float = 2.0

    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
        usage: UsageRecorder | None = None,
        archive: RawArchive | None = None,
        rate_limit_per_sec: float | None = None,
        daily_limit: int | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.settings = settings
        self.client = client or httpx.Client(timeout=settings.http_timeout_seconds)
        self.usage = usage or NullUsageRecorder()
        self.archive = archive
        self.daily_limit = daily_limit
        self._sleep = sleep
        self.bucket = TokenBucket(rate_limit_per_sec or self.default_rate_limit(), sleep=sleep)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_lock = threading.Lock()
        self._inflight: dict[str, threading.Lock] = {}

    # 하위 클래스 구현 ------------------------------------------------
    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def capabilities(self) -> list[Capability]: ...

    @abstractmethod
    def test_connection(self) -> ConnectionTestResult: ...

    def default_rate_limit(self) -> float:
        return 5.0

    def secret_values(self) -> list[str]:
        from app.core.security import runtime_secrets

        return [*self.settings.secret_values(), *runtime_secrets()]

    # 공통 유틸 -----------------------------------------------------
    def require_configured(self) -> None:
        if not self.is_configured():
            raise NotConfiguredError(self.code, "인증키가 설정되지 않았습니다(.env 확인)")

    def mask(self, text: str) -> str:
        return mask_text(text, self.secret_values())

    def _check_quota(self) -> None:
        if self.daily_limit is not None:
            used = self.usage.count_today(self.code)
            if used >= self.daily_limit:
                raise QuotaExceededError(
                    self.code, f"일일 호출 한도 도달 ({used}/{self.daily_limit})", code="DAILY_QUOTA"
                )

    def _cache_key(self, method: str, url: str, params: Any, body: Any, extra: Any) -> str:
        raw = json.dumps([method, url, params, body, extra], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def call(
        self,
        method: str,
        url: str,
        *,
        endpoint: str,
        parse: Callable[[httpx.Response], Any],
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        tr_id: str | None = None,
        max_retries: int | None = None,
        use_cache: bool = True,
        on_auth_error: Callable[[], dict[str, str] | None] | None = None,
    ) -> Any:
        """제한·재시도·기록을 적용해 호출하고 parse(response) 결과를 반환한다.

        parse 는 제공처별 결과코드를 해석해 ProviderError 계열을 던질 수 있다.
        on_auth_error 가 주어지면 AuthError 발생 시 한 번 호출해 새 헤더로 재시도한다(토큰 재발급).
        """
        max_retries = self.settings.http_max_retries if max_retries is None else max_retries
        key = self._cache_key(method, url, params, json_body, tr_id) if use_cache and self.dedupe_ttl_seconds else None

        if key:
            cached = self._cache_get(key)
            if cached is not None:
                return cached
            lock = self._inflight.setdefault(key, threading.Lock())
        else:
            lock = threading.Lock()

        with lock:  # 동시 동일 요청은 하나만 실제 호출
            if key:
                cached = self._cache_get(key)
                if cached is not None:
                    return cached
            result = self._call_with_retries(
                method, url, endpoint=endpoint, parse=parse, params=params, json_body=json_body,
                headers=headers or {}, tr_id=tr_id, max_retries=max_retries, on_auth_error=on_auth_error,
            )
            if key:
                with self._cache_lock:
                    self._cache[key] = (time.monotonic() + self.dedupe_ttl_seconds, result)
                    # 만료된 캐시/락 정리(장시간 실행 Worker의 메모리 증가 방지)
                    now = time.monotonic()
                    for k in [k for k, (exp, _) in self._cache.items() if exp <= now]:
                        self._cache.pop(k, None)
                        self._inflight.pop(k, None)
            return result

    def _cache_get(self, key: str) -> Any:
        with self._cache_lock:
            item = self._cache.get(key)
            if item and item[0] > time.monotonic():
                return item[1]
            if item:
                self._cache.pop(key, None)
        return None

    def _call_with_retries(self, method, url, *, endpoint, parse, params, json_body, headers, tr_id,
                           max_retries, on_auth_error):
        attempt = 0
        auth_retried = False
        while True:
            attempt += 1
            self._check_quota()
            self.bucket.acquire()
            started = time.monotonic()
            http_status: int | None = None
            provider_status: str | None = None
            try:
                resp = self.client.request(method, url, params=params, json=json_body, headers=headers)
                http_status = resp.status_code
                result = parse(resp)
                provider_status = getattr(result, "provider_status", None) or "ok"
                self._record(endpoint, tr_id, http_status, provider_status, True, started, attempt, None)
                return result
            except ProviderError as e:
                # 제공처가 오류 메시지에 키를 되돌려주는 경우까지 대비해 예외 메시지를 마스킹
                e.args = (self.mask(str(e)),)
                self._record(endpoint, tr_id, http_status, e.code, False, started, attempt, str(e))
                if isinstance(e, AuthError) and on_auth_error and not auth_retried:
                    new_headers = on_auth_error()
                    if new_headers:
                        headers = {**headers, **new_headers}
                        auth_retried = True
                        continue
                if e.retryable and attempt <= max_retries:
                    self._backoff(attempt, e)
                    continue
                raise
            except (httpx.TimeoutException, httpx.TransportError) as e:
                msg = self.mask(f"{type(e).__name__}: {e}")
                self._record(endpoint, tr_id, http_status, "transport_error", False, started, attempt, msg)
                if attempt <= max_retries:
                    self._backoff(attempt, e)
                    continue
                raise TransientError(self.code, msg, code="TRANSPORT") from None

    def _backoff(self, attempt: int, err: Exception) -> None:
        delay = backoff_delay(attempt, self.settings.http_backoff_base_seconds, self.settings.http_backoff_max_seconds)
        if isinstance(err, RateLimitError):
            delay = max(delay, 1.0)
        log.warning("%s 재시도 %d회차, %.1fs 대기: %s", self.code, attempt, delay, self.mask(str(err)))
        self._sleep(delay)

    def _record(self, endpoint, tr_id, http_status, provider_status, ok, started, attempt, error) -> None:
        try:
            self.usage.record(
                provider_code=self.code,
                endpoint=endpoint,
                tr_id=tr_id,
                http_status=http_status,
                provider_status=provider_status,
                ok=ok,
                duration_ms=int((time.monotonic() - started) * 1000),
                attempt=attempt,
                error=self.mask(error) if error else None,
            )
        except Exception:  # 사용량 기록 실패가 수집을 멈추지 않도록
            log.exception("API 사용량 기록 실패")

    def save_raw(self, payload: RawPayload) -> int | None:
        if self.archive is None:
            return None
        payload.request_meta = _scrub_meta(payload.request_meta)
        return self.archive.save(self.code, payload)

    def http_error(self, resp: httpx.Response) -> ProviderError:
        """HTTP 상태코드 기반 공통 오류 분류."""
        body = self.mask(resp.text[:300])
        if resp.status_code == 429:
            return RateLimitError(self.code, f"HTTP 429: {body}", code="HTTP_429")
        if resp.status_code in (401, 403):
            return AuthError(self.code, f"HTTP {resp.status_code}: {body}", code=f"HTTP_{resp.status_code}")
        if resp.status_code >= 500:
            return TransientError(self.code, f"HTTP {resp.status_code}: {body}", code=f"HTTP_{resp.status_code}")
        return ProviderError(self.code, f"HTTP {resp.status_code}: {body}", code=f"HTTP_{resp.status_code}")


def _scrub_meta(meta: dict[str, Any]) -> dict[str, Any]:
    from app.core.security import mask_mapping

    return mask_mapping(meta)


def to_decimal_str(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    return s if s not in ("", "-") else None
