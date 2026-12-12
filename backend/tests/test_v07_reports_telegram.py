"""v0.7 ③ 테스트: 일간·주간 리포트(저장된 결과 모음·섹션별 권한), weekly-story 요청, 텔레그램 연결·브리핑.
텔레그램 Bot API 는 respx 로 흉내 낸 **Mock** 이며 실제 발송을 확인한 것이 아니다."""

from __future__ import annotations

import json
from datetime import datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select

from app.ai.requests import build_weekly_story
from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.timeutil import KST
from app.db.models import FinanceReport, TelegramDelivery, User, UserNotification
from app.jobs.worker import DEFAULT_SCHEDULE, due_entries
from app.services import archive, leaders, personal, reports, telegram
from tests.conftest import ADMIN_SUB, USER_SUB, make_settings, session_cookie
from tests.test_v04_public import _lic
from tests.test_v05_hidden import HDAYS, HLAST, seed_hidden

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"
TOKEN = "123456:FAKE-test-token-value"
API = f"https://api.telegram.org/bot{TOKEN}"


@pytest.fixture
def rdb(sf):
    seed_hidden(sf)
    with sf() as s:
        archive.compute_snapshots(s)
        for d in HDAYS[-6:]:
            leaders.compute_leaders(s, d, periods=[20])
    return sf


def _settings(tmp_path, **kw):
    return make_settings(tmp_path, finance_telegram_bot_token=SecretStr(TOKEN),
                         finance_telegram_bot_username="nuni_fin_test_bot", **kw)


def test_reports_build_and_weekly_story(rdb):
    with rdb() as s:
        rep = reports.build_report(s, "daily", HLAST)
        assert rep.period_start == rep.period_end == HLAST and "market" in rep.sections
        assert rep.sections["market"]["datasets"] == [PRICES] and rep.sections["leaders"]["top"][0]["rank"] == 1
        wk = reports.build_report(s, "weekly", HLAST)
        assert wk.period_start.weekday() == 0 and wk.period_end == HLAST and "주간 금융 리포트" in wk.title
        assert wk.sections["market"]["items"][0]["days"] == len([d for d in HDAYS if wk.period_start <= d <= HLAST])
        again = reports.build_report(s, "weekly", HLAST)  # 다시 만들면 덮어씀
        assert again.id == wk.id and s.query(FinanceReport).count() == 2
        with pytest.raises(reports.ReportError):
            reports.build_report(s, "monthly", HLAST)
        from app.ai.licenses import LicenseBlockedError

        with pytest.raises(LicenseBlockedError):
            build_weekly_story(s, HLAST)
    _lic(rdb, "ai_transfer", "allowed", PRICES)
    with rdb() as s:
        b = build_weekly_story(s, HLAST)
        assert b.request["analysis_type"] == "weekly-story" and "market" in b.request["metrics"]["sections"]
        assert "datasets" not in b.request["metrics"]["sections"]["market"]


def test_public_reports_gated(rdb, tmp_path):
    with rdb() as s:
        rid = reports.build_report(s, "daily", HLAST).id
    from app.api.main import create_app

    app = create_app()
    settings = make_settings(tmp_path)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: rdb
    c = TestClient(app)
    assert c.get("/api/public/reports").json()["items"][0]["id"] == rid
    r = c.get(f"/api/public/reports/{rid}").json()
    assert "market" not in r["sections"] and r["hidden_sections"]["market"] == [PRICES]
    _lic(rdb, "public_web", "allowed", PRICES)
    r = c.get(f"/api/public/reports/{rid}").json()
    assert r["sections"]["market"]["items"] and r["hidden_sections"] == {}
    assert c.get("/api/public/reports/99999").status_code == 404


@respx.mock
def test_telegram_link_flow_and_mask(rdb, tmp_path):
    settings = _settings(tmp_path)
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    with rdb() as s:
        u = personal.ensure_user(s, USER_SUB, "a")
        s.commit()
        out = telegram.start_link(s, settings, u)
        code = out["code"]
        assert len(code) == 8 and out["deep_link"] == f"https://t.me/nuni_fin_test_bot?start={code}"
        assert u.telegram_code_hash and code not in (u.telegram_code_hash or "")  # 해시만 저장
        updates = [
            {"update_id": 10, "message": {"chat": {"id": -5, "type": "group"}, "text": f"/start {code}"}},  # 단체방 무시
            {"update_id": 11, "message": {"chat": {"id": 777, "type": "private"}, "text": "/start WRNGCDXY"}},
            {"update_id": 12, "message": {"chat": {"id": 888, "type": "private"}, "text": f"/start {code}"}},
        ]
        gu = respx.post(f"{API}/getUpdates").mock(return_value=httpx.Response(200, json={"ok": True, "result": updates}))
        r = telegram.poll_updates(s, settings)
        assert r["linked_user_ids"] == [u.id] and u.telegram_chat_id == "888" and u.telegram_code_hash is None
        assert sent.call_count == 2  # 틀린 코드 안내 + 연결 완료
        gu.mock(return_value=httpx.Response(200, json={"ok": True, "result": [
            {"update_id": 13, "message": {"chat": {"id": 888, "type": "private"}, "text": "/stop"}}]}))
        telegram.poll_updates(s, settings)
        assert json.loads(gu.calls[-1].request.content)["offset"] == 13
        assert u.telegram_chat_id is None and personal.settings_of(u)["telegram"]["daily"] is False
        # 오류 메시지에 토큰이 남지 않음
        respx.post(f"{API}/getMe").mock(return_value=httpx.Response(401, json={"ok": False, "error_code": 401,
                                                                               "description": f"bad {TOKEN}"}))
        with pytest.raises(telegram.TelegramError) as ei:
            telegram.TelegramClient(settings).get_me()
        assert TOKEN not in str(ei.value)
    # 봇 미설정이면 연결 시작 불가
    with rdb() as s, pytest.raises(telegram.TelegramError):
        telegram.start_link(s, make_settings(tmp_path), personal.ensure_user(s, USER_SUB))


