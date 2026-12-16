"""홈 「시장 기상도」·「현재 시장 주도주」의 장중 현재가 버전.

공공데이터 확정 시세는 다음 영업일 오후에 들어오므로, 확정 분석만 보여 주면 홈이 하루 이상 늦다.
여기서는 intraday 워커가 1분마다 저장하는 토스 1분봉 스냅샷(IntradaySnapshot)으로 같은 지표를 다시 계산한다.

- 장중(09:00~15:30): "HH:MM 기준 장중"(스냅샷이 10분 넘게 갱신되지 않으면 " · 갱신 지연"을 붙여 그대로 보여 줌)
- 장 마감 뒤: 15:41 이후 계산된 스냅샷(정규장 종가 확정)이면 "장 마감 잠정", 그 전이면 "장 마감 집계 중"
- 다음 날 장 시작 전(NXT 프리마켓 포함): 직전 거래일 마지막 스냅샷(id=2)으로 "장 마감 잠정"을 계속 보여 준다.
- 그 날의 확정 분석이 들어오면(MarketSummary·LeaderScore·ThemeScore 날짜가 스냅샷 날짜 이상) 확정으로 바꾼다.
  즉 당일 잠정 → 다음 영업일 확정으로 한 방향으로만 바뀌고, 전날 확정으로 되돌아가지 않는다.

정기 작업을 새로 만들지 않는다. 화면이 요청할 때 계산하고 프로세스 안에 잠시 보관한다(DB에 쓰지 않음).
지수: 한국투자증권 당일 지수(kis.index_daily)가 스냅샷과 15분 안에 수집된 것일 때만 보여 주고,
그 밖에는 시가총액 가중 등락률(추정)을 대신 쓴다. 20일 평균 대비 거래대금 배율은 하루가 끝나야 의미가
있으므로 장중에는 계산하지 않고, "지금까지 20일 평균의 N%" 진행률만 따로 낸다.
"""

from __future__ import annotations

import copy
import threading
import time as _time
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.timeutil import KST
from app.db.models import (
    AnalysisAlgorithmVersion,
    LeaderScore,
    MarketCalendar,
    MarketIndexDaily,
    MarketSummary,
    Stock,
)
from app.services import intraday_story as live
from app.services import leaders as leader_svc
from app.services.intraday_snapshot import PREV_ID
from app.services.market import MARKET_INDEX, STATE_LABELS, _r, detect_states, fmt_krw

INDEX_FRESH = timedelta(minutes=15)  # 지수 수집 시각과 스냅샷 시각 차이가 이 안일 때만 지수를 보여 준다
LEADERS_MIN_INTERVAL = 300.0  # 주도주 장중 재계산 최소 간격(초)

LIVE_NOTES = [
    "토스 1분봉으로 계산한 잠정 수치입니다. 다음 영업일 확정 시세와 다를 수 있습니다.",
    "거래대금은 분봉 거래량 × 현재가로 추정한 값이며 NXT 거래가 포함됩니다.",
]
LEADER_NOTES = [
    "직전 {period}거래일 확정 시세에 오늘 현재가를 이어 붙여 확정 순위와 같은 방식으로 계산했습니다(저장하지 않음).",
    "외국인·기관 수급은 확정된 날까지만 반영하고, 시장 수익률은 시가총액 가중 등락률 추정치를 씁니다.",
]
GAP_NOTE = "전 거래일은 아직 확정 시세가 없어 분봉 종가로 등락률만 채웠습니다."


# ── 기준 판단 ──────────────────────────────────────────────────
def _confirmed_market_date(db: Session) -> date | None:
    return db.scalar(select(func.max(MarketSummary.trade_date)).where(MarketSummary.market != "ALL"))


STALE_SUFFIX = " · 갱신 지연"


