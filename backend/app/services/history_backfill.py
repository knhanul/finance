"""과거 분석 이력 일괄 계산(history.backfill).

시세가 저장된 거래일마다 시장 종합 → 주도주 → 테마 온도 → 숨은 상승주를 **오래된 날부터** 계산한다.
'신규 진입·발견' 같은 사건은 직전 계산 결과와 비교해 만들어지므로 날짜 순서가 중요하다.

- 진행 상태는 system_settings['history_backfill'] 에 둔다. 작업 하나가 chunk_days 일씩 처리하고
  다음 묶음 작업을 다시 등록한다(워커 재시작·2시간 정체 재등록에도 cursor 부터 이어진다).
- 하루·단계 단위 오류는 기록하고 넘어간다(전체 중단 없음).
- AI 해설은 만들지 않는다(trigger_ai=False). 과거 해설이 필요하면 별도로 요청한다.
- 마지막에 시장 스냅샷(archive.snapshots)을 전체 재계산한다.

주의(문서화된 한계): 테마 구성 종목과 종목 플래그는 '현재' 상태를 쓰므로 과거 날짜 계산에
사후 정보가 섞일 수 있다. 시세·점수 자체는 그날까지의 데이터만 쓴다.
"""

from __future__ import annotations

import copy
import logging
import uuid
from collections.abc import Callable
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.core.timeutil import now_utc
from app.db.models import (
    DataCollectionJob,
    HiddenScan,
    LeaderRun,
    MarketSnapshot,
    MarketSummary,
    Stock,
    StockPriceDaily,
    StorageObject,
    SystemSetting,
    ThemeScore,
)
from app.services import archive, daily_prices, hidden, leaders, market, theme_scores

log = logging.getLogger(__name__)

KEY = "history_backfill"
JOB_TYPE = "history.backfill"
STEPS: dict[str, Callable[[Session, date], Any]] = {
    "market_summary": lambda s, d: market.compute_market_summary(s, d),
    "leaders": lambda s, d: leaders.compute_leaders(s, d, trigger_ai=False),
    "theme_scores": lambda s, d: theme_scores.compute_theme_scores(s, d),
    "hidden": lambda s, d: hidden.run_scan(s, d, trigger_ai=False),
}
STEP_LABEL = {"market_summary": "시장 종합", "leaders": "주도주", "theme_scores": "테마 온도",
              "hidden": "숨은 상승주", "snapshots": "시장 스냅샷"}
COVERAGE_TABLES = {"market_summary": MarketSummary, "leaders": LeaderRun, "theme_scores": ThemeScore,
                   "hidden": HiddenScan, "snapshots": MarketSnapshot}
MAX_ERRORS = 200
DEFAULT_CHUNK = 20
PRIORITY = 200  # 일상 작업(기본 100)보다 뒤에 실행


class BackfillConflict(Exception):
    pass


def load(session: Session) -> dict[str, Any] | None:
    row = session.get(SystemSetting, KEY)
    return copy.deepcopy(row.value) if row and row.value else None


def _save(session: Session, state: dict[str, Any]) -> None:
    state["updated_at"] = now_utc().isoformat()
    row = session.get(SystemSetting, KEY)
    if row is None:
        session.add(SystemSetting(key=KEY, value=state, description="과거 분석 이력 일괄 계산 진행 상태"))
    else:
        row.value = state
        flag_modified(row, "value")
    session.commit()


def _dates(session: Session, state: dict[str, Any]) -> list[date]:
    return daily_prices.stored_price_dates(session, date.fromisoformat(state["start"]),
                                           date.fromisoformat(state["end"]))


def _remaining(session: Session, state: dict[str, Any]) -> list[date]:
    days = _dates(session, state)
    cur = state.get("cursor")
    return [d for d in days if cur is None or d > date.fromisoformat(cur)]


def _enqueue_next(session: Session, state: dict[str, Any]) -> None:
    from app.jobs import queue

    key = f"{JOB_TYPE}:{state['id']}:{state.get('cursor') or 'start'}"
    queue.enqueue(session, JOB_TYPE, {"run_id": state["id"]}, priority=PRIORITY, dedupe_key=key,
                  created_by=f"history:{state['id']}")


def latest_price_date(session: Session) -> date | None:
    return session.scalar(select(func.max(StockPriceDaily.trade_date)).where(
        StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False)))


