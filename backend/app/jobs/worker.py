"""데이터 수집 Worker 와 스케줄러.

실행:
  python -m app.cli worker      # 작업 대기열 처리
  python -m app.cli scheduler   # 일정에 따라 작업 등록
두 프로세스는 독립적으로 재시작할 수 있다. 상태는 모두 PostgreSQL 에 있다.
"""

from __future__ import annotations

import logging
import os
import socket
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.timeutil import KST, now_kst, now_utc
from app.db.models import DataProvider, SystemSetting
from app.jobs import queue
from app.jobs.handlers import REGISTRY, JobContext, collection_blocked
from app.providers.base import NotConfiguredError, ProviderError, QuotaExceededError

log = logging.getLogger(__name__)


def worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def run_one(sf: sessionmaker[Session], settings: Settings, wid: str | None = None,
            job_types: list[str] | None = None) -> int | None:
    """대기 작업 하나를 처리. 처리한 job id(없으면 None)."""
    wid = wid or worker_id()
    with sf() as session:
        job = queue.claim(session, wid, job_types)
        if job is None:
            return None
        spec = REGISTRY.get(job.job_type)
        if spec is None:
            queue.fail(session, job, f"알 수 없는 작업 유형: {job.job_type}", retryable=False,
                       error_type="unknown_type")
            return job.id
        if reason := collection_blocked(settings, job.job_type):
            # 수집은 외부 시스템 담당(external) — 이미 대기열에 있던 수집 작업도 외부 API 를 부르지 않고 취소한다
            job.status, job.finished_at, job.error = "cancelled", now_utc(), reason
            job.locked_by = job.locked_at = None
            session.commit()
            log.info("수집 작업 취소 #%s %s: 외부 수집(COLLECTION_SOURCE=external)", job.id, job.job_type)
            return job.id
        if spec.provider:
            prov = session.get(DataProvider, spec.provider)
            if prov is not None and not prov.enabled:
                queue.fail(session, job, f"제공처 비활성화: {spec.provider}", retryable=False,
                           error_type="provider_disabled")
                return job.id
        ctx = JobContext(session=session, settings=settings, session_factory=sf, job_id=job.id)
        started = time.monotonic()
        try:
            result = spec.run(ctx, dict(job.params or {}))
            result = {**(result or {}), "elapsed_sec": round(time.monotonic() - started, 2)}
            queue.complete(session, job, result)
            _provider_status(session, spec.provider, ok=True)
            log.info("작업 완료 #%s %s %s", job.id, job.job_type, result)
        except NotConfiguredError as e:
            session.rollback()
            queue.fail(session, job, str(e), retryable=False, error_type="not_configured")
            _provider_status(session, spec.provider, ok=False, error=str(e))
        except QuotaExceededError as e:
            session.rollback()
            # 다음날 00:10(KST)까지 미룬다. 시도 횟수는 소모하지 않는다.
            tomorrow = (now_kst() + timedelta(days=1)).replace(hour=0, minute=10, second=0, microsecond=0)
            job.attempts = max(0, job.attempts - 1)
            queue.fail(session, job, str(e), retryable=True, error_type="quota_exceeded")
            if job.status == "queued":
                job.run_after = tomorrow
                session.commit()
            _provider_status(session, spec.provider, ok=False, error=str(e))
        except (ProviderError, ValueError, LookupError) as e:
            session.rollback()
            retryable = isinstance(e, ProviderError) and (e.retryable or e.code is None)
            queue.fail(session, job, str(e), retryable=retryable, error_type=type(e).__name__,
                       context={"code": getattr(e, "code", None)})
            _provider_status(session, spec.provider, ok=False, error=str(e))
            log.warning("작업 실패 #%s %s: %s", job.id, job.job_type, e)
        except Exception as e:  # noqa: BLE001
            session.rollback()
            log.exception("작업 예외 #%s %s", job.id, job.job_type)
            queue.fail(session, job, f"{type(e).__name__}: {e}", retryable=True, error_type="exception")
        return job.id


def _provider_status(session: Session, code: str | None, *, ok: bool, error: str | None = None) -> None:
    if not code:
        return
    row = session.get(DataProvider, code)
    if row is None:
        return
    if ok:
        row.last_success_at = now_utc()
    else:
        row.last_error_at, row.last_error = now_utc(), (error or "")[:2000]
    session.commit()


def worker_loop(sf: sessionmaker[Session], settings: Settings, *, once: bool = False) -> None:
    wid = worker_id()
    log.info("Worker 시작 %s", wid)
    last_stale_check = 0.0
    while True:
        if time.monotonic() - last_stale_check > 300:
            with sf() as s:
                n = queue.requeue_stale(s)
                if n:
                    log.warning("멈춘 작업 %d건 재등록", n)
            last_stale_check = time.monotonic()
        jid = run_one(sf, settings, wid)
        if once:
            return
        if jid is None:
            time.sleep(settings.worker_poll_seconds)


