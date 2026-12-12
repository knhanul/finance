"""MacBook AI Worker 전용 API (Pull 방식). 관리자 토큰과 별개인 FINANCE_WORKER_TOKEN 으로 인증한다.

OpenClaw Gateway 를 외부에 노출하지 않도록, 연결은 항상 Worker → 서버 방향이다.
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.ai import jobs as ai
from app.api.deps import get_db
from app.core.config import Settings, get_settings

router = APIRouter(prefix="/api/ai-worker", tags=["ai-worker"])


def require_worker(authorization: str | None = Header(default=None),
                   x_worker_id: str | None = Header(default=None),
                   settings: Settings = Depends(get_settings)) -> str:
    if not settings.finance_worker_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "FINANCE_WORKER_TOKEN 미설정: AI Worker API 비활성")
    expected = settings.finance_worker_token.get_secret_value()
    got = authorization[7:] if authorization and authorization.lower().startswith("bearer ") else ""
    if not got or not hmac.compare_digest(got.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Worker 인증 실패")
    wid = (x_worker_id or "").strip()
    if not wid or len(wid) > 100:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "X-Worker-Id 헤더 필요(1~100자)")
    return wid


def _err(e: ai.AiQueueError) -> HTTPException:
    return HTTPException(e.status, str(e))


@router.get("/ping")
def ping(worker: str = Depends(require_worker), db: Session = Depends(get_db)) -> dict:
    """인증·연결 확인용(작업을 가져가지 않음)."""
    cfg = ai.get_ai_settings(db)
    return {"ok": True, "worker": worker, "paused": cfg["paused"], "allowed_ai_providers": cfg["allowed_ai_providers"]}


@router.get("/jobs/next")
def next_job(types: str | None = Query(default=None, description="쉼표로 구분한 작업 유형"),
             worker: str = Depends(require_worker), db: Session = Depends(get_db)) -> dict:
    job, reason = ai.lease_next(db, worker, [t for t in (types or "").split(",") if t] or None)
    if job is None:
        return {"job": None, "reason": reason}
    return {
        "job": {"id": job.id, "job_type": job.job_type, "attempt": job.attempts, "data_as_of": job.data_as_of,
                "lease_expires_at": job.lease_expires_at.isoformat(), "request": job.request_json},
        "prompt": ai.build_prompt(db, job),
    }


@router.post("/jobs/{job_id}/heartbeat")
def heartbeat(job_id: int, worker: str = Depends(require_worker), db: Session = Depends(get_db)) -> dict:
    try:
        job = ai.heartbeat(db, job_id, worker)
    except ai.AiQueueError as e:
        raise _err(e) from e
    return {"lease_expires_at": job.lease_expires_at.isoformat()}


class ResultIn(BaseModel):
    raw_text: str = Field(min_length=1, max_length=200_000)
    model: str | None = Field(default=None, max_length=100)
    ai_provider: str = Field(max_length=100)
    latency_ms: int | None = Field(default=None, ge=0)


@router.post("/jobs/{job_id}/result")
def result(job_id: int, body: ResultIn, worker: str = Depends(require_worker), db: Session = Depends(get_db)) -> dict:
    try:
        return ai.submit_result(db, job_id, worker, body.raw_text, model=body.model, ai_provider=body.ai_provider,
                                latency_ms=body.latency_ms)
    except ai.AiQueueError as e:
        raise _err(e) from e


class FailureIn(BaseModel):
    error: str = Field(min_length=1, max_length=4000)
    # error: 일반 실패(재시도) | quota: 구독 한도 도달(전체 일시중단) | fatal: 재시도 불가
    error_type: str = Field(default="error", pattern="^(error|quota|fatal)$")


@router.post("/jobs/{job_id}/fail")
def fail(job_id: int, body: FailureIn, worker: str = Depends(require_worker), db: Session = Depends(get_db)) -> dict:
    try:
        job = ai.report_failure(db, job_id, worker, body.error, error_type=body.error_type)
    except ai.AiQueueError as e:
        raise _err(e) from e
    return {"job_status": job.status}
