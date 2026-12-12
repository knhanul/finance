"""시장 지수·휴장일·업종코드 저장과 시장 종합 분석(요구사항 6.1).

모든 값은 DB 에 저장된 수집 데이터로만 계산한다. 데이터가 부족한 항목은 None 과 사유를 남기고
추정값을 만들지 않는다. 결과는 market_summaries 에 저장되어 화면과 AI 요청의 근거가 된다.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import (
    EconomicIndicatorCatalog,
    EconomicIndicatorValue,
    MarketCalendar,
    MarketIndexDaily,
    MarketSummary,
    SectorCode,
    Stock,
    StockPriceDaily,
)
from app.providers.kis import INDEX_CODES, KisProvider, normalize_holiday_row

ALGORITHM_VERSION = "ms-1"
MARKET_INDEX = {"KOSPI": "0001", "KOSDAQ": "1001"}
EQUITY_TYPES = ("stock", "preferred", "unknown")
LIMIT_MOVE = Decimal("29.5")  # 가격제한폭 ±30% 근접
LARGE_CAP_COUNT = 100
MIN_TRADING_VALUE_FOR_MOVERS = 100_000_000  # 1억원 미만 거래 종목은 등락 상위에서 제외(극소 거래 왜곡 방지)
MACRO_KEYS = ("base_rate", "ktb_3y", "ktb_10y", "usd_krw")
DS_PRICES = "public_data/stock_price_info"
DS_INDEX = "kis/domestic_quotes"
DS_MACRO = "ecos/statistics"


# ── 수집 ───────────────────────────────────────────────────────
def collect_kis_index(session: Session, provider: KisProvider, index_code: str, start: date, end: date
                      ) -> dict[str, Any]:
    rows = provider.get_index_daily(index_code, start, end)
    prev = session.scalar(
        select(MarketIndexDaily).where(MarketIndexDaily.index_code == index_code,
                                       MarketIndexDaily.provider_code == "kis",
                                       MarketIndexDaily.trade_date < start)
        .order_by(MarketIndexDaily.trade_date.desc()).limit(1))
    prev_close = prev.close if prev else None
    written = 0
    for r in rows:
        close = Decimal(r["close"]) if r["close"] else None
        change = change_rate = None
        if close is not None and prev_close:
            change = close - prev_close
            change_rate = (change / prev_close * 100).quantize(Decimal("0.0001"))
        values = {
            "index_code": index_code, "trade_date": r["trade_date"], "provider_code": "kis",
            "name": INDEX_CODES.get(index_code), "open": r["open"], "high": r["high"], "low": r["low"],
            "close": close, "change": change, "change_rate": change_rate, "volume": r["volume"],
            "trading_value_raw": r["trading_value"], "extra": r["extra"],
        }
        stmt = insert(MarketIndexDaily).values(**values)
        stmt = stmt.on_conflict_do_update(
            index_elements=["index_code", "trade_date", "provider_code"],
            set_={k: getattr(stmt.excluded, k) for k in values if k not in ("index_code", "trade_date",
                                                                             "provider_code")}
            | {"collected_at": func.now()})
        session.execute(stmt)
        prev_close = close if close is not None else prev_close
        written += 1
    session.commit()
    return {"index_code": index_code, "rows": written}


def collect_kis_holidays(session: Session, provider: KisProvider, base_date: date) -> dict[str, Any]:
    """KIS 휴장일조회 결과로 개장일 달력을 갱신(KIS 값이 공공데이터 추정보다 우선)."""
    rows = [normalize_holiday_row(r) for r in provider.get_holidays(base_date)]
    for r in rows:
        stmt = insert(MarketCalendar).values(trade_date=r["trade_date"], market="KRX", is_open=r["is_open"],
                                             source="kis", note=r["note"])
        stmt = stmt.on_conflict_do_update(index_elements=["trade_date", "market"],
                                          set_={"is_open": stmt.excluded.is_open, "source": "kis",
                                                "note": stmt.excluded.note, "updated_at": func.now()})
        session.execute(stmt)
    session.commit()
    return {"base_date": base_date.isoformat(), "days": len(rows), "open_days": sum(r["is_open"] for r in rows)}


def sync_sector_codes(session: Session, provider: KisProvider) -> dict[str, Any]:
    codes = provider.download_sector_master()
    for code, name in codes.items():
        stmt = insert(SectorCode).values(code=code, name=name, source="kis_idxcode")
        stmt = stmt.on_conflict_do_update(index_elements=["code"],
                                          set_={"name": stmt.excluded.name, "updated_at": func.now()})
        session.execute(stmt)
    session.commit()
    return {"codes": len(codes)}


# ── 기준일 ─────────────────────────────────────────────────────
def latest_price_date(session: Session, on_or_before: date | None = None) -> date | None:
    q = select(func.max(StockPriceDaily.trade_date)).where(StockPriceDaily.provider_code == "public_data",
                                                           StockPriceDaily.adjusted.is_(False))
    if on_or_before:
        q = q.where(StockPriceDaily.trade_date <= on_or_before)
    return session.scalar(q)


def _prev_price_dates(session: Session, d: date, n: int) -> list[date]:
    return list(session.scalars(
        select(StockPriceDaily.trade_date).where(StockPriceDaily.provider_code == "public_data",
                                                 StockPriceDaily.adjusted.is_(False),
                                                 StockPriceDaily.trade_date < d)
        .group_by(StockPriceDaily.trade_date).order_by(StockPriceDaily.trade_date.desc()).limit(n)))


# ── 표시 형식 ──────────────────────────────────────────────────
def fmt_krw(won: int | float | Decimal | None) -> str | None:
    """원 → '1조 2,345억원' 형식(억 미만 반올림). AI 가 단위를 새로 계산하지 않도록 함께 전달한다."""
    if won is None:
        return None
    eok = int(round(float(won) / 100_000_000))
    jo, rest = divmod(abs(eok), 10_000)
    sign = "-" if eok < 0 else ""
    if jo and rest:
        return f"{sign}{jo}조 {rest:,}억원"
    if jo:
        return f"{sign}{jo}조원"
    return f"{sign}{rest:,}억원"


def _r(x: Any, nd: int = 2) -> float | None:
    if x is None:
        return None
    return round(float(x), nd)


# ── 시장 종합 분석 ─────────────────────────────────────────────
def _load_day(session: Session, d: date) -> list[dict[str, Any]]:
    q = (select(Stock.id, Stock.short_code, Stock.name, Stock.market, Stock.flags, StockPriceDaily.close,
                StockPriceDaily.change_rate, StockPriceDaily.trading_value, StockPriceDaily.market_cap)
         .join(StockPriceDaily, StockPriceDaily.stock_id == Stock.id)
         .where(StockPriceDaily.trade_date == d, StockPriceDaily.provider_code == "public_data",
                StockPriceDaily.adjusted.is_(False), Stock.security_type.in_(EQUITY_TYPES),
                Stock.market.in_(tuple(MARKET_INDEX))))
    out = []
    for sid, code, name, market, flags, close, rate, tv, cap in session.execute(q):
        out.append({"stock_id": sid, "code": code, "name": name, "market": market, "flags": flags or {},
                    "close": close, "rate": rate, "tv": int(tv or 0), "cap": int(cap or 0)})
    return out


def _market_tv(session: Session, d: date, market: str) -> int | None:
    v = session.scalar(
        select(func.sum(StockPriceDaily.trading_value))
        .join(Stock, Stock.id == StockPriceDaily.stock_id)
        .where(StockPriceDaily.trade_date == d, StockPriceDaily.provider_code == "public_data",
               StockPriceDaily.adjusted.is_(False), Stock.market == market,
               Stock.security_type.in_(EQUITY_TYPES)))
    return int(v) if v is not None else None


def _highs_lows(session: Session, d: date, market: str, today: dict[int, Decimal]) -> dict[str, Any]:
    """52주(직전 365일) 종가 기준 신고가·신저가. 이력 200거래일 이상 종목만 판단."""
    q = (select(StockPriceDaily.stock_id, func.max(StockPriceDaily.close), func.min(StockPriceDaily.close),
                func.count())
         .join(Stock, Stock.id == StockPriceDaily.stock_id)
         .where(StockPriceDaily.trade_date >= d - timedelta(days=365), StockPriceDaily.trade_date < d,
                StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False),
                Stock.market == market)
         .group_by(StockPriceDaily.stock_id))
    eligible = highs = lows = 0
    for sid, mx, mn, cnt in session.execute(q):
        if cnt < 200 or sid not in today or today[sid] is None:
            continue
        eligible += 1
        if today[sid] > mx:
            highs += 1
        if today[sid] < mn:
            lows += 1
    if eligible == 0:
        return {"new_high_52w": None, "new_low_52w": None, "eligible": 0,
                "note": "과거 시세 200거래일 이상 보유 종목 없음 — 계산하지 않음"}
    return {"new_high_52w": highs, "new_low_52w": lows, "eligible": eligible, "note": "원주가 종가 기준"}


def _index_metrics(session: Session, market: str, d: date) -> dict[str, Any] | None:
    code = MARKET_INDEX[market]
    rows = list(session.scalars(
        select(MarketIndexDaily).where(MarketIndexDaily.index_code == code, MarketIndexDaily.provider_code == "kis",
                                       MarketIndexDaily.trade_date <= d)
        .order_by(MarketIndexDaily.trade_date.desc()).limit(21)))
    if not rows or rows[0].trade_date != d:
        return None
    t = rows[0]
    rates = [float(r.change_rate) for r in rows[:20] if r.change_rate is not None]
    vol = round(statistics.stdev(rates) * math.sqrt(252), 2) if len(rates) >= 20 else None
    prev_close = rows[1].close if len(rows) > 1 else None
    intraday = None
    if t.high is not None and t.low is not None and prev_close:
        intraday = _r((t.high - t.low) / prev_close * 100)
    return {"index_code": code, "name": t.name, "close": _r(t.close), "change": _r(t.change),
            "change_rate": _r(t.change_rate), "intraday_range_pct": intraday,
            "volatility_20d_annualized_pct": vol,
            "volatility_note": None if vol is not None else "지수 등락률 20거래일 미만 — 계산하지 않음"}


def _stock_brief(x: dict[str, Any]) -> dict[str, Any]:
    return {"code": x["code"], "name": x["name"], "close": _r(x["close"], 0), "change_rate": _r(x["rate"]),
            "trading_value": x["tv"], "trading_value_display": fmt_krw(x["tv"])}


def _sector_metrics(session: Session, rows: list[dict[str, Any]]) -> dict[str, Any]:
    names = dict(session.execute(select(SectorCode.code, SectorCode.name)).all())
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for x in rows:
        code = x["flags"].get("지수업종중분류") or x["flags"].get("지수업종대분류")
        if code and code not in ("0000", "0"):
            groups[code].append(x)
    if not groups:
        return {"items": None, "note": "종목 마스터에 KIS 업종 분류가 없음(kis.master_sync 필요)"}
    total_tv = sum(x["tv"] for x in rows) or 1
    items = []
    for code, xs in groups.items():
        if len(xs) < 5:
            continue
        pc = [(x["cap"] / (1 + float(x["rate"]) / 100), float(x["rate"])) for x in xs if x["rate"] is not None
              and x["cap"]]
        wsum = sum(w for w, _ in pc)
        if not wsum:
            continue
        tv = sum(x["tv"] for x in xs)
        items.append({"sector_code": code, "name": names.get(code), "stocks": len(xs),
                      "cap_weighted_change": _r(sum(w * r for w, r in pc) / wsum),
                      "trading_value": tv, "trading_value_share_pct": _r(tv / total_tv * 100)})
    items.sort(key=lambda s: s["cap_weighted_change"], reverse=True)
    return {"items": items, "note": "KIS 종목 마스터의 지수업종중분류 기준. 업종명은 idxcode 매핑(실측 전)"
            if names else "업종코드 이름 미수집(kis.sector_sync 필요)"}


def compute_market(session: Session, d: date, market: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    rs = [x for x in rows if x["market"] == market]
    if not rs:
        return {}
    rated = [x for x in rs if x["rate"] is not None]
    up = sum(1 for x in rated if x["rate"] > 0)
    down = sum(1 for x in rated if x["rate"] < 0)
    flat = len(rated) - up - down
    n = len(rated) or 1
    tv = sum(x["tv"] for x in rs)
    # 시가총액 가중 등락률(전일 시가총액 = 당일 / (1+r))
    pc = [(x, x["cap"] / (1 + float(x["rate"]) / 100)) for x in rated if x["cap"]]
    prev_total = sum(w for _, w in pc) or 1
    cap_weighted = sum(w * float(x["rate"]) for x, w in pc) / prev_total
    contrib = sorted(({"code": x["code"], "name": x["name"], "change_rate": _r(x["rate"]),
                       "contribution_pp": round(w / prev_total * float(x["rate"]), 3)} for x, w in pc),
                     key=lambda c: c["contribution_pp"])
    by_cap = sorted(rated, key=lambda x: x["cap"], reverse=True)
    large, rest = by_cap[:LARGE_CAP_COUNT], by_cap[LARGE_CAP_COUNT:]
    lw = [(x["cap"] / (1 + float(x["rate"]) / 100), float(x["rate"])) for x in large if x["cap"]]
    large_chg = sum(w * r for w, r in lw) / (sum(w for w, _ in lw) or 1) if lw else None
    rest_chg = statistics.mean(float(x["rate"]) for x in rest) if rest else None
    liquid = [x for x in rated if x["tv"] >= MIN_TRADING_VALUE_FOR_MOVERS]

    prev_dates = _prev_price_dates(session, d, 20)
    prev_tv = _market_tv(session, prev_dates[0], market) if prev_dates else None
    hist = [v for v in (_market_tv(session, pd, market) for pd in prev_dates) if v]
    avg20 = statistics.mean(hist) if len(hist) >= 5 else None

    index = _index_metrics(session, market, d)
    m: dict[str, Any] = {
        "trade_date": d.isoformat(),
        "market": market,
        "index": index,
        "breadth": {
            "stocks": len(rated), "up": up, "down": down, "flat": flat,
            "up_ratio_pct": _r(up / n * 100), "down_ratio_pct": _r(down / n * 100),
            "limit_up": sum(1 for x in rated if x["rate"] >= LIMIT_MOVE),
            "limit_down": sum(1 for x in rated if x["rate"] <= -LIMIT_MOVE),
            "median_change_rate": _r(statistics.median(float(x["rate"]) for x in rated)) if rated else None,
            "equal_weighted_change": _r(statistics.mean(float(x["rate"]) for x in rated)) if rated else None,
            "cap_weighted_change": _r(cap_weighted),
        },
        "trading_value": {
            "total": tv, "total_display": fmt_krw(tv),
            "prev_day": prev_tv, "prev_day_display": fmt_krw(prev_tv),
            "vs_prev_day_pct": _r((tv / prev_tv - 1) * 100) if prev_tv else None,
            "avg_20d": int(avg20) if avg20 else None, "avg_20d_display": fmt_krw(avg20),
            "vs_avg_20d_ratio": _r(tv / avg20) if avg20 else None,
            "avg_days_used": len(hist),
        },
        "size": {
            "large_cap_count": len(large),
            "large_cap_change": _r(large_chg), "small_mid_avg_change": _r(rest_chg),
            "spread_pp": _r(large_chg - rest_chg) if large_chg is not None and rest_chg is not None else None,
            "definition": f"시가총액 상위 {LARGE_CAP_COUNT}종목(시가총액 가중) vs 나머지(단순 평균)",
        },
        "index_contributors": {"top_positive": list(reversed(contrib[-5:])), "top_negative": contrib[:5],
                               "unit": "시가총액 가중 등락률에 대한 기여(%p)"},
        "movers": {
            "top_gainers": [_stock_brief(x) for x in sorted(liquid, key=lambda x: x["rate"], reverse=True)[:10]],
            "top_losers": [_stock_brief(x) for x in sorted(liquid, key=lambda x: x["rate"])[:10]],
            "top_trading_value": [_stock_brief(x) for x in sorted(rs, key=lambda x: x["tv"], reverse=True)[:10]],
            "filter": f"등락 상위는 거래대금 {fmt_krw(MIN_TRADING_VALUE_FOR_MOVERS)} 이상 종목",
        },
        "highs_lows": _highs_lows(session, d, market, {x["stock_id"]: x["close"] for x in rs}),
        "sectors": _sector_metrics(session, rs),
        "investor_flows": _investor_flows(session, d, market),
    }
    return m


def _investor_flows(session: Session, d: date, market: str) -> dict[str, Any]:
    from app.services import flows  # 순환 import 방지

    vu = flows.value_unit(session)
    m = flows.market_flow_metrics(session, d, market, vu["unit"])
    if m is None:
        return {"available": False, "note": "해당일 시장별 투자자 매매동향 미수집(kis.investor_flows)"}
    m.pop("series", None)
    m["unit_source"] = vu["source"]  # admin(관리자 확인) | inferred(자동 판정) | None
    m["caution"] = flows.tv_vs_flow_note()
    return m


def detect_states(m: dict[str, Any]) -> list[str]:
    """지수 움직임과 시장 내부 분위기를 구분한 상태 신호(요구사항 6.1 예시)."""
    if not m:
        return []
    b, t, s = m["breadth"], m["trading_value"], m["size"]
    idx_rate = m["index"]["change_rate"] if m.get("index") else b["cap_weighted_change"]
    states = []
    if idx_rate is not None:
        if idx_rate > 0 and b["down"] > b["up"]:
            states.append("index_up_breadth_weak")
        if idx_rate < 0 and b["up"] > b["down"]:
            states.append("index_down_breadth_strong")
    if b["up_ratio_pct"] is not None and b["up_ratio_pct"] >= 70:
        states.append("broad_rally")
    if b["down_ratio_pct"] is not None and b["down_ratio_pct"] >= 70:
        states.append("broad_selloff")
    if t["vs_avg_20d_ratio"] is not None:
        if t["vs_avg_20d_ratio"] >= 1.5:
            states.append("trading_value_surge")
        elif t["vs_avg_20d_ratio"] <= 0.7:
            states.append("trading_value_dry")
    if s["spread_pp"] is not None:
        if s["spread_pp"] >= 1.0:
            states.append("large_cap_led")
        elif s["spread_pp"] <= -1.0:
            states.append("small_mid_cap_led")
    return states


STATE_LABELS = {
    "index_up_breadth_weak": "지수는 올랐지만 하락 종목이 더 많음",
    "index_down_breadth_strong": "지수는 내렸지만 상승 종목이 더 많음",
    "broad_rally": "상승 종목 70% 이상(넓은 상승)",
    "broad_selloff": "하락 종목 70% 이상(넓은 하락)",
    "trading_value_surge": "거래대금 20일 평균의 1.5배 이상",
    "trading_value_dry": "거래대금 20일 평균의 70% 이하",
    "large_cap_led": "대형주 강세(중소형 대비 +1%p 이상)",
    "small_mid_cap_led": "중소형주 강세(대형 대비 +1%p 이상)",
}


def macro_snapshot(session: Session, d: date) -> dict[str, Any]:
    """기준일 이전 최신값과 직전값. 일별 지표만 기준일로 자르고(발표 시점 반영), 값이 없으면 제외."""
    out: dict[str, Any] = {}
    cutoff = d.strftime("%Y%m%d")
    for key in MACRO_KEYS:
        cat = session.scalar(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.key == key))
        if cat is None or not cat.verified:
            continue
        q = select(EconomicIndicatorValue).where(EconomicIndicatorValue.catalog_id == cat.id,
                                                 EconomicIndicatorValue.value.is_not(None))
        if cat.cycle == "D":
            q = q.where(EconomicIndicatorValue.period <= cutoff)
        vals = list(session.scalars(q.order_by(EconomicIndicatorValue.period.desc()).limit(2)))
        if not vals:
            continue
        cur = vals[0]
        prev = vals[1] if len(vals) > 1 else None
        out[key] = {"name": cat.name, "period": cur.period, "value": _r(cur.value, 4), "unit": cur.unit or cat.unit,
                    "prev_period": prev.period if prev else None, "prev_value": _r(prev.value, 4) if prev else None,
                    "change": _r(cur.value - prev.value, 4) if prev else None}
    if "ktb_10y" in out and "ktb_3y" in out and out["ktb_10y"]["period"] == out["ktb_3y"]["period"]:
        out["term_spread_10y_3y"] = {"name": "장단기 금리차(10년-3년)", "period": out["ktb_10y"]["period"],
                                     "value": _r(out["ktb_10y"]["value"] - out["ktb_3y"]["value"], 4), "unit": "%p"}
    return out


def compute_market_summary(session: Session, d: date) -> dict[str, Any]:
    rows = _load_day(session, d)
    if not rows:
        raise LookupError(f"{d} 공공데이터 시세가 없습니다(public_data.daily_prices 먼저 수집)")
    listed = dict(session.execute(
        select(Stock.market, func.count()).where(Stock.status == "listed", Stock.security_type.in_(EQUITY_TYPES),
                                                 Stock.market.in_(tuple(MARKET_INDEX)))
        .group_by(Stock.market)).all())
    results = {}
    for market in MARKET_INDEX:
        m = compute_market(session, d, market, rows)
        if not m:
            continue
        datasets = [DS_PRICES] + ([DS_INDEX] if m["index"] else []) + \
            (["kis/investor_flows"] if m["investor_flows"].get("available") else [])
        priced = sum(1 for x in rows if x["market"] == market)
        _save(session, d, market, m, detect_states(m), datasets,
              {"priced": priced, "listed": listed.get(market, 0)})
        results[market] = m
    macro = macro_snapshot(session, d)
    all_metrics = {
        "trade_date": d.isoformat(),
        "markets": {k: {"index": v["index"], "breadth": v["breadth"],
                        "trading_value_display": v["trading_value"]["total_display"]} for k, v in results.items()},
        "macro": macro,
    }
    all_states = sorted({f"{k}:{s}" for k, v in results.items() for s in detect_states(v)})
    datasets = sorted({DS_PRICES} | ({DS_INDEX} if any(v["index"] for v in results.values()) else set())
                      | ({DS_MACRO} if macro else set()))
    _save(session, d, "ALL", all_metrics, all_states, datasets, {"priced": len(rows)})
    session.commit()
    return {"trade_date": d.isoformat(), "markets": list(results), "states": all_states,
            "macro_keys": list(macro)}


def _save(session: Session, d: date, market: str, metrics: dict[str, Any], states: list[str],
          datasets: list[str], coverage: dict[str, Any]) -> None:
    values = {"trade_date": d, "market": market, "metrics": metrics, "states": states, "datasets": datasets,
              "coverage": coverage, "algorithm_version": ALGORITHM_VERSION}
    stmt = insert(MarketSummary).values(**values)
    stmt = stmt.on_conflict_do_update(index_elements=["trade_date", "market"],
                                      set_={k: getattr(stmt.excluded, k) for k in
                                            ("metrics", "states", "datasets", "coverage", "algorithm_version")}
                                      | {"computed_at": func.now()})
    session.execute(stmt)
