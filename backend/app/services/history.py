"""주도주·테마 변화 역사와 장기 데이터 분석(v0.6 ③).

- 역사는 매 기간(주·월) 마지막 계산일에 **저장된** 순위만 모은다(재계산 없음).
- 장기 분석의 시장 수익률은 시장 스냅샷(종목 시세 시가총액 가중)으로 계산한다.
- 경제지표와 시장의 관계는 월간 변화의 상관계수로만 보여주며 인과관계로 해석하지 않는다(요구사항 6.7).
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    EconomicIndicatorCatalog,
    EconomicIndicatorValue,
    LeaderEvent,
    LeaderRun,
    LeaderScore,
    Stock,
    Theme,
    ThemeLifecycleHistory,
    ThemeScore,
)
from app.services import archive
from app.services import leaders as leader_svc
from app.services.market import DS_MACRO, DS_PRICES
from app.services.theme_scores import LIFECYCLE_LABELS

BUCKETS = ("week", "month")
MIN_CORR_MONTHS = 12


def _bucket(d: date, bucket: str) -> str:
    if bucket == "week":
        y, w, _ = d.isocalendar()
        return f"{y}-W{w:02d}"
    return f"{d.year}-{d.month:02d}"


def _last_per_bucket(dates: list[date], bucket: str, limit: int) -> list[tuple[str, date]]:
    last: dict[str, date] = {}
    for d in sorted(dates):
        last[_bucket(d, bucket)] = d
    return sorted(last.items())[-limit:]


def leader_history(session: Session, *, period: int | None = None, bucket: str = "month", limit: int = 24,
                   top: int = 10) -> dict[str, Any]:
    if bucket not in BUCKETS:
        raise ValueError("bucket 은 week 또는 month")
    period = period or leader_svc.validate_params(leader_svc.active_version(session).params)["main_period"]
    dates = list(session.scalars(select(LeaderRun.trade_date).where(LeaderRun.period == period)))
    picks = _last_per_bucket(dates, bucket, limit)
    if not picks:
        return {"available": False, "period": period}
    pick_dates = [d for _, d in picks]
    rows = session.execute(select(LeaderScore.trade_date, LeaderScore.rank_all, LeaderScore.components,
                                  Stock.short_code, Stock.name)
                           .join(Stock, Stock.id == LeaderScore.stock_id)
                           .where(LeaderScore.period == period, LeaderScore.trade_date.in_(pick_dates),
                                  LeaderScore.rank_all.is_not(None), LeaderScore.rank_all <= top)
                           .order_by(LeaderScore.trade_date, LeaderScore.rank_all))
    by_date: dict[date, list[dict[str, Any]]] = defaultdict(list)
    for d, rank, comp, code, name in rows:
        sec = (comp or {}).get("sector") or {}
        by_date[d].append({"code": code, "name": name, "rank": rank,
                           "sector": sec.get("sector_name") or sec.get("sector_code")})
    eras = [{"bucket": b, "trade_date": d.isoformat(), "top": by_date.get(d, [])} for b, d in picks]
    reign: dict[str, dict[str, Any]] = {}
    sectors: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in eras:
        for it in e["top"]:
            r = reign.setdefault(it["code"], {"code": it["code"], "name": it["name"], "buckets": 0, "best_rank": 99,
                                              "first": e["bucket"], "last": e["bucket"]})
            r["buckets"] += 1
            r["best_rank"] = min(r["best_rank"], it["rank"])
            r["last"] = e["bucket"]
            sectors[it["sector"] or "미분류"][e["bucket"]] += 1
    sec_tot = sorted(sectors.items(), key=lambda kv: -sum(kv[1].values()))
    events = []
    q = (select(LeaderEvent).where(LeaderEvent.period == period, LeaderEvent.event_type == "rotation",
                                   LeaderEvent.trade_date >= pick_dates[0])
         .order_by(LeaderEvent.trade_date.desc()).limit(50))
    for ev in session.scalars(q):
        det = ev.detail or {}
        events.append({"trade_date": ev.trade_date.isoformat(), "event_type": ev.event_type,
                       "label": leader_svc.LABELS.get(ev.event_type, ev.event_type),
                       "new_codes": det.get("new_codes") or [], "exited_codes": det.get("exited_codes") or []})
    datasets = sorted({ds for r in session.scalars(select(LeaderRun).where(LeaderRun.period == period,
                                                                           LeaderRun.trade_date.in_(pick_dates)))
                       for ds in (r.datasets or [])})
    return {"available": True, "period": period, "bucket": bucket, "top": top, "eras": eras,
            "reigns": sorted(reign.values(), key=lambda r: (-r["buckets"], r["best_rank"]))[:30],
            "sectors": [{"sector": k, "counts": dict(v), "total": sum(v.values())} for k, v in sec_tot[:8]],
            "rotations": events, "datasets": datasets or [DS_PRICES]}


def theme_history(session: Session, *, bucket: str = "month", limit: int = 24, top: int = 5) -> dict[str, Any]:
    if bucket not in BUCKETS:
        raise ValueError("bucket 은 week 또는 month")
    dates = list(session.scalars(select(ThemeScore.trade_date).group_by(ThemeScore.trade_date)))
    picks = _last_per_bucket(dates, bucket, limit)
    if not picks:
        return {"available": False}
    pick_dates = [d for _, d in picks]
    themes = {t.id: t for t in session.scalars(select(Theme))}
    rows = list(session.scalars(select(ThemeScore).where(ThemeScore.trade_date.in_(pick_dates),
                                                         ThemeScore.score.is_not(None))))
    by_date: dict[date, list[ThemeScore]] = defaultdict(list)
    for r in rows:
        by_date[r.trade_date].append(r)
    eras = []
    reign: dict[int, dict[str, Any]] = {}
    for b, d in picks:
        ranked = sorted(by_date.get(d, []), key=lambda r: -(r.score or 0))[:top]
        items = []
        for i, r in enumerate(ranked, 1):
            t = themes.get(r.theme_id)
            if t is None:
                continue
            items.append({"slug": t.slug, "name": t.name, "rank": i, "score": r.score,
                          "lifecycle_label": LIFECYCLE_LABELS.get(r.lifecycle_state or "")})
            g = reign.setdefault(t.id, {"slug": t.slug, "name": t.name, "buckets": 0, "first": b, "last": b,
                                        "best_rank": 99})
            g["buckets"] += 1
            g["last"] = b
            g["best_rank"] = min(g["best_rank"], i)
        eras.append({"bucket": b, "trade_date": d.isoformat(), "top": items})
    changes = []
    for h in session.scalars(select(ThemeLifecycleHistory).where(ThemeLifecycleHistory.trade_date >= pick_dates[0],
                                                                 ThemeLifecycleHistory.to_state.is_not(None))
                             .order_by(ThemeLifecycleHistory.trade_date.desc()).limit(80)):
        t = themes.get(h.theme_id)
        if t:
            changes.append({"trade_date": h.trade_date.isoformat(), "slug": t.slug, "name": t.name,
                            "from_label": LIFECYCLE_LABELS.get(h.from_state or ""),
                            "to_label": LIFECYCLE_LABELS.get(h.to_state or ""), "score": h.score})
    datasets = sorted({ds for r in rows for ds in (r.datasets or [])})
    return {"available": True, "bucket": bucket, "top": top, "eras": eras,
            "reigns": sorted(reign.values(), key=lambda r: (-r["buckets"], r["best_rank"]))[:30],
            "lifecycle_changes": changes, "datasets": datasets or [DS_PRICES]}


# ── 장기 데이터 분석 ───────────────────────────────────────────
def _mdd(levels: list[float]) -> float | None:
    if not levels:
        return None
    peak, worst = levels[0], 0.0
    for v in levels:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return round(worst * 100, 2)


def market_long_term(session: Session, market: str) -> dict[str, Any]:
    if market not in archive.MARKETS:
        raise ValueError("market 은 KOSPI 또는 KOSDAQ")
    rows = archive.snapshot_rows(session, market)
    if not rows:
        return {"available": False}
    years: dict[int, list[Any]] = defaultdict(list)
    months: dict[str, list[Any]] = defaultdict(list)
    for r in rows:
        years[r.trade_date.year].append(r)
        months[f"{r.trade_date.year}-{r.trade_date.month:02d}"].append(r)

    def comp(rs: list[Any], attr: str) -> float | None:
        vals = [getattr(x, attr) for x in rs if getattr(x, attr) is not None]
        if not vals:
            return None
        lv = 1.0
        for v in vals:
            lv *= 1 + v / 100
        return round((lv - 1) * 100, 2)

    yearly = []
    for y, rs in sorted(years.items()):
        tvs = [int(x.trading_value) for x in rs if x.trading_value]
        ups = [x.up_ratio for x in rs if x.up_ratio is not None]
        yearly.append({"year": y, "days": len(rs), "partial": len(rs) < 200, "ret_cw": comp(rs, "ret_cw"),
                       "ret_eq": comp(rs, "ret_eq"), "mdd": _mdd([x.level for x in rs if x.level]),
                       "up_ratio_avg": round(statistics.fmean(ups), 1) if ups else None,
                       "tv_avg": int(statistics.fmean(tvs)) if tvs else None})
    monthly = [{"month": m, "days": len(rs), "ret_cw": comp(rs, "ret_cw")} for m, rs in sorted(months.items())]
    return {"available": True, "market": market, "first": rows[0].trade_date.isoformat(),
            "last": rows[-1].trade_date.isoformat(), "yearly": yearly, "monthly": monthly,
            "level": [{"date": r.trade_date.isoformat(), "level": r.level} for r in rows[::max(1, len(rows) // 600)]],
            "datasets": [DS_PRICES],
            "note": "수익률은 종목 시세의 시가총액 가중(지수 대용)과 등락률 중앙값(보통 종목)으로 계산합니다."}


def _month_key(period: str, cycle: str) -> str | None:
    if cycle == "M" and len(period) >= 6:
        return f"{period[:4]}-{period[4:6]}"
    if cycle == "D" and len(period) == 8:
        return f"{period[:4]}-{period[4:6]}"
    return None


def _corr(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < MIN_CORR_MONTHS:
        return None
    try:
        return round(statistics.correlation(xs, ys), 3)
    except statistics.StatisticsError:
        return None


def macro_relations(session: Session, market: str) -> dict[str, Any]:
    """월간 시장 수익률과 경제지표 월간 변화의 상관(같은 달, 지표가 한 달 앞선 경우)."""
    lt = market_long_term(session, market)
    if not lt.get("available"):
        return {"available": False}
    mret = {m["month"]: m["ret_cw"] for m in lt["monthly"] if m["ret_cw"] is not None and m["days"] >= 15}
    items = []
    for cat in session.scalars(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.verified.is_(True),
                                                                      EconomicIndicatorCatalog.cycle.in_(("M", "D")))):
        month_val: dict[str, float] = {}
        for v in session.scalars(select(EconomicIndicatorValue).where(EconomicIndicatorValue.catalog_id == cat.id,
                                                                      EconomicIndicatorValue.value.is_not(None))
                                 .order_by(EconomicIndicatorValue.period)):
            k = _month_key(v.period, cat.cycle)
            if k:
                month_val[k] = float(v.value)  # 일별이면 그 달 마지막 값
        keys = sorted(month_val)
        chg = {keys[i]: month_val[keys[i]] - month_val[keys[i - 1]] for i in range(1, len(keys))}

        def prev_month(m: str) -> str:
            y, mm = int(m[:4]), int(m[5:])
            return f"{y - (mm == 1)}-{(mm - 2) % 12 + 1:02d}"

        same = [(chg[m], mret[m]) for m in mret if m in chg]
        lead = [(chg[prev_month(m)], mret[m]) for m in mret if prev_month(m) in chg]
        items.append({"key": cat.key, "name": cat.name, "unit": cat.unit, "months": len(same),
                      "corr_same": _corr([a for a, _ in same], [b for _, b in same]),
                      "corr_lead1": _corr([a for a, _ in lead], [b for _, b in lead]),
                      "series": [{"month": m, "macro_change": round(chg[m], 4), "market_ret": mret[m]}
                                 for m in sorted(mret) if m in chg][-60:]})
    return {"available": True, "market": market, "items": items, "min_months": MIN_CORR_MONTHS,
            "datasets": [DS_PRICES, DS_MACRO],
            "note": ("월간 변화끼리의 상관계수(-1~1)입니다. 함께 움직인 정도일 뿐 원인과 결과를 뜻하지 않으며, "
                     f"{MIN_CORR_MONTHS}개월 미만이면 계산하지 않습니다.")}

