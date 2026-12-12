"""v0.7 ② 테스트: 관심 종목·테마 변화 알림(저장된 결과만·공개 권한 확인·회원별 기준·중복 방지).
시세·테마·보고서는 테스트용 **가짜** 데이터(Mock)."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from app.db.models import (
    BusinessReport,
    Company,
    Stock,
    StockPriceDaily,
    ThemeLifecycleHistory,
    UserNotification,
)
from app.jobs.handlers import REGISTRY, JobContext
from app.services import alerts, personal
from tests.conftest import ADMIN_SUB, USER_SUB, make_settings
from tests.test_v04_public import _lic
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)
from tests.theme_fixtures import LAST

pytestmark = [pytest.mark.db, pytest.mark.mock]

PRICES = "public_data/stock_price_info"


@pytest.fixture
def adb(tdb):  # noqa: F811
    with tdb() as s:
        st = s.scalar(select(Stock).where(Stock.short_code == "600000"))
        s.execute(update(StockPriceDaily).where(StockPriceDaily.stock_id == st.id, StockPriceDaily.trade_date == LAST)
                  .values(change_rate=6.5))
        c = Company(name="가짜회사")
        s.add(c)
        s.flush()
        st.company_id = c.id
        s.add(BusinessReport(company_id=c.id, corp_code="00000009", rcept_no="20260101000001",
                             report_name="사업보고서 (2025.12)", rcept_date=LAST))
        a = personal.ensure_user(s, USER_SUB, "a")
        b = personal.ensure_user(s, ADMIN_SUB, "b")
        for u in (a, b):
            personal.add_item(s, u, "stock", "600000")
            personal.add_item(s, u, "theme", "fake-hot")
        personal.update_settings(b, {"price_move_pct": 10, "alerts": {"business_report": False}})
        from app.db.models import Theme

        t = s.scalar(select(Theme).where(Theme.slug == "fake-hot"))
        s.add(ThemeLifecycleHistory(theme_id=t.id, trade_date=LAST, from_state=None, to_state="rising", score=71.0))
        s.commit()
    return tdb


def test_alerts_gated_and_per_user(adb):
    with adb() as s:
        out = alerts.generate_alerts(s, LAST)
        # 권한 미확인: 시세·테마·공시 근거 알림은 만들지 않음
        assert out["created"] == 0 and out["skipped_blocked"] >= 2 and out["watchers"] == 2
    _lic(adb, "public_web", "allowed", PRICES, "dart/disclosure_list")
    with adb() as s:
        out = alerts.generate_alerts(s, LAST)
        rows = s.scalars(select(UserNotification).order_by(UserNotification.id)).all()
        by_user = {}
        for n in rows:
            by_user.setdefault(n.user_id, set()).add(n.kind)
        a = personal.ensure_user(s, USER_SUB)
        b = personal.ensure_user(s, ADMIN_SUB)
        assert by_user[a.id] == {"price_move", "theme_lifecycle", "business_report"}
        assert by_user[b.id] == {"theme_lifecycle"}  # 기준 10% 미만·공시 알림 끔
        pm = next(n for n in rows if n.kind == "price_move")
        assert "6.50% 올랐습니다" in pm.title and pm.link == "/stocks/600000" and pm.datasets == [PRICES]
        assert all("매수" not in n.title and "매도" not in n.title for n in rows)
        assert alerts.generate_alerts(s, LAST)["created"] == 0  # 같은 날 다시 돌려도 중복 없음
        assert out["created"] == len(rows)


def test_alerts_job(adb, tmp_path):
    _lic(adb, "public_web", "allowed", PRICES)
    with adb() as s:
        ctx = JobContext(session=s, settings=make_settings(tmp_path), session_factory=adb)
        out = REGISTRY["alerts.generate"].run(ctx, {"trade_date": LAST.isoformat()})
        assert out["created"] >= 1
