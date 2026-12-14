"""관리자 API. 모든 엔드포인트는 관리자 토큰이 필요하다."""

from __future__ import annotations

import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_db, get_session_factory, require_admin
from app.core.config import Settings, get_settings
from app.core.timeutil import now_kst, now_utc
from app.db.models import (
    ApiUsageLog,
    CollectionError,
    Company,
    CredentialAuditLog,
    DataCollectionJob,
    DataLicense,
    DataProvider,
    DataQualityLog,
    EconomicIndicatorCatalog,
    Stock,
    StockPriceDaily,
    StorageObject,
    SystemSetting,
)
from app.jobs import queue
from app.jobs.handlers import REGISTRY, collection_blocked
from app.jobs.worker import SCHEDULE_KEY, get_schedule
from app.services.credentials import (
    CredentialStoreError,
    credential_view,
    delete_credential,
    effective_settings,
    set_credentials,
)
from app.services.provider_runtime import PROVIDER_CLASSES, build_provider

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _credential_payload(settings: Settings, db: Session, code: str) -> dict[str, Any]:
    creds = credential_view(settings, db, code)
    return {
        "credentials": creds,
        "configured": all(c["configured"] for c in creds if c["secret"]),
        "credential_store_ready": bool(settings.credential_encryption_key),
    }


