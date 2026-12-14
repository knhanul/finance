"""구조화 응답 작업(기사가 아닌 제안 데이터)의 검증과 반영.

- theme-classification: 테마 분류 제안 → theme_link_suggestions(검토 대기), 신규 테마 제안 → theme_candidates
- theme-discovery: 신규 테마 후보의 공통점 조사 → theme_candidates.ai_result

공통 원칙: 응답의 근거 문장은 **요청에 보낸 원문에 실제로 있어야** 하고(공백만 정리해 대조), 목록 밖의 테마·종목을
만들 수 없다. 통과하지 못한 항목은 버리고 오류로 남긴다. 반영 결과는 언제나 '검토 대기'이며 자동 연결·자동 승인은 없다.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.ai.validate import (
    CODE_RE,
    FORBIDDEN,
    INJECTION_TRACES,
    extract_json,
    key_numbers,
    numbers_in,
    unmatched_numbers,
)
from app.db.models import AiJob
from app.services.themes import RELATION_TYPES

CONFIDENCE = ("low", "medium", "high")
LIKELY = ("yes", "no", "unclear")


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def _str(v: Any, limit: int) -> str:
    return str(v).strip()[:limit] if isinstance(v, str | int | float) else ""


class _Check:
    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []
        self.warnings: list[dict[str, Any]] = []

    def err(self, code: str, message: str) -> None:
        self.errors.append({"code": code, "message": message})

    def warn(self, code: str, message: str) -> None:
        self.warnings.append({"code": code, "message": message})

    def bad_words(self, where: str, text: str) -> bool:
        hits = [w for w in FORBIDDEN if w in text]
        inj = [w for w in INJECTION_TRACES if w in text.lower()]
        if hits:
            self.err("forbidden_expression", f"{where}: 투자 권유·수익 보장 표현 {hits}")
        if inj:
            self.err("prompt_injection_trace", f"{where}: 지시문 흔적 {inj}")
        return bool(hits or inj)


def _head(raw: str, request: dict[str, Any], ck: _Check) -> tuple[dict[str, Any] | None, str | None]:
    obj = extract_json(raw)
    if obj is None:
        ck.err("json_parse", "응답에서 JSON 객체를 찾지 못함")
        return None, "parse"
    if str(obj.get("job_id")) != str(request.get("job_id")):
        ck.err("job_id_mismatch", "job_id 불일치")
    if obj.get("analysis_type") != request.get("analysis_type"):
        ck.err("analysis_type_mismatch", "analysis_type 불일치")
    if obj.get("data_as_of") != request.get("data_as_of"):
        ck.err("data_as_of_mismatch", "데이터 기준시각 불일치")
    return obj, None


def _quotes(items: Any, sections: dict[str, str], where: str, ck: _Check, *, limit: int = 3) -> list[dict[str, str]]:
    out = []
    for e in (items if isinstance(items, list) else [])[:limit]:
        if not isinstance(e, dict):
            continue
        key, quote = _str(e.get("section_key"), 40), _squash(_str(e.get("quote"), 400))
        if len(quote) < 5:
            ck.err("short_quote", f"{where}: 근거 문장이 너무 짧음")
        elif key not in sections:
            ck.err("unknown_section", f"{where}: 요청에 없는 항목 {key!r}")
        elif quote not in _squash(sections[key]):
            ck.err("quote_not_in_source", f"{where}: 근거 문장이 원문에 없음")
        else:
            out.append({"section_key": key, "quote": quote})
    return out


# ── theme-classification ─────────────────────────────────────
def validate_classification(raw: str, request: dict[str, Any]
                            ) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    ck = _Check()
    cleaned: dict[str, Any] = {"classifications": [], "proposals": [], "uncertainties": []}
    obj, stage = _head(raw, request, ck)
    if obj is None:
        return None, {"passed": False, "stage": stage, "errors": ck.errors, "warnings": ck.warnings}, cleaned
    cls, props = obj.get("classifications"), obj.get("new_theme_proposals", [])
    if not isinstance(cls, list) or not isinstance(props, list):
        ck.err("schema", "classifications·new_theme_proposals 는 배열이어야 함")
        return obj, {"passed": False, "stage": "schema", "errors": ck.errors, "warnings": ck.warnings}, cleaned
    if ck.errors:  # 식별자 불일치면 내용 전체를 쓰지 않는다
        return obj, {"passed": False, "stage": "content", "errors": ck.errors, "warnings": ck.warnings}, cleaned
    sections = request.get("report_sections") or {}
    catalog = {t["slug"]: t for t in request.get("theme_catalog") or []}
    names = {t["name"].lower() for t in catalog.values()}
    seen: set[str] = set()
    for i, c in enumerate(cls[:15]):
        where = f"classifications[{i}]"
        if not isinstance(c, dict):
            ck.err("schema", f"{where}: 객체가 아님")
            continue
        slug, rel, conf = _str(c.get("theme_slug"), 80), _str(c.get("relation_type"), 24), _str(c.get("confidence"), 8)
        reason = _str(c.get("reason"), 500)
        if slug not in catalog:
            ck.err("unknown_theme", f"{where}: 목록에 없는 테마 {slug!r}")
            continue
        if slug in seen:
            continue
        if rel not in RELATION_TYPES:
            ck.err("bad_relation", f"{where}: 관계 유형 오류 {rel!r}")
            continue
        if conf not in CONFIDENCE:
            ck.err("bad_confidence", f"{where}: confidence 는 low·medium·high")
            continue
        if ck.bad_words(where, reason):
            continue
        quotes = _quotes(c.get("evidence"), sections, where, ck)
        if rel in ("direct", "indirect", "new_business") and not quotes:
            ck.err("no_evidence", f"{where}: 사업 관련 분류에는 원문 근거가 필요함")
            continue
        seen.add(slug)
        cleaned["classifications"].append({"theme_slug": slug, "relation_type": rel, "confidence": conf,
                                           "reason": reason, "evidence": quotes})
    for i, p in enumerate(props[:3]):
        where = f"new_theme_proposals[{i}]"
        if not isinstance(p, dict):
            continue
        name, reason = _str(p.get("name"), 40), _str(p.get("reason"), 500)
        if len(name) < 2:
            ck.err("bad_name", f"{where}: 이름이 비어 있음")
            continue
        if name.lower() in names:
            ck.warn("existing_theme", f"{where}: 이미 있는 테마 이름 {name!r} — 제외")
            continue
        if ck.bad_words(where, name + " " + reason):
            continue
        quotes = _quotes(p.get("evidence"), sections, where, ck)
        if not quotes:
            ck.err("no_evidence", f"{where}: 신규 테마 제안에는 원문 근거가 필요함")
            continue
        parent = _str(p.get("parent_slug"), 80) or None
        if parent and parent not in catalog:
            ck.warn("unknown_parent", f"{where}: 목록에 없는 상위 테마 {parent!r} — 무시")
            parent = None
        kws = [_str(k, 40) for k in (p.get("keywords") or [])[:10] if _str(k, 40)]
        cleaned["proposals"].append({"name": name, "parent_slug": parent, "keywords": kws, "reason": reason,
                                     "evidence": quotes})
    cleaned["uncertainties"] = [_str(u, 300) for u in (obj.get("uncertainties") or [])[:10] if _str(u, 300)]
    return obj, {"passed": not ck.errors, "stage": "content", "errors": ck.errors, "warnings": ck.warnings,
                 "accepted": {"classifications": len(cleaned["classifications"]),
                              "proposals": len(cleaned["proposals"])}}, cleaned


# ── theme-discovery ──────────────────────────────────────────
def validate_discovery(raw: str, request: dict[str, Any]
                       ) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    ck = _Check()
    cleaned: dict[str, Any] = {}
    obj, stage = _head(raw, request, ck)
    if obj is None:
        return None, {"passed": False, "stage": stage, "errors": ck.errors, "warnings": ck.warnings}, cleaned
    likely = obj.get("is_theme_likely")
    if likely not in LIKELY or not isinstance(obj.get("common_points", []), list):
        ck.err("schema", "is_theme_likely(yes·no·unclear)·common_points(배열) 형식 오류")
        return obj, {"passed": False, "stage": "schema", "errors": ck.errors, "warnings": ck.warnings}, cleaned
    if ck.errors:
        return obj, {"passed": False, "stage": "content", "errors": ck.errors, "warnings": ck.warnings}, cleaned
    members = {m["code"] for m in (request.get("metrics") or {}).get("members", [])}
    summaries = request.get("business_summaries") or {}
    catalog = {t["slug"] for t in request.get("theme_catalog") or []}
    allowed_nums = numbers_in(request)
    periods = key_numbers(request)
    points = []
    for i, cp in enumerate((obj.get("common_points") or [])[:8]):
        where = f"common_points[{i}]"
        if not isinstance(cp, dict):
            continue
        text = _str(cp.get("text"), 600)
        if not text or ck.bad_words(where, text):
            continue
        evs, ev_titles = [], []
        for e in (cp.get("evidence") or [])[:4]:
            if not isinstance(e, dict):
                continue
            if e.get("type") == "business_report":
                code = _str(e.get("code"), 6)
                got = _quotes([e], summaries.get(code, {}), f"{where}({code})", ck, limit=1)
                if code not in members:
                    ck.err("unknown_member", f"{where}: 후보에 없는 종목 {code}")
                elif got:
                    evs.append({"type": "business_report", "code": code, **got[0]})
            elif e.get("type") == "web":
                url = _str(e.get("url"), 500)
                if not url.startswith(("http://", "https://")):
                    ck.err("bad_url", f"{where}: 근거 URL 형식 오류")
                    continue
                title = _str(e.get("title"), 300)
                ev_titles.append(title)
                evs.append({"type": "web", "url": url, "title": title or None,
                            "published_at": _str(e.get("published_at"), 40) or None})
        if not evs:
            ck.err("no_evidence", f"{where}: 근거 없는 공통점 — uncertainties 로 옮겨야 함")
            continue
        bad = unmatched_numbers(text, allowed_nums | numbers_in(ev_titles), periods)
        if bad:
            ck.err("number_not_in_request", f"{where}: 요청·근거에 없는 수치 {bad[:5]}")
            continue
        foreign = set(CODE_RE.findall(text)) - members
        if foreign:
            ck.err("unknown_member", f"{where}: 후보에 없는 종목코드 {sorted(foreign)}")
            continue
        points.append({"text": text, "evidence": evs})
    name = _str(obj.get("proposed_name"), 40) or None
    desc = _str(obj.get("proposed_description"), 500) or None
    for where, t in (("proposed_name", name or ""), ("proposed_description", desc or "")):
        if t and (ck.bad_words(where, t) or unmatched_numbers(t, allowed_nums, periods)):
            ck.err("bad_text", f"{where}: 사용할 수 없는 표현 또는 수치")
            name = None if where == "proposed_name" else name
            desc = None if where == "proposed_description" else desc
    if likely == "yes" and not points:
        ck.warn("likely_without_points", "근거 있는 공통점 없이 테마 가능성 '높음' — 'unclear' 로 낮춤")
        likely = "unclear"
    parent = _str(obj.get("parent_slug"), 80) or None
    if parent and parent not in catalog:
        parent = None
    cleaned = {"is_theme_likely": likely, "proposed_name": name, "proposed_description": desc, "parent_slug": parent,
               "keywords": [_str(k, 40) for k in (obj.get("keywords") or [])[:10] if _str(k, 40)],
               "common_points": points,
               "uncertainties": [_str(u, 300) for u in (obj.get("uncertainties") or [])[:10] if _str(u, 300)]}
    return obj, {"passed": not ck.errors, "stage": "content", "errors": ck.errors, "warnings": ck.warnings,
                 "accepted": {"common_points": len(points)}}, cleaned


@dataclass(frozen=True)
class Handler:
    validate: Callable[[str, dict[str, Any]], tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]]
    apply: Callable[[Session, AiJob, dict[str, Any]], dict[str, int]]


def _apply_classification(session: Session, job: AiJob, cleaned: dict[str, Any]) -> dict[str, int]:
    from app.services.theme_classify import apply_ai_classification

    return apply_ai_classification(session, job, cleaned)


def _apply_discovery(session: Session, job: AiJob, cleaned: dict[str, Any]) -> dict[str, int]:
    from app.services.theme_discovery import apply_ai_discovery

    return apply_ai_discovery(session, job, cleaned)


HANDLERS: dict[str, Handler] = {
    "theme-classification": Handler(validate_classification, _apply_classification),
    "theme-discovery": Handler(validate_discovery, _apply_discovery),
}


def dumps(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)
