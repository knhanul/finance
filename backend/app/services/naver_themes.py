"""네이버 증권 테마 동기화(themes.naver_sync).

- 테마 목록 → 테마별 종목을 받아 직전 상태와 비교해 **바뀐 것만** 반영한다(diff).
- 테마는 slug ``naver-<네이버 테마 번호>``, origin='naver', 대분류(level 1, 상위 없음)로 저장한다. 이름이 바뀌면 갱신.
- 종목 연결은 theme_stocks(origin='naver', relation_type='direct', 편입 사유는 rationale)로 바로 active.
  네이버 분류는 사람이 정리한 것이라 승인 단계를 두지 않는다. 해제는 삭제하지 않고 status='removed'.
- 모든 추가·해제·이름 변경은 theme_membership_history(actor='naver_sync')에 남긴다.
- 기존 rule·admin·ai 출처 테마와 연결은 건드리지 않는다(네이버 테마에 관리자가 직접 넣은 연결도 그대로 둔다).
- 안전장치: 받은 테마 수나 연결 수가 직전보다 NAVER_THEME_MAX_DROP_RATIO(기본 30%) 이상 줄거나,
  직전 테마 중 그 비율 이상의 번호가 이번 목록에 없으면(번호 체계 변경 의심) 아무것도 반영하지 않고
  실패 처리하며, 운영 상태에 '주의'로 남긴다.
- 출처는 provider 가 정한다(새 JSON 우선, 실패하면 기존 페이지). 결과와 운영 상태에 쓴 출처(source)를 남긴다.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_kst, now_utc, today_kst
from app.db.models import Stock, Theme, ThemeMembershipHistory, ThemeStock
from app.providers.base import ProviderError, RawPayload
from app.providers.naver import NaverMember, NaverTheme
from app.services import ops_status

log = logging.getLogger(__name__)

ORIGIN = "naver"
DS_NAVER_THEMES = "naver/theme_list"  # data_licenses 항목(provider_code/dataset)
ACTOR = "naver_sync"
SLUG_PREFIX = "naver-"
RELATION_TYPE = "direct"  # 레이더·전망의 테마 집계가 direct·indirect 만 쓰므로 direct 로 둔다
SYNC_NAME = "naver_themes"
DESCRIPTION = "네이버 증권 테마 분류. themes.naver_sync 가 매일 맞춘다(직접 수정해도 다음 동기화 때 바뀔 수 있음)."


class SyncGuardError(LookupError):
    """급감 안전장치에 걸려 반영하지 않음(재시도하지 않는다)."""


@dataclass
class ThemeSnapshot:
    theme: NaverTheme
    members: list[NaverMember]


def slug_for(no: int) -> str:
    return f"{SLUG_PREFIX}{no}"


def fetch_snapshot(provider: Any, *, limit: int | None = None) -> list[ThemeSnapshot]:
    """네이버에서 전체 테마와 테마별 종목을 받는다(요청 사이 대기는 Provider 가 지킨다)."""
    themes = provider.all_themes()
    if limit is not None:
        themes = themes[:limit]
    return [ThemeSnapshot(t, provider.theme_members(t.no)) for t in themes]


def _link_after(ln: ThemeStock) -> dict[str, Any]:
    return {"relation_type": ln.relation_type, "rationale": ln.rationale, "status": ln.status, "origin": ln.origin}


def _hist(session: Session, theme_id: int, stock_id: int | None, action: str, before: dict | None,
          after: dict | None, reason: str) -> None:
    session.add(ThemeMembershipHistory(theme_id=theme_id, stock_id=stock_id, action=action, before=before,
                                       after=after, reason=reason, actor=ACTOR))


def _stock_ids(session: Session, codes: set[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    if not codes:
        return out
    rows = session.execute(select(Stock.short_code, Stock.id).where(Stock.short_code.in_(codes))
                           .order_by(Stock.status != "listed", Stock.id.desc()))
    for code, sid in rows:
        out.setdefault(code, sid)
    return out


def _check_drop(label: str, prev: int, new: int, ratio: float) -> str | None:
    if prev and new < prev * (1 - ratio):
        drop = (1 - new / prev) * 100
        return f"{label} 급감: 직전 {prev:,} → 이번 {new:,} ({drop:.0f}% 감소, 기준 {ratio * 100:.0f}%)"
    return None


def apply_snapshot(session: Session, snapshot: list[ThemeSnapshot], *, max_drop_ratio: float = 0.3,
                   dry_run: bool = False, partial: bool = False) -> dict[str, Any]:
    """받은 스냅샷을 직전 상태와 비교해 반영한다. 급감이면 SyncGuardError(아무것도 쓰지 않음).

    partial=True 는 일부 테마만 받은 미리보기(dry_run + limit)다. 수 비교 안전장치를 건너뛰고,
    받지 않은 테마는 '빠짐'으로 세지 않는다.
    """
    if partial and not dry_run:
        raise ValueError("partial 은 dry_run 에서만 쓸 수 있습니다")
    snapshot = [s for s in snapshot if s.theme.name]
    codes = {m.code for s in snapshot for m in s.members}
    stock_ids = _stock_ids(session, codes)
    unknown = sorted(codes - set(stock_ids))

    # 이번에 받은 (테마 번호, 종목) 쌍 → 편입 사유
    new_pairs: dict[tuple[int, int], str | None] = {}
    for s in snapshot:
        for m in s.members:
            sid = stock_ids.get(m.code)
            if sid is not None:
                new_pairs.setdefault((s.theme.no, sid), m.reason)

    prev_themes: dict[int, Theme] = {}
    for t in session.scalars(select(Theme).where(Theme.origin == ORIGIN, Theme.slug.like(SLUG_PREFIX + "%"))):
        try:
            prev_themes[int(t.slug[len(SLUG_PREFIX):])] = t
        except ValueError:
            continue
    prev_theme_count = sum(1 for t in prev_themes.values() if t.status == "active")
    naver_theme_ids = {t.id for t in prev_themes.values()}
    links: dict[tuple[int, int], ThemeStock] = {}
    if naver_theme_ids:
        for ln in session.scalars(select(ThemeStock).where(ThemeStock.theme_id.in_(naver_theme_ids))):
            links[(ln.theme_id, ln.stock_id)] = ln
    prev_link_count = sum(1 for ln in links.values() if ln.origin == ORIGIN and ln.status == "active")

    # 테마 번호 체계가 바뀌면(새 사이트 이전 등) 수와 연결 수는 그대로인데 번호만 대거 바뀐다.
    # 직전 활성 테마 중 이번에 안 보인 번호가 기준 비율 이상이면 반영하지 않는다(대량 해제·재등록 방지).
    seen_now = {s.theme.no for s in snapshot}
    vanished = sum(1 for no, t in prev_themes.items() if t.status == "active" and no not in seen_now)
    renumber = None
    if not partial and prev_theme_count and vanished >= prev_theme_count * max_drop_ratio:
        renumber = (f"테마 번호 대거 변경 의심: 직전 테마 {prev_theme_count:,}개 중 "
                    f"{vanished:,}개 번호가 이번 목록에 없음 (기준 {max_drop_ratio * 100:.0f}%)")
    reasons = [r for r in (
        "받은 테마가 없습니다(페이지 구조 변경 또는 차단 가능성)" if not snapshot else None,
        "테마별 종목을 하나도 읽지 못했습니다(페이지 구조 변경 가능성)" if snapshot and not new_pairs else None,
        None if partial else _check_drop("테마 수", prev_theme_count, len(snapshot), max_drop_ratio),
        None if partial else _check_drop("종목 연결 수", prev_link_count, len(new_pairs), max_drop_ratio),
        renumber,
    ) if r]
    counts = {"themes_received": len(snapshot), "links_received": len(new_pairs),
              "prev_themes": prev_theme_count, "prev_links": prev_link_count,
              "prev_themes_missing": vanished,
              "unknown_codes": len(unknown), "unknown_sample": unknown[:20]}
    if reasons:
        raise SyncGuardError("; ".join(reasons) + " — 반영하지 않았습니다. " + json.dumps(counts, ensure_ascii=False))

    # 다른 출처 테마와 이름이 겹치면 "(네이버)" 를 붙여 구분한다(관리자 테마 이름 중복 검사와 충돌 방지)
    other_names = {n.lower() for n in session.scalars(
        select(Theme.name).where(Theme.origin != ORIGIN, Theme.status != "merged"))}

    def display_name(raw: str) -> str:
        return f"{raw} (네이버)"[:100] if raw.lower() in other_names else raw[:100]

    stats = {"themes_added": 0, "themes_renamed": 0, "themes_reactivated": 0, "themes_retired": 0,
             "themes_skipped_merged": 0, "links_added": 0, "links_removed": 0, "links_updated": 0,
             "links_kept_other_origin": 0}
    now = now_utc()
    seen_nos = {s.theme.no for s in snapshot}
    theme_by_no: dict[int, Theme | None] = {}
    merged_nos: set[int] = set()

    for s in snapshot:
        no, name = s.theme.no, display_name(s.theme.name)
        t = prev_themes.get(no)
        if t is None:
            stats["themes_added"] += 1
            if not dry_run:
                t = Theme(slug=slug_for(no), name=name, level=1, status="active", origin=ORIGIN,
                          description=DESCRIPTION, keywords=[], aliases=[s.theme.name] if name != s.theme.name else [],
                          created_by=ACTOR)
                session.add(t)
                session.flush()
            theme_by_no[no] = t
            continue
        if t.status == "merged":  # 관리자가 다른 테마로 병합한 네이버 테마는 그대로 둔다
            stats["themes_skipped_merged"] += 1
            merged_nos.add(no)
            continue
        theme_by_no[no] = t
        if t.name != name:
            stats["themes_renamed"] += 1
            if not dry_run:
                _hist(session, t.id, None, "updated", {"name": t.name}, {"name": name}, "네이버 테마 이름 변경")
                t.name = name
        if t.status != "active":
            stats["themes_reactivated"] += 1
            if not dry_run:
                _hist(session, t.id, None, "updated", {"status": t.status}, {"status": "active"},
                      "네이버 테마 목록에 다시 나타남")
                t.status = "active"

    retired_ids: set[int] = set()
    for no, t in prev_themes.items():
        if no not in seen_nos and t.status == "active" and not partial:
            stats["themes_retired"] += 1
            retired_ids.add(t.id)
            if not dry_run:
                _hist(session, t.id, None, "updated", {"status": "active"}, {"status": "historical"},
                      "네이버 테마 목록에서 빠짐")
                t.status = "historical"

    # 연결 추가·갱신
    wanted: set[tuple[int, int]] = set()
    for (no, sid), reason in new_pairs.items():
        if no in merged_nos:
            continue  # 병합된 테마
        t = theme_by_no.get(no)
        if t is None or t.id is None:  # dry_run 의 새 테마
            stats["links_added"] += 1
            continue
        key = (t.id, sid)
        wanted.add(key)
        ln = links.get(key)
        if ln is None:
            stats["links_added"] += 1
            if not dry_run:
                ln = ThemeStock(theme_id=t.id, stock_id=sid, relation_type=RELATION_TYPE, rationale=reason,
                                status="active", origin=ORIGIN, first_linked_at=now, last_verified_at=now,
                                valid_until=None)
                session.add(ln)
                _hist(session, t.id, sid, "added", None, _link_after(ln), "네이버 테마 편입")
            continue
        if ln.origin != ORIGIN:
            stats["links_kept_other_origin"] += 1  # 관리자 등이 직접 넣은 연결은 건드리지 않는다
            continue
        if ln.status != "active":
            stats["links_added"] += 1
            if not dry_run:
                before = _link_after(ln)
                ln.status, ln.relation_type, ln.rationale = "active", RELATION_TYPE, reason
                ln.first_linked_at = ln.last_verified_at = now
                ln.valid_until = None
                _hist(session, t.id, sid, "added", before, _link_after(ln), "네이버 테마 재편입")
        elif (ln.rationale or None) != (reason or None):
            stats["links_updated"] += 1
            if not dry_run:
                before = _link_after(ln)
                ln.rationale, ln.last_verified_at = reason, now
                _hist(session, t.id, sid, "updated", before, _link_after(ln), "네이버 편입 사유 변경")
        elif not dry_run:
            ln.last_verified_at = now  # 그대로 편입 중(이력은 남기지 않음)

    received_ids = {t.id for t in theme_by_no.values() if t is not None and t.id is not None}
    # 연결 해제(삭제하지 않고 removed)
    for key, ln in links.items():
        if ln.origin != ORIGIN or ln.status != "active" or key in wanted:
            continue
        if partial and ln.theme_id not in received_ids:
            continue  # 이번에 받지 않은 테마의 연결
        stats["links_removed"] += 1
        if not dry_run:
            before = _link_after(ln)
            ln.status = "removed"
            reason = "네이버 테마가 목록에서 빠짐" if ln.theme_id in retired_ids else "네이버 테마에서 빠짐"
            _hist(session, ln.theme_id, ln.stock_id, "removed", before, _link_after(ln), reason)

    if dry_run:
        session.rollback()
    else:
        session.commit()
    log.info("naver theme sync%s: %s %s", " (dry run)" if dry_run else "", counts, stats)
    return {**counts, **stats, "dry_run": dry_run}


def _archive(provider: Any, snapshot: list[ThemeSnapshot]) -> int | None:
    body = [{"no": s.theme.no, "name": s.theme.name,
             "members": [{"code": m.code, "name": m.name, "reason": m.reason} for m in s.members]}
            for s in snapshot]
    try:
        return provider.save_raw(RawPayload("theme_snapshot", json.dumps(body, ensure_ascii=False).encode(),
                                            "application/json", as_of=today_kst(),
                                            request_meta={"themes": len(body)}))
    except Exception as e:  # noqa: BLE001 — 보관 실패가 동기화를 막지 않도록
        log.warning("네이버 테마 스냅샷 보관 실패: %s", type(e).__name__)
        return None


def sync(session: Session, provider: Any, *, max_drop_ratio: float = 0.3, dry_run: bool = False,
         limit: int | None = None, now: datetime | None = None) -> dict[str, Any]:
    if limit is not None and not dry_run:
        raise ValueError("limit 은 dry_run 과 함께만 쓸 수 있습니다(일부만 받아 반영하면 나머지가 해제됨)")
    now = now or now_kst()
    try:
        snapshot = fetch_snapshot(provider, limit=limit)
    except ProviderError as e:
        ops_status.sync_state(session, SYNC_NAME, "error", reason="네이버 페이지 수집 실패", error=e, now=now)
        raise
    source = getattr(provider, "last_source", None)
    fallback = dict(getattr(provider, "source_errors", None) or {})
    try:
        result = apply_snapshot(session, snapshot, max_drop_ratio=max_drop_ratio, dry_run=dry_run,
                                partial=limit is not None)
    except SyncGuardError as e:
        session.rollback()
        ops_status.sync_state(session, SYNC_NAME, "warning", reason=f"[{source}] {e}"[:300], now=now)
        raise
    result["source"] = source
    if fallback:  # 앞 출처가 실패해 다음 출처로 받은 경우(원인 확인용)
        result["source_errors"] = {k: v[:300] for k, v in fallback.items()}
    if not dry_run:
        result["storage_object_id"] = _archive(provider, snapshot)
        detail = {k: result[k] for k in ("source", "themes_received", "links_received", "themes_added",
                                         "themes_retired", "links_added", "links_removed", "unknown_codes")}
        if fallback:
            detail["source_errors"] = result["source_errors"]
        ops_status.sync_state(session, SYNC_NAME, "ok", detail=detail, now=now)
    return result


def naver_counts(session: Session) -> dict[str, int]:
    themes = session.scalar(select(func.count()).select_from(Theme).where(
        Theme.origin == ORIGIN, Theme.status == "active")) or 0
    links = session.scalar(select(func.count()).select_from(ThemeStock).where(
        ThemeStock.origin == ORIGIN, ThemeStock.status == "active")) or 0
    return {"themes": themes, "links": links}
