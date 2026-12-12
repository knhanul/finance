"""AI 요청 JSON 생성(요구사항 7.3, schema_version 1.0).

- 전체 DB 가 아니라 분석에 필요한 요약값만 넣는다.
- 각 데이터셋은 `ai_transfer` 권한이 allowed/conditional 일 때만 넣는다.
  필수 데이터셋이 막혀 있으면 작업을 만들지 않는다.
- 숫자는 프로그램이 계산한 값이며, AI 는 이 값만 사용하도록 검증기가 대조한다.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.licenses import LicenseBlockedError, blocked
from app.db.models import EconomicIndicatorCatalog, EconomicIndicatorValue, LeaderRun, MarketSummary
from app.services import leaders as leader_svc
from app.services.business_reports import DS_DOCUMENT
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, STATE_LABELS

SCHEMA_VERSION = "1.0"
DATASET_TITLES = {
    DS_PRICES: "금융위원회 주식시세정보(공공데이터포털)",
    DS_INDEX: "한국투자증권 Open API 업종기간별시세",
    DS_MACRO: "한국은행 ECOS 통계",
    DS_FLOWS: "한국투자증권 Open API 투자자별 매매동향",
    DS_DOCUMENT: "금융감독원 OpenDART 사업보고서",
}


def data_as_of(d: date) -> str:
    # 공공데이터 시세는 정규시장 종가 기준(15:30 KST)
    return f"{d.isoformat()}T15:30:00+09:00"


def _summary(session: Session, d: date, market: str) -> MarketSummary | None:
    return session.get(MarketSummary, (d, market))


def _prev_summary(session: Session, d: date, market: str) -> MarketSummary | None:
    return session.scalar(select(MarketSummary).where(MarketSummary.market == market, MarketSummary.trade_date < d)
                          .order_by(MarketSummary.trade_date.desc()).limit(1))


def _compact_market(m: dict[str, Any], *, include_index: bool, include_flows: bool = False) -> dict[str, Any]:
    out = {
        "index": m.get("index") if include_index else None,
        "breadth": m["breadth"],
        "trading_value": m["trading_value"],
        "size": m["size"],
        "index_contributors": {
            "top_positive": m["index_contributors"]["top_positive"][:3],
            "top_negative": m["index_contributors"]["top_negative"][:3],
            "unit": m["index_contributors"]["unit"],
        },
        "movers": {k: (v[:5] if isinstance(v, list) else v) for k, v in m["movers"].items()},
        "highs_lows": m["highs_lows"],
    }
    flows = m.get("investor_flows") or {}
    if include_flows and flows.get("available") and flows.get("unit"):
        out["investor_flows"] = {k: flows.get(k) for k in ("today", "cumulative_5d", "cumulative_20d", "unit_label",
                                                           "unit_source", "caution")}
    sectors = (m.get("sectors") or {}).get("items")
    if sectors:
        out["sectors"] = {"strongest": sectors[:3], "weakest": list(reversed(sectors[-3:])),
                          "note": m["sectors"]["note"]}
    return out


def _states(row: MarketSummary) -> list[dict[str, str]]:
    return [{"code": s, "label": STATE_LABELS.get(s, s)} for s in row.states]


class Built:
    def __init__(self, request: dict[str, Any], datasets: list[str], excluded: list[str]):
        self.request, self.datasets, self.excluded = request, datasets, excluded


def _gate(session: Session, required: list[str], optional: list[str]) -> tuple[list[str], list[str]]:
    hard = blocked(session, required, "ai_transfer")
    if hard:
        raise LicenseBlockedError("ai_transfer", hard)
    soft = blocked(session, optional, "ai_transfer")
    return required + [d for d in optional if d not in soft], soft


def _sources(d: date, datasets: list[str]) -> list[dict[str, str]]:
    return [{"id": f"s{i + 1}", "type": "provider", "ref": f"{ds}/{d.isoformat()}", "title": DATASET_TITLES[ds]}
            for i, ds in enumerate(datasets)]


def _base(job_type: str, d: date, datasets: list[str], excluded: list[str]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "job_id": None,  # 작업 생성 후 채움
        "analysis_type": job_type,
        "data_as_of": data_as_of(d),
        "audience": "beginner",
        "sources": _sources(d, datasets),
        "license_scope": datasets,
        "excluded_datasets": [{"dataset": ds, "reason": "이용 권한 미확인(외부 AI 전달 불가)"} for ds in excluded],
        "disclosures": [],
        "disclosures_note": "공시 수집·연결은 이후 단계 예정 — 공시를 언급하지 마세요",
        "research_requests": [
            ("원인을 설명하려면 신뢰할 수 있는 공개 출처(기사·공시·공식 발표)를 직접 확인하고 "
             "URL·제목·발표일을 함께 쓰세요."),
            "확인하지 못한 원인은 uncertainties 에 쓰세요.",
        ],
    }


def build_market_summary(session: Session, d: date) -> Built:
    rows = {m: _summary(session, d, m) for m in ("KOSPI", "KOSDAQ")}
    if not any(rows.values()):
        raise LookupError(f"{d} 시장 종합 분석 결과가 없습니다(analysis.market_summary 먼저 실행)")
    has_flows = any(DS_FLOWS in (r.datasets or []) for r in rows.values() if r)
    datasets, excluded = _gate(session, [DS_PRICES], [DS_INDEX] + ([DS_FLOWS] if has_flows else []))
    req = _base("market-summary", d, datasets, excluded)
    inc_idx, inc_fl = DS_INDEX in datasets, DS_FLOWS in datasets
    req["subject"] = {"markets": [m for m, r in rows.items() if r]}
    req["metrics"] = {"markets": {m: _compact_market(r.metrics, include_index=inc_idx, include_flows=inc_fl)
                                  for m, r in rows.items() if r}}
    req["states"] = {m: _states(r) for m, r in rows.items() if r}
    comps = {}
    for m in rows:
        p = _prev_summary(session, d, m)
        if p:
            comps[m] = {"trade_date": p.trade_date.isoformat(), "breadth": p.metrics["breadth"],
                        "index": p.metrics.get("index") if inc_idx else None,
                        "trading_value_display": p.metrics["trading_value"]["total_display"]}
    req["comparisons"] = {"prev_trading_day": comps}
    return Built(req, datasets, excluded)


def build_daily_story(session: Session, d: date) -> Built:
    b = build_market_summary(session, d)
    req = b.request
    req["analysis_type"] = "daily-story"
    all_row = _summary(session, d, "ALL")
    macro = (all_row.metrics.get("macro") if all_row else None) or {}
    datasets, excluded = list(b.datasets), list(b.excluded)
    if macro:
        if blocked(session, [DS_MACRO], "ai_transfer"):
            excluded.append(DS_MACRO)
        else:
            datasets.append(DS_MACRO)
            req["macro"] = macro
    req["sources"] = _sources(d, datasets)
    req["license_scope"] = datasets
    req["excluded_datasets"] = [{"dataset": ds, "reason": "이용 권한 미확인(외부 AI 전달 불가)"} for ds in excluded]
    return Built(req, datasets, excluded)


def build_macro_analysis(session: Session, d: date) -> Built:
    datasets, excluded = _gate(session, [DS_MACRO], [])
    all_row = _summary(session, d, "ALL")
    macro = (all_row.metrics.get("macro") if all_row else None) or {}
    if not macro:
        raise LookupError("저장된(검증된) 경제지표 값이 없습니다(ecos.verify_catalog → ecos.collect 먼저)")
    series = {}
    for key in macro:
        cat = session.scalar(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.key == key))
        if cat is None:
            continue
        vals = session.scalars(select(EconomicIndicatorValue).where(EconomicIndicatorValue.catalog_id == cat.id,
                                                                    EconomicIndicatorValue.value.is_not(None))
                               .order_by(EconomicIndicatorValue.period.desc()).limit(10))
        series[key] = [{"period": v.period, "value": round(float(v.value), 4)} for v in vals]
    req = _base("macro-analysis", d, datasets, excluded)
    req["subject"] = {"indicators": list(macro)}
    req["macro"] = macro
    req["macro_series"] = series
    return Built(req, datasets, excluded)


def build_market_leaders(session: Session, d: date) -> Built:
    params = leader_svc.validate_params(leader_svc.active_version(session).params)
    main = params["main_period"]
    run = session.get(LeaderRun, (d, main))
    if run is None:
        raise LookupError(f"{d} 주도주 계산 결과가 없습니다(analysis.leaders 먼저 실행)")
    # 점수·순위는 계산에 쓴 모든 데이터셋(시세·지수·수급)에서 파생되므로 모두 필수로 확인한다
    datasets, excluded = _gate(session, list(run.datasets), [])
    view = leader_svc.leaders_view(session, d, main, limit=params["top_n"])

    def strip(it: dict[str, Any]) -> dict[str, Any]:
        keep = ("code", "name", "market", "rank_all", "ref_rank", "rank_change", "score", "coverage_pct",
                "labels", "relative_pp", "stock_return_pct", "trading_value_avg_display", "sector_name")
        return {k: it.get(k) for k in keep}

    req = _base("market-leaders", d, datasets, excluded)
    req["subject"] = {"period_days": main, "top_n": params["top_n"]}
    req["metrics"] = {
        "leaders": [strip(i) for i in view.get("items", [])],
        "ref_date": view.get("ref_date"),
        "benchmarks": (run.meta or {}).get("benchmarks") if DS_INDEX in datasets else None,
        "weights": params["weights"],
        "score_note": ("점수는 기간 수익률·거래대금·수급·지속성·업종 지표의 백분위를 가중 평균한 0~100 값. "
                       "확보되지 않은 지표는 제외하고 재정규화함(coverage_pct). 투자 추천이 아님."),
    }
    rotation = leader_svc.rotation_view(session, d, main)
    if rotation.get("available"):
        req["metrics"]["rotation"] = {k: rotation[k] for k in ("from", "to", "entered", "exited", "turnover_pct")}
    events = [e for e in leader_svc.events_view(session, d, days=1, period=main)
              if e["event_type"] in ("new_leader", "exit", "strengthening", "weakening", "rotation")]
    req["states"] = {"events": [{k: e.get(k) for k in ("event_type", "label", "code", "name", "rank", "ref_rank",
                                                       "new_codes", "exited_codes") if e.get(k) is not None}
                                for e in events]}
    other = {}
    for n in (5, 60):
        if n in params["periods"] and n != main:
            v = leader_svc.leaders_view(session, d, n, limit=10)
            if v.get("available"):
                other[f"{n}d"] = [{k: i.get(k) for k in ("code", "name", "rank_all", "relative_pp")}
                                  for i in v["items"]]
    req["comparisons"] = {"other_periods_top10": other}
    return Built(req, datasets, excluded)


def build_theme_classification(session: Session, d: date, subject: str) -> Built:
    """기업 1곳의 사업보고서 추출 항목 + 테마 목록 → 테마 분류 제안(구조화 응답, 기사 아님)."""
    from app.db.models import BusinessReport, Company, Stock, ThemeLinkSuggestion, ThemeStock
    from app.services import theme_classify as tc

    rep = session.scalar(select(BusinessReport).where(BusinessReport.rcept_no == subject))
    if rep is None:
        raise LookupError(f"사업보고서가 없습니다: {subject}")
    st = session.scalar(select(Stock).where(Stock.company_id == rep.company_id, Stock.status == "listed")
                        .order_by(Stock.security_type != "stock").limit(1))
    if st is None:
        raise LookupError("상장 종목이 연결되지 않은 기업입니다")
    datasets, excluded = _gate(session, [DS_DOCUMENT], [])
    comp = session.get(Company, rep.company_id)
    req = _base("theme-classification", rep.rcept_date, datasets, excluded)
    req["sources"] = [{"id": "s1", "type": "provider", "ref": f"{DS_DOCUMENT}/{rep.rcept_no}",
                       "title": f"{DATASET_TITLES[DS_DOCUMENT]} {rep.report_name}"}]
    req["research_requests"] = ["사업보고서 원문(report_sections)에 있는 문장만 근거로 쓰세요. 웹 조사는 하지 마세요."]
    req["subject"] = {"code": st.short_code, "name": st.name, "company": comp.name if comp else None,
                      "induty_code": comp.induty_code if comp else None, "rcept_no": rep.rcept_no,
                      "report_name": rep.report_name}
    req["report_sections"] = tc.report_payload(session, rep)
    req["theme_catalog"] = tc.theme_catalog(session)
    from app.db.models import Theme

    req["existing_links"] = list(session.scalars(select(Theme.slug).join(ThemeStock, ThemeStock.theme_id == Theme.id)
                                                 .where(ThemeStock.stock_id == st.id, ThemeStock.status == "active")))
    req["rule_suggestions"] = list(session.scalars(
        select(Theme.slug).join(ThemeLinkSuggestion, ThemeLinkSuggestion.theme_id == Theme.id)
        .where(ThemeLinkSuggestion.stock_id == st.id, ThemeLinkSuggestion.status == "pending",
               ThemeLinkSuggestion.source == "rule")))
    if not req["report_sections"]:
        raise LookupError("추출된 사업보고서 항목이 없습니다")
    return Built(req, datasets, excluded)


def build_theme_discovery(session: Session, d: date, subject: str) -> Built:
    """신규 테마 후보(동반 움직임 묶음)의 공통점 조사 요청. 사업보고서 발췌는 권한이 있을 때만 넣는다."""
    from app.db.models import BusinessReport, BusinessReportSection, Stock, ThemeCandidate
    from app.services import theme_classify as tc

    cid = int(subject.removeprefix("cand-"))
    cand = session.get(ThemeCandidate, cid)
    if cand is None:
        raise LookupError(f"테마 후보가 없습니다: {subject}")
    datasets, excluded = _gate(session, [DS_PRICES], [DS_DOCUMENT])
    req = _base("theme-discovery", cand.detected_date, datasets, excluded)
    req["subject"] = {"candidate_id": str(cand.id), "source": cand.source,
                      "period_days": (cand.stats or {}).get("period"), "corr_days": (cand.stats or {}).get("corr_days")}
    req["metrics"] = {"members": [{k: m.get(k) for k in ("code", "name", "market", "sector", "relative_pp",
                                                         "return_pct", "tv_ratio", "in_themes")} for m in cand.members],
                      **{k: (cand.stats or {}).get(k) for k in ("avg_corr", "avg_relative_pp", "avg_tv_ratio",
                                                                "sectors")}}
    req["metrics_note"] = ("relative_pp = 기간 수익률 − 소속 시장 종목 수익률 중앙값(%p), "
                           "tv_ratio = 최근 거래대금 평균 / 직전 20거래일 평균, "
                           "avg_corr = 일별 등락률 상관계수 평균. 가격 동조만으로는 테마가 아닙니다.")
    req["theme_catalog"] = [{"slug": t["slug"], "name": t["name"], "path": t["path"]}
                            for t in tc.theme_catalog(session)]
    if DS_DOCUMENT in datasets:
        summaries: dict[str, dict[str, str]] = {}
        for m in cand.members:
            st = session.scalar(select(Stock).where(Stock.short_code == m["code"]))
            rep = st and st.company_id and session.scalar(
                select(BusinessReport).where(BusinessReport.company_id == st.company_id)
                .order_by(BusinessReport.rcept_date.desc()).limit(1))
            if not rep:
                continue
            q = select(BusinessReportSection.section_key, BusinessReportSection.text)
            secs = {k: t for k, t in session.execute(
                    q.where(BusinessReportSection.report_id == rep.id,
                           BusinessReportSection.section_key.in_(("overview", "products"))))}
            summaries[m["code"]] = {k: v[:1200] for k, v in secs.items()}
        req["business_summaries"] = summaries
        req["keyword_hints"] = (cand.stats or {}).get("hints") or []
    return Built(req, datasets, excluded)


SUBJECT_TYPES = {"theme-classification", "theme-discovery"}
BUILDERS: dict[str, Callable[..., Built]] = {
    "market-summary": build_market_summary,
    "daily-story": build_daily_story,
    "macro-analysis": build_macro_analysis,
    "market-leaders": build_market_leaders,
    "theme-classification": build_theme_classification,
    "theme-discovery": build_theme_discovery,
}
JOB_TYPE_LABELS = {
    "market-summary": "시장 종합 해설",
    "daily-story": "오늘의 금융 이야기",
    "macro-analysis": "경제지표 해설",
    "market-leaders": "주도주 변화 해설",
    "theme-classification": "기업별 테마 분류",
    "theme-discovery": "신규 테마 조사",
}