# ── 스케줄러 ─────────────────────────────────────────────────────
SCHEDULE_KEY = "collection_schedule"
STATE_KEY = "scheduler_state"

# 시각은 KST. 공공데이터 시세는 기준일 다음 영업일 오후 갱신으로 알려져 있어 13:30 이후로 배치(실측 후 조정).
DEFAULT_SCHEDULE: list[dict[str, Any]] = [
    {"id": "dart_corp", "time": "06:00", "days": "daily", "job_type": "dart.corp_code_sync", "enabled": True},
    {"id": "kis_master", "time": "07:30", "days": "weekdays", "job_type": "kis.master_sync", "enabled": True},
    {"id": "listed", "time": "13:30", "days": "weekdays", "job_type": "public_data.listed_sync", "enabled": True},
    {"id": "prices", "time": "13:45", "days": "weekdays", "job_type": "public_data.daily_prices", "enabled": True},
    {"id": "kis_holidays", "time": "07:00", "days": "weekdays", "job_type": "kis.holidays", "enabled": True},
    {"id": "kis_sectors", "time": "07:35", "days": "weekdays", "job_type": "kis.sector_sync", "enabled": True},
    {"id": "kis_index", "time": "15:50", "days": "weekdays", "job_type": "kis.index_daily", "enabled": True},
    {"id": "market_summary", "time": "14:30", "days": "weekdays", "job_type": "analysis.market_summary",
     "enabled": True},
    {"id": "ai_market_summary", "time": "14:40", "days": "weekdays", "job_type": "ai.enqueue", "enabled": True,
     "params": {"job_type": "market-summary"}},
    {"id": "ai_daily_story", "time": "14:45", "days": "weekdays", "job_type": "ai.enqueue", "enabled": True,
     "params": {"job_type": "daily-story"}},
    {"id": "kis_market_flows", "time": "14:05", "days": "weekdays", "job_type": "kis.market_flows", "enabled": True},
    {"id": "kis_stock_flows", "time": "14:10", "days": "weekdays", "job_type": "kis.investor_flows", "enabled": True},
    {"id": "leaders", "time": "14:35", "days": "weekdays", "job_type": "analysis.leaders", "enabled": True},
    {"id": "ai_market_leaders", "time": "14:50", "days": "weekdays", "job_type": "ai.enqueue", "enabled": True,
     "params": {"job_type": "market-leaders"}},
    {"id": "theme_scores", "time": "14:40", "days": "weekdays", "job_type": "themes.scores", "enabled": True},
    {"id": "theme_discover", "time": "14:45", "days": "weekdays", "job_type": "themes.discover", "enabled": True},
    # 사업보고서 규칙 분류·관계 제안은 수동·보조용(네이버 테마·공급계약 공시가 기본 출처) — 기본 꺼짐
    {"id": "theme_rule_classify", "time": "03:10", "days": "daily", "job_type": "themes.rule_classify",
     "enabled": False},
    {"id": "theme_ai_classify", "time": "03:20", "days": "daily", "job_type": "themes.ai_classify", "enabled": True,
     "params": {"limit": 20}},
    {"id": "ai_theme_analysis", "time": "14:55", "days": "weekdays", "job_type": "ai.enqueue", "enabled": True,
     "params": {"job_type": "theme-analysis"}},
    {"id": "hidden_scan", "time": "15:00", "days": "weekdays", "job_type": "analysis.hidden", "enabled": True},
    {"id": "market_snapshots", "time": "15:05", "days": "weekdays", "job_type": "archive.snapshots",
     "enabled": True},
    {"id": "relation_suggest", "time": "03:30", "days": "daily", "job_type": "relations.suggest", "enabled": False},
    {"id": "user_alerts", "time": "15:15", "days": "weekdays", "job_type": "alerts.generate", "enabled": True},
    {"id": "daily_report", "time": "15:20", "days": "weekdays", "job_type": "reports.build", "enabled": True,
     "params": {"kind": "daily"}},
    {"id": "data_accuracy", "time": "15:30", "days": "weekdays", "job_type": "quality.accuracy", "enabled": True},
    {"id": "telegram_daily", "time": "15:40", "days": "weekdays", "job_type": "telegram.briefing", "enabled": True,
     "params": {"kind": "daily"}},
    {"id": "weekly_report", "time": "08:10", "days": "saturday", "job_type": "reports.build", "enabled": True,
     "params": {"kind": "weekly"}},
    {"id": "ai_weekly_story", "time": "08:20", "days": "saturday", "job_type": "ai.enqueue", "enabled": True,
     "params": {"job_type": "weekly-story"}},
    {"id": "telegram_weekly", "time": "09:10", "days": "saturday", "job_type": "telegram.briefing", "enabled": True,
     "params": {"kind": "weekly"}},
    {"id": "dart_financials", "time": "21:00", "days": "weekdays", "job_type": "dart.financials", "enabled": True},
    {"id": "missing", "time": "23:30", "days": "daily", "job_type": "quality.missing_scan", "enabled": True},
    {"id": "nas", "time": "02:00", "days": "daily", "job_type": "nas.sync", "enabled": True,
     "params": {"limit": 20000}},
    {"id": "backup_nas", "time": "03:00", "days": "daily", "job_type": "backup.nas_upload", "enabled": True},
]