# ── 제공처 ──────────────────────────────────────────────────────
@router.get("/providers")
def list_providers(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> list[dict]:
    start = now_kst().replace(hour=0, minute=0, second=0, microsecond=0)
    usage = dict(db.execute(
        select(ApiUsageLog.provider_code, func.count()).where(ApiUsageLog.requested_at >= start)
        .group_by(ApiUsageLog.provider_code)).all())
    errors = dict(db.execute(
        select(ApiUsageLog.provider_code, func.count()).where(ApiUsageLog.requested_at >= start,
                                                              ApiUsageLog.ok.is_(False))
        .group_by(ApiUsageLog.provider_code)).all())
    out = []
    eff = effective_settings(settings, db)
    for code, cls in PROVIDER_CLASSES.items():
        row = db.get(DataProvider, code)
        prov = cls.__new__(cls)  # 네트워크/DB 없이 capabilities 만 얻기 위해 최소 초기화
        prov.settings, prov.environment = eff, eff.kis_environment
        caps = [c.__dict__ for c in prov.capabilities()]
        extra: dict[str, Any] = {}
        if code == "kis":
            extra["environment"] = eff.kis_environment
        out.append({
            "code": code,
            "name": cls.name,
            "official_docs": cls.official_docs,
            "enabled": row.enabled if row else True,
            **_credential_payload(settings, db, code),
            "rate_limit_per_sec": row.rate_limit_per_sec if row else None,
            "daily_limit": row.daily_limit if row else None,
            "priority": row.priority if row else None,
            "auth_status": row.auth_status if row else "unknown",
            "last_test_at": row.last_test_at if row else None,
            "last_test_result": row.last_test_result if row else None,
            "last_success_at": row.last_success_at if row else None,
            "last_error_at": row.last_error_at if row else None,
            "last_error": row.last_error if row else None,
            "usage_today": usage.get(code, 0),
            "errors_today": errors.get(code, 0),
            "capabilities": caps,
            **extra,
        })
    return out


@router.post("/providers/{code}/test")
def test_provider(code: str, db: Session = Depends(get_db), settings: Settings = Depends(get_settings),
                  sf: sessionmaker[Session] = Depends(get_session_factory)) -> dict:
    """실제 API 호출로 연결을 확인한다(인증키 필요)."""
    if code not in PROVIDER_CLASSES:
        raise HTTPException(404, "알 수 없는 제공처")
    provider = build_provider(code, settings, sf, archive=False)
    result = provider.test_connection()
    row = db.get(DataProvider, code)
    if row is not None:
        row.last_test_at = now_utc()
        row.last_test_result = result.to_dict()
        row.auth_status = {"ok": "ok", "auth_failed": "failed", "not_configured": "not_configured"}.get(
            result.status, "error")
        db.commit()
    return result.to_dict()


class CredentialsIn(BaseModel):
    values: dict[str, str]


@router.put("/providers/{code}/credentials")
def put_credentials(code: str, body: CredentialsIn, db: Session = Depends(get_db),
                    settings: Settings = Depends(get_settings), user: str = Depends(require_admin)) -> dict:
    """인증키 입력·교체. 값은 암호화되어 저장되며 응답에는 마스킹된 값만 포함된다."""
    if code not in PROVIDER_CLASSES:
        raise HTTPException(404, "알 수 없는 제공처")
    try:
        set_credentials(db, settings, code, body.values, actor=user)
    except CredentialStoreError as e:
        db.rollback()
        raise HTTPException(400 if settings.credential_encryption_key else 503, str(e)) from None
    row = db.get(DataProvider, code)
    if row is not None:
        row.auth_status = "unknown"  # 새 키는 연결 테스트 전까지 미확인
        db.commit()
    return _credential_payload(settings, db, code)


@router.delete("/providers/{code}/credentials/{name}")
def delete_credentials(code: str, name: str, db: Session = Depends(get_db),
                       settings: Settings = Depends(get_settings), user: str = Depends(require_admin)) -> dict:
    try:
        removed = delete_credential(db, code, name, actor=user)
    except CredentialStoreError as e:
        raise HTTPException(400, str(e)) from None
    if not removed:
        raise HTTPException(404, "저장된 값이 없습니다")
    return _credential_payload(settings, db, code)


@router.get("/credential-audit")
def credential_audit(limit: int = Query(50, le=500), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(CredentialAuditLog).order_by(CredentialAuditLog.id.desc()).limit(limit))
    return [{c.name: getattr(r, c.name) for c in CredentialAuditLog.__table__.columns} for r in rows]


class ProviderPatch(BaseModel):
    enabled: bool | None = None
    rate_limit_per_sec: float | None = Field(default=None, gt=0, le=100)
    daily_limit: int | None = Field(default=None, ge=0)
    priority: int | None = None


@router.patch("/providers/{code}")
def patch_provider(code: str, body: ProviderPatch, db: Session = Depends(get_db)) -> dict:
    row = db.get(DataProvider, code)
    if row is None:
        raise HTTPException(404, "알 수 없는 제공처 (seed 필요)")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    db.commit()
    return {"ok": True}


@router.get("/usage")
def usage(days: int = Query(7, ge=1, le=90), db: Session = Depends(get_db)) -> list[dict]:
    since = now_utc() - timedelta(days=days)
    day = func.date(func.timezone("Asia/Seoul", ApiUsageLog.requested_at))
    rows = db.execute(
        select(day.label("day"), ApiUsageLog.provider_code, func.count(),
               func.count().filter(ApiUsageLog.ok.is_(False)))
        .where(ApiUsageLog.requested_at >= since)
        .group_by(day, ApiUsageLog.provider_code).order_by(day.desc())
    ).all()
    return [{"day": str(d), "provider": p, "calls": c, "errors": int(e or 0)} for d, p, c, e in rows]


# ── 작업 ────────────────────────────────────────────────────────
@router.get("/job-types")
def job_types(settings: Settings = Depends(get_settings)) -> list[dict]:
    return [{"job_type": s.job_type, "provider": s.provider, "description": s.description,
             "params_help": s.params_help, "blocked": collection_blocked(settings, s.job_type)}
            for s in REGISTRY.values()]


def _job_dict(j: DataCollectionJob) -> dict[str, Any]:
    return {c.name: getattr(j, c.name) for c in DataCollectionJob.__table__.columns}


@router.get("/jobs")
def list_jobs(status: str | None = None, job_type: str | None = None, limit: int = Query(100, le=500),
              db: Session = Depends(get_db)) -> dict:
    q = select(DataCollectionJob).order_by(DataCollectionJob.id.desc()).limit(limit)
    if status:
        q = q.where(DataCollectionJob.status == status)
    if job_type:
        q = q.where(DataCollectionJob.job_type == job_type)
    counts = dict(db.execute(select(DataCollectionJob.status, func.count()).group_by(DataCollectionJob.status)).all())
    return {"counts": counts, "items": [_job_dict(j) for j in db.scalars(q)]}


class JobIn(BaseModel):
    job_type: str
    params: dict[str, Any] = {}
    priority: int = 100
    dedupe_key: str | None = None


@router.post("/jobs")
def create_job(body: JobIn, db: Session = Depends(get_db), user: str = Depends(require_admin),
               settings: Settings = Depends(get_settings)) -> dict:
    spec = REGISTRY.get(body.job_type)
    if spec is None:
        raise HTTPException(400, f"허용되지 않은 작업 유형: {body.job_type}")
    if reason := collection_blocked(settings, body.job_type):
        raise HTTPException(409, reason)
    job, created = queue.enqueue(db, body.job_type, body.params, priority=body.priority,
                                 dedupe_key=body.dedupe_key, provider_code=spec.provider,
                                 created_by=f"admin:{user}")
    return {"created": created, "job": _job_dict(job) if job else None}


@router.post("/jobs/{job_id}/retry")
def retry_job(job_id: int, db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    job = db.get(DataCollectionJob, job_id)
    if job is not None and (reason := collection_blocked(settings, job.job_type)):
        raise HTTPException(409, reason)
    try:
        return _job_dict(queue.retry(db, job_id))
    except LookupError:
        raise HTTPException(404, "작업 없음") from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, db: Session = Depends(get_db)) -> dict:
    try:
        return _job_dict(queue.cancel(db, job_id))
    except LookupError:
        raise HTTPException(404, "작업 없음") from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.get("/collection-errors")
def collection_errors(limit: int = Query(100, le=500), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(CollectionError).order_by(CollectionError.id.desc()).limit(limit))
    return [{c.name: getattr(r, c.name) for c in CollectionError.__table__.columns} for r in rows]


@router.get("/schedule")
def read_schedule(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> list[dict]:
    # blocked: 외부 수집(COLLECTION_SOURCE=external)이라 서버 스케줄러가 건너뛰는 항목(저장되는 일정 값에는 넣지 않음)
    return [{**e, "blocked": bool(collection_blocked(settings, e["job_type"]))} for e in get_schedule(db)]


class ScheduleEntry(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9_\-]{1,40}$")
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    days: Literal["daily", "weekdays", "saturday"] = "weekdays"
    job_type: str
    enabled: bool = True
    params: dict[str, Any] = {}
    priority: int = 50


@router.put("/schedule")
def write_schedule(entries: list[ScheduleEntry], db: Session = Depends(get_db)) -> list[dict]:
    for e in entries:
        if e.job_type not in REGISTRY:
            raise HTTPException(400, f"허용되지 않은 작업 유형: {e.job_type}")
    if len({e.id for e in entries}) != len(entries):
        raise HTTPException(400, "id 중복")
    get_schedule(db)
    row = db.get(SystemSetting, SCHEDULE_KEY)
    row.value = [e.model_dump() for e in entries]
    db.commit()
    return row.value


# ── 종목/시세 ───────────────────────────────────────────────────
@router.get("/stocks")
def list_stocks(q: str | None = None, market: str | None = None, status: str | None = "listed",
                limit: int = Query(50, le=500), offset: int = 0, db: Session = Depends(get_db)) -> dict:
    stmt = select(Stock, Company.dart_corp_code).outerjoin(Company, Stock.company_id == Company.id)
    if q:
        stmt = stmt.where(or_(Stock.name.ilike(f"%{q}%"), Stock.short_code == q, Stock.isin == q))
    if market:
        stmt = stmt.where(Stock.market == market)
    if status:
        stmt = stmt.where(Stock.status == status)
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.execute(stmt.order_by(Stock.short_code).limit(limit).offset(offset)).all()
    return {"total": total, "items": [{
        "id": s.id, "short_code": s.short_code, "isin": s.isin, "name": s.name, "market": s.market,
        "security_type": s.security_type, "status": s.status, "is_suspended": s.is_suspended,
        "is_administrative": s.is_administrative, "listing_date": s.listing_date,
        "dart_corp_code": corp, "source_seen": s.source_seen, "last_seen_at": s.last_seen_at,
    } for s, corp in rows]}


@router.get("/stocks/summary")
def stocks_summary(db: Session = Depends(get_db)) -> dict:
    by_market = db.execute(select(Stock.market, Stock.status, func.count()).group_by(Stock.market, Stock.status)).all()
    linked = db.scalar(select(func.count()).select_from(Stock).where(Stock.company_id.is_not(None)))
    price_days = db.execute(select(StockPriceDaily.provider_code, func.min(StockPriceDaily.trade_date),
                                   func.max(StockPriceDaily.trade_date), func.count())
                            .group_by(StockPriceDaily.provider_code)).all()
    return {
        "by_market": [{"market": m, "status": st, "count": c} for m, st, c in by_market],
        "dart_linked": linked,
        "prices": [{"provider": p, "from": a, "to": b, "rows": c} for p, a, b, c in price_days],
    }


@router.get("/stocks/{short_code}/prices")
def stock_prices(short_code: str, provider: str | None = None, start: date | None = None, end: date | None = None,
                 db: Session = Depends(get_db)) -> dict:
    stock = db.scalar(select(Stock).where(Stock.short_code == short_code).order_by(Stock.status))
    if stock is None:
        raise HTTPException(404, "종목 없음")
    end = end or date.today()
    start = start or end - timedelta(days=90)
    q = select(StockPriceDaily).where(StockPriceDaily.stock_id == stock.id,
                                      StockPriceDaily.trade_date.between(start, end)).order_by(
        StockPriceDaily.trade_date.desc(), StockPriceDaily.provider_code)
    if provider:
        q = q.where(StockPriceDaily.provider_code == provider)
    cols = [c.name for c in StockPriceDaily.__table__.columns]
    return {"stock": {"short_code": stock.short_code, "name": stock.name, "isin": stock.isin},
            "items": [{c: getattr(r, c) for c in cols} for r in db.scalars(q)]}


# ── 품질 ────────────────────────────────────────────────────────
@router.get("/quality")
def quality(limit: int = Query(100, le=500), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(DataQualityLog).order_by(DataQualityLog.id.desc()).limit(limit))
    return [{c.name: getattr(r, c.name) for c in DataQualityLog.__table__.columns} for r in rows]


# ── 데이터 이용 권한 ─────────────────────────────────────────────
LicenseValue = Literal["allowed", "conditional", "denied", "unverified"]


@router.get("/licenses")
def licenses(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(DataLicense).order_by(DataLicense.provider_code, DataLicense.dataset))
    return [{c.name: getattr(r, c.name) for c in DataLicense.__table__.columns} for r in rows]


class LicensePatch(BaseModel):
    personal_use: LicenseValue | None = None
    long_term_storage: LicenseValue | None = None
    processing: LicenseValue | None = None
    ai_transfer: LicenseValue | None = None
    third_party: LicenseValue | None = None
    public_web: LicenseValue | None = None
    commercial: LicenseValue | None = None
    redistribution: LicenseValue | None = None
    notes: str | None = None
    terms_url: str | None = None


@router.patch("/licenses/{license_id}")
def patch_license(license_id: int, body: LicensePatch, db: Session = Depends(get_db),
                  user: str = Depends(require_admin)) -> dict:
    row = db.get(DataLicense, license_id)
    if row is None:
        raise HTTPException(404, "없음")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(row, k, v)
    row.verified_at, row.verified_by = now_utc(), user
    db.commit()
    return {c.name: getattr(row, c.name) for c in DataLicense.__table__.columns}


# ── 저장소 ──────────────────────────────────────────────────────
@router.get("/storage")
def storage(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    root = Path(settings.data_root)
    disk = None
    if root.exists():
        du = shutil.disk_usage(root)
        disk = {"total": du.total, "used": du.used, "free": du.free}
    by_status = dict(db.execute(
        select(StorageObject.sync_status, func.count()).group_by(StorageObject.sync_status)).all())
    by_dataset = db.execute(select(StorageObject.provider_code, StorageObject.dataset, func.count(),
                                   func.sum(StorageObject.size_bytes), func.sum(StorageObject.stored_bytes))
                            .group_by(StorageObject.provider_code, StorageObject.dataset)).all()
    db_size = db.scalar(select(func.pg_database_size(func.current_database())))
    nas: dict[str, Any] = {"configured": bool(settings.nas_webdav_url)}
    return {
        "data_root": str(root.resolve()),
        "local_disk": disk,
        "postgres_bytes": db_size,
        "nas": nas,
        "sync_status": by_status,
        "datasets": [{"provider": p, "dataset": d, "objects": n, "raw_bytes": int(rb or 0),
                      "stored_bytes": int(sb or 0)} for p, d, n, rb, sb in by_dataset],
    }


@router.get("/backups")
def backups(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    from app.services import backup

    return backup.status(db, settings)


@router.post("/storage/nas/check")
def nas_check(settings: Settings = Depends(get_settings)) -> dict:
    if not settings.nas_webdav_url:
        return {"ok": False, "status": "not_configured"}
    from app.storage.archive import WebDavClient

    try:
        dav = WebDavClient(settings)
        # 협상된 인증 방식(basic·digest, 인증 없음이면 None)도 함께 알려 준다
        return {**dav.ping(), "auth": dav.auth.scheme if dav.auth else None}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "status": "error", "message": type(e).__name__}


@router.get("/economic/catalog")
def economic_catalog(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(EconomicIndicatorCatalog).order_by(EconomicIndicatorCatalog.category,
                                                                EconomicIndicatorCatalog.key))
    return [{c.name: getattr(r, c.name) for c in EconomicIndicatorCatalog.__table__.columns} for r in rows]


# ── 과거 이력 구축 ─────────────────────────────────────────────
class HistoryStartIn(BaseModel):
    start: date
    end: date | None = None
    steps: list[str] | None = None
    chunk_days: int = Field(20, ge=1, le=250)
    snapshots: bool = True


class HistoryActionIn(BaseModel):
    action: Literal["pause", "resume", "cancel"]


class ReprocessIn(BaseModel):
    start: date
    end: date | None = None
    max_days: int = Field(120, ge=1, le=1000)


@router.get("/history")
def history_status(db: Session = Depends(get_db)) -> dict:
    from app.services import history_backfill as hb

    return hb.status(db)


@router.post("/history/backfill")
def history_start(body: HistoryStartIn, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    from app.services import history_backfill as hb

    try:
        return hb.start(db, start=body.start, end=body.end, steps=body.steps, chunk_days=body.chunk_days,
                        snapshots=body.snapshots, by=f"admin:{user}")
    except hb.BackfillConflict as e:
        raise HTTPException(409, str(e)) from None
    except (LookupError, ValueError) as e:
        raise HTTPException(400, str(e)) from None


@router.post("/history/backfill/action")
def history_action(body: HistoryActionIn, db: Session = Depends(get_db)) -> dict:
    from app.services import history_backfill as hb

    try:
        return hb.set_status(db, body.action)
    except hb.BackfillConflict as e:
        raise HTTPException(409, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@router.post("/history/reprocess")
def history_reprocess(body: ReprocessIn, db: Session = Depends(get_db), user: str = Depends(require_admin)) -> dict:
    if body.end and body.start > body.end:
        raise HTTPException(400, "start 가 end 보다 늦습니다")
    end = body.end or now_kst().date()
    job, created = queue.enqueue(db, "reprocess.public_prices",
                                 {"start": body.start.isoformat(), "end": end.isoformat(), "max_days": body.max_days},
                                 priority=200, dedupe_key=f"reprocess.public_prices:{body.start}:{end}",
                                 created_by=f"admin:{user}")
    return {"created": created, "job": _job_dict(job) if job else None}


# ── 장중 분봉(토스, NAS 읽기 전용) 연결 상태 ───────────────────────────
@router.get("/intraday/status")
def intraday_status(settings: Settings = Depends(get_settings), db: Session = Depends(get_db)) -> dict:
    from app.db.models import IntradaySnapshot
    from app.services import intraday as intraday_svc

    out = intraday_svc.get_intraday_status(settings)
    snap = db.execute(select(IntradaySnapshot.trade_date, IntradaySnapshot.as_of, IntradaySnapshot.computed_at,
                             IntradaySnapshot.elapsed_ms, IntradaySnapshot.last_error)
                      .where(IntradaySnapshot.id == 1)).first()
    out["snapshot"] = None if snap is None else {
        "trade_date": snap[0].isoformat(), "as_of": snap[1], "computed_at": snap[2], "elapsed_ms": snap[3],
        "last_error": snap[4]}
    return out


# 뉴스 메타데이터는 운영자가 직접 확인한 링크·자체 작성 요약만 저장한다.
from datetime import datetime
from urllib.parse import urlsplit

class OutlookNewsInput(BaseModel):
    title: str = Field(min_length=1,max_length=250)
    url: str = Field(min_length=12,max_length=2000)
    published_at: datetime
    summary: str = Field(min_length=1,max_length=600)
    code: str | None = Field(default=None,pattern=r'^[0-9A-Z]{6}$')
    source_confirmed: bool = False

@router.get('/outlook-news')
def list_outlook_news(db: Session=Depends(get_db)):
    from app.db.models import OutlookNews
    from app.services.outlook import allowed,DS_NEWS
    if not allowed(db,DS_NEWS): return []
    return [{'id':r.id,**r.payload,'published_at':r.published_at,'observed_at':r.observed_at} for r in db.scalars(select(OutlookNews).order_by(OutlookNews.observed_at.desc()).limit(100))]

@router.post('/outlook-news')
def create_outlook_news(body: OutlookNewsInput,db: Session=Depends(get_db),actor: str=Depends(require_admin)):
    from app.db.models import OutlookNews
    from app.services.outlook import allowed,DS_NEWS
    if not allowed(db,DS_NEWS): raise HTTPException(403,'뉴스 데이터 이용 권한 확인 필요')
    try: u=urlsplit(body.url)
    except ValueError: raise HTTPException(422,'유효한 HTTPS 기사 링크 필요')
    if not body.source_confirmed or u.scheme!='https' or not u.hostname or u.username or u.password or any(c.isspace() or c=='\\' for c in body.url):
        raise HTTPException(422,'출처 및 이용권 확인, 유효한 HTTPS 기사 링크 필요')
    now=now_kst()
    if body.published_at.tzinfo is None or body.published_at>now:
        raise HTTPException(422,'시간대 포함 발표시각이 필요하며 미래 시각은 허용되지 않습니다')
    r=OutlookNews(published_at=body.published_at,observed_at=now,created_by=actor,payload={'title':body.title,'url':body.url,'summary':body.summary,'code':body.code,'kind':'관리자 확인 뉴스','impact':'가설 — 사업 연관성·가격 선반영·반대 근거 확인'})
    db.add(r);db.commit();return {'id':r.id}


@router.get("/ops")
def ops_status(db: Session = Depends(get_db)) -> dict:
    """워커 실행 기록·기능 설정·기반 데이터 점검(읽기 전용)."""
    from app.services import ops_status as ops

    return ops.overview(db)
