"""금융 아카이브(v0.6): 시장 스냅샷·과거 유사 시장 검색·장기 분석.

- 스냅샷은 종목 일별 시세(공공데이터)를 시장별로 합쳐 만든다: 시가총액 가중 수익률(지수 대용)·등락률 중앙값·
  상승 비율·거래대금 합계. 지수 자료가 없어도 만들 수 있고, 계산에 쓴 데이터셋은 시세 하나다.
- 특징값은 기준일까지의 자료로만 계산한다(미래 정보 없음). 이후 성과는 따로 계산해 표시한다.
- 유사 시장은 "비슷했던 날"을 찾을 뿐 앞으로를 예측하지 않는다. 표본이 적다는 점을 함께 알린다.
"""

from __future__ import annotations

import logging
import math
import statistics
from datetime import date
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import MarketSnapshot
from app.services.market import DS_PRICES, EQUITY_TYPES, MARKET_INDEX

log = logging.getLogger(__name__)

VERSION = "snap-1"
MARKETS = tuple(MARKET_INDEX)
HORIZONS = (5, 20, 60, 120)
FEATURES: dict[str, dict[str, Any]] = {
    "ret_5": {"label": "5일 수익률(시총 가중)", "unit": "%", "weight": 1.0},
    "ret_20": {"label": "20일 수익률(시총 가중)", "unit": "%", "weight": 1.5},
    "ret_60": {"label": "60일 수익률(시총 가중)", "unit": "%", "weight": 1.5},
    "size_spread_20": {"label": "20일 대형주−중간 종목 수익률 차", "unit": "%p", "weight": 1.0},
    "breadth_20": {"label": "20일 평균 상승 종목 비율", "unit": "%", "weight": 1.0},
    "vol_20": {"label": "20일 변동성(연율)", "unit": "%", "weight": 1.0},
    "tv_ratio": {"label": "거래대금(20일/120일 평균)", "unit": "배", "weight": 1.0},
    "dd_250": {"label": "250일 고점 대비 하락폭", "unit": "%", "weight": 1.5},
}
MIN_DAYS = 60  # 이보다 짧은 이력의 날은 특징값을 만들지 않는다

_DAILY_SQL = text("""
    select p.trade_date, s.market,
           sum(case when p.change_rate is not null and p.market_cap > 0
                    then p.market_cap / (1 + p.change_rate / 100.0) * p.change_rate end)
             / nullif(sum(case when p.change_rate is not null and p.market_cap > 0
                               then p.market_cap / (1 + p.change_rate / 100.0) end), 0) as ret_cw,
           percentile_cont(0.5) within group (order by p.change_rate) as ret_eq,
           100.0 * sum(case when p.change_rate > 0 then 1 else 0 end) / nullif(count(p.change_rate), 0) as up_ratio,
           sum(p.trading_value) as tv,
           count(*) as n
      from stock_prices_daily p join stocks s on s.id = p.stock_id
     where p.provider_code = 'public_data' and p.adjusted = false
       and s.security_type = any(:types) and s.market = any(:markets)
       and (p.change_rate is null or p.change_rate > -99)
     group by p.trade_date, s.market
     order by s.market, p.trade_date
""")


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def daily_series(session: Session) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {m: [] for m in MARKETS}
    for d, market, cw, eq, up, tv, n in session.execute(_DAILY_SQL, {"types": list(EQUITY_TYPES),
                                                                     "markets": list(MARKETS)}):
        out[market].append({"date": d, "ret_cw": _f(cw), "ret_eq": _f(eq), "up_ratio": _f(up),
                            "tv": int(tv) if tv is not None else None, "n": int(n)})
    return out


def _compound(rets: list[float | None]) -> float | None:
    if not rets or any(r is None for r in rets):
        return None
    lv = 1.0
    for r in rets:
        lv *= 1 + r / 100  # type: ignore[operator]
    return round((lv - 1) * 100, 3)


