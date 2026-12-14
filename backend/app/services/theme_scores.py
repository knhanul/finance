"""v0.4 ④ 테마 관심도(테마 온도)와 생애주기.

테마 관심도(기준일 d, 기간 N=5거래일)
- 구성 종목: 운영 중(active) 연결. 상위 테마는 하위 테마 구성 종목까지 합친다.
- 지표(테마 간 횡단면 백분위, 0~100):
  rel_return  구성 종목 기간 수익률 평균 − 시장 벤치마크(지수, 없으면 시장 종목 수익률 중앙값)
  tv_growth   구성 종목 기간 거래대금 합 / 직전 20거래일 평균 거래대금 × N
  up_ratio    기간 수익률이 플러스인 구성 종목 비율
  flows       외국인+기관 순매수 금액 합 / 시가총액 합(구성 종목 절반 이상 수급 보유 시)
  news, web   뉴스·웹 관심도 — 아직 수집 경로가 없어 '미확보'로 빼고 가중치를 재정규화한다.
- 확보율(coverage)이 min_coverage 미만이면 점수와 순위를 만들지 않는다.
- 점수는 시장 관심도 요약이며 투자 추천이 아니다.

생애주기(점수 이력 규칙, 위에서부터 먼저 맞는 상태)
  emerging     계산 5회 미만 + 발견·AI 출신이거나 생성 30일 이내
  faded        최근 20회 연속 20 미만
  resurging    지금 ≥60, 직전 10회 이상 40 미만, 그 이전 ≥70 이력
  concentrated 지금 ≥70, 상승 종목 비율 < 0.4 (일부 종목 쏠림)
  spreading    5회 전보다 +10, 상승 비율 ≥0.6 이고 0.15 이상 증가
  rising       5회 전보다 +10, 지금 ≥50
  sustained    최근 15회 중 10회 이상 ≥70
  slowing      5회 전보다 −10, 지금 ≥50
  declining    5회 전보다 −10, 지금 <50
  (그 외 None)
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import (
    AnalysisAlgorithmVersion,
    Stock,
    Theme,
    ThemeEvidence,
    ThemeLifecycleHistory,
    ThemeRelationship,
    ThemeScore,
    ThemeStock,
)
from app.services import leaders
from app.services.flows import DS_FLOWS
from app.services.market import DS_INDEX, DS_PRICES, MARKET_INDEX, _r, fmt_krw

log = logging.getLogger(__name__)

KIND = "theme"
COMPONENTS = ("rel_return", "tv_growth", "up_ratio", "news", "flows", "web")
COMPONENT_LABELS = {
    "rel_return": "시장 대비 수익률",
    "tv_growth": "거래대금 증가",
    "up_ratio": "상승 종목 비율",
    "news": "뉴스 관심도",
    "flows": "외국인·기관 수급",
    "web": "웹 관심도",
}
UNAVAILABLE = {"news": "뉴스 수집 경로 미구현", "web": "웹 관심도 수집 경로 미구현"}
DEFAULT_PARAMS: dict[str, Any] = {
    "weights": {"rel_return": 25, "tv_growth": 25, "up_ratio": 15, "news": 15, "flows": 10, "web": 10},
    "period": 5,
    "tv_base_days": 20,
    "min_members": 3,
    "min_coverage": 60,
    "lifecycle": {"emerging_runs": 5, "emerging_days": 30, "compare_runs": 5, "move": 10, "hot": 70, "mid": 50,
                  "faded_runs": 20, "faded_below": 20, "resurge_now": 60, "resurge_low_runs": 10,
                  "resurge_low": 40, "resurge_prior": 70, "concentrated_up": 0.4, "spread_up": 0.6,
                  "spread_gain": 0.15, "sustain_window": 15, "sustain_runs": 10},
}
LIFECYCLE_LABELS = {
    "emerging": "신규 등장",
    "rising": "관심 증가",
    "spreading": "확산",
    "sustained": "강세 유지",
    "concentrated": "일부 종목 집중",
    "slowing": "둔화",
    "declining": "관심 감소",
    "faded": "소멸",
    "resurging": "재부상",
}
MAX_MEMBER_METRICS = 50


# ── 알고리즘 버전 ──────────────────────────────────────────────
def validate_params(p: dict[str, Any]) -> dict[str, Any]:
    out = {**DEFAULT_PARAMS, **{k: v for k, v in p.items() if k in DEFAULT_PARAMS}}
    w = out["weights"]
    if set(w) != set(COMPONENTS):
        raise ValueError(f"weights 는 {', '.join(COMPONENTS)} 항목을 모두 가져야 합니다")
    for k, v in w.items():
        if not isinstance(v, int | float) or v < 0 or v > 100:
            raise ValueError(f"가중치 {k} 는 0~100 사이 숫자여야 합니다")
    if sum(v for k, v in w.items() if k not in UNAVAILABLE) <= 0:
        raise ValueError("확보 가능한 지표의 가중치 합이 0 입니다")
    for k, lo, hi in (("period", 1, 60), ("tv_base_days", 5, 120), ("min_members", 2, 50)):
        if not lo <= int(out[k]) <= hi:
            raise ValueError(f"{k} 는 {lo}~{hi}")
        out[k] = int(out[k])
    if not 0 <= float(out["min_coverage"]) <= 100:
        raise ValueError("min_coverage 는 0~100")
    out["lifecycle"] = {**DEFAULT_PARAMS["lifecycle"], **(out.get("lifecycle") or {})}
    return out


def active_version(session: Session) -> AnalysisAlgorithmVersion:
    q = select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND,
                                               AnalysisAlgorithmVersion.active.is_(True))
    v = session.scalar(q)
    if v is None:
        if not session.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)):
            session.add(AnalysisAlgorithmVersion(kind=KIND, version="ts-1", params=DEFAULT_PARAMS, active=True,
                                                 note="요구사항 테마 관심도 초기 가중치", created_by="seed"))
            session.commit()
        v = session.scalar(q)
    if v is None:
        raise LookupError("활성 테마 점수 알고리즘 버전이 없습니다")
    return v


def create_version(session: Session, params: dict[str, Any], *, note: str | None, by: str,
                   activate: bool) -> AnalysisAlgorithmVersion:
    active_version(session)
    clean = validate_params(params)
    n = session.scalar(select(func.count()).select_from(AnalysisAlgorithmVersion)
                       .where(AnalysisAlgorithmVersion.kind == KIND)) or 0
    v = AnalysisAlgorithmVersion(kind=KIND, version=f"ts-{n + 1}", params=clean, active=False, note=note,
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
    rows = session.scalars(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == KIND)
                           .order_by(AnalysisAlgorithmVersion.id.desc()))
    return [{"id": v.id, "version": v.version, "params": v.params, "active": v.active, "note": v.note,
             "created_by": v.created_by, "created_at": v.created_at.isoformat() if v.created_at else None}
            for v in rows]


# ── 구성 종목 ──────────────────────────────────────────────────
def theme_members(session: Session) -> tuple[dict[int, Theme], dict[int, set[int]]]:
    """운영 중 테마 → 구성 종목(하위 테마 포함)."""
    themes = {t.id: t for t in session.scalars(select(Theme).where(Theme.status == "active"))}
    own: dict[int, set[int]] = defaultdict(set)
    for tid, sid in session.execute(select(ThemeStock.theme_id, ThemeStock.stock_id)
                                    .where(ThemeStock.status == "active")):
        own[tid].add(sid)
    children: dict[int, list[int]] = defaultdict(list)
    for t in themes.values():
        if t.parent_id in themes:
            children[t.parent_id].append(t.id)

    def collect(tid: int, seen: set[int]) -> set[int]:
        if tid in seen:
            return set()
        seen.add(tid)
        out = set(own.get(tid, set()))
        for c in children.get(tid, []):
            out |= collect(c, seen)
        return out

    return themes, {tid: collect(tid, set()) for tid in themes}


# ── 계산 ───────────────────────────────────────────────────────
def _benchmarks(data: leaders._Data, rets: dict[int, float], lo: int) -> tuple[dict[str, float], bool]:
    out, used_index = {}, False
    for market in MARKET_INDEX:
        ic = data.index_close.get(market, {})
        start_d = data.dates[lo - 1] if lo >= 1 else None
        if start_d and start_d in ic and data.d in ic and ic[start_d]:
            out[market] = ic[data.d] / ic[start_d] - 1
            used_index = True
        else:
            rs = [v for s, v in rets.items() if data.info[s]["market"] == market]
            out[market] = statistics.median(rs) if rs else 0.0
    return out, used_index


def theme_metrics(data: leaders._Data, members: dict[int, set[int]], p: dict[str, Any]) -> dict[int, dict[str, Any]]:
    """테마별 원지표. 시세가 없거나 기간 데이터가 모자란 종목은 빠진다."""
    n, base = p["period"], p["tv_base_days"]
    nd = len(data.dates)
    if nd < n + 1:
        return {}
    lo = nd - n
    need = max(1, math.ceil(n * 0.8))
    today = set(data.today)
    rets: dict[int, float] = {}
    for sid in today:
        rates = [r for r in data.rate[sid][lo:] if r is not None]
        if len(rates) >= need:
            rets[sid] = math.prod(1 + r / 100 for r in rates) - 1
    bench, used_index = _benchmarks(data, rets, lo)
    flow_dates = set(data.dates[lo:])
    out: dict[int, dict[str, Any]] = {}
    for tid, sids in members.items():
        ms = [s for s in sids if s in rets]
        if len(ms) < p["min_members"]:
            continue
        rel = {s: rets[s] - bench[data.info[s]["market"]] for s in ms}
        tv_now = sum(sum(t for t in data.tv[s][lo:] if t is not None) for s in ms)
        prev = [[t for t in data.tv[s][max(0, lo - base):lo] if t is not None] for s in ms]
        tv_prev = sum(statistics.fmean(x) for x in prev if x) * n
        tv_ratio = tv_now / tv_prev if tv_prev > 0 and sum(1 for x in prev if len(x) >= base // 2) >= len(ms) / 2 \
            else None
        with_flow = [s for s in ms if sum(1 for k in data.flows.get(s, {}) if k in flow_dates) >= need]
        flow = None
        if len(with_flow) * 2 >= len(ms):
            cap = sum(data.cap.get(s, 0) for s in with_flow)
            if cap:
                flow = sum(v for s in with_flow for k, v in data.flows[s].items() if k in flow_dates) / cap
        stocks = sorted(({"stock_id": s, "code": data.info[s]["code"], "name": data.info[s]["name"],
                          "return_pct": _r(rets[s] * 100), "rel_pct": _r(rel[s] * 100),
                          "trading_value": int(sum(t for t in data.tv[s][lo:] if t is not None))} for s in ms),
                        key=lambda x: x["rel_pct"] or 0, reverse=True)
        out[tid] = {
            "rel_return": statistics.fmean(rel.values()), "tv_ratio": tv_ratio,
            "up_ratio": sum(1 for s in ms if rets[s] > 0) / len(ms), "flow": flow,
            "members_total": len(sids), "members_priced": len(ms), "members_with_flows": len(with_flow),
            "trading_value": tv_now, "stocks": stocks[:MAX_MEMBER_METRICS], "used_index": used_index,
        }
    return out


def score_themes(raw: dict[int, dict[str, Any]], p: dict[str, Any]) -> dict[int, dict[str, Any]]:
    pct = {
        "rel_return": leaders.percentiles({t: v["rel_return"] for t, v in raw.items()}),
        "tv_growth": leaders.percentiles({t: v["tv_ratio"] for t, v in raw.items() if v["tv_ratio"] is not None}),
        "up_ratio": leaders.percentiles({t: v["up_ratio"] for t, v in raw.items()}),
        "flows": leaders.percentiles({t: v["flow"] for t, v in raw.items() if v["flow"] is not None}),
    }
    weights = p["weights"]
    total = sum(weights.values())
    out = {}
    for tid in raw:
        comps = {k: _r(pct[k][tid], 1) for k in pct if tid in pct[k]}
        avail = {k: weights[k] for k in comps if weights[k] > 0}
        wsum = sum(avail.values())
        coverage = wsum / total * 100 if total else 0.0
        score = sum(comps[k] * w for k, w in avail.items()) / wsum if wsum else None
        if coverage < p["min_coverage"]:
            score = None
        applied = {k: _r(w / wsum * 100, 1) for k, w in avail.items()} if wsum else {}
        missing = {k: UNAVAILABLE.get(k, "데이터 부족") for k in COMPONENTS if k not in comps}
        out[tid] = {"score": _r(score, 1) if score is not None else None, "coverage": _r(coverage, 1),
                    "components": comps, "applied_weights": applied, "missing": missing}
    ranked = sorted((t for t in out if out[t]["score"] is not None), key=lambda t: -out[t]["score"])
    for i, t in enumerate(ranked, 1):
        out[t]["rank"] = i
    return out


def lifecycle_state(hist: list[tuple[float | None, float | None]], cur: float | None, cur_up: float | None,
                    *, new_theme: bool, lp: dict[str, Any]) -> str | None:
    """hist: 과거 (점수, 상승비율) 오래된 순. cur: 오늘 점수."""
    if cur is None:
        return None
    scores = [s for s, _ in hist if s is not None]
    if len(scores) < lp["emerging_runs"] and new_theme:
        return "emerging"
    window = scores[-(lp["faded_runs"] - 1):] + [cur]
    if len(window) >= lp["faded_runs"] and all(s < lp["faded_below"] for s in window):
        return "faded"
    if cur >= lp["resurge_now"]:
        low = 0
        for s in reversed(scores):
            if s < lp["resurge_low"]:
                low += 1
            else:
                break
        before = scores[:len(scores) - low]
        if low >= lp["resurge_low_runs"] and any(s >= lp["resurge_prior"] for s in before):
            return "resurging"
    if cur >= lp["hot"] and cur_up is not None and cur_up < lp["concentrated_up"]:
        return "concentrated"
    k = lp["compare_runs"]
    if len(hist) >= k and hist[-k][0] is not None:
        past, past_up = hist[-k]
        delta = cur - past
        if delta >= lp["move"]:
            if cur_up is not None and past_up is not None and cur_up >= lp["spread_up"] \
                    and cur_up - past_up >= lp["spread_gain"]:
                return "spreading"
            if cur >= lp["mid"]:
                return "rising"
    win = scores[-(lp["sustain_window"] - 1):] + [cur]
    if sum(1 for s in win if s >= lp["hot"]) >= lp["sustain_runs"]:
        return "sustained"
    if len(hist) >= k and hist[-k][0] is not None and cur - hist[-k][0] <= -lp["move"]:
        return "slowing" if cur >= lp["mid"] else "declining"
    return None


def _history(session: Session, d: date, limit: int) -> dict[int, list[tuple[float | None, float | None, str | None]]]:
    rows = session.execute(
        select(ThemeScore.theme_id, ThemeScore.trade_date, ThemeScore.score, ThemeScore.metrics,
               ThemeScore.lifecycle_state)
        .where(ThemeScore.trade_date < d, ThemeScore.trade_date >= d - timedelta(days=limit * 2))
        .order_by(ThemeScore.trade_date))
    out: dict[int, list[tuple[float | None, float | None, str | None]]] = defaultdict(list)
    for tid, _td, score, metrics, state in rows:
        out[tid].append((score, (metrics or {}).get("up_ratio"), state))
    return {t: v[-limit:] for t, v in out.items()}


def compute_theme_scores(session: Session, d: date) -> dict[str, Any]:
    ver = active_version(session)
    p = validate_params(ver.params)
    themes, members = theme_members(session)
    data = leaders._Data(session, d, math.ceil((p["period"] + p["tv_base_days"]) / 2) + 1)
    if not data.today:
        raise LookupError(f"{d} 공공데이터 시세가 없습니다")
    raw = theme_metrics(data, members, p)
    scored = score_themes(raw, p)
    lp = p["lifecycle"]
    hist = _history(session, d, max(lp["faded_runs"], lp["sustain_window"],
                                    lp["resurge_low_runs"] + 30))
    latest = session.scalar(select(func.max(ThemeScore.trade_date)))
    is_latest = latest is None or d >= latest
    session.execute(delete(ThemeScore).where(ThemeScore.trade_date == d))
    session.execute(delete(ThemeLifecycleHistory).where(ThemeLifecycleHistory.trade_date == d))
    changes = []
    for tid, r in raw.items():
        s = scored[tid]
        t = themes[tid]
        h = hist.get(tid, [])
        created = t.created_at.date() if t.created_at else d
        new_theme = t.origin in ("discovery", "ai") or (d - created).days <= lp["emerging_days"]
        state = lifecycle_state([(x[0], x[1]) for x in h], s["score"], r["up_ratio"], new_theme=new_theme, lp=lp)
        prev_state = h[-1][2] if h else None
        datasets = [DS_PRICES] + ([DS_INDEX] if r["used_index"] else []) + \
            ([DS_FLOWS] if "flows" in s["components"] else [])
        metrics = {
            "return_pct": _r(statistics.fmean(x["return_pct"] or 0 for x in r["stocks"]), 2),
            "rel_return_pct": _r(r["rel_return"] * 100), "tv_ratio": _r(r["tv_ratio"]),
            "up_ratio": _r(r["up_ratio"], 3), "flow_to_cap_bp": _r(r["flow"] * 10000) if r["flow"] is not None
            else None, "trading_value": int(r["trading_value"]), "trading_value_text": fmt_krw(r["trading_value"]),
            "members_total": r["members_total"], "members_priced": r["members_priced"],
            "members_with_flows": r["members_with_flows"], "missing": s["missing"], "stocks": r["stocks"],
            "benchmark": "index" if r["used_index"] else "median",
        }
        session.add(ThemeScore(theme_id=tid, trade_date=d, period=p["period"], algorithm_version_id=ver.id,
                               score=s["score"], coverage_pct=s["coverage"], rank=s.get("rank"),
                               components=s["components"], applied_weights=s["applied_weights"], metrics=metrics,
                               member_count=r["members_priced"], lifecycle_state=state, datasets=datasets))
        if state != prev_state:
            session.add(ThemeLifecycleHistory(theme_id=tid, trade_date=d, from_state=prev_state, to_state=state,
                                              score=s["score"], detail={"up_ratio": metrics["up_ratio"],
                                                                        "rank": s.get("rank")}))
            changes.append({"theme_id": tid, "from": prev_state, "to": state})
        if is_latest:
            t.lifecycle_state = state
    session.commit()
    log.info("theme scores %s: %d themes, %d lifecycle changes", d, len(raw), len(changes))
    return {"trade_date": d.isoformat(), "version": ver.version, "themes": len(raw),
            "scored": sum(1 for s in scored.values() if s["score"] is not None),
            "skipped_small": sum(1 for t in themes if t not in raw and members.get(t)),
            "no_members": sum(1 for t in themes if not members.get(t)), "lifecycle_changes": len(changes)}


# ── 조회 ───────────────────────────────────────────────────────
def latest_score_date(session: Session, on_or_before: date | None = None) -> date | None:
    q = select(func.max(ThemeScore.trade_date))
    if on_or_before:
        q = q.where(ThemeScore.trade_date <= on_or_before)
    return session.scalar(q)


def _brief(t: Theme, s: ThemeScore | None, delta: float | None = None) -> dict[str, Any]:
    return {"id": t.id, "slug": t.slug, "name": t.name, "level": t.level, "status": t.status,
            "lifecycle": s.lifecycle_state if s else t.lifecycle_state,
            "lifecycle_label": LIFECYCLE_LABELS.get(s.lifecycle_state if s else t.lifecycle_state or ""),
            "score": s.score if s else None, "rank": s.rank if s else None,
            "coverage": s.coverage_pct if s else None, "delta": _r(delta, 1) if delta is not None else None,
            "return_pct": (s.metrics or {}).get("rel_return_pct") if s else None,
            "up_ratio": (s.metrics or {}).get("up_ratio") if s else None,
            "member_count": s.member_count if s else None}


def themes_overview(session: Session, d: date | None = None, *, top: int = 10) -> dict[str, Any] | None:
    d = latest_score_date(session, d)
    if d is None:
        return None
    rows = list(session.scalars(select(ThemeScore).where(ThemeScore.trade_date == d)))
    themes = {t.id: t for t in session.scalars(select(Theme))}
    prev_dates = list(session.scalars(select(ThemeScore.trade_date).where(ThemeScore.trade_date < d)
                                      .group_by(ThemeScore.trade_date).order_by(ThemeScore.trade_date.desc())
                                      .limit(5)))
    past = {}
    if len(prev_dates) == 5:
        past = dict(session.execute(select(ThemeScore.theme_id, ThemeScore.score)
                                    .where(ThemeScore.trade_date == prev_dates[-1])).all())
    deltas = {r.theme_id: r.score - past[r.theme_id] for r in rows
              if r.score is not None and past.get(r.theme_id) is not None}
    scored = sorted((r for r in rows if r.score is not None), key=lambda r: -r.score)
    hot = [_brief(themes[r.theme_id], r, deltas.get(r.theme_id)) for r in scored[:top]]
    by_id = {r.theme_id: r for r in rows}
    rising = [_brief(themes[t], by_id[t], dl) for t, dl in sorted(deltas.items(), key=lambda x: -x[1]) if dl >= 10]
    declining = [_brief(themes[t], by_id[t], dl) for t, dl in sorted(deltas.items(), key=lambda x: x[1]) if dl <= -10]
    cutoff = now_utc() - timedelta(days=30)
    new = [_brief(t, by_id.get(t.id)) for t in sorted(themes.values(), key=lambda t: t.created_at, reverse=True)
           if t.status == "active" and (t.origin in ("discovery", "ai") or (by_id.get(t.id) and
                                                                           by_id[t.id].lifecycle_state == "emerging"))
           and (t.created_at is None or t.created_at >= cutoff or
                (by_id.get(t.id) and by_id[t.id].lifecycle_state == "emerging"))][:top]
    historical = [_brief(t, None) for t in themes.values() if t.status == "historical"][:top]
    changes = []
    for h in session.scalars(select(ThemeLifecycleHistory).where(ThemeLifecycleHistory.trade_date == d,
                                                                 ThemeLifecycleHistory.to_state.is_not(None))):
        t = themes.get(h.theme_id)
        if t:
            changes.append({"slug": t.slug, "name": t.name, "from": h.from_state, "to": h.to_state,
                            "from_label": LIFECYCLE_LABELS.get(h.from_state or ""),
                            "to_label": LIFECYCLE_LABELS.get(h.to_state or ""), "score": h.score})
    datasets = sorted({ds for r in rows for ds in (r.datasets or [])})
    return {"trade_date": d.isoformat(), "hot": hot, "rising": rising[:top], "declining": declining[:top],
            "new": new, "historical": historical, "lifecycle_changes": changes,
            "graph": relation_graph(session, [r.theme_id for r in scored[:20]], themes, by_id),
            "datasets": datasets, "total_scored": len(scored)}


def relation_graph(session: Session, ids: list[int], themes: dict[int, Theme],
                   scores: dict[int, ThemeScore]) -> dict[str, Any]:
    """연관 테마 관계: 관리자가 지정한 유사·연관 관계 + 구성 종목 공유(2종목 이상)."""
    idset = set(ids)
    nodes = [{"id": t, "slug": themes[t].slug, "name": themes[t].name,
              "score": scores[t].score if t in scores else None} for t in ids]
    edges: dict[tuple[int, int], dict[str, Any]] = {}
    for a, b, rtype in session.execute(select(ThemeRelationship.theme_a_id, ThemeRelationship.theme_b_id,
                                              ThemeRelationship.relation_type)):
        if a in idset and b in idset:
            edges[(min(a, b), max(a, b))] = {"a": min(a, b), "b": max(a, b), "type": rtype, "shared": 0}
    mem: dict[int, set[int]] = defaultdict(set)
    for tid, sid in session.execute(select(ThemeStock.theme_id, ThemeStock.stock_id)
                                    .where(ThemeStock.status == "active", ThemeStock.theme_id.in_(idset))):
        mem[tid].add(sid)
    parents = {t: themes[t].parent_id for t in ids}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if parents.get(a) == b or parents.get(b) == a:
                continue  # 상·하위 관계는 공유가 당연하므로 제외
            shared = len(mem[a] & mem[b])
            if shared >= 2:
                k = (min(a, b), max(a, b))
                e = edges.setdefault(k, {"a": k[0], "b": k[1], "type": "shared", "shared": 0})
                e["shared"] = shared
    return {"nodes": nodes, "edges": list(edges.values())}


def theme_public_detail(session: Session, slug: str, *, days: int = 120) -> dict[str, Any] | None:
    t = session.scalar(select(Theme).where(Theme.slug == slug))
    if t is None or t.status not in ("active", "historical"):
        return None
    last = session.scalar(select(ThemeScore).where(ThemeScore.theme_id == t.id)
                          .order_by(ThemeScore.trade_date.desc()).limit(1))
    hist = list(session.execute(select(ThemeScore.trade_date, ThemeScore.score, ThemeScore.rank)
                                .where(ThemeScore.theme_id == t.id,
                                       ThemeScore.trade_date >= (last.trade_date if last else date.today())
                                       - timedelta(days=days))
                                .order_by(ThemeScore.trade_date)))
    links = session.execute(select(ThemeStock, Stock).join(Stock, Stock.id == ThemeStock.stock_id)
                            .where(ThemeStock.theme_id == t.id, ThemeStock.status == "active"))
    stat = {x["stock_id"]: x for x in ((last.metrics or {}).get("stocks", []) if last else [])}
    ev: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for e in session.scalars(select(ThemeEvidence).where(ThemeEvidence.theme_id == t.id)
                             .order_by(ThemeEvidence.created_at.desc())):
        if e.stock_id is not None and len(ev[e.stock_id]) < 3:
            ev[e.stock_id].append({"source_type": e.source_type, "excerpt": e.excerpt, "url": e.url,
                                   "source_date": e.source_date.isoformat() if e.source_date else None,
                                   "section": (e.source_ref or {}).get("section_key")})
    members = []
    for ln, st in links:
        m = stat.get(st.id, {})
        members.append({"code": st.short_code, "name": st.name, "market": st.market,
                        "relation_type": ln.relation_type, "relevance_score": ln.relevance_score,
                        "origin": ln.origin, "rationale": ln.rationale,
                        "return_pct": m.get("return_pct"), "rel_pct": m.get("rel_pct"),
                        "trading_value": m.get("trading_value"), "evidence": ev.get(st.id, [])})
    members.sort(key=lambda x: (-(x["relevance_score"] or 0), x["name"]))
    themes = {x.id: x for x in session.scalars(select(Theme))}
    related = []
    for a, b, rtype in session.execute(select(ThemeRelationship.theme_a_id, ThemeRelationship.theme_b_id,
                                              ThemeRelationship.relation_type)
                                       .where((ThemeRelationship.theme_a_id == t.id) |
                                              (ThemeRelationship.theme_b_id == t.id))):
        o = themes.get(b if a == t.id else a)
        if o and o.status in ("active", "historical"):
            related.append({"slug": o.slug, "name": o.name, "type": rtype})
    lc = [{"trade_date": h.trade_date.isoformat(), "from": h.from_state, "to": h.to_state,
           "to_label": LIFECYCLE_LABELS.get(h.to_state or ""), "score": h.score}
          for h in session.scalars(select(ThemeLifecycleHistory).where(ThemeLifecycleHistory.theme_id == t.id,
                                                                       ThemeLifecycleHistory.to_state.is_not(None))
                                   .order_by(ThemeLifecycleHistory.trade_date.desc()).limit(20))]
    parent = themes.get(t.parent_id) if t.parent_id else None
    return {
        "theme": {"id": t.id, "slug": t.slug, "name": t.name, "level": t.level, "status": t.status,
                  "description": t.description, "keywords": t.keywords,
                  "parent": {"slug": parent.slug, "name": parent.name} if parent else None,
                  "children": [{"slug": c.slug, "name": c.name} for c in themes.values()
                               if c.parent_id == t.id and c.status == "active"]},
        "score": None if last is None else {
            "trade_date": last.trade_date.isoformat(), "score": last.score, "rank": last.rank,
            "coverage": last.coverage_pct, "components": last.components, "applied_weights": last.applied_weights,
            "lifecycle": last.lifecycle_state, "lifecycle_label": LIFECYCLE_LABELS.get(last.lifecycle_state or ""),
            "metrics": {k: v for k, v in (last.metrics or {}).items() if k != "stocks"},
            "datasets": last.datasets},
        "history": [{"trade_date": d.isoformat(), "score": s, "rank": r} for d, s, r in hist],
        "members": members, "related": related, "lifecycle_history": lc,
    }


def labels() -> dict[str, Any]:
    return {"components": COMPONENT_LABELS, "lifecycle": LIFECYCLE_LABELS, "unavailable": UNAVAILABLE}
