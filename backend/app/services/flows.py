"""투자자 수급 수집·분석(요구사항 6.5).

- 수량(주)은 단위가 명확하다. 종목별 금액은 `순매수 수량 × 종가` 추정치로 계산한다(평균 체결가와 차이 있음).
- 제공처 순매수 대금 원값(*_value_raw)은 단위가 문서로 확인되지 않았다. 종목별 데이터의
  `수량×종가 / 원값` 비율 중앙값으로 단위를 판정하고, 판정되지 않으면 금액을 표시하지 않는다.
- 거래대금 증가와 실제 순매수를 구분해 함께 제시하고, 확인된 자금 이동으로 단정하지 않는다.
"""

from __future__ import annotations

import logging
import statistics
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import InvestorFlowDaily, MarketInvestorFlow, SectorCode, Stock, StockPriceDaily, SystemSetting
from app.providers.base import ProviderError
from app.providers.kis import INVESTOR_MARKET_PARAMS, KisProvider
from app.services.market import EQUITY_TYPES, _prev_price_dates, _r, fmt_krw

log = logging.getLogger(__name__)

DS_FLOWS = "kis/investor_flows"
INVESTORS = ("foreign", "institution", "individual")
INVESTOR_LABELS = {"foreign": "외국인", "institution": "기관", "individual": "개인"}
UNIT_SETTING = "kis_flow_value_unit"
UNIT_FACTORS = {"won": 1, "thousand_won": 1_000, "million_won": 1_000_000}
UNIT_LABELS = {"won": "원", "thousand_won": "천원", "million_won": "백만원"}
DEFAULT_UNIVERSE = 300


# ── 수집 ───────────────────────────────────────────────────────
def _upsert(session: Session, model, keys: dict[str, Any], r: dict[str, Any]) -> None:
    cols = ("foreign_net_qty", "institution_net_qty", "individual_net_qty", "foreign_net_value_raw",
            "institution_net_value_raw", "individual_net_value_raw", "extra")
    values = {**keys, **{c: r.get(c) for c in cols}}
    if model is InvestorFlowDaily:
        values["close"] = r.get("close")
    stmt = insert(model).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=list(keys),
        set_={k: getattr(stmt.excluded, k) for k in values if k not in keys} | {"collected_at": func.now()})
    session.execute(stmt)


def collect_market_flows(session: Session, provider: KisProvider, day: date) -> dict[str, Any]:
    out = {}
    for market in INVESTOR_MARKET_PARAMS:
        rows = provider.get_investor_daily_by_market(market, day)
        for r in rows:
            _upsert(session, MarketInvestorFlow,
                    {"market": market, "trade_date": r["trade_date"], "provider_code": "kis"}, r)
        out[market] = len(rows)
    session.commit()
    return {"base_date": day.isoformat(), "rows": out}


def flow_universe(session: Session, d: date, size: int) -> list[Stock]:
    """직전 20거래일 평균 거래대금 상위 종목(보통주·우선주, 코스피·코스닥)."""
    dates = [d] + _prev_price_dates(session, d, 19)
    q = (select(Stock, func.avg(StockPriceDaily.trading_value).label("tv"))
         .join(StockPriceDaily, StockPriceDaily.stock_id == Stock.id)
         .where(StockPriceDaily.trade_date.in_(dates), StockPriceDaily.provider_code == "public_data",
                StockPriceDaily.adjusted.is_(False), Stock.status == "listed",
                Stock.security_type.in_(EQUITY_TYPES), Stock.market.in_(tuple(INVESTOR_MARKET_PARAMS)))
         .group_by(Stock.id).order_by(func.avg(StockPriceDaily.trading_value).desc()).limit(size))
    return [s for s, _ in session.execute(q)]


