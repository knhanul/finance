"""실시간 체결·호가 레이더 카드 종목명 — 상장 행이 아니어도, 마스터에 없어도 이름을 찾는다.

모두 가짜 데이터다.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from app.core.timeutil import KST
from app.db.models import IntradaySnapshot, Stock
from app.services import radar_live

NOW = datetime(2026, 12, 16, 13, 29, tzinfo=KST)


def _stock(s, code, name, status="listed", isin_tail="000"):
    s.add(Stock(isin=f"KR7{code}{isin_tail}", short_code=code, name=name, market="KOSPI", status=status,
                security_type="stock", source_seen={}))
    s.flush()


def _live(s, code):
    radar_live.save(s, code, "trade", NOW, {"price": 1000, "strength": 130})
    radar_live.save(s, code, "quote", NOW, {"bid": 999, "ask": 1000, "bid_qty": 800, "ask_qty": 200})


@pytest.fixture
def live_on(monkeypatch):
    for f in ("enabled", "live_allowed", "strict", "session_open", "estimates_public"):
        monkeypatch.setattr(radar_live, f, lambda *a: True)


@pytest.mark.db
def test_names_prefer_listed_then_other_status_then_snapshot(sf, live_on):
    with sf() as s:
        _stock(s, "900401", "가짜상장")
        _stock(s, "900402", "가짜미확인", status="unconfirmed")
        _stock(s, "900403", "900403")  # 이름 대신 코드가 들어간 행은 이름으로 쓰지 않는다
        _stock(s, "900404", "옛이름", status="delisted", isin_tail="001")
        _stock(s, "900404", "새이름", isin_tail="002")
        s.add(IntradaySnapshot(id=1, trade_date=date(2026, 12, 16), as_of=NOW, computed_at=NOW, elapsed_ms=1,
                               payload={"top_volume": [{"code": "900403", "name": "스냅샷이름"},
                                                       {"code": "900405", "name": "마스터에없음"}],
                                        "top_gainers": "깨진값"},
                               state={}))
        for c in ("900401", "900402", "900403", "900404", "900405", "900406"):
            _live(s, c)
        s.commit()
        names = {x["code"]: x["name"] for x in radar_live.dashboard(s, NOW + timedelta(seconds=5))}
    assert names == {"900401": "가짜상장", "900402": "가짜미확인", "900403": "스냅샷이름",
                     "900404": "새이름", "900405": "마스터에없음", "900406": None}


@pytest.mark.db
def test_stock_names_empty(sf):
    with sf() as s:
        assert radar_live.stock_names(s, []) == {}
        assert radar_live.stock_names(s, ["999999"]) == {}
