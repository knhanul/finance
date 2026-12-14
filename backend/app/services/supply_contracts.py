"""DART 「단일판매·공급계약체결」 공시 → 기업관계(relations.contract_sync).

흐름
  1. 공시검색(list.json, 거래소공시 pblntf_ty=I)에서 보고서명이 「단일판매ㆍ공급계약체결」인 것만 고른다(해지 제외).
  2. 공시 원문(document.xml ZIP)에서 계약상대방·계약금액·매출액 대비·계약기간·계약일을 읽는다.
  3. 계약상대방이 상장사 한 곳으로 확인되면 company_relationships 에
     공시 회사(판매·공급) → 계약상대방(구매)  relation_type='customer', origin='contract' 로 넣는다.
     · 기본은 승인 대기(suggested). RELATIONS_CONTRACT_AUTO_ACTIVE=true 면 바로 active.
     · 같은 관계가 이미 contract 출처로 있으면 근거(evidence)만 덧붙이고 상태는 그대로 둔다.
     · 같은 관계가 다른 출처(rule·admin)로 있으면 손대지 않는다(공시 기록에 existing 으로 남김).
  4. 상대방이 가려졌거나(공시유보·비공개·'A사' 등) 비상장이면 관계는 만들지 않고 공시 기록만 남긴다.

모든 공시는 supply_contract_disclosures 에 한 줄씩 남는다(접수번호 기준, 다시 실행해도 중복 없음).
"""

from __future__ import annotations

import html
import io
import logging
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.timeutil import now_kst, today_kst
from app.db.models import Company, CompanyRelationship, SupplyContractDisclosure
from app.providers.base import ProviderError
from app.services import ops_status
from app.services.business_reports import _decode, _pick_main
from app.services.relations import _listed_companies, norm_name

log = logging.getLogger(__name__)

PARSER_VERSION = "c1"
ORIGIN = "contract"
ACTOR = "contract_sync"
RELATION_TYPE = "customer"  # from=공시 회사(판매·공급) → to=계약상대방(고객사)
SYNC_NAME = "supply_contracts"
DART_VIEW = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcept_no}"
MIN_NAME = 2

REPORT_RE = re.compile(r"단일\s*판매\s*[ㆍ·.,/]?\s*공급\s*계약\s*체결")
CANCEL_RE = re.compile(r"해지|해제|취소")
CORRECTION_RE = re.compile(r"^\s*\[[^\]]*정정[^\]]*\]")

# 상대방 이름이 가려진 경우
_MASK_WORDS = ("비공개", "공시유보", "유보", "미공개", "영업비밀", "기재생략", "생략")
_MASK_RE = re.compile(r"^(?:[-–—_.·\s]*|[A-Za-z가-힣]?\s*[*○●◯O0Xx]{2,}.*|.*\*{2,}.*|[A-Z]\s*사|해외\s*[A-Z]?\s*사|"
                      r"[가-힣]{0,6}\s*고객사\s*[A-Z]?|[A-Z]\s*(?:社|Company|Corp\.?))$")


def is_contract_report(report_nm: str) -> bool:
    return bool(REPORT_RE.search(report_nm or "")) and not CANCEL_RE.search(report_nm or "")


# ── 원문 해석 ─────────────────────────────────────────────────
@dataclass
class ParsedContract:
    ok: bool
    counterparty: str | None = None
    amount: Decimal | None = None
    sales_ratio: Decimal | None = None
    start_date: date | None = None
    end_date: date | None = None
    contract_date: date | None = None
    contract_name: str | None = None
    fields: dict[str, str] = field(default_factory=dict)
    error: str | None = None


_CELL_RE = re.compile(r"(?is)<(?:td|th|te|tu)\b[^>]*>(.*?)</(?:td|th|te|tu)>")


