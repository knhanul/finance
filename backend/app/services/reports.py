"""일간·주간 금융 리포트(v0.7 ③).

- 만든 시점에 **저장된** 결과(스냅샷·시장 종합·주도주·테마 온도·숨은 상승주·게시된 이야기)만 모은다.
  새로 계산하지 않는다.
- 섹션마다 근거 데이터셋을 기록하고, 공개·텔레그램 발송 때 그 권한을 다시 확인한다.
- 같은 종류·기간 리포트는 다시 만들면 덮어쓴다(늦게 들어온 결과 반영).
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.timeutil import KST
from app.db.models import (
    AiStory,
    FinanceReport,
    HiddenScan,
    HiddenStockScore,
    LeaderEvent,
    LeaderRun,
    LeaderScore,
    MarketSnapshot,
    MarketSummary,
    Stock,
    Theme,
    ThemeLifecycleHistory,
    ThemeScore,
)
from app.services import hidden as hidden_svc
from app.services import leaders as leader_svc
from app.services import theme_scores as ts_svc
from app.services.market import DS_PRICES, STATE_LABELS

VERSION = "rp-1"
KINDS = ("daily", "weekly")
MARKETS = ("KOSPI", "KOSDAQ")
MARKET_NAMES = {"KOSPI": "코스피", "KOSDAQ": "코스닥"}
SECTION_LABELS = {"market": "시장", "leaders": "주도주", "themes": "테마", "hidden": "숨은 상승주", "stories": "이야기"}
WEEK_NAMES = ("첫째", "둘째", "셋째", "넷째", "다섯째")


class ReportError(ValueError):
    pass


def _trading_days(session: Session, start: date, end: date) -> list[date]:
    return list(session.scalars(select(MarketSnapshot.trade_date).distinct()
                                .where(MarketSnapshot.trade_date.between(start, end))
                                .order_by(MarketSnapshot.trade_date)))


def period_for(session: Session, kind: str, d: date) -> tuple[date, date]:
    if kind == "daily":
        return d, d
    monday = d - timedelta(days=d.weekday())
    days = _trading_days(session, monday, monday + timedelta(days=6))
    days = [x for x in days if x <= d] or [d]
    return monday, days[-1]


def _title(kind: str, start: date, end: date) -> str:
    if kind == "daily":
        return f"{end.month}월 {end.day}일 일간 금융 리포트"
    nth = WEEK_NAMES[min((start.day - 1) // 7, 4)] if start.month == end.month else WEEK_NAMES[0]
    month = end.month if start.month != end.month else start.month
    return (f"{start.year}년 {month}월 {nth} 주 주간 금융 리포트 "
            f"({start.month}/{start.day}–{end.month}/{end.day})")


def _market(session: Session, start: date, end: date) -> dict[str, Any] | None:
    out = []
    for m in MARKETS:
        rows = list(session.scalars(select(MarketSnapshot).where(MarketSnapshot.market == m,
                                                                 MarketSnapshot.trade_date.between(start, end))
                                    .order_by(MarketSnapshot.trade_date)))
        if not rows:
            continue
        rets = [r.ret_cw for r in rows if r.ret_cw is not None]
        ret = (math.prod(1 + x / 100 for x in rets) - 1) * 100 if rets else None
        ups = [r.up_ratio for r in rows if r.up_ratio is not None]
        last = rows[-1]
        summ = session.get(MarketSummary, (last.trade_date, m))
        out.append({"market": m, "name": MARKET_NAMES[m], "days": len(rows),
                    "ret_cw": round(ret, 2) if ret is not None else None,
                    "ret_eq_last": round(last.ret_eq, 2) if last.ret_eq is not None else None,
                    "up_ratio_avg": round(sum(ups) / len(ups), 1) if ups else None,
                    "trading_value_avg": int(sum(int(r.trading_value or 0) for r in rows) / len(rows)),
                    "states": [STATE_LABELS.get(s, s) for s in (summ.states if summ else [])]})
    if not out:
        return None
    return {"items": out, "datasets": [DS_PRICES],
            "note": "시가총액 가중 종목 수익률(시세 기반, 실제 지수와 다를 수 있음). 주간은 일간 수익률을 이어 곱함."}


def _leaders(session: Session, start: date, end: date) -> dict[str, Any] | None:
    main = leader_svc.validate_params(leader_svc.active_version(session).params)["main_period"]
    d = session.scalar(select(func.max(LeaderRun.trade_date)).where(LeaderRun.period == main,
                                                                    LeaderRun.trade_date <= end))
    if d is None or d < start - timedelta(days=7):
        return None
    run = session.get(LeaderRun, (d, main))
    top = session.execute(select(LeaderScore, Stock).join(Stock, Stock.id == LeaderScore.stock_id)
                          .where(LeaderScore.trade_date == d, LeaderScore.period == main,
                                 LeaderScore.rank_all.is_not(None))
                          .order_by(LeaderScore.rank_all).limit(10)).all()
    events = session.execute(select(LeaderEvent, Stock).outerjoin(Stock, Stock.id == LeaderEvent.stock_id)
                             .where(LeaderEvent.trade_date.between(start, end), LeaderEvent.period == main,
                                    LeaderEvent.event_type.in_(("new_leader", "exit", "rotation")))
                             .order_by(LeaderEvent.trade_date, LeaderEvent.id)).all()
    return {"trade_date": d.isoformat(), "period": main,
            "top": [{"rank": s.rank_all, "code": st.short_code, "name": st.name, "score": s.score} for s, st in top],
            "events": [{"trade_date": e.trade_date.isoformat(), "event_type": e.event_type,
                        "label": leader_svc.LABELS.get(e.event_type, e.event_type),
                        "code": st.short_code if st else None, "name": st.name if st else None}
                       for e, st in events][:20],
            "datasets": list(run.datasets) if run and run.datasets else [DS_PRICES]}


def _themes(session: Session, start: date, end: date) -> dict[str, Any] | None:
    d = ts_svc.latest_score_date(session, end)
    if d is None or d < start - timedelta(days=7):
        return None
    rows = session.execute(select(ThemeScore, Theme).join(Theme, Theme.id == ThemeScore.theme_id)
                           .where(ThemeScore.trade_date == d, ThemeScore.rank.is_not(None))
                           .order_by(ThemeScore.rank).limit(5)).all()
    changes = session.execute(select(ThemeLifecycleHistory, Theme)
                              .join(Theme, Theme.id == ThemeLifecycleHistory.theme_id)
                              .where(ThemeLifecycleHistory.trade_date.between(start, end))
                              .order_by(ThemeLifecycleHistory.trade_date)).all()
    ds = sorted({x for s, _ in rows for x in (s.datasets or [])}) or [DS_PRICES]
    return {"trade_date": d.isoformat(),
            "top": [{"rank": s.rank, "slug": t.slug, "name": t.name, "score": s.score,
                     "lifecycle_label": ts_svc.LIFECYCLE_LABELS.get(s.lifecycle_state or "")} for s, t in rows],
            "lifecycle_changes": [{"trade_date": c.trade_date.isoformat(), "slug": t.slug, "name": t.name,
                                   "from": ts_svc.LIFECYCLE_LABELS.get(c.from_state or ""),
                                   "to": ts_svc.LIFECYCLE_LABELS.get(c.to_state or "")} for c, t in changes][:20],
            "datasets": ds}


def _hidden(session: Session, start: date, end: date) -> dict[str, Any] | None:
    scans = list(session.scalars(select(HiddenScan).where(HiddenScan.trade_date.between(start, end))))
    if not scans:
        return None
    rows = session.execute(select(HiddenStockScore, Stock).join(Stock, Stock.id == HiddenStockScore.stock_id)
                           .where(HiddenStockScore.trade_date.between(start, end),
                                  func.jsonb_array_length(HiddenStockScore.new_types) > 0)
                           .order_by(HiddenStockScore.trade_date, HiddenStockScore.score.desc().nulls_last())).all()
    seen: dict[str, dict[str, Any]] = {}
    for h, st in rows:
        seen.setdefault(st.short_code, {"code": st.short_code, "name": st.name, "trade_date": h.trade_date.isoformat(),
                                        "types": [hidden_svc.TYPE_LABELS.get(t, t) for t in h.new_types]})
    return {"new": list(seen.values())[:15], "count": len(seen),
            "datasets": sorted({x for sc in scans for x in (sc.datasets or [])}) or [DS_PRICES]}


def _stories(session: Session, start: date, end: date) -> dict[str, Any] | None:
    lo = datetime.combine(start, time.min, KST).astimezone(UTC)
    hi = datetime.combine(end + timedelta(days=1), time.min, KST).astimezone(UTC)
    rows = list(session.scalars(select(AiStory).where(AiStory.status == "published",
                                                      AiStory.published_at >= lo, AiStory.published_at < hi)
                                .order_by(AiStory.published_at.desc()).limit(12)))
    if not rows:
        return None
    return {"items": [{"id": s.id, "title": s.title, "story_type": s.story_type, "summary": s.summary} for s in rows],
            "datasets": []}  # 게시된 이야기는 게시 시점에 권한을 확인함


BUILDERS = {"market": _market, "leaders": _leaders, "themes": _themes, "hidden": _hidden, "stories": _stories}


def build_report(session: Session, kind: str, d: date) -> FinanceReport:
    if kind not in KINDS:
        raise ReportError("kind 는 daily 또는 weekly")
    start, end = period_for(session, kind, d)
    if not _trading_days(session, start, end):
        raise LookupError(f"{start}~{end} 시장 스냅샷이 없습니다(archive.snapshots 실행 필요)")
    sections = {k: v for k, fn in BUILDERS.items() if (v := fn(session, start, end)) is not None}
    stmt = insert(FinanceReport).values(kind=kind, period_start=start, period_end=end, title=_title(kind, start, end),
                                        sections=sections, version=VERSION)
    stmt = stmt.on_conflict_do_update(index_elements=["kind", "period_end"],
                                      set_={"period_start": start, "title": stmt.excluded.title,
                                            "sections": sections, "version": VERSION, "updated_at": func.now()})
    session.execute(stmt)
    session.commit()
    rep = session.scalar(select(FinanceReport).where(FinanceReport.kind == kind, FinanceReport.period_end == end))
    assert rep is not None
    return rep


def report_dict(rep: FinanceReport, sections: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"id": rep.id, "kind": rep.kind, "kind_label": "일간" if rep.kind == "daily" else "주간", "title": rep.title,
            "period_start": rep.period_start.isoformat(), "period_end": rep.period_end.isoformat(),
            "sections": rep.sections if sections is None else sections, "version": rep.version,
            "updated_at": rep.updated_at.isoformat() if rep.updated_at else None}


def latest(session: Session, kind: str) -> FinanceReport | None:
    return session.scalar(select(FinanceReport).where(FinanceReport.kind == kind)
                          .order_by(FinanceReport.period_end.desc()).limit(1))