def start(session: Session, *, start: date, end: date | None = None, steps: list[str] | None = None,
          chunk_days: int = DEFAULT_CHUNK, snapshots: bool = True, by: str | None = None) -> dict[str, Any]:
    cur = load(session)
    if cur and cur.get("status") in ("running", "paused"):
        raise BackfillConflict("진행 중이거나 일시정지된 일괄 계산이 있습니다. 먼저 재개하거나 취소하세요.")
    end = end or latest_price_date(session)
    if end is None:
        raise LookupError("저장된 공공데이터 시세가 없습니다")
    if start > end:
        raise ValueError("start 가 end 보다 늦습니다")
    steps = steps or list(STEPS)
    bad = [s for s in steps if s not in STEPS]
    if bad:
        raise ValueError(f"알 수 없는 단계: {', '.join(bad)}")
    steps = [s for s in STEPS if s in steps]  # 의존 순서 고정
    if not 1 <= chunk_days <= 250:
        raise ValueError("chunk_days 는 1~250")
    state: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12], "status": "running", "start": start.isoformat(), "end": end.isoformat(),
        "steps": steps, "snapshots": snapshots, "chunk_days": chunk_days, "cursor": None, "done": 0,
        "total": 0, "errors": [], "error_count": 0, "step_seconds": {s: 0.0 for s in steps},
        "started_at": now_utc().isoformat(), "finished_at": None, "requested_by": by, "final": None,
    }
    state["total"] = len(_dates(session, state))
    if state["total"] == 0:
        raise LookupError(f"{start}~{end} 사이에 저장된 시세일이 없습니다")
    _save(session, state)
    _enqueue_next(session, state)
    return state


def set_status(session: Session, action: str) -> dict[str, Any]:
    state = load(session)
    if not state:
        raise LookupError("일괄 계산 기록이 없습니다")
    st = state.get("status")
    if action == "pause":
        if st != "running":
            raise BackfillConflict("실행 중일 때만 일시정지할 수 있습니다")
        state["status"] = "paused"
    elif action == "resume":
        if st not in ("paused", "running", "failed"):
            raise BackfillConflict("일시정지·실패 상태에서만 재개할 수 있습니다")
        state["status"] = "running"
        _save(session, state)
        _enqueue_next(session, state)  # 이미 대기 중인 같은 묶음이 있으면 중복 등록되지 않는다
        return state
    elif action == "cancel":
        if st not in ("running", "paused", "failed"):
            raise BackfillConflict("이미 끝난 일괄 계산입니다")
        state["status"] = "cancelled"
        state["finished_at"] = now_utc().isoformat()
    else:
        raise ValueError(f"알 수 없는 동작: {action}")
    _save(session, state)
    return state


def _record_error(state: dict[str, Any], d: date | None, step: str, e: Exception) -> None:
    state["error_count"] = int(state.get("error_count") or 0) + 1
    errs = state.setdefault("errors", [])
    if len(errs) < MAX_ERRORS:
        errs.append({"date": d.isoformat() if d else None, "step": step,
                     "error": f"{type(e).__name__}: {str(e)[:200]}"})