def _basis_from(snap: tuple[dict[str, Any], datetime] | None, now: datetime) -> dict[str, Any] | None:
    if snap is None:
        return None
    payload, computed_at = snap
    if not payload.get("rows") or not payload.get("trade_date"):
        return None
    try:
        t = date.fromisoformat(payload["trade_date"])
    except ValueError:
        return None
    computed = computed_at.astimezone(KST)
    closed = computed.date() > t or (computed.date() == t and computed.time() >= live.CLOSE_READY)
    if t > now.date():
        return None
    if t == now.date() and now.time() < live.REGULAR_OPEN:
        return None  # NXT 프리마켓 가격은 오늘 시장으로 보이지 않게 한다(직전 거래일 스냅샷을 쓴다)
    if closed:
        state, label = "close", "장 마감 잠정"
    elif t == now.date() and now.time() < live.REGULAR_CLOSE:
        state = "intraday"
        label = live.basis_label(live.INTRADAY, payload.get("as_of")) or "장중"
        if now - computed > live.MAX_SNAPSHOT_AGE:
            label += STALE_SUFFIX
    else:
        # 정규장은 끝났지만 마감 가격 확정 전(15:30~15:41), 또는 그 날 집계가 중간에 끊긴 경우
        state = "close"
        fresh = t == now.date() and now - computed <= live.MAX_SNAPSHOT_AGE
        label = "장 마감 집계 중" if fresh else f"{computed:%H:%M} 마지막 집계"
    return {"trade_date": t, "state": state, "label": label, "as_of": payload.get("as_of"),
            "computed_at": computed_at, "payload": payload}


def live_basis(db: Session, now: datetime) -> dict[str, Any] | None:
    """홈에 쓸 당일(또는 직전 거래일) 잠정 수치의 스냅샷과 표시 정보. 쓸 스냅샷이 없으면 None.

    장 마감 뒤에도, 다음 날 장 시작 전에도 그 거래일의 마지막 스냅샷(마감 잠정)을 계속 쓴다.
    확정 데이터로 바꾸는 판단(확정일 ≥ 스냅샷 거래일)은 부르는 쪽에서 한다.
    """
    now = now.astimezone(KST)
    return _basis_from(live.load_snapshot(db, 1), now) or _basis_from(live.load_snapshot(db, PREV_ID), now)


# ── 시장 기상도 ────────────────────────────────────────────────
def _live_index(db: Session, market: str, d: date, snap_at: datetime) -> dict[str, Any] | None:
    row = db.get(MarketIndexDaily, (MARKET_INDEX[market], d, "kis"))
    if row is None or row.close is None or row.collected_at is None:
        return None
    if abs(row.collected_at - snap_at) > INDEX_FRESH:
        return None
    return {"index_code": MARKET_INDEX[market], "name": row.name, "close": _r(row.close),
            "change": _r(row.change), "change_rate": _r(row.change_rate), "intraday_range_pct": None,
            "collected_at": row.collected_at.astimezone(KST).isoformat(timespec="minutes")}


