"""금융감독원 OpenDART Provider.

기본 URL https://opendart.fss.or.kr/api
  - corpCode.xml       고유번호 전체(ZIP 안의 CORPCODE.xml)
  - company.json       기업개황
  - list.json          공시검색
  - document.xml       공시서류원본파일(ZIP 안의 {rcept_no}.xml 등) — v0.4 사업보고서 분석
  - fnlttMultiAcnt.json  다중회사 주요계정(최대 100개사) — v0.5 재무 수집
  - fnlttSinglAcntAll.json 단일회사 전체 재무제표(현금흐름표 포함) — v0.5 선택 수집

⚠ 이 개발 세션에서는 opendart.fss.or.kr 접근이 차단되어 실제 응답을 확인하지 못했다.
   엔드포인트·상태코드는 OpenDART 개발가이드(개발 당시 알려진 명세) 기반이며 실제 키로 검증해야 한다.
"""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime
from typing import Any

import httpx

from app.core.timeutil import yyyymmdd
from app.providers.base import (
    AuthError,
    BaseProvider,
    Capability,
    ConnectionTestResult,
    NoDataError,
    NotConfiguredError,
    ProviderError,
    QuotaExceededError,
    RawPayload,
    ResponseFormatError,
    TransientError,
)

BASE_URL = "https://opendart.fss.or.kr/api"

# OpenDART 응답 status
STATUS_OK = "000"
_AUTH = {"010", "011", "012", "901"}  # 미등록 키, 사용 불가 키, 접근 불가 IP, 보유기간 만료
_NODATA = {"013", "014"}  # 조회 데이터 없음, 파일 없음
_QUOTA = {"020"}  # 요청 제한 초과(일 20,000건 수준으로 안내됨)
_TRANSIENT = {"800"}  # 시스템 점검
_BAD_REQUEST = {"021", "100", "101"}
SAMSUNG_CORP_CODE = "00126380"


