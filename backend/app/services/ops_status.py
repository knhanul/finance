"""운영 상태: 워커 실행 기록(heartbeat), 기능 설정 값, 기반 데이터 점검.

레이더·실시간·전망·성적표·장중 요약 워커는 .env 설정에 따라 조용히 쉬므로,
'꺼짐(off)'과 '건너뜀(skipped, 이유)'과 '오류(error)'를 관리자 화면에서 구분해 보이게 한다.
오류는 예외 종류와 짧은 메시지만 남긴다(키·토큰·계정 정보 금지).
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.security import mask_text
from app.core.timeutil import now_kst
from app.db.models import SystemSetting

log = logging.getLogger(__name__)

PREFIX = "ops.worker."
# 워커 이름 → (설명, 정상 주기 초). 마지막 기록이 주기의 3배(최소 10분)를 넘으면 '응답 없음'.
WORKERS: dict[str, tuple[str, int]] = {
    "radar": ("레이더(KIS 분봉 1분 수집·탐지·평가)", 60),
    "radar-live": ("실시간 체결·호가(WebSocket)", 300),
    "outlook": ("전망(공시 수집·장전/장후 스냅샷)", 60),
    "prediction": ("예측 성적표 갱신", 600),
    "intraday": ("장중 시장 요약(NAS 분봉)", 60),
}

# 화면에 보여줄 기능 설정(.env). 비밀값은 없다. RADAR_CODES 는 개수만 보여준다.
FLAGS: list[tuple[str, str, str]] = [
    ("RADAR_CODES", "", "레이더 수동 관찰 종목(개수)"),
    ("RADAR_AUTO_DISCOVERY", "false", "레이더 자동 관찰 종목 선정(전일 거래대금 상위)"),
    ("RADAR_MAX_CODES", "30", "레이더 관찰 종목 최대 수"),
    ("RADAR_INTERVAL_SECONDS", "60", "레이더 수집 주기(초)"),
    ("RADAR_WS_ENABLED", "false", "실시간 체결·호가"),
    ("RADAR_WS_MAX_CODES", "10", "실시간 구독 종목 수"),
    ("RADAR_LIVE_DISCOVERY", "false", "실시간 종목 거래량 순위로 선정"),
    ("RADAR_LIVE_ESTIMATES", "false", "외국인·기관 장중 추정 수급 조회"),
    ("RADAR_LIVE_ESTIMATES_PUBLIC", "false", "장중 추정 수급 화면 표시(실제 응답 필드 확인 후)"),
    ("RADAR_LIVE_TELEGRAM", "false", "관심 종목 실시간 텔레그램 알림"),
    ("OUTLOOK_ENABLED", "false", "전망 워커"),
    ("OUTLOOK_DART_ENABLED", "false", "전망용 공시 수집(15분)"),
    ("OUTLOOK_AI_ENABLED", "false", "장전·장후 AI 전망 작업 생성"),
    ("PREDICTION_REPORT_ENABLED", "false", "예측 성적표 자동 갱신(10분)"),
    ("INTRADAY_SNAPSHOT_ENABLED", "true", "장중 시장 요약 워커"),
    ("COLLECTION_SOURCE", "server", "데이터 수집 실행 주체"),
]


def flag(key: str, default: str = "false") -> bool:
    return os.getenv(key, default).lower() == "true"


def flags() -> list[dict[str, Any]]:
    out = []
    for key, default, label in FLAGS:
        raw = os.getenv(key, default)
        if key == "RADAR_CODES":
            value: Any = len([x for x in raw.split(",") if x.strip()])
        elif raw.lower() in ("true", "false"):
            value = raw.lower() == "true"
        else:
            value = raw
        out.append({"key": key, "label": label, "value": value, "default": default == raw})
    return out


def _err(e: BaseException | str) -> str:
    text = e if isinstance(e, str) else f"{type(e).__name__}: {e}"
    return mask_text(str(text))[:300]


def heartbeat(db: Session, worker: str, state: str, *, reason: str | None = None,
              detail: dict[str, Any] | None = None, error: BaseException | str | None = None,
              now: datetime | None = None) -> None:
    """state: ok | idle(장외 등 할 일 없음) | skipped(조건 미충족, reason 필수) | off(설정 꺼짐) | error."""
    now = now or now_kst()
    key = PREFIX + worker
    try:
        row = db.get(SystemSetting, key)
        prev = dict(row.value) if row and row.value else {}
        value = {**prev, "worker": worker, "state": state, "reason": reason, "detail": detail or {},
                 "last_run": now.isoformat()}
        if state in ("ok", "idle"):
            value["last_ok"] = now.isoformat()
        if state == "error":
            value["last_error"] = _err(error or reason or "오류")
            value["last_error_at"] = now.isoformat()
        db.execute(insert(SystemSetting).values(key=key, value=value, description=f"워커 실행 기록: {worker}")
                   .on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_at": func.now()}))
        db.commit()
    except Exception as e:  # noqa: BLE001 — 기록 실패가 워커를 멈추게 하지 않는다
        db.rollback()
        log.warning("heartbeat 기록 실패 %s: %s", worker, type(e).__name__)


SYNC_PREFIX = "ops.sync."
# 하루 1회 동기화 작업 → (설명, 정상 간격 시간). 마지막 성공이 간격을 넘으면 '주의'.
SYNCS: dict[str, tuple[str, int]] = {
    "naver_themes": ("네이버 테마 동기화(themes.naver_sync)", 36),
    "supply_contracts": ("공급계약 공시 관계(relations.contract_sync)", 96),
}


def sync_state(db: Session, name: str, state: str, *, reason: str | None = None,
               detail: dict[str, Any] | None = None, error: BaseException | str | None = None,
               now: datetime | None = None) -> None:
    """수집 작업 결과 기록. state: ok | warning(안전장치 등, '주의') | error."""
    now = now or now_kst()
    key = SYNC_PREFIX + name
    try:
        row = db.get(SystemSetting, key)
        prev = dict(row.value) if row and row.value else {}
        value = {**prev, "name": name, "state": state, "reason": _err(reason) if reason else None,
                 "detail": detail or {}, "last_run": now.isoformat()}
        if state == "ok":
            value["last_ok"] = now.isoformat()
        if state in ("warning", "error"):
            value["last_error"] = _err(error or reason or state)
            value["last_error_at"] = now.isoformat()
        db.execute(insert(SystemSetting).values(key=key, value=value, description=f"수집 작업 결과: {name}")
                   .on_conflict_do_update(index_elements=["key"], set_={"value": value, "updated_at": func.now()}))
        db.commit()
    except Exception as e:  # noqa: BLE001 — 기록 실패가 작업을 멈추게 하지 않는다
        db.rollback()
        log.warning("sync 상태 기록 실패 %s: %s", name, type(e).__name__)


def sync_checks(db: Session, now: datetime) -> list[dict[str, Any]]:
    rows = {r.key[len(SYNC_PREFIX):]: r.value for r in db.scalars(select(SystemSetting).where(
        SystemSetting.key.like(SYNC_PREFIX + "%")))}
    out = []
    for name, (label, hours) in SYNCS.items():
        v = dict(rows.get(name) or {})
        if not v:
            out.append(_check(f"sync_{name}", label, "off", "아직 실행 기록 없음",
                              "n8n 일정 등록 또는 관리자 「작업 → 새 작업」으로 실행"))
            continue
        last_ok = datetime.fromisoformat(v["last_ok"]) if v.get("last_ok") else None
        late = last_ok is None or now - last_ok > timedelta(hours=hours)
        state = v.get("state")
        if state == "warning":
            out.append(_check(f"sync_{name}", label, "warning",
                              f"주의 — {v.get('reason') or v.get('last_error')} ({v.get('last_run')})",
                              "직전 데이터는 그대로입니다. 출처 페이지·응답을 확인한 뒤 다시 실행"))
        elif state == "error":
            out.append(_check(f"sync_{name}", label, "error",
                              f"실패 — {v.get('last_error')} ({v.get('last_run')})", "작업 기록의 오류 확인 후 재실행"))
        else:
            detail = ", ".join(f"{k} {val}" for k, val in (v.get("detail") or {}).items())
            out.append(_check(f"sync_{name}", label, "warning" if late else "ok",
                              f"마지막 성공 {v.get('last_ok')}" + (f" · {detail}" if detail else ""),
                              "정해진 일정에 실행되는지 확인" if late else None))
    return out


def record(sf, worker: str, state: str, **kw: Any) -> None:  # type: ignore[no-untyped-def]
    with sf() as db:
        heartbeat(db, worker, state, **kw)


def workers(db: Session, now: datetime) -> list[dict[str, Any]]:
    rows = {r.key[len(PREFIX):]: r.value for r in db.scalars(select(SystemSetting).where(
        SystemSetting.key.like(PREFIX + "%")))}
    out = []
    for name, (label, interval) in WORKERS.items():
        v = dict(rows.get(name) or {})
        last = datetime.fromisoformat(v["last_run"]) if v.get("last_run") else None
        limit = timedelta(seconds=max(600, interval * 3))
        stale = last is None or now - last > limit
        out.append({"worker": name, "label": label, "interval_s": interval, **v,
                    "stale": stale, "state": "no_record" if last is None else ("stale" if stale else v.get("state"))})
    return out


def _check(cid: str, label: str, status: str, message: str, fix: str | None = None) -> dict[str, Any]:
    return {"id": cid, "label": label, "status": status, "message": message, "fix": fix}


def checks(db: Session, now: datetime) -> list[dict[str, Any]]:
    """기반 데이터·권한 점검. status: ok | warning | error | off."""
    from sqlalchemy import text

    from app.db.models import (
        AiJob,
        AiStory,
        BusinessReport,
        CompanyRelationship,
        MarketCalendar,
        OutlookDisclosure,
        OutlookSnapshot,
        RadarBar,
        Stock,
        StockPriceDaily,
        ThemeStock,
    )
    from app.services import radar
    from app.services.outlook import DS_DART, allowed
    from app.services.prediction import REPORT_KEY

    out: list[dict[str, Any]] = []
    weekday = now.weekday() < 5

    cal = db.get(MarketCalendar, (now.date(), "KRX"))
    if cal is None:
        out.append(_check("calendar", "오늘 거래일 달력", "error" if weekday else "warning",
                          "오늘 날짜가 거래일 달력에 없습니다. 레이더·실시간·전망이 오늘을 거래일로 인식하지 못합니다.",
                          "kis.holidays 작업(실전 키)을 실행하거나 n8n 일정에 넣으세요."))
    else:
        out.append(_check("calendar", "오늘 거래일 달력", "ok", "개장일" if cal.is_open else "휴장일"))

    ok = radar.permitted(db)
    out.append(_check("kis_license", "KIS 국내 시세 권한", "ok" if ok else "error",
                      "개인이용·가공·장기저장 허용" if ok else "kis/domestic_quotes 권한이 모두 허용이 아닙니다.",
                      None if ok else "관리자 「데이터 이용 권한」에서 확인 후 설정"))

    latest = db.scalar(select(func.max(StockPriceDaily.trade_date)).where(
        StockPriceDaily.provider_code == "public_data", StockPriceDaily.adjusted.is_(False)))
    lag = None
    if latest:
        lag = db.scalar(select(func.count()).select_from(MarketCalendar).where(
            MarketCalendar.market == "KRX", MarketCalendar.is_open.is_(True),
            MarketCalendar.trade_date > latest, MarketCalendar.trade_date < now.date())) or 0
    late = latest is None or (lag or 0) >= 2
    out.append(_check("public_prices", "공공데이터 일봉 최신일",
                      "error" if latest is None else ("warning" if late else "ok"),
                      f"{latest} (오늘 이전 거래일 중 {lag}일 늦음)" if latest else "저장된 시세 없음",
                      "public_data.daily_prices 수집 확인(D+1 오후 갱신)" if late else None))

    n_stock = db.scalar(select(func.count()).select_from(Stock).where(
        Stock.status == "listed", Stock.security_type == "stock")) or 0
    out.append(_check("security_type", "종목 유형(주권) 정보", "ok" if n_stock else "error",
                      f"상장 주권 {n_stock:,}종목" if n_stock
                      else "주권으로 분류된 종목이 없어 레이더·전망 대상이 0입니다.",
                      None if n_stock else "kis.master_sync 실행"))

    uni = radar.universe(db, now)
    out.append(_check("radar_universe", "레이더 관찰 종목", "ok" if uni else "error",
                      f"{len(uni)}종목" if uni else "0종목 — " + radar.universe_reason(db, now),
                      None if uni else "RADAR_AUTO_DISCOVERY=true(전일 거래대금 상위) 또는 RADAR_CODES 지정"))
    last_bar = db.scalar(select(func.max(RadarBar.collected_at)))
    out.append(_check("radar_bars", "레이더 분봉 마지막 수집", "ok" if last_bar else "warning",
                      last_bar.isoformat() if last_bar else "수집 기록 없음"))

    live = db.execute(text("SELECT max(at) FROM radar_live_latest WHERE kind IN ('trade','quote')")).scalar()
    ws_on = flag("RADAR_WS_ENABLED")
    out.append(_check("live", "실시간 체결·호가 마지막 수신",
                      "off" if not ws_on else ("ok" if live else "warning"),
                      live.isoformat() if live else ("수신 기록 없음" if ws_on else "RADAR_WS_ENABLED=false")))

    links = db.scalar(select(func.count()).select_from(ThemeStock).where(ThemeStock.status == "active")) or 0
    reports = db.scalar(select(func.count()).select_from(BusinessReport)) or 0
    out.append(_check("themes", "테마-종목 연결", "ok" if links else "warning",
                      f"활성 연결 {links:,}건 · 사업보고서 {reports:,}건" if links else
                      f"활성 연결 0건(사업보고서 {reports:,}건) — 테마 온도·테마 순환·후발 수혜가 비어 있습니다.",
                      None if links else "themes.naver_sync(네이버 테마) → themes.scores"))
    rel = db.scalar(select(func.count()).select_from(CompanyRelationship).where(
        CompanyRelationship.status == "active")) or 0
    out.append(_check("relations", "승인된 기업 관계", "ok" if rel else "warning", f"{rel:,}건",
                      None if rel else "relations.contract_sync(공급계약 공시) 실행 후 「기업 관계」에서 승인"))
    out.extend(sync_checks(db, now))

    snap = db.scalar(select(OutlookSnapshot).order_by(OutlookSnapshot.generated_at.desc()).limit(1))
    out.append(_check("outlook", "전망 스냅샷", "off" if not flag("OUTLOOK_ENABLED") else ("ok" if snap else "warning"),
                      (f"최근 {snap.target_date} {snap.phase} · {snap.generated_at.isoformat()}" if snap else
                       ("OUTLOOK_ENABLED=false" if not flag("OUTLOOK_ENABLED") else
                        "아직 없음 — 거래일 06~09시·18시 이후에 만들어집니다. 이유는 워커 상태의 outlook 참고"))))
    disc = db.scalar(select(func.max(OutlookDisclosure.observed_at)))
    out.append(_check("disclosures", "공시 마지막 수집",
                      "off" if not flag("OUTLOOK_DART_ENABLED") else ("ok" if disc else "warning"),
                      disc.isoformat() if disc else "수집 기록 없음",
                      None if allowed(db, DS_DART) else "dart/disclosure_list 권한 확인"))

    rep = db.get(SystemSetting, REPORT_KEY)
    as_of = datetime.fromisoformat(rep.value["as_of"]) if rep and rep.value else None
    stale = as_of is None or now - as_of > timedelta(minutes=20)
    out.append(_check("scorecard", "예측 성적표 갱신",
                      "off" if not flag("PREDICTION_REPORT_ENABLED") else ("warning" if stale else "ok"),
                      as_of.isoformat() if as_of else "갱신 기록 없음",
                      "PREDICTION_REPORT_ENABLED=true" if not flag("PREDICTION_REPORT_ENABLED") else None))

    queued = db.scalar(select(func.count()).select_from(AiJob).where(AiJob.status.in_(("queued", "leased")))) or 0
    drafts = db.scalar(select(func.count()).select_from(AiStory).where(AiStory.status.in_(("draft", "held")))) or 0
    out.append(_check("ai", "AI 작업·검토 대기", "warning" if queued > 20 else "ok",
                      f"AI 대기·처리 중 {queued}건 · 검토 대기 이야기 {drafts}건"))
    return out


def overview(db: Session, now: datetime | None = None) -> dict[str, Any]:
    now = now or now_kst()
    return {"as_of": now.isoformat(), "flags": flags(), "workers": workers(db, now), "checks": checks(db, now),
            "note": "기능 설정 값은 api 컨테이너가 읽은 .env 기준입니다(모든 서비스가 같은 .env 를 씀)."}
