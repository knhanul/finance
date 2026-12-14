"""네이버 증권 테마 Provider.

출처는 두 가지이고, NAVER_THEME_SOURCES 순서대로 쓴다(기본: 새 경로 → 기존 경로).

1. mobile_api — 네이버 증권 새 사이트(stock.naver.com)가 쓰는 공개 JSON(로그인·키 없음)
   - 테마 목록   https://m.stock.naver.com/api/stocks/theme?page=N&pageSize=100
                 → {"groups": [{"no", "name", "totalCount", ...}], "totalCount": ...}
   - 테마 종목   https://m.stock.naver.com/api/stocks/theme/{no}?page=N&pageSize=100
                 → {"stocks": [{"itemCode", "stockName", ...}], "themeItemInfoMap": {종목코드: 편입 사유},
                    "totalCount": ...}
   - 테마 번호는 기존 finance.naver.com 의 no= 와 같은 번호다(slug naver-<번호> 그대로).
2. legacy_html — 기존 웹 페이지(EUC-KR HTML)
   - 테마 목록   https://finance.naver.com/sise/theme.naver?page=N
   - 테마 상세   https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no=N
   - 2026-12 부터 테마 목록이 https://stock.naver.com/market/stock/kr/theme 로 302 이동되기 시작했다.

리다이렉트는 네이버 도메인(naver.com, *.naver.com) 안에서만 따라가고(최대 5번), 다른 도메인이면
이동할 주소(Location)를 오류 메시지에 남기고 실패한다. 한 출처가 실패하면 다음 출처로 넘어가며,
모든 출처가 실패하면 출처별 오류를 모아 작업을 실패시킨다.

개인·지인용 비공개 서비스 내부에서만 쓴다(공개 웹 게시 아님, data_licenses naver/theme_list).
예의 있게 읽는다: 요청 사이 NAVER_REQUEST_INTERVAL_SECONDS(기본 1.5초) 대기, 식별용 User-Agent,
요청별 NAVER_MAX_RETRIES 회 재시도 후 실패하면 그 출처를 포기한다. 인증키는 없다.

⚠ 개발 세션에서는 네이버 접근이 차단되어 실제 응답을 열어 보지 못했다. JSON 주소와 필드는 같은 API 를 쓰는
   공개 코드 여러 곳(2026-10 이후 실측 고정본 포함)에서 확인했다. 운영 서버에서 {"dry_run": true} 로 먼저 확인한다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from app.providers.base import (
    BaseProvider,
    Capability,
    ConnectionTestResult,
    ProviderError,
    ResponseFormatError,
)

BASE_URL = "https://finance.naver.com"
API_BASE_URL = "https://m.stock.naver.com/api/stocks"
API_PAGE_SIZE = 100  # 이보다 크면 API 가 HTTP 400 을 준다
MAX_REDIRECTS = 5
SOURCES = ("mobile_api", "legacy_html")
LIST_PATH = "/sise/theme.naver"
DETAIL_PATH = "/sise/sise_group_detail.naver"

_THEME_HREF = re.compile(r"sise_group_detail\.naver\?[^\"']*?type=theme[^\"']*?[?&]no=(\d+)|"
                         r"sise_group_detail\.naver\?[^\"']*?no=(\d+)[^\"']*?type=theme")
_PAGE_HREF = re.compile(r"theme\.naver\?[^\"']*?page=(\d+)")
_CODE = re.compile(r"^[0-9A-Z]{6}$")
_ITEM_HREF = re.compile(r"/item/main\.naver\?[^\"']*?code=([0-9A-Z]{6})")
_CHARSET = re.compile(rb"charset=[\"']?([A-Za-z0-9_-]+)", re.I)


@dataclass
class NaverTheme:
    no: int
    name: str


@dataclass
class NaverMember:
    code: str
    name: str
    reason: str | None = None


@dataclass
class _Cell:
    text: list[str] = field(default_factory=list)


def decode_html(content: bytes, declared: str | None = None) -> str:
    """네이버 증권 페이지는 EUC-KR(CP949). 선언된 문자셋을 따르되 euc-kr 은 cp949 로 읽는다."""
    enc = (declared or "").lower()
    if not enc:
        m = _CHARSET.search(content[:2048])
        enc = m.group(1).decode().lower() if m else "cp949"
    if enc in ("euc-kr", "euckr", "ks_c_5601-1987", "x-windows-949", "ms949"):
        enc = "cp949"
    try:
        return content.decode(enc, errors="replace")
    except LookupError:
        return content.decode("cp949", errors="replace")


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", unescape(s or "")).strip()


class _LinkCollector(HTMLParser):
    """<a href> 와 그 안의 글자를 모은다."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):  # type: ignore[no-untyped-def]
        if tag == "a":
            self._href = dict(attrs).get("href") or ""
            self._buf = []

    def handle_data(self, data):  # type: ignore[no-untyped-def]
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):  # type: ignore[no-untyped-def]
        if tag == "a" and self._href is not None:
            self.links.append((self._href, _squash("".join(self._buf))))
            self._href = None