class DartProvider(BaseProvider):
    code = "dart"
    name = "금융감독원 OpenDART"
    official_docs = "https://opendart.fss.or.kr/"

    def __init__(self, settings, **kw):
        super().__init__(
            settings,
            rate_limit_per_sec=settings.dart_rate_limit_per_sec,
            daily_limit=kw.pop("daily_limit", settings.dart_daily_limit),
            **kw,
        )

    def is_configured(self) -> bool:
        return bool(self.settings.dart_api_key)

    def _key(self) -> str:
        if not self.is_configured():
            raise NotConfiguredError(self.code, "DART_API_KEY 미설정")
        return self.settings.dart_api_key.get_secret_value()  # type: ignore[union-attr]

    def _classify(self, status: str, message: str) -> ProviderError:
        if status in _AUTH:
            return AuthError(self.code, message, code=status)
        if status in _NODATA:
            return NoDataError(self.code, message, code=status)
        if status in _QUOTA:
            return QuotaExceededError(self.code, message, code=status)
        if status in _TRANSIENT:
            return TransientError(self.code, message, code=status)
        return ProviderError(self.code, message, code=status)

    def get_json(self, path: str, params: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
        def parse(resp: httpx.Response) -> tuple[dict[str, Any], bytes]:
            if resp.status_code != 200:
                raise self.http_error(resp)
            try:
                data = resp.json()
            except ValueError:
                raise ResponseFormatError(self.code, "JSON 파싱 실패", code="JSON") from None
            status = str(data.get("status", ""))
            if status != STATUS_OK:
                raise self._classify(status, data.get("message", ""))
            return data, resp.content

        return self.call("GET", f"{BASE_URL}/{path}", endpoint=path, parse=parse,
                         params={"crtfc_key": self._key(), **params})

    # ── 데이터셋 ───────────────────────────────────────────────
    def corp_codes(self) -> list[dict[str, Any]]:
        """전체 고유번호 목록. 상장사는 stock_code 가 6자리로 채워져 있다."""

        def parse(resp: httpx.Response) -> bytes:
            if resp.status_code != 200:
                raise self.http_error(resp)
            content = resp.content
            if content[:2] != b"PK":  # ZIP 이 아니면 오류 응답(XML/JSON)
                status, msg = _parse_status(content)
                raise self._classify(status or "unknown", msg or "ZIP 이 아닌 응답")
            return content

        content = self.call("GET", f"{BASE_URL}/corpCode.xml", endpoint="corpCode.xml", parse=parse,
                            params={"crtfc_key": self._key()}, use_cache=False)
        self.save_raw(RawPayload("corp_code", content, "application/zip"))
        return parse_corp_code_zip(content)

    def company(self, corp_code: str) -> dict[str, Any]:
        data, raw = self.get_json("company.json", {"corp_code": corp_code})
        self.save_raw(RawPayload("company", raw, "application/json", request_meta={"corp_code": corp_code}))
        return data

    def disclosures(self, begin: date, end: date, *, corp_code: str | None = None, page_count: int = 100,
                    **filters: str) -> list[dict[str, Any]]:
        """공시검색. page_count 최대 100. 전체 페이지를 순회한다."""
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            params: dict[str, Any] = {"bgn_de": yyyymmdd(begin), "end_de": yyyymmdd(end),
                                      "page_no": page, "page_count": page_count, **filters}
            if corp_code:
                params["corp_code"] = corp_code
            try:
                data, raw = self.get_json("list.json", params)
            except NoDataError:
                break
            self.save_raw(RawPayload("disclosure_list", raw, "application/json", as_of=end, request_meta=params))
            out.extend(data.get("list") or [])
            total_page = int(data.get("total_page") or 1)
            if page >= total_page:
                break
            page += 1
        return out

    def business_reports(self, corp_code: str, begin: date, end: date) -> list[dict[str, Any]]:
        """정기공시 중 사업보고서(A001), 정정 시 최종본만. corp_code 지정 시 기간 제한이 완화된다(공식 안내)."""
        return self.disclosures(begin, end, corp_code=corp_code, pblntf_ty="A", pblntf_detail_ty="A001",
                                last_reprt_at="Y")

    def document(self, rcept_no: str, *, as_of: date | None = None) -> tuple[bytes, int | None]:
        """공시서류 원본 ZIP. 원본은 보관소에 저장하고 (ZIP 바이트, storage_object_id)를 돌려준다."""

        def parse(resp: httpx.Response) -> bytes:
            if resp.status_code != 200:
                raise self.http_error(resp)
            content = resp.content
            if content[:2] != b"PK":
                status, msg = _parse_status(content)
                raise self._classify(status or "unknown", msg or "ZIP 이 아닌 응답")
            return content

        content = self.call("GET", f"{BASE_URL}/document.xml", endpoint="document.xml", parse=parse,
                            params={"crtfc_key": self._key(), "rcept_no": rcept_no}, use_cache=False)
        sid = self.save_raw(RawPayload("document", content, "application/zip", as_of=as_of,
                                       request_meta={"rcept_no": rcept_no}))
        return content, sid

    def multi_accounts(self, corp_codes: list[str], bsns_year: int, reprt_code: str) -> list[dict[str, Any]]:
        """다중회사 주요계정. reprt_code: 11013 1분기, 11012 반기, 11014 3분기, 11011 사업보고서.

        한 응답에 연결(CFS)·별도(OFS) 행이 함께 온다. 자료가 없으면 빈 목록.
        """
        if not 1 <= len(corp_codes) <= 100:
            raise ValueError("corp_codes 는 1~100개")
        params = {"corp_code": ",".join(corp_codes), "bsns_year": str(bsns_year), "reprt_code": reprt_code}
        try:
            data, raw = self.get_json("fnlttMultiAcnt.json", params)
        except NoDataError:
            return []
        self.save_raw(RawPayload("financial_multi", raw, "application/json",
                                 request_meta={"bsns_year": bsns_year, "reprt_code": reprt_code,
                                               "corp_count": len(corp_codes)}))
        return list(data.get("list") or [])

    def full_statements(self, corp_code: str, bsns_year: int, reprt_code: str, fs_div: str = "CFS"
                        ) -> list[dict[str, Any]]:
        """단일회사 전체 재무제표(재무상태표·손익·현금흐름 등). fs_div: CFS 연결 | OFS 별도."""
        params = {"corp_code": corp_code, "bsns_year": str(bsns_year), "reprt_code": reprt_code, "fs_div": fs_div}
        try:
            data, raw = self.get_json("fnlttSinglAcntAll.json", params)
        except NoDataError:
            return []
        self.save_raw(RawPayload("financial_full", raw, "application/json", request_meta=params))
        return list(data.get("list") or [])

    def capabilities(self) -> list[Capability]:
        return [
            Capability("corp_code", "고유번호", "corpCode.xml", True, "ZIP/XML 전체 목록"),
            Capability("company", "기업개황", "company.json", True),
            Capability("disclosure_list", "공시검색", "list.json", True, "page_count 최대 100"),
            Capability("document", "공시서류원본파일", "document.xml", True, "ZIP, v0.4(실호출 미확인)"),
            Capability("multi_account", "다중회사 주요계정", "fnlttMultiAcnt.json", True,
                       "100개사/호출, v0.5(실호출 미확인)"),
            Capability("full_statements", "단일회사 전체 재무제표", "fnlttSinglAcntAll.json", True,
                       "현금흐름 계정, v0.5(실호출 미확인)"),
            Capability("xbrl", "재무제표 원본/XBRL", "fnlttXbrl.xml", False, "v0.5 예정"),
            Capability("major_reports", "주요사항보고서", "(DS005 계열)", False, "v0.4 예정"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        if not self.is_configured():
            return ConnectionTestResult(self.code, False, "not_configured", "DART_API_KEY 미설정")
        try:
            data = self.company(SAMSUNG_CORP_CODE)
        except AuthError as e:
            return ConnectionTestResult(self.code, False, "auth_failed", str(e), "company.json")
        except ProviderError as e:
            return ConnectionTestResult(self.code, False, "error", str(e), "company.json")
        return ConnectionTestResult(self.code, True, "ok", "기업개황 조회 성공", "company.json",
                                    sample={"corp_name": data.get("corp_name"), "stock_code": data.get("stock_code")})


def _parse_status(content: bytes) -> tuple[str | None, str | None]:
    text = content.decode("utf-8", errors="replace").strip()
    if text.startswith("{"):
        import json

        try:
            d = json.loads(text)
            return str(d.get("status")), d.get("message")
        except ValueError:
            return None, None
    try:
        root = ET.fromstring(text)
        return root.findtext(".//status"), root.findtext(".//message")
    except ET.ParseError:
        return None, None


def parse_corp_code_zip(content: bytes) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = next((n for n in zf.namelist() if n.lower().endswith(".xml")), zf.namelist()[0])
        xml = zf.read(name)
    root = ET.fromstring(xml)
    out = []
    for el in root.iter("list"):
        stock_code = (el.findtext("stock_code") or "").strip()
        modify = (el.findtext("modify_date") or "").strip()
        out.append({
            "corp_code": (el.findtext("corp_code") or "").strip(),
            "corp_name": (el.findtext("corp_name") or "").strip(),
            "corp_eng_name": (el.findtext("corp_eng_name") or "").strip() or None,
            "stock_code": stock_code or None,
            "modify_date": datetime.strptime(modify, "%Y%m%d").date() if len(modify) == 8 else None,
        })
    return out
