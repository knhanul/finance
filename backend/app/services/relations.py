"""기업 간 관계(v0.6 ④).

- 규칙 제안: 기업의 최신 사업보고서 「계열회사」·「타법인 출자」 항목에서 다른 상장 기업 이름을 찾아,
  그 이름이 들어 있는 원문 문장을 근거로 **제안**만 만든다(관리자 승인 전에는 공개하지 않음).
- 관리자 직접 추가: 사업보고서 근거는 원문 대조(원문에 없는 문장 거부), 그 밖에는 관리자 메모 필수.
- 지분율 등 숫자는 원문에서 자동 추출하지 않는다(잘못 읽을 위험). 근거 문장으로만 보여준다.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.db.models import BusinessReport, BusinessReportSection, Company, CompanyRelationship, Stock

log = logging.getLogger(__name__)

REL_TYPES = {"affiliate": "계열회사", "investment": "타법인 출자", "supplier": "공급사", "customer": "고객사",
             "competitor": "경쟁사", "partner": "협력 관계"}
SECTION_TYPES = {"affiliates": "affiliate", "investments": "investment"}
STATUSES = ("suggested", "active", "rejected", "removed")
MIN_NAME = 3
MAX_PER_REPORT = 30
PARTICLES = "의은는이가을를과와에로도만"
_STRIP = re.compile(r"\(주\)|㈜|주식회사|\(株\)|\s+")


class RelationError(ValueError):
    pass


def norm_name(name: str) -> str:
    return _STRIP.sub("", name or "").strip()


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _listed_companies(session: Session) -> dict[int, dict[str, Any]]:
    rows = session.execute(select(Company.id, Company.name, Stock.short_code, Stock.name)
                           .join(Stock, Stock.company_id == Company.id)
                           .where(Stock.status == "listed")
                           .order_by(Stock.security_type != "stock"))
    out: dict[int, dict[str, Any]] = {}
    for cid, cname, code, sname in rows:
        out.setdefault(cid, {"company": cname, "code": code, "stock_name": sname})
    return out


def _name_patterns(listed: dict[int, dict[str, Any]]) -> list[tuple[int, re.Pattern[str]]]:
    by_name: dict[str, set[int]] = defaultdict(set)
    for cid, info in listed.items():
        for nm in {norm_name(info["company"]), norm_name(info["stock_name"])}:
            if len(nm) >= MIN_NAME:
                by_name[nm].add(cid)
    pats = []
    # 긴 이름부터(“삼성전자우” 보다 “삼성전자” 가 먼저 잡히지 않도록) — 같은 이름을 쓰는 기업이 둘 이상이면 제외
    for nm in sorted(by_name, key=len, reverse=True):
        if len(by_name[nm]) != 1:
            continue
        pats.append((next(iter(by_name[nm])),
                     re.compile(rf"(?<![가-힣A-Za-z0-9]){re.escape(nm)}(?:\(주\)|㈜)?(?=$|[^가-힣A-Za-z0-9]|[{PARTICLES}])")))
    return pats


def _excerpt(text: str, start: int, end: int) -> str:
    # 문장(마침표·줄) 경계로 자르고 최대 300자
    left = max(text.rfind(". ", 0, start) + 2, text.rfind("다. ", 0, start) + 3, 0, start - 150)
    right_candidates = [i for i in (text.find(". ", end), text.find("다. ", end)) if i != -1]
    right = min([*(i + 1 for i in right_candidates), end + 150, len(text)])
    return text[left:right].strip()


def suggest_from_reports(session: Session, *, company_ids: list[int] | None = None) -> dict[str, Any]:
    listed = _listed_companies(session)
    pats = _name_patterns(listed)
    q = select(BusinessReport).order_by(BusinessReport.company_id, BusinessReport.rcept_date.desc())
    if company_ids:
        q = q.where(BusinessReport.company_id.in_(company_ids))
    latest: dict[int, BusinessReport] = {}
    for rep in session.scalars(q):
        latest.setdefault(rep.company_id, rep)
    existing = {(a, b, t) for a, b, t in session.execute(select(CompanyRelationship.from_company_id,
                                                                CompanyRelationship.to_company_id,
                                                                CompanyRelationship.relation_type))}
    made, scanned = 0, 0
    for cid, rep in latest.items():
        secs = session.scalars(select(BusinessReportSection).where(BusinessReportSection.report_id == rep.id,
                                                                    BusinessReportSection.section_key.in_(SECTION_TYPES)))
        per = 0
        for sec in secs:
            scanned += 1
            text = _squash(sec.text)
            rtype = SECTION_TYPES[sec.section_key]
            taken: list[tuple[int, int]] = []
            for other, pat in pats:
                if other == cid or (cid, other, rtype) in existing or per >= MAX_PER_REPORT:
                    continue
                for m in pat.finditer(text):
                    if any(a <= m.start() < b for a, b in taken):
                        continue  # 더 긴 이름의 일부
                    taken.append((m.start(), m.end()))
                    session.add(CompanyRelationship(
                        from_company_id=cid, to_company_id=other, relation_type=rtype, status="suggested",
                        origin="rule", created_by="rule",
                        evidence=[{"source_type": "business_report", "report_id": rep.id, "rcept_no": rep.rcept_no,
                                   "report_name": rep.report_name, "section_key": sec.section_key,
                                   "excerpt": _excerpt(text, m.start(), m.end())}]))
                    existing.add((cid, other, rtype))
                    made += 1
                    per += 1
                    break
    session.commit()
    log.info("relation suggestions: %s new from %s sections", made, scanned)
    return {"reports": len(latest), "sections": scanned, "suggested": made}


def review(session: Session, rel_id: int, action: str, *, by: str) -> CompanyRelationship:
    rel = session.get(CompanyRelationship, rel_id)
    if rel is None:
        raise LookupError("관계가 없습니다")
    target = {"approve": "active", "reject": "rejected", "remove": "removed", "restore": "active"}.get(action)
    if target is None:
        raise RelationError("action 은 approve, reject, remove, restore")
    if action == "approve" and rel.status != "suggested":
        raise RelationError("검토 대기 중인 제안만 승인할 수 있습니다")
    if action == "approve":
        for ev in rel.evidence:  # 승인 시 근거 재확인(원문이 바뀌었을 수 있음)
            if ev.get("source_type") == "business_report":
                sec = session.get(BusinessReportSection, (ev["report_id"], ev["section_key"]))
                if sec is None or ev["excerpt"] not in _squash(sec.text):
                    raise RelationError("근거 문장을 사업보고서 원문에서 다시 찾지 못했습니다")
    rel.status, rel.reviewed_by, rel.reviewed_at = target, by, datetime.now(UTC)
    session.commit()
    return rel


def _company_of(session: Session, code: str) -> Company:
    st = session.scalar(select(Stock).where(Stock.short_code == code).order_by(Stock.id.desc()).limit(1))
    if st is None or st.company_id is None:
        raise LookupError(f"기업이 연결된 종목이 아닙니다: {code}")
    comp = session.get(Company, st.company_id)
    assert comp is not None
    return comp


def add_manual(session: Session, *, from_code: str, to_code: str, relation_type: str, by: str,
               excerpt: str | None = None, report_id: int | None = None, section_key: str | None = None,
               note: str | None = None) -> CompanyRelationship:
    if relation_type not in REL_TYPES:
        raise RelationError(f"relation_type 은 {', '.join(REL_TYPES)}")
    a, b = _company_of(session, from_code), _company_of(session, to_code)
    if a.id == b.id:
        raise RelationError("같은 기업끼리는 연결할 수 없습니다")
    if session.scalar(select(CompanyRelationship.id).where(CompanyRelationship.from_company_id == a.id,
                                                          CompanyRelationship.to_company_id == b.id,
                                                          CompanyRelationship.relation_type == relation_type)):
        raise RelationError("이미 있는 관계입니다(목록에서 상태를 바꿔 주세요)")
    if excerpt:
        ex = _squash(excerpt)
        rep = session.get(BusinessReport, report_id) if report_id else None
        if rep is None or not section_key:
            raise RelationError("사업보고서 근거는 보고서와 항목이 필요합니다")
        if rep.company_id not in (a.id, b.id):
            raise RelationError("두 기업 중 한 곳의 사업보고서여야 합니다")
        sec = session.get(BusinessReportSection, (rep.id, section_key))
        if sec is None or ex not in _squash(sec.text):
            raise RelationError("근거 문장이 사업보고서 원문에 없습니다(원문 그대로 복사해 주세요)")
        evidence = [{"source_type": "business_report", "report_id": rep.id, "rcept_no": rep.rcept_no,
                     "report_name": rep.report_name, "section_key": section_key, "excerpt": ex}]
    else:
        if not note or len(note.strip()) < 5:
            raise RelationError("사업보고서 근거가 없으면 관리자 메모(5자 이상, 확인한 출처)를 남겨 주세요")
        evidence = [{"source_type": "admin_note", "excerpt": note.strip()}]
    rel = CompanyRelationship(from_company_id=a.id, to_company_id=b.id, relation_type=relation_type,
                              status="active", origin="admin", evidence=evidence, note=note, created_by=by,
                              reviewed_by=by, reviewed_at=datetime.now(UTC))
    session.add(rel)
    session.commit()
    return rel


def _rel_dict(r: CompanyRelationship, listed: dict[int, dict[str, Any]], names: dict[int, str]) -> dict[str, Any]:
    def side(cid: int) -> dict[str, Any]:
        info = listed.get(cid)
        return {"company_id": cid, "name": names.get(cid), "code": info["code"] if info else None}
    return {"id": r.id, "from": side(r.from_company_id), "to": side(r.to_company_id), "relation_type": r.relation_type,
            "label": REL_TYPES.get(r.relation_type, r.relation_type), "status": r.status, "origin": r.origin,
            "evidence": [dict(e) for e in r.evidence], "note": r.note,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "reviewed_by": r.reviewed_by}


def list_relations(session: Session, *, status: str | None = "suggested", limit: int = 200,
                   company_ids: list[int] | None = None) -> list[dict[str, Any]]:
    q = select(CompanyRelationship).order_by(CompanyRelationship.id.desc()).limit(limit)
    if status:
        q = q.where(CompanyRelationship.status == status)
    if company_ids:
        q = q.where(or_(CompanyRelationship.from_company_id.in_(company_ids),
                        CompanyRelationship.to_company_id.in_(company_ids)))
    rows = list(session.scalars(q))
    ids = {r.from_company_id for r in rows} | {r.to_company_id for r in rows}
    names = dict(session.execute(select(Company.id, Company.name).where(Company.id.in_(ids))).all()) if ids else {}
    listed = _listed_companies(session)
    return [_rel_dict(r, listed, names) for r in rows]


def company_relations(session: Session, company_id: int) -> list[dict[str, Any]]:
    """공개 화면용: 승인된 관계(양방향)."""
    out = []
    for r in list_relations(session, status="active", company_ids=[company_id], limit=100):
        other = r["to"] if r["from"]["company_id"] == company_id else r["from"]
        out.append({"id": r["id"], "other": other, "relation_type": r["relation_type"], "label": r["label"],
                    "direction": "out" if r["from"]["company_id"] == company_id else "in", "evidence": r["evidence"]})
    return out
