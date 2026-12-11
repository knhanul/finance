"""PostgreSQL 기반 작업 대기열.

- enqueue: dedupe_key 가 같은 활성(queued/running) 작업이 있으면 새로 만들지 않는다(부분 유니크 인덱스).
- claim:  SELECT … FOR UPDATE SKIP LOCKED 로 여러 Worker 가 같은 작업을 집지 않게 한다.
- 실패 시 attempts < max_attempts 이면 지수 백오프 후 다시 queued.
- 오래 running 으로 남은 작업(Worker 비정상 종료)은 requeue_stale 로 복구한다.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import CollectionError, DataCollectionJob

ACTIVE = ("queued", "running")


def enqueue(session: Session, job_type: str, params: dict[str, Any] | None = None, *, priority: int = 100,
            dedupe_key: str | None = None, provider_code: str | None = None, max_attempts: int = 3,
            run_after=None, created_by: str | None = None) -> tuple[DataCollectionJob | None, bool]:
    """작업 등록. (job, created) 반환. 중복이면 기존 활성 작업과 created=False."""
    values: dict[str, Any] = dict(job_type=job_type, params=params or {}, priority=priority,
                                  dedupe_key=dedupe_key, provider_code=provider_code,
                                  max_attempts=max_attempts, created_by=created_by)
    if run_after is not None:
        values["run_after"] = run_after
    stmt = insert(DataCollectionJob).values(**values)
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["dedupe_key"], index_where=text("status IN ('queued','running')"))
    job_id = session.execute(stmt.returning(DataCollectionJob.id)).scalar()
    session.commit()
    if job_id is None:
        existing = session.scalar(select(DataCollectionJob).where(
            DataCollectionJob.dedupe_key == dedupe_key, DataCollectionJob.status.in_(ACTIVE)))
        return existing, False
    return session.get(DataCollectionJob, job_id), True


def claim(session: Session, worker_id: str, job_types: list[str] | None = None) -> DataCollectionJob | None:
    q = (
        select(DataCollectionJob)
        .where(DataCollectionJob.status == "queued", DataCollectionJob.run_after <= now_utc())
        .order_by(DataCollectionJob.priority, DataCollectionJob.run_after, DataCollectionJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if job_types:
        q = q.where(DataCollectionJob.job_type.in_(job_types))
    job = session.scalar(q)
    if job is None:
        session.rollback()
        return None
    now = now_utc()
    job.status, job.locked_by, job.locked_at, job.started_at = "running", worker_id, now, now
    job.attempts += 1
    session.commit()
    return job


def complete(session: Session, job: DataCollectionJob, result: dict[str, Any]) -> None:
    job.status, job.result, job.finished_at, job.error = "succeeded", result, now_utc(), None
    session.commit()


def fail(session: Session, job: DataCollectionJob, error: str, *, retryable: bool = True,
         error_type: str = "exception", context: dict[str, Any] | None = None) -> None:
    session.add(CollectionError(job_id=job.id, provider_code=job.provider_code, error_type=error_type,
                                message=error[:4000], context=context or {}))
    if retryable and job.attempts < job.max_attempts:
        delay = min(3600, 30 * (2 ** (job.attempts - 1)))
        job.status, job.run_after = "queued", now_utc() + timedelta(seconds=delay)
        job.locked_by = job.locked_at = None
    else:
        job.status, job.finished_at = "failed", now_utc()
    job.error = error[:4000]
    session.commit()


def requeue_stale(session: Session, older_than: timedelta = timedelta(hours=2)) -> int:
    res = session.execute(
        update(DataCollectionJob)
        .where(DataCollectionJob.status == "running", DataCollectionJob.locked_at < now_utc() - older_than)
        .values(status="queued", locked_by=None, locked_at=None, error="stale lock requeued")
    )
    session.commit()
    return res.rowcount or 0


def retry(session: Session, job_id: int) -> DataCollectionJob:
    job = session.get(DataCollectionJob, job_id)
    if job is None:
        raise LookupError(job_id)
    if job.status not in ("failed", "cancelled", "succeeded"):
        raise ValueError(f"재실행할 수 없는 상태: {job.status}")
    if job.dedupe_key and session.scalar(select(DataCollectionJob.id).where(
            DataCollectionJob.dedupe_key == job.dedupe_key, DataCollectionJob.status.in_(ACTIVE))):
        raise ValueError("동일 dedupe_key 의 활성 작업이 이미 있습니다")
    # 관리자 수동 재실행: 시도 횟수 한도를 한 번 더 늘려 즉시 실행 대기
    job.status, job.run_after, job.max_attempts = "queued", now_utc(), job.attempts + 1
    job.finished_at = job.locked_by = job.locked_at = None
    session.commit()
    return job


def cancel(session: Session, job_id: int) -> DataCollectionJob:
    job = session.get(DataCollectionJob, job_id)
    if job is None:
        raise LookupError(job_id)
    if job.status != "queued":
        raise ValueError(f"대기 중인 작업만 취소할 수 있습니다: {job.status}")
    job.status, job.finished_at = "cancelled", now_utc()
    session.commit()
    return job