def live_market_metrics(db: Session, basis: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """스냅샷을 확정 시장 분석(MarketSummary.metrics)과 같은 모양의 시장별 지표로 바꾼다."""
    view = live.market_view(db, basis["payload"], include_index=False)
    t: date = basis["trade_date"]
    confirmed = _confirmed_market_date(db)
    out: dict[str, dict[str, Any]] = {}
    for market, mv in view["markets"].items():
        b, s, tv = mv["breadth"], mv["size"], mv["trading_value_est"]
        avg20 = None
        if confirmed:
            row = db.get(MarketSummary, (confirmed, market))
            avg20 = ((row.metrics or {}).get("trading_value") or {}).get("avg_20d") if row else None
        total = tv.get("total") or 0
        m: dict[str, Any] = {
            "trade_date": t.isoformat(), "market": market,
            "index": _live_index(db, market, t, basis["computed_at"]),
            "breadth": {
                "stocks": mv["coverage"]["with_change_rate"], "up": b["up"], "down": b["down"], "flat": b["flat"],
                "up_ratio_pct": b["up_ratio_pct"], "down_ratio_pct": b["down_ratio_pct"],
                "limit_up": b["near_limit_up"], "limit_down": b["near_limit_down"],
                "median_change_rate": b["median_change_rate"], "equal_weighted_change": b["equal_weighted_change"],
                "cap_weighted_change": b["cap_weighted_change_est"],
            },
            "trading_value": {
                "total": total, "total_display": tv["total_display"], "estimated": True,
                "prev_day_display": None, "vs_prev_day_pct": None,
                "avg_20d": avg20, "avg_20d_display": fmt_krw(avg20),
                # 장중 거래대금을 하루 평균과 바로 비교하면 늘 낮게 나온다 → 배율 대신 진행률
                "vs_avg_20d_ratio": None,
                "so_far_vs_avg_20d_pct": _r(total / avg20 * 100, 0) if avg20 and basis["state"] == "intraday"
                else None,
                "avg_days_used": 0,
            },
            "size": {"large_cap_change": s["large_cap_change_est"], "small_mid_avg_change": s["small_mid_avg_change"],
                     "spread_pp": s["spread_pp"], "definition": s["definition"]},
        }
        if basis["state"] == "close" and avg20:
            # 마감 뒤에는 하루치가 다 모였으므로 배율을 낸다(NXT 포함 추정치라 확정보다 다소 높을 수 있음)
            m["trading_value"]["vs_avg_20d_ratio"] = _r(total / avg20)
        m["coverage"] = mv["coverage"]
        out[market] = m
    return out


def market_public(m: dict[str, Any], *, index_hidden: bool, basis: dict[str, Any]) -> dict[str, Any]:
    if index_hidden and m.get("index"):
        m = {**m, "index": None}
    return {"blocked": False, "metrics": m,
            "states": [{"code": s, "label": STATE_LABELS.get(s, s)} for s in detect_states(m)],
            "index_hidden": index_hidden, "computed_at": basis["computed_at"],
            "live": {"state": basis["state"], "label": basis["label"], "as_of": basis["as_of"],
                     "notes": LIVE_NOTES}}


# ── 현재 시장 주도주 ───────────────────────────────────────────
_lock = threading.Lock()
_data_cache: dict[tuple[date, int], leader_svc._Data] = {}
_result_cache: dict[tuple[Any, ...], tuple[float, str, dict[str, Any]]] = {}


def clear_cache() -> None:
    _data_cache.clear()
    _result_cache.clear()


def _history(db: Session, confirmed: date, max_period: int) -> leader_svc._Data:
    """확정 시세 이력(무거운 부분)은 확정일·기간별로 한 번만 읽는다. 확정일이 바뀌면 예전 것은 버린다."""
    key = (confirmed, max_period)
    if key not in _data_cache:
        for k in [k for k in _data_cache if k[0] != confirmed]:
            del _data_cache[k]
        _data_cache[key] = leader_svc._Data(db, confirmed, max_period)
    return _data_cache[key]


def _remember(key: tuple[Any, ...], stamp: str, result: dict[str, Any]) -> None:
    for k in [k for k in _result_cache if k[-1] != key[-1]]:
        del _result_cache[k]  # 다른 거래일 결과는 버린다
    _result_cache[key] = (_time.monotonic(), stamp, result)


def _cap_est(db: Session, basis: dict[str, Any]) -> dict[str, float | None]:
    mv = live.market_view(db, basis["payload"], include_index=False)["markets"]
    return {m: v["breadth"]["cap_weighted_change_est"] for m, v in mv.items()}


def _params(db: Session) -> dict[str, Any]:
    v = db.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == leader_svc.KIND,
                                                         AnalysisAlgorithmVersion.active.is_(True)))
    return leader_svc.validate_params(v.params if v else leader_svc.DEFAULT_PARAMS)


def _open_days_between(db: Session, a: date, b: date) -> list[date]:
    """a 와 b 사이(둘 다 제외)의 개장일. 달력에 없는 날은 평일을 개장일로 본다."""
    cal = dict(db.execute(select(MarketCalendar.trade_date, MarketCalendar.is_open)
                          .where(MarketCalendar.market == "KRX", MarketCalendar.trade_date > a,
                                 MarketCalendar.trade_date < b)).all())
    out, x = [], a + timedelta(days=1)
    while x < b:
        if cal.get(x, x.weekday() < 5):
            out.append(x)
        x += timedelta(days=1)
    return out