def parse_theme_list(html: str) -> tuple[list[NaverTheme], int]:
    """테마 목록 한 페이지 → (테마들, 마지막 페이지 번호). 같은 번호는 한 번만."""
    p = _LinkCollector()
    p.feed(html)
    out: list[NaverTheme] = []
    seen: set[int] = set()
    last_page = 1
    for href, text in p.links:
        href = unescape(href)
        m = _THEME_HREF.search(href)
        if m:
            no = int(m.group(1) or m.group(2))
            if no not in seen and text:
                seen.add(no)
                out.append(NaverTheme(no=no, name=text[:100]))
            continue
        pm = _PAGE_HREF.search(href)
        if pm:
            last_page = max(last_page, int(pm.group(1)))
    return out, last_page


class _DetailParser(HTMLParser):
    """테마 상세의 종목 표(class 에 type_5)에서 종목 링크와 편입 사유(p.info_txt)를 읽는다.

    종목 표를 찾지 못하면 문서 전체의 종목 링크를 쓴다(표 class 가 바뀐 경우 대비).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[NaverMember] = []
        self.fallback: list[NaverMember] = []
        self.found_table = False
        self._table_depth = 0  # 종목 표 안의 table 중첩 깊이(0 = 밖)
        self._row: NaverMember | None = None
        self._a_code: str | None = None
        self._a_buf: list[str] = []
        self._reason_depth = 0
        self._reason_buf: list[str] = []

    @staticmethod
    def _classes(attrs) -> list[str]:  # type: ignore[no-untyped-def]
        return (dict(attrs).get("class") or "").split()

    def handle_starttag(self, tag, attrs):  # type: ignore[no-untyped-def]
        if tag == "table":
            if self._table_depth:
                self._table_depth += 1
            elif "type_5" in self._classes(attrs):
                self._table_depth = 1
                self.found_table = True
        elif tag == "tr" and self._table_depth == 1:
            self._flush_row()
            self._row = None
        elif tag == "a":
            m = _ITEM_HREF.search(unescape(dict(attrs).get("href") or ""))
            if m:
                self._a_code, self._a_buf = m.group(1), []
        elif tag == "p" and "info_txt" in self._classes(attrs):
            self._reason_depth, self._reason_buf = 1, []
        elif self._reason_depth and tag == "p":
            self._reason_depth += 1

    def handle_data(self, data):  # type: ignore[no-untyped-def]
        if self._a_code is not None:
            self._a_buf.append(data)
        if self._reason_depth:
            self._reason_buf.append(data)

    def handle_endtag(self, tag):  # type: ignore[no-untyped-def]
        if tag == "a" and self._a_code is not None:
            name = _squash("".join(self._a_buf))
            member = NaverMember(code=self._a_code, name=name[:200])
            self._a_code = None
            if name:
                self.fallback.append(member)
                if self._table_depth and self._row is None:
                    self._row = member
        elif tag == "p" and self._reason_depth:
            self._reason_depth -= 1
            if not self._reason_depth and self._table_depth and self._row is not None:
                reason = _squash("".join(self._reason_buf))
                if reason and not self._row.reason:
                    self._row.reason = reason[:1000]
        elif tag == "table" and self._table_depth:
            self._table_depth -= 1
            if not self._table_depth:
                self._flush_row()

    def _flush_row(self) -> None:
        if self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def result(self) -> list[NaverMember]:
        self._flush_row()
        src = self.rows if self.found_table else self.fallback
        out: dict[str, NaverMember] = {}
        for m in src:
            out.setdefault(m.code, m)
        return list(out.values())


def parse_theme_detail(html: str) -> list[NaverMember]:
    p = _DetailParser()
    p.feed(html)
    p.close()
    return p.result()


# ── 새 경로(JSON) 파서 ───────────────────────────────────────────
def _as_int(v: Any) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def parse_api_theme_list(data: Any) -> tuple[list[NaverTheme], int | None]:
    """m.stock.naver.com/api/stocks/theme 응답 → (테마들, 전체 테마 수). 형태가 다르면 ValueError."""
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ValueError("groups 목록이 없습니다")
    out: list[NaverTheme] = []
    for g in data["groups"]:
        if not isinstance(g, dict):
            continue
        no, name = _as_int(g.get("no")), _squash(str(g.get("name") or ""))
        if no is not None and no > 0 and name:
            out.append(NaverTheme(no=no, name=name[:100]))
    return out, _as_int(data.get("totalCount"))


def parse_api_theme_detail(data: Any) -> tuple[list[NaverMember], int | None]:
    """m.stock.naver.com/api/stocks/theme/{no} 응답 → (편입 종목, 전체 종목 수). 형태가 다르면 ValueError."""
    if not isinstance(data, dict) or not isinstance(data.get("stocks"), list):
        raise ValueError("stocks 목록이 없습니다")
    reasons = data.get("themeItemInfoMap")
    reasons = reasons if isinstance(reasons, dict) else {}
    out: list[NaverMember] = []
    for st in data["stocks"]:
        if not isinstance(st, dict):
            continue
        code = str(st.get("itemCode") or "").strip().upper()
        name = _squash(str(st.get("stockName") or ""))
        if not _CODE.match(code) or not name:
            continue
        reason = _squash(str(reasons.get(code) or "")) or None
        out.append(NaverMember(code=code, name=name[:200], reason=reason[:1000] if reason else None))
    return out, _as_int(data.get("totalCount"))


def is_naver_host(url: str) -> bool:
    """네이버 도메인(naver.com, *.naver.com)의 http(s) 주소인지. 사용자 정보가 든 주소는 거절."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme not in ("https", "http") or "@" in parts.netloc:
        return False
    return host == "naver.com" or host.endswith(".naver.com")


