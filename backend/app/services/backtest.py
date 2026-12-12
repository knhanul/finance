"""v0.5 ③ 분석 알고리즘 백테스트(요구사항 13장).

신호(발견 목록)는 **발견 당시 저장된 결과**만 쓴다.
- hidden: hidden_stock_scores 의 유형 일치(또는 신규 발견만) 종목
- leaders: leader_scores 의 기간별 전체 순위 상위 N
- themes: theme_scores 상위 N 테마의 **계산 당시 구성 종목**(metrics.stocks) — 현재 테마 구성을 과거에 소급하지 않는다

성과: 신호일 다음 거래일부터 h 거래일(5·20·60·120) 동안의 일별 등락률 누적 수익률과 같은 기간 시장 벤치마크
(지수가 있으면 지수, 없으면 같은 시장 전 종목 중앙값) 대비 초과 수익률.
- 아직 h 거래일이 지나지 않은 신호는 'pending' 으로 통계에서 뺀다.
- 기간 중 시세가 끊긴 종목(상장폐지·거래정지)은 마지막 거래일까지의 수익률로 포함하고 'ended_early' 로 표시한다
  (빼면 생존자 편향이 생긴다).
- 성공·실패를 가리지 않고 모든 사례를 저장한다. 기간을 앞·뒤 절반으로 나눈 결과를 함께 보여 과최적화를 점검한다.
"""

from __future__ import annotations

import math
import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    AnalysisAlgorithmVersion,
    BacktestResult,
    HiddenScan,
    HiddenStockScore,
    LeaderRun,
    LeaderScore,
    MarketIndexDaily,
    Stock,
    StockPriceDaily,
    Theme,
    ThemeScore,
)
from app.services.hidden import TYPE_LABELS
from app.services.market import DS_INDEX, DS_PRICES, MARKET_INDEX, _r

HORIZONS = (5, 20, 60, 120)
KINDS = {"hidden": "숨은 상승주", "leaders": "주도주", "themes": "테마 온도"}
MAX_ITEMS = 5000
BACKFILL_LAG_DAYS = 3


def validate(kind: str, p: dict[str, Any]) -> dict[str, Any]:
    if kind not in KINDS:
        raise ValueError(f"kind 는 {', '.join(KINDS)}")
    start, end = p.get("start"), p.get("end")
    if not isinstance(start, date) or not isinstance(end, date) or start > end:
        raise ValueError("start ≤ end 날짜가 필요합니다")
    horizons = sorted({int(h) for h in (p.get("horizons") or HORIZONS)})
    if any(h < 1 or h > 250 for h in horizons):
        raise ValueError("horizons 는 1~250 거래일")
    out = {"start": start, "end": end, "horizons": horizons}
    if kind == "hidden":
        t = p.get("type") or "steady"
        if t not in TYPE_LABELS:
            raise ValueError("type 이 올바르지 않습니다")
        out |= {"type": t, "new_only": bool(p.get("new_only"))}
    else:
        top = int(p["top_n"]) if p.get("top_n") is not None else (20 if kind == "leaders" else 5)
        if not 1 <= top <= 200:
            raise ValueError("top_n 은 1~200")
        out["top_n"] = top
        if kind == "leaders":
            out["period"] = int(p["period"]) if p.get("period") is not None else 20
    return out


