"""v0.5 ② 숨은 상승주 탐색 엔진(요구사항 6.4).

당일 급등 순위가 아니라 기간 수익률·추세 안정성·낙폭·거래대금·수급·실적을 함께 보고 유형별 조건에 맞는 종목을 찾는다.

- 가격 지표는 일별 등락률(거래소 기준가 대비)을 이어 곱한 '수준'으로 계산한다(액면분할·병합 왜곡 방지).
- 조건은 {지표: {"min", "max", "eq", "allow_null"}} 형태 하나로 표현한다. 관리자 유형 조건과 사용자 검색 조건이
  같은 평가기를 쓴다. 지표가 없으면(데이터 부족) 조건 불충족으로 본다(allow_null 이 아니면).
- 종합 점수(정렬용)는 지표 백분위의 가중 평균이며, 확보되지 않은 지표는 빼고 재정규화한다.
- 거래정지·관리종목(현재 종목 상태 기준)은 제외한다.
- 결과는 검증된 투자 전략이 아닌 초기 분석 조건이며 백테스트로 평가한다. 투자 추천이 아니다.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.db.models import AnalysisAlgorithmVersion, HiddenScan, HiddenStockScore, LeaderRun, LeaderScore, Stock
from app.services import financials, leaders
from app.services.financials import DS_FINANCIALS
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_PRICES, MARKET_INDEX, _r

log = logging.getLogger(__name__)

KIND = "hidden"
MAX_PERIOD = 130  # leaders._Data 는 2배(260거래일)를 불러온다

METRICS: dict[str, dict[str, str]] = {
    "ret_20": {"label": "20일 수익률", "unit": "%"},
    "ret_60": {"label": "60일 수익률", "unit": "%"},
    "ret_120": {"label": "120일 수익률", "unit": "%"},
    "ret_240": {"label": "240일 수익률", "unit": "%"},
    "excess_60": {"label": "60일 시장 대비", "unit": "%p"},
    "excess_120": {"label": "120일 시장 대비", "unit": "%p"},
    "up_ratio_60": {"label": "60일 상승일 비율", "unit": "", "fmt": "ratio"},
    "trend_r2_60": {"label": "60일 추세 안정성(R²)", "unit": ""},
    "slope_60": {"label": "60일 추세 기울기(일)", "unit": "%"},
    "mdd_60": {"label": "60일 최대 낙폭", "unit": "%"},
    "mdd_120": {"label": "120일 최대 낙폭", "unit": "%"},
    "vol_60": {"label": "60일 변동성(연율)", "unit": "%"},
    "ma20_slope": {"label": "20일 이동평균 기울기(5일)", "unit": "%"},
    "ma_aligned": {"label": "이동평균 정배열", "unit": "", "fmt": "bool"},
    "high_pct_240": {"label": "240일 최고 대비 위치", "unit": "%"},
    "avg_tv_20": {"label": "20일 평균 거래대금", "unit": "원", "fmt": "krw"},
    "tv_pct": {"label": "거래대금 순위 백분위", "unit": ""},
    "tv_ratio_20_120": {"label": "거래대금 증가(20일/이전 120일)", "unit": "배"},
    "surge_60": {"label": "60일 중 10% 이상 급등 횟수", "unit": "회"},
    "plunge_60": {"label": "60일 중 10% 이상 급락 횟수", "unit": "회"},
    "flow_20_pct": {"label": "20일 외국인·기관 순매수/시가총액", "unit": "%"},
    "flow_pos_ratio_20": {"label": "20일 외국인·기관 순매수일 비율", "unit": "", "fmt": "ratio"},
    "range_120_pct": {"label": "직전 120일 가격 범위", "unit": "%"},
    "breakout_pct": {"label": "직전 범위 상단 돌파 폭", "unit": "%"},
    "leader_rank_20": {"label": "주도주 순위(20일)", "unit": "위"},
    "fin_improving": {"label": "실적 개선", "unit": "", "fmt": "bool"},
    "fin_q_op_yoy": {"label": "분기 영업이익 전년 동기 대비", "unit": "%"},
    "fin_ttm_op_growth": {"label": "최근 4분기 영업이익 증가율", "unit": "%"},
}
FLOW_METRICS = {"flow_20_pct", "flow_pos_ratio_20"}
FIN_METRICS = {"fin_improving", "fin_q_op_yoy", "fin_ttm_op_growth"}

TYPE_LABELS = {
    "steady": "조용한 지속 상승주",
    "low_attention": "저관심 상승주",
    "flows": "수급 누적주",
    "earnings": "실적 개선주",
    "near_high": "신고가 접근주",
    "breakout": "장기 횡보 탈출주",
    "next_leader": "차세대 주도주 후보",
}
UNAVAILABLE_TYPES = {"shareholder_return": "주주환원 개선 기업 — 배당·자사주 자료 미수집"}
SCORE_WEIGHTS = {"excess_60": 25, "trend_r2_60": 20, "up_ratio_60": 15, "mdd_60": 15, "vol_60": 10,
                 "flow_20_pct": 10, "news": 5}
LOWER_BETTER = {"mdd_60", "vol_60"}
DEFAULT_PARAMS: dict[str, Any] = {
    "types": {
        # 요구사항 6.4 초기 탐색 조건 예시
        "steady": {"ret_60": {"min": 15}, "excess_60": {"min": 0}, "up_ratio_60": {"min": 0.6},
                   "mdd_60": {"max": 12}, "avg_tv_20": {"min": 1_000_000_000}, "surge_60": {"max": 3},
                   "ma20_slope": {"min": 0}},
        "low_attention": {"ret_60": {"min": 10}, "excess_60": {"min": 0}, "trend_r2_60": {"min": 0.6},
                          "tv_pct": {"max": 50}, "leader_rank_20": {"min": 51, "allow_null": True},
                          "surge_60": {"max": 1}, "avg_tv_20": {"min": 100_000_000}},
        "flows": {"flow_20_pct": {"min": 0.3}, "flow_pos_ratio_20": {"min": 0.6}, "ret_20": {"min": 0},
                  "avg_tv_20": {"min": 500_000_000}},
        "earnings": {"fin_improving": {"eq": True}, "ret_60": {"min": 0}, "avg_tv_20": {"min": 500_000_000}},
        "near_high": {"high_pct_240": {"min": 95}, "ret_120": {"min": 0}, "mdd_60": {"max": 20},
                      "avg_tv_20": {"min": 1_000_000_000}},
        "breakout": {"range_120_pct": {"max": 30}, "breakout_pct": {"min": 3}, "tv_ratio_20_120": {"min": 1.5},
                     "avg_tv_20": {"min": 500_000_000}},
        "next_leader": {"leader_rank_20": {"min": 21, "max": 80}, "trend_r2_60": {"min": 0.5},
                        "ret_60": {"min": 10}, "excess_60": {"min": 0}},
    },
    "weights": SCORE_WEIGHTS,
    "min_window_ratio": 0.8,
    "exclude_suspended": True,
    "exclude_administrative": True,
    "ai_on_new": True,
}


# ── 조건 ───────────────────────────────────────────────────────
def validate_conditions(cond: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for k, c in (cond or {}).items():
        if k not in METRICS:
            raise ValueError(f"알 수 없는 지표: {k}")
        if not isinstance(c, dict) or not set(c) <= {"min", "max", "eq", "allow_null"} or not set(c) - {"allow_null"}:
            raise ValueError(f"{k} 조건은 min·max·eq 중 하나 이상")
        for b in ("min", "max"):
            if b in c and c[b] is not None and not isinstance(c[b], int | float):
                raise ValueError(f"{k}.{b} 는 숫자")
        out[k] = {kk: v for kk, v in c.items() if v is not None}
    return out


def check(metrics: dict[str, Any], cond: dict[str, dict[str, Any]]) -> list[dict[str, Any]] | None:
    """모든 조건 충족 시 지표별 사유 목록, 아니면 None."""
    reasons = []
    for k, c in cond.items():
        v = metrics.get(k)
        if v is None:
            if c.get("allow_null"):
                reasons.append({"metric": k, "value": None, "cond": c})
                continue
            return None
        if "eq" in c and v != c["eq"]:
            return None
        if "min" in c and (isinstance(v, bool) or v < c["min"]):
            return None
        if "max" in c and (isinstance(v, bool) or v > c["max"]):
            return None
        reasons.append({"metric": k, "value": v, "cond": c})
    return reasons


def _fmt(k: str, v: Any) -> str:
    meta = METRICS[k]
    if v is None:
        return "없음"
    if meta.get("fmt") == "bool":
        return "예" if v else "아니오"
    if meta.get("fmt") == "ratio":
        return f"{v * 100:.0f}%"
    if meta.get("fmt") == "krw":
        return f"{v / 100_000_000:,.0f}억원"
    return f"{v:g}{meta['unit']}"


def reason_text(r: dict[str, Any]) -> str:
    k, v, c = r["metric"], r["value"], r["cond"]
    parts = []
    if "min" in c:
        parts.append(f"{_fmt(k, c['min'])} 이상")
    if "max" in c:
        parts.append(f"{_fmt(k, c['max'])} 이하")
    if "eq" in c:
        parts.append(_fmt(k, c["eq"]))
    if v is None:
        return f"{METRICS[k]['label']}: 해당 없음(조건상 허용)"
    if METRICS[k].get("fmt") == "bool" and set(c) == {"eq"}:
        return f"{METRICS[k]['label']} 조건 {'충족' if v == c['eq'] else '미충족'}"
    return f"{METRICS[k]['label']} {_fmt(k, v)} (기준 {' · '.join(parts)})"


def validate_params(p: dict[str, Any]) -> dict[str, Any]:
    out = {**DEFAULT_PARAMS, **{k: v for k, v in p.items() if k in DEFAULT_PARAMS}}
    types = out["types"]
    if not set(types) <= set(TYPE_LABELS):
        raise ValueError(f"유형은 {', '.join(TYPE_LABELS)}")
    out["types"] = {t: validate_conditions(c) for t, c in types.items()}
    w = out["weights"]
    if not set(w) <= set(SCORE_WEIGHTS) or any(not isinstance(v, int | float) or not 0 <= v <= 100 for v in w.values()):
        raise ValueError(f"weights 는 {', '.join(SCORE_WEIGHTS)} 의 0~100")
    if sum(v for k, v in w.items() if k != "news") <= 0:
        raise ValueError("확보 가능한 지표의 가중치 합이 0 입니다")
    if not 0 < float(out["min_window_ratio"]) <= 1:
        raise ValueError("min_window_ratio 는 0~1")
    return out


def active_version(session: Session) -> AnalysisAlgorithmVersion:
    q = select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND,
                                               AnalysisAlgorithmVersion.active.is_(True))
    v = session.scalar(q)
    if v is None:
        if not session.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)):
            session.add(AnalysisAlgorithmVersion(kind=KIND, version="hs-1", params=DEFAULT_PARAMS, active=True,
                                                 note="요구사항 6.4 초기 탐색 조건", created_by="seed"))
            session.commit()
        v = session.scalar(q)
    if v is None:
        raise LookupError("활성 숨은 상승주 알고리즘 버전이 없습니다")
    return v


def create_version(session: Session, params: dict[str, Any], *, note: str | None, by: str,
                   activate: bool) -> AnalysisAlgorithmVersion:
    active_version(session)
    clean = validate_params(params)
    n = session.scalar(select(func.count()).select_from(AnalysisAlgorithmVersion)
                       .where(AnalysisAlgorithmVersion.kind == KIND)) or 0
    v = AnalysisAlgorithmVersion(kind=KIND, version=f"hs-{n + 1}", params=clean, active=False, note=note,
                                 created_by=by)
    session.add(v)
    session.flush()
    if activate:
        for o in session.scalars(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)):
            o.active = o.id == v.id
    session.commit()
    return v


def list_versions(session: Session) -> list[dict[str, Any]]:
    active_version(session)
    return [{"id": v.id, "version": v.version, "params": v.params, "active": v.active, "note": v.note,
             "created_by": v.created_by, "created_at": v.created_at.isoformat() if v.created_at else None}
            for v in session.scalars(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)
                                     .order_by(AnalysisAlgorithmVersion.id.desc()))]


# ── 지표 계산 ──────────────────────────────────────────────────
def _window(rates: list[float | None], n: int, ratio: float) -> list[float] | None:
    if len(rates) < n:
        return None
    w = [r for r in rates[-n:] if r is not None]
    return w if len(w) >= math.ceil(n * ratio) else None


def _levels(rates: list[float | None]) -> list[float | None]:
    out: list[float | None] = []
    lvl, started = 1.0, False
    for r in rates:
        if r is None:
            out.append(lvl if started else None)
            continue
        started = True
        lvl *= 1 + r / 100
        out.append(lvl)
    return out


def _mdd(levels: list[float]) -> float:
    peak, worst = levels[0], 0.0
    for v in levels:
        peak = max(peak, v)
        worst = min(worst, v / peak - 1)
    return -worst * 100


def _ma(levels: list[float | None], n: int, end: int) -> float | None:
    seg = [x for x in levels[max(0, end - n):end] if x is not None]
    return statistics.fmean(seg) if len(seg) >= n * 0.8 else None


def stock_metrics(rates: list[float | None], tvs: list[float | None], ratio: float) -> dict[str, Any]:
    m: dict[str, Any] = {}
    lv = _levels(rates)
    for n in (20, 60, 120, 240):
        w = _window(rates, n, ratio)
        m[f"ret_{n}"] = _r((math.prod(1 + r / 100 for r in w) - 1) * 100) if w else None
    w60 = _window(rates, 60, ratio)
    if w60:
        m["up_ratio_60"] = _r(sum(1 for r in w60 if r > 0) / len(w60), 3)
        t = leaders.trend_r2(w60)
        if t:
            m["slope_60"] = _r((math.exp(t[0]) - 1) * 100, 3)
            m["trend_r2_60"] = _r(t[1] if t[0] > 0 else 0.0, 3)
        m["vol_60"] = _r(statistics.pstdev(w60) * math.sqrt(250), 1)
        m["surge_60"] = sum(1 for r in w60 if r >= 10)
        m["plunge_60"] = sum(1 for r in w60 if r <= -10)
    for n in (60, 120):
        seg = [x for x in lv[-(n + 1):] if x is not None]
        if _window(rates, n, ratio) and len(seg) >= 2:
            m[f"mdd_{n}"] = _r(_mdd(seg), 1)
    end = len(lv)
    if lv and lv[-1] is not None:
        ma20, ma20_5 = _ma(lv, 20, end), _ma(lv, 20, end - 5)
        m["ma20_slope"] = _r((ma20 / ma20_5 - 1) * 100) if ma20 and ma20_5 else None
        mas = [_ma(lv, n, end) for n in (5, 20, 60, 120)]
        m["ma_aligned"] = all(x is not None for x in mas) and mas[0] > mas[1] > mas[2] > mas[3]  # type: ignore
        seg240 = [x for x in lv[-240:] if x is not None]
        if len(seg240) >= 200:
            m["high_pct_240"] = _r(lv[-1] / max(seg240) * 100, 1)
        prior = [x for x in lv[-140:-20] if x is not None]
        if len(prior) >= 96:
            lo, hi = min(prior), max(prior)
            m["range_120_pct"] = _r((hi / lo - 1) * 100, 1)
            m["breakout_pct"] = _r((lv[-1] / hi - 1) * 100, 1)
    tv20 = [t for t in tvs[-20:] if t is not None]
    if len(tv20) >= 16:
        m["avg_tv_20"] = int(statistics.fmean(tv20))
        tvp = [t for t in tvs[-140:-20] if t is not None]
        if len(tvp) >= 96 and statistics.fmean(tvp) > 0:
            m["tv_ratio_20_120"] = _r(statistics.fmean(tv20) / statistics.fmean(tvp))
    return m


def compute_universe(session: Session, d: date, p: dict[str, Any]) -> dict[str, Any]:
    data = leaders._Data(session, d, MAX_PERIOD)
    if not data.today:
        raise LookupError(f"{d} 공공데이터 시세가 없습니다")
    status = {sid: (sus, adm) for sid, sus, adm in session.execute(
        select(Stock.id, Stock.is_suspended, Stock.is_administrative).where(Stock.id.in_(data.today)))}
    excluded = {"suspended": 0, "administrative": 0}
    sids = []
    for sid in data.today:
        sus, adm = status.get(sid, (False, False))
        if p["exclude_suspended"] and sus:
            excluded["suspended"] += 1
        elif p["exclude_administrative"] and adm:
            excluded["administrative"] += 1
        else:
            sids.append(sid)
    ratio = float(p["min_window_ratio"])
    met = {sid: stock_metrics(data.rate[sid], data.tv[sid], ratio) for sid in sids}
    met = {s: m for s, m in met.items() if m.get("ret_20") is not None}
    # 시장 대비: 지수(있으면) 또는 시장 종목 중앙값
    used_index = False
    for n in (60, 120):
        for market in MARKET_INDEX:
            ic = data.index_close.get(market, {})
            start = data.dates[-n - 1] if len(data.dates) > n else None
            ms = [s for s in met if data.info[s]["market"] == market]
            if start and start in ic and d in ic and ic[start]:
                bench = (ic[d] / ic[start] - 1) * 100
                used_index = True
            else:
                vals = [met[s][f"ret_{n}"] for s in ms if met[s].get(f"ret_{n}") is not None]
                bench = statistics.median(vals) if vals else None
            for s in ms:
                r = met[s].get(f"ret_{n}")
                met[s][f"excess_{n}"] = _r(r - bench) if r is not None and bench is not None else None
    tvp = leaders.percentiles({s: m["avg_tv_20"] for s, m in met.items() if m.get("avg_tv_20") is not None})
    for s, v in tvp.items():
        met[s]["tv_pct"] = _r(v, 1)
    # 수급(최근 20거래일)
    flow_dates = set(data.dates[-20:])
    used_flows = False
    for s, m in met.items():
        fl = {k: v for k, v in data.flows.get(s, {}).items() if k in flow_dates}
        cap = data.cap.get(s)
        if len(fl) >= 16 and cap:
            m["flow_20_pct"] = _r(sum(fl.values()) / cap * 100, 3)
            m["flow_pos_ratio_20"] = _r(sum(1 for v in fl.values() if v > 0) / len(fl), 3)
            used_flows = True
    # 주도주 순위(20일) — 같은 날 계산 결과가 있으면
    leader_ds: list[str] = []
    run = session.get(LeaderRun, (d, 20))
    if run is not None:
        leader_ds = list(run.datasets or [])
        for sid, rank in session.execute(select(LeaderScore.stock_id, LeaderScore.rank_all)
                                         .where(LeaderScore.trade_date == d, LeaderScore.period == 20)):
            if sid in met:
                met[sid]["leader_rank_20"] = rank
    # 실적(공시일 ≤ 기준일 보고서만)
    comp = dict(session.execute(select(Stock.id, Stock.company_id).where(Stock.id.in_(list(met)),
                                                                         Stock.company_id.is_not(None))).all())
    fm = financials.metrics_for(session, list(set(comp.values())), d)
    used_fin = False
    for s, cid in comp.items():
        f = fm.get(cid)
        if f:
            met[s]["fin_improving"] = bool(f.get("improving"))
            met[s]["fin_q_op_yoy"] = f.get("q_operating_income_yoy")
            met[s]["fin_ttm_op_growth"] = f.get("ttm_operating_income_growth")
            met[s]["fin_period"] = f.get("period")
            used_fin = True
    datasets = sorted({DS_PRICES, *([DS_INDEX] if used_index else []), *([DS_FLOWS] if used_flows else []),
                       *([DS_FINANCIALS] if used_fin else []), *leader_ds})
    return {"data": data, "metrics": met, "excluded": excluded, "datasets": datasets,
            "used": {"index": used_index, "flows": used_flows, "financials": used_fin, "leaders": run is not None}}


def score_all(met: dict[int, dict[str, Any]], weights: dict[str, float]) -> dict[int, tuple[float | None, float]]:
    pct = {}
    for k in weights:
        if k == "news":
            continue
        vals = {s: (-m[k] if k in LOWER_BETTER else m[k]) for s, m in met.items() if m.get(k) is not None}
        pct[k] = leaders.percentiles(vals)
    total = sum(weights.values())
    out = {}
    for s in met:
        avail = {k: w for k, w in weights.items() if k in pct and s in pct[k] and w > 0}
        ws = sum(avail.values())
        score = sum(pct[k][s] * w for k, w in avail.items()) / ws if ws else None
        out[s] = (_r(score, 1) if score is not None else None, _r(ws / total * 100 if total else 0, 1) or 0.0)
    return out


def run_scan(session: Session, d: date, *, trigger_ai: bool = True) -> dict[str, Any]:
    ver = active_version(session)
    p = validate_params(ver.params)
    u = compute_universe(session, d, p)
    met = u["metrics"]
    scores = score_all(met, p["weights"])
    prev_d = session.scalar(select(func.max(HiddenScan.trade_date)).where(HiddenScan.trade_date < d))
    prev = {}
    if prev_d:
        prev = dict(session.execute(select(HiddenStockScore.stock_id, HiddenStockScore.types)
                                    .where(HiddenStockScore.trade_date == prev_d)).all())
    session.execute(delete(HiddenStockScore).where(HiddenStockScore.trade_date == d))
    session.execute(delete(HiddenScan).where(HiddenScan.trade_date == d))
    counts: dict[str, int] = defaultdict(int)
    new_counts: dict[str, int] = defaultdict(int)
    for sid, m in met.items():
        types, reasons = [], {}
        for t, cond in p["types"].items():
            r = check(m, cond)
            if r is not None:
                types.append(t)
                reasons[t] = [reason_text(x) for x in r]
                counts[t] += 1
        # 신규 발견: 직전 탐색에서 그 유형이 아니었던 경우(직전 탐색이 없으면 판단하지 않음)
        new = [t for t in types if prev_d is not None and t not in (prev.get(sid) or [])]
        for t in new:
            new_counts[t] += 1
        sc, cov = scores[sid]
        session.add(HiddenStockScore(trade_date=d, stock_id=sid, score=sc, coverage_pct=cov, metrics=m, types=types,
                                     new_types=new, reasons=reasons))
    session.add(HiddenScan(trade_date=d, algorithm_version_id=ver.id, params=p, universe=len(met),
                           excluded=u["excluded"], counts=dict(counts), datasets=u["datasets"],
                           meta={"new": dict(new_counts), "prev_date": prev_d.isoformat() if prev_d else None,
                                 "used": u["used"]}))
    session.commit()
    out: dict[str, Any] = {"trade_date": d.isoformat(), "version": ver.version, "universe": len(met),
                           "counts": dict(counts), "new": dict(new_counts), "excluded": u["excluded"]}
    if trigger_ai and p.get("ai_on_new") and sum(new_counts.values()) > 0:
        out["ai"] = _trigger_ai(session, d)
    log.info("hidden scan %s: %s", d, out)
    return out


def _trigger_ai(session: Session, d: date) -> dict[str, Any]:
    from app.ai import jobs as ai_jobs
    from app.ai.licenses import LicenseBlockedError

    try:
        job = ai_jobs.create_ai_job(session, "hidden-growth", d, created_by="hidden-scan")
    except LicenseBlockedError as e:
        return {"created": False, "reason": str(e)}
    except (LookupError, ValueError) as e:
        return {"created": False, "reason": str(e)}
    return {"created": True, "ai_job_id": job.id}


# ── 조회 ───────────────────────────────────────────────────────
def latest_scan_date(session: Session, on_or_before: date | None = None) -> date | None:
    q = select(func.max(HiddenScan.trade_date))
    if on_or_before:
        q = q.where(HiddenScan.trade_date <= on_or_before)
    return session.scalar(q)


def _item(row: HiddenStockScore, st: Stock, *, hide: set[str]) -> dict[str, Any]:
    m = {k: v for k, v in row.metrics.items() if k not in hide}
    return {"code": st.short_code, "name": st.name, "market": st.market, "score": row.score,
            "coverage_pct": row.coverage_pct, "types": row.types, "new_types": row.new_types,
            "reasons": row.reasons, "metrics": m}


def results(session: Session, d: date, *, type_: str | None = None, conditions: dict[str, Any] | None = None,
            sort: str = "score", limit: int = 50, hide_metrics: set[str] | None = None,
            hide_types: set[str] | None = None) -> dict[str, Any]:
    """유형별 결과 또는 사용자 조건 검색(저장된 지표 대상). hide_*: 권한 없는 지표·유형 숨김."""
    hide = hide_metrics or set()
    htypes = hide_types or set()
    cond = validate_conditions(conditions or {})
    if any(k in hide for k in cond):
        raise PermissionError("공개 권한이 확인되지 않은 지표는 조건으로 쓸 수 없습니다")
    if type_ is not None and (type_ not in TYPE_LABELS or type_ in htypes):
        raise ValueError("유형이 없거나 공개되지 않았습니다")
    if sort not in METRICS and sort != "score":
        raise ValueError("정렬 기준이 올바르지 않습니다")
    if sort in hide:
        raise PermissionError("공개 권한이 확인되지 않은 지표입니다")
    rows = session.execute(select(HiddenStockScore, Stock).join(Stock, Stock.id == HiddenStockScore.stock_id)
                           .where(HiddenStockScore.trade_date == d))
    items = []
    for row, st in rows:
        if type_ and type_ not in row.types:
            continue
        if cond:
            r = check(row.metrics, cond)
            if r is None:
                continue
        it = _item(row, st, hide=hide)
        it["types"] = [t for t in it["types"] if t not in htypes]
        it["new_types"] = [t for t in it["new_types"] if t not in htypes]
        it["reasons"] = {t: v for t, v in it["reasons"].items() if t not in htypes}
        if cond:
            it["matched"] = [reason_text(x) for x in check(row.metrics, cond) or []]
        items.append(it)
    key = (lambda x: x["score"] if x["score"] is not None else -1) if sort == "score" else \
        (lambda x: x["metrics"].get(sort) if isinstance(x["metrics"].get(sort), int | float) else -math.inf)
    reverse = sort not in LOWER_BETTER and sort not in ("surge_60", "plunge_60", "leader_rank_20")
    items.sort(key=key, reverse=reverse)
    scan = session.get(HiddenScan, d)
    return {"trade_date": d.isoformat(), "type": type_, "total": len(items), "items": items[:limit],
            "universe": scan.universe if scan else None,
            "counts": {k: v for k, v in (scan.counts if scan else {}).items() if k not in htypes},
            "new": {k: v for k, v in ((scan.meta or {}).get("new", {}) if scan else {}).items() if k not in htypes}}


def stock_history(session: Session, stock_id: int, *, limit: int = 60) -> list[dict[str, Any]]:
    rows = session.execute(select(HiddenStockScore.trade_date, HiddenStockScore.types, HiddenStockScore.score)
                           .where(HiddenStockScore.stock_id == stock_id)
                           .order_by(HiddenStockScore.trade_date.desc()).limit(limit))
    return [{"trade_date": d.isoformat(), "types": t, "score": s} for d, t, s in rows]


def labels() -> dict[str, Any]:
    return {"types": TYPE_LABELS, "metrics": METRICS, "unavailable_types": UNAVAILABLE_TYPES,
            "weights": {k: METRICS[k]["label"] if k in METRICS else "뉴스·시장 관심도(미수집)" for k in SCORE_WEIGHTS},
            "flow_metrics": sorted(FLOW_METRICS), "fin_metrics": sorted(FIN_METRICS)}
