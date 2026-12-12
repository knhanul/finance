"""v0.4 ② 테마 DB와 종목–테마 연결.

- 테마는 대(1)·중(2)·세부(3) 계층이며, 병합·과거 테마도 지우지 않고 상태로 남긴다(이력 보존).
- 연결에는 관계 유형·관련성 점수·근거·최초 연결일·마지막 검증일·유효 기간을 둔다.
- 관련성 점수는 근거 없이 임의로 채우지 않는다(비우면 '미평가'). 자동 분류는 v0.4 ③에서.
- 사업보고서 근거는 저장된 원문(business_report_sections)에 실제로 있는 문장만 허용한다.
- 모든 구성 변경은 theme_membership_history 에 남긴다.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc, today_kst
from app.services.business_reports import SECTION_LABELS
from app.db.models import (
    BusinessReport,
    BusinessReportSection,
    Stock,
    Theme,
    ThemeEvidence,
    ThemeMembershipHistory,
    ThemeRelationship,
    ThemeStock,
)

LEVELS = {1: "대분류", 2: "중분류", 3: "세부"}
STATUSES = {"active": "운영", "candidate": "후보(검토 전)", "historical": "과거 테마", "merged": "병합됨"}
RELATION_TYPES = {"direct": "직접 사업 관련", "indirect": "간접 사업 관련", "new_business": "신규 사업 추진",
                  "market_expectation": "시장 기대", "unverified": "관련성 미확인"}
THEME_RELATIONS = {"similar": "유사 테마", "related": "연관 테마"}
EVIDENCE_TYPES = {"business_report": "사업보고서", "disclosure": "공시", "news": "뉴스", "admin_note": "관리자 메모"}
DEFAULT_VALID_DAYS = 365
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,79}$")


class ThemeError(ValueError):
    pass


# ── 초기 분류 체계 ────────────────────────────────────────────
# 분류 틀(이름·키워드)만 만들고 종목은 연결하지 않는다. 키워드는 v0.4 ③ 자동 분류의 입력이며 관리자가 고친다.
SEED_THEMES: list[tuple[str, str, list[str], list[tuple[str, str, list[str], list[tuple[str, str, list[str]]]]]]] = [
    ("semiconductor", "반도체", ["반도체"], [
        ("memory", "메모리 반도체", ["DRAM", "낸드", "NAND", "메모리"], [("hbm", "HBM", ["HBM", "고대역폭"])]),
        ("semi-equipment", "반도체 장비", ["반도체 장비", "식각", "증착", "노광"], []),
        ("semi-materials", "반도체 소재·부품", ["웨이퍼", "포토레지스트", "특수가스", "프로브카드"], []),
        ("foundry", "시스템반도체·파운드리", ["파운드리", "시스템반도체", "팹리스", "후공정", "패키징"], []),
    ]),
    ("battery", "이차전지", ["이차전지", "2차전지", "배터리"], [
        ("cathode", "양극재", ["양극재", "전구체"], []),
        ("anode", "음극재", ["음극재", "흑연", "실리콘 음극"], []),
        ("electrolyte-separator", "전해질·분리막", ["전해액", "전해질", "분리막"], []),
        ("battery-cell", "배터리 셀", ["배터리 셀", "전지 셀", "ESS"], []),
        ("battery-raw", "리튬 등 원료", ["리튬", "니켈", "코발트"], []),
    ]),
    ("auto", "자동차", ["자동차"], [
        ("automaker", "완성차", ["완성차"], []),
        ("auto-parts", "자동차 부품", ["자동차 부품", "차량용"], []),
        ("ev", "전기차", ["전기차", "EV", "충전기"], []),
        ("autonomous", "자율주행", ["자율주행", "라이다", "ADAS"], []),
    ]),
    ("ai-software", "인공지능·소프트웨어", ["소프트웨어"], [
        ("ai", "인공지능", ["인공지능", "AI", "머신러닝", "생성형"], []),
        ("cloud-datacenter", "클라우드·데이터센터", ["클라우드", "데이터센터", "IDC"], []),
        ("cybersecurity", "정보보안", ["보안", "인증"], []),
        ("game", "게임", ["게임"], []),
    ]),
    ("bio", "바이오·헬스케어", ["바이오", "헬스케어"], [
        ("drug-dev", "신약 개발", ["신약", "임상", "파이프라인"], []),
        ("cdmo", "바이오시밀러·위탁생산", ["바이오시밀러", "CDMO", "CMO", "위탁생산"], []),
        ("medical-device", "의료기기", ["의료기기", "진단"], []),
        ("aesthetic", "미용 의료", ["보툴리눔", "필러", "미용 의료기기"], []),
    ]),
    ("energy", "에너지", ["에너지"], [
        ("nuclear", "원자력", ["원자력", "원전", "SMR"], []),
        ("solar", "태양광", ["태양광", "폴리실리콘"], []),
        ("wind", "풍력", ["풍력"], []),
        ("hydrogen", "수소", ["수소", "연료전지"], []),
        ("power-equipment", "전력기기", ["변압기", "전력기기", "송배전", "전선"], []),
    ]),
    ("heavy-industry", "조선·방산·우주", [], [
        ("shipbuilding", "조선", ["조선", "선박", "LNG선"], []),
        ("defense", "방위산업", ["방산", "방위산업", "무기체계"], []),
        ("aerospace", "우주항공", ["우주", "위성", "항공기 부품"], []),
    ]),
    ("robot", "로봇", ["로봇"], [
        ("industrial-robot", "산업용 로봇", ["산업용 로봇", "협동로봇", "자동화 설비"], []),
        ("humanoid", "휴머노이드", ["휴머노이드", "감속기"], []),
    ]),
    ("display-components", "디스플레이·전자부품", [], [
        ("display", "디스플레이", ["디스플레이", "OLED", "LCD"], []),
        ("electronic-components", "전자부품", ["MLCC", "카메라 모듈", "기판", "PCB"], []),
    ]),
    ("consumer", "소비재·엔터", [], [
        ("cosmetics", "화장품", ["화장품", "ODM"], []),
        ("food", "음식료", ["식품", "음료", "라면"], []),
        ("entertainment", "엔터테인먼트", ["음반", "아티스트", "콘텐츠 제작"], []),
    ]),
    ("finance", "금융", [], [
        ("bank", "은행", ["은행", "금융지주"], []),
        ("securities", "증권", ["증권", "투자매매"], []),
        ("insurance", "보험", ["보험"], []),
    ]),
    ("construction", "건설·인프라", ["건설"], [
        ("builder", "건설", ["건설", "주택", "플랜트"], []),
        ("construction-materials", "건자재", ["시멘트", "건자재", "철근"], []),
    ]),
]


def seed_themes(session: Session) -> int:
    """초기 분류 틀(종목 연결 없음). 이미 있는 slug 는 건드리지 않는다(관리자 수정 보존)."""
    have = set(session.scalars(select(Theme.slug)))
    added = 0

    def add(slug: str, name: str, level: int, parent: Theme | None, kw: list[str]) -> Theme:
        nonlocal added
        if slug in have:
            return session.scalar(select(Theme).where(Theme.slug == slug))  # type: ignore[return-value]
        t = Theme(slug=slug, name=name, level=level, parent_id=parent.id if parent else None, keywords=kw,
                  status="active", origin="seed", created_by="seed")
        session.add(t)
        session.flush()
        added += 1
        return t

    for slug, name, kw, subs in SEED_THEMES:
        major = add(slug, name, 1, None, kw)
        for s2, n2, k2, details in subs:
            mid = add(s2, n2, 2, major, k2)
            for s3, n3, k3 in details:
                add(s3, n3, 3, mid, k3)
    return added


# ── 테마 관리 ─────────────────────────────────────────────────
def _clean_list(v: list[str] | None) -> list[str]:
    out: list[str] = []
    for x in v or []:
        x = str(x).strip()
        if x and x not in out:
            out.append(x[:60])
    return out[:50]


def _check_parent(session: Session, level: int, parent_id: int | None, self_id: int | None = None) -> None:
    if level not in LEVELS:
        raise ThemeError("level 은 1(대분류)·2(중분류)·3(세부)")
    if level == 1:
        if parent_id is not None:
            raise ThemeError("대분류는 상위 테마를 둘 수 없습니다")
        return
    if parent_id is None:
        raise ThemeError("중분류·세부 테마는 상위 테마가 필요합니다")
    parent = session.get(Theme, parent_id)
    if parent is None:
        raise LookupError("상위 테마가 없습니다")
    if parent.status == "merged":
        raise ThemeError("병합된 테마는 상위 테마가 될 수 없습니다")
    if parent.level >= level:
        raise ThemeError("상위 테마는 더 높은 단계여야 합니다")
    p: Theme | None = parent
    while p is not None:  # 순환 방지
        if self_id is not None and p.id == self_id:
            raise ThemeError("자기 자신의 하위 테마를 상위로 지정할 수 없습니다")
        p = session.get(Theme, p.parent_id) if p.parent_id else None


def _check_name(session: Session, name: str, self_id: int | None = None) -> str:
    name = (name or "").strip()
    if not 1 <= len(name) <= 100:
        raise ThemeError("테마 이름은 1~100자")
    q = select(Theme.id).where(func.lower(Theme.name) == name.lower(), Theme.status != "merged")
    if self_id is not None:
        q = q.where(Theme.id != self_id)
    if session.scalar(q) is not None:
        raise ThemeError(f"같은 이름의 테마가 이미 있습니다: {name}")
    return name


def create_theme(session: Session, *, name: str, level: int, parent_id: int | None = None,
                 description: str | None = None, keywords: list[str] | None = None,
                 aliases: list[str] | None = None, status: str = "active", slug: str | None = None,
                 origin: str = "admin", by: str | None = None) -> Theme:
    name = _check_name(session, name)
    _check_parent(session, level, parent_id)
    if status not in STATUSES or status == "merged":
        raise ThemeError("status 는 active·candidate·historical")
    if slug is not None:
        slug = slug.strip().lower()
        if not _SLUG.match(slug):
            raise ThemeError("slug 는 영문 소문자·숫자·하이픈 2~80자")
        if session.scalar(select(Theme.id).where(Theme.slug == slug)) is not None:
            raise ThemeError(f"slug 중복: {slug}")
    t = Theme(slug=slug or f"tmp-{now_utc().timestamp()}", name=name, level=level, parent_id=parent_id,
              description=(description or "").strip() or None, keywords=_clean_list(keywords),
              aliases=_clean_list(aliases), status=status, origin=origin, created_by=by)
    session.add(t)
    session.flush()
    if slug is None:
        t.slug = f"theme-{t.id}"
    return t


def update_theme(session: Session, theme: Theme, data: dict[str, Any], *, by: str | None = None) -> Theme:
    if theme.status == "merged":
        raise ThemeError("병합된 테마는 수정할 수 없습니다")
    if "name" in data:
        theme.name = _check_name(session, data["name"], theme.id)
    level = int(data.get("level", theme.level))
    parent_id = data["parent_id"] if "parent_id" in data else theme.parent_id
    if level != theme.level or parent_id != theme.parent_id:
        _check_parent(session, level, parent_id, theme.id)
        kids = session.scalars(select(Theme).where(Theme.parent_id == theme.id, Theme.status != "merged")).all()
        if any(k.level <= level for k in kids):
            raise ThemeError("하위 테마보다 낮은 단계로 바꿀 수 없습니다")
        theme.level, theme.parent_id = level, parent_id
    if "status" in data:
        if data["status"] not in STATUSES or data["status"] == "merged":
            raise ThemeError("status 는 active·candidate·historical (병합은 병합 기능으로)")
        theme.status = data["status"]
    if "description" in data:
        theme.description = (data["description"] or "").strip() or None
    for k in ("keywords", "aliases"):
        if k in data:
            setattr(theme, k, _clean_list(data[k]))
    session.flush()
    return theme


def _link_dict(ln: ThemeStock) -> dict[str, Any]:
    return {"relation_type": ln.relation_type, "relevance_score": ln.relevance_score, "rationale": ln.rationale,
            "status": ln.status, "valid_until": ln.valid_until.isoformat() if ln.valid_until else None}


def _history(session: Session, theme_id: int, stock_id: int | None, action: str, before: dict | None,
             after: dict | None, reason: str | None, by: str | None) -> None:
    session.add(ThemeMembershipHistory(theme_id=theme_id, stock_id=stock_id, action=action, before=before,
                                       after=after, reason=(reason or "").strip() or None, actor=by))


def link_stock(session: Session, theme: Theme, stock: Stock, *, relation_type: str,
               relevance_score: int | None = None, rationale: str | None = None, valid_until: date | None = None,
               origin: str = "admin", reason: str | None = None, by: str | None = None) -> ThemeStock:
    if theme.status == "merged":
        raise ThemeError("병합된 테마에는 연결할 수 없습니다")
    if relation_type not in RELATION_TYPES:
        raise ThemeError(f"relation_type 은 {', '.join(RELATION_TYPES)}")
    if relevance_score is not None and not 0 <= int(relevance_score) <= 100:
        raise ThemeError("관련성 점수는 0~100")
    today = today_kst()
    if valid_until is not None and valid_until < today:
        raise ThemeError("유효 기간은 오늘 이후여야 합니다")
    ln = session.get(ThemeStock, (theme.id, stock.id))
    before = _link_dict(ln) if ln else None
    if ln is None:
        ln = ThemeStock(theme_id=theme.id, stock_id=stock.id)
        session.add(ln)
        action = "added"
    else:
        action = "added" if ln.status == "removed" else "updated"
        if action == "added":
            ln.first_linked_at = now_utc()
    ln.relation_type = relation_type
    ln.relevance_score = None if relevance_score is None else int(relevance_score)
    ln.rationale = (rationale or "").strip() or None
    ln.status = "active"
    ln.origin = origin
    ln.last_verified_at = now_utc()
    ln.valid_until = valid_until or today + timedelta(days=DEFAULT_VALID_DAYS)
    session.flush()
    _history(session, theme.id, stock.id, action, before, _link_dict(ln), reason, by)
    return ln


def verify_link(session: Session, theme: Theme, stock: Stock, *, valid_until: date | None = None,
                by: str | None = None) -> ThemeStock:
    ln = session.get(ThemeStock, (theme.id, stock.id))
    if ln is None or ln.status != "active":
        raise LookupError("연결이 없습니다")
    before = _link_dict(ln)
    ln.last_verified_at = now_utc()
    ln.valid_until = valid_until or today_kst() + timedelta(days=DEFAULT_VALID_DAYS)
    _history(session, theme.id, stock.id, "verified", before, _link_dict(ln), None, by)
    return ln


def unlink_stock(session: Session, theme: Theme, stock: Stock, *, reason: str | None = None,
                 by: str | None = None) -> None:
    ln = session.get(ThemeStock, (theme.id, stock.id))
    if ln is None or ln.status != "active":
        raise LookupError("연결이 없습니다")
    before = _link_dict(ln)
    ln.status = "removed"
    _history(session, theme.id, stock.id, "removed", before, _link_dict(ln), reason, by)


def _move_link(session: Session, ln: ThemeStock, target: Theme, action_out: str, action_in: str,
               reason: str | None, by: str | None) -> bool:
    """ln 을 target 으로 옮긴다. target 에 이미 활성 연결이 있으면 그쪽을 유지한다."""
    exist = session.get(ThemeStock, (target.id, ln.stock_id))
    before = _link_dict(ln)
    moved = exist is None or exist.status != "active"
    if moved:
        if exist is None:
            exist = ThemeStock(theme_id=target.id, stock_id=ln.stock_id, first_linked_at=ln.first_linked_at)
            session.add(exist)
        exist.relation_type, exist.relevance_score, exist.rationale = ln.relation_type, ln.relevance_score, ln.rationale
        exist.status, exist.origin = "active", ln.origin
        exist.last_verified_at, exist.valid_until = ln.last_verified_at, ln.valid_until
        session.flush()
        _history(session, target.id, ln.stock_id, action_in, None, _link_dict(exist), reason, by)
    ln.status = "removed"
    _history(session, ln.theme_id, ln.stock_id, action_out, before, {"moved_to": target.id, "kept_existing": not moved},
             reason, by)
    return moved


def merge_themes(session: Session, source: Theme, target: Theme, *, reason: str | None = None,
                 by: str | None = None) -> dict[str, int]:
    if source.id == target.id:
        raise ThemeError("같은 테마끼리는 병합할 수 없습니다")
    if "merged" in (source.status, target.status):
        raise ThemeError("이미 병합된 테마입니다")
    p: Theme | None = target
    while p is not None:
        if p.id == source.id:
            raise ThemeError("하위 테마로 병합할 수 없습니다(하위 테마를 먼저 옮기세요)")
        p = session.get(Theme, p.parent_id) if p.parent_id else None
    links = session.scalars(select(ThemeStock).where(ThemeStock.theme_id == source.id,
                                                     ThemeStock.status == "active")).all()
    moved = sum(_move_link(session, ln, target, "merged_out", "merged_in", reason, by) for ln in links)
    ev = session.scalars(select(ThemeEvidence).where(ThemeEvidence.theme_id == source.id)).all()
    for e in ev:
        e.theme_id = target.id
    kids = session.scalars(select(Theme).where(Theme.parent_id == source.id, Theme.status != "merged")).all()
    for k in kids:
        anc: Theme | None = target  # 자식보다 높은 단계인 가장 가까운 조상으로 옮긴다
        while anc is not None and anc.level >= k.level:
            anc = session.get(Theme, anc.parent_id) if anc.parent_id else None
        k.parent_id = anc.id if anc else None
        if anc is None:
            k.level = 1
    rels = session.scalars(select(ThemeRelationship).where(
        or_(ThemeRelationship.theme_a_id == source.id, ThemeRelationship.theme_b_id == source.id))).all()
    for r in rels:
        other = r.theme_b_id if r.theme_a_id == source.id else r.theme_a_id
        session.delete(r)
        session.flush()
        if other != target.id:
            _upsert_relation(session, target.id, other, r.relation_type, r.note, r.created_by)
    target.aliases = _clean_list([*target.aliases, source.name, *source.aliases])
    target.keywords = _clean_list([*target.keywords, *source.keywords])
    source.status, source.merged_into_id = "merged", target.id
    session.flush()
    return {"links": len(links), "moved": moved, "kept_existing": len(links) - moved, "evidence": len(ev),
            "children": len(kids)}


def split_theme(session: Session, source: Theme, *, name: str, stock_ids: list[int], level: int | None = None,
                parent_id: int | None = None, keywords: list[str] | None = None, reason: str | None = None,
                by: str | None = None) -> tuple[Theme, int]:
    if source.status == "merged":
        raise ThemeError("병합된 테마는 분리할 수 없습니다")
    if not stock_ids:
        raise ThemeError("옮길 종목을 하나 이상 고르세요")
    lvl = level or source.level
    new = create_theme(session, name=name, level=lvl, parent_id=parent_id if level else source.parent_id,
                       keywords=keywords, by=by, description=f"「{source.name}」에서 분리")
    links = session.scalars(select(ThemeStock).where(ThemeStock.theme_id == source.id, ThemeStock.status == "active",
                                                     ThemeStock.stock_id.in_(stock_ids))).all()
    if len(links) != len(set(stock_ids)):
        raise ThemeError("원래 테마에 연결되지 않은 종목이 있습니다")
    for ln in links:
        _move_link(session, ln, new, "split_out", "split_in", reason, by)
    for e in session.scalars(select(ThemeEvidence).where(ThemeEvidence.theme_id == source.id,
                                                         ThemeEvidence.stock_id.in_(stock_ids))):
        e.theme_id = new.id
    _upsert_relation(session, source.id, new.id, "related", "분리로 생성", by)
    session.flush()
    return new, len(links)


def _upsert_relation(session: Session, a: int, b: int, rtype: str, note: str | None, by: str | None
                     ) -> ThemeRelationship:
    a, b = sorted((a, b))
    r = session.scalar(select(ThemeRelationship).where(ThemeRelationship.theme_a_id == a,
                                                       ThemeRelationship.theme_b_id == b,
                                                       ThemeRelationship.relation_type == rtype))
    if r is None:
        r = ThemeRelationship(theme_a_id=a, theme_b_id=b, relation_type=rtype, note=note, created_by=by)
        session.add(r)
        session.flush()
    return r


def add_relation(session: Session, a: Theme, b: Theme, rtype: str, *, note: str | None = None,
                 by: str | None = None) -> ThemeRelationship:
    if a.id == b.id:
        raise ThemeError("같은 테마끼리는 관계를 만들 수 없습니다")
    if rtype not in THEME_RELATIONS:
        raise ThemeError("relation_type 은 similar·related")
    if "merged" in (a.status, b.status):
        raise ThemeError("병합된 테마입니다")
    return _upsert_relation(session, a.id, b.id, rtype, (note or "").strip() or None, by)


# ── 근거 ──────────────────────────────────────────────────────
def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def add_evidence(session: Session, theme: Theme, stock: Stock | None, *, source_type: str, excerpt: str,
                 report_id: int | None = None, section_key: str | None = None, url: str | None = None,
                 source_date: date | None = None, by: str | None = None) -> ThemeEvidence:
    if source_type not in EVIDENCE_TYPES:
        raise ThemeError(f"source_type 은 {', '.join(EVIDENCE_TYPES)}")
    excerpt = _squash(excerpt or "")
    if not 5 <= len(excerpt) <= 2000:
        raise ThemeError("근거 문장은 5~2000자")
    ref: dict[str, Any] = {}
    if source_type == "business_report":
        if stock is None or report_id is None or not section_key:
            raise ThemeError("사업보고서 근거는 종목·보고서·항목이 필요합니다")
        rep = session.get(BusinessReport, report_id)
        if rep is None:
            raise LookupError("사업보고서가 없습니다")
        if rep.company_id != stock.company_id:
            raise ThemeError("이 종목의 사업보고서가 아닙니다")
        sec = session.get(BusinessReportSection, (report_id, section_key))
        if sec is None:
            raise LookupError("해당 항목이 없습니다")
        if excerpt not in _squash(sec.text):
            raise ThemeError("근거 문장이 사업보고서 원문에 없습니다(원문 그대로 복사해 주세요)")
        ref = {"report_id": rep.id, "rcept_no": rep.rcept_no, "section_key": section_key,
               "report_name": rep.report_name}
        url = f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rep.rcept_no}"
        source_date = rep.rcept_date
    elif source_type in ("disclosure", "news"):
        if not url or not re.match(r"^https?://", url):
            raise ThemeError("공시·뉴스 근거는 원문 주소(http/https)가 필요합니다")
    ev = ThemeEvidence(theme_id=theme.id, stock_id=stock.id if stock else None, source_type=source_type,
                       source_ref=ref, excerpt=excerpt, url=url, source_date=source_date, created_by=by)
    session.add(ev)
    session.flush()
    return ev


# ── 조회 ──────────────────────────────────────────────────────
def _counts(session: Session) -> dict[int, int]:
    return dict(session.execute(select(ThemeStock.theme_id, func.count()).where(ThemeStock.status == "active")
                                .group_by(ThemeStock.theme_id)).all())


def theme_tree(session: Session, *, include_inactive: bool = True) -> list[dict[str, Any]]:
    q = select(Theme).order_by(Theme.level, Theme.name)
    if not include_inactive:
        q = q.where(Theme.status == "active")
    themes = session.scalars(q).all()
    counts = _counts(session)
    nodes = {t.id: {"id": t.id, "slug": t.slug, "name": t.name, "level": t.level, "status": t.status,
                    "origin": t.origin, "parent_id": t.parent_id, "stock_count": counts.get(t.id, 0),
                    "keywords": t.keywords, "children": []} for t in themes if t.status != "merged"}
    roots = []
    for n in nodes.values():
        parent = nodes.get(n["parent_id"]) if n["parent_id"] else None
        (parent["children"] if parent else roots).append(n)
    return roots


def _theme_brief(t: Theme | None) -> dict[str, Any] | None:
    return None if t is None else {"id": t.id, "slug": t.slug, "name": t.name, "level": t.level, "status": t.status}


def theme_detail(session: Session, theme_id: int) -> dict[str, Any] | None:
    t = session.get(Theme, theme_id)
    if t is None:
        return None
    chain, p = [], (session.get(Theme, t.parent_id) if t.parent_id else None)
    while p is not None:
        chain.insert(0, _theme_brief(p))
        p = session.get(Theme, p.parent_id) if p.parent_id else None
    kids = session.scalars(select(Theme).where(Theme.parent_id == t.id, Theme.status != "merged")
                           .order_by(Theme.name)).all()
    counts = _counts(session)
    ev_counts = dict(session.execute(select(ThemeEvidence.stock_id, func.count()).where(
        ThemeEvidence.theme_id == t.id).group_by(ThemeEvidence.stock_id)).all())
    today = today_kst()
    stocks = []
    for ln, st in session.execute(select(ThemeStock, Stock).join(Stock, Stock.id == ThemeStock.stock_id)
                                  .where(ThemeStock.theme_id == t.id, ThemeStock.status == "active")
                                  .order_by(ThemeStock.relevance_score.desc().nulls_last(), Stock.name)):
        stocks.append({"stock_id": st.id, "code": st.short_code, "name": st.name, "market": st.market,
                       "relation_type": ln.relation_type, "relevance_score": ln.relevance_score,
                       "rationale": ln.rationale, "origin": ln.origin, "first_linked_at": ln.first_linked_at,
                       "last_verified_at": ln.last_verified_at, "valid_until": ln.valid_until,
                       "expired": bool(ln.valid_until and ln.valid_until < today),
                       "evidence_count": ev_counts.get(st.id, 0)})
    rels = []
    for r in session.scalars(select(ThemeRelationship).where(
            or_(ThemeRelationship.theme_a_id == t.id, ThemeRelationship.theme_b_id == t.id))):
        other = session.get(Theme, r.theme_b_id if r.theme_a_id == t.id else r.theme_a_id)
        rels.append({"id": r.id, "relation_type": r.relation_type, "note": r.note, "theme": _theme_brief(other)})
    names = {s.id: (s.short_code, s.name) for s in session.scalars(select(Stock).where(Stock.id.in_(
        select(ThemeMembershipHistory.stock_id).where(ThemeMembershipHistory.theme_id == t.id))))}
    hist = [{"id": h.id, "action": h.action, "stock": names.get(h.stock_id), "before": h.before, "after": h.after,
             "reason": h.reason, "actor": h.actor, "created_at": h.created_at}
            for h in session.scalars(select(ThemeMembershipHistory).where(ThemeMembershipHistory.theme_id == t.id)
                                     .order_by(ThemeMembershipHistory.id.desc()).limit(100))]
    ev = [{"id": e.id, "stock_id": e.stock_id, "source_type": e.source_type, "source_ref": e.source_ref,
           "excerpt": e.excerpt, "url": e.url, "source_date": e.source_date, "created_by": e.created_by,
           "created_at": e.created_at}
          for e in session.scalars(select(ThemeEvidence).where(ThemeEvidence.theme_id == t.id)
                                   .order_by(ThemeEvidence.id.desc()).limit(200))]
    return {"theme": {**_theme_brief(t), "description": t.description, "keywords": t.keywords,  # type: ignore[dict-item]
                      "aliases": t.aliases, "origin": t.origin, "parent_id": t.parent_id,
                      "lifecycle_state": t.lifecycle_state, "created_by": t.created_by, "created_at": t.created_at,
                      "merged_into": _theme_brief(session.get(Theme, t.merged_into_id)) if t.merged_into_id else None},
            "path": chain, "children": [{**_theme_brief(k), "stock_count": counts.get(k.id, 0)} for k in kids],
            "stocks": stocks, "relations": rels, "history": hist, "evidence": ev}


def stock_lookup(session: Session, code: str) -> dict[str, Any] | None:
    st = session.scalar(select(Stock).where(Stock.short_code == code.strip()).order_by(Stock.status != "listed")
                        .limit(1))
    if st is None:
        return None
    rep = None
    if st.company_id:
        rep = session.scalar(select(BusinessReport).where(BusinessReport.company_id == st.company_id)
                             .order_by(BusinessReport.rcept_date.desc()).limit(1))
    themes = [{"theme": _theme_brief(t), "relation_type": ln.relation_type, "relevance_score": ln.relevance_score}
              for ln, t in session.execute(select(ThemeStock, Theme).join(Theme, Theme.id == ThemeStock.theme_id)
                                           .where(ThemeStock.stock_id == st.id, ThemeStock.status == "active"))]
    return {"stock_id": st.id, "code": st.short_code, "name": st.name, "market": st.market,
            "security_type": st.security_type, "status": st.status,
            "business_report": None if rep is None else {"id": rep.id, "report_name": rep.report_name,
                                                         "rcept_date": rep.rcept_date, "status": rep.status},
            "themes": themes}


def labels() -> dict[str, Any]:
    return {"levels": LEVELS, "statuses": STATUSES, "relation_types": RELATION_TYPES,
            "theme_relations": THEME_RELATIONS, "evidence_types": EVIDENCE_TYPES,
            "section_labels": SECTION_LABELS, "default_valid_days": DEFAULT_VALID_DAYS}
