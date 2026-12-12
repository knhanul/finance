"""v0.4 ③ 테마 자동 분류 — 규칙(키워드 일치) 제안 + AI 분류 제안 → 관리자 승인 후에만 연결.

규칙 제안
- 테마 키워드를 사업보고서 추출 항목에서 찾는다. 항목 가중치: 사업의 개요·주요 제품 3, 매출 2, 신규 사업 언급 2,
  원재료·계약/연구개발·기타 1. 키워드당 항목별 최대 5회까지 센다.
- 키워드 일치 점수 = Σ(항목 가중치 × 일치 횟수). **관련성 점수가 아니다**(관리자가 승인할 때 따로 정함).
- 핵심 항목(개요·제품·매출) 일치 2회 이상 → '직접 사업 관련' 제안, 아니면 신규 사업 언급 일치 → '신규 사업 추진' 제안.
- 같은 종목에 하위 테마가 일치하면 상위 테마 제안은 뺀다(가장 구체적인 테마만).
- 근거 문장은 원문 줄을 그대로 잘라 쓰므로 항상 원문에 있다.

AI 제안(theme-classification 작업): 응답의 근거 문장을 요청에 보낸 원문과 대조해 통과한 항목만 제안으로 저장한다.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import (
    AiJob,
    BusinessReport,
    BusinessReportSection,
    Company,
    Stock,
    Theme,
    ThemeCandidate,
    ThemeLinkSuggestion,
    ThemeStock,
)
from app.services import themes as th

SECTION_WEIGHTS = {"overview": 3, "products": 3, "sales": 2, "new_business": 2, "raw_materials": 1,
                   "contracts_rnd": 1, "other_reference": 1}
CORE = ("overview", "products", "sales")
MAX_COUNT = 5
MAX_QUOTES = 3
QUOTE_LEN = 300
AI_SECTION_CHARS = 4000
AI_SECTIONS = ("overview", "products", "sales", "new_business", "contracts_rnd", "raw_materials")


def keyword_pattern(kw: str) -> re.Pattern[str]:
    kw = kw.strip()
    if re.fullmatch(r"[A-Za-z0-9]{1,5}", kw):  # 짧은 영문 약어는 단어 경계(AI ≠ AIR, HBM = HBM3E)
        return re.compile(rf"(?<![A-Za-z0-9]){re.escape(kw)}(?![A-Za-z])", re.IGNORECASE)
    parts = [re.escape(p) for p in kw.split()]
    return re.compile(r"\s*".join(parts), re.IGNORECASE)  # '반도체 장비' = '반도체장비'


def _latest_reports(session: Session, codes: list[str] | None = None, limit: int | None = None
                    ) -> list[tuple[BusinessReport, Stock]]:
    latest = (select(BusinessReport.company_id, func.max(BusinessReport.rcept_date).label("d"))
              .group_by(BusinessReport.company_id).subquery())
    q = (select(BusinessReport, Stock)
         .join(latest, (latest.c.company_id == BusinessReport.company_id) & (latest.c.d == BusinessReport.rcept_date))
         .join(Stock, Stock.company_id == BusinessReport.company_id)
         .where(BusinessReport.status.in_(("parsed", "partial")), Stock.status == "listed",
                Stock.security_type == "stock")
         .order_by(Stock.short_code))
    if codes:
        q = q.where(Stock.short_code.in_(codes))
    out, seen = [], set()
    for rep, st in session.execute(q):
        if rep.id in seen:
            continue
        seen.add(rep.id)
        out.append((rep, st))
        if limit and len(out) >= limit:
            break
    return out


def _quote(line: str, m: re.Match[str]) -> str:
    if len(line) <= QUOTE_LEN:
        return line
    start = max(0, min(m.start() - QUOTE_LEN // 3, len(line) - QUOTE_LEN))
    return line[start:start + QUOTE_LEN].strip()


def match_report(sections: dict[str, str], keywords: list[str]) -> dict[str, Any] | None:
    pats = [(k, keyword_pattern(k)) for k in keywords if k.strip()]
    if not pats:
        return None
    hits: dict[str, int] = defaultdict(int)
    matched_kw: set[str] = set()
    quotes: list[dict[str, Any]] = []
    for key in sorted(SECTION_WEIGHTS, key=lambda k: -SECTION_WEIGHTS[k]):
        text = sections.get(key)
        if not text:
            continue
        for kw, pat in pats:
            n = len(pat.findall(text))
            if n:
                hits[key] += min(n, MAX_COUNT)
                matched_kw.add(kw)
        if hits.get(key) and len(quotes) < MAX_QUOTES:
            for line in text.split("\n"):
                if line.startswith("[") and line.endswith("]"):
                    continue  # 제목 줄은 근거로 쓰지 않는다
                m = next((mm for _, p in pats if (mm := p.search(line))), None)
                if m:
                    quotes.append({"section_key": key, "quote": _quote(line, m)})
                    if len(quotes) >= MAX_QUOTES or sum(q["section_key"] == key for q in quotes) >= 2:
                        break
    if not hits:
        return None
    core = sum(hits.get(k, 0) for k in CORE)
    if core >= 2:
        relation = "direct"
    elif hits.get("new_business"):
        relation = "new_business"
    else:
        return None
    score = float(sum(SECTION_WEIGHTS[k] * n for k, n in hits.items()))
    return {"relation_type": relation, "score": score, "hits": dict(hits), "keywords": sorted(matched_kw),
            "quotes": quotes}


def _ancestors(themes: dict[int, Theme]) -> dict[int, set[int]]:
    out: dict[int, set[int]] = {}
    for t in themes.values():
        acc, p = set(), t.parent_id
        while p and p in themes and p not in acc:
            acc.add(p)
            p = themes[p].parent_id
        out[t.id] = acc
    return out


def rule_classify(session: Session, *, codes: list[str] | None = None, limit: int | None = None) -> dict[str, Any]:
    themes = {t.id: t for t in session.scalars(select(Theme).where(Theme.status.in_(("active", "candidate"))))}
    usable = {tid: t for tid, t in themes.items() if t.keywords}
    anc = _ancestors(themes)
    reports = _latest_reports(session, codes, limit)
    stats = {"reports": len(reports), "themes": len(usable), "created": 0, "updated": 0, "skipped_linked": 0,
             "skipped_rejected": 0}
    for rep, st in reports:
        secs = {s.section_key: s.text for s in session.scalars(
            select(BusinessReportSection).where(BusinessReportSection.report_id == rep.id))}
        found = {tid: m for tid, t in usable.items() if (m := match_report(secs, t.keywords))}
        # 하위 테마가 일치하면 상위 테마 제안은 뺀다
        for tid in list(found):
            if any(tid in anc.get(other, set()) for other in found if other != tid):
                found.pop(tid)
        linked = set(session.scalars(select(ThemeStock.theme_id).where(ThemeStock.stock_id == st.id,
                                                                       ThemeStock.status == "active")))
        for tid, m in found.items():
            if tid in linked:
                stats["skipped_linked"] += 1
                continue
            rejected = session.scalar(select(ThemeLinkSuggestion.id).where(
                ThemeLinkSuggestion.theme_id == tid, ThemeLinkSuggestion.stock_id == st.id,
                ThemeLinkSuggestion.rcept_no == rep.rcept_no, ThemeLinkSuggestion.status == "rejected"))
            if rejected:
                stats["skipped_rejected"] += 1
                continue
            sug = session.scalar(select(ThemeLinkSuggestion).where(
                ThemeLinkSuggestion.theme_id == tid, ThemeLinkSuggestion.stock_id == st.id,
                ThemeLinkSuggestion.source == "rule", ThemeLinkSuggestion.status == "pending"))
            if sug is None:
                sug = ThemeLinkSuggestion(theme_id=tid, stock_id=st.id, source="rule")
                session.add(sug)
                stats["created"] += 1
            else:
                stats["updated"] += 1
            sug.relation_type = m["relation_type"]
            sug.match_score = m["score"]
            sug.evidence = [{"report_id": rep.id, **q} for q in m["quotes"]]
            sug.reason = f"키워드 일치: {', '.join(m['keywords'])} (항목별 {m['hits']})"
            sug.rcept_no = rep.rcept_no
        session.commit()
    return stats


# ── 검토 ──────────────────────────────────────────────────────
def accept_suggestion(session: Session, sug: ThemeLinkSuggestion, *, relation_type: str | None = None,
                      relevance_score: int | None = None, rationale: str | None = None,
                      by: str | None = None) -> dict[str, Any]:
    if sug.status != "pending":
        raise th.ThemeError(f"이미 처리된 제안입니다({sug.status})")
    theme, stock = session.get(Theme, sug.theme_id), session.get(Stock, sug.stock_id)
    th.link_stock(session, theme, stock, relation_type=relation_type or sug.relation_type,  # type: ignore[arg-type]
                  relevance_score=relevance_score, rationale=rationale or sug.reason,
                  origin=sug.source, reason=f"제안 #{sug.id} 승인({sug.source})", by=by)
    added, failed = 0, 0
    for ev in sug.evidence or []:
        try:
            th.add_evidence(session, theme, stock, source_type="business_report",  # type: ignore[arg-type]
                            excerpt=ev["quote"], report_id=ev.get("report_id"), section_key=ev.get("section_key"),
                            by=by)
            added += 1
        except (th.ThemeError, LookupError, KeyError):
            failed += 1
    sug.status, sug.reviewed_by, sug.reviewed_at = "accepted", by, now_utc()
    for other in session.scalars(select(ThemeLinkSuggestion).where(
            ThemeLinkSuggestion.theme_id == sug.theme_id, ThemeLinkSuggestion.stock_id == sug.stock_id,
            ThemeLinkSuggestion.status == "pending", ThemeLinkSuggestion.id != sug.id)):
        other.status = "superseded"
    return {"evidence_added": added, "evidence_failed": failed}


def reject_suggestion(session: Session, sug: ThemeLinkSuggestion, *, note: str | None = None,
                      by: str | None = None) -> None:
    if sug.status != "pending":
        raise th.ThemeError(f"이미 처리된 제안입니다({sug.status})")
    sug.status, sug.reviewed_by, sug.reviewed_at = "rejected", by, now_utc()
    sug.review_note = (note or "").strip() or None


def list_suggestions(session: Session, *, status: str = "pending", source: str | None = None,
                     theme_id: int | None = None, q: str | None = None, limit: int = 50, offset: int = 0
                     ) -> dict[str, Any]:
    base = (select(ThemeLinkSuggestion, Theme, Stock).join(Theme, Theme.id == ThemeLinkSuggestion.theme_id)
            .join(Stock, Stock.id == ThemeLinkSuggestion.stock_id).where(ThemeLinkSuggestion.status == status))
    if source:
        base = base.where(ThemeLinkSuggestion.source == source)
    if theme_id:
        base = base.where(ThemeLinkSuggestion.theme_id == theme_id)
    if q:
        base = base.where(Stock.name.ilike(f"%{q.strip()}%") | (Stock.short_code == q.strip())
                          | Theme.name.ilike(f"%{q.strip()}%"))
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    counts = dict(session.execute(select(ThemeLinkSuggestion.source, func.count()).where(
        ThemeLinkSuggestion.status == "pending").group_by(ThemeLinkSuggestion.source)).all())
    rows = session.execute(base.order_by(ThemeLinkSuggestion.match_score.desc().nulls_last(),
                                         ThemeLinkSuggestion.id.desc()).limit(limit).offset(offset)).all()
    return {"total": total, "pending_by_source": counts, "items": [
        {"id": s.id, "source": s.source, "relation_type": s.relation_type, "match_score": s.match_score,
         "ai_confidence": s.ai_confidence, "evidence": s.evidence, "reason": s.reason, "rcept_no": s.rcept_no,
         "status": s.status, "created_at": s.created_at, "review_note": s.review_note,
         "theme": {"id": t.id, "name": t.name, "level": t.level, "slug": t.slug},
         "stock": {"code": st.short_code, "name": st.name, "market": st.market}} for s, t, st in rows]}


# ── AI 분류 ───────────────────────────────────────────────────
AI_JOB = "theme-classification"


def theme_catalog(session: Session) -> list[dict[str, Any]]:
    themes = {t.id: t for t in session.scalars(select(Theme).where(Theme.status.in_(("active", "candidate")))
                                               .order_by(Theme.level, Theme.name))}
    out = []
    for t in themes.values():
        path, p = [], t.parent_id
        while p and p in themes:
            path.insert(0, themes[p].name)
            p = themes[p].parent_id
        out.append({"slug": t.slug, "name": t.name, "level": t.level, "path": " › ".join(path) or None,
                    "keywords": t.keywords[:10]})
    return out


def report_payload(session: Session, rep: BusinessReport) -> dict[str, str]:
    secs = {s.section_key: s.text for s in session.scalars(
        select(BusinessReportSection).where(BusinessReportSection.report_id == rep.id,
                                            BusinessReportSection.section_key.in_(AI_SECTIONS)))}
    return {k: secs[k][:AI_SECTION_CHARS] for k in AI_SECTIONS if k in secs}


def enqueue_ai_classification(session: Session, *, limit: int = 20, codes: list[str] | None = None,
                              by: str = "scheduler") -> dict[str, Any]:
    from app.ai import jobs as ai_jobs
    from app.ai.licenses import LicenseBlockedError

    if not 1 <= limit <= 500:
        raise ValueError("limit 는 1~500")
    stats: dict[str, Any] = {"created": 0, "skipped_done": 0, "job_ids": []}
    for rep, _st in _latest_reports(session, codes):
        if stats["created"] >= limit:
            break
        done = session.scalar(select(AiJob.id).where(AiJob.dedupe_key == f"{AI_JOB}:{rep.rcept_no}",
                                                     AiJob.status.in_(("queued", "leased", "completed"))))
        if done:
            stats["skipped_done"] += 1
            continue
        try:
            job = ai_jobs.create_ai_job(session, AI_JOB, rep.rcept_date, subject=rep.rcept_no, created_by=by,
                                        priority=70)
        except LicenseBlockedError as e:
            stats["blocked"] = str(e)
            break
        stats["created"] += 1
        stats["job_ids"].append(job.id)
    return stats


def apply_ai_classification(session: Session, job: AiJob, cleaned: dict[str, Any]) -> dict[str, int]:
    req = job.request_json
    subj = req["subject"]
    rep = session.scalar(select(BusinessReport).where(BusinessReport.rcept_no == subj["rcept_no"]))
    stock = session.scalar(select(Stock).where(Stock.short_code == subj["code"]))
    if rep is None or stock is None:
        return {"suggestions": 0, "candidates": 0}
    slugs = {t.slug: t for t in session.scalars(select(Theme).where(Theme.slug.in_(
        [c["theme_slug"] for c in cleaned["classifications"]] or [""])))}
    linked = set(session.scalars(select(ThemeStock.theme_id).where(ThemeStock.stock_id == stock.id,
                                                                   ThemeStock.status == "active")))
    n_sug = 0
    for c in cleaned["classifications"]:
        t = slugs.get(c["theme_slug"])
        if t is None or t.id in linked:
            continue
        session.add(ThemeLinkSuggestion(theme_id=t.id, stock_id=stock.id, source="ai", relation_type=c["relation_type"],
                                        ai_confidence=c["confidence"], reason=c["reason"], rcept_no=rep.rcept_no,
                                        ai_job_id=job.id,
                                        evidence=[{"report_id": rep.id, **e} for e in c["evidence"]]))
        n_sug += 1
    n_cand = 0
    for p in cleaned["proposals"]:
        parent = session.scalar(select(Theme).where(Theme.slug == p["parent_slug"])) if p.get("parent_slug") else None
        session.add(ThemeCandidate(source="ai_report", detected_date=rep.rcept_date, name=p["name"],
                                   description=p["reason"], parent_theme_id=parent.id if parent else None,
                                   keywords=th._clean_list(p.get("keywords")), ai_job_id=job.id,
                                   members=[{"stock_id": stock.id, "code": stock.short_code, "name": stock.name}],
                                   evidence=[{"report_id": rep.id, "code": stock.short_code, **e}
                                             for e in p["evidence"]],
                                   signature=f"ai:{rep.rcept_no}:{p['name']}"[:200]))
        n_cand += 1
    return {"suggestions": n_sug, "candidates": n_cand}


def company_for(session: Session, rep: BusinessReport) -> Company | None:
    return session.get(Company, rep.company_id)
