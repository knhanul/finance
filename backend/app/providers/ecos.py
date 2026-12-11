"""한국은행 ECOS Open API Provider.

URL 형식: https://ecos.bok.or.kr/api/{서비스}/{인증키}/json/kr/{시작건}/{종료건}/{추가 경로…}
  - StatisticTableList   통계표 목록
  - StatisticItemList    통계 세부항목 목록(항목코드 확인용)
  - StatisticSearch      통계 조회: /{통계표코드}/{주기}/{시작}/{종료}/{항목1}/{항목2}/{항목3}/{항목4}
  - KeyStatisticList     100대 통계지표(연결 테스트용)

인증키가 URL 경로에 포함되므로 로그·오류 메시지·사용량 기록에서 반드시 마스킹한다.

⚠ 이 개발 세션에서는 ecos.bok.or.kr 접근이 차단되어 실제 응답을 확인하지 못했다.
   통계표·항목코드는 StatisticItemList 로 검증한 뒤 catalog.verified=True 로 표시한다.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

import httpx

from app.providers.base import (
    AuthError,
    BaseProvider,
    Capability,
    ConnectionTestResult,
    NoDataError,
    NotConfiguredError,
    ProviderError,
    RateLimitError,
    RawPayload,
    ResponseFormatError,
    TransientError,
)

BASE_URL = "https://ecos.bok.or.kr/api"
PAGE_SIZE = 1000

# ECOS 결과코드
_NODATA = {"INFO-200"}
_RATE = {"ERROR-602"}  # 과도한 호출
_TRANSIENT = {"ERROR-500", "ERROR-600", "ERROR-601"}  # 서버/DB 오류

CYCLES = {"A": "연", "S": "반년", "Q": "분기", "M": "월", "SM": "반월", "D": "일"}


class EcosProvider(BaseProvider):
    code = "ecos"
    name = "한국은행 ECOS"
    official_docs = "https://ecos.bok.or.kr/api/"

    def __init__(self, settings, **kw):
        super().__init__(
            settings,
            rate_limit_per_sec=settings.ecos_rate_limit_per_sec,
            daily_limit=kw.pop("daily_limit", settings.ecos_daily_limit),
            **kw,
        )

    def is_configured(self) -> bool:
        return bool(self.settings.ecos_api_key)

    def _key(self) -> str:
        if not self.is_configured():
            raise NotConfiguredError(self.code, "ECOS_API_KEY 미설정")
        return self.settings.ecos_api_key.get_secret_value()  # type: ignore[union-attr]

    def _classify(self, code: str, msg: str) -> ProviderError:
        if code in _NODATA:
            return NoDataError(self.code, msg, code=code)
        if code == "INFO-100":
            return AuthError(self.code, msg, code=code)
        if code in _RATE:
            return RateLimitError(self.code, msg, code=code)
        if code in _TRANSIENT:
            return TransientError(self.code, msg, code=code)
        return ProviderError(self.code, msg, code=code)

    def request(self, service: str, start: int, end: int, *path: str) -> tuple[dict[str, Any], bytes]:
        segs = "/".join(quote(p, safe="") for p in path if p is not None)
        url = f"{BASE_URL}/{service}/{self._key()}/json/kr/{start}/{end}" + (f"/{segs}" if segs else "")

        def parse(resp: httpx.Response) -> tuple[dict[str, Any], bytes]:
            if resp.status_code != 200:
                raise self.http_error(resp)
            try:
                data = resp.json()
            except ValueError:
                raise ResponseFormatError(self.code, "JSON 파싱 실패", code="JSON") from None
            if "RESULT" in data:
                r = data["RESULT"]
                raise self._classify(str(r.get("CODE")), str(r.get("MESSAGE")))
            if service not in data:
                raise ResponseFormatError(self.code, f"응답에 {service} 키 없음", code="FORMAT")
            return data[service], resp.content

        # endpoint 에는 키를 포함하지 않는다
        return self.call("GET", url, endpoint=f"{service}/{'/'.join(p for p in path if p)}"[:200], parse=parse)

    def _paged(self, service: str, *path: str, dataset: str, page_size: int = PAGE_SIZE) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        start = 1
        while True:
            try:
                body, raw = self.request(service, start, start + page_size - 1, *path)
            except NoDataError:
                break
            self.save_raw(RawPayload(dataset, raw, "application/json",
                                     request_meta={"service": service, "path": list(path), "start": start}))
            page = body.get("row") or []
            rows.extend(page)
            total = int(body.get("list_total_count") or 0)
            if not page or len(rows) >= total:
                break
            start += page_size
        return rows

    # ── 데이터셋 ───────────────────────────────────────────────
    def table_list(self, stat_code: str = "") -> list[dict[str, Any]]:
        return self._paged("StatisticTableList", stat_code, dataset="statistic_table_list")

    def item_list(self, stat_code: str) -> list[dict[str, Any]]:
        return self._paged("StatisticItemList", stat_code, dataset="statistic_item_list")

    def search(self, stat_code: str, cycle: str, start: str, end: str,
               item1: str = "?", item2: str = "?", item3: str = "?", item4: str = "?") -> list[dict[str, Any]]:
        """통계 조회. start/end 형식: D=YYYYMMDD, M=YYYYMM, Q=YYYYQn, A=YYYY. 미사용 항목은 '?'."""
        if cycle not in CYCLES:
            raise ValueError(f"지원하지 않는 주기: {cycle}")
        items = [item1 or "?", item2 or "?", item3 or "?", item4 or "?"]
        while items and items[-1] == "?":
            items.pop()
        return self._paged("StatisticSearch", stat_code, cycle, start, end, *items, dataset=f"stat_{stat_code}")

    def key_statistics(self) -> list[dict[str, Any]]:
        return self._paged("KeyStatisticList", dataset="key_statistic_list", page_size=100)

    def capabilities(self) -> list[Capability]:
        return [
            Capability("table_list", "통계표 목록", "StatisticTableList", True),
            Capability("item_list", "통계 세부항목 목록", "StatisticItemList", True, "항목코드 검증용"),
            Capability("search", "통계 조회", "StatisticSearch", True, "주기 A/S/Q/M/SM/D"),
            Capability("key_statistics", "100대 통계지표", "KeyStatisticList", True),
            Capability("word", "통계용어사전", "StatisticWord", False, "금융 이야기 사전(v0.6)에서 검토"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        if not self.is_configured():
            return ConnectionTestResult(self.code, False, "not_configured", "ECOS_API_KEY 미설정")
        try:
            body, _ = self.request("KeyStatisticList", 1, 1)
        except AuthError as e:
            return ConnectionTestResult(self.code, False, "auth_failed", self.mask(str(e)), "KeyStatisticList")
        except ProviderError as e:
            return ConnectionTestResult(self.code, False, "error", self.mask(str(e)), "KeyStatisticList")
        row = (body.get("row") or [{}])[0]
        return ConnectionTestResult(self.code, True, "ok", "100대 통계지표 조회 성공", "KeyStatisticList",
                                    sample={"KEYSTAT_NAME": row.get("KEYSTAT_NAME"), "TIME": row.get("CYCLE")})


def normalize_search_row(r: dict[str, Any]) -> dict[str, Any]:
    v = (r.get("DATA_VALUE") or "").strip().replace(",", "")
    return {
        "stat_code": r.get("STAT_CODE"),
        "item_code1": r.get("ITEM_CODE1"),
        "item_code2": r.get("ITEM_CODE2") or "",
        "period": r.get("TIME"),
        "value": v if v not in ("", "-") else None,
        "unit": r.get("UNIT_NAME"),
        "item_name": r.get("ITEM_NAME1"),
    }