class _Redirect(ProviderError):
    """3xx 응답(내부 신호). location 은 절대 주소."""

    def __init__(self, provider: str, status: int, location: str):
        self.status, self.location = status, location
        super().__init__(provider, f"HTTP {status} → {location}", code=f"HTTP_{status}", retryable=False)


class NaverFinanceProvider(BaseProvider):
    code = "naver"
    name = "네이버 증권 테마"
    official_docs = "https://stock.naver.com/market/stock/kr/theme"
    dedupe_ttl_seconds = 0.0

    def __init__(self, settings, **kw):
        kw.pop("daily_limit", None)
        super().__init__(settings, rate_limit_per_sec=1.0 / settings.naver_request_interval_seconds, **kw)
        self.sources: tuple[str, ...] = tuple(settings.naver_theme_source_list())
        #: 이번 실행에서 테마 목록을 실제로 받은 출처(mobile_api | legacy_html)
        self.last_source: str | None = None
        #: 앞 출처가 실패해 넘어간 경우의 오류(출처 → 메시지)
        self.source_errors: dict[str, str] = {}
        self.last_hops: list[str] = []

    def is_configured(self) -> bool:
        return True  # 인증키 없음

    def default_rate_limit(self) -> float:
        return 1.0 / self.settings.naver_request_interval_seconds

    # ── 요청(리다이렉트는 네이버 도메인 안에서만) ────────────────
    def _fetch(self, url: str, params: dict[str, object] | None, endpoint: str, *, accept: str,
               parse_ok) -> Any:  # type: ignore[no-untyped-def]
        """GET. 3xx 는 Location 을 직접 따라간다(네이버 도메인만, 최대 MAX_REDIRECTS 번)."""
        current, current_params = url, params
        hops: list[str] = []
        self.last_hops = hops  # 마지막 요청이 거쳐 간 주소(오류 메시지용)
        while True:
            def parse(resp: httpx.Response) -> Any:
                if 300 <= resp.status_code < 400:
                    loc = (resp.headers.get("location") or "").strip()
                    if not loc:
                        raise ProviderError(self.code, f"HTTP {resp.status_code}: 이동할 주소(Location) 없음",
                                            code=f"HTTP_{resp.status_code}")
                    raise _Redirect(self.code, resp.status_code, urljoin(str(resp.request.url), loc))
                if resp.status_code != 200:
                    raise self.http_error(resp)
                return parse_ok(resp)

            try:
                result = self.call("GET", current, endpoint=endpoint, parse=parse, params=current_params,
                                   headers={"User-Agent": self.settings.naver_user_agent,
                                            "Accept": accept, "Accept-Language": "ko-KR,ko;q=0.9"},
                                   max_retries=self.settings.naver_max_retries, use_cache=False)
            except _Redirect as r:
                if not is_naver_host(r.location):
                    raise ProviderError(self.code, f"HTTP {r.status}: 네이버 밖 주소로 이동해 중단 "
                                        f"(Location: {r.location})", code="REDIRECT_OFFSITE") from None
                hops.append(r.location)
                if len(hops) > MAX_REDIRECTS:
                    raise ProviderError(self.code, f"리다이렉트가 {MAX_REDIRECTS}번을 넘음 "
                                        f"(마지막 Location: {r.location})", code="REDIRECT_LOOP") from None
                current, current_params = r.location, None  # Location 에 쿼리가 들어 있다
                continue
            except ResponseFormatError as e:
                if hops:  # 이동한 곳이 예상한 형태가 아니면 어디로 갔는지 남긴다
                    raise ResponseFormatError(self.code, f"{_strip_prefix(e)} (이동한 주소: {' → '.join(hops)})",
                                              code=e.code) from None
                raise
            return result

    def _get_html(self, path: str, params: dict[str, object], endpoint: str) -> str:
        def parse_ok(resp: httpx.Response) -> str:
            declared = None
            ctype = resp.headers.get("content-type", "")
            if "charset=" in ctype.lower():
                declared = ctype.lower().split("charset=")[-1].split(";")[0].strip()
            text = decode_html(resp.content, declared)
            if "<html" not in text[:4000].lower() and "<table" not in text.lower():
                raise ResponseFormatError(self.code, "HTML 이 아닌 응답", code="NOT_HTML")
            return text

        return self._fetch(f"{BASE_URL}{path}", params, endpoint, accept="text/html", parse_ok=parse_ok)

    def _get_json(self, path: str, params: dict[str, object], endpoint: str) -> Any:
        def parse_ok(resp: httpx.Response) -> Any:
            try:
                return json.loads(resp.content.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ResponseFormatError(self.code, "JSON 이 아닌 응답", code="NOT_JSON") from None

        return self._fetch(f"{API_BASE_URL}{path}", params, endpoint, accept="application/json", parse_ok=parse_ok)

    # ── 기존 경로(HTML) ──────────────────────────────────────────
    def theme_list_page(self, page: int) -> tuple[list[NaverTheme], int]:
        return parse_theme_list(self._get_html(LIST_PATH, {"page": page}, "theme.naver"))

    def _legacy_members(self, no: int) -> list[NaverMember]:
        return parse_theme_detail(self._get_html(DETAIL_PATH, {"type": "theme", "no": no}, "sise_group_detail.naver"))

    def _legacy_themes(self, max_pages: int) -> list[NaverTheme]:
        themes, last = self.theme_list_page(1)
        seen = {t.no for t in themes}
        for page in range(2, min(last, max_pages) + 1):
            more, _ = self.theme_list_page(page)
            for t in more:
                if t.no not in seen:
                    seen.add(t.no)
                    themes.append(t)
        return themes

    # ── 새 경로(JSON) ────────────────────────────────────────────
    def _api_page(self, path: str, page: int, endpoint: str, parser):  # type: ignore[no-untyped-def]
        data = self._get_json(path, {"page": page, "pageSize": API_PAGE_SIZE}, endpoint)
        try:
            return parser(data)
        except ValueError as e:
            raise ResponseFormatError(self.code, f"{endpoint} 응답 형태가 다릅니다: {e}", code="BAD_JSON") from None

    def _api_themes(self, max_pages: int) -> list[NaverTheme]:
        themes: list[NaverTheme] = []
        seen: set[int] = set()
        for page in range(1, max_pages + 1):
            got, total = self._api_page("/theme", page, "api/stocks/theme", parse_api_theme_list)
            for t in got:
                if t.no not in seen:
                    seen.add(t.no)
                    themes.append(t)
            if len(got) < API_PAGE_SIZE or (total is not None and len(themes) >= total):
                break
        return themes

    def _api_members(self, no: int, max_pages: int = 10) -> list[NaverMember]:
        out: dict[str, NaverMember] = {}
        for page in range(1, max_pages + 1):
            got, total = self._api_page(f"/theme/{int(no)}", page, "api/stocks/theme/{no}", parse_api_theme_detail)
            for m in got:
                out.setdefault(m.code, m)
            if len(got) < API_PAGE_SIZE or (total is not None and len(out) >= total):
                break
        return list(out.values())

    # ── 공개 메서드(출처 순서대로, 실패하면 다음 출처) ───────────
    def _themes_from(self, source: str, max_pages: int) -> list[NaverTheme]:
        return self._api_themes(max_pages) if source == "mobile_api" else self._legacy_themes(max_pages)

    def _members_from(self, source: str, no: int) -> list[NaverMember]:
        return self._api_members(no) if source == "mobile_api" else self._legacy_members(no)

    def all_themes(self, *, max_pages: int = 50) -> list[NaverTheme]:
        self.last_source, self.source_errors = None, {}
        for source in self.sources:
            try:
                themes = self._themes_from(source, max_pages)
                if not themes:
                    moved = f" (이동한 주소: {' → '.join(self.last_hops)})" if self.last_hops else ""
                    raise ResponseFormatError(self.code, f"테마를 하나도 찾지 못했습니다(구조 변경?){moved}",
                                              code="NO_THEMES")
            except ProviderError as e:
                self.source_errors[source] = str(e)
                continue
            self.last_source = source
            return themes
        detail = "; ".join(f"{k}: {_strip_prefix(v)}" for k, v in self.source_errors.items())
        raise ProviderError(self.code, f"모든 출처에서 테마 목록을 받지 못했습니다 — {detail}",
                            code="ALL_SOURCES_FAILED")

    def theme_members(self, no: int) -> list[NaverMember]:
        """목록을 받은 출처를 먼저 쓰고, 실패하면 남은 출처로 넘어간다(테마 번호는 두 출처가 같다)."""
        order = list(self.sources)
        if self.last_source in order:
            order.remove(self.last_source)
            order.insert(0, self.last_source)
        errors: list[str] = []
        for source in order:
            try:
                return self._members_from(source, no)
            except ProviderError as e:
                errors.append(f"{source}: {_strip_prefix(e)}")
        raise ProviderError(self.code, f"테마 {no} 종목을 받지 못했습니다 — {'; '.join(errors)}",
                            code="ALL_SOURCES_FAILED")

    def capabilities(self) -> list[Capability]:
        return [
            Capability("theme_list", "테마 목록", "m.stock.naver.com/api/stocks/theme (대체: sise/theme.naver)",
                       True, "공개 JSON, 1.5초 간격"),
            Capability("theme_detail", "테마별 종목·편입 사유",
                       "m.stock.naver.com/api/stocks/theme/{no} (대체: sise/sise_group_detail.naver)", True,
                       "공개 JSON, 1.5초 간격"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        errors: list[str] = []
        for source in self.sources:
            try:
                if source == "mobile_api":
                    themes, total = self._api_page("/theme", 1, "api/stocks/theme", parse_api_theme_list)
                    info = f"전체 {total}개" if total is not None else ""
                else:
                    themes, last = self.theme_list_page(1)
                    info = f"마지막 쪽 {last}"
            except ProviderError as e:
                errors.append(f"{source}: {_strip_prefix(e)}")
                continue
            if themes:
                msg = f"[{source}] 테마 목록 1쪽 {len(themes)}개 {info}".strip()
                return ConnectionTestResult(self.code, True, "ok", msg, source,
                                            sample={"first": themes[0].name, "source": source})
            errors.append(f"{source}: 테마 링크를 찾지 못했습니다(구조 변경?)")
        return ConnectionTestResult(self.code, False, "error", "; ".join(errors), ",".join(self.sources))


def _strip_prefix(e: Exception | str) -> str:
    """'[naver] 메시지 (code=X)' 에서 앞의 '[naver] ' 를 뗀다(여러 오류를 이어 붙일 때 읽기 쉽게)."""
    s = str(e)
    return s[len("[naver] "):] if s.startswith("[naver] ") else s
