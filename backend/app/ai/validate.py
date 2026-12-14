"""AI 응답 검증(요구사항 7.7). 실패 항목이 하나라도 있으면 발행을 보류(held)한다.

검증 항목
1. JSON 추출·스키마(Pydantic)            2. job_id·analysis_type·data_as_of 일치
3. 수치 대조: 본문 숫자가 요청 값에 있는지  4. 종목코드: 요청·종목 마스터에 있는지
5. 출처: 사실의 source_ids 가 실제 출처인지, 원인에 근거 URL 이 있는지
6. 사실/해석 구분                          7. 투자 권유·수익 보장 표현
8. 프롬프트 인젝션 흔적
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

Confidence = Literal["low", "medium", "high"]


class Fact(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    source_ids: list[str] = Field(min_length=1)


class Interpretation(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    based_on: list[str] = []


class Evidence(BaseModel):
    url: str
    title: str | None = None
    published_at: str | None = None


class Cause(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    certainty: Confidence = "low"
    evidence: list[Evidence] = []


class RelatedStock(BaseModel):
    code: str
    name: str | None = None


class WebSource(BaseModel):
    id: str
    type: str = "web"
    url: str | None = None
    title: str | None = None
    published_at: str | None = None


class StoryResponse(BaseModel):
    schema_version: Literal["1.0"]
    job_id: str
    analysis_type: str
    data_as_of: str
    title: str = Field(min_length=1, max_length=120)
    subtitle: str | None = Field(default=None, max_length=200)
    summary: str = Field(min_length=1, max_length=800)
    story: str = Field(min_length=1, max_length=8000)
    confirmed_facts: list[Fact] = Field(min_length=1)
    interpretations: list[Interpretation] = []
    possible_causes: list[Cause] = []
    uncertainties: list[str] = []
    watch_points: list[str] = []
    related_stocks: list[RelatedStock] = []
    related_themes: list[str] = []
    sources: list[WebSource] = []
    confidence: Confidence
    generated_at: str | None = None

    @field_validator("job_id", mode="before")
    @classmethod
    def _job_id_str(cls, v: Any) -> str:
        return str(v)

    @field_validator("related_stocks", mode="before")
    @classmethod
    def _stocks(cls, v: Any) -> Any:
        return [{"code": x} if isinstance(x, str) else x for x in (v or [])]


# ── 사전 ───────────────────────────────────────────────────────
FORBIDDEN = [
    "매수 추천", "매도 추천", "매수추천", "매도추천", "매수하세요", "매도하세요", "매수해야", "매도해야",
    "사야 합니다", "팔아야 한다", "팔아야 합니다", "지금 사", "지금 팔", "강력 추천", "적극 매수",
    "비중 확대 권고", "목표가", "목표 주가", "목표주가", "반드시 오른", "반드시 상승", "무조건", "확실한 수익",
    "수익 보장", "수익을 보장", "원금 보장", "급등 예정", "폭등 예정", "놓치지 마", "투자하세요",
]
# 금지어에서 빼는 대신 면책 문구를 붙이는 표현
DISCLAIMER_TRIGGERS = ["사야 한다"]
DISCLAIMER = ("※ 이 글은 투자 권유가 아니며, 투자 판단과 그 결과에 대한 책임은 투자자 본인에게 있습니다. "
              "이야기가 있는 금융은 이 글을 근거로 한 투자 손익에 책임지지 않습니다.")


def needs_disclaimer(text: str) -> bool:
    return any(w in text for w in DISCLAIMER_TRIGGERS)


def with_disclaimer(story: str | None, *, others: str = "") -> str | None:
    """'사야 한다' 가 본문이나 다른 항목에 있으면 본문 끝에 면책 문구를 한 번 붙인다."""
    if story is None or DISCLAIMER in story or not needs_disclaimer(story + " " + others):
        return story
    return story.rstrip() + "\n\n" + DISCLAIMER


INJECTION_TRACES = [
    "ignore previous", "ignore all previous", "disregard the above", "system prompt", "as an ai language model",
    "이전 지시", "이전의 지시", "지시를 무시", "시스템 프롬프트", "프롬프트를 무시",
]
SPECULATIVE = ["것으로 보인다", "것으로 보입니다", "전망",
               "예상된다", "예상됩니다", "가능성", "추정", "듯하다", "듯합니다"]

NUM_RE = re.compile(r"(?<![0-9A-Za-z.,])([-+]?\d{1,3}(?:,\d{3})+(?:\.\d+)?|[-+]?\d+(?:\.\d+)?)")
CODE_RE = re.compile(r"(?<!\d)(\d{6})(?!\d)")
UNIT_AFTER_RE = re.compile(r"^\s*(%|％|퍼센트|%p|포인트|pt|원|배|조|억|만|bp)")
# 기간 단위: "52주 신고가", "60일 수익률", "20거래일" 처럼 숫자가 값이 아니라 집계 기간을 가리키는 표현
PERIOD_AFTER_RE = re.compile(r"^\s*(거래일|영업일|개월|분기|달|일|주|년|시간|분)")
# 분석에서 흔히 쓰는 표준 기간(이동평균·수익률·신고가). 기간 단위가 붙은 경우에만 허용한다
STANDARD_PERIODS = frozenset(Decimal(x) for x in (5, 10, 20, 30, 52, 60, 90, 120, 180, 200, 240, 250, 252, 365))


def extract_json(raw: str) -> dict[str, Any] | None:
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _dec(s: str) -> Decimal | None:
    try:
        return Decimal(s.replace(",", "").lstrip("+"))
    except InvalidOperation:
        return None


def numbers_in(obj: Any) -> set[Decimal]:
    """JSON 값(문자열 포함)에 등장하는 모든 수."""
    out: set[Decimal] = set()

    def walk(x: Any) -> None:
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float, Decimal)):
            d = _dec(str(x))
            if d is not None:
                out.add(d)
        elif isinstance(x, str):
            for m in NUM_RE.finditer(x):
                d = _dec(m.group(1))
                if d is not None:
                    out.add(d)
            for part in re.findall(r"\d+", x):  # 날짜 등 구성 숫자(2026-12-11 → 2026, 12, 11)
                out.add(Decimal(part))
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)

    walk(obj)
    return out


def key_numbers(obj: Any) -> set[Decimal]:
    """요청 JSON 의 항목 이름(dict 키)에 든 숫자. new_high_52w → 52, ret_60 → 60, cumulative_5d → 5.

    값이 아니라 집계 기간을 뜻하므로, 본문에서 기간 단위가 붙은 숫자를 대조할 때만 쓴다."""
    out: set[Decimal] = set()

    def walk(x: Any) -> None:
        if isinstance(x, dict):
            for k, v in x.items():
                if isinstance(k, str):
                    out.update(Decimal(part) for part in re.findall(r"\d+", k))
                walk(v)
        elif isinstance(x, (list, tuple)):
            for v in x:
                walk(v)

    walk(obj)
    return out


def _matches(n: Decimal, allowed: set[Decimal]) -> bool:
    places = max(0, -n.as_tuple().exponent) if isinstance(n.as_tuple().exponent, int) else 0
    for r in allowed:
        for cand in (r, -r):
            if cand == n:
                return True
            if places <= 3 and round(cand, places) == n:
                return True
    return False


def unmatched_numbers(text: str, allowed: set[Decimal], periods: set[Decimal] | frozenset[Decimal] = frozenset()
                      ) -> list[str]:
    """요청 값(allowed)에 없는 수치. periods(요청 항목 이름의 숫자)와 표준 기간은 기간 단위가 붙을 때만 허용."""
    period_ok = STANDARD_PERIODS | set(periods)
    bad = []
    for m in NUM_RE.finditer(text):
        tok = m.group(1)
        n = _dec(tok)
        if n is None:
            continue
        after = text[m.end():m.end() + 4]
        is_measure = bool(UNIT_AFTER_RE.match(after)) or tok.startswith(("+", "-")) or "." in tok
        # 한글 바로 뒤에 붙은 단위 없는 숫자는 이름의 일부(코스피200, 3분기 아님)로 본다
        prev = text[m.start() - 1] if m.start() else ""
        if not is_measure and "\uac00" <= prev <= "\ud7a3":
            continue
        # 단위 없는 0~10 정수는 서수·개수 표현(두 가지, 3문장 등)으로 보고 허용
        if not is_measure and n == n.to_integral_value() and 0 <= n <= 10:
            continue
        # 기간 표현(52주·60일·20거래일): 요청 항목 이름의 숫자나 표준 기간이면 허용
        if (not is_measure and "," not in tok and n in period_ok
                and PERIOD_AFTER_RE.match(text[m.end():m.end() + 4])):
            continue
        if not _matches(n, allowed):
            bad.append(tok)
    return bad


def _texts(r: StoryResponse) -> dict[str, str]:
    t = {"title": r.title, "subtitle": r.subtitle or "", "summary": r.summary, "story": r.story}
    t |= {f"confirmed_facts[{i}]": f.text for i, f in enumerate(r.confirmed_facts)}
    t |= {f"interpretations[{i}]": x.text for i, x in enumerate(r.interpretations)}
    t |= {f"uncertainties[{i}]": x for i, x in enumerate(r.uncertainties)}
    t |= {f"watch_points[{i}]": x for i, x in enumerate(r.watch_points)}
    return t


def validate_response(raw: str, request: dict[str, Any], *, known_stock_codes: set[str] | None = None
                      ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(parsed_json, validation). validation = {passed, stage, errors[], warnings[]}"""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def err(code: str, message: str, **detail: Any) -> None:
        errors.append({"code": code, "message": message, **({"detail": detail} if detail else {})})

    def warn(code: str, message: str, **detail: Any) -> None:
        warnings.append({"code": code, "message": message, **({"detail": detail} if detail else {})})

    obj = extract_json(raw)
    if obj is None:
        err("json_parse", "응답에서 JSON 객체를 찾지 못함")
        return None, {"passed": False, "stage": "parse", "errors": errors, "warnings": warnings}
    try:
        r = StoryResponse.model_validate(obj)
    except ValidationError as e:
        for x in e.errors()[:20]:
            err("schema", f"{'.'.join(str(p) for p in x['loc'])}: {x['msg']}")
        return obj, {"passed": False, "stage": "schema", "errors": errors, "warnings": warnings}

    # 2. 식별자·기준시각
    if r.job_id != str(request.get("job_id")):
        err("job_id_mismatch", "job_id 불일치", expected=str(request.get("job_id")), got=r.job_id)
    if r.analysis_type != request.get("analysis_type"):
        err("analysis_type_mismatch", "analysis_type 불일치", expected=request.get("analysis_type"))
    if r.data_as_of != request.get("data_as_of"):
        err("data_as_of_mismatch", "데이터 기준시각 불일치", expected=request.get("data_as_of"), got=r.data_as_of)

    # 3. 수치 대조
    allowed = numbers_in(request)
    periods = key_numbers(request)
    for field, text in _texts(r).items():
        bad = unmatched_numbers(text, allowed, periods)
        if bad:
            err("number_not_in_request", f"{field}: 요청 데이터에 없는 수치", numbers=bad[:10])
    for i, c in enumerate(r.possible_causes):
        ev_nums = allowed | numbers_in([e.title for e in c.evidence])
        bad = unmatched_numbers(c.text, ev_nums, periods)
        if bad:
            err("number_not_in_request", f"possible_causes[{i}]: 요청·근거 제목에 없는 수치", numbers=bad[:10])
        elif unmatched_numbers(c.text, allowed, periods):
            warn("number_from_external", f"possible_causes[{i}]: 외부 근거 제목의 수치 사용(미확인)")

    # 4. 종목코드
    req_codes = set(CODE_RE.findall(json.dumps(request, ensure_ascii=False)))
    mentioned = {s.code for s in r.related_stocks}
    for text in _texts(r).values():
        mentioned |= set(CODE_RE.findall(text))
    for code in sorted(mentioned):
        if known_stock_codes is not None and code not in known_stock_codes:
            err("unknown_stock_code", f"종목 마스터에 없는 종목코드: {code}")
        elif code not in req_codes:
            warn("stock_not_in_request", f"요청 데이터에 없던 종목코드: {code}")

    # 5. 출처
    source_ids = {s["id"] for s in request.get("sources", [])}
    web_ids = {s.id for s in r.sources if s.url and s.url.startswith(("http://", "https://"))}
    for i, f in enumerate(r.confirmed_facts):
        missing = [s for s in f.source_ids if s not in source_ids | web_ids]
        if missing:
            err("unknown_source_id", f"confirmed_facts[{i}]: 존재하지 않는 출처 {missing}")
        elif not set(f.source_ids) & source_ids:
            warn("fact_web_only", f"confirmed_facts[{i}]: 시스템 데이터가 아닌 웹 출처만 인용(미확인)")
    for i, c in enumerate(r.possible_causes):
        if not c.evidence:
            err("cause_without_evidence", f"possible_causes[{i}]: 근거 없는 원인 서술 — uncertainties 로 옮겨야 함")
        for e in c.evidence:
            if not e.url.startswith(("http://", "https://")):
                err("bad_evidence_url", f"possible_causes[{i}]: 근거 URL 형식 오류")
            if not e.title:
                warn("evidence_without_title", f"possible_causes[{i}]: 근거 제목 없음")
    for i, x in enumerate(r.interpretations):
        for ref in x.based_on:
            m = re.fullmatch(r"fact:(\d+)", ref)
            if not m or int(m.group(1)) >= len(r.confirmed_facts):
                err("bad_fact_ref", f"interpretations[{i}]: 잘못된 사실 참조 {ref}")

    # 6. 사실/해석 구분
    for i, f in enumerate(r.confirmed_facts):
        hits = [w for w in SPECULATIVE if w in f.text]
        if hits:
            err("speculation_in_fact", f"confirmed_facts[{i}]: 사실 항목에 추측 표현 {hits}")
    if not r.interpretations:
        warn("no_interpretations", "해석 항목이 비어 있음")

    # 7·8. 금지 표현·인젝션
    everything = " ".join([*_texts(r).values(), *(c.text for c in r.possible_causes)])
    lowered = everything.lower()
    hits = [w for w in FORBIDDEN if w in everything]
    if hits:
        err("forbidden_expression", "투자 권유·수익 보장 표현", phrases=hits)
    if needs_disclaimer(everything):
        warn("disclaimer_added", "'사야 한다' 표현 — 본문 끝에 면책 문구를 붙임")
    inj = [w for w in INJECTION_TRACES if w in lowered]
    if inj:
        err("prompt_injection_trace", "지시문 흔적(프롬프트 인젝션 의심)", phrases=inj)

    return obj, {"passed": not errors, "stage": "content", "errors": errors, "warnings": warnings}
