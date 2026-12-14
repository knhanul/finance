"""AI 요청 JSON 생성(요구사항 7.3, schema_version 1.0).

- 전체 DB 가 아니라 분석에 필요한 요약값만 넣는다.
- 각 데이터셋은 `ai_transfer` 권한이 allowed/conditional 일 때만 넣는다.
  필수 데이터셋이 막혀 있으면 작업을 만들지 않는다.
- 숫자는 프로그램이 계산한 값이며, AI 는 이 값만 사용하도록 검증기가 대조한다.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.licenses import LicenseBlockedError, blocked
from app.db.models import EconomicIndicatorCatalog, EconomicIndicatorValue, LeaderRun, MarketSummary
from app.services import leaders as leader_svc
from app.services.business_reports import DS_DOCUMENT
from app.services.financials import DS_FINANCIALS
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, STATE_LABELS

SCHEMA_VERSION = "1.0"
DATASET_TITLES = {
    DS_PRICES: "금융위원회 주식시세정보(공공데이터포털)",
    DS_INDEX: "한국투자증권 Open API 업종기간별시세",
    DS_MACRO: "한국은행 ECOS 통계",
    DS_FLOWS: "한국투자증권 Open API 투자자별 매매동향",
    DS_DOCUMENT: "금융감독원 OpenDART 사업보고서",
    DS_FINANCIALS: "금융감독원 OpenDART 정기보고서 재무정보",
    "dart/disclosure_list": "금융감독원 OpenDART 공시검색",
    "manual_news/metadata": "관리자 등록 기사 링크·자체 요약",
    "toss/minute_bars": "토스증권 Open API 1분봉(장중 잠정)",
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
    return [{"id": f"s{i + 1}", "type": "provider", "ref": f"{ds}/{d.isoformat()}", "title": DATASET_TITLES.get(ds, ds)}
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


def build_theme_analysis(session: Session, d: date) -> Built:
    """테마 온도 상위·상승·하락·생애주기 변화·신규 테마 → 테마 흐름 해설."""
    from app.db.models import ThemeEvidence, ThemeScore
    from app.services import theme_scores as ts

    rows = list(session.scalars(select(ThemeScore).where(ThemeScore.trade_date == d)))
    if not any(r.score is not None for r in rows):
        raise LookupError(f"{d} 테마 온도 계산 결과가 없습니다(themes.scores 먼저 실행)")
    # 점수는 계산에 쓴 모든 데이터셋에서 파생되므로 모두 필수. 사업보고서 발췌는 선택.
    used = sorted({ds for r in rows for ds in (r.datasets or [])})
    datasets, excluded = _gate(session, used, [DS_DOCUMENT])
    ov = ts.themes_overview(session, d, top=10)
    assert ov is not None
    keep = ("slug", "name", "score", "rank", "delta", "return_pct", "up_ratio", "member_count", "coverage",
            "lifecycle_label")

    def strip(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: it.get(k) for k in keep} for it in items]

    by_id = {r.theme_id: r for r in rows}
    top_members = {}
    for it in ov["hot"][:5]:
        r = by_id.get(it["id"])
        if r:
            top_members[it["slug"]] = [{k: x.get(k) for k in ("code", "name", "return_pct", "rel_pct")}
                                       for x in (r.metrics or {}).get("stocks", [])[:5]]
    req = _base("theme-analysis", d, datasets, excluded)
    req["subject"] = {"period_days": ts.validate_params(ts.active_version(session).params)["period"],
                      "themes_scored": ov["total_scored"]}
    req["metrics"] = {
        "hot": strip(ov["hot"]), "rising": strip(ov["rising"]), "declining": strip(ov["declining"]),
        "top_members": top_members,
        "score_note": ("테마 온도는 구성 종목의 시장 대비 수익률·거래대금 증가·상승 종목 비율·수급을 테마 간 백분위로 "
                       "합친 0~100 값. delta 는 5회 전 계산 대비 변화. 확보되지 않은 지표(뉴스·웹 관심도)는 제외하고 "
                       "재정규화함(coverage). 투자 추천이 아님."),
    }
    req["states"] = {"lifecycle_changes": [{k: c.get(k) for k in ("name", "from_label", "to_label", "score")}
                                           for c in ov["lifecycle_changes"]],
                     "new_themes": [{"name": t["name"], "score": t["score"]} for t in ov["new"]]}
    if DS_DOCUMENT in datasets:
        ev = {}
        for it in ov["hot"][:5]:
            ex = list(session.scalars(select(ThemeEvidence.excerpt).where(
                ThemeEvidence.theme_id == it["id"], ThemeEvidence.source_type == "business_report").limit(2)))
            if ex:
                ev[it["slug"]] = [x[:300] for x in ex]
        req["evidence_excerpts"] = ev
    return Built(req, datasets, excluded)


def build_hidden_growth(session: Session, d: date) -> Built:
    """숨은 상승주 탐색 결과(신규 발견·유형별 상위·조건 근거) → 해설. 투자 추천이 아님."""
    from app.db.models import HiddenScan
    from app.services import hidden as hs

    scan = session.get(HiddenScan, d)
    if scan is None:
        raise LookupError(f"{d} 숨은 상승주 탐색 결과가 없습니다(analysis.hidden 먼저 실행)")
    # 유형·점수는 탐색에 쓴 모든 데이터셋에서 파생되므로 모두 필수
    datasets, excluded = _gate(session, list(scan.datasets), [])
    keep_m = ("ret_60", "excess_60", "up_ratio_60", "trend_r2_60", "mdd_60", "avg_tv_20", "tv_pct", "high_pct_240",
              "flow_20_pct", "fin_q_op_yoy", "leader_rank_20")

    def strip(it: dict[str, Any]) -> dict[str, Any]:
        return {"code": it["code"], "name": it["name"], "market": it["market"], "score": it["score"],
                "coverage_pct": it["coverage_pct"], "types": it["types"], "new_types": it["new_types"],
                "reasons": it["reasons"], "metrics": {k: it["metrics"].get(k) for k in keep_m
                                                      if it["metrics"].get(k) is not None}}

    new_items, top = [], {}
    for t in hs.TYPE_LABELS:
        res = hs.results(session, d, type_=t, limit=200)
        fresh = [strip(i) for i in res["items"] if t in i["new_types"]]
        new_items.extend(x for x in fresh[:5] if x["code"] not in {y["code"] for y in new_items})
        if res["items"]:
            top[t] = [strip(i) for i in res["items"][:5]]
    req = _base("hidden-growth", d, datasets, excluded)
    req["subject"] = {"universe": scan.universe, "prev_scan_date": (scan.meta or {}).get("prev_date"),
                      "type_labels": hs.TYPE_LABELS}
    req["metrics"] = {
        "counts": scan.counts, "new_counts": (scan.meta or {}).get("new", {}),
        "new_discoveries": new_items[:15], "top_by_type": top,
        "metric_labels": {k: hs.METRICS[k]["label"] for k in keep_m},
        "score_note": ("점수는 시장 대비 초과수익·추세 안정성·상승일 비율·낙폭·변동성·수급의 백분위를 "
                       "가중 평균한 0~100 값. 확보되지 않은 지표(뉴스·관심도)는 제외하고 재정규화함(coverage_pct). "
                       "조건 충족은 과거 가격·거래 통계일 뿐 앞으로의 상승을 뜻하지 않음. 투자 추천이 아님."),
    }
    if not new_items and not top:
        raise LookupError("해설할 탐색 결과가 없습니다")
    return Built(req, datasets, excluded)


def build_historical_analysis(session: Session, d: date) -> Built:
    """과거 유사 시장(특징값이 가까운 과거 날짜와 그 뒤 흐름) → 해설. 예측이 아님."""
    from app.services import archive

    datasets, excluded = _gate(session, [DS_PRICES], [])
    markets = {}
    for m in archive.MARKETS:
        r = archive.similar(session, m, d, k=5)
        if r.get("available") and r.get("matches"):
            markets[m] = {k: r[k] for k in ("trade_date", "query", "candidates", "matches", "summary", "notes")}
    if not markets:
        raise LookupError(f"{d} 유사 시장 결과가 없습니다(archive.snapshots 실행·이력 확인)")
    req = _base("historical-analysis", d, datasets, excluded)
    req["subject"] = {"markets": list(markets), "horizons_days": list(archive.HORIZONS)}
    req["metrics"] = {
        "markets": markets,
        "feature_labels": {k: v["label"] for k, v in archive.FEATURES.items()},
        "method_note": ("특징값(최근 5·20·60일 수익률, 대형주와 중간 종목의 수익률 차, 상승 종목 비율, 변동성, "
                        "거래대금 변화, 250일 고점 대비 하락폭)을 표준화해 거리가 가까운 과거 날짜를 고름. "
                        "forward 는 그 날짜 이후 5·20·60·120거래일의 시가총액 가중 종목 수익률(%). "
                        "표본이 작고 예측이 아님."),
    }
    return Built(req, datasets, excluded)


def build_weekly_story(session: Session, d: date) -> Built:
    """주간 금융 리포트(저장된 결과 모음) → 한 주를 돌아보는 이야기. 리포트에 없는 숫자는 쓰지 않는다."""
    from sqlalchemy import select as _select

    from app.db.models import FinanceReport

    rep = session.scalar(_select(FinanceReport).where(FinanceReport.kind == "weekly", FinanceReport.period_end <= d)
                         .order_by(FinanceReport.period_end.desc()).limit(1))
    if rep is None or (d - rep.period_end).days > 7:
        raise LookupError(f"{d} 기준 주간 리포트가 없습니다(reports.build weekly 실행 필요)")
    sec = rep.sections or {}
    optional = sorted({x for k, v in sec.items() if k != "market" for x in (v.get("datasets") or [])} - {DS_PRICES})
    datasets, excluded = _gate(session, [DS_PRICES], optional)
    allowed = set(datasets)
    used = {k: {kk: vv for kk, vv in v.items() if kk != "datasets"} for k, v in sec.items()
            if set(v.get("datasets") or []) <= allowed}
    if "market" not in used:
        raise LookupError("주간 리포트에 시장 섹션이 없습니다")
    req = _base("weekly-story", rep.period_end, datasets, excluded)
    req["subject"] = {"period_start": rep.period_start.isoformat(), "period_end": rep.period_end.isoformat(),
                      "report_title": rep.title}
    req["metrics"] = {"sections": used,
                      "method_note": ("모든 값은 해당 주에 저장된 계산 결과다. 시장 ret_cw 는 "
                                      "시가총액 가중 종목 수익률을 "
                                      "일별로 이어 곱한 값(%), up_ratio_avg 는 상승 종목 비율 평균(%). "
                                      "주도주·테마는 주 마지막 계산일 순위, events·lifecycle_changes 는 주중 사건.")}
    return Built(req, datasets, excluded)


def build_radar_outlook(session: Session, d: date) -> Built:
    """Forward-looking interpretation of actual recorded radar signals, not a probability model."""
    from datetime import datetime, timedelta, time
    from app.core.timeutil import KST, now_kst
    from app.db.models import RadarSignal, Stock
    from app.services.radar import permitted
    datasets, excluded = _gate(session, [DS_INDEX], [])
    if not permitted(session):
        raise LookupError("KIS 장중 데이터 가공·저장 권한 미확인")
    start = datetime.combine(d, time(9), KST)
    end = min(start+timedelta(hours=6, minutes=30), now_kst())
    rows = session.execute(select(RadarSignal, Stock).join(Stock, Stock.id==RadarSignal.stock_id)
                           .where(RadarSignal.created_at>=start, RadarSignal.created_at<=end)
                           .order_by(RadarSignal.created_at.desc()).limit(500)).all()
    chosen = []
    seen = set()
    for signal, stock in rows:
        if stock.id in seen:
            continue
        seen.add(stock.id)
        chosen.append({"code": stock.short_code, "name": stock.name, "detected_at": signal.created_at.isoformat(), **signal.features})
        if len(chosen)>=10:
            break
    if not chosen:
        raise LookupError("해당 날짜에 저장된 장중 탐지 신호가 없습니다")
    req = _base("radar-outlook", d, datasets, excluded)
    req["data_as_of"] = max(signal.created_at for signal, _ in rows).astimezone(KST).isoformat()
    req["subject"] = {"trade_date": d.isoformat()}
    req["metrics"] = {"signals": chosen, "method_note": "관찰 목록 내 규칙 점수. 확률이나 현재가 아님. 탐지 당시 기준이며 장중 재확인 필요."}
    req["research_requests"] = ["입력에 없는 뉴스나 가격을 단정하지 마세요. 상승·횡보·하락 조건과 전망 무효화 조건을 분리하세요."]
    return Built(req, datasets, excluded)


SUBJECT_TYPES = {"theme-classification", "theme-discovery"}
BUILDERS: dict[str, Callable[..., Built]] = {
    "radar-outlook": build_radar_outlook,
    "market-summary": build_market_summary,
    "daily-story": build_daily_story,
    "macro-analysis": build_macro_analysis,
    "market-leaders": build_market_leaders,
    "theme-analysis": build_theme_analysis,
    "theme-classification": build_theme_classification,
    "theme-discovery": build_theme_discovery,
    "hidden-growth": build_hidden_growth,
    "historical-analysis": build_historical_analysis,
    "weekly-story": build_weekly_story,
}
JOB_TYPE_LABELS = {
    "radar-outlook": "장중 신호 전망 해설",
    "market-summary": "시장 종합 해설",
    "daily-story": "오늘의 금융 이야기",
    "macro-analysis": "경제지표 해설",
    "market-leaders": "주도주 변화 해설",
    "theme-analysis": "테마 흐름 해설",
    "theme-classification": "기업별 테마 분류",
    "theme-discovery": "신규 테마 조사",
    "hidden-growth": "숨은 상승주 해설",
    "historical-analysis": "과거 유사 시장 해설",
    "weekly-story": "주간 금융 이야기",
}


def build_forward_outlook(session: Session, d: date, phase: str) -> Built:
    from app.db.models import OutlookSnapshot
    from app.services.outlook import filtered
    from app.core.timeutil import now_kst
    row=session.get(OutlookSnapshot,(d,phase))
    if not row or row.target_date<now_kst().date():
        raise LookupError('유효한 전망 스냅샷 없음')
    payload,datasets=filtered(session,row,'ai_transfer')
    if not payload: raise LookupError('전망 외부 AI 전달 권한 미확인')
    excluded=[ds for ds in row.datasets if ds not in datasets]
    req=_base('outlook-'+phase,row.price_date,datasets,excluded)
    req['data_as_of']=row.generated_at.isoformat()
    req['subject']={'target_trade_date':d.isoformat(),'phase':phase}
    req['metrics']={**payload,'swing':payload['swing'][:12],'follow':payload['follow'][:10],'disclosures':payload.get('disclosures',[])[:20],'news':payload.get('news',[])[:12]}
    req['disclosures']=req['metrics'].pop('disclosures')
    req['disclosures_note']='공시 제목 및 접수일만 수집. 본문과 정정 여부 확인 전 방향 확정 금지.'
    req['research_requests']=['독립적인 뉴스 검색 기능이 실제 제공되는 경우에만 원문을 확인하고 URL과 발표일을 남기세요. 검색할 수 없으면 미확인이라고 표시하세요.', '상승·횡보·하락 및 무효화 조건을 watch_points에 구분하세요. 가격·확률·수익률을 만들어내지 마세요.']
    return Built(req,datasets,excluded)


BUILDERS.update({'outlook-pre':lambda s,d:build_forward_outlook(s,d,'pre'), 'outlook-post':lambda s,d:build_forward_outlook(s,d,'post')})
JOB_TYPE_LABELS.update({'outlook-pre':'장전 조건부 시장 전망','outlook-post':'다음 거래일 조건부 전망'})


# ── 장중·장 마감 이야기(토스 1분봉 스냅샷) ──────────────────────
LIVE_RESEARCH_REQUESTS = [
    "장중 잠정 수치입니다. 원인(왜 올랐는지·내렸는지)을 단정하지 마세요. "
    "뉴스·공시 원문을 직접 확인해 URL·제목·발표일을 남길 수 있을 때만 possible_causes 에 쓰고, "
    "그렇지 않으면 원인은 uncertainties 에 '확인 전'으로 쓰세요.",
    "입력에 없는 가격·지수·등락률·거래대금을 만들지 마세요. 거래대금·시가총액 가중 등락률은 '추정'이라고 표현하세요.",
    "장 마감 결과를 예측하거나 매수·매도를 권하지 마세요. "
    "확정 수치는 다음 영업일 확정 시세로 다시 정리된다고 밝히세요.",
]


def build_live_story(session: Session, d: date, phase: str, subject: str | None = None) -> Built:
    """intraday-story(phase=intraday) / close-story(phase=close). 오늘 날짜·새 스냅샷일 때만 만든다."""
    from app.ai.jobs import get_ai_settings
    from app.core.timeutil import now_kst
    from app.services import intraday_story as live
    from app.services.intraday import DS_MINUTE

    if not get_ai_settings(session).get("intraday_stories", True):
        raise LookupError("관리자 설정에서 장중·장 마감 이야기가 꺼져 있습니다(AI 설정 intraday_stories)")
    now = now_kst()
    if d != now.date():
        raise LookupError(f"장중·장 마감 이야기는 오늘({now.date()})만 만들 수 있습니다")
    job_type = live.INTRADAY if phase == "intraday" else live.CLOSE
    if phase == "intraday" and (not subject or not re.fullmatch(rf"{d.isoformat()}T\d\d:\d\d", subject)):
        raise ValueError("intraday-story subject 는 'YYYY-MM-DDTHH:MM'(오늘 날짜) 형식")
    snap = live.load_snapshot(session)
    if snap is None:
        raise LookupError("장중 스냅샷이 없습니다(intraday 워커 확인)")
    payload, computed_at = snap
    live.check_ready(payload, computed_at, phase, now)
    datasets, excluded = _gate(session, [DS_MINUTE], [DS_INDEX, DS_PRICES])
    req = _base(job_type, d, datasets, excluded)
    req["data_as_of"] = payload["as_of"] if phase == "intraday" else data_as_of(d)
    req["subject"] = {"trade_date": d.isoformat(), "phase": phase, "slot": subject[-5:] if subject else None,
                      "basis_label": live.basis_label(job_type, req["data_as_of"]),
                      "snapshot_as_of": payload["as_of"]}
    req["metrics"] = live.market_view(session, payload, include_index=DS_INDEX in datasets)
    comps: dict[str, Any] = {"earlier_today": live.earlier_today(session, d, req["data_as_of"])}
    if DS_PRICES in datasets:
        prev = {}
        for m in ("KOSPI", "KOSDAQ"):
            p = _prev_summary(session, d, m)
            if p:
                prev[m] = {"trade_date": p.trade_date.isoformat(), "breadth": p.metrics["breadth"],
                           "trading_value_display": p.metrics["trading_value"]["total_display"]}
        comps["last_confirmed_day"] = prev or None
    req["comparisons"] = comps
    req["limitations"] = live.LIMITATIONS
    req["research_requests"] = LIVE_RESEARCH_REQUESTS
    return Built(req, datasets, excluded)


SUBJECT_TYPES.add("intraday-story")
BUILDERS.update({
    "intraday-story": lambda s, d, subject: build_live_story(s, d, "intraday", subject),
    "close-story": lambda s, d: build_live_story(s, d, "close"),
})
JOB_TYPE_LABELS.update({"intraday-story": "장중 이야기", "close-story": "장 마감 이야기"})
