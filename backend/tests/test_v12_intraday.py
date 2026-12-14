"""장중 분봉(토스, NAS 읽기 전용) 테스트. NAS 는 가짜 연결(Mock)로 대체한다 — 실제 연동 검증 아님."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.db.models import DataLicense, DataProvider
from app.services import intraday as it
from tests.conftest import ADMIN_SUB, make_settings, session_cookie
from tests.test_v04_public import _client, _lic

KST0 = 1765378800  # 2025-12-11 00:00 KST (임의 기준일)
PREV0 = KST0 - 86400


def _ts(d0: int, hh: int, mm: int) -> int:
    return d0 + hh * 3600 + mm * 60


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self.conn.executed.append(sql)
        self.rows = self.conn.answer(sql, list(params))

    def fetchall(self):
        return self.rows


class FakeConn:
    """bars_1m 를 메모리에 두고 서비스가 보내는 SELECT 형태에 답한다."""

    def __init__(self, bars, universe):
        self.bars, self.universe, self.executed, self.closed = bars, universe, [], False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True

    def answer(self, sql, p):
        s = " ".join(sql.split())
        if s.startswith("SET SESSION"):
            return []
        if s.startswith("SELECT COUNT(*) FROM universe"):
            return [(len(self.universe),)]
        if s.startswith("SELECT symbol, name, sectors FROM universe"):
            return list(self.universe)
        if s.startswith("SELECT name FROM universe"):
            return [(n,) for c, n, _ in self.universe if c == p[0]]
        b = self.bars
        if s.startswith("(SELECT symbol, ts, "):
            members = s.split(" UNION ALL ")
            asc, col, incl = "ORDER BY ts ASC" in members[0], "open" if ", open FROM" in members[0] else "close", "ts<=%s" in members[0]
            out = []
            for i in range(len(members)):
                sym, lo_, hi_ = p[3 * i:3 * i + 3]
                xs = [(ts, o if col == "open" else c) for sy, ts, o, h, lo, c, v in b
                      if sy == sym and ts >= lo_ and (ts <= hi_ if incl else ts < hi_)]
                if xs:
                    x = min(xs) if asc else max(xs)
                    out.append((sym, x[0], x[1]))
            return out
        if s.startswith("SELECT symbol, high, low, volume FROM bars_1d"):
            n = s.count("%s") - 2
            syms, lo_, hi_ = p[:n], p[n], p[n + 1]
            out = []
            for sym in syms:
                xs = [(h, lo, v) for sy, ts, o, h, lo, c, v in b if sy == sym and lo_ <= ts < hi_]
                if xs:
                    out.append((sym, max(x[0] for x in xs), min(x[1] for x in xs), sum(x[2] for x in xs)))
            return out
        if "GROUP BY symbol" in s:
            n = s.count("%s") - (0 if "ts" not in s.split("WHERE")[1] else 2)
            syms, rest = p[:n], p[n:]
            out = {}
            for sym, ts, _o, h, lo, _c, v in b:
                if sym not in syms:
                    continue
                if rest and not (ts >= rest[0] and (ts <= rest[1] if "ts <= %s" in s else ts < rest[1])):
                    continue
                out.setdefault(sym, []).append((ts, h, lo, v))
            res = []
            for sym, xs in out.items():
                if "SUM(volume)" in s:
                    res.append((sym, sum(x[3] for x in xs), max(x[1] for x in xs), min(x[2] for x in xs)))
                elif "MIN(ts)" in s:
                    res.append((sym, min(x[0] for x in xs)))
                else:
                    res.append((sym, max(x[0] for x in xs)))
            return res
        if s.startswith("SELECT MAX(ts) FROM bars_1m WHERE symbol=%s AND ts < %s"):
            xs = [ts for sym, ts, *_ in b if sym == p[0] and ts < p[1]]
            return [(max(xs) if xs else None,)]
        if s.startswith("SELECT MAX(ts) FROM bars_1m WHERE symbol=%s"):
            xs = [ts for sym, ts, *_ in b if sym == p[0]]
            return [(max(xs) if xs else None,)]
        if s.startswith("SELECT ts, close FROM bars_1m"):
            xs = sorted([(ts, c) for sym, ts, o, h, lo, c, v in b if sym == p[0] and p[1] <= ts <= p[2]], reverse=True)
            return xs[:1]
        if s.startswith("SELECT ts, open, high, low, close, volume"):
            return sorted([(ts, o, h, lo, c, v) for sym, ts, o, h, lo, c, v in b if sym == p[0] and p[1] <= ts < p[2]])
        if s.startswith("SELECT symbol, ts, open, close FROM bars_1m WHERE (symbol"):
            keys = set(zip(p[0::2], p[1::2], strict=True))
            return [(sym, ts, o, c) for sym, ts, o, h, lo, c, v in b if (sym, ts) in keys]
        raise AssertionError("예상하지 못한 SQL: " + s)


def _bars():
    out = []
    for sym, prev_close, day in (("005930", 100.0, [101, 103, 104, 102]), ("000660", 200.0, [198, 196, 190, 195])):
        out.append((sym, _ts(PREV0, 15, 31), prev_close, prev_close, prev_close, prev_close, 1000))
        out.append((sym, _ts(PREV0, 19, 0), prev_close + 5, prev_close + 5, prev_close + 5, prev_close + 5, 10))  # NXT
        for i, px in enumerate(day):
            ts = _ts(KST0, 9, i)
            out.append((sym, ts, px - 0.5, px + 1, px - 1, px, 100 * (i + 1)))
    return out


UNIVERSE = [("005930", "삼성전자", "반도체"), ("000660", "SK하이닉스", "반도체")]


@pytest.fixture
def fake(monkeypatch):
    it.clear_cache()
    conns = []

    def connect(settings):
        c = FakeConn(_bars(), UNIVERSE)
        conns.append(c)
        return c

    monkeypatch.setattr(it, "_connect", connect)
    yield conns
    it.clear_cache()


def _settings(**kw):
    return make_settings(market_mysql_host="nas", market_mysql_user="ro", market_mysql_password="pw-xxxxxx", **kw)


def test_aggregate_bars_5min():
    rows = [(_ts(KST0, 9, m), 10 + m, 11 + m, 9 + m, 10.5 + m, 1) for m in range(0, 7)]
    bars = it.aggregate_bars(rows, 5)
    assert [b["time"][11:16] for b in bars] == ["09:00", "09:05"]
    assert bars[0]["open"] == 10 and bars[0]["close"] == 14.5 and bars[0]["high"] == 15 and bars[0]["low"] == 9
    assert bars[0]["volume"] == 5 and bars[1]["volume"] == 2
    with pytest.raises(ValueError):
        it.aggregate_bars(rows, 7)


def test_select_only_guard():
    conn = FakeConn([], [])
    for bad in ("DELETE FROM bars_1m", "(DELETE FROM bars_1m)", "UPDATE universe SET name='x'", "SELECT 1; DROP TABLE x", "INSERT INTO x"):
        with pytest.raises(ValueError):
            it._select(conn, bad)
    assert conn.executed == []


def test_unconfigured_is_graceful():
    s = make_settings()
    assert it.get_stock_intraday_bars(s, "005930")["available"] is False
    st = it.get_intraday_status(s)
    assert st["configured"] is False and st["connected"] is False and st["error"]


def test_connection_failure_is_graceful(monkeypatch):
    it.clear_cache()

    def boom(settings):
        raise it.IntradayUnavailable("분봉 저장소 연결 실패(OperationalError)")

    monkeypatch.setattr(it, "_connect", boom)
    from app.services import intraday_snapshot as snap

    with pytest.raises(snap.SnapshotError, match="연결 실패"):
        snap.compute_snapshot(_settings())
    assert it.get_stock_intraday_bars(_settings(), "005930") == {
        "available": False, "code": "005930", "note": "분봉 저장소 연결 실패(OperationalError)"}


def test_summary(fake):
    from app.services import intraday_snapshot as snap

    res = snap.compute_snapshot(_settings(), now_ts=_ts(KST0, 16, 0))
    out = res["payload"]
    assert out["available"] and out["trade_date"] == "2025-12-11" and out["stocks"] == 2
    g = out["top_gainers"][0]
    assert g["code"] == "005930" and g["prev_close"] == 100.0 and g["change_rate"] == 2.0  # NXT 105 가 아닌 15:31 종가
    assert g["open"] == 100.5 and g["volume"] == 1000 and g["last_at"].endswith("09:03+09:00")
    assert out["top_losers"][0]["code"] == "000660" and out["top_losers"][0]["change_rate"] == -2.5
    assert out["breadth"] == {"up": 1, "down": 1, "flat": 0}
    assert res["as_of_ts"] == _ts(KST0, 9, 3)
    # 모든 문장은 읽기 전용 설정 또는 SELECT(UNION 조회 포함), 연결은 모두 닫힘
    assert all(q.lstrip().lower().startswith(("set session", "select", "(select")) for c in fake for q in c.executed)
    assert all(c.closed for c in fake)
    # 같은 거래일 state 재사용: 전 거래일 종가·시가 조회는 다시 하지 않는다
    n_before = sum(len(c.executed) for c in fake)
    res2 = snap.compute_snapshot(_settings(), res["state"], now_ts=_ts(KST0, 16, 1))
    new = [q for c in fake for q in c.executed][n_before:]
    assert res2["payload"]["top_gainers"][0]["change_rate"] == 2.0
    assert not any("ORDER BY ts ASC" in q or ("ts<=%s" in q and "(SELECT" in q) for q in new)


def test_summary_before_open_waits_for_regular_open(fake):
    from app.services import intraday_snapshot as snap

    out = snap.compute_snapshot(_settings(), now_ts=_ts(KST0, 9, 2))["payload"]
    assert out["top_gainers"][0]["open"] is None and out["top_gainers"][0]["change_rate"] is not None


def test_stock_bars(fake):
    out = it.get_stock_intraday_bars(_settings(), "005930", 1, 3)
    assert out["available"] and out["interval"] == 1 and len(out["bars"]) == 3 and out["total_bars"] == 4
    sm = out["summary"]
    assert sm["prev_close"] == 100.0 and sm["regular_price"] == 102 and sm["change_rate"] == 2.0
    assert it.get_stock_intraday_bars(_settings(), "123456")["available"] is False
    with pytest.raises(ValueError):
        it.get_stock_intraday_bars(_settings(), "00593';")


@pytest.mark.db
def test_license_seeded_and_api_gate(sf, tmp_path, fake, monkeypatch):
    with sf() as s:
        row = s.scalar(select(DataLicense).where(DataLicense.provider_code == "toss",
                                                 DataLicense.dataset == "minute_bars"))
        assert row is not None and row.public_web == "unverified" and row.description == "토스증권 1분봉 시세"
        assert s.get(DataProvider, "toss") is not None
        # 다시 실행해도 기존 설정을 덮어쓰지 않는다
        row.public_web = "allowed"
        s.commit()
        from app.services.seed import ensure_external_datasets

        assert ensure_external_datasets(s) == 0
        s.refresh(row)
        assert row.public_web == "allowed"
        row.public_web = "unverified"
        s.commit()

    settings = _settings()
    from fastapi.testclient import TestClient

    from app.api.deps import get_session_factory
    from app.api.main import create_app
    from app.core.config import get_settings

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    c = TestClient(app)
    r = c.get("/api/public/intraday/summary").json()
    assert r["blocked"] is True and r["datasets"] == ["toss/minute_bars"]
    assert c.get("/api/public/intraday/bars/005930").json()["blocked"] is True
    assert fake == []  # 차단 상태에서는 NAS 에 접속하지 않는다
    _lic(sf, "public_web", "allowed", "toss/minute_bars")
    r = c.get("/api/public/intraday/summary?limit=1").json()
    assert r["blocked"] is False and r["available"] is False and "계산" in r["note"]  # 스냅샷 전
    assert fake == []  # 공개 요청은 NAS 에 접속하지 않는다
    from app.core.timeutil import now_kst
    from app.services import intraday_snapshot as snap

    with sf() as s:
        snap.save_snapshot(s, snap.compute_snapshot(settings, now_ts=_ts(KST0, 16, 0)), now_kst())
    n_conn = len(fake)
    r = c.get("/api/public/intraday/summary?limit=1").json()
    assert r["blocked"] is False and r["available"] and len(r["top_gainers"]) == 1
    assert r["stale"] is False and "computed_at" in r and r["as_of"].endswith("09:03+09:00")
    assert len(fake) == n_conn
    r = c.get("/api/public/intraday/bars/005930?interval=5").json()
    assert r["blocked"] is False and r["bars"][0]["volume"] == 1000
    assert c.get("/api/public/intraday/bars/005930?interval=7").status_code == 422
    # 관리자 상태: 비로그인 401, 관리자 200
    assert c.get("/api/admin/intraday/status").status_code == 401
    st = c.get("/api/admin/intraday/status", headers=session_cookie(settings, ADMIN_SUB)).json()
    assert st["connected"] is True and st["universe_count"] == 2 and st["latest_bar_at"].startswith("2025-12-11T09:03")
    assert "pw-xxxxxx" not in str(st)
    assert st["snapshot"]["trade_date"] == "2025-12-11" and st["snapshot"]["last_error"] is None


def test_unused_client_helper_import():
    assert callable(_client)
