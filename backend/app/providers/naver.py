"""네이버 증권 테마 페이지 Provider(웹 페이지 읽기, 공개 API 아님).

- 테마 목록   https://finance.naver.com/sise/theme.naver?page=N
- 테마 상세   https://finance.naver.com/sise/sise_group_detail.naver?type=theme&no=N

개인·지인용 비공개 서비스 내부에서만 쓴다(공개 웹 게시 아님, data_licenses naver/theme_list).
예의 있게 읽는다: 요청 사이 NAVER_REQUEST_INTERVAL_SECONDS(기본 1.5초) 대기, 식별용 User-Agent,
요청별 NAVER_MAX_RETRIES 회 재시도 후 실패하면 작업을 중단한다. 인증키는 없다.

⚠ 이 개발 세션에서는 finance.naver.com 접근이 차단되어 실제 페이지를 열어 보지 못했다.
   파서는 알려진 페이지 구조(테마 링크 sise_group_detail.naver?type=theme&no=, 종목 링크 /item/main.naver?code=,
   편입 사유 p.info_txt)를 기준으로 하며, 구조가 바뀌어 결과가 비거나 크게 줄면 동기화가 반영 없이 실패한다.
   운영 서버에서 {"dry_run": true} 로 한 번 확인한다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html import unescape
from html.parser import HTMLParser

import httpx

from app.providers.base import (
    BaseProvider,
    Capability,
    ConnectionTestResult,
    ProviderError,
    ResponseFormatError,
)

BASE_URL = "https://finance.naver.com"
LIST_PATH = "/sise/theme.naver"
DETAIL_PATH = "/sise/sise_group_detail.naver"

_THEME_HREF = re.compile(r"sise_group_detail\.naver\?[^\"']*?type=theme[^\"']*?[?&]no=(\d+)|"
                         r"sise_group_detail\.naver\?[^\"']*?no=(\d+)[^\"']*?type=theme")
_PAGE_HREF = re.compile(r"theme\.naver\?[^\"']*?page=(\d+)")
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


class NaverFinanceProvider(BaseProvider):
    code = "naver"
    name = "네이버 증권 테마(웹 페이지)"
    official_docs = "https://finance.naver.com/sise/theme.naver"
    dedupe_ttl_seconds = 0.0

    def __init__(self, settings, **kw):
        kw.pop("daily_limit", None)
        super().__init__(settings, rate_limit_per_sec=1.0 / settings.naver_request_interval_seconds, **kw)

    def is_configured(self) -> bool:
        return True  # 인증키 없음

    def default_rate_limit(self) -> float:
        return 1.0 / self.settings.naver_request_interval_seconds

    def _get(self, path: str, params: dict[str, object], endpoint: str) -> str:
        def parse(resp: httpx.Response) -> str:
            if resp.status_code != 200:
                raise self.http_error(resp)
            declared = None
            ctype = resp.headers.get("content-type", "")
            if "charset=" in ctype.lower():
                declared = ctype.lower().split("charset=")[-1].split(";")[0].strip()
            text = decode_html(resp.content, declared)
            if "<html" not in text[:4000].lower() and "<table" not in text.lower():
                raise ResponseFormatError(self.code, "HTML 이 아닌 응답", code="NOT_HTML")
            return text

        return self.call("GET", f"{BASE_URL}{path}", endpoint=endpoint, parse=parse, params=params,
                         headers={"User-Agent": self.settings.naver_user_agent,
                                  "Accept-Language": "ko-KR,ko;q=0.9"},
                         max_retries=self.settings.naver_max_retries, use_cache=False)

    def theme_list_page(self, page: int) -> tuple[list[NaverTheme], int]:
        return parse_theme_list(self._get(LIST_PATH, {"page": page}, "theme.naver"))

    def theme_members(self, no: int) -> list[NaverMember]:
        return parse_theme_detail(self._get(DETAIL_PATH, {"type": "theme", "no": no}, "sise_group_detail.naver"))

    def all_themes(self, *, max_pages: int = 50) -> list[NaverTheme]:
        themes, last = self.theme_list_page(1)
        seen = {t.no for t in themes}
        for page in range(2, min(last, max_pages) + 1):
            more, _ = self.theme_list_page(page)
            for t in more:
                if t.no not in seen:
                    seen.add(t.no)
                    themes.append(t)
        return themes

    def capabilities(self) -> list[Capability]:
        return [
            Capability("theme_list", "테마 목록", "sise/theme.naver", True, "웹 페이지, 1.5초 간격"),
            Capability("theme_detail", "테마별 종목·편입 사유", "sise/sise_group_detail.naver", True, "웹 페이지"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        try:
            themes, last = self.theme_list_page(1)
        except ProviderError as e:
            return ConnectionTestResult(self.code, False, "error", str(e), "theme.naver")
        if not themes:
            return ConnectionTestResult(self.code, False, "error", "테마 링크를 찾지 못했습니다(페이지 구조 변경?)",
                                        "theme.naver")
        return ConnectionTestResult(self.code, True, "ok", f"테마 목록 1쪽 {len(themes)}개, 마지막 쪽 {last}",
                                    "theme.naver", sample={"first": themes[0].name})