# ── 신호 ───────────────────────────────────────────────────────
def _signals(session: Session, kind: str, p: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """[{date, stock_id, label}] 와 사용된 알고리즘 버전, 소급 계산 통계."""
    sig, versions, backfilled, dates = [], set(), set(), set()
    if kind == "hidden":
        scans = {s.trade_date: s for s in session.scalars(select(HiddenScan).where(
            HiddenScan.trade_date.between(p["start"], p["end"])))}
        col = HiddenStockScore.new_types if p["new_only"] else HiddenStockScore.types
        for d, sid in session.execute(select(HiddenStockScore.trade_date, HiddenStockScore.stock_id)
                                      .where(HiddenStockScore.trade_date.between(p["start"], p["end"]),
                                             col.contains([p["type"]]))):
            sig.append({"date": d, "stock_id": sid, "label": TYPE_LABELS[p["type"]]})
        for d, s in scans.items():
            dates.add(d)
            versions.add(s.algorithm_version_id)
            if s.computed_at and s.computed_at.date() > d + timedelta(days=BACKFILL_LAG_DAYS):
                backfilled.add(d)
    elif kind == "leaders":
        runs = {r.trade_date: r for r in session.scalars(select(LeaderRun).where(
            LeaderRun.trade_date.between(p["start"], p["end"]), LeaderRun.period == p["period"]))}
        for d, sid, rank, vid in session.execute(
                select(LeaderScore.trade_date, LeaderScore.stock_id, LeaderScore.rank_all,
                       LeaderScore.algorithm_version_id)
                .where(LeaderScore.trade_date.between(p["start"], p["end"]), LeaderScore.period == p["period"],
                       LeaderScore.rank_all.is_not(None), LeaderScore.rank_all <= p["top_n"])):
            sig.append({"date": d, "stock_id": sid, "label": f"{rank}위"})
            versions.add(vid)
        for d, r in runs.items():
            dates.add(d)
            if r.computed_at and r.computed_at.date() > d + timedelta(days=BACKFILL_LAG_DAYS):
                backfilled.add(d)
    else:
        names = dict(session.execute(select(Theme.id, Theme.name)).all())
        rows = session.execute(select(ThemeScore).where(ThemeScore.trade_date.between(p["start"], p["end"]),
                                                        ThemeScore.rank.is_not(None),
                                                        ThemeScore.rank <= p["top_n"]))
        for (r,) in rows:
            dates.add(r.trade_date)
            versions.add(r.algorithm_version_id)
            if r.computed_at and r.computed_at.date() > r.trade_date + timedelta(days=BACKFILL_LAG_DAYS):
                backfilled.add(r.trade_date)
            for st in (r.metrics or {}).get("stocks", []):
                sig.append({"date": r.trade_date, "stock_id": st["stock_id"],
                            "label": f"{names.get(r.theme_id, r.theme_id)} {r.rank}위"})
    vnames = [v for (v,) in session.execute(select(AnalysisAlgorithmVersion.version)
                                            .where(AnalysisAlgorithmVersion.id.in_(versions))
                                            .order_by(AnalysisAlgorithmVersion.id))]
    return sig, vnames, {"signal_dates": len(dates), "backfilled_dates": len(backfilled)}


# ── 가격 ───────────────────────────────────────────────────────
class _Prices:
    """기간 내 전 종목 누적 로그 수준(일별 등락률 기반). 벤치마크 중앙값 계산에도 쓴다."""

    def __init__(self, session: Session, start: date, max_h: int):
        self.dates = list(session.scalars(
            select(StockPriceDaily.trade_date).where(StockPriceDaily.provider_code == "public_data",
                                                     StockPriceDaily.adjusted.is_(False),
                                                     StockPriceDaily.trade_date >= start)
            .group_by(StockPriceDaily.trade_date).order_by(StockPriceDaily.trade_date)))
        self.pos = {d: i for i, d in enumerate(self.dates)}
        n = len(self.dates)
        self.lvl: dict[int, list[float | None]] = {}
        self.market: dict[int, str] = {}
        rates: dict[int, list[float | None]] = defaultdict(lambda: [None] * n)
        q = (select(StockPriceDaily.stock_id, StockPriceDaily.trade_date, StockPriceDaily.change_rate, Stock.market)
             .join(Stock, Stock.id == StockPriceDaily.stock_id)
             .where(StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False),
                    StockPriceDaily.trade_date >= start, Stock.market.in_(tuple(MARKET_INDEX))))
        for sid, d, rate, mk in session.execute(q):
            rates[sid][self.pos[d]] = float(rate) if rate is not None else None
            self.market[sid] = mk
        for sid, rs in rates.items():
            acc, out = 0.0, []
            for r in rs:
                if r is None:
                    out.append(None)
                else:
                    acc += math.log1p(r / 100)
                    out.append(acc)
            self.lvl[sid] = out
        self.index: dict[str, dict[date, float]] = {}
        for mk, code in MARKET_INDEX.items():
            self.index[mk] = {d: float(c) for d, c in session.execute(
                select(MarketIndexDaily.trade_date, MarketIndexDaily.close)
                .where(MarketIndexDaily.index_code == code, MarketIndexDaily.provider_code == "kis",
                       MarketIndexDaily.trade_date >= start)) if c is not None}
        self._bench: dict[tuple[int, int, str], tuple[float | None, str]] = {}
        self.used_index = False

    def base_level(self, sid: int, i: int) -> float | None:
        """신호일 종가 수준(그날 시세가 없으면 계산하지 않음)."""
        lv = self.lvl.get(sid)
        return lv[i] if lv and i < len(lv) else None

    def forward(self, sid: int, i: int, h: int) -> tuple[float | None, int, bool]:
        """(수익률, 실제 경과 거래일, 조기 종료 여부)."""
        lv = self.lvl.get(sid)
        b = self.base_level(sid, i)
        if b is None or lv is None:
            return None, 0, False
        j = i + h
        if j >= len(self.dates):
            return None, 0, False  # 아직 기간이 지나지 않음
        if lv[j] is not None:
            return math.expm1(lv[j] - b), h, False
        k = max((x for x in range(i + 1, j + 1) if lv[x] is not None), default=None)
        if k is None:
            return 0.0, 0, True
        return math.expm1(lv[k] - b), k - i, True

    def bench(self, i: int, h: int, market: str) -> float | None:
        key = (i, h, market)
        if key in self._bench:
            return self._bench[key][0]
        j = i + h
        val, src = None, "median"
        ic = self.index.get(market, {})
        if j < len(self.dates) and self.dates[i] in ic and self.dates[j] in ic and ic[self.dates[i]]:
            val, src = ic[self.dates[j]] / ic[self.dates[i]] - 1, "index"
            self.used_index = True
        elif j < len(self.dates):
            vals = [math.expm1(lv[j] - lv[i]) for s, lv in self.lvl.items()
                    if self.market.get(s) == market and lv[i] is not None and lv[j] is not None]
            val = statistics.median(vals) if vals else None
        self._bench[key] = (val, src)
        return val


