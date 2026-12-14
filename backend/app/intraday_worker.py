"""장중 시장 요약 스냅샷 워커: NAS(읽기 전용)에서 주기적으로 요약을 계산해 finance-db 에 저장한다.

장중(평일 08:00~20:10 KST)은 약 1분 주기(계산 시간 포함), 장외는 30분 주기. 실패하면 직전 스냅샷을 유지한다.
INTRADAY_SNAPSHOT_ENABLED=false 로 끌 수 있다. INTRADAY_NAS_WORKERS(기본 2)는 NAS 동시 연결 수.
"""

from __future__ import annotations

import logging
import os
import time

from sqlalchemy import text

from app.core.config import get_settings
from app.core.timeutil import now_kst
from app.db.session import _factory
from app.services import intraday as it
from app.services import intraday_snapshot as snap
from app.services.ops_status import record

log = logging.getLogger(__name__)
LOCK_KEY = 710020


def enabled() -> bool:
    return os.getenv("INTRADAY_SNAPSHOT_ENABLED", "true").lower() == "true"


def cycle(sf) -> tuple[float, bool]:  # type: ignore[no-untyped-def]
    """한 번 계산·저장. (걸린 시간 초, 실패 여부)."""
    settings = get_settings()
    if not it.configured(settings):
        return 0.0, True
    t = time.perf_counter()
    with sf.kw["bind"].connect() as lock_conn:
        if not lock_conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}):
            return 0.0, False
        lock_conn.commit()
        try:
            with sf() as db:
                try:
                    res = snap.compute_snapshot(
                        settings, snap.load_state(db),
                        workers=max(1, min(4, int(os.getenv("INTRADAY_NAS_WORKERS", "2")))))
                    snap.save_snapshot(db, res, now_kst())
                    log.info("intraday snapshot %s as_of=%s stocks=%d compute=%dms", res["trade_date"],
                             res["payload"]["as_of"], res["payload"]["stocks"], res["elapsed_ms"])
                    return time.perf_counter() - t, False
                except snap.SnapshotError as e:
                    db.rollback()
                    snap.save_error(db, str(e), now_kst())
                    log.warning("intraday snapshot failed: %s", e)
                    return time.perf_counter() - t, True
        finally:
            lock_conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            lock_conn.commit()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    factory = _factory()
    while True:
        if not enabled():
            record(factory, "intraday", "off", reason="INTRADAY_SNAPSHOT_ENABLED=false")
            time.sleep(300)
            continue
        try:
            elapsed, failed = cycle(factory)
            record(factory, "intraday", "error" if failed else "ok",
                   error="스냅샷 계산 실패(NAS 미설정·연결 오류 등, 장중 요약 오류 기록 참고)" if failed else None,
                   detail={"elapsed_s": round(elapsed, 1)})
        except Exception as exc:  # noqa: BLE001
            elapsed, failed = 0.0, True
            log.error("intraday cycle: %s", type(exc).__name__)
            record(factory, "intraday", "error", error=type(exc).__name__)
        time.sleep(snap.next_delay(now_kst(), elapsed, failed))
