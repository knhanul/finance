"""현재 시점 기준 거래 세션 판단(공개 화면의 기본 기준일).

공개 화면은 사용자가 일부러 과거를 고르지 않으면 '지금' 기준 데이터를 먼저 보여준다.
- 장중·장 마감 뒤(거래일 09:00 이후): 오늘이 현재 거래일
- 장 시작 전·휴장일: 가장 최근에 열린 거래일
일봉 확정 시세(공공데이터)는 기준일 다음 영업일 오후에 들어오므로, 확정 분석일(confirmed_date)이
현재 거래일보다 앞설 수 있다. 화면은 이 차이를 '전 거래일 확정 기준'으로 표시한다.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import MarketCalendar, MarketSummary

OPEN = time(9)
CLOSE = time(15, 30)

PHASE_LABELS = {"pre": "장 시작 전", "open": "장중", "closed": "장 마감", "holiday": "휴장일"}


def _is_open_day(d: date, calendar: dict[date, bool]) -> bool:
    # 달력에 없으면 주말만 휴장으로 본다(kis.holidays 미수집 대비)
    return calendar.get(d, d.weekday() < 5)


def compute(now: datetime, calendar: dict[date, bool]) -> dict[str, Any]:
    """now(KST)와 {날짜: 개장 여부} 로 현재 세션을 계산한다(순수 함수)."""
    today = now.date()
    open_today = _is_open_day(today, calendar)
    if not open_today:
        phase = "holiday"
    elif now.time() < OPEN:
        phase = "pre"
    elif now.time() < CLOSE:
        phase = "open"
    else:
        phase = "closed"
    prev = today - timedelta(days=1)
    for _ in range(30):
        if _is_open_day(prev, calendar):
            break
        prev -= timedelta(days=1)
    current = today if phase in ("open", "closed") else prev
    return {"now": now.isoformat(), "today": today, "phase": phase, "phase_label": PHASE_LABELS[phase],
            "is_open_day": open_today, "current_trade_date": current}


def current_session(db: Session, now: datetime) -> dict[str, Any]:
    start = now.date() - timedelta(days=40)
    calendar = dict(db.execute(select(MarketCalendar.trade_date, MarketCalendar.is_open)
                               .where(MarketCalendar.market == "KRX", MarketCalendar.trade_date >= start,
                                      MarketCalendar.trade_date <= now.date())).all())
    out = compute(now, calendar)
    out["confirmed_date"] = db.scalar(select(func.max(MarketSummary.trade_date)).where(MarketSummary.market != "ALL"))
    confirmed = out["confirmed_date"]
    out["confirmed_is_current"] = confirmed is not None and confirmed >= out["current_trade_date"]
    return out
