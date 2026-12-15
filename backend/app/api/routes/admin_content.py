"""관리자 API — v0.2 시장 분석·AI 작업·콘텐츠."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai import jobs as ai
from app.ai.licenses import LicenseBlockedError, license_status
from app.ai.prompts import COMMON, activate_version, save_new_version
from app.ai.requests import BUILDERS, JOB_TYPE_LABELS
from app.api.deps import get_db, require_admin
from app.core.config import Settings, get_settings
from app.db.models import (
    AiJob,
    AiJobLog,
    AiPromptVersion,
    AiResponse,
    AiStory,
    AiStoryEvent,
    MarketIndexDaily,
    MarketSummary,
)
from app.services import market
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, STATE_LABELS

router = APIRouter(prefix="/api/admin", tags=["admin-content"], dependencies=[Depends(require_admin)])
DATASETS = [DS_PRICES, DS_INDEX, DS_FLOWS, DS_MACRO]


def _bad(e: Exception, code: int = 400) -> HTTPException:
    return HTTPException(code, str(e))


def _job_dict(j: AiJob) -> dict[str, Any]:
    return {"id": j.id, "job_type": j.job_type, "label": JOB_TYPE_LABELS.get(j.job_type, j.job_type),
            "status": j.status, "priority": j.priority, "dedupe_key": j.dedupe_key, "data_as_of": j.data_as_of,
            "attempts": j.attempts, "max_attempts": j.max_attempts, "lease_owner": j.lease_owner,
            "lease_expires_at": j.lease_expires_at, "created_by": j.created_by, "created_at": j.created_at,
            "started_at": j.started_at, "finished_at": j.finished_at, "error": j.error,
            "license_scope": j.license_scope}


def _story_dict(s: AiStory, *, full: bool = False) -> dict[str, Any]:
    d = {"id": s.id, "story_type": s.story_type, "label": JOB_TYPE_LABELS.get(s.story_type, s.story_type),
         "title": s.title, "subtitle": s.subtitle, "summary": s.summary, "status": s.status,
         "validation_passed": s.validation_passed, "data_as_of": s.data_as_of, "confidence": s.confidence,
         "license_scope": s.license_scope, "job_id": s.job_id, "published_at": s.published_at,
         "published_by": s.published_by, "created_at": s.created_at, "updated_at": s.updated_at}
    if full:
        d |= {"story": s.story, "body": s.body,
              "sources": [{"key": x.source_key, "type": x.source_type, "ref": x.ref, "url": x.url, "title": x.title,
                           "published_at": x.published_at, "verified": x.verified} for x in s.sources]}
    return d


# ── AI 개요·설정 ───────────────────────────────────────────────
@router.get("/ai/overview")
def ai_overview(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    last = db.scalar(select(AiJobLog).where(AiJobLog.event.in_(("leased", "heartbeat", "result", "failed")))
                     .order_by(AiJobLog.id.desc()).limit(1))
    return {
        "settings": ai.get_ai_settings(db),
        "usage": ai.usage(db),
        "counts": ai.mark_running_count(db),
        "worker_token_configured": bool(settings.finance_worker_token),
        "last_worker_activity": {"event": last.event, "at": last.at} if last else None,
        "job_types": [{"job_type": k, "label": JOB_TYPE_LABELS[k]} for k in BUILDERS],
        "licenses": {"ai_transfer": license_status(db, DATASETS, "ai_transfer"),
                     "public_web": license_status(db, DATASETS, "public_web")},
    }


class AiSettingsIn(BaseModel):
    paused: bool | None = None
    daily_limit: int | None = Field(default=None, ge=0, le=10000)
    hourly_limit: int | None = Field(default=None, ge=0, le=1000)
    lease_seconds: int | None = Field(default=None, ge=60, le=7200)
    auto_publish: bool | None = None
    intraday_stories: bool | None = None
    intraday_auto_publish: bool | None = None
    hold_failed_stories: bool | None = None
    allowed_ai_providers: list[str] | None = None
    model_note: str | None = Field(default=None, max_length=500)


@router.put("/ai/settings")
def put_ai_settings(body: AiSettingsIn, db: Session = Depends(get_db)) -> dict:
    try:
        return ai.update_ai_settings(db, body.model_dump(exclude_none=True))
    except ValueError as e:
        raise _bad(e) from e


# ── AI 작업 ────────────────────────────────────────────────────
@router.get("/ai/jobs")
def ai_jobs(status: str | None = None, job_type: str | None = None, limit: int = Query(50, le=500),
            db: Session = Depends(get_db)) -> list[dict]:
    q = select(AiJob).order_by(AiJob.id.desc()).limit(limit)
    if status:
        q = q.where(AiJob.status == status)
    if job_type:
        q = q.where(AiJob.job_type == job_type)
    return [_job_dict(j) for j in db.scalars(q)]


@router.get("/ai/jobs/{job_id}")
def ai_job_detail(job_id: int, db: Session = Depends(get_db)) -> dict:
    j = db.get(AiJob, job_id)
    if j is None:
        raise HTTPException(404, "작업 없음")
    logs = db.scalars(select(AiJobLog).where(AiJobLog.job_id == job_id).order_by(AiJobLog.id))
    responses = db.scalars(select(AiResponse).where(AiResponse.job_id == job_id).order_by(AiResponse.id))
    stories = db.scalars(select(AiStory).where(AiStory.job_id == job_id).order_by(AiStory.id))
    return {
        **_job_dict(j),
        "request": j.request_json,
        "prompt": ai.build_prompt(db, j),
        "logs": [{"event": x.event, "detail": x.detail, "at": x.at} for x in logs],
        "responses": [{"id": r.id, "raw_text": r.raw_text, "validation": r.validation, "model": r.model,
                       "ai_provider": r.ai_provider, "worker": r.worker, "latency_ms": r.latency_ms,
                       "received_at": r.received_at} for r in responses],
        "stories": [_story_dict(s) for s in stories],
    }


class AiJobIn(BaseModel):
    job_type: str
    trade_date: date | None = None
    force: bool = False


@router.post("/ai/jobs")
def create_job(body: AiJobIn, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    if body.job_type in ("intraday-story", "close-story"):
        from app.ai.live import enqueue_live_story

        try:
            job = enqueue_live_story(db, body.job_type, created_by=f"admin:{user}", force=body.force, priority=30)
        except LicenseBlockedError as e:
            raise _bad(e, 409) from e
        except (ValueError, LookupError) as e:
            raise _bad(e) from e
        return _job_dict(job)
    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(400, "저장된 시세가 없어 기준일을 정할 수 없습니다")
    try:
        job = ai.create_ai_job(db, body.job_type, d, created_by=f"admin:{user}", force=body.force, priority=30)
    except LicenseBlockedError as e:
        raise _bad(e, 409) from e
    except (ValueError, LookupError) as e:
        raise _bad(e) from e
    return _job_dict(job)


@router.post("/ai/jobs/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    j = db.get(AiJob, job_id)
    if j is None:
        raise HTTPException(404, "작업 없음")
    try:
        ai.cancel(db, j)
    except ai.AiQueueError as e:
        raise _bad(e, e.status) from e
    return _job_dict(j)


@router.post("/ai/jobs/{job_id}/retry")
def retry_job(job_id: int, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    j = db.get(AiJob, job_id)
    if j is None:
        raise HTTPException(404, "작업 없음")
    try:
        ai.retry(db, j, user)
    except ai.AiQueueError as e:
        raise _bad(e, e.status) from e
    return _job_dict(j)


# ── 프롬프트 ───────────────────────────────────────────────────
@router.get("/ai/prompts")
def prompts(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(AiPromptVersion).order_by(AiPromptVersion.job_type, AiPromptVersion.version.desc()))
    return [{"id": r.id, "job_type": r.job_type, "version": r.version, "active": r.active, "note": r.note,
             "created_by": r.created_by, "created_at": r.created_at, "content": r.content} for r in rows]


class PromptIn(BaseModel):
    job_type: str
    content: str = Field(min_length=1, max_length=50_000)
    note: str | None = Field(default=None, max_length=500)


@router.post("/ai/prompts")
def new_prompt(body: PromptIn, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    if body.job_type != COMMON and body.job_type not in BUILDERS:
        raise HTTPException(400, f"알 수 없는 작업 유형: {body.job_type}")
    try:
        r = save_new_version(db, body.job_type, body.content, actor=user, note=body.note)
    except ValueError as e:
        raise _bad(e) from e
    return {"id": r.id, "job_type": r.job_type, "version": r.version, "active": r.active}


@router.post("/ai/prompts/{prompt_id}/activate")
def activate_prompt(prompt_id: int, db: Session = Depends(get_db)) -> dict:
    r = db.get(AiPromptVersion, prompt_id)
    if r is None:
        raise HTTPException(404, "프롬프트 없음")
    activate_version(db, r)
    db.commit()
    return {"id": r.id, "job_type": r.job_type, "version": r.version, "active": True}


# ── 콘텐츠 ─────────────────────────────────────────────────────
@router.get("/stories")
def stories(status: str | None = None, limit: int = Query(50, le=500), db: Session = Depends(get_db)) -> list[dict]:
    q = select(AiStory).order_by(AiStory.id.desc()).limit(limit)
    if status:
        q = q.where(AiStory.status == status)
    return [_story_dict(s) for s in db.scalars(q)]


@router.get("/stories/{story_id}")
def story_detail(story_id: int, db: Session = Depends(get_db)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None:
        raise HTTPException(404, "콘텐츠 없음")
    resp = db.get(AiResponse, s.response_id) if s.response_id else None
    events = db.scalars(select(AiStoryEvent).where(AiStoryEvent.story_id == s.id).order_by(AiStoryEvent.id))
    pub = license_status(db, list(s.license_scope), "public_web")
    return {**_story_dict(s, full=True),
            "validation": ai.latest_validation(db, s) or (resp.validation if resp else None),
            "public_web": pub,
            "publishable": all(v in ("allowed", "conditional") for v in pub.values()),
            "events": [{"action": e.action, "actor": e.actor, "detail": e.detail, "at": e.at} for e in events]}


class StoryEditIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    summary: str | None = Field(default=None, min_length=1, max_length=800)
    story: str | None = Field(default=None, min_length=1, max_length=8000)


@router.patch("/stories/{story_id}")
def edit_story(story_id: int, body: StoryEditIn, db: Session = Depends(get_db),
               user: str = Depends(require_admin)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None:
        raise HTTPException(404, "콘텐츠 없음")
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(400, "변경 항목 없음")
    res = ai.edit_story(db, s, changes, user)
    return {**_story_dict(s), **res}


@router.post("/stories/{story_id}/revalidate")
def revalidate_story(story_id: int, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    """본문 수정 없이 현재 검증 규칙으로 다시 검증. 통과하면 보류 → 게시 대기(자동 게시 없음)."""
    s = db.get(AiStory, story_id)
    if s is None:
        raise HTTPException(404, "콘텐츠 없음")
    res = ai.revalidate_story(db, s, user)
    return {**_story_dict(s), **res}


class RevalidateHeldIn(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


@router.post("/stories/revalidate-held")
def revalidate_held(body: RevalidateHeldIn, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    """보류(held) 콘텐츠를 최신 것부터 limit 건 다시 검증한다. 통과한 것은 게시 대기(draft)로 바뀐다."""
    rows = list(db.scalars(select(AiStory).where(AiStory.status == "held").order_by(AiStory.id.desc())
                           .limit(body.limit)))
    out = []
    for s in rows:
        res = ai.revalidate_story(db, s, user)
        v = res["validation"]
        out.append({"id": s.id, "title": s.title, "status": s.status,
                    "passed": v["passed"] if v else None,
                    "errors": [e["code"] for e in (v or {}).get("errors", [])]})
    return {"checked": len(out), "now_draft": sum(1 for x in out if x["status"] == "draft"), "items": out}


class PublishIn(BaseModel):
    override_reason: str | None = Field(default=None, max_length=1000)


@router.post("/stories/{story_id}/publish")
def publish_story(story_id: int, body: PublishIn, db: Session = Depends(get_db),
                  user: str = Depends(require_admin)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None:
        raise HTTPException(404, "콘텐츠 없음")
    try:
        ai.publish(db, s, user, override_reason=body.override_reason)
    except ai.AiQueueError as e:
        raise _bad(e, e.status) from e
    return _story_dict(s)


class StatusIn(BaseModel):
    status: str = Field(pattern="^(unpublished|rejected|draft)$")
    reason: str | None = Field(default=None, max_length=1000)


@router.post("/stories/{story_id}/status")
def story_status(story_id: int, body: StatusIn, db: Session = Depends(get_db),
                 user: str = Depends(require_admin)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None:
        raise HTTPException(404, "콘텐츠 없음")
    try:
        ai.change_status(db, s, body.status, user, body.reason)
    except ai.AiQueueError as e:
        raise _bad(e, e.status) from e
    return _story_dict(s)


# ── 시장 분석 ──────────────────────────────────────────────────
@router.get("/market/summaries")
def summaries(limit: int = Query(30, le=365), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(MarketSummary).where(MarketSummary.market != "ALL")
                      .order_by(MarketSummary.trade_date.desc(), MarketSummary.market).limit(limit * 2))
    return [{"trade_date": r.trade_date, "market": r.market, "states": r.states,
             "state_labels": [STATE_LABELS.get(s, s) for s in r.states], "coverage": r.coverage,
             "index": r.metrics.get("index"), "breadth": r.metrics.get("breadth"),
             "trading_value_display": r.metrics.get("trading_value", {}).get("total_display"),
             "algorithm_version": r.algorithm_version, "computed_at": r.computed_at} for r in rows]


@router.get("/market/summaries/{trade_date}")
def summary_detail(trade_date: date, db: Session = Depends(get_db)) -> dict:
    rows = db.scalars(select(MarketSummary).where(MarketSummary.trade_date == trade_date))
    out = {r.market: {"metrics": r.metrics, "states": r.states, "datasets": r.datasets, "coverage": r.coverage,
                      "computed_at": r.computed_at} for r in rows}
    if not out:
        raise HTTPException(404, "해당일 분석 결과 없음")
    return {"trade_date": trade_date, "markets": out, "state_labels": STATE_LABELS}


class ComputeIn(BaseModel):
    trade_date: date | None = None


@router.post("/market/summaries")
def compute(body: ComputeIn, db: Session = Depends(get_db)) -> dict:
    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(400, "저장된 공공데이터 시세가 없습니다")
    try:
        return market.compute_market_summary(db, d)
    except LookupError as e:
        raise _bad(e) from e


@router.get("/market/indices")
def indices(days: int = Query(120, le=3650), db: Session = Depends(get_db)) -> dict:
    latest = db.scalar(select(func.max(MarketIndexDaily.trade_date)))
    if latest is None:
        return {"latest": None, "series": {}}
    rows = db.scalars(select(MarketIndexDaily).where(MarketIndexDaily.trade_date >= latest - timedelta(days=days))
                      .order_by(MarketIndexDaily.index_code, MarketIndexDaily.trade_date))
    series: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        series.setdefault(r.index_code, []).append(
            {"date": r.trade_date, "close": r.close, "change_rate": r.change_rate, "name": r.name})
    return {"latest": latest, "series": series}