def collect_stock_flows(session: Session, provider: KisProvider, start: date, end: date, *,
                        codes: list[str] | None = None, universe_size: int = DEFAULT_UNIVERSE) -> dict[str, Any]:
    if codes:
        stocks = list(session.scalars(select(Stock).where(Stock.short_code.in_(codes), Stock.status == "listed")))
    else:
        stocks = flow_universe(session, end, universe_size)
    if not stocks:
        raise LookupError("수급 수집 대상 종목이 없습니다(종목 마스터·일별 시세 먼저 수집)")
    rows = 0
    failed: list[dict[str, str]] = []
    for s in stocks:
        try:
            data = provider.get_investor_by_stock_daily(s.short_code, start, end)
        except ProviderError as e:
            # 개별 종목 오류는 기록하고 계속(인증 오류 등 전체 실패는 아래에서 판단)
            failed.append({"code": s.short_code, "error": e.code or "error"})
            if len(failed) >= 20 and not rows:
                raise
            continue
        for r in data:
            _upsert(session, InvestorFlowDaily,
                    {"stock_id": s.id, "trade_date": r["trade_date"], "provider_code": "kis"}, r)
        rows += len(data)
        session.commit()
    return {"stocks": len(stocks), "rows": rows, "failed": failed[:50], "failed_count": len(failed)}


# ── 금액 단위 판정 ─────────────────────────────────────────────
def infer_value_unit(session: Session, *, sample: int = 2000) -> dict[str, Any]:
    """종목별 행에서 (순매수 수량×종가)/(순매수 대금 원값) 비율 중앙값으로 원값 단위를 판정한다."""
    q = (select(InvestorFlowDaily.foreign_net_qty, InvestorFlowDaily.close, InvestorFlowDaily.foreign_net_value_raw)
         .where(InvestorFlowDaily.foreign_net_qty.is_not(None), InvestorFlowDaily.close.is_not(None),
                InvestorFlowDaily.foreign_net_value_raw.is_not(None), InvestorFlowDaily.foreign_net_value_raw != 0)
         .order_by(InvestorFlowDaily.trade_date.desc()).limit(sample))
    ratios = []
    for qty, close, raw in session.execute(q):
        est = float(qty) * float(close)
        if abs(est) < 1e8 or (est > 0) != (raw > 0):  # 1억원 미만·부호 불일치 행은 비율이 불안정
            continue
        ratios.append(est / float(raw))
    if len(ratios) < 30:
        return {"unit": None, "samples": len(ratios), "note": "판정 표본 부족(30건 미만)"}
    med = statistics.median(ratios)
    for unit, factor in UNIT_FACTORS.items():
        if factor / 3 <= med <= factor * 3:
            return {"unit": unit, "samples": len(ratios), "median_ratio": round(med, 3),
                    "note": "수량×종가 추정 금액과 비교한 판정(평균 체결가 차이로 비율이 1배와 정확히 같지 않음)"}
    return {"unit": None, "samples": len(ratios), "median_ratio": round(med, 3), "note": "알려진 단위와 맞지 않음"}


def value_unit(session: Session) -> dict[str, Any]:
    """관리자 설정이 있으면 그 값(confirmed), 없으면 자동 판정(inferred), 둘 다 없으면 None."""
    row = session.get(SystemSetting, UNIT_SETTING)
    if row and isinstance(row.value, dict) and row.value.get("unit") in UNIT_FACTORS:
        return {"unit": row.value["unit"], "source": "admin"}
    inf = infer_value_unit(session)
    return {"unit": inf["unit"], "source": "inferred" if inf["unit"] else None, "inference": inf}


def _won(raw: Any, unit: str | None) -> int | None:
    if raw is None or unit is None:
        return None
    return int(Decimal(raw) * UNIT_FACTORS[unit])


