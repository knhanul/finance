"""v0.4 ① OpenDART 사업보고서 수집·사업 내용 추출.

흐름: 상장 보통주 기업 → (기업개황 갱신) → 공시검색(사업보고서 A001, 최종본) → 최신 1건 원본 ZIP
→ 원본 보관(storage_objects) → 규칙 기반 항목 추출 → business_reports / business_report_sections.

추출은 **AI 없이** 제목(TITLE) 규칙으로만 한다. 표·문장은 원문 텍스트 그대로 두고 요약·해석하지 않는다.
테마 분류(③)와 AI 해설은 이 추출 결과를 입력으로 쓴다.

⚠ 이 세션에서는 opendart.fss.or.kr 접근이 차단되어 실제 원본 구조를 확인하지 못했다. 파서는 DART 전자공시
   문서 형식(SECTION-n / TITLE / P / TABLE)에 대한 공개 지식 기반이며, 실제 원본으로 검증·보완해야 한다.
   원본 ZIP 을 보관하므로 파서를 고친 뒤 `dart.business_reports_reparse` 로 API 호출 없이 다시 추출할 수 있다.
"""

from __future__ import annotations

import html
import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc, today_kst
from app.db.models import BusinessReport, BusinessReportSection, Company, Stock, StorageObject
from app.providers.base import AuthError, NoDataError, NotConfiguredError, ProviderError, QuotaExceededError

PARSER_VERSION = "br-1"
DS_DOCUMENT = "dart/document"
RECENT_DAYS = 330  # 최신 보고서가 이 기간 안이면 다시 받지 않는다(refresh=True 로 무시)
LOOKBACK_DAYS = 550  # 공시검색 기간
MAX_SECTION_CHARS = 60_000
MAX_FULL_CHARS = 300_000
MAX_FAILURES = 50

# 항목: (키, 표시명, 제목 패턴(공백·번호 제거 후 포함 여부), 범위 business=「사업의 내용」 안 / doc=문서 전체)
SECTION_RULES: list[tuple[str, str, tuple[str, ...], str]] = [
    ("overview", "사업의 개요", ("사업의개요",), "business"),
    ("products", "주요 제품 및 서비스", ("주요제품",), "business"),
    ("raw_materials", "원재료 및 생산설비", ("원재료",), "business"),
    ("sales", "매출 및 수주상황", ("매출",), "business"),
    ("contracts_rnd", "주요 계약 및 연구개발활동", ("주요계약", "연구개발"), "business"),
    ("risk", "위험관리 및 파생거래", ("위험관리", "위험요인", "사업위험"), "business"),
    ("other_reference", "기타 참고사항", ("기타참고사항",), "business"),
    ("affiliates", "계열회사 등에 관한 사항", ("계열회사",), "doc"),
    ("investments", "타법인 출자 현황", ("타법인출자",), "doc"),
]
SECTION_LABELS: dict[str, str] = {
    "business_full": "사업의 내용(전체)",
    **{k: label for k, label, _, _ in SECTION_RULES},
    "new_business": "신규 사업 언급(키워드 추출)",
}
CORE_KEYS = ("overview", "products")
_NEW_BIZ = re.compile(r"신규\s*사업|신사업|신규\s*진출")
_NUMBERING = re.compile(r"^(?:[IVXⅠ-Ⅻ]+\.|\d+(?:-\d+)*\.|[가-하]\.|\(\d+\)|\d+\)|[①-⑳])")


# ── 원본 파싱 ─────────────────────────────────────────────────
@dataclass
class ParsedSection:
    titles: list[str]
    text: str
    truncated: bool


@dataclass
class ParseResult:
    status: str  # parsed | partial | failed
    sections: dict[str, ParsedSection] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _decode(raw: bytes) -> tuple[str, str]:
    head = raw[:300].decode("ascii", errors="ignore")
    m = re.search(r'encoding="([^"]+)"', head, re.I)
    enc = (m.group(1).lower() if m else "utf-8").replace("euc-kr", "cp949").replace("ks_c_5601-1987", "cp949")
    for e in (enc, "utf-8", "cp949"):
        try:
            return raw.decode(e), e
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