def get_schedule(session: Session) -> list[dict[str, Any]]:
    row = session.get(SystemSetting, SCHEDULE_KEY)
    if row is None:
        row = SystemSetting(key=SCHEDULE_KEY, value=DEFAULT_SCHEDULE,
                            description="자동 수집 일정(KST). 관리자 화면에서 변경 가능")
        session.add(row)
        session.commit()
    _merge_new_defaults(session, row)
    return list(row.value)


DEFAULTS_SEEN_KEY = "collection_schedule_defaults_seen"


def _merge_new_defaults(session: Session, row: SystemSetting) -> None:
    """새 버전에서 추가된 기본 일정만 한 번 덧붙인다(관리자가 지운 항목은 되살리지 않음)."""
    seen_row = session.get(SystemSetting, DEFAULTS_SEEN_KEY)
    current_ids = {e["id"] for e in row.value}
    seen = set(seen_row.value) if seen_row else current_ids
    new = [e for e in DEFAULT_SCHEDULE if e["id"] not in seen and e["id"] not in current_ids]
    all_ids = sorted(seen | current_ids | {e["id"] for e in DEFAULT_SCHEDULE})
    if new:
        row.value = [*row.value, *new]
    if seen_row is None:
        session.add(SystemSetting(key=DEFAULTS_SEEN_KEY, value=all_ids, description="이미 반영한 기본 일정 id"))
    elif new or set(seen_row.value) != set(all_ids):
        seen_row.value = all_ids
    else:
        return
    session.commit()


def due_entries(schedule: list[dict[str, Any]], state: dict[str, str], now: datetime) -> list[dict[str, Any]]:
    today = now.date().isoformat()
    out = []
    for e in schedule:
        if not e.get("enabled", True):
            continue
        if e.get("days") == "weekdays" and now.weekday() >= 5:
            continue
        if e.get("days") == "saturday" and now.weekday() != 5:
            continue
        hh, mm = (int(x) for x in e["time"].split(":"))
        if (now.hour, now.minute) < (hh, mm):
            continue
        if state.get(e["id"]) == today:
            continue
        out.append(e)
    return out


def scheduler_tick(sf: sessionmaker[Session], now: datetime | None = None,
                   settings: Settings | None = None) -> list[str]:
    settings = settings or get_settings()
    now = (now or now_kst()).astimezone(KST)
    fired: list[str] = []
    with sf() as s:
        schedule = get_schedule(s)
        state_row = s.get(SystemSetting, STATE_KEY) or SystemSetting(key=STATE_KEY, value={},
                                                                     description="스케줄 마지막 실행일")
        state = dict(state_row.value or {})
        for e in due_entries(schedule, state, now):
            if e["job_type"] not in REGISTRY:
                log.error("스케줄의 알 수 없는 작업 유형: %s", e["job_type"])
                continue
            if collection_blocked(settings, e["job_type"]):
                continue  # 수집은 외부 시스템 담당(COLLECTION_SOURCE=external)
            queue.enqueue(s, e["job_type"], e.get("params") or {}, priority=int(e.get("priority", 50)),
                          dedupe_key=f"sched:{e['id']}:{now.date().isoformat()}",
                          provider_code=REGISTRY[e["job_type"]].provider, created_by="scheduler")
            state[e["id"]] = now.date().isoformat()
            fired.append(e["id"])
        if fired:
            state_row.value = state
            s.merge(state_row)
            s.commit()
    return fired


def scheduler_loop(sf: sessionmaker[Session], interval: float = 30.0) -> None:
    log.info("스케줄러 시작 (데이터 수집: %s)", get_settings().collection_source)
    while True:
        try:
            fired = scheduler_tick(sf)
            if fired:
                log.info("스케줄 작업 등록: %s", fired)
        except Exception:  # noqa: BLE001
            log.exception("스케줄러 오류")
        time.sleep(interval)
