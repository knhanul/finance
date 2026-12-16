"""v1.0 데이터 공개 권한 검토.

공개 화면·AI 전달·텔레그램 브리핑 기능마다 어떤 데이터셋의 어떤 권한이 필요한지 한곳에 적어 두고(FEATURES),
현재 `data_licenses` 설정으로 각 기능이 열려 있는지/막혀 있는지/일부만 보이는지 계산한다.

- required: 이 데이터셋 권한이 없으면 기능(또는 핵심 수치)이 통째로 막힌다.
- if_used: 계산·수집에 쓰였을 때만 필요하다(예: 지수·수급이 있으면 주도주 점수에 들어감). 실제 판단은
  화면마다 저장된 `datasets` 로 하며, 여기서는 "허용하지 않으면 무엇이 빠질 수 있는지"를 보여준다.
- optional: 없으면 그 섹션만 빠진다.

공개 API 경로가 새로 생기면 tests/test_v10_security.py 가 이 목록에 없다고 실패한다(검토 누락 방지).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.licenses import OK_VALUES
from app.db.models import DataLicense

PRICES = "public_data/stock_price_info"
INDEX = "kis/domestic_quotes"
FLOWS = "kis/investor_flows"
MACRO = "ecos/statistics"
DOCUMENT = "dart/document"
FINANCIALS = "dart/financial_statements"
COMPANY = "dart/company"
DISCLOSURE = "dart/disclosure_list"
TOSS_MINUTE = "toss/minute_bars"
NEWS = "manual_news/metadata"
NAVER_THEMES = "naver/theme_list"

SCOPES = {"public_web": "공개 웹사이트", "ai_transfer": "외부 AI 전달", "third_party": "제3자 서비스 전송(텔레그램)"}
REVIEW_SCOPES = ("public_web", "ai_transfer", "third_party", "redistribution", "commercial", "long_term_storage")


def _f(key: str, label: str, area: str, scopes: list[str], *, routes: list[str] | None = None,
       required: list[str] | None = None, if_used: list[str] | None = None, optional: list[str] | None = None,
       note: str = "") -> dict[str, Any]:
    return {"key": key, "label": label, "area": area, "scopes": scopes, "routes": routes or [],
            "required": required or [], "if_used": if_used or [], "optional": optional or [], "note": note}


W = ["public_web"]
FEATURES: list[dict[str, Any]] = [
    _f("radar", "투자 레이더", "공개 화면", W, routes=["/radar"], required=[INDEX]),
    _f("outlook", "장전·다음 거래일 전망", "공개 화면", W, routes=["/outlook"], required=[PRICES], optional=[DISCLOSURE, NEWS, DOCUMENT], note="전망에는 개인 이용·가공·장기 저장·공개 권한 모두 allowed 필요. 공시·뉴스는 개별 공개"),
    _f("prediction", "예측 성적표", "공개 화면", W, routes=["/prediction"], optional=[INDEX, PRICES, DOCUMENT], note="데이터셋별 개인 이용·가공·장기 저장·공개 권한 모두 allowed 필요"),
    # ── 공개 화면 ──
    _f("home", "오늘의 금융(홈)", "공개 화면", W, routes=["/home"], required=[PRICES],
       optional=[INDEX, MACRO, TOSS_MINUTE],
       note="오늘의 이야기는 이야기마다 저장된 데이터셋으로 다시 확인. "
            "시장 기상도는 토스 1분봉 공개 권한이 있으면 장중 현재가"),
    _f("stories", "금융 이야기", "공개 화면", W, routes=["/stories", "/stories/{story_id}"],
       note="이야기마다 근거 데이터셋 전부의 공개 권한이 있어야 보임(권한 철회 시 즉시 숨김)"),
    _f("market", "시장의 흐름", "공개 화면", W, routes=["/market"], required=[PRICES], optional=[INDEX, FLOWS]),
    _f("session", "현재 거래 세션", "공개 화면", W, routes=["/session"],
       note="장중·장 마감 여부와 기준일(날짜)만 내보냄. 시세 숫자 없음"),
    _f("indices", "지수 차트", "공개 화면", W, routes=["/indices"], required=[INDEX]),
    _f("macro", "경제 이야기", "공개 화면", W, routes=["/macro"], required=[MACRO]),
    _f("leaders", "시장 주도주", "공개 화면", W, routes=["/leaders", "/leaders/{code}"], required=[PRICES],
       if_used=[INDEX, FLOWS], note="계산에 쓴 데이터셋 전부 필요(파생 점수)"),
    _f("live_leaders", "시장 주도주(장중 현재가)", "공개 화면", W, routes=["/live/leaders"],
       required=[PRICES, TOSS_MINUTE], if_used=[INDEX, FLOWS],
       note="확정 주도주 계산을 토스 1분봉 현재가로 메모리에서 다시 돌린 잠정 순위(저장 안 함)"),
    _f("live_themes", "오늘의 인기 테마(장중 현재가)", "공개 화면", W, routes=["/live/themes"],
       required=[PRICES, TOSS_MINUTE], if_used=[INDEX, FLOWS],
       note="테마 온도 계산을 토스 1분봉 현재가로 메모리에서 다시 돌린 잠정 순위(저장 안 함)"),
    _f("flows", "돈의 흐름", "공개 화면", W, routes=["/flows"], required=[FLOWS]),
    _f("intraday", "장중 분봉(토스)", "공개 화면", W, routes=["/intraday/summary", "/intraday/bars/{code}"],
       required=[TOSS_MINUTE], note="nuni-trade 가 NAS 에 적재한 토스 1분봉을 읽기 전용으로 사용"),
    _f("themes", "테마", "공개 화면", W, routes=["/themes", "/themes/{slug}"], required=[PRICES],
       if_used=[INDEX, FLOWS], optional=[DOCUMENT, NAVER_THEMES],
       note="테마 이름·구성 종목은 관리자 정리 정보라 권한 없이 공개, 온도 등 시세 파생값만 숨김. "
            "네이버 테마 편입 사유 문구는 naver/theme_list 공개 권한이 있을 때만"),
    _f("hidden", "숨은 상승주(검색 포함)", "공개 화면", W, routes=["/hidden", "/hidden/search"], required=[PRICES],
       if_used=[INDEX, FLOWS, FINANCIALS]),
    _f("stocks", "기업 이야기", "공개 화면", W, routes=["/stocks/{code}"],
       optional=[COMPANY, PRICES, FINANCIALS, DOCUMENT], note="섹션마다 따로 확인. PER·PBR 은 시세 권한도 필요"),
    _f("timemachine", "금융 타임머신", "공개 화면", W, routes=["/timemachine"], required=[PRICES],
       optional=[INDEX, MACRO, DOCUMENT]),
    _f("similar", "과거 유사 시장", "공개 화면", W, routes=["/similar"], required=[PRICES]),
    _f("history", "주도주·테마 변화 역사", "공개 화면", W, routes=["/history/leaders", "/history/themes"],
       required=[PRICES], if_used=[INDEX, FLOWS]),
    _f("longterm", "장기 데이터 분석", "공개 화면", W, routes=["/longterm"], required=[PRICES], optional=[MACRO],
       note="경제 지표 상관은 ECOS 공개 권한 필요"),
    _f("graph", "금융 지식 그래프", "공개 화면", W, routes=["/graph"], optional=[DOCUMENT],
       note="관계·테마·업종 구조는 관리자 확정 정보. 시세·점수는 싣지 않음. 근거 문장만 사업보고서 권한 필요"),
    _f("reports", "일간·주간 리포트", "공개 화면", W, routes=["/reports", "/reports/{report_id}"],
       required=[PRICES], if_used=[INDEX, FLOWS, FINANCIALS], note="섹션마다 저장된 데이터셋으로 확인"),
    # ── 회원 ──
    _f("me", "내 금융(개인 대시보드)", "회원", W, optional=[PRICES, INDEX, FLOWS, FINANCIALS],
       note="관심 종목 섹션마다 계산 데이터셋 확인"),
    _f("alerts", "관심 종목 알림", "회원", W, required=[PRICES], optional=[DISCLOSURE],
       note="생성할 때와 볼 때 두 번 확인. 사업보고서 공시 알림은 공시검색 권한"),
    _f("telegram", "텔레그램 금융 브리핑", "회원", ["public_web", "third_party"], required=[PRICES],
       if_used=[INDEX, FLOWS], note="두 권한 모두 허용된 섹션만 전송"),
    # ── 외부 AI 전달 ──
    _f("ai_outlook", "장전·장후 조건부 AI 전망", "외부 AI", ["ai_transfer"], required=[PRICES], optional=[DISCLOSURE, NEWS, DOCUMENT], note="조건부 권한은 사용하지 않음; 실제 전송 전 재검사"),
    _f("ai_radar", "장중 신호 전망 해설", "외부 AI", ["ai_transfer"], required=[INDEX]),
    _f("ai_market", "AI 시장 해설·오늘의 이야기", "외부 AI", ["ai_transfer"], required=[PRICES],
       optional=[INDEX, FLOWS, MACRO]),
    _f("ai_macro", "AI 경제 해설", "외부 AI", ["ai_transfer"], required=[MACRO]),
    _f("ai_leaders", "AI 주도주 해설", "외부 AI", ["ai_transfer"], required=[PRICES], if_used=[INDEX, FLOWS]),
    _f("ai_theme_classify", "AI 테마 분류(제안만)", "외부 AI", ["ai_transfer"], required=[DOCUMENT]),
    _f("ai_themes", "AI 테마 후보 조사·테마 해설", "외부 AI", ["ai_transfer"], required=[PRICES],
       if_used=[INDEX, FLOWS], optional=[DOCUMENT]),
    _f("ai_hidden", "AI 숨은 상승주 해설", "외부 AI", ["ai_transfer"], required=[PRICES],
       if_used=[INDEX, FLOWS, FINANCIALS]),
    _f("ai_history", "AI 과거 유사 시장·주간 이야기", "외부 AI", ["ai_transfer"], required=[PRICES],
       if_used=[INDEX, FLOWS]),
]

ROUTES = {r for f in FEATURES for r in f["routes"]}


def _licenses(session: Session) -> dict[str, DataLicense]:
    return {f"{r.provider_code}/{r.dataset}": r for r in session.scalars(select(DataLicense))}


def _ok(lic: DataLicense | None, scope: str) -> bool:
    return lic is not None and getattr(lic, scope) in OK_VALUES


def feature_status(f: dict[str, Any], lic: dict[str, DataLicense]) -> dict[str, Any]:
    def missing(datasets: list[str]) -> list[dict[str, str]]:
        return [{"dataset": ds, "scope": sc} for ds in datasets for sc in f["scopes"] if not _ok(lic.get(ds), sc)]

    req, used, opt = missing(f["required"]), missing(f["if_used"]), missing(f["optional"])
    if req:
        status = "blocked"
    elif used or opt:
        status = "partial"
    else:
        status = "open"
    return {**f, "status": status, "missing_required": req, "missing_if_used": used, "missing_optional": opt}


def dataset_review(lic: dict[str, DataLicense]) -> list[dict[str, Any]]:
    """데이터셋별 권한 값·확인 근거와 검토가 필요한 점."""
    uses: dict[str, list[str]] = {}
    for f in FEATURES:
        for ds in {*f["required"], *f["if_used"], *f["optional"]}:
            uses.setdefault(ds, []).append(f["label"])
    out = []
    for key, r in sorted(lic.items()):
        issues = []
        opened = [sc for sc in REVIEW_SCOPES if getattr(r, sc) in OK_VALUES]
        if opened and not (r.verified_at and r.verified_by):
            issues.append("허용된 권한이 있으나 확인일·확인자 기록이 없음")
        if opened and not r.terms_url:
            issues.append("약관 주소가 없음")
        if any(getattr(r, sc) == "conditional" for sc in REVIEW_SCOPES) and not (r.notes or "").strip():
            issues.append("‘조건부’ 권한의 조건이 메모에 없음")
        if _ok(r, "third_party") and not _ok(r, "public_web"):
            issues.append("텔레그램(제3자 전송)만 허용되고 공개 웹은 미허용 — 브리핑에 실리지 않음")
        if _ok(r, "public_web") and r.redistribution not in OK_VALUES:
            issues.append("공개 웹 허용, 재배포 미확인 — 원자료 그대로가 아닌 가공 결과 중심인지 확인")
        values = {sc: getattr(r, sc) for sc in REVIEW_SCOPES}
        out.append({"dataset": key, "description": r.description, "values": values,
                    "terms_url": r.terms_url, "notes": r.notes,
                    "verified_at": r.verified_at.isoformat() if r.verified_at else None,
                    "verified_by": r.verified_by, "used_by": sorted(uses.get(key, [])), "issues": issues})
    return out


def review(session: Session) -> dict[str, Any]:
    lic = _licenses(session)
    feats = [feature_status(f, lic) for f in FEATURES]
    counts = {s: sum(1 for f in feats if f["status"] == s) for s in ("open", "partial", "blocked")}
    unknown = sorted({ds for f in FEATURES for ds in (*f["required"], *f["if_used"], *f["optional"])} - set(lic))
    return {"features": feats, "datasets": dataset_review(lic), "counts": counts, "scopes": SCOPES,
            "unregistered_datasets": unknown,
            "rule": "allowed·conditional 만 허용으로 봅니다. unverified(미확인)·denied 는 차단합니다."}
