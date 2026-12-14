"""네이버 테마 동기화(themes.naver_sync) 테스트.

- 파싱: tests/fixtures/naver/ 의 고정본 HTML(EUC-KR)·JSON(새 출처). 실제 구조를 본뜬 가상 값
- Provider: respx 로 네이버 응답을 흉내 낸다(Mock, 실제 연동 검증 아님)
- 반영(diff)·급감 안전장치·기존 데이터 보존: PostgreSQL 테스트 DB
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db.models import SystemSetting, Theme, ThemeMembershipHistory, ThemeStock
from app.jobs.handlers import REGISTRY, JobContext
from app.providers.base import ProviderError
from app.providers.naver import (
    BASE_URL,
    NaverFinanceProvider,
    NaverMember,
    NaverTheme,
    decode_html,
    parse_theme_detail,
    parse_theme_list,
)
from app.services import naver_themes as nt
from app.services import ops_status
from tests.conftest import make_settings, no_sleep
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)

FIX = Path(__file__).parent / "fixtures" / "naver"


def _fixture(name: str) -> bytes:
    return (FIX / name).read_bytes()


# ── 파싱(고정본) ────────────────────────────────────────────────
@pytest.mark.mock
def test_parse_theme_list_fixture():
    html = decode_html(_fixture("theme_list_page1.html"))
    assert "테마별 시세" in html  # EUC-KR 선언을 읽어 한글이 깨지지 않음
    themes, last = parse_theme_list(html)
    assert [(t.no, t.name) for t in themes] == [(536, "2차전지(LFP/리튬인산철)"), (307, "반도체 재료/부품"),
                                               (42, "자동차 대표주")]  # 같은 번호는 한 번만, 주도주 링크는 제외
    assert last == 7  # '맨뒤' 링크


@pytest.mark.mock
def test_parse_theme_detail_fixture():
    members = parse_theme_detail(decode_html(_fixture("theme_detail_536.html")))
    # 종목 표(type_5) 안의 종목만 — 옆 '인기 검색 종목'·바닥글 링크는 제외, 중복 행은 한 번
    assert [m.code for m in members] == ["373220", "006400", "247540"]
    assert members[0].name == "LG에너지솔루션"
    assert members[0].reason == "LFP 배터리 양산 라인 구축 및 북미 ESS 공급 계약"
    assert members[1].reason == "LFP 배터리 개발 및 & ESS용 셀 공급"  # HTML 문자 참조 해석
    assert members[2].reason is None


@pytest.mark.mock
def test_parse_detail_falls_back_without_table_class():
    html = ('<html><body><table class="renamed"><tr><td><a href="/item/main.naver?code=005930">삼성전자</a></td></tr>'
            '<tr><td><a href="/item/main.naver?code=000660">SK하이닉스</a></td></tr></table></body></html>')
    assert [m.code for m in parse_theme_detail(html)] == ["005930", "000660"]


@pytest.mark.mock
@respx.mock
def test_provider_polite_requests_and_paging(tmp_path):
    settings = make_settings(tmp_path, naver_max_retries=2, naver_theme_sources="legacy_html")
    page1 = _fixture("theme_list_page1.html").replace(b"page=7", b"page=2")
    page2 = ('<html><body><a href="/sise/sise_group_detail.naver?type=theme&no=900">새 테마</a>'
             '<a href="/sise/sise_group_detail.naver?type=theme&no=536">2차전지(LFP/리튬인산철)</a></body></html>')
    lst = respx.get(f"{BASE_URL}/sise/theme.naver").mock(side_effect=lambda req: httpx.Response(
        200, content=page1 if req.url.params.get("page") == "1" else page2.encode("cp949"),
        headers={"content-type": "text/html;charset=EUC-KR"}))
    p = NaverFinanceProvider(settings, sleep=no_sleep)
    themes = p.all_themes()
    assert [t.no for t in themes] == [536, 307, 42, 900]
    assert lst.call_count == 3  # 1~3쪽(맨뒤 링크를 2로 바꿔도 3쪽 링크가 남아 있음), 같은 테마는 한 번만
    req = lst.calls[0].request
    assert req.headers["user-agent"] == settings.naver_user_agent and "nuni-finance" in req.headers["user-agent"]
    assert p.bucket.rate == pytest.approx(1 / 1.5)  # 요청 사이 1.5초(기본)


@pytest.mark.mock
@respx.mock
def test_provider_retries_then_fails(tmp_path):
    settings = make_settings(tmp_path, naver_max_retries=2, naver_theme_sources="legacy_html")
    route = respx.get(f"{BASE_URL}/sise/theme.naver").mock(return_value=httpx.Response(503))
    with pytest.raises(ProviderError):
        NaverFinanceProvider(settings, sleep=no_sleep).theme_list_page(1)
    assert route.call_count == 3  # 처음 1번 + 재시도 2번 후 중단


@pytest.mark.mock
def test_naver_settings_bounds():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        make_settings(naver_request_interval_seconds=0.5)  # 1초 미만은 허용하지 않음


# ── 반영(DB) ────────────────────────────────────────────────────
class FakeNaver:
    """네이버 응답 대신 정해 둔 테마·종목을 돌려준다."""

    def __init__(self, data: dict[int, tuple[str, list[tuple[str, str | None]]]]):
        self.data = data
        self.saved: list = []

    def all_themes(self):
        return [NaverTheme(no, name) for no, (name, _) in self.data.items()]

    def theme_members(self, no):
        return [NaverMember(code, code, reason) for code, reason in self.data[no][1]]

    def save_raw(self, payload):
        self.saved.append(payload)
        return 1


BASE = {
    101: ("네이버배터리", [("600000", "배터리 소재"), ("600001", None), ("600002", "양극재")]),
    102: ("네이버반도체", [("600003", "HBM 장비"), ("600010", None)]),
    103: ("가짜급등", [("600011", None), ("600012", None)]),  # 관리자 테마와 같은 이름
}


def _active_naver(s) -> set[tuple[str, int]]:
    rows = s.execute(select(Theme.slug, ThemeStock.stock_id).join(ThemeStock, ThemeStock.theme_id == Theme.id)
                     .where(ThemeStock.origin == "naver", ThemeStock.status == "active"))
    return {(a, b) for a, b in rows}


def _admin_snapshot(s):
    """관리자·규칙 출처 테마·연결의 현재 상태(동기화 전후 비교용)."""
    themes = {(t.id, t.name, t.status, t.slug) for t in s.scalars(select(Theme).where(Theme.origin != "naver"))}
    links = {(ln.theme_id, ln.stock_id, ln.status, ln.origin, ln.rationale, ln.relation_type)
             for ln in s.scalars(select(ThemeStock).where(ThemeStock.origin != "naver"))}
    return themes, links


@pytest.mark.db
def test_first_sync_creates_active_without_review(tdb):  # noqa: F811
    with tdb() as s:
        before = _admin_snapshot(s)
        out = nt.sync(s, FakeNaver(BASE))
        assert out["themes_added"] == 3 and out["links_added"] == 7 and out["links_removed"] == 0
        t = s.scalar(select(Theme).where(Theme.slug == "naver-101"))
        assert (t.name, t.status, t.origin, t.level) == ("네이버배터리", "active", "naver", 1)
        clash = s.scalar(select(Theme).where(Theme.slug == "naver-103"))
        assert clash.name == "가짜급등 (네이버)" and clash.aliases == ["가짜급등"]  # 관리자 테마와 이름 구분
        links = s.scalars(select(ThemeStock).where(ThemeStock.theme_id == t.id)).all()
        assert {ln.status for ln in links} == {"active"} and {ln.origin for ln in links} == {"naver"}
        assert {ln.relation_type for ln in links} == {"direct"} and all(ln.valid_until is None for ln in links)
        assert {ln.rationale for ln in links} == {"배터리 소재", None, "양극재"}
        hist = s.scalars(select(ThemeMembershipHistory).where(ThemeMembershipHistory.actor == "naver_sync")).all()
        assert len([h for h in hist if h.action == "added"]) == 7
        assert _admin_snapshot(s) == before  # 기존 출처 테마·연결은 그대로
        st = s.get(SystemSetting, "ops.sync.naver_themes").value
        assert st["state"] == "ok" and st["last_ok"]


@pytest.mark.db
def test_diff_add_remove_rename_retire(tdb):  # noqa: F811
    with tdb() as s:
        nt.sync(s, FakeNaver(BASE))
        before = _admin_snapshot(s)
        hist0 = s.scalar(select(ThemeMembershipHistory.id).order_by(ThemeMembershipHistory.id.desc()).limit(1))
        nt.sync(s, FakeNaver(BASE))  # 같은 내용이면 아무것도 바뀌지 않음
        assert s.scalar(select(ThemeMembershipHistory.id).order_by(ThemeMembershipHistory.id.desc()).limit(1)) == hist0

        nxt = {
            101: ("네이버배터리2", [("600000", "배터리 소재"), ("600002", "양극재·전구체"), ("600020", None)]),
            102: ("네이버반도체", [("600003", "HBM 장비"), ("600010", None)]),
            104: ("네이버로봇", [("600021", "협동로봇")]),
        }
        out = nt.sync(s, FakeNaver(nxt), max_drop_ratio=0.5)
        assert out["themes_added"] == 1 and out["themes_renamed"] == 1 and out["themes_retired"] == 1
        assert out["links_added"] == 2 and out["links_updated"] == 1 and out["links_removed"] == 3  # 600001 + 103 의 둘
        t101 = s.scalar(select(Theme).where(Theme.slug == "naver-101"))
        assert t101.name == "네이버배터리2"
        assert s.scalar(select(Theme).where(Theme.slug == "naver-103")).status == "historical"  # 삭제 아님
        removed = s.scalars(select(ThemeStock).where(ThemeStock.origin == "naver", ThemeStock.status == "removed")).all()
        assert len(removed) == 3  # 해제는 removed 로 남는다(삭제하지 않음)
        acts = [(h.action, h.reason) for h in s.scalars(select(ThemeMembershipHistory).where(
            ThemeMembershipHistory.id > hist0, ThemeMembershipHistory.actor == "naver_sync"))]
        assert ("updated", "네이버 테마 이름 변경") in acts
        assert sum(1 for a, _ in acts if a == "removed") == 3 and sum(1 for a, _ in acts if a == "added") == 2
        assert _admin_snapshot(s) == before

        # 빠졌던 종목이 다시 들어오면 같은 행을 active 로 되돌린다
        nxt[101][1].append(("600001", "다시 편입"))
        out = nt.sync(s, FakeNaver(nxt))
        assert out["links_added"] == 1
        ln = s.scalars(select(ThemeStock).where(ThemeStock.theme_id == t101.id, ThemeStock.rationale == "다시 편입")).one()
        assert ln.status == "active"


@pytest.mark.db
def test_existing_admin_link_on_naver_theme_untouched(tdb):  # noqa: F811
    with tdb() as s:
        nt.sync(s, FakeNaver(BASE))
        t = s.scalar(select(Theme).where(Theme.slug == "naver-101"))
        ln = s.get(ThemeStock, (t.id, s.scalar(select(ThemeStock.stock_id).where(
            ThemeStock.theme_id == t.id, ThemeStock.rationale == "양극재"))))
        ln.origin, ln.rationale = "admin", "관리자가 직접 고친 사유"  # 사람이 손본 연결
        s.commit()
        data = {**BASE, 101: ("네이버배터리", [("600000", "배터리 소재"), ("600001", None)])}
        out = nt.sync(s, FakeNaver(data))
        s.refresh(ln)
        assert (ln.status, ln.origin, ln.rationale) == ("active", "admin", "관리자가 직접 고친 사유")
        assert out["links_removed"] == 0


@pytest.mark.db
def test_drop_guard_fails_without_writing(tdb):  # noqa: F811
    with tdb() as s:
        nt.sync(s, FakeNaver(BASE))
        active_before = _active_naver(s)
        small = {101: BASE[101]}  # 테마 3 → 1 (67% 감소)
        with pytest.raises(nt.SyncGuardError) as e:
            nt.sync(s, FakeNaver(small))
        assert "테마 수 급감" in str(e.value)
        assert _active_naver(s) == active_before  # 덮어쓰지 않음
        assert s.scalar(select(Theme).where(Theme.slug == "naver-102")).status == "active"
        st = s.get(SystemSetting, "ops.sync.naver_themes").value
        assert st["state"] == "warning" and "급감" in st["reason"]
        checks = {c["id"]: c for c in ops_status.checks(s, nt.now_kst())}
        assert checks["sync_naver_themes"]["status"] == "warning" and "주의" in checks["sync_naver_themes"]["message"]

        # 종목 연결만 크게 줄어도 막는다
        thin = {no: (name, members[:1]) for no, (name, members) in BASE.items()}  # 7 → 3
        with pytest.raises(nt.SyncGuardError, match="종목 연결 수 급감"):
            nt.sync(s, FakeNaver(thin))
        # 빈 응답(구조 변경·차단)도 실패
        with pytest.raises(nt.SyncGuardError):
            nt.sync(s, FakeNaver({}))
        assert _active_naver(s) == active_before

        # 다음에 정상으로 받으면 상태가 ok 로 돌아온다
        nt.sync(s, FakeNaver(BASE))
        assert s.get(SystemSetting, "ops.sync.naver_themes").value["state"] == "ok"


@pytest.mark.db
def test_dry_run_and_limit(tdb):  # noqa: F811
    with tdb() as s:
        out = nt.sync(s, FakeNaver(BASE), dry_run=True)
        assert out["dry_run"] and out["themes_added"] == 3 and out["links_added"] == 7
        assert s.scalar(select(Theme).where(Theme.origin == "naver")) is None  # DB 변경 없음
        with pytest.raises(ValueError):
            nt.sync(s, FakeNaver(BASE), limit=1)  # 일부만 받아 반영하면 나머지가 해제되므로 금지
        assert nt.sync(s, FakeNaver(BASE), dry_run=True, limit=1)["themes_received"] == 1


@pytest.mark.db
def test_job_registered_and_runs(tdb, tmp_path, monkeypatch):  # noqa: F811
    spec = REGISTRY["themes.naver_sync"]
    assert spec.provider == "naver"
    settings = make_settings(tmp_path)
    monkeypatch.setattr(JobContext, "provider", lambda self, code: FakeNaver(BASE))
    with tdb() as s:
        out = spec.run(JobContext(session=s, settings=settings, session_factory=tdb), {"dry_run": True})
        assert out["dry_run"] is True
        out = spec.run(JobContext(session=s, settings=settings, session_factory=tdb), {})
        assert out["themes_added"] == 3
        with pytest.raises(ValueError):
            spec.run(JobContext(session=s, settings=settings, session_factory=tdb), {"limit": 0})


@pytest.mark.db
def test_naver_license_seeded_and_rationale_hidden(tdb, tmp_path):  # noqa: F811
    from app.db.models import DataLicense
    from tests.test_v04_public import _client, _lic

    with tdb() as s:
        lic = s.scalar(select(DataLicense).where(DataLicense.provider_code == "naver",
                                                 DataLicense.dataset == "theme_list"))
        # 다른 데이터셋처럼 모두 미확인으로 시작(공개·AI 전달 차단), 용도는 메모로 남김
        assert {lic.personal_use, lic.public_web, lic.ai_transfer, lic.commercial} == {"unverified"}
        assert "개인·지인용" in lic.notes
        nt.sync(s, FakeNaver(BASE))
    _lic(tdb, "public_web", "allowed", "dart/document")
    c = _client(tdb, tmp_path)
    members = c.get("/api/public/themes/naver-101").json()["members"]
    assert members and all(m["rationale"] is None for m in members)  # naver/theme_list public_web 미허용 → 사유 숨김
    assert {m["code"] for m in members} == {"600000", "600001", "600002"}  # 테마 구성은 그대로 보임
    _lic(tdb, "public_web", "allowed", "naver/theme_list")
    members = c.get("/api/public/themes/naver-101").json()["members"]
    assert "배터리 소재" in {m["rationale"] for m in members}
