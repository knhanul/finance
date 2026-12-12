"""관심 종목·테마 변화 알림(v0.7 ②).

- 기준일에 **저장된** 결과만으로 만든다(새로 계산하지 않음): 시세 등락, 주도주 사건, 숨은 상승주 신규 발견,
  테마 생애주기 변화, 사업보고서 공시.
- 알림을 만들 때 그 근거 데이터셋의 공개 권한(public_web)을 확인하고, 미확인이면 만들지 않는다.
  보여줄 때도 다시 확인한다(personal.notification_dict).
- 같은 날 같은 사건은 한 번만(dedupe_key). 매수·매도 표현을 쓰지 않는다.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.licenses import blocked
from app.db.models import (
    BusinessReport,
    HiddenScan,
    HiddenStockScore,
    LeaderEvent,
    LeaderRun,
    Stock,
    StockPriceDaily,
    Theme,
    ThemeLifecycleHistory,
    ThemeScore,
    User,
    UserNotification,
    WatchlistItem,
)
from app.services import hidden as hidden_svc
from app.services import leaders as leader_svc
from app.services import personal
from app.services import theme_scores as ts_svc
from app.services.market import DS_PRICES

log = logging.getLogger(__name__)

DS_DISCLOSURE = "dart/disclosure_list"
LEADER_EVENTS = ("new_leader", "exit", "strengthening", "weakening")


def _watchers(session: Session) -> tuple[dict[str, list[User]], dict[str, list[User]]]:
    stocks: dict[str, list[User]] = defaultdict(list)
    themes: dict[str, list[User]] = defaultdict(list)
    for it, u in session.execute(select(WatchlistItem, User).join(User, User.id == WatchlistItem.user_id)):
        (stocks if it.item_type == "stock" else themes)[it.ref].append(u)
    return stocks, themes


def _stocks_by_code(session: Session, codes: list[str]) -> dict[int, Stock]:
    if not codes:
        return {}
    return {st.id: st for st in session.scalars(select(Stock).where(Stock.short_code.in_(codes)))}


def _ok(session: Session, cache: dict[tuple[str, ...], bool], datasets: list[str]) -> bool:
    key = tuple(sorted(datasets))
    if key not in cache:
        cache[key] = not blocked(session, list(key), "public_web")
    return cache[key]


def generate_alerts(session: Session, d: date) -> dict[str, Any]:
    stock_w, theme_w = _watchers(session)
    if not stock_w and not theme_w:
        return {"trade_date": d.isoformat(), "created": 0, "watchers": 0, "skipped_blocked": 0}
    stocks = _stocks_by_code(session, list(stock_w))
    cache: dict[tuple[str, ...], bool] = {}
    rows: list[dict[str, Any]] = []
    skipped = 0

    def emit(users: list[User], kind: str, item_type: str, ref: str, title: str, body: str | None, link: str | None,
             datasets: list[str], key: str) -> None:
        nonlocal skipped
        if not _ok(session, cache, datasets):
            skipped += 1
            return
        for u in users:
            if not personal.settings_of(u)["alerts"].get(kind, True):
                continue
            rows.append({"user_id": u.id, "kind": kind, "item_type": item_type, "ref": ref, "trade_date": d,
                         "title": title, "body": body, "link": link, "datasets": datasets,
                         "dedupe_key": f"{kind}:{item_type}:{ref}:{d.isoformat()}:{key}"[:120]})

    # 1) 큰 가격 변동 — 회원별 기준(기본 ±5%)
    ids = list(stocks)
    if ids:
        for p in session.scalars(select(StockPriceDaily).where(
                StockPriceDaily.stock_id.in_(ids), StockPriceDaily.trade_date == d,
                StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False))):
            st = stocks[p.stock_id]
            if p.change_rate is None:
                continue
            ch = float(p.change_rate)
            users = [u for u in stock_w[st.short_code] if abs(ch) >= personal.settings_of(u)["price_move_pct"]]
            if users:
                word = "올랐습니다" if ch > 0 else "내렸습니다"
                emit(users, "price_move", "stock", st.short_code, f"{st.name} {abs(ch):.2f}% {word}",
                     f"{d.isoformat()} 종가 {float(p.close):,.0f}원, 전일 대비 {ch:+.2f}%." if p.close else None,
                     f"/stocks/{st.short_code}", [DS_PRICES], "")

    # 2) 주도주 사건(주 기간)
    main = leader_svc.validate_params(leader_svc.active_version(session).params)["main_period"]
    run = session.get(LeaderRun, (d, main))
    if run is not None and ids:
        ds = list(run.datasets or [DS_PRICES])
        for ev in session.scalars(select(LeaderEvent).where(LeaderEvent.trade_date == d, LeaderEvent.period == main,
                                                            LeaderEvent.stock_id.in_(ids),
                                                            LeaderEvent.event_type.in_(LEADER_EVENTS))):
            st = stocks[ev.stock_id]
            label = leader_svc.LABELS.get(ev.event_type, ev.event_type)
            rank, ref_rank = (ev.detail or {}).get("rank"), (ev.detail or {}).get("ref_rank")
            body = f"{main}일 주도주 순위 {ref_rank or '—'}위 → {rank or '—'}위." if rank or ref_rank else None
            emit(stock_w[st.short_code], "leader_event", "stock", st.short_code, f"{st.name}: {label}", body,
                 f"/leaders/{st.short_code}", ds, ev.event_type)

    # 3) 숨은 상승주 신규 발견
    scan = session.get(HiddenScan, d)
    if scan is not None and ids:
        ds = list(scan.datasets or [DS_PRICES])
        for h in session.scalars(select(HiddenStockScore).where(HiddenStockScore.trade_date == d,
                                                                HiddenStockScore.stock_id.in_(ids))):
            if not h.new_types:
                continue
            st = stocks[h.stock_id]
            names = [hidden_svc.TYPE_LABELS.get(t, t) for t in h.new_types]
            reasons = [r for t in h.new_types for r in (h.reasons or {}).get(t, [])][:2]
            emit(stock_w[st.short_code], "hidden_new", "stock", st.short_code,
                 f"{st.name}: 숨은 상승주 새로 발견({', '.join(names)})",
                 " / ".join(str(r) for r in reasons) or None, f"/stocks/{st.short_code}", ds, ",".join(h.new_types))

    # 4) 테마 생애주기 변화
    if theme_w:
        themes = {t.id: t for t in session.scalars(select(Theme).where(Theme.slug.in_(list(theme_w))))}
        if themes:
            for lc in session.scalars(select(ThemeLifecycleHistory).where(ThemeLifecycleHistory.trade_date == d,
                                                                          ThemeLifecycleHistory.theme_id.in_(themes))):
                t = themes[lc.theme_id]
                sc = session.get(ThemeScore, (t.id, d))
                ds = list(sc.datasets) if sc and sc.datasets else [DS_PRICES]
                a = ts_svc.LIFECYCLE_LABELS.get(lc.from_state or "", "처음 판정")
                b = ts_svc.LIFECYCLE_LABELS.get(lc.to_state or "", lc.to_state or "—")
                emit(theme_w[t.slug], "theme_lifecycle", "theme", t.slug, f"{t.name} 테마: {a} → {b}",
                     f"테마 온도 {lc.score:.1f}." if lc.score is not None else None, f"/themes/{t.slug}", ds,
                     lc.to_state or "")

    # 5) 사업보고서 공시(접수일 기준)
    by_company = {st.company_id: st for st in stocks.values() if st.company_id}
    if by_company:
        for rep in session.scalars(select(BusinessReport).where(BusinessReport.rcept_date == d,
                                                                BusinessReport.company_id.in_(by_company))):
            st = by_company[rep.company_id]
            emit(stock_w[st.short_code], "business_report", "stock", st.short_code,
                 f"{st.name}: {rep.report_name} 공시", None, f"/stocks/{st.short_code}", [DS_DISCLOSURE],
                 rep.rcept_no)

    created = 0
    for r in rows:
        res = session.execute(insert(UserNotification).values(**r)
                              .on_conflict_do_nothing(index_elements=["user_id", "dedupe_key"])
                              .returning(UserNotification.id))
        created += len(res.all())
    session.commit()
    log.info("alerts %s: %s created, %s blocked kinds", d, created, skipped)
    return {"trade_date": d.isoformat(), "created": created, "candidates": len(rows),
            "watchers": len({u.id for us in (*stock_w.values(), *theme_w.values()) for u in us}),
            "skipped_blocked": skipped}
