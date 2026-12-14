"""네이버 테마 새 출처(m.stock.naver.com JSON)·리다이렉트·대체 경로 테스트.

- 파싱: tests/fixtures/naver/api_*.json (새 출처 구조를 본뜬 가상 값)
- Provider: respx 로 네이버 응답을 흉내 낸다(Mock, 실제 연동 검증 아님)
- 번호 체계 변경 안전장치·부분 미리보기: PostgreSQL 테스트 DB
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db.models import SystemSetting, Theme, ThemeStock
from app.providers import naver as naver_mod
from app.providers.base import ProviderError, ResponseFormatError
from app.providers.naver import (
    API_BASE_URL,
    BASE_URL,
    NaverFinanceProvider,
    is_naver_host,
    parse_api_theme_detail,
    parse_api_theme_list,
)
from app.services import naver_themes as nt
from app.services import ops_status
from tests.conftest import make_settings, no_sleep
from tests.test_naver_themes import BASE, FakeNaver
from tests.test_v04_scores import tdb  # noqa: F401  (fixture)

FIX = Path(__file__).parent / "fixtures" / "naver"
LIST_URL = f"{API_BASE_URL}/theme"
NEW_SITE = "https://stock.naver.com/market/stock/kr/theme"
JS_PAGE = b"<!DOCTYPE html><html><head><title>NAVER</title></head><body><div id='root'></div></body></html>"


def _json(name: str) -> dict:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _provider(tmp_path, **kw) -> NaverFinanceProvider:
    return NaverFinanceProvider(make_settings(tmp_path, naver_max_retries=kw.pop("retries", 0), **kw), sleep=no_sleep)


def _legacy_list_html(*pairs: tuple[int, str]) -> bytes:
    links = "".join(f'<a href="/sise/sise_group_detail.naver?type=theme&no={no}">{name}</a>' for no, name in pairs)
    return f"<html><body>{links}</body></html>".encode("cp949")


# ── 새 출처 파싱(고정본) ─────────────────────────────────────────
@pytest.mark.mock
def test_parse_api_theme_list_fixture():
    themes, total = parse_api_theme_list(_json("api_theme_list_page1.json"))
    # 번호가 숫자가 아니거나 이름이 빈 항목은 뺀다
    assert [(t.no, t.name) for t in themes] == [(536, "2차전지(LFP/리튬인산철)"), (307, "반도체 재료/부품"),
                                               (42, "자동차 대표주")]
    assert total == 265


@pytest.mark.mock
def test_parse_api_theme_detail_fixture():
    members, total = parse_api_theme_detail(_json("api_theme_536.json"))
    # 6자리가 아닌 코드·이름 없는 항목은 빼고, 편입 사유는 themeItemInfoMap 에서(공백 정리)
    assert [m.code for m in members] == ["373220", "006400", "247540", "373220"]
    assert members[0].name == "LG에너지솔루션"
    assert members[0].reason == "LFP 배터리 양산 라인 구축 및 북미 ESS 공급 계약"
    assert members[1].reason == "LFP 배터리 개발 및 ESS용 셀 공급"
    assert members[2].reason is None
    assert total == 3


@pytest.mark.mock
@pytest.mark.parametrize("bad", [None, [], {"stocks": None}, {"groups": "x"}, {"items": []}])
def test_parse_api_rejects_other_shapes(bad):
    with pytest.raises(ValueError):
        parse_api_theme_list(bad)
    with pytest.raises(ValueError):
        parse_api_theme_detail(bad)


@pytest.mark.mock
def test_is_naver_host():
    ok = ["https://stock.naver.com/market/stock/kr/theme", "https://m.stock.naver.com/api/stocks/theme",
          "http://finance.naver.com/sise/theme.naver", "https://naver.com/"]
    bad = ["https://stock.naver.com.evil.example/x", "https://evilnaver.com/", "https://naver.co.kr/",
           "https://user@stock.naver.com/", "ftp://finance.naver.com/", "javascript:alert(1)", "/relative"]
    assert all(is_naver_host(u) for u in ok)
    assert not any(is_naver_host(u) for u in bad)


# ── 새 출처 Provider ─────────────────────────────────────────────
@pytest.mark.mock
@respx.mock
def test_api_source_paging_and_members(tmp_path, monkeypatch):
    monkeypatch.setattr(naver_mod, "API_PAGE_SIZE", 2)
    pages = {
        "1": {"groups": [{"no": 1, "name": "가"}, {"no": 2, "name": "나"}], "totalCount": 3},
        "2": {"groups": [{"no": 2, "name": "나"}, {"no": 3, "name": "다"}], "totalCount": 3},
    }
    lst = respx.get(LIST_URL).mock(side_effect=lambda req: httpx.Response(
        200, json=pages[req.url.params["page"]]))
    detail = {
        "1": {"stocks": [{"itemCode": "000001", "stockName": "A"}, {"itemCode": "000002", "stockName": "B"}],
              "themeItemInfoMap": {"000002": "사유 B"}, "totalCount": 3},
        "2": {"stocks": [{"itemCode": "000003", "stockName": "C"}], "themeItemInfoMap": {}, "totalCount": 3},
    }
    det = respx.get(f"{LIST_URL}/1").mock(side_effect=lambda req: httpx.Response(
        200, json=detail[req.url.params["page"]]))
    legacy = respx.get(f"{BASE_URL}/sise/theme.naver")
    p = _provider(tmp_path)
    assert [t.no for t in p.all_themes()] == [1, 2, 3]
    assert p.last_source == "mobile_api" and p.source_errors == {}
    assert lst.call_count == 2 and not legacy.called  # 전체 수(3)를 채우면 멈추고, 기존 경로는 안 씀
    req = lst.calls[0].request
    assert req.url.params["pageSize"] == "2" and "nuni-finance" in req.headers["user-agent"]
    assert "application/json" in req.headers["accept"]
    members = p.theme_members(1)
    assert [(m.code, m.reason) for m in members] == [("000001", None), ("000002", "사유 B"), ("000003", None)]
    assert det.call_count == 2
    assert p.bucket.rate == pytest.approx(1 / 1.5)  # 요청 사이 대기는 그대로


@pytest.mark.mock
@respx.mock
def test_api_bad_json_is_format_error(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(200, content=b"<html>not json</html>"))
    with pytest.raises(ResponseFormatError) as ei:
        _provider(tmp_path, naver_theme_sources="mobile_api")._api_themes(5)
    assert ei.value.code == "NOT_JSON"


# ── 리다이렉트 ───────────────────────────────────────────────────
@pytest.mark.mock
@respx.mock
def test_redirect_within_naver_is_followed(tmp_path):
    moved = "https://m.stock.naver.com/api/stocks/theme-v2?page=1&pageSize=100"
    first = respx.get(LIST_URL).mock(return_value=httpx.Response(302, headers={"location": moved}))
    target = respx.get(moved).mock(return_value=httpx.Response(200, json=_json("api_theme_list_page1.json")))
    p = _provider(tmp_path, naver_theme_sources="mobile_api")
    themes = p.all_themes()
    assert len(themes) == 3 and first.call_count == 1 and target.call_count == 1
    assert target.calls[0].request.url.params["page"] == "1"  # Location 의 쿼리를 그대로 쓴다


@pytest.mark.mock
@respx.mock
def test_relative_redirect_is_resolved(tmp_path):
    respx.get(f"{BASE_URL}/sise/theme.naver").mock(side_effect=lambda req: (
        httpx.Response(200, content=_legacy_list_html((7, "가")), headers={"content-type": "text/html; charset=euc-kr"})
        if req.url.params.get("v") == "2" else httpx.Response(301, headers={"location": "/sise/theme.naver?page=1&v=2"})))
    p = _provider(tmp_path, naver_theme_sources="legacy_html")
    assert [t.no for t in p.all_themes()] == [7]


@pytest.mark.mock
@respx.mock
def test_redirect_offsite_fails_with_location(tmp_path):
    evil = "https://stock.naver.com.evil.example/theme"
    respx.get(LIST_URL).mock(return_value=httpx.Response(302, headers={"location": evil}))
    offsite = respx.get(evil)
    with pytest.raises(ProviderError) as ei:
        _provider(tmp_path, naver_theme_sources="mobile_api")._api_themes(5)
    assert ei.value.code == "REDIRECT_OFFSITE"
    assert evil in str(ei.value) and "Location" in str(ei.value)
    assert not offsite.called  # 다른 도메인은 요청하지 않는다


@pytest.mark.mock
@respx.mock
def test_redirect_loop_stops(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(302, headers={"location": LIST_URL + "?page=1&pageSize=100"}))
    with pytest.raises(ProviderError) as ei:
        _provider(tmp_path, naver_theme_sources="mobile_api")._api_themes(5)
    assert ei.value.code == "REDIRECT_LOOP" and LIST_URL in str(ei.value)


@pytest.mark.mock
@respx.mock
def test_redirect_without_location(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(302))
    with pytest.raises(ProviderError) as ei:
        _provider(tmp_path, naver_theme_sources="mobile_api")._api_themes(5)
    assert ei.value.code == "HTTP_302" and "Location" in str(ei.value)


@pytest.mark.mock
@respx.mock
def test_legacy_moved_to_new_site_reports_where(tmp_path):
    """운영에서 본 현상: 기존 테마 목록이 stock.naver.com(자바스크립트 화면)으로 302 이동."""
    respx.get(f"{BASE_URL}/sise/theme.naver").mock(return_value=httpx.Response(302, headers={"location": NEW_SITE}))
    respx.get(NEW_SITE).mock(return_value=httpx.Response(200, content=JS_PAGE,
                                                         headers={"content-type": "text/html; charset=utf-8"}))
    with pytest.raises(ProviderError) as ei:
        _provider(tmp_path, naver_theme_sources="legacy_html").all_themes()
    msg = str(ei.value)
    assert ei.value.code == "ALL_SOURCES_FAILED" and "NO_THEMES" in msg and NEW_SITE in msg


# ── 새 경로 실패 → 기존 경로 ────────────────────────────────────
@pytest.mark.mock
@respx.mock
def test_falls_back_to_legacy_when_api_fails(tmp_path):
    api = respx.get(LIST_URL).mock(return_value=httpx.Response(503))
    respx.get(f"{BASE_URL}/sise/theme.naver").mock(return_value=httpx.Response(
        200, content=_legacy_list_html((536, "2차전지(LFP/리튬인산철)"), (42, "자동차 대표주")),
        headers={"content-type": "text/html;charset=EUC-KR"}))
    det_api = respx.get(f"{LIST_URL}/536")
    det_legacy = respx.get(f"{BASE_URL}/sise/sise_group_detail.naver").mock(return_value=httpx.Response(
        200, content=(FIX / "theme_detail_536.html").read_bytes(), headers={"content-type": "text/html;charset=EUC-KR"}))
    p = _provider(tmp_path, retries=1)
    themes = p.all_themes()
    assert [t.no for t in themes] == [536, 42]
    assert api.call_count == 2  # 새 경로를 재시도(NAVER_MAX_RETRIES)까지 한 뒤 넘어감
    assert p.last_source == "legacy_html" and "HTTP 503" in p.source_errors["mobile_api"]
    members = p.theme_members(536)  # 목록을 받은 기존 경로를 먼저 쓴다
    assert [m.code for m in members] == ["373220", "006400", "247540"]
    assert det_legacy.call_count == 1 and not det_api.called


@pytest.mark.mock
@respx.mock
def test_members_fall_back_per_theme(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(200, json=_json("api_theme_list_page1.json")))
    respx.get(f"{LIST_URL}/536").mock(return_value=httpx.Response(404))
    respx.get(f"{BASE_URL}/sise/sise_group_detail.naver").mock(return_value=httpx.Response(
        200, content=(FIX / "theme_detail_536.html").read_bytes(), headers={"content-type": "text/html;charset=EUC-KR"}))
    p = _provider(tmp_path)
    p.all_themes()
    assert p.last_source == "mobile_api"
    assert [m.code for m in p.theme_members(536)] == ["373220", "006400", "247540"]


@pytest.mark.mock
@respx.mock
def test_all_sources_fail(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(403))
    respx.get(f"{BASE_URL}/sise/theme.naver").mock(return_value=httpx.Response(
        302, headers={"location": "https://example.com/elsewhere"}))
    with pytest.raises(ProviderError) as ei:
        _provider(tmp_path).all_themes()
    msg = str(ei.value)
    assert ei.value.code == "ALL_SOURCES_FAILED"
    assert "mobile_api: HTTP 403" in msg and "legacy_html" in msg and "https://example.com/elsewhere" in msg


@pytest.mark.mock
@respx.mock
def test_source_order_setting(tmp_path):
    api = respx.get(LIST_URL)
    respx.get(f"{BASE_URL}/sise/theme.naver").mock(return_value=httpx.Response(
        200, content=_legacy_list_html((5, "가")), headers={"content-type": "text/html;charset=EUC-KR"}))
    p = _provider(tmp_path, naver_theme_sources="legacy_html,mobile_api")
    assert [t.no for t in p.all_themes()] == [5] and p.last_source == "legacy_html" and not api.called


@pytest.mark.mock
def test_source_setting_validation():
    from pydantic import ValidationError

    assert make_settings(naver_theme_sources=" Mobile_API ,legacy_html,mobile_api").naver_theme_source_list() == [
        "mobile_api", "legacy_html"]
    for bad in ("", "html", "mobile_api,stock_page"):
        with pytest.raises(ValidationError):
            make_settings(naver_theme_sources=bad)


@pytest.mark.mock
@respx.mock
def test_test_connection_reports_source(tmp_path):
    respx.get(LIST_URL).mock(return_value=httpx.Response(200, json=_json("api_theme_list_page1.json")))
    r = _provider(tmp_path).test_connection()
    assert r.ok and r.sample["source"] == "mobile_api" and "265" in r.message


# ── 반영: 출처 기록·번호 체계 변경·부분 미리보기 ─────────────────
class SourcedFake(FakeNaver):
    def __init__(self, data, source="mobile_api", errors=None):
        super().__init__(data)
        self.last_source, self.source_errors = source, errors or {}


@pytest.mark.db
def test_sync_records_source(tdb):  # noqa: F811
    with tdb() as s:
        out = nt.sync(s, SourcedFake(BASE, "legacy_html", {"mobile_api": "[naver] HTTP 503 (code=HTTP_503)"}))
        assert out["source"] == "legacy_html" and "HTTP 503" in out["source_errors"]["mobile_api"]
        st = s.get(SystemSetting, "ops.sync.naver_themes").value
        assert st["state"] == "ok" and st["detail"]["source"] == "legacy_html"
        assert "mobile_api" in st["detail"]["source_errors"]


@pytest.mark.db
def test_renumbered_themes_are_not_applied(tdb):  # noqa: F811
    """번호만 대거 바뀌면(수·연결 수는 그대로) 대량 해제·재등록 대신 실패하고 '주의'로 남긴다."""
    with tdb() as s:
        nt.sync(s, SourcedFake(BASE))
        before = {(ln.theme_id, ln.stock_id, ln.status) for ln in s.scalars(
            select(ThemeStock).where(ThemeStock.origin == "naver"))}
        renumbered = {no + 1000: v for no, v in BASE.items()}
        with pytest.raises(nt.SyncGuardError) as ei:
            nt.sync(s, SourcedFake(renumbered))
        assert "번호" in str(ei.value)
        assert s.scalar(select(Theme).where(Theme.slug == "naver-1101")) is None
        assert {(ln.theme_id, ln.stock_id, ln.status) for ln in s.scalars(
            select(ThemeStock).where(ThemeStock.origin == "naver"))} == before
        checks = {c["id"]: c for c in ops_status.checks(s, nt.now_kst())}
        assert checks["sync_naver_themes"]["status"] == "warning"


@pytest.mark.db
def test_partial_preview_after_full_sync(tdb):  # noqa: F811
    """첫 동기화 뒤에도 {"dry_run": true, "limit": 5} 미리보기는 급감·번호 안전장치에 걸리지 않는다."""
    with tdb() as s:
        nt.sync(s, SourcedFake(BASE))
        out = nt.sync(s, SourcedFake(BASE), dry_run=True, limit=1)
        assert out["themes_received"] == 1
        assert out["themes_retired"] == 0 and out["links_removed"] == 0  # 받지 않은 테마는 '빠짐'이 아님
        assert s.scalar(select(Theme).where(Theme.slug == "naver-102")).status == "active"
        with pytest.raises(ValueError):
            nt.apply_snapshot(s, [], partial=True)  # 부분 반영은 미리보기에서만