def features_at(rows: list[dict[str, Any]], i: int) -> dict[str, float]:
    """rows[i] 기준일까지의 자료로만 계산. 계산할 수 없는 값은 넣지 않는다."""
    if i + 1 < MIN_DAYS:
        return {}

    def win(n: int) -> list[dict[str, Any]]:
        return rows[i + 1 - n:i + 1]

    f: dict[str, float] = {}
    for n in (5, 20, 60):
        v = _compound([r["ret_cw"] for r in win(n)])
        if v is not None:
            f[f"ret_{n}"] = v
    eq20 = _compound([r["ret_eq"] for r in win(20)])
    if eq20 is not None and "ret_20" in f:
        f["size_spread_20"] = round(f["ret_20"] - eq20, 3)
    ups = [r["up_ratio"] for r in win(20) if r["up_ratio"] is not None]
    if len(ups) >= 15:
        f["breadth_20"] = round(statistics.fmean(ups), 2)
    rets = [r["ret_cw"] for r in win(20) if r["ret_cw"] is not None]
    if len(rets) >= 15:
        f["vol_20"] = round(statistics.pstdev(rets) * math.sqrt(252), 2)
    if i + 1 >= 120:
        tv20 = [r["tv"] for r in win(20) if r["tv"]]
        tv120 = [r["tv"] for r in win(120) if r["tv"]]
        if len(tv20) >= 15 and len(tv120) >= 90:
            f["tv_ratio"] = round(statistics.fmean(tv20) / statistics.fmean(tv120), 3)
        levels = [r["level"] for r in rows[max(0, i + 1 - 250):i + 1] if r.get("level") is not None]
        if levels and rows[i].get("level") is not None:
            f["dd_250"] = round((rows[i]["level"] / max(levels) - 1) * 100, 3)
    return f


def compute_snapshots(session: Session) -> dict[str, Any]:
    """전체 이력을 다시 계산해 저장(시장당 수천 행, 매일 실행해도 가볍다)."""
    series = daily_series(session)
    saved = {}
    for market, rows in series.items():
        lv = 100.0
        for r in rows:
            if r["ret_cw"] is not None:
                lv *= 1 + r["ret_cw"] / 100
            r["level"] = round(lv, 6)
        values = []
        for i, r in enumerate(rows):
            values.append({"trade_date": r["date"], "market": market, "ret_cw": r["ret_cw"], "ret_eq": r["ret_eq"],
                           "up_ratio": r["up_ratio"], "trading_value": r["tv"], "stocks": r["n"],
                           "level": r["level"], "features": features_at(rows, i), "version": VERSION,
                           "datasets": [DS_PRICES]})
        for k in range(0, len(values), 1000):
            stmt = insert(MarketSnapshot).values(values[k:k + 1000])
            session.execute(stmt.on_conflict_do_update(
                index_elements=["trade_date", "market"],
                set_={c: stmt.excluded[c] for c in ("ret_cw", "ret_eq", "up_ratio", "trading_value", "stocks",
                                                    "level", "features", "version", "datasets", "computed_at")}))
        saved[market] = {"days": len(values), "with_features": sum(1 for v in values if v["features"]),
                         "first": rows[0]["date"].isoformat() if rows else None,
                         "last": rows[-1]["date"].isoformat() if rows else None}
    session.commit()
    log.info("market snapshots: %s", saved)
    return saved


# ── 조회 ───────────────────────────────────────────────────────
def snapshot_rows(session: Session, market: str) -> list[MarketSnapshot]:
    return list(session.scalars(select(MarketSnapshot).where(MarketSnapshot.market == market)
                                .order_by(MarketSnapshot.trade_date)))


def nearest_date(session: Session, d: date, market: str = "KOSPI") -> date | None:
    """d 이전(포함) 가장 가까운 스냅샷 날짜."""
    return session.scalar(select(MarketSnapshot.trade_date).where(MarketSnapshot.market == market,
                                                                  MarketSnapshot.trade_date <= d)
                          .order_by(MarketSnapshot.trade_date.desc()).limit(1))


def forward(rows: list[MarketSnapshot], i: int, horizons: tuple[int, ...] = HORIZONS) -> dict[str, float | None]:
    """rows[i] 종가 이후 h 거래일 수익률(시총 가중 수준 기준). 아직 오지 않은 구간은 None."""
    out: dict[str, float | None] = {}
    base = rows[i].level
    for h in horizons:
        j = i + h
        out[str(h)] = round((rows[j].level / base - 1) * 100, 2) if j < len(rows) and base and rows[j].level \
            else None
    return out


def range_info(session: Session) -> dict[str, Any]:
    out = {}
    for m in MARKETS:
        rows = session.execute(text("select min(trade_date), max(trade_date), count(*), "
                                    "count(*) filter (where features <> '{}'::jsonb) from market_snapshots "
                                    "where market = :m"), {"m": m}).one()
        out[m] = {"first": rows[0].isoformat() if rows[0] else None, "last": rows[1].isoformat() if rows[1] else None,
                  "days": rows[2], "with_features": rows[3]}
    return out