@respx.mock
def test_telegram_briefings_gated_and_once(rdb, tmp_path):
    settings = _settings(tmp_path)
    sent = respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    with rdb() as s:
        reports.build_report(s, "daily", HLAST)
        a = personal.ensure_user(s, USER_SUB, "a")
        b = personal.ensure_user(s, ADMIN_SUB, "b")
        a.telegram_chat_id, b.telegram_chat_id = "1001", "1002"
        personal.update_settings(a, {"telegram": {"daily": True, "alerts": True}})
        s.add(UserNotification(user_id=a.id, kind="price_move", item_type="stock", ref="800001", trade_date=HLAST,
                               title="가짜숨은800001 6.00% 올랐습니다", datasets=[PRICES], dedupe_key="x"))
        s.commit()
        out = telegram.send_briefings(s, settings, "daily", HLAST)
        assert out["sent"] == 1 and sent.call_count == 1  # b 는 수신 동의 안 함
        text = json.loads(sent.calls[0].request.content)["text"]
        # 권한 미확인: 리포트 수치·알림 수치 없이 안내만
        assert "코스피" not in text and "6.00%" not in text and "권한 확인 전" in text and "/stop" in text
        assert telegram.send_briefings(s, settings, "daily", HLAST)["already_sent"] == 1 and sent.call_count == 1
        assert s.scalar(select(TelegramDelivery.status)) == "sent"
        n = s.scalar(select(UserNotification))
        assert n.telegram_sent_at is not None
    _lic(rdb, "public_web", "allowed", PRICES)
    _lic(rdb, "third_party", "allowed", PRICES)
    with rdb() as s:
        s.query(TelegramDelivery).delete()
        s.commit()
        telegram.send_briefings(s, settings, "daily", HLAST)
        text = json.loads(sent.calls[-1].request.content)["text"]
        assert "코스피" in text and "주도주:" in text and "/reports/" in text
        # 차단(403)이면 연결 해제
        s.query(TelegramDelivery).delete()
        s.commit()
        sent.mock(return_value=httpx.Response(403, json={"ok": False, "error_code": 403,
                                                         "description": "Forbidden: bot was blocked by the user"}))
        assert telegram.send_briefings(s, settings, "daily", HLAST)["failed"] == 1
        assert s.scalar(select(User).where(User.nuni_sub == USER_SUB)).telegram_chat_id is None
    # 봇 미설정이면 아무것도 보내지 않음
    with rdb() as s:
        assert telegram.send_briefings(s, make_settings(tmp_path), "daily", HLAST)["skipped"] == "not_configured"


@respx.mock
def test_me_telegram_api_and_admin(rdb, tmp_path):
    settings = _settings(tmp_path)
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: rdb
    c = TestClient(app)
    h = session_cookie(settings, sub=USER_SUB)
    assert c.get("/api/me/telegram").status_code == 401
    st = c.get("/api/me/telegram", headers=h).json()
    assert st["configured"] and not st["linked"] and st["bot_username"] == "nuni_fin_test_bot"
    code = c.post("/api/me/telegram/link", headers=h).json()["code"]
    respx.post(f"{API}/sendMessage").mock(return_value=httpx.Response(200, json={"ok": True, "result": {}}))
    respx.post(f"{API}/getUpdates").mock(return_value=httpx.Response(200, json={"ok": True, "result": [
        {"update_id": 1, "message": {"chat": {"id": 42, "type": "private"}, "text": code}}]}))
    assert c.post("/api/me/telegram/verify", headers=h).json()["linked"] is True
    assert c.post("/api/me/telegram/test", headers=h).json()["sent"] is True
    assert c.delete("/api/me/telegram", headers=h).json()["linked"] is False
    assert c.post("/api/me/telegram/test", headers=h).status_code == 503
    adm = session_cookie(settings)
    respx.post(f"{API}/getMe").mock(return_value=httpx.Response(200, json={"ok": True, "result": {
        "username": "nuni_fin_test_bot", "is_bot": True}}))
    assert c.post("/api/admin/personal/telegram-check", headers=adm).json()["matches_setting"] is True
    ov = c.get("/api/admin/personal", headers=adm).json()
    assert ov["stats"]["users"] >= 1 and ov["telegram"]["configured"] is True
    assert c.post("/api/admin/reports/build", headers=adm, json={"kind": "weekly"}).json()["kind"] == "weekly"
    assert c.get("/api/admin/personal", headers=h).status_code == 403


def test_saturday_schedule():
    sat = datetime(2026, 12, 12, 9, 30, tzinfo=KST)
    fri = datetime(2026, 12, 11, 16, 0, tzinfo=KST)
    ids_sat = {e["id"] for e in due_entries(DEFAULT_SCHEDULE, {}, sat)}
    ids_fri = {e["id"] for e in due_entries(DEFAULT_SCHEDULE, {}, fri)}
    assert {"weekly_report", "ai_weekly_story", "telegram_weekly"} <= ids_sat
    assert not {"weekly_report", "telegram_weekly"} & ids_fri and {"daily_report", "telegram_daily"} <= ids_fri