def _cell_text(s: str) -> str:
    s = re.sub(r"(?i)<br\s*/?>|&cr;", " ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def table_rows(doc: str) -> list[list[str]]:
    """문서의 모든 표 행 → 셀 글자 목록."""
    rows = []
    for tr in re.finditer(r"(?is)<tr\b[^>]*>(.*?)</tr>", doc):
        cells = [_cell_text(c) for c in _CELL_RE.findall(tr.group(1))]
        if any(cells):
            rows.append(cells)
    return rows


def _label(s: str) -> str:
    """'3. 계약상대방' · '- 시작일' → '계약상대방' · '시작일' (공백·번호·기호 제거)."""
    s = re.sub(r"^\s*(?:\d+\s*[.)]|[-–—ㆍ·*]|\(\d+\))\s*", "", s or "")
    return re.sub(r"\s+", "", s)


def _value_after(rows: list[list[str]], match) -> tuple[str | None, str | None]:  # type: ignore[no-untyped-def]
    """라벨이 match 에 맞는 첫 셀을 찾아 그 뒤 첫 값 셀을 돌려준다 → (라벨, 값)."""
    for cells in rows:
        for i, c in enumerate(cells):
            lab = _label(c)
            if lab and match(lab):
                rest = [v for v in cells[i + 1:] if v.strip()]
                return c, (rest[0] if rest else None)
    return None, None


def _num(s: str | None) -> Decimal | None:
    if not s:
        return None
    t = s.replace(",", "").replace(" ", "")
    m = re.search(r"-?\d+(?:\.\d+)?", t)
    if not m:
        return None
    try:
        return Decimal(m.group(0))
    except InvalidOperation:
        return None


def _date(s: str | None) -> date | None:
    if not s:
        return None
    m = re.search(r"(\d{4})\s*[-./년]\s*(\d{1,2})\s*[-./월]\s*(\d{1,2})", s)
    if not m:
        m = re.search(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)", s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_contract_html(doc: str) -> ParsedContract:
    rows = table_rows(doc)
    if not rows:
        return ParsedContract(False, error="표를 찾지 못함")
    found: dict[str, str] = {}

    def take(key: str, match) -> str | None:  # type: ignore[no-untyped-def]
        lab, val = _value_after(rows, match)
        if lab is not None and val is not None:
            found[key] = val[:500]
        return val

    cp = take("counterparty", lambda lab: lab.startswith("계약상대") and "관계" not in lab and "매출" not in lab)
    amount = take("amount", lambda lab: "계약금액" in lab and "최근" not in lab and "매출" not in lab)
    ratio = take("sales_ratio", lambda lab: "매출액대비" in lab)
    start = take("start_date", lambda lab: lab.startswith("시작일"))
    end = take("end_date", lambda lab: lab.startswith("종료일"))
    signed = take("contract_date", lambda lab: lab.startswith("계약(수주)일자") or lab.startswith("계약일자")
                  or lab.startswith("수주일자"))
    name = take("contract_name", lambda lab: "체결계약명" in lab or lab.startswith("판매ㆍ공급계약내용")
                or lab.startswith("판매·공급계약내용") or lab.startswith("판매.공급계약내용"))
    take("reserve_until", lambda lab: lab.startswith("유보기한"))
    if cp is None and amount is None:
        return ParsedContract(False, fields=found, error="계약상대방·계약금액 항목을 찾지 못함 — 형식 확인 필요")
    return ParsedContract(True, counterparty=(cp or "").strip() or None, amount=_num(amount), sales_ratio=_num(ratio),
                          start_date=_date(start), end_date=_date(end), contract_date=_date(signed),
                          contract_name=(name or None), fields=found)


def parse_contract_document(content: bytes, rcept_no: str | None = None) -> ParsedContract:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
        names = zf.namelist()
    except zipfile.BadZipFile:
        return ParsedContract(False, error="ZIP 형식이 아님")
    main = _pick_main(names, rcept_no)
    if main is None:
        return ParsedContract(False, error="XML 파일 없음")
    doc, _enc = _decode(zf.read(main))
    return parse_contract_html(doc)


def is_masked(name: str | None) -> bool:
    if name is None:
        return True
    n = name.strip()
    if not n or any(w in n for w in _MASK_WORDS):
        return True
    return bool(_MASK_RE.match(n))


class _Matcher:
    """상장사 이름(회사명·종목명) → company_id. 같은 이름이 둘 이상이면 'ambiguous'."""

    def __init__(self, session: Session) -> None:
        self.by_name: dict[str, set[int]] = {}
        for cid, info in _listed_companies(session).items():
            for nm in {norm_name(info["company"]), norm_name(info["stock_name"])}:
                if len(nm) >= MIN_NAME:
                    self.by_name.setdefault(nm.lower(), set()).add(cid)

    def match(self, name: str) -> tuple[str, int | None]:
        # '삼성전자(주) 외 1' · '현대자동차 주식회사, 기아' 처럼 여럿이면 첫 상대만 본다
        first = re.split(r"\s*(?:,|/|및|외\s*\d+)\s*", name.strip())[0]
        first = re.sub(r"\((?:주|株|유|사)\)|㈜", "", first)
        first = re.sub(r"\s*\([^)]*\)\s*$", "", first)  # 끝 괄호(영문명·지역 등)
        hits = self.by_name.get(norm_name(first).lower())
        if not hits:
            return "unlisted", None
        if len(hits) > 1:
            return "ambiguous", None
        return "linked", next(iter(hits))


# ── 반영 ──────────────────────────────────────────────────────
def _evidence(rec: SupplyContractDisclosure) -> dict[str, Any]:
    return {"source_type": "disclosure", "rcept_no": rec.rcept_no, "report_name": rec.report_name,
            "rcept_date": rec.rcept_date.isoformat() if rec.rcept_date else None,
            "contract_name": rec.contract_name,
            "amount": int(rec.amount) if rec.amount is not None else None,
            "sales_ratio": float(rec.sales_ratio) if rec.sales_ratio is not None else None,
            "start_date": rec.start_date.isoformat() if rec.start_date else None,
            "end_date": rec.end_date.isoformat() if rec.end_date else None,
            "contract_date": rec.contract_date.isoformat() if rec.contract_date else None,
            "url": rec.url}


def _link(session: Session, rec: SupplyContractDisclosure, *, auto_active: bool, now: datetime) -> str:
    """관계를 만들거나 근거를 덧붙인다 → 'created' | 'appended' | 'existing'."""
    rel = session.scalar(select(CompanyRelationship).where(
        CompanyRelationship.from_company_id == rec.company_id,
        CompanyRelationship.to_company_id == rec.counterparty_company_id,
        CompanyRelationship.relation_type == RELATION_TYPE))
    ev = _evidence(rec)
    if rel is None:
        rel = CompanyRelationship(
            from_company_id=rec.company_id, to_company_id=rec.counterparty_company_id, relation_type=RELATION_TYPE,
            status="active" if auto_active else "suggested", origin=ORIGIN, created_by=ACTOR, evidence=[ev],
            reviewed_by=ACTOR if auto_active else None, reviewed_at=now if auto_active else None)
        session.add(rel)
        session.flush()
        rec.relationship_id = rel.id
        return "created"
    rec.relationship_id = rel.id
    if rel.origin != ORIGIN:
        return "existing"  # 사람이 승인·입력한 관계(rule·admin)는 건드리지 않는다
    if not any(e.get("rcept_no") == rec.rcept_no for e in rel.evidence or []):
        rel.evidence = [*(rel.evidence or []), ev]
        flag_modified(rel, "evidence")
    return "appended"


def process(session: Session, item: dict[str, Any], parsed: ParsedContract, *, storage_object_id: int | None,
            matcher: _Matcher, auto_active: bool, now: datetime) -> SupplyContractDisclosure:
    """공시 1건 반영(커밋은 호출한 쪽에서)."""
    rcept_no = str(item["rcept_no"])
    company = session.scalar(select(Company).where(Company.dart_corp_code == item.get("corp_code")))
    rec = session.get(SupplyContractDisclosure, rcept_no)
    if rec is None:
        rec = SupplyContractDisclosure(rcept_no=rcept_no, status="parse_failed")  # 아래에서 확정
        session.add(rec)
    rec.corp_code = item.get("corp_code")
    rec.corp_name = item.get("corp_name")
    rec.stock_code = (item.get("stock_code") or "").strip() or None
    rec.company_id = company.id if company else None
    rec.report_name = item.get("report_nm") or ""
    rec.rcept_date = _date(item.get("rcept_dt"))
    rec.is_correction = bool(CORRECTION_RE.search(rec.report_name))
    rec.url = DART_VIEW.format(rcept_no=rcept_no)
    rec.storage_object_id = storage_object_id
    rec.parser_version = PARSER_VERSION
    rec.fields = parsed.fields
    rec.contract_name, rec.counterparty_name = parsed.contract_name, parsed.counterparty
    rec.amount, rec.sales_ratio = parsed.amount, parsed.sales_ratio
    rec.start_date, rec.end_date, rec.contract_date = parsed.start_date, parsed.end_date, parsed.contract_date
    rec.counterparty_company_id = None
    rec.relationship_id = None
    if not parsed.ok:
        rec.status = "parse_failed"
        rec.fields = {**parsed.fields, "error": parsed.error or ""}
        return rec
    if company is None:
        rec.status = "no_company"
        return rec
    if is_masked(parsed.counterparty):
        rec.status = "masked"
        return rec
    status, cid = matcher.match(parsed.counterparty or "")
    if status != "linked" or cid is None:
        rec.status = status
        return rec
    if cid == company.id:
        rec.status = "self"
        return rec
    rec.counterparty_company_id = cid
    result = _link(session, rec, auto_active=auto_active, now=now)
    rec.status = "existing" if result == "existing" else "linked"
    return rec


def sync(session: Session, dart: Any, *, begin: date | None = None, end: date | None = None,
         days: int = 3, auto_active: bool = False, corp_codes: list[str] | None = None, limit: int | None = None,
         refresh: bool = False, now: datetime | None = None) -> dict[str, Any]:
    now = now or now_kst()
    end = end or today_kst()
    begin = begin or end - timedelta(days=max(days, 1) - 1)
    if begin > end:
        raise ValueError("start 가 end 보다 늦습니다")
    counts: dict[str, int] = {}
    listing: list[dict[str, Any]] = []
    seen: set[str] = set()
    done = 0
    try:
        for code in corp_codes or [None]:  # type: ignore[list-item]
            listing.extend(dart.disclosures(begin, end, corp_code=code, pblntf_ty="I"))
        targets = [it for it in listing if is_contract_report(it.get("report_nm", ""))]
        matcher = _Matcher(session)
        for it in sorted(targets, key=lambda x: str(x.get("rcept_no"))):
            rno = str(it.get("rcept_no") or "")
            if not rno or rno in seen:
                continue
            seen.add(rno)
            old = session.get(SupplyContractDisclosure, rno)
            if old is not None and not refresh and not (old.status == "parse_failed"
                                                        and old.parser_version != PARSER_VERSION):
                counts["skipped_known"] = counts.get("skipped_known", 0) + 1
                continue
            if limit is not None and done >= limit:
                counts["deferred"] = counts.get("deferred", 0) + 1
                continue
            try:
                content, sid = dart.document(rno, as_of=_date(it.get("rcept_dt")))
            except ProviderError as e:
                if e.retryable:
                    raise
                log.warning("공급계약 원문 수집 실패 %s: %s", rno, type(e).__name__)
                counts["document_failed"] = counts.get("document_failed", 0) + 1
                continue
            done += 1
            parsed = parse_contract_document(content, rno)
            rec = process(session, it, parsed, storage_object_id=sid, matcher=matcher,
                          auto_active=auto_active, now=now)
            counts[rec.status] = counts.get(rec.status, 0) + 1
            session.flush()
            session.commit()
    except ProviderError as e:
        session.rollback()
        ops_status.sync_state(session, SYNC_NAME, "error", reason="DART 공시 수집 실패", error=e, now=now)
        raise
    out = {"begin": begin.isoformat(), "end": end.isoformat(), "listed": len(listing), "contracts": len(seen),
           "documents": done, "statuses": counts, "auto_active": auto_active}
    ops_status.sync_state(session, SYNC_NAME, "ok", detail={
        "공시": len(seen), "관계 연결": counts.get("linked", 0), "가림": counts.get("masked", 0),
        "비상장": counts.get("unlisted", 0)}, now=now)
    return out