# ── 과거 유사 시장 ─────────────────────────────────────────────
def similar(session: Session, market: str, d: date | None = None, *, k: int = 5,
            features: list[str] | None = None, exclude_days: int = 60, min_gap: int = 20) -> dict[str, Any]:
    """기준일과 특징값이 가까운 과거 날짜(기준일보다 앞선 날만).

    - 특징값을 후보 전체 기준으로 표준화(z)한 뒤 가중 유클리드 거리.
    - 기준일 직전 exclude_days 거래일은 제외(같은 흐름의 연장이라 의미 없음), 고른 날끼리 min_gap 거래일 이상 떨어뜨림.
    """
    if market not in MARKETS:
        raise ValueError("market 은 KOSPI 또는 KOSDAQ")
    feats = features or list(FEATURES)
    bad = [f for f in feats if f not in FEATURES]
    if bad or not feats:
        raise ValueError(f"알 수 없는 특징값: {', '.join(bad) or '없음'}")
    if not 1 <= k <= 20:
        raise ValueError("k 는 1~20")
    rows = snapshot_rows(session, market)
    if not rows:
        return {"available": False, "reason": "저장된 시장 스냅샷이 없습니다(archive.snapshots 먼저 실행)"}
    pos = {r.trade_date: i for i, r in enumerate(rows)}
    qd = d if d in pos else max((x for x in pos if d is None or x <= d), default=None)
    if qd is None:
        return {"available": False, "reason": "기준일 이전 스냅샷이 없습니다"}
    qi = pos[qd]
    q = rows[qi].features
    use = [f for f in feats if f in q]
    if len(use) < max(2, len(feats) // 2):
        return {"available": False, "trade_date": qd.isoformat(),
                "reason": "기준일의 특징값이 부족합니다(이력 60거래일 이상 필요)"}
    cands = [i for i in range(0, qi - exclude_days + 1) if all(f in rows[i].features for f in use)]
    out: dict[str, Any] = {"available": True, "market": market, "trade_date": qd.isoformat(), "features_used": use,
                           "query": {f: q[f] for f in use}, "candidates": len(cands), "version": VERSION,
                           "datasets": [DS_PRICES]}
    if not cands:
        return out | {"matches": [], "summary": {},
                      "notes": ["비교할 과거 이력이 부족합니다(기준일보다 60거래일 이상 앞선 자료가 필요)."]}
    stats = {}
    for f in use:
        vals = [rows[i].features[f] for i in cands] + [q[f]]
        sd = statistics.pstdev(vals)
        stats[f] = (statistics.fmean(vals), sd if sd > 1e-9 else 1.0)
    wsum = sum(FEATURES[f]["weight"] for f in use)

    def dist(i: int) -> float:
        return math.sqrt(sum(FEATURES[f]["weight"] * ((rows[i].features[f] - q[f]) / stats[f][1]) ** 2
                             for f in use) / wsum)

    scored = sorted(((dist(i), i) for i in cands))
    picked: list[tuple[float, int]] = []
    for dv, i in scored:
        if all(abs(i - j) >= min_gap for _, j in picked):
            picked.append((dv, i))
        if len(picked) >= k:
            break
    matches = []
    for dv, i in picked:
        r = rows[i]
        matches.append({"trade_date": r.trade_date.isoformat(), "distance": round(dv, 3),
                        "features": {f: r.features[f] for f in use},
                        "z_gap": {f: round((r.features[f] - q[f]) / stats[f][1], 2) for f in use},
                        "forward": forward(rows, i)})
    summary: dict[str, Any] = {}
    for h in HORIZONS:
        vals = [m["forward"][str(h)] for m in matches if m["forward"][str(h)] is not None]
        summary[str(h)] = {"n": len(vals), "avg": round(statistics.fmean(vals), 2) if vals else None,
                           "median": round(statistics.median(vals), 2) if vals else None,
                           "up": sum(1 for v in vals if v > 0), "min": min(vals) if vals else None,
                           "max": max(vals) if vals else None}
    notes = ["비슷했던 날의 이후 흐름은 참고 자료일 뿐 앞으로를 예측하지 않습니다.",
             f"표본은 {len(matches)}개뿐이라 우연의 영향이 큽니다."]
    if len(cands) < 250:
        notes.append(f"비교 가능한 과거가 {len(cands)}거래일로 짧습니다. 이력이 쌓일수록 결과가 달라질 수 있습니다.")
    if matches and matches[0]["distance"] > 1.0:
        notes.append("가장 가까운 날도 차이가 큽니다(표준화 거리 1 초과). "
                     "뚜렷하게 비슷한 과거는 없다고 보는 편이 맞습니다.")
    return out | {"matches": matches, "summary": summary, "notes": notes,
                  "current_forward": forward(rows, qi)}
