"""주도주 분석 엔진(요구사항 6.2).

- 당일 상승률이 아니라 기간 N(1·5·20·60·120 거래일)별 여러 지표의 횡단면 백분위를 가중 합산한다.
- 확보되지 않은 지표(뉴스·관심도, 수급 미수집 종목, 업종 미분류 등)에는 점수를 만들지 않는다.
  사용 가능한 지표의 가중치만으로 재정규화하고, 적용 가중치와 확보율(coverage_pct)을 함께 저장한다.
- 기간 수익률은 일별 등락률(공공데이터 fltRt, 거래소 기준가 대비)을 곱해 계산한다.
  원주가 종가 비율을 쓰면 액면분할·병합 때 수익률이 왜곡되기 때문이다.
- 매일의 점수·순위를 저장해 순위 이력, 신규·강화·약화·이탈 사건, 주도권 교체를 추적한다.
- 이 점수는 시장의 관심과 강도를 요약한 지표이며 투자 추천이 아니다.
"""

from __future__ import annotations

import bisect
import logging
import math
import statistics
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import Float, cast, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisAlgorithmVersion,
    InvestorFlowDaily,
    LeaderEvent,
    LeaderRun,
    LeaderScore,
    MarketIndexDaily,
    SectorCode,
    Stock,
    StockPriceDaily,
)
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_PRICES, MARKET_INDEX, _prev_price_dates, _r, fmt_krw

log = logging.getLogger(__name__)

KIND = "leader"
LEADER_TYPES = ("stock", "unknown")  # 보통주(우선주·ETF 등 제외)
COMPONENTS = ("rel_return", "trading_value", "flows", "persistence", "sector", "news")
COMPONENT_LABELS = {
    "rel_return": "시장 대비 상대 수익률",
    "trading_value": "거래대금·증가율",
    "flows": "외국인·기관 수급",
    "persistence": "상승 지속성",
    "sector": "업종 동반 강세",
    "news": "뉴스·시장 관심도",
}
DEFAULT_PARAMS: dict[str, Any] = {
    "weights": {"rel_return": 25, "trading_value": 25, "flows": 15, "persistence": 15, "sector": 10, "news": 10},
    "periods": [1, 5, 20, 60, 120],
    "top_n": 20,  # 주도주로 보는 순위
    "min_coverage_pct": 60,  # 이보다 확보율이 낮으면 순위에서 제외
    "min_avg_trading_value": 500_000_000,  # 기간 평균 거래대금 5억원 미만은 제외(극소 거래 왜곡 방지)
    "min_window_ratio": 0.8,  # 기간 내 시세 보유일 비율 하한
    "size_buckets": {"large": 100, "mid": 300},  # 시장별 시가총액 순위 기준
    "event_periods": [5, 20, 60],
    "main_period": 20,
    "lookback_runs": 20,  # 신규 주도주: 직전 20회 계산에서 상위권이 아니었음
    "min_history_runs": 5,  # 이 횟수 이상 과거 계산이 있어야 신규·이탈 판단
    "compare_runs": 5,  # 강화·약화: 5회 전 순위와 비교
    "rank_move": 5,
    "candidate_jump": 20,
    "rotation_min": 3,  # 신규+이탈 수가 이 이상이면 주도권 교체 사건
    "ai_on_events": True,
}
LABELS = {
    "short_term": "단기 주도주(5일)",
    "mid_term": "중기 주도주(20일)",
    "long_term": "장기 주도주(60·120일)",
    "new_leader": "신규 주도주",
    "candidate": "주도주 후보",
    "strengthening": "주도권 강화",
    "weakening": "주도권 약화",
    "exit": "주도주 이탈",
    "rotation": "주도권 교체",
}


# ── 알고리즘 버전 ──────────────────────────────────────────────
def validate_params(p: dict[str, Any]) -> dict[str, Any]:
    out = {**DEFAULT_PARAMS, **{k: v for k, v in p.items() if k in DEFAULT_PARAMS}}
    w = out["weights"]
    if set(w) != set(COMPONENTS):
        raise ValueError(f"weights 는 {', '.join(COMPONENTS)} 항목을 모두 가져야 합니다")
    for k, v in w.items():
        if not isinstance(v, int | float) or v < 0 or v > 100:
            raise ValueError(f"가중치 {k} 는 0~100 사이 숫자여야 합니다")
    if sum(w.values()) <= 0:
        raise ValueError("가중치 합이 0 입니다")
    periods = sorted({int(x) for x in out["periods"]})
    if not periods or any(x < 1 or x > 250 for x in periods):
        raise ValueError("periods 는 1~250 거래일")
    out["periods"] = periods
    for k in ("top_n", "lookback_runs", "min_history_runs", "compare_runs", "rank_move", "candidate_jump",
              "rotation_min"):
        if int(out[k]) < 1:
            raise ValueError(f"{k} 는 1 이상")
        out[k] = int(out[k])
    if not 0 <= float(out["min_coverage_pct"]) <= 100:
        raise ValueError("min_coverage_pct 는 0~100")
    if not 0 < float(out["min_window_ratio"]) <= 1:
        raise ValueError("min_window_ratio 는 0~1")
    if int(out["main_period"]) not in periods:
        raise ValueError("main_period 는 periods 중 하나여야 합니다")
    out["event_periods"] = [int(x) for x in out["event_periods"] if int(x) in periods]
    return out


