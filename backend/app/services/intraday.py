"""장중 분봉(토스) 조회: NAS MySQL `nuni_market` 을 **읽기 전용**으로 읽는다.

- 수집은 OVH 의 nuni-trade(토스증권 Open API, 조회 전용)가 NAS `bars_1m` 에 적재한다. 이 모듈은 쓰지 않는다.
- 연결마다 `SET SESSION TRANSACTION READ ONLY` 를 걸고, SELECT 문만 실행한다(그 밖의 문장은 거부).
- 모든 조회는 PK (symbol, ts) 인덱스를 타는 범위/그룹 조회만 쓴다. 전체 COUNT·풀스캔 없음.
- 연결 실패·미설정이면 IntradayUnavailable 을 던지고, API 는 {"available": false} 로 응답한다(다른 기능 영향 없음).
- ts 는 봉 시작 시각(UTC epoch 초). 화면 시각은 KST(UTC+9). 토스 1분봉은 NXT(08:00~20:00)를 포함하며,
  정규장 종가는 15:31 KST 봉(종가 단일가)이다.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from app.core.config import Settings

log = logging.getLogger(__name__)

PROVIDER = "toss"
DATASET = "minute_bars"
DS_MINUTE = f"{PROVIDER}/{DATASET}"
SOURCE_LABEL = "토스증권 Open API 1분봉 (nuni-trade 수집, NAS nuni_market)"
KST = timezone(timedelta(hours=9))
REF_SYMBOL = "005930"
INTERVALS = (1, 5, 15, 30)
CODE_RE = re.compile(r"^[0-9A-Z]{6}$")
REGULAR_OPEN = 9 * 3600            # 09:00 KST
REGULAR_CLOSE_BAR = 15 * 3600 + 31 * 60  # 15:31 KST 봉 = 정규장 종가 단일가


class IntradayUnavailable(RuntimeError):
    """NAS 분봉 저장소를 쓸 수 없음(미설정·연결 실패·조회 실패). 메시지에 비밀값을 넣지 않는다."""


# ── 연결 (읽기 전용) ───────────────────────────────────────────
def configured(settings: Settings) -> bool:
    return bool(settings.market_mysql_host and settings.market_mysql_user and settings.market_mysql_password)


def _connect(settings: Settings):  # type: ignore[no-untyped-def]
    if not configured(settings):
        raise IntradayUnavailable("분봉 저장소(MARKET_MYSQL_*)가 설정되지 않았습니다")
    import pymysql

    try:
        conn = pymysql.connect(
            host=settings.market_mysql_host, port=settings.market_mysql_port,
            user=settings.market_mysql_user,
            password=settings.market_mysql_password.get_secret_value(),  # type: ignore[union-attr]
            database=settings.market_mysql_db, charset="utf8mb4", autocommit=True,
            connect_timeout=settings.market_mysql_connect_timeout,
            read_timeout=settings.market_mysql_read_timeout, write_timeout=settings.market_mysql_read_timeout,
        )
    except Exception as e:  # noqa: BLE001
        raise IntradayUnavailable(f"분봉 저장소 연결 실패({type(e).__name__})") from None
    try:
        with conn.cursor() as cur:
            cur.execute("SET SESSION TRANSACTION READ ONLY")
    except Exception as e:  # noqa: BLE001
        conn.close()
        raise IntradayUnavailable(f"읽기 전용 세션 설정 실패({type(e).__name__})") from None
    return conn


def _select(conn, sql: str, params: tuple | list = ()) -> list[tuple]:  # type: ignore[no-untyped-def]
    """SELECT 만 실행한다. 다른 문장은 코드 실수라도 NAS 로 보내지 않는다."""
    low = sql.lstrip().lower()
    if not (low.startswith("select") or low.startswith("(select")) or ";" in sql:
        raise ValueError("읽기 전용: SELECT 문만 허용")
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return list(cur.fetchall())
    except Exception as e:  # noqa: BLE001
        raise IntradayUnavailable(f"분봉 조회 실패({type(e).__name__})") from None


# ── 짧은 메모리 캐시 ───────────────────────────────────────────
_cache: dict[tuple, tuple[float, Any]] = {}
_lock = threading.Lock()


def _cached(key: tuple, ttl: float, fn):  # type: ignore[no-untyped-def]
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
    value = fn()
    with _lock:
        _cache[key] = (now + ttl, value)
        if len(_cache) > 512:
            for k in [k for k, (exp, _) in _cache.items() if exp <= now]:
                _cache.pop(k, None)
    return value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


# ── 시간 도우미 ────────────────────────────────────────────────
def kst_iso(ts: int | None) -> str | None:
    return datetime.fromtimestamp(int(ts), KST).isoformat(timespec="minutes") if ts is not None else None


def day_start(ts: int) -> int:
    """ts 가 속한 KST 날짜의 00:00(KST) epoch 초."""
    return (int(ts) + 9 * 3600) // 86400 * 86400 - 9 * 3600


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def _rate(now: float | None, base: float | None) -> float | None:
    return round((now / base - 1) * 100, 3) if now is not None and base else None


# ── 집계 (순수 함수) ───────────────────────────────────────────
def aggregate_bars(rows: list[tuple], interval_min: int) -> list[dict[str, Any]]:
    """(ts, open, high, low, close, volume) 1분봉 → interval_min 분봉. 버킷 시작 시각 기준(KST 자정 정렬)."""
    if interval_min not in INTERVALS:
        raise ValueError("interval 은 1, 5, 15, 30 중 하나")
    step = interval_min * 60
    out: list[dict[str, Any]] = []
    for ts, o, h, lo, c, v in sorted(rows, key=lambda r: int(r[0])):
        ts = int(ts)
        b = ts - (ts - day_start(ts)) % step
        if out and out[-1]["ts"] == b:
            cur = out[-1]
            cur["high"] = max(cur["high"], float(h))
            cur["low"] = min(cur["low"], float(lo))
            cur["close"] = float(c)
            cur["volume"] += int(v)
        else:
            out.append({"ts": b, "open": float(o), "high": float(h), "low": float(lo), "close": float(c),
                        "volume": int(v)})
    for x in out:
        x["time"] = kst_iso(x["ts"])
    return out


# ── 조회 ──────────────────────────────────────────────────────
def _prev_regular_close(conn, symbol: str, d0: int) -> tuple[int | None, float | None]:  # type: ignore[no-untyped-def]
    """d0(당일 00:00 KST) 이전 마지막 거래일의 정규장 종가(15:31 KST 이하 마지막 봉)."""
    r = _select(conn, "SELECT MAX(ts) FROM bars_1m WHERE symbol=%s AND ts < %s", (symbol, d0))
    if not r or r[0][0] is None:
        return None, None
    p0 = day_start(int(r[0][0]))
    r = _select(conn, "SELECT ts, close FROM bars_1m WHERE symbol=%s AND ts >= %s AND ts <= %s "
                      "ORDER BY ts DESC LIMIT 1", (symbol, p0, p0 + REGULAR_CLOSE_BAR))
    return (int(r[0][0]), float(r[0][1])) if r else (None, None)


def get_intraday_status(settings: Settings) -> dict[str, Any]:
    """관리자용: 설정·연결 여부, universe 종목 수, 대표 종목 최신 분봉 시각, 응답 시간."""
    out: dict[str, Any] = {"configured": configured(settings), "connected": False, "dataset": DS_MINUTE,
                           "source": SOURCE_LABEL, "universe_count": None, "ref_symbol": REF_SYMBOL,
                           "latest_bar_at": None, "elapsed_ms": None, "error": None}
    t = time.perf_counter()
    try:
        conn = _connect(settings)
    except IntradayUnavailable as e:
        out["error"] = str(e)
        return out
    try:
        out["connected"] = True
        out["universe_count"] = int(_select(conn, "SELECT COUNT(*) FROM universe")[0][0])  # 소형 표(약 250행)
        mx = _select(conn, "SELECT MAX(ts) FROM bars_1m WHERE symbol=%s", (REF_SYMBOL,))[0][0]
        out["latest_bar_at"] = kst_iso(mx)
    except IntradayUnavailable as e:
        out["error"] = str(e)
    finally:
        conn.close()
        out["elapsed_ms"] = round((time.perf_counter() - t) * 1000)
    return out


def _sectors(v: Any) -> list[str]:
    if not v:
        return []
    s = str(v).strip()
    if s.startswith("["):
        import json

        try:
            return [str(x) for x in json.loads(s)]
        except ValueError:
            pass
    return [x.strip() for x in s.split(",") if x.strip()]


def get_intraday_summary(db, limit: int = 30) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    """장중 요약: intraday 워커가 저장한 최신 스냅샷만 읽는다(공개 요청이 NAS 를 직접 치지 않는다)."""
    from app.services import intraday_snapshot as snap

    return snap.read_summary(db, now_utc(), limit)


def _load_bars(settings: Settings, code: str) -> dict[str, Any]:
    conn = _connect(settings)
    try:
        r = _select(conn, "SELECT MAX(ts) FROM bars_1m WHERE symbol=%s", (code,))
        if not r or r[0][0] is None:
            return {"available": False, "code": code, "note": "이 종목의 분봉이 없습니다(수집 대상 아님)."}
        mx = int(r[0][0])
        d0 = day_start(mx)
        rows = _select(conn, "SELECT ts, open, high, low, close, volume FROM bars_1m "
                             "WHERE symbol=%s AND ts >= %s AND ts < %s ORDER BY ts", (code, d0, d0 + 86400))
        name = _select(conn, "SELECT name FROM universe WHERE symbol=%s", (code,))
        _, pc = _prev_regular_close(conn, code, d0)
    finally:
        conn.close()
    return {"available": True, "code": code, "name": name[0][0] if name else None, "rows": rows,
            "trade_date": datetime.fromtimestamp(d0, KST).date().isoformat(), "prev_close": pc, "d0": d0}


def get_stock_intraday_bars(settings: Settings, code: str, interval_min: int = 5, limit: int = 120) -> dict[str, Any]:
    """종목의 최근 거래일 분봉을 interval_min(1/5/15/30) 분으로 묶어 최근 limit 개를 돌려준다."""
    code = code.strip().upper()
    if not CODE_RE.match(code):
        raise ValueError("종목코드 형식이 아닙니다")
    if interval_min not in INTERVALS:
        raise ValueError("interval 은 1, 5, 15, 30 중 하나")
    limit = max(1, min(int(limit), 800))
    try:
        base = _cached(("bars", code), settings.market_mysql_cache_seconds, lambda: _load_bars(settings, code))
    except IntradayUnavailable as e:
        return {"available": False, "code": code, "note": str(e)}
    if not base.get("available"):
        return base
    rows = base["rows"]
    bars = aggregate_bars(rows, interval_min)
    d0 = base["d0"]
    reg = [r for r in rows if d0 + REGULAR_OPEN <= int(r[0]) <= d0 + REGULAR_CLOSE_BAR]
    last = float(rows[-1][4]) if rows else None
    reg_price = float(reg[-1][4]) if reg else None
    opn = float(reg[0][1]) if reg else None
    pc = base["prev_close"]
    price = reg_price if reg_price is not None else last
    return {
        "available": True, "code": code, "name": base["name"], "source": SOURCE_LABEL, "dataset": DS_MINUTE,
        "trade_date": base["trade_date"], "interval": interval_min,
        "summary": {"last": last, "last_at": kst_iso(int(rows[-1][0])) if rows else None, "regular_price": reg_price,
                    "open": opn, "prev_close": pc, "change_rate": _rate(price, pc),
                    "change_from_open": _rate(price, opn),
                    "high": max(float(r[2]) for r in rows) if rows else None,
                    "low": min(float(r[3]) for r in rows) if rows else None,
                    "volume": sum(int(r[5]) for r in rows)},
        "bars": bars[-limit:], "total_bars": len(bars),
        "note": "토스 1분봉은 NXT(08:00~20:00)를 포함합니다. 등락률은 전 거래일 정규장 종가 대비 정규장 가격 기준.",
    }


def now_utc() -> datetime:
    return datetime.now(UTC)
