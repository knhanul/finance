"""공개 API(로그인 불필요). 데이터셋의 `public_web` 권한이 allowed/conditional 일 때만 값을 내보낸다.

권한이 없는 섹션은 값 대신 {"blocked": true, "datasets": [...]} 를 돌려주며, 화면은 비공개 안내를 표시한다.
발행된 콘텐츠도 읽을 때마다 권한을 다시 확인한다(권한이 철회되면 즉시 숨김).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.licenses import blocked
from app.ai.requests import JOB_TYPE_LABELS
from app.api.deps import get_db
from app.db.models import (
    AiStory,
    EconomicIndicatorCatalog,
    EconomicIndicatorValue,
    MarketIndexDaily,
    MarketSummary,
)
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, STATE_LABELS

router = APIRouter(prefix="/api/public", tags=["public"])


def _blocked(datasets: list[str]) -> dict[str, Any]:
    return {"blocked": True, "datasets": datasets,
            "message": "데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 공개하지 않습니다."}


def _story_public(s: AiStory, *, full: bool = False) -> dict[str, Any]:
    d = {"id": s.id, "story_type": s.story_type, "label": JOB_TYPE_LABELS.get(s.story_type, s.story_type),
         "title": s.title, "subtitle": s.subtitle, "summary": s.summary, "data_as_of": s.data_as_of,
         "confidence": s.confidence, "published_at": s.published_at}
    if full:
        d |= {"story": s.story, "body": s.body,
              "sources": [{"type": x.source_type, "ref": x.ref, "url": x.url, "title": x.title,
                           "published_at": x.published_at, "verified": x.verified} for x in s.sources]}
    return d


def _visible_stories(db: Session, story_type: str | None, limit: int) -> list[AiStory]:
    q = select(AiStory).where(AiStory.status == "published").order_by(AiStory.published_at.desc())
    if story_type:
        q = q.where(AiStory.story_type == story_type)
    out = []
    for s in db.scalars(q.limit(limit * 3)):
        if not blocked(db, list(s.license_scope), "public_web"):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _market_public(db: Session, row: MarketSummary) -> dict[str, Any]:
    if blocked(db, [DS_PRICES], "public_web"):
        return _blocked([DS_PRICES])
    m = dict(row.metrics)
    index_hidden = bool(m.get("index")) and bool(blocked(db, [DS_INDEX], "public_web"))
    if index_hidden:
        m["index"] = None
    return {"blocked": False, "metrics": m, "states": [{"code": s, "label": STATE_LABELS.get(s, s)}
                                                       for s in row.states],
            "index_hidden": index_hidden, "computed_at": row.computed_at}


def _latest_summary_date(db: Session) -> date | None:
    return db.scalar(select(MarketSummary.trade_date).where(MarketSummary.market != "ALL")
                     .order_by(MarketSummary.trade_date.desc()).limit(1))


def _macro_public(db: Session, d: date | None) -> dict[str, Any]:
    if blocked(db, [DS_MACRO], "public_web"):
        return _blocked([DS_MACRO])
    row = db.get(MarketSummary, (d, "ALL")) if d else None
    return {"blocked": False, "items": (row.metrics.get("macro") if row else None) or {}}


@router.get("/home")
def home(db: Session = Depends(get_db)) -> dict:
    d = _latest_summary_date(db)
    daily = _visible_stories(db, "daily-story", 1)
    markets: dict[str, Any] = {}
    if d:
        for m in ("KOSPI", "KOSDAQ"):
            row = db.get(MarketSummary, (d, m))
            if row:
                markets[m] = _market_public(db, row)
    return {
        "trade_date": d,
        "daily_story": _story_public(daily[0]) if daily else None,
        "stories": [_story_public(s) for s in _visible_stories(db, None, 6)],
        "markets": markets,
        "macro": _macro_public(db, d),
    }


@router.get("/stories")
def stories(story_type: str | None = None, limit: int = Query(20, le=100), db: Session = Depends(get_db)) -> list:
    return [_story_public(s) for s in _visible_stories(db, story_type, limit)]


@router.get("/stories/{story_id}")
def story(story_id: int, db: Session = Depends(get_db)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None or s.status != "published" or blocked(db, list(s.license_scope), "public_web"):
        raise HTTPException(404, "공개된 이야기가 아닙니다")
    return _story_public(s, full=True)


@router.get("/market")
def market_view(trade_date: date | None = None, db: Session = Depends(get_db)) -> dict:
    d = trade_date or _latest_summary_date(db)
    dates = list(db.scalars(select(MarketSummary.trade_date).where(MarketSummary.market == "KOSPI")
                            .order_by(MarketSummary.trade_date.desc()).limit(30)))
    if d is None:
        return {"trade_date": None, "dates": [], "markets": {}}
    out = {}
    for m in ("KOSPI", "KOSDAQ"):
        row = db.get(MarketSummary, (d, m))
        if row:
            out[m] = _market_public(db, row)
    if not out:
        raise HTTPException(404, "해당일 분석 결과가 없습니다")
    return {"trade_date": d, "dates": dates, "markets": out}


@router.get("/indices")
def indices(days: int = Query(180, ge=5, le=3650), db: Session = Depends(get_db)) -> dict:
    if blocked(db, [DS_INDEX], "public_web"):
        return _blocked([DS_INDEX])
    latest = db.scalar(select(MarketIndexDaily.trade_date).order_by(MarketIndexDaily.trade_date.desc()).limit(1))
    if latest is None:
        return {"blocked": False, "latest": None, "series": {}}
    rows = db.scalars(select(MarketIndexDaily).where(MarketIndexDaily.trade_date >= latest - timedelta(days=days),
                                                     MarketIndexDaily.provider_code == "kis")
                      .order_by(MarketIndexDaily.index_code, MarketIndexDaily.trade_date))
    series: dict[str, dict[str, Any]] = {}
    for r in rows:
        s = series.setdefault(r.index_code, {"name": r.name, "points": []})
        s["points"].append({"date": r.trade_date, "close": r.close, "change_rate": r.change_rate})
    return {"blocked": False, "latest": latest, "series": series}


@router.get("/macro")
def macro(points: int = Query(60, ge=2, le=500), db: Session = Depends(get_db)) -> dict:
    if blocked(db, [DS_MACRO], "public_web"):
        return _blocked([DS_MACRO])
    items = []
    for cat in db.scalars(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.verified.is_(True),
                                                                 EconomicIndicatorCatalog.enabled.is_(True))
                          .order_by(EconomicIndicatorCatalog.category, EconomicIndicatorCatalog.id)):
        vals = list(db.scalars(select(EconomicIndicatorValue).where(EconomicIndicatorValue.catalog_id == cat.id,
                                                                    EconomicIndicatorValue.value.is_not(None))
                               .order_by(EconomicIndicatorValue.period.desc()).limit(points)))
        if not vals:
            continue
        items.append({"key": cat.key, "name": cat.name, "category": cat.category, "cycle": cat.cycle,
                      "unit": vals[0].unit or cat.unit,
                      "points": [{"period": v.period, "value": v.value} for v in reversed(vals)]})
    return {"blocked": False, "items": items, "source": "한국은행 ECOS"}