def run_chunk(session: Session, run_id: str, *, clock: Callable[[], float] | None = None) -> dict[str, Any]:
    """cursor 다음 날부터 chunk_days 일을 계산한다. 남으면 다음 묶음 작업을 등록한다."""
    import time

    tick = clock or time.monotonic
    state = load(session)
    if not state or state.get("id") != run_id:
        return {"skipped": "다른 일괄 계산이 진행 중이거나 기록이 없습니다", "run_id": run_id}
    if state.get("status") != "running":
        return {"skipped": f"상태 {state.get('status')}", "run_id": run_id}
    todo = _remaining(session, state)
    processed = 0
    for d in todo[: int(state.get("chunk_days") or DEFAULT_CHUNK)]:
        fresh = load(session)  # 일시정지·취소를 날짜 경계에서 반영
        if not fresh or fresh.get("id") != run_id or fresh.get("status") != "running":
            return {"stopped": (fresh or {}).get("status"), "processed": processed, "run_id": run_id}
        for step in state["steps"]:
            t0 = tick()
            try:
                STEPS[step](session, d)
            except Exception as e:  # noqa: BLE001 — 하루·단계 오류는 기록하고 계속한다
                session.rollback()
                log.warning("이력 계산 실패 %s %s: %s", d, step, type(e).__name__)
                _record_error(state, d, step, e)
            state["step_seconds"][step] = round(state["step_seconds"].get(step, 0.0) + tick() - t0, 2)
        state["cursor"] = d.isoformat()
        state["done"] = int(state.get("done") or 0) + 1
        processed += 1
        latest = load(session)  # 계산 중에 들어온 일시정지·취소를 덮어쓰지 않는다
        if latest and latest.get("id") == run_id and latest.get("status") != "running":
            state["status"], state["finished_at"] = latest["status"], latest.get("finished_at")
            _save(session, state)
            return {"stopped": state["status"], "processed": processed, "run_id": run_id}
        _save(session, state)
    if len(todo) > processed:
        _enqueue_next(session, state)
        return {"processed": processed, "remaining": len(todo) - processed, "run_id": run_id}
    if state.get("snapshots"):
        t0 = tick()
        try:
            state["final"] = {"snapshots": archive.compute_snapshots(session)}
        except Exception as e:  # noqa: BLE001
            session.rollback()
            _record_error(state, None, "snapshots", e)
        state["step_seconds"]["snapshots"] = round(tick() - t0, 2)
    state["status"] = "completed"
    state["finished_at"] = now_utc().isoformat()
    _save(session, state)
    return {"processed": processed, "remaining": 0, "completed": True, "run_id": run_id}


def coverage(session: Session, start: date | None = None, end: date | None = None) -> dict[str, Any]:
    """단계별 계산 결과가 있는 날짜 수 vs 시세 저장일 수."""
    price_q = select(func.min(StockPriceDaily.trade_date), func.max(StockPriceDaily.trade_date),
                     func.count(func.distinct(StockPriceDaily.trade_date))).where(
        StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False))
    if start:
        price_q = price_q.where(StockPriceDaily.trade_date >= start)
    if end:
        price_q = price_q.where(StockPriceDaily.trade_date <= end)
    pmin, pmax, pdays = session.execute(price_q).one()
    out: dict[str, Any] = {"prices": {"first": pmin.isoformat() if pmin else None,
                                      "last": pmax.isoformat() if pmax else None, "days": pdays or 0},
                           "steps": []}
    for step, model in COVERAGE_TABLES.items():
        col = model.trade_date
        q = select(func.min(col), func.max(col), func.count(func.distinct(col)))
        if start:
            q = q.where(col >= start)
        if end:
            q = q.where(col <= end)
        lo, hi, n = session.execute(q).one()
        out["steps"].append({"step": step, "label": STEP_LABEL[step], "first": lo.isoformat() if lo else None,
                             "last": hi.isoformat() if hi else None, "days": n or 0})
    return out


def status(session: Session) -> dict[str, Any]:
    state = load(session)
    active = None
    if state:
        job = session.scalar(select(DataCollectionJob).where(
            DataCollectionJob.job_type == JOB_TYPE, DataCollectionJob.status.in_(("queued", "running")))
            .order_by(DataCollectionJob.id.desc()).limit(1))
        if job:
            active = {"id": job.id, "status": job.status}
    raw_lo, raw_hi, raw_n = session.execute(select(
        func.min(StorageObject.as_of), func.max(StorageObject.as_of), func.count(func.distinct(StorageObject.as_of)))
        .where(StorageObject.provider_code == "public_data", StorageObject.dataset == "stock_price_info")).one()
    unconfirmed = session.scalar(select(func.count()).select_from(Stock).where(Stock.status == "unconfirmed")) or 0
    reprocess_job = session.scalar(select(DataCollectionJob).where(
        DataCollectionJob.job_type == "reprocess.public_prices",
        DataCollectionJob.status.in_(("queued", "running"))).order_by(DataCollectionJob.id.desc()).limit(1))
    return {"run": state, "active_job": active, "coverage": coverage(session),
            "raw_prices": {"first": raw_lo.isoformat() if raw_lo else None,
                           "last": raw_hi.isoformat() if raw_hi else None, "days": raw_n or 0},
            "unconfirmed_stocks": unconfirmed,
            "reprocess_job": {"id": reprocess_job.id, "status": reprocess_job.status} if reprocess_job else None,
            "steps": [{"step": s, "label": STEP_LABEL[s]} for s in STEPS]}
