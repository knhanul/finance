"""공개 API(로그인 불필요). 데이터셋의 `public_web` 권한이 allowed/conditional 일 때만 값을 내보낸다.

권한이 없는 섹션은 값 대신 {"blocked": true, "datasets": [...]} 를 돌려주며, 화면은 비공개 안내를 표시한다.
발행된 콘텐츠도 읽을 때마다 권한을 다시 확인한다(권한이 철회되면 즉시 숨김).
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.jobs import caution_lines, current_validation
from app.ai.licenses import blocked
from app.ai.requests import JOB_TYPE_LABELS
from app.api.deps import get_db
from app.core.config import Settings, get_settings
from app.db.models import (
    AiStory,
    EconomicIndicatorCatalog,
    EconomicIndicatorValue,
    LeaderRun,
    MarketIndexDaily,
    MarketSummary,
)
from app.services import backtest as backtest_svc
from app.services import company as company_svc
from app.services import flows as flow_svc
from app.services import hidden as hidden_svc
from app.services import intraday as intraday_svc
from app.services import intraday_story as live
from app.services import leaders as leader_svc
from app.services import live_market as live_mkt
from app.services import theme_scores as theme_svc
from app.services.business_reports import DS_DOCUMENT
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, STATE_LABELS, macro_snapshot
from app.services.naver_themes import DS_NAVER_THEMES

router = APIRouter(prefix="/api/public", tags=["public"])


def _blocked(datasets: list[str]) -> dict[str, Any]:
    return {"blocked": True, "datasets": datasets,
            "message": "데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 공개하지 않습니다."}


def _story_public(s: AiStory, *, full: bool = False) -> dict[str, Any]:
    d = {"id": s.id, "story_type": s.story_type, "label": JOB_TYPE_LABELS.get(s.story_type, s.story_type),
         "title": s.title, "subtitle": s.subtitle, "summary": s.summary, "data_as_of": s.data_as_of,
         "confidence": s.confidence, "published_at": s.published_at,
         # 자동 검증에 걸린 채 게시된 이야기: 화면 아래에 「주의」 표시(문장은 상세 caution)
         "has_caution": not s.validation_passed}
    if s.story_type in live.DAILY_FAMILY:
        # 오늘의 금융 이야기 묶음: 기준·상태(장중 잠정 / 장 마감 잠정 / 확정)를 화면에 항상 표시
        d |= {"state": live.state_of(s.story_type), "basis_label": live.basis_label(s.story_type, s.data_as_of)}
    if full:
        d |= {"story": s.story, "body": s.body,
              "sources": [{"type": x.source_type, "ref": x.ref, "url": x.url, "title": x.title,
                           "published_at": x.published_at, "verified": x.verified} for x in s.sources]}
    return d


def _story_visible(db, story):
    if blocked(db,list(story.license_scope),"public_web"): return False
    if story.story_type in ("outlook-pre","outlook-post"):
        from app.services.outlook import allowed as outlook_allowed
        return story.validation_passed and all(outlook_allowed(db,ds,"public_web") for ds in story.license_scope)
    return True


def _visible_stories(db: Session, story_type: str | None, limit: int,
                     exclude: tuple[str, ...] = ()) -> list[AiStory]:
    q = select(AiStory).where(AiStory.status == "published").order_by(AiStory.published_at.desc())
    if story_type:
        q = q.where(AiStory.story_type == story_type)
    if exclude:
        q = q.where(AiStory.story_type.not_in(exclude))
    out = []
    for s in db.scalars(q.limit(limit * 3)):
        if _story_visible(db,s):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def _daily_family(db: Session, limit: int = 30) -> list[AiStory]:
    """오늘의 금융 이야기 묶음(장중·장 마감·확정)을 '최근 거래일 → 확정 > 마감 > 장중 → 늦은 기준시각' 순으로."""
    q = (select(AiStory).where(AiStory.status == "published", AiStory.story_type.in_(live.DAILY_FAMILY))
         .order_by(AiStory.published_at.desc()).limit(limit))
    rows = [s for s in db.scalars(q) if _story_visible(db, s)]
    return sorted(rows, key=lambda s: live.family_sort_key(s.story_type, s.data_as_of), reverse=True)


def _replaced_by(db: Session, s: AiStory) -> dict[str, Any] | None:
    """같은 날짜에 더 나중 기준(또는 확정) 이야기가 공개됐으면 그 이야기."""
    if s.story_type not in live.DAILY_FAMILY:
        return None
    mine = live.family_sort_key(s.story_type, s.data_as_of)
    for o in _daily_family(db):
        k = live.family_sort_key(o.story_type, o.data_as_of)
        if o.id != s.id and k[0] == mine[0] and k > mine:
            return {"id": o.id, "title": o.title, "story_type": o.story_type,
                    "basis_label": live.basis_label(o.story_type, o.data_as_of)}
    return None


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
    # 확정 시장 분석일이 아니라 지금까지 수집된 최신 값(지표마다 기준일 표시). 없으면 분석일 값
    from app.core.timeutil import now_kst

    items = macro_snapshot(db, now_kst().date())
    if not items:
        row = db.get(MarketSummary, (d, "ALL")) if d else None
        items = (row.metrics.get("macro") if row else None) or {}
    return {"blocked": False, "items": items}


@router.get("/session")
def session_view(db: Session = Depends(get_db)) -> dict:
    """현재 거래 세션과 확정 분석일 — 화면이 '오늘 기준인지, 전 거래일 확정 기준인지' 표시하는 데 쓴다."""
    from app.core.timeutil import now_kst
    from app.services.market_session import current_session

    return current_session(db, now_kst())


@router.get("/home")
def home(db: Session = Depends(get_db)) -> dict:
    d = _latest_summary_date(db)
    daily = _daily_family(db)[:1]
    markets: dict[str, Any] = {}
    market_live = None
    basis = _live_basis(db)
    if basis and (d is None or basis["trade_date"] > d):
        # 장중·장 마감 직후: 토스 1분봉 스냅샷으로 같은 지표를 다시 계산(확정 시세가 들어오면 확정으로 돌아감)
        index_hidden = bool(blocked(db, [DS_INDEX], "public_web"))
        for m, metrics in live_mkt.live_market_metrics(db, basis).items():
            markets[m] = live_mkt.market_public(metrics, index_hidden=index_hidden, basis=basis)
        if markets:
            market_live = {"trade_date": basis["trade_date"], "state": basis["state"], "label": basis["label"],
                           "as_of": basis["as_of"], "confirmed_date": d, "notes": live_mkt.LIVE_NOTES}
    if not markets and d:
        for m in ("KOSPI", "KOSDAQ"):
            row = db.get(MarketSummary, (d, m))
            if row:
                markets[m] = _market_public(db, row)
    return {
        "trade_date": d,
        "market_live": market_live,
        "daily_story": _story_public(daily[0]) if daily else None,
        "stories": [_story_public(s) for s in _visible_stories(db, None, 6, exclude=live.LIVE_TYPES)],
        "markets": markets,
        "macro": _macro_public(db, d),
    }


def _live_basis(db: Session) -> dict[str, Any] | None:
    """장중 현재가 계산에 쓸 스냅샷. 분봉·일봉 시세 공개 권한이 둘 다 있어야 한다."""
    from app.core.timeutil import now_kst

    if blocked(db, [intraday_svc.DS_MINUTE, DS_PRICES], "public_web"):
        return None
    return live_mkt.live_basis(db, now_kst())


@router.get("/live/leaders")
def live_leaders_public(period: int = Query(20, ge=1, le=120), db: Session = Depends(get_db)) -> dict:
    """현재 시장 주도주의 장중 현재가 버전. 쓸 수 없으면 available=false(화면은 확정 순위를 보여 줌)."""
    d = leader_svc.latest_leader_date(db, period)
    if d is None:
        return {"blocked": False, "available": False, "period": period}
    _run, b = _leader_gate(db, d, period)
    if b:
        return b
    basis = _live_basis(db)
    out = live_mkt.live_leaders(db, basis, period) if basis else None
    if out is None:
        return {"blocked": False, "available": False, "period": period}
    if blocked(db, [DS_INDEX], "public_web"):
        out = {**out, "benchmarks": None}
    return {"blocked": False} | out


@router.get("/stories")
def stories(story_type: str | None = None, limit: int = Query(20, le=100), db: Session = Depends(get_db)) -> list:
    # 목록에서는 시간이 지나면 대체되는 장중 이야기를 빼고, 유형을 지정하면 그대로 보여 준다
    exclude = () if story_type else (live.INTRADAY,)
    return [_story_public(s) for s in _visible_stories(db, story_type, limit, exclude=exclude)]


@router.get("/stories/{story_id}")
def story(story_id: int, db: Session = Depends(get_db)) -> dict:
    s = db.get(AiStory, story_id)
    if s is None or s.status != "published" or not _story_visible(db,s):
        raise HTTPException(404, "공개된 이야기가 아닙니다")
    caution = caution_lines(current_validation(db, s)) if not s.validation_passed else []
    return _story_public(s, full=True) | {"replaced_by": _replaced_by(db, s), "caution": caution}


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


@router.get("/live/themes")
def live_themes_public(db: Session = Depends(get_db)) -> dict:
    """오늘의 인기 테마의 장중 현재가 버전. 쓸 수 없으면 available=false(화면은 확정 순위를 보여 줌)."""
    d = theme_svc.latest_score_date(db)
    if d is None:
        return {"blocked": False, "available": False}
    hidden = blocked(db, _theme_datasets(db, d) or [DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    basis = _live_basis(db)
    out = live_mkt.live_themes(db, basis) if basis else None
    if out is None:
        return {"blocked": False, "available": False}
    return {"blocked": False} | out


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
    # 네이버 테마의 편입 사유 문구는 naver/theme_list 공개 권한이 있을 때만(테마 이름·구성 종목은 그대로)
    if any(m.get("origin") == "naver" for m in out["members"]) and blocked(db, [DS_NAVER_THEMES], "public_web"):
        for m in out["members"]:
            if m.get("origin") == "naver":
                m["rationale"] = None
    out["blocked"] = False
    out["labels"] = theme_svc.labels()
    out["stories"] = [] if hidden else [_story_public(s) for s in _visible_stories(db, "theme-analysis", 2)]
    return out


# ── 숨은 상승주·기업 상세(v0.5) ─────────────────────────────────
class HiddenSearch(BaseModel):
    type: str | None = None
    conditions: dict[str, Any] = Field(default_factory=dict)
    sort: str = "score"
    limit: int = Field(50, ge=1, le=200)


def _hidden_public(db: Session, *, type_: str | None, conditions: dict[str, Any] | None, sort: str,
                   limit: int) -> dict:
    from app.db.models import HiddenScan

    d = hidden_svc.latest_scan_date(db)
    if d is None:
        return {"blocked": False, "available": False, "labels": hidden_svc.labels()}
    scan = db.get(HiddenScan, d)
    # 점수·유형은 탐색에 쓴 모든 데이터셋(시세·지수·수급·재무)에서 파생되므로 하나라도 권한이 없으면 공개하지 않는다
    hidden = blocked(db, list(scan.datasets) if scan else [DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    try:
        out = hidden_svc.results(db, d, type_=type_, conditions=conditions, sort=sort, limit=limit)
    except (ValueError, PermissionError) as e:
        raise HTTPException(400, str(e)) from e
    bt = backtest_svc.latest_hidden_summaries(db)
    out |= {"blocked": False, "available": True, "labels": hidden_svc.labels(),
            "default_conditions": hidden_svc.validate_params(scan.params)["types"] if scan else {},
            "backtests": {t: v for t, v in bt.items() if not blocked(db, v["datasets"], "public_web")},
            "stories": [_story_public(s) for s in _visible_stories(db, "hidden-growth", 3)]}
    return out


@router.get("/hidden")
def hidden_public(type: str | None = None, sort: str = "score", limit: int = Query(50, ge=1, le=200),
                  db: Session = Depends(get_db)) -> dict:
    return _hidden_public(db, type_=type, conditions=None, sort=sort, limit=limit)


@router.post("/hidden/search")
def hidden_search_public(body: HiddenSearch, db: Session = Depends(get_db)) -> dict:
    """사용자 검색 조건(저장된 지표 대상, 읽기 전용). 조건은 서버에 저장하지 않는다."""
    if len(body.conditions) > 20:
        raise HTTPException(400, "조건은 20개까지 지정할 수 있습니다")
    return _hidden_public(db, type_=body.type, conditions=body.conditions, sort=body.sort, limit=body.limit)


def _strip_doc_excerpts(db: Session, evidence: list[dict[str, Any]]) -> None:
    """사업보고서 근거 문장·공급계약 공시 원문 항목은 dart/document 공개 권한이 있을 때만 싣는다
    (접수번호·보고서명·원문 링크는 남김)."""
    if not any(e.get("source_type") in ("business_report", "disclosure") for e in evidence):
        return
    if blocked(db, [DS_DOCUMENT], "public_web"):
        for e in evidence:
            if e.get("source_type") == "business_report":
                e["excerpt"] = None
                e["excerpt_hidden"] = True
            elif e.get("source_type") == "disclosure":
                for k in ("amount", "sales_ratio", "start_date", "end_date", "contract_date", "contract_name"):
                    e.pop(k, None)
                e["excerpt_hidden"] = True
    for e in evidence:
        e.pop("report_id", None)


@router.get("/stocks/{code}")
def stock_public(code: str, db: Session = Depends(get_db)) -> dict:
    """기업 이야기: 섹션마다 계산에 쓴 데이터셋의 공개 권한을 따로 확인한다."""
    if not code.isalnum() or len(code) > 9:
        raise HTTPException(404, "종목이 없습니다")
    out = company_svc.company_detail(db, code)
    if out is None:
        raise HTTPException(404, "종목이 없습니다")
    hidden_sections: dict[str, list[str]] = {}
    for key in ("company", "price", "financials", "leader", "hidden", "report"):
        sec = out.get(key)
        if not sec:
            continue
        b = blocked(db, sec.get("datasets") or [], "public_web")
        if key == "financials" and b == [DS_PRICES]:
            # 시가총액 기반 지표(PER·PBR)만 빼고 재무는 공개
            for k in ("market_cap", "per", "pbr"):
                (sec.get("metrics") or {}).pop(k, None)
            sec["datasets"] = [ds for ds in sec["datasets"] if ds != DS_PRICES]
            b = []
        if b:
            out[key] = None
            hidden_sections[key] = b
    _strip_doc_excerpts(db, [e for r in out.get("relations") or [] for e in r["evidence"]])
    out["hidden_sections"] = hidden_sections
    out["labels"] = {"hidden_types": hidden_svc.TYPE_LABELS, "hidden_metrics": hidden_svc.METRICS,
                     "leader": leader_svc.LABELS}
    out["blocked"] = False
    return out


# ── 금융 아카이브(v0.6) ─────────────────────────────────────────
@router.get("/timemachine")
def timemachine_public(date_: date | None = Query(None, alias="date"), db: Session = Depends(get_db)) -> dict:
    from app.services import timemachine as tm

    if date_ is None:
        rng = tm.available_range(db)
        if not rng["last"]:
            return {"blocked": False, "available": False}
        date_ = date.fromisoformat(rng["last"])
    out = tm.timemachine(db, date_)
    if out is None:
        return {"blocked": False, "available": False, "range": tm.available_range(db),
                "message": "선택한 날짜 이전의 저장된 시장 자료가 없습니다."}
    hidden_sections: dict[str, list[str]] = {}

    def gate(key: str, datasets: list[str]) -> bool:
        b = blocked(db, datasets, "public_web")
        if b:
            hidden_sections[key] = b
        return not b

    for m, mk in list(out["markets"].items()):
        if not gate(f"market_{m}", mk["datasets"]):
            out["markets"].pop(m)
        elif mk.get("index") and not gate(f"index_{m}", mk["index"]["datasets"]):
            mk.pop("index")
    for key in ("leaders", "themes", "hidden", "macro", "disclosures"):
        sec = out.get(key)
        if sec and key in ("macro", "disclosures") and not sec["items"]:
            continue  # 보여줄 값이 없으면 권한 안내도 하지 않는다
        if sec and not gate(key, sec["datasets"]):
            out[key] = None
    after = out["after"]
    if blocked(db, [DS_PRICES], "public_web"):
        after["markets"] = {}
    if not out["leaders"]:
        after.pop("leaders", None)
    if not out["themes"]:
        after.pop("themes", None)
    stories = out.pop("_stories")
    out["stories"] = [{**_story_public(x["story"]), "written": x["written"]} for x in stories
                      if not blocked(db, list(x["story"].license_scope), "public_web")]
    out["hidden_sections"] = hidden_sections
    out |= {"blocked": False, "available": True}
    return out


@router.get("/similar")
def similar_public(market: str = Query("KOSPI", pattern="^(KOSPI|KOSDAQ)$"),
                   date_: date | None = Query(None, alias="date"), k: int = Query(5, ge=1, le=20),
                   features: str | None = None, db: Session = Depends(get_db)) -> dict:
    """과거 유사 시장(기준일보다 앞선 날만). 시세 데이터셋 공개 권한 필요."""
    from app.services import archive

    hidden = blocked(db, [DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    feats = [f for f in features.split(",") if f] if features else None
    try:
        out = archive.similar(db, market, date_, k=k, features=feats)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    out |= {"blocked": False, "feature_defs": archive.FEATURES,
            "stories": [_story_public(s) for s in _visible_stories(db, "historical-analysis", 3)]}
    return out


@router.get("/history/leaders")
def leader_history_public(period: int | None = None, bucket: str = Query("month", pattern="^(week|month)$"),
                          db: Session = Depends(get_db)) -> dict:
    from app.services import history

    out = history.leader_history(db, period=period, bucket=bucket)
    if out.get("available"):
        hidden = blocked(db, out["datasets"], "public_web")
        if hidden:
            return _blocked(hidden)
    return out | {"blocked": False}


@router.get("/history/themes")
def theme_history_public(bucket: str = Query("month", pattern="^(week|month)$"), db: Session = Depends(get_db)) -> dict:
    from app.services import history

    out = history.theme_history(db, bucket=bucket)
    if out.get("available"):
        hidden = blocked(db, out["datasets"], "public_web")
        if hidden:
            return _blocked(hidden)
    return out | {"blocked": False}


@router.get("/longterm")
def longterm_public(market: str = Query("KOSPI", pattern="^(KOSPI|KOSDAQ)$"), db: Session = Depends(get_db)) -> dict:
    from app.services import history

    hidden = blocked(db, [DS_PRICES], "public_web")
    if hidden:
        return _blocked(hidden)
    out = history.market_long_term(db, market) | {"blocked": False}
    rel = history.macro_relations(db, market) if out.get("available") else {"available": False}
    if rel.get("available") and rel["items"] and blocked(db, [DS_MACRO], "public_web"):
        rel = {"available": False, "hidden": True, "datasets": [DS_MACRO]}
    out["macro_relations"] = rel
    return out


@router.get("/graph")
def graph_public(center: str | None = Query(None, max_length=90), depth: int = Query(1, ge=1, le=2),
                 db: Session = Depends(get_db)) -> dict:
    """금융 지식 그래프: 관리자가 확정한 구조 정보만(시세·점수 없음). 사업보고서 근거 문장은 권한 확인 후."""
    from app.services import graph as graph_svc

    try:
        out = graph_svc.neighborhood(db, center, depth)
    except graph_svc.GraphError as e:
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    _strip_doc_excerpts(db, [e for edge in out["edges"] for e in edge.get("evidence") or []])
    out["blocked"] = False
    return out


# ── 일간·주간 리포트(v0.7) ─────────────────────────────────────
@router.get("/reports")
def reports_public(kind: str | None = Query(None, pattern="^(daily|weekly)$"), limit: int = Query(30, ge=1, le=100),
                   db: Session = Depends(get_db)) -> dict:
    from app.db.models import FinanceReport

    q = select(FinanceReport).order_by(FinanceReport.period_end.desc(), FinanceReport.kind.desc()).limit(limit)
    if kind:
        q = q.where(FinanceReport.kind == kind)
    return {"items": [{"id": r.id, "kind": r.kind, "title": r.title, "period_start": r.period_start.isoformat(),
                       "period_end": r.period_end.isoformat()} for r in db.scalars(q)]}


@router.get("/reports/{report_id}")
def report_public(report_id: int, db: Session = Depends(get_db)) -> dict:
    """리포트: 섹션마다 근거 데이터셋의 공개 권한을 지금 다시 확인한다."""
    from app.db.models import FinanceReport
    from app.services import reports as report_svc

    rep = db.get(FinanceReport, report_id)
    if rep is None:
        raise HTTPException(404, "리포트가 없습니다")
    shown, hidden_sections = {}, {}
    for k, sec in (rep.sections or {}).items():
        b = blocked(db, list(sec.get("datasets") or []), "public_web") if sec.get("datasets") else []
        if b:
            hidden_sections[k] = b
        else:
            shown[k] = sec
    out = report_svc.report_dict(rep, shown)
    out |= {"blocked": False, "hidden_sections": hidden_sections, "section_labels": report_svc.SECTION_LABELS}
    return out


# ── 장중 분봉(토스, NAS 읽기 전용) ─────────────────────────────────
@router.get("/intraday/summary")
def intraday_summary(limit: int = Query(30, ge=1, le=100), db: Session = Depends(get_db)) -> dict:
    ds = [intraday_svc.DS_MINUTE]
    if blocked(db, ds, "public_web"):
        return _blocked(ds)
    out = intraday_svc.get_intraday_summary(db, limit=limit)  # 저장된 스냅샷만 읽는다(NAS 직접 조회 없음)
    out.pop("elapsed_ms", None)
    return {"blocked": False} | out


@router.get("/intraday/bars/{code}")
def intraday_bars(code: str, interval: int = Query(5), limit: int = Query(120, ge=1, le=800),
                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings)) -> dict:
    if interval not in intraday_svc.INTERVALS:
        raise HTTPException(422, "interval 은 1, 5, 15, 30 중 하나")
    if not intraday_svc.CODE_RE.match(code.strip().upper()):
        raise HTTPException(422, "종목코드 형식이 아닙니다")
    ds = [intraday_svc.DS_MINUTE]
    if blocked(db, ds, "public_web"):
        return _blocked(ds)
    db.close()
    return {"blocked": False} | intraday_svc.get_stock_intraday_bars(settings, code, interval, limit)