# ── 분석 ───────────────────────────────────────────────────────
def market_flow_metrics(session: Session, d: date, market: str, unit: str | None) -> dict[str, Any] | None:
    rows = list(session.scalars(
        select(MarketInvestorFlow).where(MarketInvestorFlow.market == market, MarketInvestorFlow.provider_code == "kis",
                                         MarketInvestorFlow.trade_date <= d)
        .order_by(MarketInvestorFlow.trade_date.desc()).limit(20)))
    if not rows or rows[0].trade_date != d:
        return None

    def amounts(r: MarketInvestorFlow) -> dict[str, Any]:
        out = {}
        for inv in INVESTORS:
            raw = getattr(r, f"{inv}_net_value_raw")
            won = _won(raw, unit)
            out[inv] = {"net_value": won, "net_value_display": fmt_krw(won), "net_value_raw": _r(raw, 0),
                        "net_qty": getattr(r, f"{inv}_net_qty")}
        return out

    def cum(n: int) -> dict[str, Any] | None:
        if len(rows) < n:
            return None
        out = {}
        for inv in INVESTORS:
            vals = [getattr(r, f"{inv}_net_value_raw") for r in rows[:n]]
            raw = sum(Decimal(v) for v in vals if v is not None)
            won = _won(raw, unit)
            out[inv] = {"net_value": won, "net_value_display": fmt_krw(won), "net_value_raw": _r(raw, 0)}
        return out

    return {
        "available": True, "trade_date": d.isoformat(), "today": amounts(rows[0]),
        "cumulative_5d": cum(5), "cumulative_20d": cum(20), "days_available": len(rows),
        "series": [{"trade_date": r.trade_date.isoformat(),
                    **{inv: _won(getattr(r, f"{inv}_net_value_raw"), unit) for inv in INVESTORS},
                    **{f"{inv}_raw": _r(getattr(r, f"{inv}_net_value_raw"), 0) for inv in INVESTORS}}
                   for r in reversed(rows)],
        "unit": unit, "unit_label": UNIT_LABELS.get(unit or "", None),
        "note": None if unit else "제공처 순매수 대금 단위가 확인되지 않아 원값만 저장 — 금액 표시는 단위 확인 후",
    }


def _stock_window(session: Session, d: date, n: int) -> list[date]:
    return sorted([d] + _prev_price_dates(session, d, n - 1))


