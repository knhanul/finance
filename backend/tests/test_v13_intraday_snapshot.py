"""장중 요약 스냅샷 저장·조회·워커 주기 테스트. NAS 는 test_v12 의 가짜 연결(Mock)을 쓴다 — 실제 연동 검증 아님."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.core.timeutil import KST
from app.services import intraday as it
from app.services import intraday_snapshot as snap
from tests.test_v12_intraday import KST0, _bars, _settings, _ts, fake  # noqa: F401


def _result(now_ts):
    return snap.compute_snapshot(_settings(), now_ts=now_ts)


def test_market_window_and_delay():
    mon_open = datetime(2026, 12, 14, 11, 0, tzinfo=KST)
    sat = datetime(2026, 12, 12, 11, 0, tzinfo=KST)
    night = datetime(2026, 12, 14, 21, 0, tzinfo=KST)
    assert snap.market_window(mon_open) and not snap.market_window(sat) and not snap.market_window(night)
    assert snap.next_delay(mon_open, 20.0, False) == 40.0   # 계산 시간만큼 빼서 약 60초 주기
    assert snap.next_delay(mon_open, 100.0, False) == 5.0   # 계산이 길면 바로 다음
    assert snap.next_delay(night, 20.0, False) == 1800.0    # 장외는 주기를 낮춘다
    assert snap.next_delay(night, 1.0, True) == 300.0


def test_empty_nas_is_snapshot_error(monkeypatch):
    class Empty:
        closed = False

        def cursor(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            self.rows = []

        def fetchall(self):
            return self.rows

        def close(self):
            self.closed = True

    monkeypatch.setattr(it, "_connect", lambda s: Empty())
    with pytest.raises(snap.SnapshotError, match="universe"):
        snap.compute_snapshot(_settings())


def test_static_budget_zero_keeps_dynamic_values(fake):  # noqa: F811
    out = snap.compute_snapshot(_settings(), now_ts=_ts(KST0, 10, 0), static_budget=0.0)["payload"]
    g = out["top_gainers"]
    assert out["stocks"] == 2 and out["ranked"] == 0 and g == []  # 정적 값 없으면 등락률 순위는 비어 있음
    assert out["top_volume"][0]["last"] is not None and out["top_volume"][0]["volume"] > 0


@pytest.mark.db
def test_save_read_stale_and_error(sf, fake):  # noqa: F811
    from app.core.timeutil import now_kst

    now = now_kst().replace(hour=11, minute=0, second=0, microsecond=0)
    while now.weekday() >= 5:
        now -= timedelta(days=1)
    with sf() as db:
        assert snap.read_summary(db, now)["available"] is False
        assert snap.load_state(db) is None
        snap.save_snapshot(db, _result(_ts(KST0, 16, 0)), now)
        assert snap.load_state(db)["trade_date"] == "2025-12-11"
        fresh = snap.read_summary(db, now + timedelta(seconds=30), 1)
        assert fresh["available"] and fresh["stale"] is False and fresh["age_seconds"] == 30
        assert len(fresh["top_gainers"]) == 1 and "ranked" not in fresh
        late = snap.read_summary(db, now + timedelta(minutes=10))
        assert late["stale"] is True and "지연" in late["note"]
        # 실패해도 직전 스냅샷은 유지되고 오류만 표시된다
        snap.save_error(db, "분봉 조회 실패(OperationalError)", now + timedelta(minutes=11))
        again = snap.read_summary(db, now + timedelta(minutes=11))
        assert again["available"] and again["last_error"].startswith("분봉 조회 실패")
        # 재저장하면 오류 표시가 사라지고 행은 하나뿐이다
        snap.save_snapshot(db, _result(_ts(KST0, 16, 5)), now + timedelta(minutes=12))
        assert "last_error" not in snap.read_summary(db, now + timedelta(minutes=12))
        from sqlalchemy import func, select

        from app.db.models import IntradaySnapshot

        assert db.scalar(select(func.count()).select_from(IntradaySnapshot)) == 1


def test_missing_prev_close_retried_only_every_5_minutes(fake):  # noqa: F811
    first = snap.compute_snapshot(_settings(), now_ts=_ts(KST0, 16, 0))
    for v in first["state"]["s"].values():
        v[0] = None  # 전 거래일 분봉이 아직 없는 종목처럼
    def n_prev_queries(now_ts):
        before = sum(len(c.executed) for c in fake)
        snap.compute_snapshot(_settings(), first["state"], now_ts=now_ts)
        return [q for c in fake for q in c.executed][before:]
    skipped = n_prev_queries(_ts(KST0, 16, 1))
    retried = n_prev_queries(_ts(KST0, 16, 5))
    pc_q = lambda qs: [q for q in qs if q.startswith("(SELECT") and "ts<=%s" in q]  # noqa: E731
    assert pc_q(skipped) == [] and len(pc_q(retried)) >= 1