def _stats(vals: list[dict[str, Any]]) -> dict[str, Any]:
    rets = [v["ret"] for v in vals]
    exc = [v["excess"] for v in vals if v["excess"] is not None]
    if not rets:
        return {"n": 0}
    srt = sorted(rets)

    def q(p: float) -> float:
        return srt[min(len(srt) - 1, max(0, int(round(p * (len(srt) - 1)))))]

    return {"n": len(rets), "avg": _r(statistics.fmean(rets)), "median": _r(statistics.median(rets)),
            "p25": _r(q(0.25)), "p75": _r(q(0.75)), "best": _r(max(rets)), "worst": _r(min(rets)),
            "win_rate": _r(sum(1 for r in rets if r > 0) / len(rets) * 100, 1),
            "avg_excess": _r(statistics.fmean(exc)) if exc else None,
            "hit_rate": _r(sum(1 for e in exc if e > 0) / len(exc) * 100, 1) if exc else None,
            "ended_early": sum(1 for v in vals if v["ended_early"])}


def run_backtest(session: Session, kind: str, params: dict[str, Any], *, by: str | None = None) -> BacktestResult:
    p = validate(kind, params)
    sig, versions, info = _signals(session, kind, p)
    max_h = max(p["horizons"])
    px = _Prices(session, p["start"], max_h)
    names = dict(session.execute(select(Stock.id, Stock.short_code)).all())
    snames = dict(session.execute(select(Stock.id, Stock.name)).all())
    items: list[dict[str, Any]] = []
    per_h: dict[int, list[dict[str, Any]]] = defaultdict(list)
    pending: dict[int, int] = defaultdict(int)
    no_price = 0
    for s in sorted(sig, key=lambda x: (x["date"], x["stock_id"])):
        i = px.pos.get(s["date"])
        if i is None or px.base_level(s["stock_id"], i) is None:
            no_price += 1
            continue
        mk = px.market.get(s["stock_id"], "KOSPI")
        it: dict[str, Any] = {"date": s["date"].isoformat(), "code": names.get(s["stock_id"]),
                              "name": snames.get(s["stock_id"]), "label": s["label"], "h": {}}
        for h in p["horizons"]:
            ret, days, early = px.forward(s["stock_id"], i, h)
            if ret is None:
                pending[h] += 1
                continue
            b = px.bench(i, h, mk)
            rec = {"ret": ret * 100, "excess": (ret - b) * 100 if b is not None else None, "ended_early": early,
                   "date": s["date"]}
            per_h[h].append(rec)
            it["h"][str(h)] = {"ret": _r(rec["ret"]), "excess": _r(rec["excess"]), "days": days,
                               **({"ended_early": True} if early else {})}
        items.append(it)
    mid = p["start"] + (p["end"] - p["start"]) / 2
    summary = {"signals": len(sig), "evaluated": len(items), "no_price": no_price, **info, "horizons": {}}
    for h in p["horizons"]:
        vals = per_h[h]
        summary["horizons"][str(h)] = {
            **_stats(vals), "pending": pending[h],
            "first_half": _stats([v for v in vals if v["date"] <= mid]),
            "second_half": _stats([v for v in vals if v["date"] > mid])}
    notes = [
        "발견 당시 저장된 목록만 사용(현재 조건으로 다시 계산하지 않음).",
        "상장폐지·거래정지로 시세가 끊긴 종목은 마지막 거래일까지 수익률로 포함(생존자 편향 방지).",
        "아직 기간이 지나지 않은 신호는 통계에서 제외(pending).",
    ]
    if info["backfilled_dates"]:
        notes.append(f"{info['backfilled_dates']}개 신호일은 나중에 일괄 계산한 결과입니다. 시세는 당시 값이지만 "
                     "관리종목·거래정지 제외는 계산 시점 상태를 썼고, 테마 온도는 계산 시점 구성 종목을 썼습니다.")
    if kind == "hidden":
        notes.append("실적 조건은 공시일(접수일) 이전 자료만 사용.")
    if len(versions) > 1:
        notes.append(f"기간 중 알고리즘 버전이 바뀌었습니다({', '.join(versions)}).")
    notes.append("과거 성과는 미래 수익을 보장하지 않으며 투자 추천이 아닙니다.")
    datasets = [DS_PRICES] + ([DS_INDEX] if px.used_index else [])
    res = BacktestResult(kind=kind, params={**p, "start": p["start"].isoformat(), "end": p["end"].isoformat()},
                         summary=summary, items=items[:MAX_ITEMS], notes=notes, versions=versions,
                         datasets=datasets, created_by=by)
    if len(items) > MAX_ITEMS:
        res.notes = [*notes, f"사례가 {len(items)}건이라 앞 {MAX_ITEMS}건만 저장했습니다(통계는 전체 기준)."]
    session.add(res)
    session.commit()
    return res


