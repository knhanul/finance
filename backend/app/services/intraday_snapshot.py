"""장중 시장 요약 스냅샷: NAS 집계를 백그라운드(intraday 워커)에서 계산해 finance-db 에 저장한다.

- 공개 API 는 저장된 최신 스냅샷만 읽는다(NAS 를 직접 치지 않는다).
- NAS 는 읽기 전용이며 PK (symbol, ts) 로 종목마다 한 번씩 찾아가는 조회만 쓴다(전체 풀스캔·넓은 GROUP BY 없음).
  - 최신가·최신 봉 시각: 종목별 당일 마지막 봉 1건(역방향 PK 탐색, 50종목씩 UNION ALL)
  - 누적 거래량·고가·저가: bars_1d 의 당일 행(PK IN 조회, 100종목씩)
  - 전 거래일 정규장 종가·정규장 시가·정규장 마감 가격: 하루 한 번만 구해 스냅샷 state 에 저장하고 다음 주기에 재사용
- 정적 값 계산은 주기마다 시간 예산(static_budget)을 두어 NAS 에 한꺼번에 부담을 주지 않는다.
"""

from __future__ import annotations

import queue
import threading
import time
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import IntradaySnapshot
from app.services import intraday as it

REF_SYMBOLS = (it.REF_SYMBOL, "000660", "035420", "005380")
SEEK_CHUNK = 50
DAILY_CHUNK = 100
TOP_N = 100
NOTE = ("등락률은 전 거래일 정규장 종가(15:31 봉) 대비 정규장 가격 기준입니다. "
        "거래량·최신가는 NXT(08:00~20:00) 포함.")
LAST_SQL = ("(SELECT symbol, ts, close FROM bars_1m WHERE symbol=%s AND ts>=%s AND ts<%s "
            "ORDER BY ts DESC LIMIT 1)")
REG_SQL = ("(SELECT symbol, ts, close FROM bars_1m WHERE symbol=%s AND ts>=%s AND ts<=%s "
           "ORDER BY ts DESC LIMIT 1)")
OPEN_SQL = ("(SELECT symbol, ts, open FROM bars_1m WHERE symbol=%s AND ts>=%s AND ts<%s "
            "ORDER BY ts ASC LIMIT 1)")


class SnapshotError(RuntimeError):
    """스냅샷을 만들 수 없음(NAS 오류 등). 기존 스냅샷은 유지된다."""


