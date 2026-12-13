"""n8n 등 외부 스케줄러 전용 작업 등록 API.

관리자 세션 쿠키 대신 SCHEDULER_API_TOKEN(.env)을 X-Scheduler-Token 헤더로 받는다.
작업 등록(POST /api/scheduler/jobs) 한 가지만 허용하며, 등록 가능한 작업 유형은 관리자 화면과 같은 REGISTRY 로 제한한다.
"""

from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.core.config import Settings, get_settings
from app.db.models import DataCollectionJob
from app.jobs import queue
from app.jobs.handlers import REGISTRY, collection_blocked

router = APIRouter(prefix="/api/scheduler", tags=["scheduler"])


def require_scheduler(x_scheduler_token: str | None = Header(default=None),
                      settings: Settings = Depends(get_settings)) -> str:
    if not settings.scheduler_api_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "SCHEDULER_API_TOKEN 미설정: 스케줄러 API 비활성")
    expected = settings.scheduler_api_token.get_secret_value()
    got = x_scheduler_token or ""
    if not got or not hmac.compare_digest(got.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "스케줄러 인증 실패")
    return "n8n"


class SchedulerJobIn(BaseModel):
    job_type: str
    params: dict[str, Any] = {}
    priority: int = 100
    dedupe_key: str | None = None


@router.post("/jobs")
def create_job(body: SchedulerJobIn, db: Session = Depends(get_db), who: str = Depends(require_scheduler),
               settings: Settings = Depends(get_settings)) -> dict:
    spec = REGISTRY.get(body.job_type)
    if spec is None:
        raise HTTPException(400, f"허용되지 않은 작업 유형: {body.job_type}")
    if reason := collection_blocked(settings, body.job_type):
        # 외부 수집 설정에서 수집 작업을 받으면 worker 가 취소만 하므로, 등록 단계에서 알려 준다
        raise HTTPException(409, reason)
    job, created = queue.enqueue(db, body.job_type, body.params, priority=body.priority,
                                 dedupe_key=body.dedupe_key, provider_code=spec.provider,
                                 created_by=f"scheduler:{who}")
    return {"created": created,
            "job": {c.name: getattr(job, c.name) for c in DataCollectionJob.__table__.columns} if job else None}