def seed_algorithm(session: Session) -> int:
    if session.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)):
        return 0
    session.add(AnalysisAlgorithmVersion(kind=KIND, version="ls-1", params=DEFAULT_PARAMS, active=True,
                                         note="요구사항 6.2 초기 가중치", created_by="seed"))
    session.commit()
    return 1


def active_version(session: Session) -> AnalysisAlgorithmVersion:
    v = session.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND,
                                                              AnalysisAlgorithmVersion.active.is_(True)))
    if v is None:
        seed_algorithm(session)
        v = session.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND,
                                                                  AnalysisAlgorithmVersion.active.is_(True)))
    assert v is not None
    return v


def create_version(session: Session, params: dict[str, Any], *, note: str | None, by: str,
                   activate: bool) -> AnalysisAlgorithmVersion:
    clean = validate_params(params)
    n = len(list(session.scalars(select(AnalysisAlgorithmVersion.id).where(AnalysisAlgorithmVersion.kind == KIND))))
    v = AnalysisAlgorithmVersion(kind=KIND, version=f"ls-{n + 1}", params=clean, active=False, note=note,
                                 created_by=by)
    session.add(v)
    session.flush()
    if activate:
        activate_version(session, v.id)
    session.commit()
    return v


def activate_version(session: Session, version_id: int) -> AnalysisAlgorithmVersion:
    v = session.get(AnalysisAlgorithmVersion, version_id)
    if v is None or v.kind != KIND:
        raise LookupError("알고리즘 버전 없음")
    for o in session.scalars(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)):
        o.active = o.id == v.id
    session.commit()
    return v


# ── 통계 도우미 ────────────────────────────────────────────────
def percentiles(values: dict[int, float]) -> dict[int, float]:
    """횡단면 백분위(0~100, 동점은 평균 순위)."""
    if not values:
        return {}
    s = sorted(values.values())
    n = len(s)
    out = {}
    for k, v in values.items():
        lo, hi = bisect.bisect_left(s, v), bisect.bisect_right(s, v)
        out[k] = (lo + (hi - lo) / 2) / n * 100 if n > 1 else 50.0
    return out


def trend_r2(rates: list[float]) -> tuple[float, float] | None:
    """일별 등락률로 만든 누적 수준(log)의 선형회귀 (기울기, R²)."""
    if len(rates) < 5:
        return None
    lvl, ys = 0.0, [0.0]
    for r in rates:
        lvl += math.log1p(r / 100)
        ys.append(lvl)
    xs = list(range(len(ys)))
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return 0.0, 0.0
    slope = sxy / sxx
    return slope, (sxy * sxy) / (sxx * syy)


# ── 데이터 적재 ────────────────────────────────────────────────
class _Data:
    def __init__(self, session: Session, d: date, max_period: int):
        self.d = d
        self.dates = sorted([d] + _prev_price_dates(session, d, max_period * 2))
        self.pos = {x: i for i, x in enumerate(self.dates)}
        # 성능: 종목 정보(JSONB flags 포함)는 한 번만 읽고, 시세는 필요한 숫자 열만 float 로 받는다
        universe = (Stock.security_type.in_(LEADER_TYPES), Stock.market.in_(tuple(MARKET_INDEX)))
        stock_info = {sid: (code, name, market, flags) for sid, code, name, market, flags in session.execute(
            select(Stock.id, Stock.short_code, Stock.name, Stock.market, Stock.flags).where(*universe))}
        q = (select(StockPriceDaily.stock_id, StockPriceDaily.trade_date, cast(StockPriceDaily.change_rate, Float),
                    cast(StockPriceDaily.trading_value, Float), cast(StockPriceDaily.market_cap, Float),
                    cast(StockPriceDaily.close, Float))
             .join(Stock, StockPriceDaily.stock_id == Stock.id)
             .where(StockPriceDaily.trade_date.in_(self.dates), StockPriceDaily.provider_code == "public_data",
                    StockPriceDaily.adjusted.is_(False), *universe))
        self.info: dict[int, dict[str, Any]] = {}
        nd = len(self.dates)
        self.rate: dict[int, list[float | None]] = {}
        self.tv: dict[int, list[float | None]] = {}
        self.cap: dict[int, int] = {}
        self.close: dict[int, float] = {}
        for sid, td, rate, tv, cap, close in session.execute(q):
            if sid not in self.info:
                code, name, market, flags = stock_info[sid]
                self.info[sid] = {"code": code, "name": name, "market": market,
                                  "sector": (flags or {}).get("지수업종중분류")}
                self.rate[sid] = [None] * nd
                self.tv[sid] = [None] * nd
            i = self.pos[td]
            self.rate[sid][i] = rate
            self.tv[sid][i] = tv
            if td == d:
                self.cap[sid] = int(cap or 0)
                self.close[sid] = close or 0.0
        # 기준일 시세가 없는 종목(거래정지·상장폐지)은 제외
        self.today = [sid for sid in self.info if self.tv[sid][-1] is not None]
        self.index_close: dict[str, dict[date, float]] = {}
        for market, code in MARKET_INDEX.items():
            rows = session.execute(select(MarketIndexDaily.trade_date, MarketIndexDaily.close)
                                   .where(MarketIndexDaily.index_code == code, MarketIndexDaily.provider_code == "kis",
                                          MarketIndexDaily.trade_date.in_(self.dates)))
            self.index_close[market] = {td: float(c) for td, c in rows if c is not None}
        self.flows: dict[int, dict[date, float]] = defaultdict(dict)
        fq = (select(InvestorFlowDaily.stock_id, InvestorFlowDaily.trade_date, InvestorFlowDaily.close,
                     InvestorFlowDaily.foreign_net_qty, InvestorFlowDaily.institution_net_qty)
              .where(InvestorFlowDaily.trade_date.in_(self.dates[-max_period:]),
                     InvestorFlowDaily.provider_code == "kis"))
        for sid, td, close, f, inst in session.execute(fq):
            if close is not None and (f is not None or inst is not None):
                self.flows[sid][td] = (float(f or 0) + float(inst or 0)) * float(close)
        self.sector_names = dict(session.execute(select(SectorCode.code, SectorCode.name)).all())


