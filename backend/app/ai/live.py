"""장중·장 마감 이야기 작업 생성(스케줄러 ai.enqueue·관리자 공용).

intraday-story 는 기준 슬롯(HH:MM)마다 하나(dedupe_key intraday-story:YYYY-MM-DDTHH:MM),
close-story 는 하루 하나(close-story:YYYY-MM-DD). 날짜는 항상 오늘(KST)이다.
"""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy.orm import Session

from app.ai import jobs as ai_jobs
from app.core.timeutil import KST, now_kst
from app.db.models import AiJob
from app.services.intraday_story import INTRADAY, LIVE_TYPES


def slot_subject(now: datetime, slot: str | None) -> str:
    now = now.astimezone(KST)
    if slot is None:
        slot = f"{now:%H}:00"
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", slot):
        raise ValueError("slot 은 'HH:MM' 형식")
    return f"{now.date().isoformat()}T{slot}"


def enqueue_live_story(session: Session, job_type: str, *, created_by: str, slot: str | None = None,
                       force: bool = False, priority: int = 40, now: datetime | None = None) -> AiJob:
    if job_type not in LIVE_TYPES:
        raise ValueError(f"장중·장 마감 이야기 유형이 아님: {job_type}")
    now = now or now_kst()
    d = now.astimezone(KST).date()
    subject = slot_subject(now, slot) if job_type == INTRADAY else None
    return ai_jobs.create_ai_job(session, job_type, d, created_by=created_by, force=force, priority=priority,
                                 subject=subject)