def _chunks(seq: list, n: int) -> list[list]:
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def _run_parallel(settings: Settings, jobs: list, fn, workers: int, deadline: float | None = None) -> tuple[list, bool]:  # type: ignore[no-untyped-def]
    """jobs 를 workers 개 연결로 나눠 fn(conn, job) 실행. (rows, 완료 여부). 오류는 SnapshotError."""
    q: queue.Queue = queue.Queue()
    for j in jobs:
        q.put(j)
    rows: list = []
    errors: list[Exception] = []
    skipped = [False]

    def work() -> None:
        try:
            conn = it._connect(settings)
        except it.IntradayUnavailable as e:
            errors.append(e)
            return
        try:
            while True:
                if deadline is not None and time.monotonic() > deadline:
                    skipped[0] = True
                    return
                try:
                    job = q.get_nowait()
                except queue.Empty:
                    return
                try:
                    rows.extend(fn(conn, job))
                except it.IntradayUnavailable as e:
                    errors.append(e)
                    return
        finally:
            conn.close()

    n = max(1, min(workers, len(jobs) or 1))
    threads = [threading.Thread(target=work, daemon=True) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise SnapshotError(str(errors[0]))
    return rows, not skipped[0] and q.empty()


def _seek(sql_one: str, base: int, hi: int):  # type: ignore[no-untyped-def]
    def fn(conn, syms):  # type: ignore[no-untyped-def]
        sql = " UNION ALL ".join([sql_one] * len(syms))
        params = [v for s in syms for v in (s, base, hi)]
        return it._select(conn, sql, params)
    return fn


def _daily(d0: int):  # type: ignore[no-untyped-def]
    def fn(conn, syms):  # type: ignore[no-untyped-def]
        ph = ",".join(["%s"] * len(syms))
        return it._select(conn, f"SELECT symbol, high, low, volume FROM bars_1d WHERE symbol IN ({ph}) "
                                f"AND ts>=%s AND ts<%s", [*syms, d0, d0 + 86400])
    return fn


def compute_snapshot(settings: Settings, prev_state: dict | None = None, *, now_ts: int | None = None,
                     workers: int = 2, static_budget: float = 90.0) -> dict[str, Any]:
    """NAS 에서 장중 요약을 계산한다. 반환: payload(공개용), state(워커용), trade_date, as_of_ts, elapsed_ms."""
    t0 = time.perf_counter()
    now_ts = int(time.time()) if now_ts is None else now_ts
    st = settings.model_copy(update={"market_mysql_read_timeout": settings.market_mysql_summary_read_timeout})
    try:
        conn = it._connect(st)
    except it.IntradayUnavailable as e:
        raise SnapshotError(str(e)) from None
    try:
        uni = it._select(conn, "SELECT symbol, name, sectors FROM universe")
        names = {r[0]: (r[1], it._sectors(r[2])) for r in uni}
        syms = sorted(names)
        if not syms:
            raise SnapshotError("관심 종목(universe)이 비어 있습니다.")
        latest = []
        for ref in REF_SYMBOLS:
            r = it._select(conn, "SELECT MAX(ts) FROM bars_1m WHERE symbol=%s", (ref,))
            if r and r[0][0] is not None:
                latest.append(int(r[0][0]))
        if not latest:
            raise SnapshotError("분봉 데이터가 없습니다.")
        d0 = it.day_start(max(latest))
        p0 = None
        for ref in REF_SYMBOLS:
            r = it._select(conn, "SELECT MAX(ts) FROM bars_1m WHERE symbol=%s AND ts < %s", (ref, d0))
            if r and r[0][0] is not None:
                p0 = it.day_start(int(r[0][0]))
                break
    except it.IntradayUnavailable as e:
        raise SnapshotError(str(e)) from None
    finally:
        conn.close()
    trade_date = datetime.fromtimestamp(d0, it.KST).date().isoformat()

    # 동적 값: 종목별 최신 봉, 당일 누적 거래량·고저
    lasts, _ = _run_parallel(st, _chunks(syms, SEEK_CHUNK), _seek(LAST_SQL, d0, d0 + 86400), workers)
    last = {r[0]: (int(r[1]), float(r[2])) for r in lasts}
    day_syms = sorted(last)
    if not day_syms:
        raise SnapshotError("당일 분봉이 없습니다.")
    dailies, _ = _run_parallel(st, _chunks(day_syms, DAILY_CHUNK), _daily(d0), workers)
    agg = {r[0]: (int(r[3] or 0), float(r[1]) if r[1] is not None else None,
                  float(r[2]) if r[2] is not None else None) for r in dailies}

    # 정적 값: 같은 거래일이면 이전 스냅샷 state 재사용
    old = (prev_state or {}).get("s", {}) if (prev_state or {}).get("trade_date") == trade_date else {}
    state: dict[str, list] = {s: list(old[s]) if s in old else [None, None, None, False] for s in day_syms}
    deadline = time.monotonic() + static_budget
    reg_end = d0 + it.REGULAR_CLOSE_BAR
    if p0 is not None:
        # 전 거래일 분봉이 아직 백필되지 않은 종목은 5분에 한 번만 다시 찾는다(NAS 부담 완화)
        retry_missing = not old or (now_ts // 60) % 5 == 0
        need = [s for s in day_syms if state[s][0] is None and (retry_missing or s not in old)]
        rows, _ = _run_parallel(st, _chunks(need, SEEK_CHUNK), _seek(REG_SQL, p0, p0 + it.REGULAR_CLOSE_BAR),
                                workers, deadline)
        for s, _ts, px in rows:
            state[s][0] = float(px)
    if now_ts >= d0 + it.REGULAR_OPEN + 300:
        need = [s for s in day_syms if state[s][1] is None]
        rows, _ = _run_parallel(st, _chunks(need, SEEK_CHUNK), _seek(OPEN_SQL, d0 + it.REGULAR_OPEN, d0 + 86400),
                                workers, deadline)
        for s, _ts, px in rows:
            state[s][1] = float(px)
    # 정규장 종료 후 정규장 마지막 봉 가격(NXT 가격과 구분)
    for s in day_syms:
        if last[s][0] <= reg_end:
            state[s][2], state[s][3] = last[s][1], last[s][0] == reg_end
    if now_ts >= reg_end + 120:
        need = [s for s in day_syms if last[s][0] > reg_end and not state[s][3]]
        rows, _ = _run_parallel(st, _chunks(need, SEEK_CHUNK), _seek(REG_SQL, d0, reg_end), workers, deadline)
        final = now_ts >= reg_end + 600
        for s, _ts, px in rows:
            state[s][2], state[s][3] = float(px), final

    items = []
    for s in day_syms:
        name, sectors = names[s]
        last_ts, last_px = last[s]
        pc, opn, reg, _rf = state[s]
        vol, hi, lo = agg.get(s, (0, None, None))
        price = reg if reg is not None else last_px
        items.append({
            "code": s, "name": name, "sectors": sectors, "last": last_px, "last_at": it.kst_iso(last_ts),
            "regular_price": reg, "open": opn, "prev_close": pc,
            "change_rate": it._rate(price, pc), "change_from_open": it._rate(price, opn),
            "last_vs_prev_close": it._rate(last_px, pc), "volume": vol, "high": hi, "low": lo,
        })
    ranked = [x for x in items if x["change_rate"] is not None]
    as_of_ts = max(v[0] for v in last.values())
    # 장중·장 마감 이야기(AI)용 전 종목 압축 행과 업종 집계. 공개 API 에는 내보내지 않는다(read_summary).
    compact = [[x["code"], x["change_rate"], x["regular_price"] if x["regular_price"] is not None else x["last"],
               x["volume"], x["prev_close"]] for x in items]
    payload = {
        "available": True, "source": it.SOURCE_LABEL, "dataset": it.DS_MINUTE, "trade_date": trade_date,
        "as_of": it.kst_iso(as_of_ts), "universe_count": len(syms), "stocks": len(items), "note": NOTE,
        "top_gainers": sorted(ranked, key=lambda x: x["change_rate"], reverse=True)[:TOP_N],
        "top_losers": sorted(ranked, key=lambda x: x["change_rate"])[:TOP_N],
        "top_volume": sorted(items, key=lambda x: x["volume"], reverse=True)[:TOP_N],
        "breadth": {"up": sum(1 for x in ranked if x["change_rate"] > 0),
                    "down": sum(1 for x in ranked if x["change_rate"] < 0),
                    "flat": sum(1 for x in ranked if x["change_rate"] == 0)},
        "ranked": len(ranked),
        "rows": compact, "sector_stats": sector_stats(ranked),
    }
    payload["rank_ready"] = len(ranked)
    return {"payload": payload, "state": {"trade_date": trade_date, "s": state}, "trade_date": trade_date,
            "as_of_ts": as_of_ts, "elapsed_ms": round((time.perf_counter() - t0) * 1000)}


def sector_stats(ranked: list[dict[str, Any]], min_count: int = 5) -> list[dict[str, Any]]:
    """universe 업종(섹터)별 등락 집계. 등락률이 있는 종목만, min_count 종목 이상인 업종만. 평균 등락률 내림차순."""
    acc: dict[str, list[float]] = {}
    for x in ranked:
        for sec in x.get("sectors") or []:
            acc.setdefault(sec, []).append(x["change_rate"])
    out = [{"name": k, "count": len(v), "up": sum(1 for r in v if r > 0), "down": sum(1 for r in v if r < 0),
            "avg_rate": round(sum(v) / len(v), 2)} for k, v in acc.items() if len(v) >= min_count]
    return sorted(out, key=lambda x: x["avg_rate"], reverse=True)


# ── 저장·조회 ──────────────────────────────────────────────────
def load_state(db: Session) -> dict | None:
    return db.scalar(select(IntradaySnapshot.state).where(IntradaySnapshot.id == 1))


PREV_ID = 2  # 직전 거래일의 마지막 스냅샷(다음 날 장 시작 전에도 그 날 마감 잠정값을 보여 주려고 남긴다)
SNAP_COLS = ("trade_date", "as_of", "computed_at", "elapsed_ms", "payload", "state", "last_error", "error_at")


def save_snapshot(db: Session, result: dict[str, Any], now: datetime) -> None:
    """최신 스냅샷(id=1)을 갱신한다. 거래일이 바뀌면 그 전 거래일의 마지막 스냅샷을 id=2 에 옮겨 둔다."""
    vals = {
        "trade_date": datetime.fromisoformat(result["trade_date"]).date(),
        "as_of": datetime.fromtimestamp(result["as_of_ts"], it.KST), "computed_at": now,
        "elapsed_ms": result["elapsed_ms"], "payload": result["payload"], "state": result["state"],
        "last_error": None, "error_at": None,
    }
    old = db.get(IntradaySnapshot, 1)
    if old is not None and old.trade_date != vals["trade_date"] and old.payload.get("rows"):
        keep = {c: getattr(old, c) for c in SNAP_COLS}
        db.execute(pg_insert(IntradaySnapshot).values(id=PREV_ID, **keep)
                   .on_conflict_do_update(index_elements=["id"], set_=keep))
    stmt = pg_insert(IntradaySnapshot).values(id=1, **vals)
    db.execute(stmt.on_conflict_do_update(index_elements=["id"], set_=vals))
    db.commit()


def save_error(db: Session, message: str, now: datetime) -> None:
    """실패해도 직전 스냅샷(payload)은 그대로 둔다. 스냅샷이 아직 없으면 오류만 기록할 곳이 없으므로 건너뛴다."""
    row = db.get(IntradaySnapshot, 1)
    if row is not None:
        row.last_error, row.error_at = message[:300], now
        db.commit()


def market_window(now: datetime) -> bool:
    """NXT 포함 평일 08:00~20:10 KST."""
    k = now.astimezone(it.KST)
    return k.weekday() < 5 and (8, 0) <= (k.hour, k.minute) < (20, 10)


def _summary_row(db: Session, sid: int):  # type: ignore[no-untyped-def]
    return db.execute(select(IntradaySnapshot.payload, IntradaySnapshot.computed_at, IntradaySnapshot.elapsed_ms,
                             IntradaySnapshot.last_error, IntradaySnapshot.error_at)
                      .where(IntradaySnapshot.id == sid)).first()


def read_summary(db: Session, now: datetime, limit: int = 30) -> dict[str, Any]:
    """공개 API 용: 저장된 최신 스냅샷만 읽는다.

    정규장 시작 전(NXT 프리마켓 08:00~09:00)에는 오늘 스냅샷 대신 직전 거래일 마지막 스냅샷을 보여 준다.
    프리마켓 가격으로 계산한 등락률이 '오늘 시장'처럼 보이지 않게 하고, 전날 마감 잠정값을 이어 보여 주려는 것.
    """
    row = _summary_row(db, 1)
    k = now.astimezone(it.KST)
    pre_open = row is not None and row[0].get("trade_date") == k.date().isoformat() and (k.hour, k.minute) < (9, 0)
    if pre_open:
        prev = _summary_row(db, PREV_ID)
        if prev is not None:
            p, c, e = prev[0], prev[1], prev[2]
            out = {key: v for key, v in p.items()
                   if key not in ("top_gainers", "top_losers", "top_volume", "ranked", "rows", "sector_stats")}
            lim = max(1, min(int(limit), TOP_N))
            out |= {"limit": lim, "top_gainers": p["top_gainers"][:lim], "top_losers": p["top_losers"][:lim],
                    "top_volume": p["top_volume"][:lim], "computed_at": c.astimezone(it.KST).isoformat(
                        timespec="seconds"), "age_seconds": max(0, int((now - c).total_seconds())), "stale": False,
                    "elapsed_ms": e, "previous_day": True}
            out["note"] += " 정규장 시작 전이라 직전 거래일 마감 잠정값을 보여 줍니다."
            return out
    if row is None:
        return {"available": False, "note": "장중 요약을 아직 계산하지 못했습니다. 잠시 후 다시 확인해 주세요."}
    payload, computed_at, elapsed_ms, last_error, error_at = row
    limit = max(1, min(int(limit), TOP_N))
    age = max(0, int((now - computed_at).total_seconds()))
    stale = market_window(now) and age > 300
    out = {k: v for k, v in payload.items()
           if k not in ("top_gainers", "top_losers", "top_volume", "ranked", "rows", "sector_stats")}
    out |= {"limit": limit, "top_gainers": payload["top_gainers"][:limit], "top_losers": payload["top_losers"][:limit],
            "top_volume": payload["top_volume"][:limit], "computed_at": computed_at.astimezone(it.KST).isoformat(
                timespec="seconds"), "age_seconds": age, "stale": stale, "elapsed_ms": elapsed_ms}
    if stale:
        out["note"] += " 갱신이 지연되고 있어 마지막으로 계산된 값을 보여 줍니다."
    if last_error and error_at and error_at >= computed_at:
        out["last_error"] = last_error
    return out


def next_delay(now: datetime, elapsed: float, failed: bool) -> float:
    """다음 계산까지 대기(초). 장중 60초 주기(계산 시간 포함), 장외 30분, 실패 시 60초/5분."""
    if market_window(now):
        return max(5.0, 60.0 - elapsed)
    return 300.0 if failed else 1800.0