def _size_buckets(data: _Data, params: dict[str, Any]) -> dict[int, str]:
    out = {}
    by_market: dict[str, list[int]] = defaultdict(list)
    for sid in data.today:
        by_market[data.info[sid]["market"]].append(sid)
    lg, md = params["size_buckets"]["large"], params["size_buckets"]["mid"]
    for sids in by_market.values():
        for i, sid in enumerate(sorted(sids, key=lambda s: data.cap.get(s, 0), reverse=True)):
            out[sid] = "large" if i < lg else "mid" if i < md else "small"
    return out


# ── 기간별 점수 ────────────────────────────────────────────────
def compute_period(data: _Data, n: int, params: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    nd = len(data.dates)
    if nd < n:
        return [], {"skipped": f"시세 보유 거래일 {nd}일 < {n}일"}
    lo = nd - n
    need = max(1, math.ceil(n * params["min_window_ratio"]))
    raw: dict[int, dict[str, Any]] = {}
    for sid in data.today:
        rates = [r for r in data.rate[sid][lo:] if r is not None]
        tvs = [t for t in data.tv[sid][lo:] if t is not None]
        if len(rates) < need:
            continue
        ret = math.prod(1 + r / 100 for r in rates) - 1
        tv_avg = statistics.fmean(tvs) if tvs else 0.0
        prev_tvs = [t for t in data.tv[sid][max(0, lo - n):lo] if t is not None] if lo >= n else []
        tv_ratio = tv_avg / statistics.fmean(prev_tvs) if len(prev_tvs) >= need and statistics.fmean(prev_tvs) > 0 \
            else None
        raw[sid] = {"ret": ret, "tv_avg": tv_avg, "tv_ratio": tv_ratio, "rates": rates}

    # 벤치마크: 시장 지수(기간 시작 직전 종가 대비). 지수가 없으면 해당 시장 종목 수익률 중앙값.
    bench: dict[str, dict[str, Any]] = {}
    for market in MARKET_INDEX:
        ic = data.index_close.get(market, {})
        start_d = data.dates[lo - 1] if lo >= 1 else None
        if start_d and start_d in ic and data.d in ic and ic[start_d]:
            bench[market] = {"return": ic[data.d] / ic[start_d] - 1, "source": "index",
                             "index_code": MARKET_INDEX[market]}
        else:
            rs = [v["ret"] for s, v in raw.items() if data.info[s]["market"] == market]
            bench[market] = {"return": statistics.median(rs) if rs else 0.0, "source": "median",
                             "note": "지수 데이터 없음 — 시장 종목 수익률 중앙값 사용"}
    for sid, v in raw.items():
        v["rel"] = v["ret"] - bench[data.info[sid]["market"]]["return"]

    liquid = {sid for sid, v in raw.items() if v["tv_avg"] >= params["min_avg_trading_value"]}

    # 업종 동반 강세: 업종 소속 종목(5개 이상)의 시가총액 가중 상대수익률
    groups: dict[str, list[int]] = defaultdict(list)
    for sid in raw:
        sc = data.info[sid]["sector"]
        if sc and sc not in ("0", "0000"):
            groups[sc].append(sid)
    sector_rel = {}
    for sc, sids in groups.items():
        if len(sids) < 5:
            continue
        w = sum(data.cap.get(s, 0) for s in sids)
        if w:
            sector_rel[sc] = sum(raw[s]["rel"] * data.cap.get(s, 0) for s in sids) / w

    flow_dates = set(data.dates[lo:])
    flow_val = {}
    for sid in liquid:
        fl = {k: v for k, v in data.flows.get(sid, {}).items() if k in flow_dates}
        cap = data.cap.get(sid)
        if len(fl) >= need and cap:
            flow_val[sid] = sum(fl.values()) / cap
    up_ratio = {sid: sum(1 for r in raw[sid]["rates"] if r > 0) / len(raw[sid]["rates"]) for sid in liquid}
    trend = {}
    if n >= 5:
        for sid in liquid:
            t = trend_r2(raw[sid]["rates"])
            if t is not None:
                trend[sid] = t[1] if t[0] > 0 else 0.0

    p_rel = percentiles({s: raw[s]["rel"] for s in liquid})
    p_tv = percentiles({s: raw[s]["tv_avg"] for s in liquid})
    p_tvr = percentiles({s: raw[s]["tv_ratio"] for s in liquid if raw[s]["tv_ratio"] is not None})
    p_flow = percentiles(flow_val)
    p_up = percentiles(up_ratio) if n >= 5 else {}
    p_tr = percentiles(trend)
    p_sec = percentiles({s: sector_rel[data.info[s]["sector"]] for s in liquid
                         if data.info[s]["sector"] in sector_rel})

    weights = params["weights"]
    total_w = sum(weights.values())
    out = []
    for sid in liquid:
        v = raw[sid]
        comp: dict[str, dict[str, Any]] = {}
        comp["rel_return"] = {"available": True, "score": round(p_rel[sid], 2),
                              "stock_return_pct": _r(v["ret"] * 100),
                              "benchmark_return_pct": _r(bench[data.info[sid]["market"]]["return"] * 100),
                              "relative_pp": _r(v["rel"] * 100)}
        tv_score = p_tv[sid] if sid not in p_tvr else 0.5 * p_tv[sid] + 0.5 * p_tvr[sid]
        comp["trading_value"] = {"available": True, "score": round(tv_score, 2), "avg": int(v["tv_avg"]),
                                 "avg_display": fmt_krw(v["tv_avg"]),
                                 "vs_prev_period_ratio": _r(v["tv_ratio"]) if v["tv_ratio"] is not None else None,
                                 "note": None if sid in p_tvr else "직전 동일 기간 데이터 부족 — 평균 거래대금만 반영"}
        if sid in p_flow:
            comp["flows"] = {"available": True, "score": round(p_flow[sid], 2),
                             "net_buy_to_cap_pct": _r(flow_val[sid] * 100, 4),
                             "method": "외국인+기관 순매수 수량×종가 합 / 시가총액(추정)"}
        else:
            comp["flows"] = {"available": False, "reason": "수급 미수집 종목이거나 기간 내 수급 데이터 부족"}
        if sid in p_up:
            parts = [p_up[sid]] + ([p_tr[sid]] if sid in p_tr else [])
            comp["persistence"] = {"available": True, "score": round(statistics.fmean(parts), 2),
                                   "up_day_ratio_pct": _r(up_ratio[sid] * 100),
                                   "trend_r2": _r(trend.get(sid), 3)}
        else:
            comp["persistence"] = {"available": False, "reason": "1일 기준은 지속성을 계산하지 않음"}
        sc = data.info[sid]["sector"]
        if sid in p_sec:
            comp["sector"] = {"available": True, "score": round(p_sec[sid], 2), "sector_code": sc,
                              "sector_name": data.sector_names.get(sc),
                              "sector_relative_pp": _r(sector_rel[sc] * 100)}
        else:
            comp["sector"] = {"available": False, "reason": "업종 분류 없음 또는 업종 종목 5개 미만"}
        comp["news"] = {"available": False, "reason": "뉴스·관심도 데이터 미확보(임의 점수 없음)"}
        applied = {k: weights[k] for k in COMPONENTS if comp[k]["available"] and weights[k] > 0}
        aw = sum(applied.values())
        score = sum(comp[k]["score"] * w for k, w in applied.items()) / aw if aw else None
        out.append({"stock_id": sid, "market": data.info[sid]["market"], "score": _r(score),
                    "coverage_pct": round(aw / total_w * 100, 1) if total_w else 0.0,
                    "components": comp, "applied_weights": {k: round(w / aw * 100, 2) for k, w in applied.items()}
                    if aw else {}})

    rankable = sorted((x for x in out if x["score"] is not None and x["coverage_pct"] >= params["min_coverage_pct"]),
                      key=lambda x: (-x["score"], data.info[x["stock_id"]]["code"]))
    buckets = _size_buckets(data, params)
    counters: dict[Any, int] = defaultdict(int)
    for i, x in enumerate(rankable, start=1):
        x["rank_all"] = i
        counters[x["market"]] += 1
        x["rank_market"] = counters[x["market"]]
        key = (x["market"], buckets[x["stock_id"]])
        counters[key] += 1
        x["rank_size"] = counters[key]
    for x in out:
        x["size_bucket"] = buckets[x["stock_id"]]
        x.setdefault("rank_all", None)
        x.setdefault("rank_market", None)
        x.setdefault("rank_size", None)
    meta = {
        "window": [data.dates[lo].isoformat(), data.d.isoformat()],
        "benchmarks": {m: {**b, "return_pct": _r(b["return"] * 100)} for m, b in bench.items()},
        "eligible": len(raw), "liquid": len(liquid),
        "available": {"flows": len(p_flow), "sector": len(p_sec), "trading_value_ratio": len(p_tvr),
                      "persistence": len(p_up), "news": 0},
    }
    return out, meta


# ── 사건 감지 ──────────────────────────────────────────────────
def _prior_runs(session: Session, d: date, period: int, limit: int) -> list[date]:
    return list(session.scalars(select(LeaderRun.trade_date).where(LeaderRun.period == period,
                                                                   LeaderRun.trade_date < d)
                                .order_by(LeaderRun.trade_date.desc()).limit(limit)))


def _ranks(session: Session, dates: list[date], period: int) -> dict[date, dict[int, int]]:
    out: dict[date, dict[int, int]] = defaultdict(dict)
    if not dates:
        return out
    for td, sid, rk in session.execute(select(LeaderScore.trade_date, LeaderScore.stock_id, LeaderScore.rank_all)
                                       .where(LeaderScore.period == period, LeaderScore.trade_date.in_(dates),
                                              LeaderScore.rank_all.is_not(None))):
        out[td][sid] = rk
    return out


def detect_events(session: Session, d: date, period: int, today: dict[int, int],
                  params: dict[str, Any]) -> list[dict[str, Any]]:
    top = params["top_n"]
    runs = _prior_runs(session, d, period, max(params["lookback_runs"], params["compare_runs"]))
    hist = _ranks(session, runs, period)
    events: list[dict[str, Any]] = []
    if len(runs) < params["min_history_runs"]:
        return events  # 이력이 부족하면 신규·이탈을 판단하지 않는다
    lookback = runs[:params["lookback_runs"]]
    ref_date = runs[min(params["compare_runs"], len(runs)) - 1]
    ref = hist.get(ref_date, {})
    recent = runs[:params["compare_runs"]]
    for sid, rk in today.items():
        was_top = any(hist[r].get(sid, 10**9) <= top for r in lookback)
        prev = ref.get(sid)
        if rk <= top and not was_top:
            events.append({"event_type": "new_leader", "stock_id": sid, "rank": rk, "ref_rank": prev})
        elif rk <= top and prev is not None and prev - rk >= params["rank_move"]:
            events.append({"event_type": "strengthening", "stock_id": sid, "rank": rk, "ref_rank": prev})
        elif prev is not None and prev <= top and rk - prev >= params["rank_move"] and rk <= 2 * top:
            events.append({"event_type": "weakening", "stock_id": sid, "rank": rk, "ref_rank": prev})
        elif top < rk <= 2 * top and (prev is None or prev - rk >= params["candidate_jump"]):
            events.append({"event_type": "candidate", "stock_id": sid, "rank": rk, "ref_rank": prev})
    recent_exits = set(session.scalars(select(LeaderEvent.stock_id).where(
        LeaderEvent.period == period, LeaderEvent.event_type == "exit", LeaderEvent.trade_date.in_(recent))))
    recent_top = {sid for r in recent for sid, rk in hist.get(r, {}).items() if rk <= top}
    for sid in recent_top:
        rk = today.get(sid)
        if (rk is None or rk > 2 * top) and sid not in recent_exits:
            last = next((hist[r][sid] for r in recent if sid in hist.get(r, {})), None)
            events.append({"event_type": "exit", "stock_id": sid, "rank": rk, "ref_rank": last})
    news = [e for e in events if e["event_type"] == "new_leader"]
    exits = [e for e in events if e["event_type"] == "exit"]
    if len(news) + len(exits) >= params["rotation_min"]:
        events.append({"event_type": "rotation", "stock_id": None,
                       "new": [e["stock_id"] for e in news], "exited": [e["stock_id"] for e in exits]})
    return events


# ── 실행 ───────────────────────────────────────────────────────
def compute_leaders(session: Session, d: date, *, periods: list[int] | None = None,
                    trigger_ai: bool = True) -> dict[str, Any]:
    version = active_version(session)
    params = validate_params(version.params)
    periods = [p for p in (periods or params["periods"]) if p in params["periods"]] or params["periods"]
    data = _Data(session, d, max(periods))
    if not data.today:
        raise LookupError(f"{d} 공공데이터 시세가 없습니다(public_data.daily_prices 먼저 수집)")
    results: dict[int, list[dict[str, Any]]] = {}
    metas: dict[int, dict[str, Any]] = {}
    for n in periods:
        rows, meta = compute_period(data, n, params)
        results[n], metas[n] = rows, meta

    # 기간 유형 라벨(단기·중기·장기)
    top = params["top_n"]
    horizon: dict[int, set[str]] = defaultdict(set)
    for n, lab in ((5, "short_term"), (20, "mid_term"), (60, "long_term"), (120, "long_term")):
        for x in results.get(n, []):
            if x["rank_all"] is not None and x["rank_all"] <= top:
                horizon[x["stock_id"]].add(lab)

    summary: dict[str, Any] = {"trade_date": d.isoformat(), "version": version.version, "periods": {}}
    ai_trigger = False
    for n in periods:
        rows = results[n]
        session.execute(delete(LeaderScore).where(LeaderScore.trade_date == d, LeaderScore.period == n))
        session.execute(delete(LeaderEvent).where(LeaderEvent.trade_date == d, LeaderEvent.period == n))
        if metas[n].get("skipped"):
            session.execute(delete(LeaderRun).where(LeaderRun.trade_date == d, LeaderRun.period == n))
            summary["periods"][n] = {"skipped": metas[n]["skipped"]}
            continue
        events = []
        if n in params["event_periods"] and rows:
            today = {x["stock_id"]: x["rank_all"] for x in rows if x["rank_all"] is not None}
            events = detect_events(session, d, n, today, params)
        ev_by_stock: dict[int, list[str]] = defaultdict(list)
        for e in events:
            if e["stock_id"] is not None:
                ev_by_stock[e["stock_id"]].append(e["event_type"])
        for x in rows:
            session.add(LeaderScore(
                trade_date=d, period=n, stock_id=x["stock_id"], algorithm_version_id=version.id,
                market=x["market"], size_bucket=x["size_bucket"], score=x["score"], coverage_pct=x["coverage_pct"],
                components=x["components"], applied_weights=x["applied_weights"], rank_all=x["rank_all"],
                rank_market=x["rank_market"], rank_size=x["rank_size"],
                labels=sorted(horizon.get(x["stock_id"], set())) + ev_by_stock.get(x["stock_id"], [])))
        for e in events:
            detail = {k: v for k, v in e.items() if k not in ("event_type", "stock_id")}
            if e["stock_id"] is not None:
                info = data.info.get(e["stock_id"], {})
                detail |= {"code": info.get("code"), "name": info.get("name")}
            else:
                detail["new_codes"] = [data.info[s]["code"] for s in e.get("new", []) if s in data.info]
                detail["exited_codes"] = [data.info[s]["code"] for s in e.get("exited", []) if s in data.info]
            stmt = insert(LeaderEvent).values(trade_date=d, period=n, event_type=e["event_type"],
                                              stock_id=e["stock_id"], detail=detail)
            session.execute(stmt.on_conflict_do_nothing(constraint="uq_leader_events"))
        datasets = [DS_PRICES]
        if any(b["source"] == "index" for b in metas[n].get("benchmarks", {}).values()):
            datasets.append(DS_INDEX)
        if metas[n].get("available", {}).get("flows"):
            datasets.append(DS_FLOWS)
        values = {"trade_date": d, "period": n, "algorithm_version_id": version.id, "universe": len(rows),
                  "ranked": sum(1 for x in rows if x["rank_all"] is not None), "datasets": datasets,
                  "meta": {**metas[n], "params": params, "version": version.version}}
        stmt = insert(LeaderRun).values(**values)
        session.execute(stmt.on_conflict_do_update(
            index_elements=["trade_date", "period"],
            set_={k: getattr(stmt.excluded, k) for k in values if k not in ("trade_date", "period")}))
        counts: dict[str, int] = defaultdict(int)
        for e in events:
            counts[e["event_type"]] += 1
        summary["periods"][n] = {"universe": values["universe"], "ranked": values["ranked"], "events": dict(counts)}
        if n == params["main_period"] and (counts.get("new_leader") or counts.get("rotation")):
            ai_trigger = True
    session.commit()

    if trigger_ai and ai_trigger and params.get("ai_on_events"):
        summary["ai"] = _trigger_ai(session, d)
    return summary


def _trigger_ai(session: Session, d: date) -> dict[str, Any]:
    """신규 주도주·주도권 교체 사건 → market-leaders 해설 작업(같은 날짜는 한 번만)."""
    from app.ai import jobs as ai_jobs
    from app.ai.licenses import LicenseBlockedError

    try:
        job = ai_jobs.create_ai_job(session, "market-leaders", d, created_by="leader-events")
    except LicenseBlockedError as e:
        session.rollback()
        return {"created": False, "reason": str(e)}
    except LookupError as e:
        session.rollback()
        return {"created": False, "reason": str(e)}
    for ev in session.scalars(select(LeaderEvent).where(LeaderEvent.trade_date == d,
                                                        LeaderEvent.event_type.in_(("new_leader", "rotation")))):
        ev.ai_job_id = job.id
    session.commit()
    return {"created": True, "ai_job_id": job.id, "status": job.status}


def latest_leader_date(session: Session, period: int | None = None) -> date | None:
    q = select(LeaderRun.trade_date)
    if period:
        q = q.where(LeaderRun.period == period)
    return session.scalar(q.order_by(LeaderRun.trade_date.desc()).limit(1))


# ── 조회(화면·API·AI 요청 공용) ────────────────────────────────
def _brief(row: LeaderScore, stock: Stock) -> dict[str, Any]:
    c = row.components or {}
    return {
        "code": stock.short_code, "name": stock.name, "market": row.market, "size_bucket": row.size_bucket,
        "score": row.score, "coverage_pct": row.coverage_pct, "rank_all": row.rank_all,
        "rank_market": row.rank_market, "rank_size": row.rank_size, "labels": row.labels,
        "relative_pp": (c.get("rel_return") or {}).get("relative_pp"),
        "stock_return_pct": (c.get("rel_return") or {}).get("stock_return_pct"),
        "trading_value_avg_display": (c.get("trading_value") or {}).get("avg_display"),
        "sector_name": (c.get("sector") or {}).get("sector_name"),
    }


def leaders_view(session: Session, d: date, period: int, *, market: str | None = None,
                 size: str | None = None, limit: int = 50) -> dict[str, Any]:
    run = session.get(LeaderRun, (d, period))
    if run is None:
        return {"available": False, "trade_date": d.isoformat(), "period": period}
    q = (select(LeaderScore, Stock).join(Stock, Stock.id == LeaderScore.stock_id)
         .where(LeaderScore.trade_date == d, LeaderScore.period == period, LeaderScore.rank_all.is_not(None)))
    if market:
        q = q.where(LeaderScore.market == market)
    if size:
        q = q.where(LeaderScore.size_bucket == size)
    order = LeaderScore.rank_size if size else LeaderScore.rank_market if market else LeaderScore.rank_all
    items = [_brief(r, s) for r, s in session.execute(q.order_by(order).limit(limit))]
    # 순위 변화: compare_runs 회 전 계산과 비교
    params = run.meta.get("params") or DEFAULT_PARAMS
    prior = _prior_runs(session, d, period, params.get("compare_runs", 5))
    if prior:
        ref = _ranks(session, [prior[-1]], period).get(prior[-1], {})
        codes = {s.short_code: s.id for s in session.scalars(select(Stock).where(
            Stock.short_code.in_([i["code"] for i in items])))}
        for it in items:
            prev = ref.get(codes.get(it["code"], -1))
            it["ref_rank"] = prev
            it["rank_change"] = (prev - it["rank_all"]) if prev and it["rank_all"] else None
        ref_date = prior[-1].isoformat()
    else:
        ref_date = None
    return {"available": True, "trade_date": d.isoformat(), "period": period, "items": items,
            "ref_date": ref_date, "universe": run.universe, "ranked": run.ranked, "datasets": run.datasets,
            "meta": {k: v for k, v in run.meta.items() if k != "params"},
            "weights": params.get("weights"), "top_n": params.get("top_n"), "version": run.meta.get("version")}


def events_view(session: Session, d: date | None = None, *, days: int = 20, period: int | None = None,
                limit: int = 200) -> list[dict[str, Any]]:
    q = select(LeaderEvent)
    if d:
        dates = list(session.scalars(select(LeaderRun.trade_date).where(LeaderRun.trade_date <= d)
                                     .group_by(LeaderRun.trade_date).order_by(LeaderRun.trade_date.desc())
                                     .limit(days)))
        q = q.where(LeaderEvent.trade_date.in_(dates))
    if period:
        q = q.where(LeaderEvent.period == period)
    return [{"trade_date": e.trade_date.isoformat(), "period": e.period, "event_type": e.event_type,
             "label": LABELS.get(e.event_type, e.event_type), **(e.detail or {}), "ai_job_id": e.ai_job_id}
            for e in session.scalars(q.order_by(LeaderEvent.trade_date.desc(), LeaderEvent.id).limit(limit))]


def rank_history(session: Session, d: date, period: int, *, codes: list[str] | None = None, runs: int = 20,
                 top: int = 10) -> dict[str, Any]:
    """최근 runs 회 계산의 순위 이력. codes 가 없으면 기준일 상위 top 종목."""
    dates = sorted([d] + _prior_runs(session, d, period, runs - 1))
    if codes:
        stocks = list(session.scalars(select(Stock).where(Stock.short_code.in_(codes))))
    else:
        stocks = [s for _, s in session.execute(
            select(LeaderScore, Stock).join(Stock, Stock.id == LeaderScore.stock_id)
            .where(LeaderScore.trade_date == d, LeaderScore.period == period, LeaderScore.rank_all.is_not(None))
            .order_by(LeaderScore.rank_all).limit(top))]
    ids = {s.id: s for s in stocks}
    hist: dict[int, dict[str, Any]] = defaultdict(dict)
    for td, sid, rk, sc in session.execute(
            select(LeaderScore.trade_date, LeaderScore.stock_id, LeaderScore.rank_all, LeaderScore.score)
            .where(LeaderScore.period == period, LeaderScore.trade_date.in_(dates),
                   LeaderScore.stock_id.in_(list(ids)))):
        hist[sid][td.isoformat()] = {"rank": rk, "score": sc}
    return {"period": period, "dates": [x.isoformat() for x in dates],
            "series": [{"code": s.short_code, "name": s.name,
                        "points": [{"date": x.isoformat(), **(hist[s.id].get(x.isoformat()) or
                                                              {"rank": None, "score": None})} for x in dates]}
                       for s in stocks]}


def stock_detail(session: Session, code: str, d: date | None = None) -> dict[str, Any] | None:
    stock = session.scalar(select(Stock).where(Stock.short_code == code).order_by(Stock.id.desc()).limit(1))
    if stock is None:
        return None
    if d is None:
        d = session.scalar(select(LeaderScore.trade_date).where(LeaderScore.stock_id == stock.id)
                           .order_by(LeaderScore.trade_date.desc()).limit(1))
    if d is None:
        return {"code": stock.short_code, "name": stock.name, "market": stock.market, "available": False}
    rows = {r.period: r for r in session.scalars(select(LeaderScore).where(LeaderScore.stock_id == stock.id,
                                                                           LeaderScore.trade_date == d))}
    periods = {}
    for n, r in sorted(rows.items()):
        run = session.get(LeaderRun, (d, n))
        periods[n] = {"score": r.score, "coverage_pct": r.coverage_pct, "rank_all": r.rank_all,
                      "rank_market": r.rank_market, "rank_size": r.rank_size, "size_bucket": r.size_bucket,
                      "labels": r.labels, "applied_weights": r.applied_weights, "components": r.components,
                      "ranked": run.ranked if run else None,
                      "benchmark": ((run.meta or {}).get("benchmarks") or {}).get(r.market) if run else None,
                      "datasets": run.datasets if run else []}
    main = (validate_params(active_version(session).params))["main_period"]
    hist = rank_history(session, d, main, codes=[code], runs=60)
    events = [e for e in events_view(session, d, days=120) if e.get("code") == code]
    return {"code": stock.short_code, "name": stock.name, "market": stock.market, "available": True,
            "trade_date": d.isoformat(), "periods": periods, "main_period": main,
            "history": hist["series"][0]["points"] if hist["series"] else [], "events": events,
            "component_labels": COMPONENT_LABELS}


def rotation_view(session: Session, d: date, period: int, *, runs: int = 20) -> dict[str, Any]:
    """상위 N 구성의 변화: 기간 내 새로 들어온 종목·빠진 종목·유지 종목."""
    run = session.get(LeaderRun, (d, period))
    if run is None:
        return {"available": False}
    top = (run.meta.get("params") or DEFAULT_PARAMS)["top_n"]
    prior = _prior_runs(session, d, period, runs - 1)
    if not prior:
        return {"available": False, "note": "비교할 과거 계산 없음"}
    start = prior[-1]
    ranks = _ranks(session, [start, d], period)
    a = {s for s, r in ranks.get(start, {}).items() if r <= top}
    b = {s for s, r in ranks.get(d, {}).items() if r <= top}
    names = {s.id: s for s in session.scalars(select(Stock).where(Stock.id.in_(list(a | b))))}

    def fmt(ids: set[int], src: dict[int, int]) -> list[dict[str, Any]]:
        return sorted(({"code": names[i].short_code, "name": names[i].name, "rank": src.get(i)} for i in ids
                       if i in names), key=lambda x: x["rank"] or 10**9)
    return {"available": True, "from": start.isoformat(), "to": d.isoformat(), "top_n": top,
            "entered": fmt(b - a, ranks.get(d, {})), "exited": fmt(a - b, ranks.get(start, {})),
            "stayed": fmt(a & b, ranks.get(d, {})),
            "turnover_pct": round(len(b - a) / top * 100, 1) if top else None}


def sector_leaders(session: Session, d: date, period: int, *, per_sector: int = 3) -> list[dict[str, Any]]:
    rows = session.execute(select(LeaderScore, Stock).join(Stock, Stock.id == LeaderScore.stock_id)
                           .where(LeaderScore.trade_date == d, LeaderScore.period == period,
                                  LeaderScore.rank_all.is_not(None)).order_by(LeaderScore.rank_all))
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r, s in rows:
        sec = (r.components.get("sector") or {})
        name = sec.get("sector_name") or sec.get("sector_code")
        if name and len(groups[name]) < per_sector:
            groups[name].append(_brief(r, s))
    out = [{"sector": k, "leaders": v, "best_rank": v[0]["rank_all"]} for k, v in groups.items()]
    return sorted(out, key=lambda x: x["best_rank"])[:15]