def _with_today(db: Session, data: leader_svc._Data, basis: dict[str, Any],
                gap: list[date], cap_est: dict[str, float | None]) -> leader_svc._Data:
    """확정 이력(data)에 빠진 거래일(gap, 전 거래일 종가만)과 오늘 현재가를 이어 붙인 사본."""
    t: date = basis["trade_date"]
    k = len(gap) + 1
    rows = {r[0]: r for r in basis["payload"]["rows"]}
    live_data = copy.copy(data)
    live_data.d = t
    live_data.dates = data.dates[k:] + gap + [t]
    live_data.pos = {x: i for i, x in enumerate(live_data.dates)}
    live_data.rate, live_data.tv = {}, {}
    for sid, info in data.info.items():
        r = rows.get(info["code"])
        rate_today = float(r[1]) if r and r[1] is not None else None
        tv_today = float((r[2] or 0) * (r[3] or 0)) if r else None
        gap_rates: list[float | None] = []
        if gap:
            pc = float(r[4]) if r and len(r) > 4 and r[4] is not None else None
            c0 = data.close.get(sid)
            gap_rates = [(pc / c0 - 1) * 100 if pc and c0 else None]
        live_data.rate[sid] = data.rate[sid][k:] + gap_rates + [rate_today]
        live_data.tv[sid] = data.tv[sid][k:] + [None] * len(gap) + [tv_today]
    live_data.today = [sid for sid in data.info if live_data.tv[sid][-1] is not None
                       and live_data.rate[sid][-1] is not None]
    # 벤치마크: 빠진 거래일은 수집된 KIS 종가, 오늘은 직전 종가 × (1 + 시가총액 가중 등락률 추정)
    live_data.index_close = {}
    for market, code in MARKET_INDEX.items():
        ic = {x: v for x, v in data.index_close.get(market, {}).items() if x in live_data.pos}
        for g in gap:
            row = db.get(MarketIndexDaily, (code, g, "kis"))
            if row is not None and row.close is not None:
                ic[g] = float(row.close)
        prev = live_data.dates[-2]
        if prev in ic and cap_est.get(market) is not None:
            ic[t] = ic[prev] * (1 + float(cap_est[market]) / 100)  # type: ignore[arg-type]
        live_data.index_close[market] = ic
    return live_data


def live_leaders(db: Session, basis: dict[str, Any], period: int = 20, limit: int = 10) -> dict[str, Any] | None:
    """확정 주도주 계산을 메모리에서 오늘 현재가로 한 번 더 돌린 결과(저장하지 않음). 못 하면 None."""
    confirmed = leader_svc.latest_leader_date(db, period)
    t: date = basis["trade_date"]
    if confirmed is None or confirmed >= t:
        return None
    gap = _open_days_between(db, confirmed, t)
    if len(gap) > 1:
        return None  # 확정 이력이 이틀 이상 비면 이어 붙이지 않는다
    key = (period, confirmed, t)
    with _lock:
        hit = _result_cache.get(key)
        stamp = basis["computed_at"].isoformat()
        if hit and (hit[1] == stamp or _time.monotonic() - hit[0] < LEADERS_MIN_INTERVAL):
            return hit[2]
        params = _params(db)
        if period not in params["periods"]:
            return None
        data = _history(db, confirmed, period)
        if not data.today:
            return None
        rows, meta = leader_svc.compute_period(_with_today(db, data, basis, gap, _cap_est(db, basis)), period,
                                               params)
        if meta.get("skipped"):
            return None
        ranked = sorted((x for x in rows if x["rank_all"] is not None), key=lambda x: x["rank_all"])[:limit]
        prev_rank = dict(db.execute(select(LeaderScore.stock_id, LeaderScore.rank_all)
                                    .where(LeaderScore.trade_date == confirmed, LeaderScore.period == period,
                                           LeaderScore.stock_id.in_([x["stock_id"] for x in ranked]))).all())
        names = {sid: (code, name) for sid, code, name in db.execute(
            select(Stock.id, Stock.short_code, Stock.name).where(Stock.id.in_([x["stock_id"] for x in ranked])))}
        items = []
        for x in ranked:
            rel = x["components"]["rel_return"]
            code, name = names.get(x["stock_id"], (data.info[x["stock_id"]]["code"], data.info[x["stock_id"]]["name"]))
            items.append({"code": code, "name": name, "market": x["market"], "rank_all": x["rank_all"],
                          "score": x["score"], "relative_pp": rel["relative_pp"],
                          "stock_return_pct": rel["stock_return_pct"], "labels": [],
                          "confirmed_rank": prev_rank.get(x["stock_id"])})
        benches = {m: {"return_pct": b["return_pct"],
                       "source": "index_est" if b["source"] == "index" else b["source"]}
                   for m, b in meta["benchmarks"].items()}
        result = {"available": True, "live": {"state": basis["state"], "label": basis["label"],
                                              "as_of": basis["as_of"]},
                  "trade_date": t.isoformat(), "confirmed_date": confirmed.isoformat(), "period": period,
                  "gap_dates": [g.isoformat() for g in gap], "window": meta["window"], "items": items,
                  "top_n": params["top_n"], "benchmarks": benches,
                  "notes": LIVE_NOTES + [n.format(period=period) for n in LEADER_NOTES]
                  + ([GAP_NOTE] if gap else [])}
        _remember(key, stamp, result)
        return result