def _pick_main(names: list[str], rcept_no: str | None) -> str | None:
    xmls = [n for n in names if n.lower().endswith(".xml")]
    if not xmls:
        return None
    if rcept_no:
        exact = [n for n in xmls if n.rsplit("/", 1)[-1].lower() == f"{rcept_no}.xml"]
        if exact:
            return exact[0]
    plain = [n for n in xmls if "_" not in n.rsplit("/", 1)[-1]]  # 첨부(감사보고서 등)는 {rcept_no}_NNNNN.xml
    return (plain or xmls)[0]


def to_text(fragment: str) -> str:
    """문서 조각 → 읽을 수 있는 텍스트. 표는 셀을 ' | ' 로 이어 한 줄씩 둔다."""
    s = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", "", fragment)
    s = re.sub(r"(?i)</(p|tr|title|table|li|div)>|<br\s*/?>|<pgbrk[^>]*>", "\n", s)
    s = re.sub(r"(?i)</(td|th|te|tu)>", " | ", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&cr;", "\n")
    s = html.unescape(s).replace("\xa0", " ")
    lines = []
    for line in s.split("\n"):
        line = re.sub(r"[ \t\r\f\v]+", " ", line).strip()
        line = re.sub(r"(?:\s*\|\s*)+$", "", line)
        line = re.sub(r"^(?:\|\s*)+", "", line)
        if line and line != "|":
            lines.append(line)
    return "\n".join(lines)


def norm_title(title: str) -> str:
    t = re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", title)))
    prev = None
    while prev != t:
        prev = t
        t = _NUMBERING.sub("", t)
    return t


@dataclass
class _Title:
    start: int  # TITLE 태그 시작
    end: int  # TITLE 닫는 태그 끝
    level: int
    raw: str
    norm: str
    body_end: int = 0


def _titles(doc: str) -> list[_Title]:
    opens = [(m.start(), int(m.group(1))) for m in re.finditer(r"(?i)<SECTION-(\d+)\b", doc)]
    out: list[_Title] = []
    oi = 0
    level = 1
    for m in re.finditer(r"(?is)<TITLE\b[^>]*>(.*?)</TITLE>", doc):
        while oi < len(opens) and opens[oi][0] < m.start():
            level = opens[oi][1]
            oi += 1
        raw = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", m.group(1)))).strip()
        out.append(_Title(m.start(), m.end(), level, raw, norm_title(m.group(1))))
    for i, t in enumerate(out):
        t.body_end = next((o.start for o in out[i + 1:] if o.level <= t.level), len(doc))
    return out


def _cap(text: str, limit: int) -> tuple[str, bool]:
    return (text[:limit], True) if len(text) > limit else (text, False)


def parse_business_document(content: bytes, rcept_no: str | None = None) -> ParseResult:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
        names = zf.namelist()
    except zipfile.BadZipFile:
        return ParseResult("failed", error="ZIP 형식이 아님")
    main = _pick_main(names, rcept_no)
    if main is None:
        return ParseResult("failed", meta={"files": names}, error="XML 파일 없음")
    doc, enc = _decode(zf.read(main))
    meta: dict[str, Any] = {"files": names, "main_file": main, "encoding": enc, "parser_version": PARSER_VERSION}
    titles = _titles(doc)
    meta["title_count"] = len(titles)
    if not titles:
        return ParseResult("failed", meta=meta, error="문서에서 제목(TITLE)을 찾지 못함 — 형식 확인 필요")

    sections: dict[str, ParsedSection] = {}
    biz = next((t for t in titles if t.norm.startswith("사업의내용")), None)
    if biz is not None:
        text, trunc = _cap(to_text(doc[biz.end:biz.body_end]), MAX_FULL_CHARS)
        sections["business_full"] = ParsedSection([biz.raw], text, trunc)
        meta["business_scope"] = "section"
    else:
        meta["business_scope"] = "document"  # 「사업의 내용」을 못 찾으면 문서 전체에서 찾는다

    for key, _label, patterns, scope in SECTION_RULES:
        pool = titles
        if scope == "business" and biz is not None:
            pool = [t for t in titles if biz.end <= t.start < biz.body_end]
        picked: list[_Title] = []
        for t in pool:
            if any(p in t.norm for p in patterns) and not any(p.start <= t.start < p.body_end for p in picked):
                picked.append(t)
        if not picked:
            continue
        parts = [f"[{t.raw}]\n{to_text(doc[t.end:t.body_end])}" for t in picked]
        text, trunc = _cap("\n\n".join(p for p in parts if p.strip()), MAX_SECTION_CHARS)
        sections[key] = ParsedSection([t.raw for t in picked], text, trunc)

    scope_text = sections["business_full"].text if "business_full" in sections else to_text(doc)
    hits = [ln[:500] for ln in scope_text.split("\n") if _NEW_BIZ.search(ln)][:40]
    if hits:
        sections["new_business"] = ParsedSection(["(키워드: 신규사업·신사업·신규 진출)"], "\n".join(hits), False)

    found = [k for k in SECTION_LABELS if k in sections]
    meta["missing"] = [k for k, *_ in SECTION_RULES if k not in sections]
    if all(k in sections for k in CORE_KEYS):
        status = "parsed"
    elif sections:
        status = "partial"
    else:
        return ParseResult("failed", meta=meta, error="추출된 항목 없음 — 형식 확인 필요")
    meta["found"] = found
    return ParseResult(status, sections, meta)


# ── 저장 ──────────────────────────────────────────────────────
_PERIOD = re.compile(r"\((\d{4})\.(\d{1,2})\)")


def period_end_from_name(name: str) -> date | None:
    m = _PERIOD.search(name or "")
    if not m:
        return None
    y, mo = int(m.group(1)), int(m.group(2))
    if not 1 <= mo <= 12:
        return None
    nxt = date(y + (mo == 12), mo % 12 + 1, 1)
    return nxt - timedelta(days=1)


def store_parsed(session: Session, report: BusinessReport, content: bytes) -> ParseResult:
    res = parse_business_document(content, report.rcept_no)
    session.execute(delete(BusinessReportSection).where(BusinessReportSection.report_id == report.id))
    for key, sec in res.sections.items():
        session.add(BusinessReportSection(report_id=report.id, section_key=key, source_titles=sec.titles,
                                          text=sec.text, char_count=len(sec.text), truncated=sec.truncated))
    report.status = res.status
    report.parser_version = PARSER_VERSION
    report.sections_found = list(res.meta.get("found") or [])
    report.meta = res.meta
    report.error = res.error
    report.parsed_at = now_utc()
    return res


def report_universe(session: Session, *, codes: list[str] | None = None, limit: int | None = None
                    ) -> list[tuple[Company, Stock]]:
    """DART 고유번호가 연결된 상장 보통주 기업(기업당 대표 종목 1개)."""
    q = (select(Company, Stock).join(Stock, Stock.company_id == Company.id)
         .where(Company.dart_corp_code.is_not(None), Stock.status == "listed", Stock.security_type == "stock")
         .order_by(Stock.short_code))
    if codes:
        q = q.where(Stock.short_code.in_(codes))
    seen: set[int] = set()
    out: list[tuple[Company, Stock]] = []
    for comp, st in session.execute(q):
        if comp.id in seen:
            continue
        seen.add(comp.id)
        out.append((comp, st))
        if limit and len(out) >= limit:
            break
    return out


_PROFILE_FIELDS = ("corp_name", "corp_name_eng", "stock_name", "stock_code", "ceo_nm", "corp_cls", "jurir_no",
                   "bizr_no", "adres", "hm_url", "ir_url", "phn_no", "induty_code", "est_dt", "acc_mt")


def apply_company_profile(comp: Company, data: dict[str, Any]) -> None:
    comp.profile = {**(comp.profile or {}), "dart": {k: data.get(k) for k in _PROFILE_FIELDS if data.get(k)}}
    comp.ceo_name = data.get("ceo_nm") or comp.ceo_name
    comp.corp_cls = data.get("corp_cls") or comp.corp_cls
    comp.induty_code = data.get("induty_code") or comp.induty_code
    comp.acc_month = data.get("acc_mt") or comp.acc_month
    comp.homepage = data.get("hm_url") or comp.homepage
    comp.bizr_no = data.get("bizr_no") or comp.bizr_no
    comp.crno = comp.crno or data.get("jurir_no") or None
    est = str(data.get("est_dt") or "")
    if len(est) == 8 and est.isdigit():
        try:
            comp.est_date = datetime.strptime(est, "%Y%m%d").date()
        except ValueError:
            pass


def _latest_report(session: Session, company_id: int) -> BusinessReport | None:
    return session.scalar(select(BusinessReport).where(BusinessReport.company_id == company_id)
                          .order_by(BusinessReport.rcept_date.desc()).limit(1))


def collect_business_reports(session: Session, provider, *, codes: list[str] | None = None,
                             limit: int | None = None, refresh: bool = False, with_company: bool = True,
                             today: date | None = None) -> dict[str, Any]:
    today = today or today_kst()
    targets = report_universe(session, codes=codes, limit=limit)
    stats: dict[str, Any] = {"targets": len(targets), "fetched": 0, "parsed": 0, "partial": 0, "failed_parse": 0,
                             "skipped_recent": 0, "skipped_existing": 0, "no_report": 0, "company_updated": 0,
                             "errors": 0, "failures": []}

    def fail(st: Stock, e: Exception) -> None:
        stats["errors"] += 1
        if len(stats["failures"]) < MAX_FAILURES:
            stats["failures"].append({"code": st.short_code, "type": type(e).__name__, "message": str(e)[:200]})

    for comp, st in targets:
        last = _latest_report(session, comp.id)
        if not refresh and last and last.status in ("parsed", "partial") \
                and last.rcept_date >= today - timedelta(days=RECENT_DAYS):
            stats["skipped_recent"] += 1
            continue
        try:
            if with_company:
                try:
                    apply_company_profile(comp, provider.company(comp.dart_corp_code))
                    stats["company_updated"] += 1
                except NoDataError:
                    pass
            try:
                found = provider.business_reports(comp.dart_corp_code, today - timedelta(days=LOOKBACK_DAYS), today)
            except NoDataError:
                found = []
            found = [r for r in found if r.get("rcept_no") and r.get("rcept_dt")]
            if not found:
                stats["no_report"] += 1
                session.commit()
                continue
            item = max(found, key=lambda r: (str(r["rcept_dt"]), str(r["rcept_no"])))
            rcept_no = str(item["rcept_no"])
            existing = session.scalar(select(BusinessReport).where(BusinessReport.rcept_no == rcept_no))
            if existing and existing.status in ("parsed", "partial") and not refresh:
                stats["skipped_existing"] += 1
                session.commit()
                continue
            rdate = datetime.strptime(str(item["rcept_dt"]), "%Y%m%d").date()
            content, sid = provider.document(rcept_no, as_of=rdate)
            stats["fetched"] += 1
            rep = existing or BusinessReport(company_id=comp.id, corp_code=comp.dart_corp_code, rcept_no=rcept_no)
            rep.report_name = str(item.get("report_nm") or "사업보고서").strip()[:300]
            rep.period_end = period_end_from_name(rep.report_name)
            rep.rcept_date = rdate
            rep.storage_object_id = sid if sid is not None else rep.storage_object_id
            rep.fetched_at = now_utc()
            if existing is None:
                session.add(rep)
            session.flush()
            res = store_parsed(session, rep, content)
            stats[{"parsed": "parsed", "partial": "partial"}.get(res.status, "failed_parse")] += 1
            session.commit()
        except (AuthError, NotConfiguredError):
            session.rollback()
            raise  # 키 문제는 모든 기업에서 실패하므로 즉시 중단
        except QuotaExceededError as e:
            session.rollback()
            fail(st, e)
            stats["stopped"] = "quota"  # 일 호출 한도 — 다음 실행에서 남은 기업부터 이어진다(최근 보고서는 건너뜀)
            break
        except (ProviderError, ValueError) as e:
            session.rollback()
            fail(st, e)
    return stats


def reparse_reports(session: Session, read_raw: Callable[[str], bytes], *, ids: list[int] | None = None,
                    only_outdated: bool = True) -> dict[str, Any]:
    """보관된 원본으로 다시 추출(API 호출 없음). 파서를 고친 뒤 사용."""
    q = select(BusinessReport, StorageObject).join(StorageObject,
                                                   StorageObject.id == BusinessReport.storage_object_id)
    if ids:
        q = q.where(BusinessReport.id.in_(ids))
    elif only_outdated:
        q = q.where((BusinessReport.parser_version.is_(None)) | (BusinessReport.parser_version != PARSER_VERSION)
                    | (BusinessReport.status == "failed"))
    stats = {"reparsed": 0, "parsed": 0, "partial": 0, "failed": 0, "missing_raw": 0}
    for rep, obj in session.execute(q).all():
        try:
            content = read_raw(obj.relative_path)
        except OSError:
            stats["missing_raw"] += 1
            continue
        res = store_parsed(session, rep, content)
        stats["reparsed"] += 1
        stats[res.status] += 1
        session.commit()
    return stats


# ── 조회 ──────────────────────────────────────────────────────
def coverage(session: Session) -> dict[str, Any]:
    universe = len(report_universe(session))
    latest = (select(BusinessReport.company_id, func.max(BusinessReport.rcept_date).label("d"))
              .group_by(BusinessReport.company_id).subquery())
    rows = session.execute(select(BusinessReport.status, func.count()).join(
        latest, (latest.c.company_id == BusinessReport.company_id) & (latest.c.d == BusinessReport.rcept_date))
        .group_by(BusinessReport.status)).all()
    by_status = {s: n for s, n in rows}
    sec_rows = session.execute(select(BusinessReportSection.section_key, func.count())
                               .group_by(BusinessReportSection.section_key)).all()
    total_reports = session.scalar(select(func.count()).select_from(BusinessReport)) or 0
    return {"universe": universe, "companies_with_report": sum(by_status.values()), "by_status": by_status,
            "total_reports": total_reports, "section_counts": {k: n for k, n in sec_rows},
            "section_labels": SECTION_LABELS, "parser_version": PARSER_VERSION,
            "outdated": session.scalar(select(func.count()).select_from(BusinessReport).where(
                (BusinessReport.parser_version.is_(None)) | (BusinessReport.parser_version != PARSER_VERSION))) or 0,
            "last_fetched_at": session.scalar(select(func.max(BusinessReport.fetched_at)))}


def _stock_for(session: Session, company_id: int) -> Stock | None:
    return session.scalar(select(Stock).where(Stock.company_id == company_id, Stock.status == "listed")
                          .order_by(Stock.security_type != "stock", Stock.short_code).limit(1))


def list_reports(session: Session, *, q: str | None = None, status: str | None = None, limit: int = 50,
                 offset: int = 0) -> dict[str, Any]:
    base = select(BusinessReport, Company).join(Company, Company.id == BusinessReport.company_id)
    if status:
        base = base.where(BusinessReport.status == status)
    if q:
        sub = select(Stock.company_id).where(Stock.short_code == q.strip())
        base = base.where(Company.name.ilike(f"%{q.strip()}%") | Company.id.in_(sub))
    total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = session.execute(base.order_by(BusinessReport.rcept_date.desc(), BusinessReport.id.desc())
                           .limit(limit).offset(offset)).all()
    items = []
    for rep, comp in rows:
        st = _stock_for(session, comp.id)
        items.append({"id": rep.id, "company": comp.name, "code": st.short_code if st else None,
                      "market": st.market if st else None, "report_name": rep.report_name,
                      "period_end": rep.period_end, "rcept_no": rep.rcept_no, "rcept_date": rep.rcept_date,
                      "status": rep.status, "sections_found": rep.sections_found, "error": rep.error,
                      "parser_version": rep.parser_version})
    return {"total": total, "items": items}


def report_detail(session: Session, report_id: int) -> dict[str, Any] | None:
    rep = session.get(BusinessReport, report_id)
    if rep is None:
        return None
    comp = session.get(Company, rep.company_id)
    st = _stock_for(session, rep.company_id)
    secs = {s.section_key: s for s in session.scalars(
        select(BusinessReportSection).where(BusinessReportSection.report_id == rep.id))}
    order = list(SECTION_LABELS)
    sections = [{"key": k, "label": SECTION_LABELS[k], "titles": secs[k].source_titles, "text": secs[k].text,
                 "char_count": secs[k].char_count, "truncated": secs[k].truncated}
                for k in order if k in secs]
    missing = [{"key": k, "label": SECTION_LABELS[k]} for k in order if k not in secs and k != "business_full"]
    return {"id": rep.id, "company": comp.name if comp else None, "code": st.short_code if st else None,
            "corp_code": rep.corp_code, "induty_code": comp.induty_code if comp else None,
            "report_name": rep.report_name, "period_end": rep.period_end, "rcept_no": rep.rcept_no,
            "rcept_date": rep.rcept_date, "status": rep.status, "parser_version": rep.parser_version,
            "error": rep.error, "meta": rep.meta,
            "source_url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rep.rcept_no}",
            "sections": sections, "missing": missing}
