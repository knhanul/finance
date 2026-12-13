"""v1.0 데이터 정확성 점검.

저장된 원천 데이터(시세·지수·재무)와 그것으로 만든 분석 결과(시장 스냅샷·주도주·테마 온도)가
서로 맞는지, 상식적인 범위 안에 있는지를 정해진 규칙으로 확인한다.

- 점검은 **읽기만** 한다. 값을 고치지 않고, 무엇이 왜 이상한지 예시와 함께 기록한다.
- 항목마다 심각도가 있다: error(틀린 값이 공개될 수 있음) / warning(확인 필요, 정상일 수도 있음).
- 결과는 `data_accuracy_runs` 에 남기고 관리자 「데이터 정확성」에서 본다.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.db.models import DataAccuracyRun, DataQualityLog, FinancialStatement, MarketSnapshot
from app.services import archive
from app.services.market import EQUITY_TYPES

log = logging.getLogger(__name__)

SAMPLES = 10
LIMIT_PCT = 30.0  # 유가증권·코스닥 일일 가격제한폭(±30%)
CHANGE_TOL = 0.15  # 등락률 재계산 허용 오차(%p). 호가 단위·반올림
SNAPSHOT_TOL = 0.01  # 스냅샷 재계산 허용 오차(%p)
IDENTITY_TOL = 0.5  # 자산 = 부채 + 자본 허용 오차(%)
STALE_DAYS = 2  # 마지막 시세가 영업일 기준 이만큼 넘게 늦으면 경고
COVERAGE_WARN = 2.0  # 최근 거래일 시세가 없는 상장 종목 비율(%)

SEVERITY_ORDER = {"ok": 0, "skipped": 0, "warning": 1, "error": 2}


def _result(severity: str, count: int, samples: list[dict[str, Any]] | None = None, *,
            checked: int | None = None, note: str | None = None, skipped: bool = False) -> dict[str, Any]:
    status = "skipped" if skipped else ("ok" if count == 0 else severity)
    return {"status": status, "count": count, "checked": checked, "samples": (samples or [])[:SAMPLES],
            "note": note}


def _rows(session: Session, sql: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    return [dict(r._mapping) for r in session.execute(text(sql), params)]


def _jsonable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        out.append({k: (v.isoformat() if isinstance(v, date) else float(v) if hasattr(v, "is_finite") else v)
                    for k, v in r.items()})
    return out


# ── 원천: 시세 ─────────────────────────────────────────────────
def check_price_ohlc(session: Session, start: date, end: date) -> dict[str, Any]:
    """고가 ≥ 시가·종가 ≥ 저가 > 0, 거래량·거래대금 ≥ 0."""
    where = """p.provider_code = 'public_data' and p.trade_date between :s and :e and (
        p.close is not null and p.close <= 0
        or p.low is not null and p.high is not null and p.low > p.high
        or p.close is not null and p.high is not null and p.close > p.high
        or p.close is not null and p.low is not null and p.close < p.low
        or p.open is not null and p.high is not null and p.open > p.high
        or p.open is not null and p.low is not null and p.open < p.low
        or p.volume < 0 or p.trading_value < 0)"""
    params = {"s": start, "e": end}
    n = session.execute(text(f"select count(*) from stock_prices_daily p where {where}"), params).scalar_one()
    checked = session.execute(text("select count(*) from stock_prices_daily p where p.provider_code = 'public_data' "
                                   "and p.trade_date between :s and :e"), params).scalar_one()
    samples = _rows(session, f"""select s.short_code as code, p.trade_date, p.open, p.high, p.low, p.close, p.volume
        from stock_prices_daily p join stocks s on s.id = p.stock_id where {where}
        order by p.trade_date desc limit {SAMPLES}""", params)
    return _result("error", n, _jsonable(samples), checked=checked, skipped=checked == 0)


_PREV_SQL = """
with d as (
  select trade_date, lag(trade_date) over (order by trade_date) as prev_date
    from (select distinct trade_date from stock_prices_daily
           where provider_code = 'public_data' and adjusted = false and trade_date between :s0 and :e) x
), j as (
  select s.short_code as code, s.listing_date, p.trade_date, p.close, p.change_rate, q.close as prev_close
    from stock_prices_daily p
    join d on d.trade_date = p.trade_date
    join stocks s on s.id = p.stock_id
    join stock_prices_daily q on q.stock_id = p.stock_id and q.trade_date = d.prev_date
         and q.provider_code = 'public_data' and q.adjusted = false
   where p.provider_code = 'public_data' and p.adjusted = false and p.trade_date between :s and :e
     and p.change_rate is not null and p.close is not null and q.close > 0
)
"""


def check_change_rate(session: Session, start: date, end: date) -> dict[str, Any]:
    """저장된 등락률 = (종가 / 전 거래일 종가 − 1) × 100 인지. 어긋나면 권리락·액면분할일 수 있음."""
    params = {"s0": start - timedelta(days=14), "s": start, "e": end, "tol": CHANGE_TOL}
    cond = "abs((close / prev_close - 1) * 100 - change_rate) > :tol"
    checked, n = session.execute(text(_PREV_SQL + f"select count(*), count(*) filter (where {cond}) from j"),
                                 params).one()
    samples = _rows(session, _PREV_SQL + f"""select code, trade_date, prev_close, close, change_rate,
        round(((close / prev_close - 1) * 100)::numeric, 2) as recomputed from j where {cond}
        order by trade_date desc limit {SAMPLES}""", params)
    return _result("warning", n, _jsonable(samples), checked=checked, skipped=checked == 0,
                   note="권리락·액면분할·감자 등 기업 행위가 있던 날은 정상적으로 어긋날 수 있습니다.")


def check_price_limit(session: Session, start: date, end: date) -> dict[str, Any]:
    """가격제한폭(±30%)을 넘는 등락률. 신규 상장 첫날은 제외."""
    params = {"s": start, "e": end, "lim": LIMIT_PCT + 0.5}
    where = """p.provider_code = 'public_data' and p.adjusted = false and p.trade_date between :s and :e
        and abs(p.change_rate) > :lim and (s.listing_date is null or p.trade_date > s.listing_date)"""
    n = session.execute(text(f"select count(*) from stock_prices_daily p join stocks s on s.id = p.stock_id "
                             f"where {where}"), params).scalar_one()
    samples = _rows(session, f"""select s.short_code as code, p.trade_date, p.change_rate from stock_prices_daily p
        join stocks s on s.id = p.stock_id where {where} order by p.trade_date desc limit {SAMPLES}""", params)
    return _result("warning", n, _jsonable(samples),
                   note="정리매매·재상장·거래 재개일은 가격제한폭이 적용되지 않을 수 있습니다.")


def check_calendar(session: Session, start: date, end: date) -> dict[str, Any]:
    """휴장일로 표시된 날에 시세가 저장돼 있으면 휴장일 정보나 시세 중 하나가 틀렸다."""
    rows = _rows(session, """select c.trade_date, count(*) as rows from market_calendar c
        join stock_prices_daily p on p.trade_date = c.trade_date and p.provider_code = 'public_data'
       where c.is_open = false and c.trade_date between :s and :e group by c.trade_date
       order by c.trade_date desc""", {"s": start, "e": end})
    return _result("error", len(rows), _jsonable(rows))


def _business_days_between(session: Session, a: date, b: date) -> int:
    """a 다음 날부터 b 까지의 개장일 수(휴장일 정보가 있으면 반영, 없으면 평일)."""
    closed = {d for (d,) in session.execute(text("select trade_date from market_calendar where is_open = false "
                                                 "and trade_date > :a and trade_date <= :b"), {"a": a, "b": b})}
    n, d = 0, a + timedelta(days=1)
    while d <= b:
        if d.weekday() < 5 and d not in closed:
            n += 1
        d += timedelta(days=1)
    return n


def check_freshness(session: Session, start: date, end: date) -> dict[str, Any]:
    last = session.execute(text("select max(trade_date) from stock_prices_daily where provider_code = 'public_data' "
                                "and trade_date <= :e"), {"e": end}).scalar_one()
    if last is None:
        return _result("warning", 0, skipped=True, note="저장된 시세가 없습니다.")
    lag = _business_days_between(session, last, end)
    return _result("warning", 1 if lag > STALE_DAYS else 0, [{"last_price_date": last.isoformat(), "lag_days": lag}],
                   note=f"기준일 대비 {lag}영업일 전 시세가 마지막입니다(공공데이터는 다음 영업일 오후 갱신).")


def check_coverage(session: Session, start: date, end: date) -> dict[str, Any]:
    """마지막 시세일에 시세가 없는 상장 주식(거래정지·신규 상장 여부 확인 필요)."""
    last = session.execute(text("select max(trade_date) from stock_prices_daily where provider_code = 'public_data' "
                                "and trade_date <= :e"), {"e": end}).scalar_one()
    if last is None:
        return _result("warning", 0, skipped=True)
    params = {"d": last, "types": list(EQUITY_TYPES)}
    base = """from stocks s where s.status = 'listed' and s.security_type = any(:types)
        and (s.listing_date is null or s.listing_date <= :d)
        and not exists (select 1 from stock_prices_daily p where p.stock_id = s.id and p.trade_date = :d
                        and p.provider_code = 'public_data')"""
    total = session.execute(text("select count(*) from stocks s where s.status = 'listed' "
                                 "and s.security_type = any(:types)"), params).scalar_one()
    n = session.execute(text("select count(*) " + base), params).scalar_one()
    samples = _rows(session, f"select s.short_code as code, s.name {base} order by s.short_code limit {SAMPLES}",
                    params)
    pct = round(100 * n / total, 2) if total else 0.0
    res = _result("warning", n if pct > COVERAGE_WARN else 0, samples, checked=total,
                  note=f"{last.isoformat()} 기준 {n}종목({pct}%) 시세 없음. {COVERAGE_WARN}% 이하이면 정상으로 봅니다.")
    res["count_raw"] = n
    return res


def check_cross_provider(session: Session, start: date, end: date) -> dict[str, Any]:
    """KIS·공공데이터 교차 검증 불일치(미해결)."""
    q = select(func.count()).select_from(DataQualityLog).where(
        DataQualityLog.check_type == "cross_provider_mismatch", DataQualityLog.target_date.between(start, end),
        DataQualityLog.resolved_at.is_(None))
    n = session.scalar(q) or 0
    rows = session.execute(select(DataQualityLog.target_key, DataQualityLog.target_date, DataQualityLog.details)
                           .where(DataQualityLog.check_type == "cross_provider_mismatch",
                                  DataQualityLog.target_date.between(start, end), DataQualityLog.resolved_at.is_(None))
                           .order_by(DataQualityLog.id.desc()).limit(SAMPLES))
    samples = [{"stock_id": k, "trade_date": d.isoformat() if d else None, "diff": det} for k, d, det in rows]
    return _result("warning", n, samples, note="공공데이터(확정 종가)를 기준값으로 씁니다. KIS 값은 보존합니다.")


def check_index_ohlc(session: Session, start: date, end: date) -> dict[str, Any]:
    where = """trade_date between :s and :e and (close <= 0 or low > high or close > high or close < low)"""
    params = {"s": start, "e": end}
    n = session.execute(text(f"select count(*) from market_index_daily where {where}"), params).scalar_one()
    samples = _rows(session, f"select index_code, trade_date, high, low, close from market_index_daily "
                             f"where {where} order by trade_date desc limit {SAMPLES}", params)
    return _result("error", n, _jsonable(samples))


# ── 분석 결과 ──────────────────────────────────────────────────
def check_snapshots(session: Session, start: date, end: date) -> dict[str, Any]:
    """시장 스냅샷을 원천 시세로 다시 계산해 저장값과 대조. 시세가 고쳐진 뒤 재계산이 안 됐는지 확인한다."""
    fresh = archive.daily_series(session)
    stored = {(r.market, r.trade_date): r for r in session.scalars(
        select(MarketSnapshot).where(MarketSnapshot.trade_date.between(start, end)))}
    bad, checked = [], 0
    for market, rows in fresh.items():
        for r in rows:
            if not (start <= r["date"] <= end):
                continue
            checked += 1
            s = stored.get((market, r["date"]))
            if s is None:
                bad.append({"market": market, "trade_date": r["date"].isoformat(), "problem": "스냅샷 없음"})
            elif (s.ret_cw is None) != (r["ret_cw"] is None) or (
                    s.ret_cw is not None and abs(s.ret_cw - r["ret_cw"]) > SNAPSHOT_TOL) or s.stocks != r["n"]:
                bad.append({"market": market, "trade_date": r["date"].isoformat(), "problem": "값 불일치",
                            "stored": s.ret_cw, "recomputed": round(r["ret_cw"], 4) if r["ret_cw"] is not None
                            else None, "stored_n": s.stocks, "n": r["n"]})
    return _result("error", len(bad), bad, checked=checked, skipped=checked == 0,
                   note="불일치이면 `archive.snapshots` 를 다시 실행하세요(전체 재계산).")


def check_leaders(session: Session, start: date, end: date) -> dict[str, Any]:
    """주도주: 점수·확보율 0–100, 순위는 1부터 빠짐·중복 없이."""
    rows = _rows(session, """select trade_date, period,
            count(*) filter (where score < 0 or score > 100 or coverage_pct < 0 or coverage_pct > 100) as out_of_range,
            count(rank_all) as ranked, count(distinct rank_all) as distinct_ranks,
            coalesce(min(rank_all), 1) as min_rank, coalesce(max(rank_all), 0) as max_rank
          from leader_scores where trade_date between :s and :e group by trade_date, period""",
                 {"s": start, "e": end})
    bad = [r for r in rows if r["out_of_range"] or r["ranked"] != r["distinct_ranks"] or r["min_rank"] != 1
           or r["max_rank"] != r["ranked"]]
    return _result("error", len(bad), _jsonable(bad), checked=len(rows), skipped=not rows)


def check_theme_scores(session: Session, start: date, end: date) -> dict[str, Any]:
    rows = _rows(session, """select trade_date,
            count(*) filter (where score < 0 or score > 100 or coverage_pct < 0 or coverage_pct > 100) as out_of_range,
            count(rank) as ranked, count(distinct rank) as distinct_ranks, coalesce(max(rank), 0) as max_rank
          from theme_scores where trade_date between :s and :e group by trade_date""", {"s": start, "e": end})
    bad = [r for r in rows if r["out_of_range"] or r["ranked"] != r["distinct_ranks"] or r["max_rank"] != r["ranked"]]
    return _result("error", len(bad), _jsonable(bad), checked=len(rows), skipped=not rows)


def _amount(accounts: dict[str, Any] | None, key: str) -> float | None:
    v = ((accounts or {}).get(key) or {}).get("amount")
    return float(v) if v is not None else None


def check_financial_identity(session: Session, start: date, end: date) -> dict[str, Any]:
    """재무상태표 항등식: 자산총계 = 부채총계 + 자본총계(허용 오차 0.5%). 최근 1년 접수분."""
    bad, checked = [], 0
    stmt = select(FinancialStatement).where(FinancialStatement.rcept_date.between(end - timedelta(days=366), end))
    for fs in session.scalars(stmt):
        ta, tl, te = (_amount(fs.accounts, k) for k in ("total_assets", "total_liabilities", "total_equity"))
        if ta is None or tl is None or te is None or ta == 0:
            continue
        checked += 1
        gap = abs(ta - (tl + te)) / abs(ta) * 100
        if gap > IDENTITY_TOL:
            bad.append({"corp_code": fs.corp_code, "bsns_year": fs.bsns_year, "reprt_code": fs.reprt_code,
                        "fs_div": fs.fs_div, "gap_pct": round(gap, 3)})
    return _result("warning", len(bad), bad, checked=checked, skipped=checked == 0,
                   note="단위 오류·계정 매핑 오류를 찾습니다. 공시 원문 수치가 실제로 어긋난 경우도 있습니다.")


CHECKS: list[tuple[str, str, Callable[[Session, date, date], dict[str, Any]]]] = [
    ("price_ohlc", "시세 값 범위(고가·저가·종가)", check_price_ohlc),
    ("change_rate", "등락률 재계산 대조", check_change_rate),
    ("price_limit", "가격제한폭 초과", check_price_limit),
    ("calendar", "휴장일 시세", check_calendar),
    ("freshness", "시세 최신성", check_freshness),
    ("coverage", "상장 종목 시세 누락", check_coverage),
    ("cross_provider", "KIS·공공데이터 교차 검증", check_cross_provider),
    ("index_ohlc", "지수 값 범위", check_index_ohlc),
    ("snapshots", "시장 스냅샷 재계산 대조", check_snapshots),
    ("leaders", "주도주 점수·순위 무결성", check_leaders),
    ("theme_scores", "테마 온도·순위 무결성", check_theme_scores),
    ("financial_identity", "재무상태표 항등식", check_financial_identity),
]
LABELS = {k: label for k, label, _ in CHECKS}


def run_checks(session: Session, as_of: date, *, days: int = 30, only: list[str] | None = None) -> DataAccuracyRun:
    if not 1 <= days <= 400:
        raise ValueError("days 는 1–400")
    start = as_of - timedelta(days=days)
    t0 = time.monotonic()
    results = []
    for key, label, fn in CHECKS:
        if only and key not in only:
            continue
        try:
            r = fn(session, start, as_of)
        except Exception as e:  # 한 항목 실패가 전체 점검을 막지 않게
            session.rollback()
            log.exception("accuracy check %s failed", key)
            r = {"status": "error", "count": 0, "checked": None, "samples": [],
                 "note": f"점검 실행 오류: {type(e).__name__}"}
        results.append({"key": key, "label": label, **r})
    worst = max((SEVERITY_ORDER[r["status"]] for r in results), default=0)
    status = {0: "ok", 1: "warning", 2: "error"}[worst]
    run = DataAccuracyRun(as_of=as_of, days=days, status=status, checks=results,
                          duration_ms=int((time.monotonic() - t0) * 1000))
    session.add(run)
    session.commit()
    log.info("accuracy %s: %s (%d ms)", as_of, status, run.duration_ms)
    return run


def run_dict(run: DataAccuracyRun) -> dict[str, Any]:
    return {"id": run.id, "as_of": run.as_of.isoformat(), "days": run.days, "status": run.status,
            "checks": run.checks, "duration_ms": run.duration_ms,
            "created_at": run.created_at.isoformat() if run.created_at else None}


def overview(session: Session, limit: int = 20) -> dict[str, Any]:
    runs = list(session.scalars(select(DataAccuracyRun).order_by(DataAccuracyRun.id.desc()).limit(limit)))
    return {"latest": run_dict(runs[0]) if runs else None,
            "history": [{"id": r.id, "as_of": r.as_of.isoformat(), "status": r.status, "duration_ms": r.duration_ms,
                         "counts": {c["key"]: c["count"] for c in r.checks},
                         "created_at": r.created_at.isoformat() if r.created_at else None} for r in runs],
            "checks": [{"key": k, "label": label} for k, label, _ in CHECKS]}
