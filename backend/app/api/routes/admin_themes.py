"""관리자 API — v0.4 ② 테마 DB·종목 연결·근거·병합/분리."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_admin
from app.db.models import Stock, Theme, ThemeCandidate, ThemeLinkSuggestion, ThemeRelationship
from app.services import market, theme_classify, theme_discovery, theme_scores
from app.services import themes as th

router = APIRouter(prefix="/api/admin/themes", tags=["admin-themes"], dependencies=[Depends(require_admin)])


def _theme(db: Session, theme_id: int) -> Theme:
    t = db.get(Theme, theme_id)
    if t is None:
        raise HTTPException(404, "테마가 없습니다")
    return t


def _stock(db: Session, code: str) -> Stock:
    st = db.scalar(select(Stock).where(Stock.short_code == code.strip()).order_by(Stock.status != "listed").limit(1))
    if st is None:
        raise HTTPException(404, f"종목이 없습니다: {code}")
    return st


def _run(db: Session, fn):
    try:
        out = fn()
        db.commit()
        return out
    except th.ThemeError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        db.rollback()
        raise HTTPException(404, str(e)) from None


class ThemeIn(BaseModel):
    name: str
    level: int = Field(ge=1, le=3)
    parent_id: int | None = None
    description: str | None = None
    keywords: list[str] = []
    aliases: list[str] = []
    status: str = "active"
    slug: str | None = None


class ThemePatch(BaseModel):
    name: str | None = None
    level: int | None = Field(None, ge=1, le=3)
    parent_id: int | None = None
    description: str | None = None
    keywords: list[str] | None = None
    aliases: list[str] | None = None
    status: str | None = None


class LinkIn(BaseModel):
    code: str
    relation_type: str
    relevance_score: int | None = Field(None, ge=0, le=100)
    rationale: str | None = None
    valid_until: date | None = None
    reason: str | None = None


class EvidenceIn(BaseModel):
    code: str | None = None
    source_type: str
    excerpt: str
    report_id: int | None = None
    section_key: str | None = None
    url: str | None = None
    source_date: date | None = None


class MergeIn(BaseModel):
    target_id: int
    reason: str | None = None


class SplitIn(BaseModel):
    name: str
    codes: list[str]
    keywords: list[str] = []
    reason: str | None = None


class RelationIn(BaseModel):
    other_id: int
    relation_type: str
    note: str | None = None


@router.get("")
def list_themes(db: Session = Depends(get_db)) -> dict:
    return {"tree": th.theme_tree(db), "labels": th.labels()}


@router.get("/stock-lookup")
def stock_lookup(code: str, db: Session = Depends(get_db)) -> dict:
    d = th.stock_lookup(db, code)
    if d is None:
        raise HTTPException(404, f"종목이 없습니다: {code}")
    return d


class AcceptIn(BaseModel):
    relation_type: str | None = None
    relevance_score: int | None = Field(None, ge=0, le=100)
    rationale: str | None = None


class NoteIn(BaseModel):
    note: str | None = None


class ApproveIn(BaseModel):
    name: str | None = None
    target_theme_id: int | None = None
    parent_id: int | None = None
    level: int | None = Field(None, ge=1, le=3)
    keywords: list[str] | None = None
    codes: list[str] | None = None
    relation_type: str = "unverified"
    note: str | None = None


class RunIn(BaseModel):
    action: str  # rule_classify | ai_classify | discover
    limit: int | None = Field(None, ge=1, le=500)
    codes: list[str] | None = None
    trade_date: date | None = None


@router.get("/suggestions")
def suggestions(status: str = "pending", source: str | None = None, theme_id: int | None = None,
                q: str | None = None, limit: int = 50, offset: int = 0, db: Session = Depends(get_db)) -> dict:
    return theme_classify.list_suggestions(db, status=status, source=source, theme_id=theme_id, q=q,
                                           limit=min(max(limit, 1), 200), offset=max(offset, 0))


@router.post("/suggestions/{sid}/accept")
def accept(sid: int, body: AcceptIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    sug = db.get(ThemeLinkSuggestion, sid)
    if sug is None:
        raise HTTPException(404, "제안이 없습니다")
    return _run(db, lambda: theme_classify.accept_suggestion(db, sug, relation_type=body.relation_type,
                                                             relevance_score=body.relevance_score,
                                                             rationale=body.rationale, by=admin))


@router.post("/suggestions/{sid}/reject")
def reject(sid: int, body: NoteIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    sug = db.get(ThemeLinkSuggestion, sid)
    if sug is None:
        raise HTTPException(404, "제안이 없습니다")
    _run(db, lambda: theme_classify.reject_suggestion(db, sug, note=body.note, by=admin))
    return {"ok": True}


@router.get("/candidates")
def candidates(status: str = "pending", db: Session = Depends(get_db)) -> dict:
    return {"items": theme_discovery.list_candidates(db, status=status)}


@router.post("/candidates/{cid}/approve")
def approve(cid: int, body: ApproveIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    cand = db.get(ThemeCandidate, cid)
    if cand is None:
        raise HTTPException(404, "후보가 없습니다")
    t = _run(db, lambda: theme_discovery.approve_candidate(db, cand, **body.model_dump(), by=admin))
    return {"theme_id": t.id, "slug": t.slug}


@router.post("/candidates/{cid}/reject")
def reject_cand(cid: int, body: NoteIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    cand = db.get(ThemeCandidate, cid)
    if cand is None:
        raise HTTPException(404, "후보가 없습니다")
    _run(db, lambda: theme_discovery.reject_candidate(db, cand, note=body.note, by=admin))
    return {"ok": True}


@router.post("/candidates/{cid}/research")
def research(cid: int, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    cand = db.get(ThemeCandidate, cid)
    if cand is None:
        raise HTTPException(404, "후보가 없습니다")
    if cand.source != "market":
        raise HTTPException(400, "시장 탐지 후보만 공통점 조사를 요청할 수 있습니다")
    return theme_discovery.enqueue_discovery_ai(db, cand, by=admin, force=True)


@router.post("/run")
def run_action(body: RunIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    """작은 범위의 즉시 실행(관리자). 전체 기업 대상은 수집 작업으로 등록하는 것을 권장."""
    try:
        if body.action == "rule_classify":
            return theme_classify.rule_classify(db, codes=body.codes, limit=body.limit)
        if body.action == "ai_classify":
            return theme_classify.enqueue_ai_classification(db, limit=body.limit or 20, codes=body.codes, by=admin)
        if body.action == "discover":
            d = body.trade_date or market.latest_price_date(db)
            if d is None:
                raise HTTPException(404, "저장된 시세가 없습니다")
            return theme_discovery.discover(db, d)
    except (ValueError, LookupError) as e:
        raise HTTPException(400, str(e)) from None
    raise HTTPException(400, "action 은 rule_classify·ai_classify·discover")


class ScoreRunIn(BaseModel):
    trade_date: date | None = None


class ScoreVersionIn(BaseModel):
    params: dict[str, Any]
    note: str | None = None
    activate: bool = True


@router.get("/scores")
def scores(trade_date: date | None = None, db: Session = Depends(get_db)) -> dict:
    return {"overview": theme_scores.themes_overview(db, trade_date, top=30),
            "versions": theme_scores.list_versions(db), "labels": theme_scores.labels()}


@router.post("/scores/compute")
def compute_scores(body: ScoreRunIn, db: Session = Depends(get_db)) -> dict:
    d = body.trade_date or market.latest_price_date(db)
    if d is None:
        raise HTTPException(404, "저장된 시세가 없습니다")
    try:
        return theme_scores.compute_theme_scores(db, d)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


@router.post("/scores/versions")
def score_version(body: ScoreVersionIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    try:
        v = theme_scores.create_version(db, body.params, note=body.note, by=admin, activate=body.activate)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"id": v.id, "version": v.version, "active": v.active}


@router.post("")
def create_theme(body: ThemeIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    t = _run(db, lambda: th.create_theme(db, **body.model_dump(), by=admin))
    return {"id": t.id, "slug": t.slug}


@router.get("/{theme_id}")
def theme_detail(theme_id: int, db: Session = Depends(get_db)) -> dict:
    d = th.theme_detail(db, theme_id)
    if d is None:
        raise HTTPException(404, "테마가 없습니다")
    return d


@router.patch("/{theme_id}")
def update_theme(theme_id: int, body: ThemePatch, db: Session = Depends(get_db),
                 admin: str = Depends(require_admin)) -> dict:
    t = _theme(db, theme_id)
    data: dict[str, Any] = body.model_dump(exclude_unset=True)
    _run(db, lambda: th.update_theme(db, t, data, by=admin))
    return {"id": t.id}


@router.post("/{theme_id}/stocks")
def link_stock(theme_id: int, body: LinkIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    t, st = _theme(db, theme_id), _stock(db, body.code)
    _run(db, lambda: th.link_stock(db, t, st, relation_type=body.relation_type, relevance_score=body.relevance_score,
                                   rationale=body.rationale, valid_until=body.valid_until, reason=body.reason,
                                   by=admin))
    return {"ok": True}


@router.post("/{theme_id}/stocks/{code}/verify")
def verify_link(theme_id: int, code: str, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    t, st = _theme(db, theme_id), _stock(db, code)
    _run(db, lambda: th.verify_link(db, t, st, by=admin))
    return {"ok": True}


@router.delete("/{theme_id}/stocks/{code}")
def unlink_stock(theme_id: int, code: str, reason: str | None = None, db: Session = Depends(get_db),
                 admin: str = Depends(require_admin)) -> dict:
    t, st = _theme(db, theme_id), _stock(db, code)
    _run(db, lambda: th.unlink_stock(db, t, st, reason=reason, by=admin))
    return {"ok": True}


@router.post("/{theme_id}/evidence")
def add_evidence(theme_id: int, body: EvidenceIn, db: Session = Depends(get_db),
                 admin: str = Depends(require_admin)) -> dict:
    t = _theme(db, theme_id)
    st = _stock(db, body.code) if body.code else None
    ev = _run(db, lambda: th.add_evidence(db, t, st, source_type=body.source_type, excerpt=body.excerpt,
                                          report_id=body.report_id, section_key=body.section_key, url=body.url,
                                          source_date=body.source_date, by=admin))
    return {"id": ev.id}


@router.post("/{theme_id}/merge")
def merge(theme_id: int, body: MergeIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    src, tgt = _theme(db, theme_id), _theme(db, body.target_id)
    return _run(db, lambda: th.merge_themes(db, src, tgt, reason=body.reason, by=admin))


@router.post("/{theme_id}/split")
def split(theme_id: int, body: SplitIn, db: Session = Depends(get_db), admin: str = Depends(require_admin)) -> dict:
    src = _theme(db, theme_id)
    ids = [_stock(db, c).id for c in body.codes]
    new, n = _run(db, lambda: th.split_theme(db, src, name=body.name, stock_ids=ids, keywords=body.keywords,
                                             reason=body.reason, by=admin))
    return {"id": new.id, "moved": n}


@router.post("/{theme_id}/relations")
def add_relation(theme_id: int, body: RelationIn, db: Session = Depends(get_db),
                 admin: str = Depends(require_admin)) -> dict:
    a, b = _theme(db, theme_id), _theme(db, body.other_id)
    r = _run(db, lambda: th.add_relation(db, a, b, body.relation_type, note=body.note, by=admin))
    return {"id": r.id}


@router.delete("/{theme_id}/relations/{relation_id}")
def remove_relation(theme_id: int, relation_id: int, db: Session = Depends(get_db)) -> dict:
    r = db.get(ThemeRelationship, relation_id)
    if r is None or theme_id not in (r.theme_a_id, r.theme_b_id):
        raise HTTPException(404, "관계가 없습니다")
    db.delete(r)
    db.commit()
    return {"ok": True}
