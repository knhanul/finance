"""공공데이터포털(data.go.kr) 금융위원회 API Provider.

대상 서비스(기본 URL https://apis.data.go.kr/1160100, V2 명세):
  - GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2   주식시세정보
  - GetKrxListedInfoService_V2/getItemInfo_V2               KRX상장종목정보
  - GetMarketIndexInfoService_V2/getStockMarketIndex_V2     지수시세정보

⚠ 이 개발 세션에서는 apis.data.go.kr 접근이 네트워크 정책으로 차단되어 실제 응답을 확인하지 못했다.
   서비스 경로·파라미터·필드명은 공공데이터포털 활용가이드(개발 당시 알려진 명세)를 기반으로 하며,
   docs/API_CAPABILITY_MATRIX.md 에 '검증 필요'로 표시했다. 실제 키로 test_connection 수행 후 확정한다.

데이터 특성: 기준일(basDt) 다음 영업일 오후에 갱신되는 지연 데이터(실시간 아님).
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from datetime import date
from typing import Any
from urllib.parse import unquote

import httpx

from app.core.timeutil import parse_yyyymmdd, yyyymmdd
from app.providers.base import (
    AuthError,
    BaseProvider,
    Capability,
    ConnectionTestResult,
    NotConfiguredError,
    ProviderError,
    QuotaExceededError,
    RateLimitError,
    RawPayload,
    ResponseFormatError,
    TransientError,
)

log = logging.getLogger(__name__)

BASE_URL = "https://apis.data.go.kr/1160100"
EP_STOCK_PRICE = "GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"
EP_LISTED = "GetKrxListedInfoService_V2/getItemInfo_V2"
EP_MARKET_INDEX = "GetMarketIndexInfoService_V2/getStockMarketIndex_V2"

PAGE_SIZE = 1000

# 공공데이터포털 공통 오류코드(returnReasonCode / resultCode)
_AUTH_CODES = {"20", "30", "31", "32", "33"}  # 서비스 접근거부, 미등록 키, 기한만료, 미등록 IP 등
_QUOTA_CODES = {"22"}  # LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR
_TRANSIENT_CODES = {"01", "02", "04", "05"}  # 어플리케이션/DB/HTTP/서비스 타임아웃 오류
_NODATA_CODES = {"03"}


class PublicDataProvider(BaseProvider):
    code = "public_data"
    name = "공공데이터포털(금융위원회)"
    official_docs = "https://www.data.go.kr/"

    def __init__(self, settings, **kw):
        super().__init__(
            settings,
            rate_limit_per_sec=settings.public_data_rate_limit_per_sec,
            daily_limit=kw.pop("daily_limit", settings.public_data_daily_limit),
            **kw,
        )

    def is_configured(self) -> bool:
        return bool(self.settings.public_data_service_key)

    def _service_key(self) -> str:
        if not self.is_configured():
            raise NotConfiguredError(self.code, "PUBLIC_DATA_SERVICE_KEY 미설정")
        key = self.settings.public_data_service_key.get_secret_value()  # type: ignore[union-attr]
        # Encoding 키가 입력된 경우 이중 인코딩을 피하기 위해 디코딩한다.
        return unquote(key) if "%" in key else key

    # ── 공통 호출 ──────────────────────────────────────────────
    def fetch_page(self, operation: str, params: dict[str, Any], page_no: int, rows: int = PAGE_SIZE
                   ) -> tuple[list[dict[str, Any]], int, bytes]:
        q = {
            "serviceKey": self._service_key(),
            "resultType": "json",
            "pageNo": page_no,
            "numOfRows": rows,
            **params,
        }

        def parse(resp: httpx.Response) -> tuple[list[dict[str, Any]], int, bytes]:
            return self._parse(resp)

        items, total, raw = self.call("GET", f"{BASE_URL}/{operation}", endpoint=operation, parse=parse, params=q)
        return items, total, raw

    def iterate(self, operation: str, params: dict[str, Any], *, dataset: str, as_of: date | None = None,
                page_size: int = PAGE_SIZE) -> Iterator[dict[str, Any]]:
        """totalCount 기준으로 모든 페이지를 순회한다. 각 페이지 원본은 보관한다."""
        page = 1
        seen = 0
        while True:
            items, total, raw = self.fetch_page(operation, params, page, page_size)
            self.save_raw(RawPayload(dataset, raw, "application/json", as_of=as_of,
                                     request_meta={"operation": operation, "pageNo": page, **params}))
            yield from items
            seen += len(items)
            if not items or seen >= total:
                return
            page += 1
            if page > 10000:
                raise ResponseFormatError(self.code, "페이지 반복 한도 초과", code="PAGINATION_GUARD")

    def _parse(self, resp: httpx.Response) -> tuple[list[dict[str, Any]], int, bytes]:
        text = resp.text.strip()
        # 인증 오류 등은 resultType=json 이어도 XML(OpenAPI_ServiceResponse)로 오는 경우가 있다.
        if text.startswith("<"):
            code, msg = _parse_xml_error(text)
            if code is None and resp.status_code == 200:
                raise ResponseFormatError(self.code, "XML 응답을 해석할 수 없음", code="XML")
            raise self._classify(code or f"HTTP_{resp.status_code}", msg or text[:200])
        if resp.status_code != 200:
            raise self.http_error(resp)
        try:
            data = resp.json()
        except ValueError:
            raise ResponseFormatError(self.code, f"JSON 파싱 실패: {self.mask(text[:200])}", code="JSON") from None
        code, msg = result_code(data)
        if code not in OK_CODES:
            raise self._classify(code, msg)
        items, total = json_items(data)
        return items, total, resp.content

    def _classify(self, code: str, msg: str) -> ProviderError:
        msg = self.mask(str(msg))
        if code in _AUTH_CODES:
            return AuthError(self.code, msg, code=code)
        if code in _QUOTA_CODES:
            return QuotaExceededError(self.code, msg, code=code)
        if code in _TRANSIENT_CODES:
            return TransientError(self.code, msg, code=code)
        if code == "HTTP_429":
            return RateLimitError(self.code, msg, code=code)
        return ProviderError(self.code, msg, code=code)

    # ── 데이터셋 ───────────────────────────────────────────────
    def listed_items(self, bas_dt: date) -> list[dict[str, Any]]:
        """KRX 상장종목 목록(기준일). 반환 필드는 normalize_listed_item 참조."""
        return [normalize_listed_item(x) for x in
                self.iterate(EP_LISTED, {"basDt": yyyymmdd(bas_dt)}, dataset="krx_listed_info", as_of=bas_dt)]

    def stock_prices(self, bas_dt: date | None = None, *, begin: date | None = None, end: date | None = None,
                     short_code: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if bas_dt:
            params["basDt"] = yyyymmdd(bas_dt)
        if begin:
            params["beginBasDt"] = yyyymmdd(begin)
        if end:
            # endBasDt 는 '미만' 조건으로 알려져 있음 → 포함 범위를 위해 호출자가 +1일 하도록 문서화
            params["endBasDt"] = yyyymmdd(end)
        if short_code:
            params["likeSrtnCd"] = short_code
        return [normalize_price_item(x) for x in
                self.iterate(EP_STOCK_PRICE, params, dataset="stock_price_info", as_of=bas_dt or end)]

    def capabilities(self) -> list[Capability]:
        return [
            Capability("stock_price", "주식시세정보", EP_STOCK_PRICE, True, "일별 종가·거래량·시총, D+1 갱신"),
            Capability("listed_info", "KRX상장종목정보", EP_LISTED, True, "ISIN·단축코드·법인등록번호"),
            Capability("market_index", "지수시세정보", EP_MARKET_INDEX, False,
                       "미구현 — 지수는 KIS 업종기간별시세 사용"),
            Capability("corp_basic", "기업기본정보", "GetCorpBasicInfoService", False, "검토 예정"),
            Capability("stock_issuance", "주식발행정보", "GetStocIssuInfoService", False,
                       "검토 예정(서비스명 검증 필요)"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        if not self.is_configured():
            return ConnectionTestResult(self.code, False, "not_configured", "PUBLIC_DATA_SERVICE_KEY 미설정")
        try:
            items, total, _ = self.fetch_page(EP_LISTED, {"likeSrtnCd": "005930"}, 1, 1)
        except AuthError as e:
            return ConnectionTestResult(self.code, False, "auth_failed", str(e), EP_LISTED)
        except ProviderError as e:
            return ConnectionTestResult(self.code, False, "error", str(e), EP_LISTED)
        sample = items[0] if items else None
        return ConnectionTestResult(self.code, True, "ok", f"상장종목정보 조회 성공 (totalCount={total})",
                                    EP_LISTED, sample=sample)


OK_CODES = ("00", "0", "0000")


def result_code(data: dict[str, Any]) -> tuple[str, str]:
    header = (data.get("response") or {}).get("header") or {}
    return str(header.get("resultCode", "")), str(header.get("resultMsg", ""))


def json_items(data: dict[str, Any]) -> tuple[list[dict[str, Any]], int]:
    """JSON 응답의 item 목록과 totalCount. 원본 재처리(reprocess)에서도 같은 해석을 쓴다."""
    body = (data.get("response") or {}).get("body") or {}
    total = int(body.get("totalCount") or 0)
    items_wrap = body.get("items") or {}
    items: Any = items_wrap.get("item") if isinstance(items_wrap, dict) else []
    if items is None or items == "":
        items = []
    if isinstance(items, dict):  # 단건이면 dict 로 오는 경우
        items = [items]
    return list(items), total


def _parse_xml_error(text: str) -> tuple[str | None, str | None]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None, None
    code = root.findtext(".//returnReasonCode") or root.findtext(".//resultCode")
    msg = root.findtext(".//returnAuthMsg") or root.findtext(".//errMsg") or root.findtext(".//resultMsg")
    return code, msg


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def normalize_code(srtn: str | None) -> str | None:
    """'A005930' → '005930'. 'A' 접두(KRX 표준 단축코드 표기)만 제거하고 Q(ETN) 등은 유지."""
    if not srtn:
        return None
    s = srtn.strip()
    if len(s) == 7 and s[0] == "A" and s[1:].isalnum():
        s = s[1:]
    return s


def normalize_listed_item(x: dict[str, Any]) -> dict[str, Any]:
    return {
        "bas_dt": parse_yyyymmdd(str(x["basDt"])) if x.get("basDt") else None,
        "short_code": normalize_code(_s(x.get("srtnCd"))),
        "isin": _s(x.get("isinCd")),
        "market": _s(x.get("mrktCtg")),
        "name": _s(x.get("itmsNm")),
        "crno": _s(x.get("crno")),
        "corp_name": _s(x.get("corpNm")),
    }


def normalize_price_item(x: dict[str, Any]) -> dict[str, Any]:
    """단위: 가격 원, 거래량 주, 거래대금 원, 시가총액 원, 등락률 %."""
    return {
        "trade_date": parse_yyyymmdd(str(x["basDt"])),
        "short_code": normalize_code(_s(x.get("srtnCd"))),
        "isin": _s(x.get("isinCd")),
        "name": _s(x.get("itmsNm")),
        "market": _s(x.get("mrktCtg")),
        "close": _s(x.get("clpr")),
        "change": _s(x.get("vs")),
        "change_rate": _s(x.get("fltRt")),
        "open": _s(x.get("mkp")),
        "high": _s(x.get("hipr")),
        "low": _s(x.get("lopr")),
        "volume": _s(x.get("trqu")),
        "trading_value": _s(x.get("trPrc")),
        "listed_shares": _s(x.get("lstgStCnt")),
        "market_cap": _s(x.get("mrktTotAmt")),
    }
