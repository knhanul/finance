"""관리자 API — v0.3 투자자 수급·주도주(가중치 버전 관리 포함), v0.4 사업보고서."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_admin
from app.core.config import Settings, get_settings
from app.db.models import (
    AnalysisAlgorithmVersion,
    InvestorFlowDaily,
    LeaderRun,
    MarketInvestorFlow,
    Stock,
    SystemSetting,
)
from app.services import backtest, business_reports, financials, flows, hidden, leaders, market

router = APIRouter(prefix="/api/admin", tags=["admin-analysis"], dependencies=[Depends(require_admin)])


def _version_dict(v: AnalysisAlgorithmVersion) -> dict[str, Any]:
    return {"id": v.id, "version": v.version, "params": v.params, "active": v.active, "note": v.note,
            "created_by": v.created_by, "created_at": v.created_at}


def _leader_date(db: Session, trade_date: date | None, period: int) -> date:
    d = trade_date or leaders.latest_leader_date(db, period)
    if d is None:
        raise HTTPException(404, "주도주 계산 결과가 없습니다(analysis.leaders 실행 필요)")
    return d


# ── 주도주 ────────────────────────────────────────────────────
@router.get("/leaders/overview")
def leaders_overview(db: Session = Depends(get_db)) -> dict:
    active = leaders.active_version(db)
    runs = db.execute(select(LeaderRun.trade_date, func.count(), func.max(LeaderRun.computed_at))
                      .group_by(LeaderRun.trade_date).order_by(LeaderRun.trade_date.desc()).limit(30)).all()
    return {
        "active_version": _version_dict(active),
        "versions": [_version_dict(v) for v in db.scalars(
            select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == leaders.KIND)
            .order_by(AnalysisAlgorithmVersion.id.desc()))],
        "runs": [{"trade_date": d, "periods": n, "computed_at": at} for d, n, at in runs],
        "component_labels": leaders.COMPONENT_LABELS,
        "labels": leaders.LABELS,
        "defaults": leaders.DEFAULT_PARAMS,
        "latest_price_date": market.latest_price_date(db),
    }


@router.get("/leaders")
def leaders_list(trade_date: date | None = None, period: int = 20, market_: str | None = Query(None, alias="market"),
                 size: str | None = None, limit: int = Query(50, le=500), db: Session = Depends(get_db)) -> dict:
    d = _leader_date(db, trade_date, period)
    out = leaders.leaders_view(db, d, period, market=market_, size=size, limit=limit)
    out["rotation"] = leaders.rotation_view(db, d, period)
    out["history"] = leaders.rank_history(db, d, period)
    out["dates"] = [x for x in db.scalars(select(LeaderRun.trade_date).where(LeaderRun.period == period)
                                          .order_by(LeaderRun.trade_date.desc()).limit(60))]
    return out


@router.get("/leaders/events")
def leader_events(trade_date: date | None = None, days: int = Query(20, le=250), period: int | None = None,
                  db: Session = Depends(get_db)) -> list[dict]:
    d = trade_date or leaders.latest_leader_date(db)
    return leaders.events_view(db, d, days=days, period=period) if d else []


@router.get("/leaders/stocks/{code}")
def leader_stock(code: str, trade_date: date | None = None, db: Session = Depends(get_db)) -> dict:
    out = leaders.stock_detail(db, code, trade_date)
    if out is None:
        raise HTTPException(404, "종목 없음")
    return out


class LeaderComputeIn(BaseModel):
    trade_date: date | None = None
    periods: list[int] | None = None


@router.post("/leaders/compute")
def leaders_compute(body: LeaderComputeIn, db: Session = Depends(get_db)) -> dict:
    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(400, "저장된 공공데이터 시세가 없습니다")
    try:
        return leaders.compute_leaders(db, d, periods=body.periods)
    except (LookupError, ValueError) as e:
        raise HTTPException(400, str(e)) from e


class VersionIn(BaseModel):
    params: dict[str, Any]
    note: str | None = Field(default=None, max_length=1000)
    activate: bool = True


@router.post("/leaders/versions")
def leaders_new_version(body: VersionIn, db: Session = Depends(get_db),
                        admin: str = Depends(require_admin)) -> dict:
    try:
        v = leaders.create_version(db, body.params, note=body.note, by=admin, activate=body.activate)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return _version_dict(v)


@router.post("/leaders/versions/{version_id}/activate")
def leaders_activate(version_id: int, db: Session = Depends(get_db)) -> dict:
    try:
        return _version_dict(leaders.activate_version(db, version_id))
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


# ── 투자자 수급 ────────────────────────────────────────────────
@router.get("/flows")
def flows_admin(trade_date: date | None = None, db: Session = Depends(get_db)) -> dict:
    d = trade_date or flows.latest_flow_date(db)
    status = {
        "market_rows": db.scalar(select(func.count()).select_from(MarketInvestorFlow)),
        "stock_rows": db.scalar(select(func.count()).select_from(InvestorFlowDaily)),
        "stock_latest": db.scalar(select(func.max(InvestorFlowDaily.trade_date))),
        "stock_count_latest": db.scalar(select(func.count(func.distinct(InvestorFlowDaily.stock_id)))
                                        .where(InvestorFlowDaily.trade_date ==
                                               select(func.max(InvestorFlowDaily.trade_date)).scalar_subquery())),
        "market_latest": db.scalar(select(func.max(MarketInvestorFlow.trade_date))),
    }
    unit = flows.value_unit(db)
    return {"trade_date": d, "status": status, "unit": unit, "inference": flows.infer_value_unit(db),
            "unit_labels": flows.UNIT_LABELS, "overview": flows.flows_overview(db, d) if d else None}


class UnitIn(BaseModel):
    unit: str | None  # won | thousand_won | million_won | None(자동 판정으로 되돌림)


@router.put("/flows/unit")
def flows_unit(body: UnitIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    if body.unit is not None and body.unit not in flows.UNIT_FACTORS:
        raise HTTPException(400, "unit 은 won, thousand_won, million_won 중 하나")
    row = db.get(SystemSetting, flows.UNIT_SETTING)
    if body.unit is None:
        if row:
            db.delete(row)
    else:
        value = {"unit": body.unit, "confirmed_by": admin}
        if row is None:
            db.add(SystemSetting(key=flows.UNIT_SETTING, value=value,
                                 description="KIS 투자자 매매동향 순매수 대금 원값 단위(관리자 확인)"))
        else:
            row.value = value
    db.commit()
    return flows.value_unit(db)


# ── 사업보고서(v0.4) ──────────────────────────────────────────
@router.get("/business-reports")
def business_report_list(q: str | None = None, status: str | None = None,
                         limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                         db: Session = Depends(get_db)) -> dict:
    return {"coverage": business_reports.coverage(db),
            **business_reports.list_reports(db, q=q, status=status, limit=limit, offset=offset)}


@router.get("/business-reports/{report_id}")
def business_report_detail(report_id: int, db: Session = Depends(get_db)) -> dict:
    d = business_reports.report_detail(db, report_id)
    if d is None:
        raise HTTPException(404, "사업보고서가 없습니다")
    return d


# ── 재무(v0.5) ────────────────────────────────────────────────
@router.get("/financials")
def financials_overview(code: str | None = None, db: Session = Depends(get_db)) -> dict:
    out: dict[str, Any] = {"coverage": financials.coverage(db), "company": None}
    if code:
        st = db.scalar(select(Stock).where(Stock.short_code == code.strip())
                       .order_by(Stock.status != "listed").limit(1))
        if st is None or st.company_id is None:
            raise HTTPException(404, "기업이 연결된 종목이 없습니다")
        out["company"] = {"code": st.short_code, "name": st.name,
                          "financials": financials.company_financials(db, st.company_id)}
    return out


# ── 숨은 상승주(v0.5) ─────────────────────────────────────────
class HiddenRunIn(BaseModel):
    trade_date: date | None = None


class HiddenVersionIn(BaseModel):
    params: dict[str, Any]
    note: str | None = None
    activate: bool = True


@router.get("/hidden")
def hidden_overview(type: str | None = None, db: Session = Depends(get_db)) -> dict:
    d = hidden.latest_scan_date(db)
    res = None
    if d is not None:
        try:
            res = hidden.results(db, d, type_=type, limit=50)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
    return {"results": res, "versions": hidden.list_versions(db), "labels": hidden.labels(),
            "defaults": hidden.DEFAULT_PARAMS, "latest_price_date": market.latest_price_date(db)}


@router.post("/hidden/compute")
def hidden_compute(body: HiddenRunIn, db: Session = Depends(get_db)) -> dict:
    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(404, "저장된 시세가 없습니다")
    try:
        return hidden.run_scan(db, d)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@router.post("/hidden/versions")
def hidden_version(body: HiddenVersionIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    try:
        v = hidden.create_version(db, body.params, note=body.note, by=admin, activate=body.activate)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"id": v.id, "version": v.version, "active": v.active}


# ── 백테스트(v0.5) ────────────────────────────────────────────
class BacktestIn(BaseModel):
    kind: str
    start: date
    end: date
    type: str | None = None
    new_only: bool = False
    top_n: int | None = None
    period: int | None = None
    horizons: list[int] | None = None


@router.get("/backtests")
def backtest_list(kind: str | None = None, db: Session = Depends(get_db)) -> dict:
    return {"items": backtest.list_results(db, kind=kind), "kinds": backtest.KINDS, "hidden_types": hidden.TYPE_LABELS}


@router.post("/backtests")
def backtest_run(body: BacktestIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    try:
        r = backtest.run_backtest(db, body.kind, body.model_dump(exclude={"kind"}), by=admin)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return backtest.brief(r)


@router.get("/backtests/{rid}")
def backtest_detail(rid: int, horizon: int | None = None, order: str = Query("worst", pattern="^(worst|best)$"),
                    db: Session = Depends(get_db)) -> dict:
    d = backtest.detail(db, rid, horizon=horizon, order=order)
    if d is None:
        raise HTTPException(404, "백테스트 결과가 없습니다")
    return d


# ── 금융 아카이브(v0.6) ─────────────────────────────────────────
@router.get("/archive")
def archive_overview(db: Session = Depends(get_db)) -> dict:
    from app.services import archive

    return {"snapshots": archive.range_info(db), "features": archive.FEATURES, "version": archive.VERSION}


@router.post("/archive/snapshots")
def archive_compute(db: Session = Depends(get_db)) -> dict:
    from app.services import archive

    return archive.compute_snapshots(db)


# ── 기업 관계(v0.6 ④) ─────────────────────────────────────────
class RelationIn(BaseModel):
    from_code: str
    to_code: str
    relation_type: str
    excerpt: str | None = Field(None, max_length=600)
    report_id: int | None = None
    section_key: str | None = None
    note: str | None = Field(None, max_length=1000)


class RelationAction(BaseModel):
    action: str


def _rel_call(db: Session, fn):
    from app.services import relations

    try:
        return fn()
    except relations.RelationError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        db.rollback()
        raise HTTPException(404, str(e)) from None


@router.get("/relations")
def relations_list(status: str | None = "suggested", code: str | None = None, limit: int = Query(200, le=1000),
                   db: Session = Depends(get_db)) -> dict:
    from app.services import relations

    ids = None
    if code:
        ids = [i for i in db.scalars(select(Stock.company_id).where(Stock.short_code == code.strip())) if i]
        if not ids:
            raise HTTPException(404, f"기업이 연결된 종목이 없습니다: {code}")
    counts = dict(db.execute(select(relations.CompanyRelationship.status, func.count())
                             .group_by(relations.CompanyRelationship.status)).all())
    return {"items": relations.list_relations(db, status=status or None, limit=limit, company_ids=ids),
            "counts": counts, "types": relations.REL_TYPES}


@router.post("/relations")
def relations_add(body: RelationIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    from app.services import relations

    rel = _rel_call(db, lambda: relations.add_manual(db, by=admin, **body.model_dump()))
    return {"id": rel.id, "status": rel.status}


@router.post("/relations/{rel_id}")
def relations_review(rel_id: int, body: RelationAction, db: Session = Depends(get_db),
                     admin: str = Depends(require_admin)) -> dict:
    from app.services import relations

    rel = _rel_call(db, lambda: relations.review(db, rel_id, body.action, by=admin))
    return {"id": rel.id, "status": rel.status}


@router.post("/relations-suggest")
def relations_suggest(db: Session = Depends(get_db)) -> dict:
    from app.services import relations

    return relations.suggest_from_reports(db)


# ── 개인화·리포트·텔레그램(v0.7) ──────────────────────────────
class ReportBuildIn(BaseModel):
    kind: str = Field("daily", pattern="^(daily|weekly)$")
    trade_date: date | None = None


@router.get("/personal")
def personal_overview(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    from app.db.models import FinanceReport, TelegramDelivery
    from app.services import personal, telegram

    td = TelegramDelivery
    deliveries = db.execute(select(td.kind, td.period, td.status, func.count())
                            .group_by(TelegramDelivery.kind, TelegramDelivery.period, TelegramDelivery.status)
                            .order_by(TelegramDelivery.period.desc()).limit(30)).all()
    reps = db.scalars(select(FinanceReport).order_by(FinanceReport.period_end.desc()).limit(20))
    return {"stats": personal.stats(db),
            "telegram": {"configured": telegram.configured(settings),
                         "bot_username": settings.finance_telegram_bot_username.lstrip("@") or None,
                         "deliveries": [{"kind": k, "period": p, "status": s, "count": n}
                                        for k, p, s, n in deliveries]},
            "reports": [{"id": r.id, "kind": r.kind, "title": r.title, "period_end": r.period_end.isoformat(),
                         "sections": sorted(r.sections or {}), "updated_at": r.updated_at} for r in reps]}


@router.post("/personal/telegram-check")
def telegram_check(settings: Settings = Depends(get_settings)) -> dict:
    from app.services import telegram

    try:
        me = telegram.TelegramClient(settings).get_me()
    except telegram.TelegramError as e:
        raise HTTPException(503, str(e)) from None
    return {"ok": True, "username": me.get("username"), "is_bot": me.get("is_bot"),
            "matches_setting": (me.get("username") or "").lower()
            == settings.finance_telegram_bot_username.lstrip("@").lower()}


@router.post("/reports/build")
def reports_build(body: ReportBuildIn, db: Session = Depends(get_db)) -> dict:
    from app.services import reports

    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(404, "저장된 시세가 없습니다")
    try:
        rep = reports.build_report(db, body.kind, d)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    return reports.report_dict(rep)


# ── v1.0 데이터 정확성 ─────────────────────────────────────────
class AccuracyRunIn(BaseModel):
    as_of: date | None = None
    days: int = Field(30, ge=1, le=400)


@router.get("/accuracy")
def accuracy_overview(db: Session = Depends(get_db)) -> dict:
    from app.services import accuracy

    return accuracy.overview(db)


@router.get("/accuracy/{run_id}")
def accuracy_run(run_id: int, db: Session = Depends(get_db)) -> dict:
    from app.db.models import DataAccuracyRun
    from app.services import accuracy

    run = db.get(DataAccuracyRun, run_id)
    if run is None:
        raise HTTPException(404, "점검 기록이 없습니다")
    return accuracy.run_dict(run)


@router.post("/accuracy/run")
def accuracy_run_now(body: AccuracyRunIn, db: Session = Depends(get_db)) -> dict:
    from app.core.timeutil import today_kst
    from app.services import accuracy

    return accuracy.run_dict(accuracy.run_checks(db, body.as_of or today_kst(), days=body.days))


@router.get("/license-review")
def license_review_view(db: Session = Depends(get_db)) -> dict:
    from app.services import license_review

    return license_review.review(db)
