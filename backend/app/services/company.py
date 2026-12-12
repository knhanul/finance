"""기업 상세(요구사항 §v0.5 기업 상세 페이지·재무 분석).

섹션마다 계산에 쓴 데이터셋(`datasets`)을 함께 돌려준다. 공개 여부(public_web 권한) 판단은 호출하는 API 가 한다.
값이 없으면 None — 임의 값으로 채우지 않는다.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    BusinessReport,
    BusinessReportSection,
    Company,
    HiddenScan,
    HiddenStockScore,
    LeaderRun,
    LeaderScore,
    Stock,
    StockPriceDaily,
    Theme,
    ThemeStock,
)
from app.services import financials as fin
from app.services import hidden as hidden_svc
from app.services import leaders as leader_svc
from app.services.business_reports import DS_DOCUMENT, SECTION_LABELS
from app.services.market import DS_PRICES, fmt_krw

DS_COMPANY = "dart/company"
SECURITY_LABELS = {"stock": "보통주", "preferred": "우선주", "etf": "ETF", "etn": "ETN", "reit": "리츠",
                   "spac": "스팩", "infra": "인프라펀드", "other": "기타", "unknown": "미분류"}
REPORT_SECTIONS = ("overview", "products", "sales", "new_business")
EXCERPT_CHARS = 900


def find_stock(session: Session, code: str) -> Stock | None:
    # 상장 종목 우선, 같은 단축코드가 재사용된 경우 최신 행
    return session.scalar(select(Stock).where(Stock.short_code == code)
                          .order_by((Stock.status == "listed").desc(), Stock.id.desc()).limit(1))


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def price_section(session: Session, stock_id: int, *, days: int = 260) -> dict[str, Any] | None:
    rows = list(session.execute(
        select(StockPriceDaily.trade_date, StockPriceDaily.close, StockPriceDaily.change_rate,
               StockPriceDaily.trading_value, StockPriceDaily.market_cap)
        .where(StockPriceDaily.stock_id == stock_id, StockPriceDaily.provider_code == "public_data",
               StockPriceDaily.adjusted.is_(False))
        .order_by(StockPriceDaily.trade_date.desc()).limit(days)))
    if not rows:
        return None
    rows.reverse()
    last = rows[-1]
    closes = [float(r.close) for r in rows if r.close is not None]
    tvs = [float(r.trading_value) for r in rows[-20:] if r.trading_value is not None]
    return {
        "trade_date": last.trade_date.isoformat(), "close": _f(last.close), "change_rate": _f(last.change_rate),
        "market_cap": int(last.market_cap) if last.market_cap is not None else None,
        "market_cap_display": fmt_krw(int(last.market_cap)) if last.market_cap else None,
        "avg_tv_20_display": fmt_krw(int(sum(tvs) / len(tvs))) if tvs else None,
        "high": max(closes) if closes else None, "low": min(closes) if closes else None,
        "series": [{"date": r.trade_date.isoformat(), "close": _f(r.close)} for r in rows],
        "note": "종가는 수정주가가 아닌 원 자료입니다(액면분할 등이 있으면 끊어져 보일 수 있음).",
        "datasets": [DS_PRICES],
    }


def leader_section(session: Session, stock_id: int) -> dict[str, Any] | None:
    main = leader_svc.validate_params(leader_svc.active_version(session).params)["main_period"]
    row = session.scalar(select(LeaderScore).where(LeaderScore.stock_id == stock_id, LeaderScore.period == main)
                         .order_by(LeaderScore.trade_date.desc()).limit(1))
    if row is None:
        return None
    run = session.get(LeaderRun, (row.trade_date, main))
    return {"trade_date": row.trade_date.isoformat(), "period": main, "score": row.score, "rank_all": row.rank_all,
            "ranked": run.ranked if run else None, "labels": row.labels,
            "label_names": [leader_svc.LABELS.get(x, x) for x in row.labels],
            "datasets": list(run.datasets) if run else [DS_PRICES]}


def hidden_section(session: Session, stock_id: int) -> dict[str, Any] | None:
    d = hidden_svc.latest_scan_date(session)
    if d is None:
        return None
    scan = session.get(HiddenScan, d)
    row = session.get(HiddenStockScore, (d, stock_id))
    hist = [h for h in hidden_svc.stock_history(session, stock_id, limit=120) if h["types"]]
    if row is None and not hist:
        return None
    return {"trade_date": d.isoformat(), "score": row.score if row else None,
            "coverage_pct": row.coverage_pct if row else None,
            "types": row.types if row else [], "reasons": row.reasons if row else {},
            "metrics": row.metrics if row else {}, "history": hist[:40],
            "datasets": list(scan.datasets) if scan else [DS_PRICES]}


def themes_section(session: Session, stock_id: int) -> list[dict[str, Any]]:
    rows = session.execute(select(Theme.slug, Theme.name, ThemeStock.relation_type, ThemeStock.relevance_score)
                           .join(ThemeStock, ThemeStock.theme_id == Theme.id)
                           .where(ThemeStock.stock_id == stock_id, ThemeStock.status == "active",
                                  Theme.status == "active")
                           .order_by(ThemeStock.relevance_score.desc().nulls_last()))
    return [{"slug": s, "name": n, "relation_type": r, "relevance_score": float(v) if v is not None else None}
            for s, n, r, v in rows]


def report_section(session: Session, company_id: int) -> dict[str, Any] | None:
    rep = session.scalar(select(BusinessReport).where(BusinessReport.company_id == company_id)
                         .order_by(BusinessReport.rcept_date.desc()).limit(1))
    if rep is None:
        return None
    secs = dict(session.execute(select(BusinessReportSection.section_key, BusinessReportSection.text)
                                .where(BusinessReportSection.report_id == rep.id,
                                       BusinessReportSection.section_key.in_(REPORT_SECTIONS))).all())
    items = [{"key": k, "label": SECTION_LABELS.get(k, k), "excerpt": secs[k][:EXCERPT_CHARS],
              "truncated": len(secs[k]) > EXCERPT_CHARS} for k in REPORT_SECTIONS if secs.get(k)]
    return {"rcept_no": rep.rcept_no, "report_name": rep.report_name, "rcept_date": rep.rcept_date.isoformat(),
            "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rep.rcept_no}", "sections": items,
            "datasets": [DS_DOCUMENT]}


def company_detail(session: Session, code: str, *, as_of: date | None = None) -> dict[str, Any] | None:
    st = find_stock(session, code)
    if st is None:
        return None
    comp = session.get(Company, st.company_id) if st.company_id else None
    out: dict[str, Any] = {
        "stock": {"code": st.short_code, "name": st.name, "market": st.market,
                  "security_type": st.security_type, "security_label": SECURITY_LABELS.get(st.security_type),
                  "status": st.status, "listing_date": st.listing_date.isoformat() if st.listing_date else None,
                  "is_suspended": st.is_suspended, "is_administrative": st.is_administrative},
        "company": None, "price": price_section(session, st.id), "financials": None,
        "leader": leader_section(session, st.id), "hidden": hidden_section(session, st.id),
        "themes": themes_section(session, st.id), "report": None, "relations": [],
    }
    if comp is not None:
        out["company"] = {"name": comp.name, "name_eng": comp.name_eng, "ceo_name": comp.ceo_name,
                          "est_date": comp.est_date.isoformat() if comp.est_date else None,
                          "acc_month": comp.acc_month, "homepage": comp.homepage, "induty_code": comp.induty_code,
                          "datasets": [DS_COMPANY]}
        cap = (out["price"] or {}).get("market_cap")
        f = fin.company_financials(session, comp.id, market_cap=cap, as_of=as_of)
        if f is not None:
            f["datasets"] = [fin.DS_FINANCIALS] + ([DS_PRICES] if cap else [])
            out["financials"] = f
        out["report"] = report_section(session, comp.id)
        from app.services import relations as rel_svc  # 순환 import 방지

        out["relations"] = rel_svc.company_relations(session, comp.id)
    return out