def stock_flow_table(session: Session, d: date, n: int = 5, *, limit: int = 15) -> dict[str, Any]:
    """종목별 N거래일 누적 순매수 추정(수량×종가) 상위·하위, 시가총액·거래대금 대비 비율."""
    window = _stock_window(session, d, n)
    q = (select(InvestorFlowDaily.stock_id, InvestorFlowDaily.trade_date, InvestorFlowDaily.close,
                InvestorFlowDaily.foreign_net_qty, InvestorFlowDaily.institution_net_qty,
                InvestorFlowDaily.individual_net_qty)
         .where(InvestorFlowDaily.trade_date.in_(window), InvestorFlowDaily.provider_code == "kis"))
    agg: dict[int, dict[str, Any]] = defaultdict(lambda: {"days": 0, **{inv: 0.0 for inv in INVESTORS}})
    for sid, _td, close, fq, iq, pq in session.execute(q):
        if close is None:
            continue
        a = agg[sid]
        a["days"] += 1
        for inv, qty in zip(INVESTORS, (fq, iq, pq), strict=True):
            a[inv] += float(qty or 0) * float(close)
    if not agg:
        return {"available": False, "note": "종목별 수급 데이터 없음(kis.investor_flows 수집 필요)"}
    need = max(1, int(n * 0.8))
    agg = {k: v for k, v in agg.items() if v["days"] >= need}
    info = {s.id: s for s in session.scalars(select(Stock).where(Stock.id.in_(list(agg))))}
    prices = {sid: (cap, tv) for sid, cap, tv in session.execute(
        select(StockPriceDaily.stock_id, StockPriceDaily.market_cap, StockPriceDaily.trading_value)
        .where(StockPriceDaily.trade_date == d, StockPriceDaily.provider_code == "public_data",
               StockPriceDaily.adjusted.is_(False), StockPriceDaily.stock_id.in_(list(agg))))}
    tv_sum = dict(session.execute(
        select(StockPriceDaily.stock_id, func.sum(StockPriceDaily.trading_value))
        .where(StockPriceDaily.trade_date.in_(window), StockPriceDaily.provider_code == "public_data",
               StockPriceDaily.adjusted.is_(False), StockPriceDaily.stock_id.in_(list(agg)))
        .group_by(StockPriceDaily.stock_id)).all())
    items = []
    for sid, a in agg.items():
        s = info.get(sid)
        if s is None:
            continue
        cap = (prices.get(sid) or (None, None))[0]
        tv = tv_sum.get(sid)
        fi = a["foreign"] + a["institution"]
        items.append({
            "code": s.short_code, "name": s.name, "market": s.market,
            "foreign_est": int(a["foreign"]), "institution_est": int(a["institution"]),
            "individual_est": int(a["individual"]),
            "foreign_institution_est": int(fi), "foreign_institution_display": fmt_krw(fi),
            "to_market_cap_pct": _r(fi / int(cap) * 100, 3) if cap else None,
            "to_trading_value_pct": _r(fi / int(tv) * 100, 2) if tv else None,
            "sector_code": (s.flags or {}).get("지수업종중분류"),
        })
    items.sort(key=lambda x: x["foreign_institution_est"], reverse=True)
    sectors: dict[str, dict[str, Any]] = defaultdict(lambda: {"stocks": 0, "foreign_institution_est": 0})
    for it in items:
        sc = it["sector_code"]
        if sc and sc not in ("0", "0000"):
            sectors[sc]["stocks"] += 1
            sectors[sc]["foreign_institution_est"] += it["foreign_institution_est"]
    names = dict(session.execute(select(SectorCode.code, SectorCode.name)).all())
    sector_items = sorted(({"sector_code": k, "name": names.get(k), **v,
                            "foreign_institution_display": fmt_krw(v["foreign_institution_est"])}
                           for k, v in sectors.items() if v["stocks"] >= 3),
                          key=lambda x: x["foreign_institution_est"], reverse=True)
    return {
        "available": True, "period_days": n, "window": [w.isoformat() for w in window], "stocks": len(items),
        "top_buy": items[:limit], "top_sell": list(reversed(items[-limit:])) if len(items) > limit else [],
        "sectors": {"top_buy": sector_items[:5], "top_sell": list(reversed(sector_items[-5:]))
                    if len(sector_items) > 5 else []},
        "method": "외국인+기관 순매수 수량 × 당일 종가 합계(추정치, 평균 체결가와 다를 수 있음)",
        "coverage_note": "수집 대상(거래대금 상위 종목)만 포함 — 전체 시장 합계가 아님",
    }


def tv_vs_flow_note() -> str:
    return ("거래대금 증가는 매수·매도 양쪽 거래가 늘어난 것이며 순매수(자금 유입)와 같지 않다. "
            "순매수도 특정 투자자 집단의 거래 결과일 뿐 확인된 자금 이동으로 단정하지 않는다.")


def flows_overview(session: Session, d: date) -> dict[str, Any]:
    unit = value_unit(session)
    markets = {m: market_flow_metrics(session, d, m, unit["unit"]) for m in INVESTOR_MARKET_PARAMS}
    from app.services.market import latest_price_date

    pd_ = latest_price_date(session, d)
    ds = min(d, pd_) if pd_ else d  # 종목 비율 계산은 시세가 있는 날 기준
    return {
        "trade_date": d.isoformat(),
        "unit": {"unit": unit["unit"], "source": unit["source"], "label": UNIT_LABELS.get(unit["unit"] or "")},
        "markets": {m: v for m, v in markets.items() if v},
        "stock_base_date": ds.isoformat(),
        "stocks_5d": stock_flow_table(session, ds, 5),
        "stocks_20d": stock_flow_table(session, ds, 20, limit=10),
        "note": tv_vs_flow_note(),
    }


def latest_flow_date(session: Session) -> date | None:
    a = session.scalar(select(func.max(MarketInvestorFlow.trade_date)))
    b = session.scalar(select(func.max(InvestorFlowDaily.trade_date)))
    return max([x for x in (a, b) if x], default=None)


def default_flow_window(end: date, days: int = 7) -> tuple[date, date]:
    return end - timedelta(days=days), end
