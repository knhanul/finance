"""v0.7 ① 테스트: 회원 생성·관심 종목/테마·대시보드 권한·본인 데이터만·설정 검증·개인 데이터 삭제.
시세·테마는 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.db.models import User, UserNotification, WatchlistItem
from app.services import personal
from app.services import theme_scores as ts
from tests.conftest import ADMIN_SUB, USER_SUB, make_settings, session_cookie
from tests.test_v04_public import _lic
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)
from tests.theme_fixtures import DAYS, LAST

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"


@pytest.fixture
def client(tdb, tmp_path):  # noqa: F811
    with tdb() as s:
        for d in DAYS[-3:]:
            ts.compute_theme_scores(s, d)
    settings = make_settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: tdb
    return TestClient(app), settings, tdb


def test_service_rules(tdb):  # noqa: F811
    with tdb() as s:
        u = personal.ensure_user(s, USER_SUB, "가짜", None)
        assert personal.ensure_user(s, USER_SUB, "가짜2").id == u.id and u.nickname == "가짜2"
        personal.add_item(s, u, "stock", "600000")
        personal.add_item(s, u, "stock", "600000")  # 중복은 그대로
        personal.add_item(s, u, "theme", "fake-hot")
        assert len(personal.items(s, u)) == 2
        with pytest.raises(LookupError):
            personal.add_item(s, u, "stock", "999999")
        with pytest.raises(LookupError):
            personal.add_item(s, u, "theme", "no-such")
        with pytest.raises(personal.PersonalError):
            personal.add_item(s, u, "fund", "x")
        assert personal.update_settings(u, {"price_move_pct": 7, "telegram": {"daily": True}})["price_move_pct"] == 7
        for bad in ({"price_move_pct": 0.5}, {"price_move_pct": "x"}, {"alerts": {"nope": True}},
                    {"telegram": {"daily": "yes"}}):
            with pytest.raises(personal.PersonalError):
                personal.update_settings(u, bad)
        assert personal.settings_of(u)["telegram"] == {"daily": True, "weekly": False, "alerts": False}
        assert personal.remove_item(s, u, "stock", "600000") and not personal.remove_item(s, u, "stock", "600000")


def test_api_login_and_own_data(client):
    c, settings, sf = client
    assert c.get("/api/me").status_code == 401
    h = session_cookie(settings, sub=USER_SUB)
    assert c.post("/api/me/watchlist", headers=h, json={"item_type": "stock", "ref": "600000"}).json()["watching"]
    assert c.post("/api/me/watchlist", headers=h, json={"item_type": "theme", "ref": "fake-hot"}).status_code == 200
    assert c.post("/api/me/watchlist", headers=h, json={"item_type": "stock", "ref": "999999"}).status_code == 404
    assert c.post("/api/me/watchlist", headers=h, json={"item_type": "x", "ref": "1"}).status_code == 422
    bad_origin = {**h, "Origin": "https://evil.example"}
    assert c.post("/api/me/watchlist", headers=bad_origin, json={"item_type": "stock", "ref": "600001"}).status_code == 403
    assert c.get("/api/me/watch?item_type=stock&ref=600000", headers=h).json()["watching"] is True
    # 다른 회원은 내 목록을 보지 못한다
    other = session_cookie(settings, sub=ADMIN_SUB)
    d2 = c.get("/api/me", headers=other).json()
    assert d2["stocks"] == [] and d2["themes"] == []
    # 권한 미확인: 값 숨김, 구조(이름·테마)는 보임
    d = c.get("/api/me", headers=h).json()
    st = d["stocks"][0]
    assert st["code"] == "600000" and "price" not in st and st["hidden_sections"]["price"] == [PRICES]
    assert {t["slug"] for t in st["themes"]} >= {"fake-hot"}
    th = d["themes"][0]
    assert th["slug"] == "fake-hot" and "score" not in th and th["hidden_sections"]["score"]
    _lic(sf, "public_web", "allowed", PRICES)
    d = c.get("/api/me", headers=h).json()
    assert d["stocks"][0]["price"]["trade_date"] == LAST.isoformat()
    assert d["themes"][0]["score"]["rank"] >= 1
    # 설정
    assert c.patch("/api/me/settings", headers=h, json={"price_move_pct": 50}).status_code == 400
    assert c.patch("/api/me/settings", headers=h, json={"price_move_pct": 3}).json()["settings"]["price_move_pct"] == 3
    # 알림 읽음 처리는 본인 것만
    with sf() as s:
        me = s.scalar(select(User).where(User.nuni_sub == USER_SUB))
        you = s.scalar(select(User).where(User.nuni_sub == ADMIN_SUB))
        for uid in (me.id, you.id):
            s.add(UserNotification(user_id=uid, kind="price_move", item_type="stock", ref="600000", trade_date=LAST,
                                   title="t", body="b", datasets=[PRICES], dedupe_key="k"))
        s.commit()
    assert c.get("/api/me/summary", headers=h).json()["unread"] == 1
    assert c.post("/api/me/notifications/read", headers=h, json={}).json()["marked"] == 1
    assert c.get("/api/me/summary", headers=other).json()["unread"] == 1
    _lic(sf, "public_web", "unverified", PRICES)
    n = c.get("/api/me/notifications", headers=h).json()["items"][0]
    assert n["body"] is None and n["body_hidden"] is True
    # 해제·개인 데이터 삭제
    assert c.delete("/api/me/watchlist/stock/600000", headers=h).json()["removed"] is True
    assert c.delete("/api/me", headers=h).json()["deleted"] is True
    with sf() as s:
        assert s.scalar(select(User).where(User.nuni_sub == USER_SUB)) is None
        assert s.scalars(select(WatchlistItem)).all() == []
