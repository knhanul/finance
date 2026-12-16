"""장중·장 마감 이야기(AI)용 시장 분석: 토스 1분봉 스냅샷 + 한국투자증권 당일 지수.

'오늘의 금융 이야기'(daily-story)는 공공데이터 확정 시세(다음 영업일 오후 공개)로 만들어 하루 이상 늦다.
여기서는 intraday 워커가 1분마다 저장하는 스냅샷(전 종목 압축 행·업종 집계)으로 오늘 시장을 요약한다.

- intraday-story: 장중(09:00~15:30) 기준 시각의 잠정 이야기. 화면 표시 "11:00 기준 장중"
- close-story:    정규장 마감(15:30) 직후 잠정 이야기. 화면 표시 "장 마감 잠정"
- daily-story:    다음 영업일 확정 시세로 쓰는 기존 이야기. 화면 표시 "확정"(같은 날짜의 잠정 이야기를 대체)

한계: 등락률은 전 거래일 정규장 종가(15:31 봉)를 분봉으로 찾은 종목만 계산한다. 거래대금은 분봉 거래량 ×
현재가로 추정한 값이며(NXT 포함), 시가총액은 종목 마스터 상장주식수 × 전 거래일 종가로 추정한다.
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import KST
from app.db.models import IntradaySnapshot, MarketIndexDaily, Stock
from app.services.market import EQUITY_TYPES, LARGE_CAP_COUNT, LIMIT_MOVE, MARKET_INDEX, fmt_krw

INTRADAY = "intraday-story"
CLOSE = "close-story"
CONFIRMED = "daily-story"
LIVE_TYPES = (INTRADAY, CLOSE)
DAILY_FAMILY = (INTRADAY, CLOSE, CONFIRMED)
STATE_RANK = {INTRADAY: 1, CLOSE: 2, CONFIRMED: 3}

MAX_SNAPSHOT_AGE = timedelta(minutes=10)  # 이보다 오래된 스냅샷으로는 이야기를 만들지 않는다
INTRADAY_TTL = timedelta(minutes=90)      # 이 시간 안에 AI 가 받지 않은 장중 작업은 만료
REGULAR_OPEN, REGULAR_CLOSE = time(9, 0), time(15, 30)
CLOSE_READY = time(15, 41)  # 정규장 마감 가격(15:31 봉)이 확정 처리되는 시각(스냅샷 reg_end + 10분)
STRONG_MOVE = 5.0
MOVERS_MIN_TV = 1_000_000_000  # 등락 상위는 추정 거래대금 10억원 이상
LIMITATIONS = [
    "장중 잠정 수치입니다. 다음 영업일 확정 시세와 다를 수 있습니다.",
    "등락률은 전 거래일 정규장 종가(15:31 봉)를 분봉으로 찾은 종목만 계산했습니다(coverage 참고).",
    "거래대금은 분봉 거래량 × 현재가로 추정한 값이며 NXT(08:00~20:00) 거래가 포함됩니다.",
    "시가총액 가중 등락률은 종목 마스터 상장주식수 × 전 거래일 종가로 추정한 비중을 썼습니다.",
]


class LiveStoryUnavailable(LookupError):
    """지금은 장중·장 마감 이야기를 만들 수 없음(스냅샷 없음·지연·장 시간 아님 등)."""


def basis_label(story_type: str, data_as_of: str | None) -> str | None:
    """화면 표시용 기준·상태: '11:00 기준 장중', '장 마감 잠정', '확정'."""
    if story_type == CONFIRMED:
        return "확정"
    if story_type == CLOSE:
        return "장 마감 잠정"
    if story_type == INTRADAY and data_as_of:
        try:
            return f"{datetime.fromisoformat(data_as_of).astimezone(KST):%H:%M} 기준 장중"
        except ValueError:
            return "장중"
    return None


def state_of(story_type: str) -> str | None:
    return {INTRADAY: "intraday", CLOSE: "close", CONFIRMED: "confirmed"}.get(story_type)


def family_sort_key(story_type: str, data_as_of: str | None) -> tuple[str, int, str]:
    """같은 '오늘의 금융 이야기' 묶음에서 무엇을 먼저 보여 줄지: 최근 거래일 → 확정 > 마감 > 장중 → 늦은 기준시각."""
    s = data_as_of or ""
    return (s[:10], STATE_RANK.get(story_type, 0), s)


def _r(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(float(x), nd)


def load_snapshot(db: Session, sid: int = 1) -> tuple[dict[str, Any], datetime] | None:
    """sid=1 최신 스냅샷, sid=2 직전 거래일 마지막 스냅샷(intraday_snapshot.PREV_ID)."""
    row = db.execute(select(IntradaySnapshot.payload, IntradaySnapshot.computed_at)
                     .where(IntradaySnapshot.id == sid)).first()
    return (row[0], row[1]) if row else None


def check_ready(payload: dict[str, Any], computed_at: datetime, phase: str, now: datetime) -> None:
    """스냅샷이 오늘 것인지, 충분히 새로운지, 장 시간에 맞는지 확인. 안 되면 LiveStoryUnavailable."""
    now = now.astimezone(KST)
    if payload.get("trade_date") != now.date().isoformat():
        raise LiveStoryUnavailable(f"오늘({now.date()}) 장중 스냅샷이 아닙니다(스냅샷 {payload.get('trade_date')})")
    if now - computed_at > MAX_SNAPSHOT_AGE:
        raise LiveStoryUnavailable(f"장중 스냅샷이 {int((now - computed_at).total_seconds() // 60)}분 전 것이라 "
                                   "이야기를 만들지 않습니다(intraday 워커 확인)")
    if not payload.get("rows"):
        raise LiveStoryUnavailable("스냅샷에 종목 행이 없습니다(새 버전 intraday 워커가 한 번 이상 계산해야 함)")
    t = now.time()
    if phase == "intraday" and not (REGULAR_OPEN <= t < REGULAR_CLOSE):
        raise LiveStoryUnavailable("장중 이야기는 정규장(09:00~15:30)에만 만듭니다")
    if phase == "close" and (t < CLOSE_READY or computed_at.astimezone(KST).time() < CLOSE_READY):
        raise LiveStoryUnavailable("장 마감 이야기는 15:41 이후 계산된 스냅샷으로만 만듭니다(마감 가격 확정 대기)")


def _brief(x: dict[str, Any]) -> dict[str, Any]:
    return {"code": x["code"], "name": x["name"], "change_rate": _r(x["rate"]), "price": _r(x["price"], 0),
            "trading_value_est_display": fmt_krw(x["tv"])}


def _market(rs: list[dict[str, Any]]) -> dict[str, Any]:
    rated = [x for x in rs if x["rate"] is not None]
    up = sum(1 for x in rated if x["rate"] > 0)
    down = sum(1 for x in rated if x["rate"] < 0)
    n = len(rated) or 1
    tv = sum(x["tv"] for x in rs)
    # 시가총액(추정) 가중: 상장주식수 × 전 거래일 종가
    pc = [(x, x["shares"] * x["prev_close"]) for x in rated if x["shares"] and x["prev_close"]]
    total_w = sum(w for _, w in pc)
    cap_weighted = sum(w * x["rate"] for x, w in pc) / total_w if total_w else None
    by_cap = sorted(pc, key=lambda t: t[1], reverse=True)
    large, rest = by_cap[:LARGE_CAP_COUNT], by_cap[LARGE_CAP_COUNT:]
    lw = sum(w for _, w in large)
    large_chg = sum(w * x["rate"] for x, w in large) / lw if lw else None
    rest_chg = statistics.mean(x["rate"] for x, _ in rest) if rest else None
    top10_tv = sum(x["tv"] for x in sorted(rs, key=lambda x: x["tv"], reverse=True)[:10])
    liquid = [x for x in rated if x["tv"] >= MOVERS_MIN_TV]
    return {
        "coverage": {"stocks": len(rs), "with_change_rate": len(rated),
                     "with_change_rate_pct": _r(len(rated) / (len(rs) or 1) * 100)},
        "breadth": {
            "up": up, "down": down, "flat": len(rated) - up - down,
            "up_ratio_pct": _r(up / n * 100), "down_ratio_pct": _r(down / n * 100),
            f"up_{int(STRONG_MOVE)}pct_or_more": sum(1 for x in rated if x["rate"] >= STRONG_MOVE),
            f"down_{int(STRONG_MOVE)}pct_or_more": sum(1 for x in rated if x["rate"] <= -STRONG_MOVE),
            "near_limit_up": sum(1 for x in rated if x["rate"] >= float(LIMIT_MOVE)),
            "near_limit_down": sum(1 for x in rated if x["rate"] <= -float(LIMIT_MOVE)),
            "median_change_rate": _r(statistics.median(x["rate"] for x in rated)) if rated else None,
            "equal_weighted_change": _r(statistics.mean(x["rate"] for x in rated)) if rated else None,
            "cap_weighted_change_est": _r(cap_weighted),
        },
        "size": {
            "large_cap_change_est": _r(large_chg), "small_mid_avg_change": _r(rest_chg),
            "spread_pp": _r(large_chg - rest_chg) if large_chg is not None and rest_chg is not None else None,
            "definition": f"추정 시가총액 상위 {LARGE_CAP_COUNT}종목(가중) vs 나머지(단순 평균)",
        },
        "trading_value_est": {
            "total": tv, "total_display": fmt_krw(tv),
            "top10_share_pct": _r(top10_tv / tv * 100) if tv else None,
            "note": "분봉 거래량 × 현재가 추정(NXT 포함)",
        },
        "movers": {
            "top_gainers": [_brief(x) for x in sorted(liquid, key=lambda x: x["rate"], reverse=True)[:5]],
            "top_losers": [_brief(x) for x in sorted(liquid, key=lambda x: x["rate"])[:5]],
            "top_trading_value_est": [_brief(x) for x in sorted(rs, key=lambda x: x["tv"], reverse=True)[:5]],
            "filter": f"등락 상위는 추정 거래대금 {fmt_krw(MOVERS_MIN_TV)} 이상 종목",
        },
    }


def _index_today(db: Session, d: date) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for market, code in MARKET_INDEX.items():
        row = db.get(MarketIndexDaily, (code, d, "kis"))
        if row is None or row.close is None:
            continue
        out[market] = {"name": row.name, "value": _r(row.close), "change": _r(row.change),
                       "change_rate": _r(row.change_rate),
                       "collected_at": row.collected_at.astimezone(KST).isoformat(timespec="minutes")}
    return out


def market_view(db: Session, payload: dict[str, Any], *, include_index: bool) -> dict[str, Any]:
    """스냅샷(전 종목 압축 행)을 시장별로 집계한다. 숫자는 모두 프로그램이 계산한 값."""
    rows = payload.get("rows") or []
    codes = [r[0] for r in rows]
    meta = {c: (m, n, s) for c, m, n, s in db.execute(
        select(Stock.short_code, Stock.market, Stock.name, Stock.listed_shares)
        .where(Stock.short_code.in_(codes), Stock.status == "listed", Stock.security_type.in_(EQUITY_TYPES)))}
    by_market: dict[str, list[dict[str, Any]]] = {m: [] for m in MARKET_INDEX}
    for code, rate, price, volume, *rest in rows:
        info = meta.get(code)
        if info is None or info[0] not in by_market:
            continue
        by_market[info[0]].append({"code": code, "name": info[1], "shares": info[2] or 0,
                                   "rate": float(rate) if rate is not None else None,
                                   "price": float(price) if price is not None else None,
                                   "prev_close": float(rest[0]) if rest and rest[0] is not None else None,
                                   "tv": int((price or 0) * (volume or 0))})
    sectors = payload.get("sector_stats") or []
    view: dict[str, Any] = {
        "as_of": payload.get("as_of"),
        "markets": {m: _market(rs) for m, rs in by_market.items() if rs},
        "sectors": {"strongest": sectors[:3], "weakest": list(reversed(sectors[-3:])) if len(sectors) > 3 else [],
                    "note": "토스 관심 종목(universe) 업종 분류, 5종목 이상 업종만"},
        "coverage": {"universe": payload.get("universe_count"), "stocks_with_bars_today": payload.get("stocks"),
                     "with_change_rate": payload.get("ranked"), "matched_to_kospi_kosdaq":
                         sum(len(v) for v in by_market.values())},
    }
    if include_index:
        idx = _index_today(db, date.fromisoformat(payload["trade_date"]))
        view["index"] = idx or None
        if not idx:
            view["index_note"] = "오늘 지수 값이 아직 수집되지 않았습니다(kis.index_daily). 지수를 언급하지 마세요."
    return view


def earlier_today(db: Session, d: date, before: str) -> dict[str, Any] | None:
    """같은 날 앞선 장중 이야기 요청의 시장별 등락 종목 수(변화 비교용). 없으면 None."""
    from app.db.models import AiJob

    job = db.scalar(select(AiJob).where(AiJob.job_type == INTRADAY,
                                        AiJob.dedupe_key.like(f"{INTRADAY}:{d.isoformat()}T%"),
                                        AiJob.data_as_of < before)
                    .order_by(AiJob.data_as_of.desc()).limit(1))
    if job is None:
        return None
    mk = (job.request_json.get("metrics") or {}).get("markets") or {}
    return {"as_of": job.data_as_of,
            "markets": {m: {"breadth": {k: v["breadth"].get(k) for k in ("up", "down", "flat",
                                                                         "equal_weighted_change",
                                                                         "cap_weighted_change_est")},
                            "trading_value_est_display": v["trading_value_est"]["total_display"]}
                        for m, v in mk.items()}}