def brief(r: BacktestResult) -> dict[str, Any]:
    return {"id": r.id, "kind": r.kind, "kind_label": KINDS[r.kind], "params": r.params, "summary": r.summary,
            "versions": r.versions, "datasets": r.datasets, "notes": r.notes, "created_by": r.created_by,
            "created_at": r.created_at.isoformat() if r.created_at else None}


def list_results(session: Session, *, kind: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    q = select(BacktestResult).order_by(BacktestResult.id.desc()).limit(limit)
    if kind:
        q = q.where(BacktestResult.kind == kind)
    return [brief(r) for r in session.scalars(q)]


def detail(session: Session, rid: int, *, horizon: int | None = None, order: str = "worst",
           limit: int = 50) -> dict[str, Any] | None:
    r = session.get(BacktestResult, rid)
    if r is None:
        return None
    h = str(horizon or r.params["horizons"][min(1, len(r.params["horizons"]) - 1)])
    done = [i for i in r.items if h in i["h"]]

    def keyf(i: dict[str, Any]) -> float:
        v = i["h"][h]
        return v["excess"] if v["excess"] is not None else v["ret"]

    done.sort(key=keyf, reverse=order == "best")
    by_date: dict[str, list[float]] = defaultdict(list)
    for i in r.items:
        if h in i["h"] and i["h"][h]["excess"] is not None:
            by_date[i["date"]].append(i["h"][h]["excess"])
    series = [{"date": d, "avg_excess": _r(statistics.fmean(v)), "n": len(v)} for d, v in sorted(by_date.items())]
    return {**brief(r), "horizon": int(h), "items": done[:limit], "series": series}


def latest_hidden_summaries(session: Session) -> dict[str, Any]:
    """유형별 최근 백테스트 요약(공개 화면용)."""
    out: dict[str, Any] = {}
    for r in session.scalars(select(BacktestResult).where(BacktestResult.kind == "hidden")
                             .order_by(BacktestResult.id.desc()).limit(50)):
        t = r.params.get("type")
        if t and t not in out and not r.params.get("new_only"):
            out[t] = {"id": r.id, "start": r.params["start"], "end": r.params["end"],
                      "horizons": {h: {k: v.get(k) for k in ("n", "avg", "median", "avg_excess", "hit_rate", "win_rate",
                                                            "worst", "pending", "ended_early")}
                                   for h, v in r.summary.get("horizons", {}).items()},
                      "datasets": r.datasets, "created_at": r.created_at.isoformat() if r.created_at else None}
    return out