# ── 오늘의 인기 테마 ───────────────────────────────────────────
THEME_NOTES = [
    "직전 확정 시세에 오늘 현재가를 이어 붙여 테마 온도(5거래일)를 같은 방식으로 다시 계산한 잠정 순위입니다"
    "(저장하지 않음).",
    "오늘 거래대금은 지금까지 분량이라 장중에는 거래대금 증가 점수가 낮게 잡힐 수 있습니다. "
    "생애주기 표시는 확정 기준입니다.",
]


def live_themes(db: Session, basis: dict[str, Any], top: int = 12) -> dict[str, Any] | None:
    """테마 온도 계산을 메모리에서 오늘 현재가로 한 번 더 돌린 결과(저장하지 않음). 못 하면 None."""
    from app.db.models import Theme, ThemeScore
    from app.services import theme_scores as theme_svc

    confirmed = theme_svc.latest_score_date(db)
    t: date = basis["trade_date"]
    if confirmed is None or confirmed >= t:
        return None
    gap = _open_days_between(db, confirmed, t)
    if len(gap) > 1:
        return None
    key = ("theme", confirmed, t)
    with _lock:
        hit = _result_cache.get(key)
        stamp = basis["computed_at"].isoformat()
        if hit and (hit[1] == stamp or _time.monotonic() - hit[0] < LEADERS_MIN_INTERVAL):
            return hit[2]
        v = db.scalar(select(AnalysisAlgorithmVersion).where(AnalysisAlgorithmVersion.kind == theme_svc.KIND,
                                                             AnalysisAlgorithmVersion.active.is_(True)))
        p = theme_svc.validate_params(v.params if v else theme_svc.DEFAULT_PARAMS)
        _themes, members = theme_svc.theme_members(db)
        data = _history(db, confirmed, -(-(p["period"] + p["tv_base_days"]) // 2) + 1)
        if not data.today:
            return None
        raw = theme_svc.theme_metrics(_with_today(db, data, basis, gap, _cap_est(db, basis)), members, p)
        scored = theme_svc.score_themes(raw, p)
        ranked = sorted((tid for tid, s in scored.items() if s["score"] is not None),
                        key=lambda tid: -scored[tid]["score"])[:top]
        themes = {x.id: x for x in db.scalars(select(Theme).where(Theme.id.in_(ranked)))}
        prev = {tid: (rank, state) for tid, rank, state in db.execute(
            select(ThemeScore.theme_id, ThemeScore.rank, ThemeScore.lifecycle_state)
            .where(ThemeScore.trade_date == confirmed, ThemeScore.theme_id.in_(ranked)))}
        hot = []
        for tid in ranked:
            th, s, r = themes[tid], scored[tid], raw[tid]
            rank, state = prev.get(tid, (None, th.lifecycle_state))
            hot.append({"id": tid, "slug": th.slug, "name": th.name, "rank": s["rank"], "score": s["score"],
                        "confirmed_rank": rank, "lifecycle": state,
                        "lifecycle_label": theme_svc.LIFECYCLE_LABELS.get(state or ""),
                        "return_pct": _r(r["rel_return"] * 100), "up_ratio": _r(r["up_ratio"], 3),
                        "member_count": r["members_priced"]})
        result = {"available": True, "live": {"state": basis["state"], "label": basis["label"],
                                              "as_of": basis["as_of"]},
                  "trade_date": t.isoformat(), "confirmed_date": confirmed.isoformat(), "period": p["period"],
                  "gap_dates": [g.isoformat() for g in gap], "hot": hot,
                  "notes": LIVE_NOTES + THEME_NOTES + ([GAP_NOTE] if gap else [])}
        _remember(key, stamp, result)
        return result
