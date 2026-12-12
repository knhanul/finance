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
    LeaderRun,
    MarketIndexDaily,
    MarketSummary,
)
from app.services import flows as flow_svc
from app.services import leaders as leader_svc
from app.services import theme_scores as theme_svc
from app.services.business_reports import DS_DOCUMENT
from app.services.flows import DS_FLOWS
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
    if (m.get("investor_flows") or {}).get("available") and blocked(db, [DS_FLOWS], "public_web"):
        m["investor_flows"] = {"available": False, "hidden": True,
                               "note": "투자자 매매동향 공개 권한 확인 전"}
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


# ── v0.3 주도주·수급 ───────────────────────────────────────────
def _leader_gate(db: Session, d: date, period: int) -> tuple[LeaderRun | None, dict[str, Any] | None]:
    run = db.get(LeaderRun, (d, period))
    if run is None:
        return None, None
    hidden = blocked(db, list(run.datasets), "public_web")
    return run, (_blocked(hidden) if hidden else None)


@router.get("/leaders")
def leaders_public(period: int = 20, market: str | None = Query(None, pattern="^(KOSPI|KOSDAQ)$"),
                   size: str | None = Query(None, pattern="^(large|mid|small)$"),
                   db: Session = Depends(get_db)) -> dict:
    d = leader_svc.latest_leader_date(db, period)
    if d is None:
        return {"blocked": False, "available": False, "period": period}
    run, b = _leader_gate(db, d, period)
    if b:
        return b
    view = leader_svc.leaders_view(db, d, period, market=market, size=size, limit=50)
    view.pop("meta", None)
    view["benchmarks"] = (run.meta or {}).get("benchmarks") if run and not blocked(db, [DS_INDEX], "public_web") \
        else None
    view["blocked"] = False
    view["rotation"] = leader_svc.rotation_view(db, d, period)
    view["history"] = leader_svc.rank_history(db, d, period)
    view["sectors"] = leader_svc.sector_leaders(db, d, period)
    view["events"] = [e for e in leader_svc.events_view(db, d, days=20, period=period)
                      if e["event_type"] != "candidate"][:60]
    view["periods"] = sorted(db.scalars(select(LeaderRun.period).where(LeaderRun.trade_date == d)))
    view["labels"] = leader_svc.LABELS
    view["component_labels"] = leader_svc.COMPONENT_LABELS
    view["stories"] = [_story_public(s) for s in _visible_stories(db, "market-leaders", 3)]
    return view


@router.get("/leaders/{code}")
def leader_stock_public(code: str, db: Session = Depends(get_db)) -> dict:
    out = leader_svc.stock_detail(db, code)
    if out is None or not out.get("available"):
        raise HTTPException(404, "주도주 계산 결과가 없는 종목입니다")
    hidden = sorted({ds for p in out["periods"].values() for ds in blocked(db, p["datasets"], "public_web")})
    if hidden:
        return _blocked(hidden)
    out["blocked"] = False
    out["labels"] = leader_svc.LABELS
    return out


@router.get("/flows")
def flows_public(db: Session = Depends(get_db)) -> dict:
    hidden = blocked(db, [DS_FLOWS, DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    d = flow_svc.latest_flow_date(db)
    if d is None:
        return {"blocked": False, "available": False}
    out = flow_svc.flows_overview(db, d)
    out["blocked"] = False
    out["available"] = True
    return out


# ── 테마(v0.4) ────────────────────────────────────────────────
def _theme_datasets(db: Session, d: date) -> list[str]:
    from app.db.models import ThemeScore

    return sorted({ds for row in db.scalars(select(ThemeScore.datasets).where(ThemeScore.trade_date == d))
                   for ds in (row or [])})


@router.get("/themes")
def themes_public(db: Session = Depends(get_db)) -> dict:
    d = theme_svc.latest_score_date(db)
    if d is None:
        return {"blocked": False, "available": False}
    hidden = blocked(db, _theme_datasets(db, d) or [DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    out = theme_svc.themes_overview(db, d, top=12) or {}
    out |= {"blocked": False, "available": True, "labels": theme_svc.labels(),
            "stories": [_story_public(s) for s in _visible_stories(db, "theme-analysis", 3)]}
    return out


@router.get("/themes/{slug}")
def theme_public(slug: str, db: Session = Depends(get_db)) -> dict:
    out = theme_svc.theme_public_detail(db, slug)
    if out is None:
        raise HTTPException(404, "테마가 없습니다")
    score = out["score"]
    hidden = blocked(db, score["datasets"], "public_web") if score else []
    out["scores_hidden"] = bool(hidden)
    if hidden:
        # 테마 구성(관리자가 정리한 정보)은 보여주되, 시세에서 파생된 값은 숨긴다
        out["score"], out["history"], out["lifecycle_history"] = None, [], []
        out["hidden_datasets"] = hidden
        for m in out["members"]:
            m["return_pct"] = m["rel_pct"] = m["trading_value"] = None
    # 사업보고서 발췌·연결 근거는 OpenDART 원문 공개 권한이 있을 때만
    out["evidence_hidden"] = bool(blocked(db, [DS_DOCUMENT], "public_web"))
    if out["evidence_hidden"]:
        for m in out["members"]:
            m["evidence"], m["rationale"] = [], None
    out["blocked"] = False
    out["labels"] = theme_svc.labels()
    out["stories"] = [] if hidden else [_story_public(s) for s in _visible_stories(db, "theme-analysis", 2)]
    return out
