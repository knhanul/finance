"""금융 타임머신(요구사항 9.9): 선택한 날짜의 시장을 당시 저장된 결과로 재현하고, 이후 변화를 따로 보여준다.

- "당시" 섹션은 그날(또는 그 이전 가장 가까운 날) 저장된 계산 결과만 쓴다. 지금 다시 계산하지 않는다.
- "이후" 섹션은 그 뒤 자료로 계산한 값이며 화면에서 분명히 구분한다.
- 경제지표는 실제 발표일을 수집하지 않으므로 주기별 발표 지연을 보수적으로 가정해 당시 알 수 있었던 값만 보인다.
- 섹션마다 계산에 쓴 데이터셋을 함께 돌려주고, 공개 여부는 API 가 판단한다.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import (
    AiStory,
    BusinessReport,
    Company,
    EconomicIndicatorCatalog,
    EconomicIndicatorValue,
    HiddenScan,
    LeaderRun,
    LeaderScore,
    MarketIndexDaily,
    MarketSnapshot,
    MarketSummary,
    Stock,
    StockPriceDaily,
    ThemeScore,
)
from app.services import archive
from app.services import hidden as hidden_svc
from app.services import leaders as leader_svc
from app.services import theme_scores as theme_svc
from app.services.business_reports import DS_DOCUMENT
from app.services.market import DS_INDEX, DS_MACRO, DS_PRICES, MARKET_INDEX, STATE_LABELS

MAX_GAP_DAYS = 7  # 선택일 이전 이 기간 안의 결과만 "당시"로 인정
# 경제지표 발표 지연 가정(기간 종료일 이후 일수). 실제 발표일 미수집 → 보수적 추정
RELEASE_LAG_DAYS = {"D": 1, "M": 35, "Q": 70, "SM": 35, "S": 200, "A": 100}
LATE_STORY_DAYS = 3  # data_as_of 보다 이만큼 늦게 만들어진 해설은 "이후 재구성"


def period_end(period: str, cycle: str) -> date | None:
    try:
        if cycle == "D" and len(period) == 8:
            return date(int(period[:4]), int(period[4:6]), int(period[6:]))
        if cycle in ("M", "SM") and len(period) >= 6:
            y, m = int(period[:4]), int(period[4:6])
            return date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1)
        if cycle == "Q" and "Q" in period:
            y, q = int(period[:4]), int(period[-1])
            return date(y + (q == 4), (q * 3) % 12 + 1, 1) - timedelta(days=1)
        if cycle == "S" and len(period) >= 5:
            y, h = int(period[:4]), int(period[-1])
            return date(y, 6, 30) if h == 1 else date(y, 12, 31)
        if cycle == "A" and len(period) == 4:
            return date(int(period), 12, 31)
    except ValueError:
        return None
    return None


def macro_as_of(session: Session, d: date) -> list[dict[str, Any]]:
    out = []
    for cat in session.scalars(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.verified.is_(True),
                                                                      EconomicIndicatorCatalog.enabled.is_(True))
                               .order_by(EconomicIndicatorCatalog.category, EconomicIndicatorCatalog.id)):
        lag = RELEASE_LAG_DAYS.get(cat.cycle, 100)
        vals = session.scalars(select(EconomicIndicatorValue).where(EconomicIndicatorValue.catalog_id == cat.id,
                                                                    EconomicIndicatorValue.value.is_not(None))
                               .order_by(EconomicIndicatorValue.period.desc()).limit(400))
        known = []
        for v in vals:
            end = period_end(v.period, cat.cycle)
            if end is not None and end + timedelta(days=lag) <= d:
                known.append(v)
                if len(known) == 2:
                    break
        if not known:
            continue
        cur, prev = known[0], (known[1] if len(known) > 1 else None)
        out.append({"key": cat.key, "name": cat.name, "category": cat.category, "period": cur.period,
                    "value": round(float(cur.value), 4), "unit": cur.unit or cat.unit,
                    "change": round(float(cur.value - prev.value), 4) if prev else None,
                    "prev_period": prev.period if prev else None})
    return out


def _latest_on_or_before(session: Session, col: Any, d: date, *where: Any) -> date | None:
    v = session.scalar(select(func.max(col)).where(col <= d, *where))
    return v if v is not None and (d - v).days <= MAX_GAP_DAYS else None


def _closes(session: Session, stock_ids: list[int], d: date) -> dict[int, float]:
    """d 이전 가장 최근 종가."""
    if not stock_ids:
        return {}
    sub = (select(StockPriceDaily.stock_id, func.max(StockPriceDaily.trade_date).label("td"))
           .where(StockPriceDaily.stock_id.in_(stock_ids), StockPriceDaily.trade_date <= d,
                  StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False),
                  StockPriceDaily.close.is_not(None))
           .group_by(StockPriceDaily.stock_id).subquery())
    rows = session.execute(select(StockPriceDaily.stock_id, StockPriceDaily.close)
                           .join(sub, (sub.c.stock_id == StockPriceDaily.stock_id)
                                 & (sub.c.td == StockPriceDaily.trade_date))
                           .where(StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False)))
    return {sid: float(c) for sid, c in rows}


def available_range(session: Session) -> dict[str, Any]:
    lo, hi = session.execute(select(func.min(MarketSnapshot.trade_date), func.max(MarketSnapshot.trade_date))).one()
    if lo is None:
        lo, hi = session.execute(select(func.min(MarketSummary.trade_date), func.max(MarketSummary.trade_date))).one()
    return {"first": lo.isoformat() if lo else None, "last": hi.isoformat() if hi else None}


def timemachine(session: Session, d: date) -> dict[str, Any] | None:
    td = archive.nearest_date(session, d) or _latest_on_or_before(session, MarketSummary.trade_date, d)
    if td is None:
        return None
    latest = session.scalar(select(func.max(MarketSnapshot.trade_date))) or td
    out: dict[str, Any] = {"requested": d.isoformat(), "trade_date": td.isoformat(), "latest": latest.isoformat(),
                           "range": available_range(session)}

    # ── 당시: 시장 ──
    markets = {}
    for m in MARKET_INDEX:
        row = session.get(MarketSummary, (td, m))
        snap = session.get(MarketSnapshot, (td, m))
        if row is None and snap is None:
            continue
        mk: dict[str, Any] = {"datasets": [DS_PRICES]}
        if row is not None:
            b, tv = row.metrics.get("breadth", {}), row.metrics.get("trading_value", {})
            mk |= {"breadth": {k: b.get(k) for k in ("stocks", "up", "down", "flat", "up_ratio_pct",
                                                     "median_change_rate", "cap_weighted_change")},
                   "trading_value_display": tv.get("total_display"), "vs_avg_20d_ratio": tv.get("vs_avg_20d_ratio"),
                   "states": [{"code": s, "label": STATE_LABELS.get(s, s)} for s in row.states]}
        if snap is not None:
            mk["snapshot"] = {"ret_cw": snap.ret_cw, "up_ratio": snap.up_ratio, "features": snap.features}
        idx = session.scalar(select(MarketIndexDaily).where(MarketIndexDaily.index_code == MARKET_INDEX[m],
                                                            MarketIndexDaily.trade_date == td,
                                                            MarketIndexDaily.provider_code == "kis"))
        if idx is not None and idx.close is not None:
            mk["index"] = {"name": idx.name, "close": float(idx.close),
                           "change_rate": float(idx.change_rate) if idx.change_rate is not None else None,
                           "datasets": [DS_INDEX]}
        markets[m] = mk
    out["markets"] = markets

    # ── 당시: 주도주 ──
    main = leader_svc.validate_params(leader_svc.active_version(session).params)["main_period"]
    ld = _latest_on_or_before(session, LeaderRun.trade_date, td, LeaderRun.period == main)
    out["leaders"] = None
    if ld is not None:
        view = leader_svc.leaders_view(session, ld, main, limit=10)
        out["leaders"] = {"trade_date": ld.isoformat(), "period": main, "datasets": view["datasets"],
                          "items": [{k: i.get(k) for k in ("code", "name", "market", "rank_all", "score", "labels",
                                                           "relative_pp", "sector_name")} for i in view["items"]]}

    # ── 당시: 테마 ──
    out["themes"] = None
    tdate = _latest_on_or_before(session, ThemeScore.trade_date, td)
    if tdate is not None:
        ov = theme_svc.themes_overview(session, tdate, top=5) or {}
        out["themes"] = {"trade_date": tdate.isoformat(), "datasets": ov.get("datasets") or [DS_PRICES],
                         "hot": [{k: t.get(k) for k in ("id", "slug", "name", "score", "rank", "lifecycle_label")}
                                 for t in ov.get("hot", [])],
                         "lifecycle_changes": ov.get("lifecycle_changes", [])[:5]}

    # ── 당시: 숨은 상승주 ──
    out["hidden"] = None
    hd = _latest_on_or_before(session, HiddenScan.trade_date, td)
    if hd is not None:
        scan = session.get(HiddenScan, hd)
        res = hidden_svc.results(session, hd, type_="steady", limit=5)
        out["hidden"] = {"trade_date": hd.isoformat(), "counts": scan.counts, "new": (scan.meta or {}).get("new", {}),
                         "steady": [{k: i[k] for k in ("code", "name", "score")} for i in res["items"]],
                         "labels": hidden_svc.TYPE_LABELS, "datasets": list(scan.datasets)}

    # ── 당시: 경제 ──
    out["macro"] = {"items": macro_as_of(session, td), "datasets": [DS_MACRO],
                    "note": "실제 발표일을 수집하지 않아, 기간 종료 후 일정 기간(월 35일·분기 70일 등)이 지난 값만 "
                            "당시 알려진 값으로 봅니다."}

    # ── 당시: 공시(수집된 사업보고서만) ──
    reps = session.execute(select(BusinessReport.rcept_no, BusinessReport.report_name, BusinessReport.rcept_date,
                                  Company.name)
                           .join(Company, Company.id == BusinessReport.company_id)
                           .where(BusinessReport.rcept_date <= td, BusinessReport.rcept_date > td - timedelta(days=7))
                           .order_by(BusinessReport.rcept_date.desc()).limit(20))
    out["disclosures"] = {"items": [{"rcept_no": r, "report_name": n, "rcept_date": rd.isoformat(), "company": c,
                                     "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={r}"}
                                    for r, n, rd, c in reps],
                          "datasets": [DS_DOCUMENT],
                          "note": "공시 전체 목록은 아직 수집하지 않습니다. 수집된 사업보고서만 보여줍니다."}

    # ── 당시 작성한 해설 vs 이후 재구성 ──
    stories = []
    for s in session.scalars(select(AiStory).where(AiStory.status == "published",
                                                   AiStory.data_as_of.like(f"{td.isoformat()}%"))
                             .order_by(AiStory.created_at)):
        late = s.created_at is not None and s.created_at.date() > td + timedelta(days=LATE_STORY_DAYS)
        stories.append({"story": s, "written": "later" if late else "at_the_time"})
    out["_stories"] = stories  # 공개 권한 확인은 API 에서

    # ── 이후 변화 ──
    after: dict[str, Any] = {"markets": {}, "datasets": [DS_PRICES]}
    for m in MARKET_INDEX:
        rows = archive.snapshot_rows(session, m)
        pos = {r.trade_date: i for i, r in enumerate(rows)}
        if td in pos:
            i = pos[td]
            to_now = round((rows[-1].level / rows[i].level - 1) * 100, 2) if rows[i].level else None
            after["markets"][m] = {"forward": archive.forward(rows, i), "to_latest": to_now,
                                   "series": [{"date": r.trade_date.isoformat(), "level": r.level}
                                              for r in rows[max(0, i - 60):i + 121]]}
    if out["leaders"]:
        codes = [i["code"] for i in out["leaders"]["items"]]
        stocks = {s.short_code: s for s in session.scalars(select(Stock).where(Stock.short_code.in_(codes)))}
        ids = [s.id for s in stocks.values()]
        then, now = _closes(session, ids, td), _closes(session, ids, latest)
        ld_now = leader_svc.latest_leader_date(session, main)
        now_rank = dict(session.execute(select(LeaderScore.stock_id, LeaderScore.rank_all)
                                        .where(LeaderScore.trade_date == ld_now, LeaderScore.period == main)).all()) \
            if ld_now else {}
        after["leaders"] = [{"code": c, "name": stocks[c].name if c in stocks else c,
                             "return_pct": round((now[stocks[c].id] / then[stocks[c].id] - 1) * 100, 2)
                             if c in stocks and stocks[c].id in then and stocks[c].id in now else None,
                             "rank_now": now_rank.get(stocks[c].id) if c in stocks else None} for c in codes]
        after["leaders_note"] = "수익률은 수정주가가 아닌 종가 기준(분할·병합이 있으면 왜곡될 수 있음)"
        after["datasets"] = sorted(set(after["datasets"]) | set(out["leaders"]["datasets"]))
    if out["themes"]:
        tnow = theme_svc.latest_score_date(session)
        cur = {r.theme_id: r for r in session.scalars(select(ThemeScore).where(ThemeScore.trade_date == tnow))} \
            if tnow else {}
        after["themes"] = [{"slug": t["slug"], "name": t["name"], "score_then": t["score"],
                            "score_now": cur[t["id"]].score if t["id"] in cur else None,
                            "rank_now": cur[t["id"]].rank if t["id"] in cur else None} for t in out["themes"]["hot"]]
        after["datasets"] = sorted(set(after["datasets"]) | set(out["themes"]["datasets"]))
    out["after"] = after
    return out
