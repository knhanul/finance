"""개인화(v0.7 ①): 회원·관심 종목/테마·개인 금융 대시보드.

- 회원은 누니 ID 회원 ID(sub)로만 식별하고, 로그인한 사람이 처음 개인 기능을 쓸 때 만든다.
- 대시보드 값은 공개 화면과 같은 규칙으로 섹션마다 데이터셋 공개 권한(public_web)을 확인한다.
- 관심 목록은 본인만 본다. 다른 회원이나 관리자 화면에는 개수만 집계한다.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.licenses import blocked
from app.db.models import (
    AiStory,
    HiddenScan,
    HiddenStockScore,
    StockPriceDaily,
    Theme,
    ThemeScore,
    ThemeStock,
    User,
    UserNotification,
    WatchlistItem,
)
from app.services import company as company_svc
from app.services import hidden as hidden_svc
from app.services import theme_scores as ts_svc
from app.services.market import DS_PRICES

ITEM_TYPES = ("stock", "theme")
MAX_ITEMS = 50
DEFAULT_SETTINGS: dict[str, Any] = {
    "price_move_pct": 5.0,
    "alerts": {"price_move": True, "leader_event": True, "hidden_new": True, "theme_lifecycle": True,
               "business_report": True},
    "telegram": {"daily": False, "weekly": False, "alerts": False},
}
ALERT_LABELS = {"price_move": "큰 가격 변동", "leader_event": "주도주 진입·이탈", "hidden_new": "숨은 상승주 새로 발견",
                "theme_lifecycle": "테마 생애주기 변화", "business_report": "사업보고서 공시"}


class PersonalError(ValueError):
    pass


def ensure_user(session: Session, sub: str, nickname: str | None = None, email: str | None = None) -> User:
    u = session.scalar(select(User).where(User.nuni_sub == sub))
    now = datetime.now(UTC)
    if u is None:
        u = User(nuni_sub=sub, nickname=nickname, email=email, settings={})
        session.add(u)
        session.flush()
    else:
        if nickname and u.nickname != nickname:
            u.nickname = nickname
        if email and u.email != email:
            u.email = email
        u.last_seen_at = now
    return u


def settings_of(u: User) -> dict[str, Any]:
    s = u.settings or {}
    return {"price_move_pct": float(s.get("price_move_pct", DEFAULT_SETTINGS["price_move_pct"])),
            "alerts": {**DEFAULT_SETTINGS["alerts"], **(s.get("alerts") or {})},
            "telegram": {**DEFAULT_SETTINGS["telegram"], **(s.get("telegram") or {})}}


def update_settings(u: User, patch: dict[str, Any]) -> dict[str, Any]:
    cur = settings_of(u)
    if "price_move_pct" in patch:
        try:
            v = float(patch["price_move_pct"])
        except (TypeError, ValueError):
            raise PersonalError("가격 변동 기준은 숫자여야 합니다") from None
        if not 1 <= v <= 30:
            raise PersonalError("가격 변동 기준은 1~30% 사이")
        cur["price_move_pct"] = round(v, 1)
    for group, keys in (("alerts", DEFAULT_SETTINGS["alerts"]), ("telegram", DEFAULT_SETTINGS["telegram"])):
        for k, v in (patch.get(group) or {}).items():
            if k not in keys or not isinstance(v, bool):
                raise PersonalError(f"알 수 없는 설정: {group}.{k}")
            cur[group][k] = v
    u.settings = cur
    return cur


# ── 관심 목록 ────────────────────────────────────────────────
def _resolve(session: Session, item_type: str, ref: str) -> tuple[str, str]:
    ref = (ref or "").strip()
    if item_type == "stock":
        st = company_svc.find_stock(session, ref.upper()) if ref.isalnum() and len(ref) <= 9 else None
        if st is None:
            raise LookupError(f"종목이 없습니다: {ref}")
        return st.short_code, st.name
    if item_type == "theme":
        t = session.scalar(select(Theme).where(Theme.slug == ref, Theme.status == "active"))
        if t is None:
            raise LookupError(f"테마가 없습니다: {ref}")
        return t.slug, t.name
    raise PersonalError("item_type 은 stock 또는 theme")


def add_item(session: Session, u: User, item_type: str, ref: str, note: str | None = None) -> WatchlistItem:
    ref, _ = _resolve(session, item_type, ref)
    existing = session.scalar(select(WatchlistItem).where(WatchlistItem.user_id == u.id,
                                                          WatchlistItem.item_type == item_type,
                                                          WatchlistItem.ref == ref))
    if existing:
        return existing
    n = session.scalar(select(func.count()).select_from(WatchlistItem)
                       .where(WatchlistItem.user_id == u.id, WatchlistItem.item_type == item_type)) or 0
    if n >= MAX_ITEMS:
        raise PersonalError(f"관심 {'종목' if item_type == 'stock' else '테마'}은 {MAX_ITEMS}개까지입니다")
    it = WatchlistItem(user_id=u.id, item_type=item_type, ref=ref, note=(note or "").strip()[:200] or None)
    session.add(it)
    session.flush()
    return it


def remove_item(session: Session, u: User, item_type: str, ref: str) -> bool:
    it = session.scalar(select(WatchlistItem).where(WatchlistItem.user_id == u.id, WatchlistItem.item_type == item_type,
                                                    WatchlistItem.ref == ref))
    if it is None:
        return False
    session.delete(it)
    return True


def items(session: Session, u: User) -> list[WatchlistItem]:
    return list(session.scalars(select(WatchlistItem).where(WatchlistItem.user_id == u.id)
                                .order_by(WatchlistItem.item_type, WatchlistItem.created_at)))


def is_watching(session: Session, u: User, item_type: str, ref: str) -> bool:
    return session.scalar(select(WatchlistItem.id).where(WatchlistItem.user_id == u.id,
                                                         WatchlistItem.item_type == item_type,
                                                         WatchlistItem.ref == ref)) is not None


# ── 대시보드 ────────────────────────────────────────────────
def _stock_rows(session: Session, codes: list[str]) -> list[dict[str, Any]]:
    if not codes:
        return []
    stocks = {}
    for c in codes:
        st = company_svc.find_stock(session, c)
        if st is not None:
            stocks[c] = st
    ids = [st.id for st in stocks.values()]
    # 최신 종가(공공데이터 원 자료) — 종목마다 마지막 행
    last_d = dict(session.execute(select(StockPriceDaily.stock_id, func.max(StockPriceDaily.trade_date))
                                  .where(StockPriceDaily.stock_id.in_(ids),
                                         StockPriceDaily.provider_code == "public_data",
                                         StockPriceDaily.adjusted.is_(False))
                                  .group_by(StockPriceDaily.stock_id)).all()) if ids else {}
    prices = {}
    for sid, d in last_d.items():
        p = session.get(StockPriceDaily, (sid, d, "public_data", False))
        if p is not None:
            prices[sid] = p
    leader = {sid: company_svc.leader_section(session, sid) for sid in ids}
    hd = hidden_svc.latest_scan_date(session)
    hidden_rows = {r.stock_id: r for r in session.scalars(select(HiddenStockScore).where(
        HiddenStockScore.trade_date == hd, HiddenStockScore.stock_id.in_(ids)))} if hd and ids else {}
    themes: dict[int, list[dict[str, str]]] = {}
    for sid, slug, name in session.execute(select(ThemeStock.stock_id, Theme.slug, Theme.name)
                                           .join(Theme, Theme.id == ThemeStock.theme_id)
                                           .where(ThemeStock.stock_id.in_(ids), ThemeStock.status == "active",
                                                  Theme.status == "active")) if ids else []:
        themes.setdefault(sid, []).append({"slug": slug, "name": name})
    scan = session.get(HiddenScan, hd) if hd else None
    hidden_ds = list(scan.datasets or []) if scan else []
    price_blocked = blocked(session, [DS_PRICES], "public_web")
    hidden_blocked = blocked(session, hidden_ds or [DS_PRICES], "public_web") if hidden_rows else []
    out = []
    for c in codes:
        st = stocks.get(c)
        if st is None:
            out.append({"code": c, "name": None, "missing": True})
            continue
        p = prices.get(st.id)
        row: dict[str, Any] = {"code": st.short_code, "name": st.name, "market": st.market, "status": st.status,
                               "themes": themes.get(st.id, []), "hidden_sections": {}}
        if p is not None and not price_blocked:
            row["price"] = {"trade_date": p.trade_date.isoformat(), "close": float(p.close) if p.close else None,
                            "change_rate": float(p.change_rate) if p.change_rate is not None else None}
        elif p is not None:
            row["hidden_sections"]["price"] = price_blocked
        ld = leader.get(st.id)
        if ld:
            b = blocked(session, ld["datasets"], "public_web")
            if b:
                row["hidden_sections"]["leader"] = b
            else:
                row["leader"] = {"rank": ld["rank_all"], "ranked": ld["ranked"], "score": ld["score"],
                                 "period": ld["period"], "trade_date": ld["trade_date"], "labels": ld["label_names"]}
        hr = hidden_rows.get(st.id)
        if hr is not None and hr.types:
            if hidden_blocked:
                row["hidden_sections"]["hidden"] = hidden_blocked
            else:
                row["hidden"] = {"types": [hidden_svc.TYPE_LABELS.get(t, t) for t in hr.types],
                                 "new": [hidden_svc.TYPE_LABELS.get(t, t) for t in hr.new_types],
                                 "trade_date": hd.isoformat() if hd else None}
        out.append(row)
    return out


def _theme_rows(session: Session, slugs: list[str]) -> list[dict[str, Any]]:
    if not slugs:
        return []
    d = ts_svc.latest_score_date(session)
    out = []
    for slug in slugs:
        t = session.scalar(select(Theme).where(Theme.slug == slug))
        if t is None:
            out.append({"slug": slug, "name": None, "missing": True})
            continue
        s = session.get(ThemeScore, (t.id, d)) if d else None
        members = session.scalar(select(func.count()).select_from(ThemeStock)
                                 .where(ThemeStock.theme_id == t.id, ThemeStock.status == "active")) or 0
        row: dict[str, Any] = {"slug": t.slug, "name": t.name, "status": t.status, "members": members,
                               "hidden_sections": {}}
        if s is not None:
            b = blocked(session, list(s.datasets or [DS_PRICES]), "public_web")
            if b:
                row["hidden_sections"]["score"] = b
            else:
                row["score"] = {"trade_date": d.isoformat() if d else None, "score": s.score, "rank": s.rank,
                                "lifecycle": s.lifecycle_state,
                                "lifecycle_label": ts_svc.LIFECYCLE_LABELS.get(s.lifecycle_state or ""),
                                "return_pct": (s.metrics or {}).get("rel_return_pct")}
        out.append(row)
    return out


def _related_stories(session: Session, codes: set[str], limit: int = 6) -> list[dict[str, Any]]:
    if not codes:
        return []
    rows = session.scalars(select(AiStory).where(AiStory.status == "published")
                           .order_by(AiStory.published_at.desc().nulls_last()).limit(200))
    out = []
    for s in rows:
        rel = {(x or {}).get("code") for x in (s.body or {}).get("related_stocks") or []}
        hit = sorted(rel & codes)
        if hit:
            out.append({"id": s.id, "title": s.title, "story_type": s.story_type, "summary": s.summary,
                        "published_at": s.published_at.isoformat() if s.published_at else None, "codes": hit})
            if len(out) >= limit:
                break
    return out


def notification_dict(session: Session, n: UserNotification) -> dict[str, Any]:
    b = blocked(session, list(n.datasets or []), "public_web") if n.datasets else []
    return {"id": n.id, "kind": n.kind, "kind_label": ALERT_LABELS.get(n.kind, n.kind), "item_type": n.item_type,
            "ref": n.ref, "trade_date": n.trade_date.isoformat(), "title": n.title,
            "body": None if b else n.body, "body_hidden": bool(b), "link": n.link,
            "read": n.read_at is not None, "created_at": n.created_at.isoformat() if n.created_at else None}


def unread_count(session: Session, u: User) -> int:
    return session.scalar(select(func.count()).select_from(UserNotification)
                          .where(UserNotification.user_id == u.id, UserNotification.read_at.is_(None))) or 0


def dashboard(session: Session, u: User) -> dict[str, Any]:
    its = items(session, u)
    codes = [i.ref for i in its if i.item_type == "stock"]
    slugs = [i.ref for i in its if i.item_type == "theme"]
    notes = {(i.item_type, i.ref): i.note for i in its}
    stocks = _stock_rows(session, codes)
    for r in stocks:
        r["note"] = notes.get(("stock", r["code"]))
    themes = _theme_rows(session, slugs)
    for r in themes:
        r["note"] = notes.get(("theme", r["slug"]))
    notifs = session.scalars(select(UserNotification).where(UserNotification.user_id == u.id)
                             .order_by(UserNotification.created_at.desc(), UserNotification.id.desc()).limit(20))
    return {"user": {"nickname": u.nickname, "telegram_linked": u.telegram_chat_id is not None},
            "stocks": stocks, "themes": themes,
            "notifications": [notification_dict(session, n) for n in notifs],
            "unread": unread_count(session, u),
            "stories": _related_stories(session, set(codes)),
            "settings": settings_of(u), "limits": {"max_items": MAX_ITEMS}}


def stats(session: Session) -> dict[str, Any]:
    """관리자용 집계(개인 식별 정보 없음)."""
    by_type = dict(session.execute(select(WatchlistItem.item_type, func.count())
                                   .group_by(WatchlistItem.item_type)).all())
    top = session.execute(select(WatchlistItem.item_type, WatchlistItem.ref, func.count().label("n"))
                          .group_by(WatchlistItem.item_type, WatchlistItem.ref)
                          .order_by(func.count().desc()).limit(10)).all()
    return {"users": session.scalar(select(func.count()).select_from(User)) or 0,
            "telegram_linked": session.scalar(select(func.count()).select_from(User)
                                              .where(User.telegram_chat_id.is_not(None))) or 0,
            "watch_items": by_type,
            "top_watched": [{"item_type": t, "ref": r, "users": n} for t, r, n in top if n >= 3],
            "note": "3명 이상이 관심 등록한 항목만 표시합니다(개인 식별 방지)."}

