"""한국투자증권 Open API Provider (시세 조회 전용).

근거: 공식 개발 예제 저장소 https://github.com/koreainvestment/open-trading-api
  - examples_llm/kis_auth.py              : 도메인, /oauth2/tokenP, 토큰 유효기간 1일
  - examples_llm/domestic_stock/*/*.py    : API 경로와 TR ID
  - stocks_info/kis_kospi_code_mst.py 등  : 종목 마스터 파일 URL과 고정폭 구조
  - MCP/KIS Code Assistant MCP 프롬프트   : 유량 제어 실전 0.05초, 모의 0.5초 간격
  - backtester/.../data.py                : EGW00201(초당 호출 한도 초과) 처리

주문·잔고 등 거래 관련 API는 의도적으로 구현하지 않으며, /trading/ 경로 호출을 차단한다.
"""

from __future__ import annotations

import io
import logging
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from app.core.timeutil import KST, now_utc, parse_yyyymmdd, yyyymmdd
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

log = logging.getLogger(__name__)

DOMAINS = {
    "real": "https://openapi.koreainvestment.com:9443",
    "demo": "https://openapivts.koreainvestment.com:29443",
}
MASTER_URLS = {
    "KOSPI": "https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip",
    "KOSDAQ": "https://new.real.download.dws.co.kr/common/master/kosdaq_code.mst.zip",
    "KONEX": "https://new.real.download.dws.co.kr/common/master/konex_code.mst.zip",
}

SECTOR_MASTER_URL = "https://new.real.download.dws.co.kr/common/master/idxcode.mst.zip"
# 주요 지수 코드(공식 예제 설명: 0001 코스피, 1001 코스닥, 2001 코스피200)
INDEX_CODES = {"0001": "코스피", "1001": "코스닥", "2001": "코스피200"}

# (경로, TR ID) — 공식 예제에서 확인한 값
EP_TOKEN = "/oauth2/tokenP"
EP_PRICE = ("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100")
EP_DAILY = ("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100")
EP_INDEX_DAILY = ("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100")
EP_HOLIDAY = ("/uapi/domestic-stock/v1/quotations/chk-holiday", "CTCA0903R")
EP_INVESTOR_DAILY_BY_MARKET = (
    "/uapi/domestic-stock/v1/quotations/inquire-investor-daily-by-market",
    "FHPTJ04040000",
)
EP_INVESTOR_BY_STOCK_DAILY = (
    "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",
    "FHPTJ04160001",
)
# 시장별 투자자매매동향 파라미터(공식 예제: U/0001/KSP, 코스닥은 1001/KSQ)
INVESTOR_MARKET_PARAMS = {"KOSPI": ("0001", "KSP"), "KOSDAQ": ("1001", "KSQ")}
EP_MULTI_PRICE = ("/uapi/domestic-stock/v1/quotations/intstock-multprice", "FHKST11300006")

# KIS 메시지 코드
TOKEN_EXPIRED_CODES = {"EGW00123", "EGW00121"}  # 만료/유효하지 않은 토큰
RATE_LIMIT_CODES = {"EGW00201"}  # 초당 거래건수 초과
TOKEN_ISSUE_THROTTLE = {"EGW00133"}  # 토큰 발급 1분당 1회 제한

DAILY_MAX_ROWS = 100  # 기간별시세 1회 최대 100건(공식 예제 docstring)


class TokenStore(Protocol):
    def load(self, provider_code: str, environment: str) -> tuple[str, datetime] | None: ...
    def save(self, provider_code: str, environment: str, token: str, expires_at: datetime) -> None: ...


class MemoryTokenStore:
    def __init__(self) -> None:
        self._d: dict[tuple[str, str], tuple[str, datetime]] = {}

    def load(self, provider_code: str, environment: str):
        return self._d.get((provider_code, environment))

    def save(self, provider_code: str, environment: str, token: str, expires_at: datetime) -> None:
        self._d[(provider_code, environment)] = (token, expires_at)


@dataclass
class KisResult:
    body: dict[str, Any]
    raw: bytes
    provider_status: str = "0"


class KisProvider(BaseProvider):
    code = "kis"
    name = "한국투자증권 Open API"
    official_docs = "https://apiportal.koreainvestment.com/"

    #: 만료 몇 분 전에 미리 갱신할지
    token_refresh_margin = timedelta(minutes=30)

    def __init__(self, settings, *, token_store: TokenStore | None = None, **kw):
        self.environment = settings.kis_environment
        super().__init__(settings, rate_limit_per_sec=settings.kis_rate_limit_per_sec, **kw)
        self.base_url = DOMAINS[self.environment]
        self.token_store = token_store or MemoryTokenStore()
        self._token: tuple[str, datetime] | None = None

    def default_rate_limit(self) -> float:
        # 공식 예제의 유량 제어 간격(실전 0.05초=20/s, 모의 0.5초=2/s)보다 약간 보수적으로
        return 18.0 if self.environment == "real" else 1.8

    def is_configured(self) -> bool:
        return bool(self.settings.kis_app_key and self.settings.kis_app_secret)

    # ── 인증 ───────────────────────────────────────────────────
    def _credentials(self) -> tuple[str, str]:
        if not self.is_configured():
            raise NotConfiguredError(self.code, "KIS_APP_KEY / KIS_APP_SECRET 이 설정되지 않았습니다")
        return (
            self.settings.kis_app_key.get_secret_value(),  # type: ignore[union-attr]
            self.settings.kis_app_secret.get_secret_value(),  # type: ignore[union-attr]
        )

    def get_access_token(self, *, force: bool = False) -> str:
        """유효한 Access Token 반환. 캐시(메모리→저장소) 우선, 만료 임박 시 재발급."""
        now = now_utc()
        if not force:
            for cand in (self._token, self.token_store.load(self.code, self.environment)):
                if cand and cand[1] - self.token_refresh_margin > now:
                    self._token = cand
                    return cand[0]
        token, expires_at = self._issue_token()
        self._token = (token, expires_at)
        self.token_store.save(self.code, self.environment, token, expires_at)
        return token

    def _issue_token(self) -> tuple[str, datetime]:
        appkey, appsecret = self._credentials()

        def parse(resp: httpx.Response) -> tuple[str, datetime]:
            try:
                data = resp.json()
            except ValueError:
                raise self.http_error(resp) from None
            if resp.status_code != 200 or "access_token" not in data:
                code = data.get("error_code") or data.get("msg_cd")
                msg = data.get("error_description") or data.get("msg1") or resp.text[:200]
                if code in TOKEN_ISSUE_THROTTLE:
                    # 1분당 1회 발급 제한 — 61초 후 재시도 가능
                    raise RateLimitError(self.code, f"토큰 발급 제한: {msg}", code=code)
                if resp.status_code >= 500:
                    raise TransientError(self.code, f"토큰 발급 실패: {msg}", code=code)
                raise AuthError(self.code, f"토큰 발급 실패: {msg}", code=code)
            expires_at = _parse_token_expiry(data)
            return data["access_token"], expires_at

        return self.call(
            "POST",
            self.base_url + EP_TOKEN,
            endpoint=EP_TOKEN,
            parse=parse,
            json_body={"grant_type": "client_credentials", "appkey": appkey, "appsecret": appsecret},
            headers={"content-type": "application/json; charset=utf-8"},
            use_cache=False,
            max_retries=1,
        )

    def _headers(self, tr_id: str) -> dict[str, str]:
        appkey, appsecret = self._credentials()
        return {
            "content-type": "application/json; charset=utf-8",
            "authorization": f"Bearer {self.get_access_token()}",
            "appkey": appkey,
            "appsecret": appsecret,
            "tr_id": tr_id,
            "custtype": "P",
        }

    # ── 공통 GET ───────────────────────────────────────────────
    def get(self, path: str, tr_id: str, params: dict[str, Any], *, use_cache: bool = True) -> KisResult:
        if "/trading/" in path or "order" in path:
            raise ProviderError(self.code, "주문·거래 API는 사용하지 않습니다", code="FORBIDDEN_TRADING_API")

        def parse(resp: httpx.Response) -> KisResult:
            try:
                body = resp.json()
            except ValueError:
                raise self.http_error(resp) from None
            rt_cd = str(body.get("rt_cd", ""))
            msg_cd = body.get("msg_cd")
            msg = body.get("msg1", "")
            if rt_cd == "0":
                return KisResult(body=body, raw=resp.content, provider_status=msg_cd or "0")
            if msg_cd in RATE_LIMIT_CODES:
                raise RateLimitError(self.code, msg, code=msg_cd)
            if msg_cd in TOKEN_EXPIRED_CODES:
                raise AuthError(self.code, msg, code=msg_cd)
            if resp.status_code >= 500 and not msg_cd:
                raise TransientError(self.code, f"HTTP {resp.status_code}", code=f"HTTP_{resp.status_code}")
            if resp.status_code in (401, 403):
                raise AuthError(self.code, msg or "인증 실패", code=msg_cd or f"HTTP_{resp.status_code}")
            raise ProviderError(self.code, msg or "알 수 없는 오류", code=msg_cd or rt_cd or None)

        def refresh() -> dict[str, str]:
            self.get_access_token(force=True)
            return self._headers(tr_id)

        return self.call(
            "GET",
            self.base_url + path,
            endpoint=path,
            parse=parse,
            params=params,
            headers=self._headers(tr_id),
            tr_id=tr_id,
            use_cache=use_cache,
            on_auth_error=refresh,
        )

    # ── 시세 ───────────────────────────────────────────────────
    def get_current_price(self, short_code: str, market_div: str = "J") -> dict[str, Any]:
        path, tr = EP_PRICE
        res = self.get(path, tr, {"FID_COND_MRKT_DIV_CODE": market_div, "FID_INPUT_ISCD": short_code})
        self.save_raw(RawPayload("domestic_price", res.raw, "application/json",
                                 request_meta={"tr_id": tr, "code": short_code}))
        return res.body.get("output") or {}

    def get_intraday_minutes(self, short_code: str, hour: str) -> list[dict[str, Any]]:
        """KRX 당일분봉, 캐시 없이 조회. 저장 및 권한 검사는 호출자가 담당."""
        res = self.get('/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice',
                       'FHKST03010200', {'FID_COND_MRKT_DIV_CODE': 'J',
                       'FID_INPUT_ISCD': short_code, 'FID_INPUT_HOUR_1': hour,
                       'FID_PW_DATA_INCU_YN': 'N', 'FID_ETC_CLS_CODE': ''}, use_cache=False)
        return res.body.get('output2') or []

    def get_daily_prices(
        self, short_code: str, start: date, end: date, *, adjusted: bool = True, market_div: str = "J"
    ) -> list[dict[str, Any]]:
        """기간별 일봉. 1회 최대 100건이므로 종료일을 당겨가며 반복 조회한다.

        adjusted=True → FID_ORG_ADJ_PRC=0(수정주가), False → 1(원주가)
        반환: 날짜 오름차순, 정규화된 dict 목록
        """
        path, tr = EP_DAILY
        rows: dict[str, dict[str, Any]] = {}
        cursor_end = end
        guard = 0
        while cursor_end >= start:
            guard += 1
            if guard > 400:
                raise ResponseFormatError(self.code, "일봉 페이지 반복 한도 초과", code="PAGINATION_GUARD")
            params = {
                "FID_COND_MRKT_DIV_CODE": market_div,
                "FID_INPUT_ISCD": short_code,
                "FID_INPUT_DATE_1": yyyymmdd(start),
                "FID_INPUT_DATE_2": yyyymmdd(cursor_end),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0" if adjusted else "1",
            }
            res = self.get(path, tr, params)
            page = [r for r in (res.body.get("output2") or []) if r and r.get("stck_bsop_date")]
            self.save_raw(RawPayload("domestic_daily_itemchartprice", res.raw, "application/json",
                                     as_of=cursor_end, request_meta={"tr_id": tr, **params}))
            if not page:
                break
            for r in page:
                rows[r["stck_bsop_date"]] = r
            oldest = min(parse_yyyymmdd(r["stck_bsop_date"]) for r in page)
            if len(page) < DAILY_MAX_ROWS or oldest <= start:
                break
            cursor_end = oldest - timedelta(days=1)
        return [normalize_daily_row(rows[k]) for k in sorted(rows)]

    def get_index_daily(self, index_code: str, start: date, end: date) -> list[dict[str, Any]]:
        """업종/지수 기간별 일봉. index_code: 0001 코스피, 1001 코스닥, 2001 코스피200
        (공식 예제 exp_index_trend·short_sale 의 코드 설명 기준).

        1회 응답 건수 상한이 문서에 명시되어 있지 않아 종목 일봉과 같이 조회 종료일을 앞당기며 반복한다.
        """
        path, tr = EP_INDEX_DAILY
        rows: dict[str, dict[str, Any]] = {}
        cursor_end = end
        for _ in range(60):
            params = {
                "FID_COND_MRKT_DIV_CODE": "U",
                "FID_INPUT_ISCD": index_code,
                "FID_INPUT_DATE_1": yyyymmdd(start),
                "FID_INPUT_DATE_2": yyyymmdd(cursor_end),
                "FID_PERIOD_DIV_CODE": "D",
            }
            res = self.get(path, tr, params)
            self.save_raw(RawPayload("domestic_index_daily", res.raw, "application/json", as_of=cursor_end,
                                     request_meta={"tr_id": tr, **params}))
            page = [r for r in (res.body.get("output2") or []) if r.get("stck_bsop_date")]
            new = [r for r in page if r["stck_bsop_date"] not in rows]
            for r in new:
                rows[r["stck_bsop_date"]] = r
            if not new:
                break
            oldest = min(parse_yyyymmdd(r["stck_bsop_date"]) for r in page)
            if oldest <= start:
                break
            cursor_end = oldest - timedelta(days=1)
        out = [normalize_index_row(rows[k]) for k in sorted(rows)]
        return [r for r in out if start <= r["trade_date"] <= end]

    # ── 투자자 매매동향 ─────────────────────────────────────────
    def get_investor_daily_by_market(self, market: str, day: date) -> list[dict[str, Any]]:
        """시장별 투자자매매동향(일별). 응답 output 의 각 일자 행을 정규화해 반환한다."""
        path, tr = EP_INVESTOR_DAILY_BY_MARKET
        iscd, mkt = INVESTOR_MARKET_PARAMS[market]
        params = {
            "FID_COND_MRKT_DIV_CODE": "U",
            "FID_INPUT_ISCD": iscd,
            "FID_INPUT_DATE_1": yyyymmdd(day),
            "FID_INPUT_ISCD_1": mkt,
            "FID_INPUT_DATE_2": yyyymmdd(day),
            "FID_INPUT_ISCD_2": iscd,
        }
        res = self.get(path, tr, params)
        self.save_raw(RawPayload("domestic_investor_by_market", res.raw, "application/json", as_of=day,
                                 request_meta={"tr_id": tr, **params}))
        out = res.body.get("output") or []
        if isinstance(out, dict):
            out = [out]
        return [normalize_investor_row(r) for r in out if r and r.get("stck_bsop_date")]

    def get_investor_by_stock_daily(self, short_code: str, start: date, end: date,
                                    market_div: str = "J") -> list[dict[str, Any]]:
        """종목별 투자자매매동향(일별). 기준일 이전 일자들이 내려오므로 기준일을 앞당기며 start 까지 반복한다."""
        path, tr = EP_INVESTOR_BY_STOCK_DAILY
        rows: dict[str, dict[str, Any]] = {}
        cursor = end
        for _ in range(40):
            params = {
                "FID_COND_MRKT_DIV_CODE": market_div,
                "FID_INPUT_ISCD": short_code,
                "FID_INPUT_DATE_1": yyyymmdd(cursor),
                "FID_ORG_ADJ_PRC": "",
                "FID_ETC_CLS_CODE": "",
            }
            res = self.get(path, tr, params)
            self.save_raw(RawPayload("domestic_investor_by_stock", res.raw, "application/json", as_of=cursor,
                                     request_meta={"tr_id": tr, **params}))
            out = res.body.get("output2") or []
            if isinstance(out, dict):
                out = [out]
            page = [r for r in out if r and r.get("stck_bsop_date")]
            new = [r for r in page if r["stck_bsop_date"] not in rows]
            for r in new:
                rows[r["stck_bsop_date"]] = r
            if not new:
                break
            oldest = min(parse_yyyymmdd(r["stck_bsop_date"]) for r in page)
            if oldest <= start:
                break
            cursor = oldest - timedelta(days=1)
        out_rows = [normalize_investor_row(rows[k]) for k in sorted(rows)]
        return [r for r in out_rows if start <= r["trade_date"] <= end]

    def download_sector_master(self) -> dict[str, str]:
        """업종코드 마스터(idxcode.mst). 공식 stocks_info/sector_code.py 의 파싱 규칙을 따른다."""

        def parse(resp: httpx.Response) -> bytes:
            if resp.status_code != 200:
                raise self.http_error(resp)
            return resp.content

        content = self.call("GET", SECTOR_MASTER_URL, endpoint="master:idxcode", parse=parse, use_cache=False)
        self.save_raw(RawPayload("master_idxcode", content, "application/zip",
                                 request_meta={"url": SECTOR_MASTER_URL}))
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            text = zf.read(zf.namelist()[0]).decode("cp949", errors="replace")
        return parse_sector_master(text)

    def get_holidays(self, base_date: date) -> list[dict[str, Any]]:
        """국내휴장일조회. 공식 안내상 원장 서비스 부하로 1일 1회 수준 호출 권장 — 결과를 저장해 재사용한다."""
        path, tr = EP_HOLIDAY
        params = {"BASS_DT": yyyymmdd(base_date), "CTX_AREA_NK": "", "CTX_AREA_FK": ""}
        if self.environment != "real":
            raise ProviderError(self.code, "휴장일조회는 모의투자를 지원하지 않습니다", code="NOT_SUPPORTED_IN_DEMO")
        res = self.get(path, tr, params)
        self.save_raw(RawPayload("domestic_holiday", res.raw, "application/json", as_of=base_date,
                                 request_meta={"tr_id": tr, **params}))
        out = res.body.get("output") or []
        if not out:
            raise NoDataError(self.code, "휴장일 데이터 없음")
        return out

    # ── 종목 마스터 파일(인증 불필요) ───────────────────────────
    def download_master(self, market: str) -> list[dict[str, Any]]:
        url = MASTER_URLS[market]

        def parse(resp: httpx.Response) -> bytes:
            if resp.status_code != 200:
                raise self.http_error(resp)
            return resp.content

        content = self.call("GET", url, endpoint=f"master:{market}", parse=parse, use_cache=False)
        self.save_raw(RawPayload(f"master_{market.lower()}", content, "application/zip",
                                 request_meta={"url": url}))
        return parse_master_zip(content, market)

    # ── 연결 테스트 ─────────────────────────────────────────────
    def capabilities(self) -> list[Capability]:
        return [
            Capability("token", "접근토큰 발급/갱신", EP_TOKEN, True, "유효기간 1일, 발급 1분당 1회 제한(EGW00133)"),
            Capability("current_price", "주식현재가 시세", EP_PRICE[0], True, EP_PRICE[1]),
            Capability("daily_prices", "국내주식기간별시세(일/주/월/년)", EP_DAILY[0], True,
                       f"{EP_DAILY[1]}, 1회 최대 100건, 수정주가/원주가 선택"),
            Capability("index_daily", "업종기간별시세", EP_INDEX_DAILY[0], True,
                       f"{EP_INDEX_DAILY[1]}, 코스피 0001·코스닥 1001·코스피200 2001"),
            Capability("holidays", "국내휴장일조회", EP_HOLIDAY[0], True, f"{EP_HOLIDAY[1]}, 실전 전용"),
            Capability("master_file", "종목 마스터 파일", "new.real.download.dws.co.kr", True, "인증 불필요"),
            Capability("investor_daily_by_market", "시장별 투자자매매동향(일별)",
                       EP_INVESTOR_DAILY_BY_MARKET[0], True, f"{EP_INVESTOR_DAILY_BY_MARKET[1]}, 코스피·코스닥"),
            Capability("investor_by_stock_daily", "종목별 투자자매매동향(일별)",
                       EP_INVESTOR_BY_STOCK_DAILY[0], True,
                       f"{EP_INVESTOR_BY_STOCK_DAILY[1]}, 순매수 대금 단위 실측 전(수량×종가로 추정 사용)"),
            Capability("multi_price", "관심종목(멀티종목) 시세", EP_MULTI_PRICE[0], False, "v0.3 예정(장중 수집)"),
            Capability("sector_master", "업종코드 마스터(idxcode.mst)", SECTOR_MASTER_URL, True, "인증 불필요"),
            Capability("trading", "주문·잔고", "/uapi/domestic-stock/v1/trading/*", False, "개발 범위 제외(차단)"),
        ]

    def test_connection(self) -> ConnectionTestResult:
        if not self.is_configured():
            return ConnectionTestResult(self.code, False, "not_configured",
                                        "KIS_APP_KEY / KIS_APP_SECRET 미설정")
        started = datetime.now()
        try:
            out = self.get_current_price("005930")
        except AuthError as e:
            return ConnectionTestResult(self.code, False, "auth_failed", self.mask(str(e)), EP_PRICE[0])
        except ProviderError as e:
            return ConnectionTestResult(self.code, False, "error", self.mask(str(e)), EP_PRICE[0])
        ms = int((datetime.now() - started).total_seconds() * 1000)
        return ConnectionTestResult(
            self.code, True, "ok", f"토큰 발급 및 시세 조회 성공 ({self.environment})", EP_PRICE[0], ms,
            sample={"code": "005930", "stck_prpr": out.get("stck_prpr")},
        )


def _parse_token_expiry(data: dict[str, Any]) -> datetime:
    raw = data.get("access_token_token_expired")
    if raw:
        try:
            return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
        except ValueError:
            pass
    seconds = int(data.get("expires_in") or 86400)
    return now_utc() + timedelta(seconds=seconds)


def _num(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def normalize_index_row(r: dict[str, Any]) -> dict[str, Any]:
    """KIS 업종기간별시세 output2 → 공통 형식(공식 예제 COLUMN_MAPPING 기준 필드)."""
    return {
        "trade_date": parse_yyyymmdd(r["stck_bsop_date"]),
        "open": _num(r.get("bstp_nmix_oprc")),
        "high": _num(r.get("bstp_nmix_hgpr")),
        "low": _num(r.get("bstp_nmix_lwpr")),
        "close": _num(r.get("bstp_nmix_prpr")),
        "volume": _num(r.get("acml_vol")),
        "trading_value": _num(r.get("acml_tr_pbmn")),
        "extra": {"mod_yn": r["mod_yn"]} if r.get("mod_yn") else {},
    }


def _int(v: Any) -> int | None:
    s = _num(v)
    if s is None:
        return None
    try:
        return int(Decimal(s))
    except (InvalidOperation, ValueError):
        return None


def normalize_investor_row(r: dict[str, Any]) -> dict[str, Any]:
    """투자자 매매동향 행 → 공통 형식(공식 예제 COLUMN_MAPPING 필드).

    수량은 주 단위. *_value_raw 는 제공처 순매수 거래대금 원값(단위 실측 전).
    """
    detail_keys = ("scrt_ntby_qty", "ivtr_ntby_qty", "pe_fund_ntby_vol", "bank_ntby_qty", "insu_ntby_qty",
                   "mrbn_ntby_qty", "fund_ntby_qty", "etc_ntby_qty", "etc_corp_ntby_vol", "etc_orgt_ntby_vol")
    return {
        "trade_date": parse_yyyymmdd(r["stck_bsop_date"]),
        "close": _num(r.get("stck_clpr")) or _num(r.get("bstp_nmix_prpr")),
        "foreign_net_qty": _int(r.get("frgn_ntby_qty")),
        "institution_net_qty": _int(r.get("orgn_ntby_qty")),
        "individual_net_qty": _int(r.get("prsn_ntby_qty")),
        "foreign_net_value_raw": _int(r.get("frgn_ntby_tr_pbmn")),
        "institution_net_value_raw": _int(r.get("orgn_ntby_tr_pbmn")),
        "individual_net_value_raw": _int(r.get("prsn_ntby_tr_pbmn")),
        "extra": {k: _int(r.get(k)) for k in detail_keys if r.get(k) not in (None, "")},
    }


def parse_sector_master(text: str) -> dict[str, str]:
    """idxcode.mst: 공식 예제는 코드=row[1:5], 이름=row[3:43].rstrip() 으로 읽는다(그대로 따름)."""
    out: dict[str, str] = {}
    for row in text.splitlines():
        if len(row) < 6:
            continue
        code, name = row[1:5].strip(), row[3:43].rstrip()
        if code and name:
            # row[3:43] 은 코드 뒤 2자리와 겹치므로 앞쪽 숫자를 제거한다
            out[code] = name.lstrip("0123456789 ").strip() or name.strip()
    return out


def normalize_holiday_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "trade_date": parse_yyyymmdd(r["bass_dt"]),
        "is_open": r.get("opnd_yn") == "Y",
        "is_business_day": r.get("bzdy_yn") == "Y",
        "note": ",".join(f"{k}={r.get(k)}" for k in ("wday_dvsn_cd", "bzdy_yn", "tr_day_yn", "opnd_yn", "sttl_day_yn")),
    }


def normalize_daily_row(r: dict[str, Any]) -> dict[str, Any]:
    """KIS output2 → 공통 일봉 형식. 단위: 가격 원, 거래량 주, 거래대금 원."""
    sign = str(r.get("prdy_vrss_sign") or "")
    change = _num(r.get("prdy_vrss"))
    return {
        "trade_date": parse_yyyymmdd(r["stck_bsop_date"]),
        "open": _num(r.get("stck_oprc")),
        "high": _num(r.get("stck_hgpr")),
        "low": _num(r.get("stck_lwpr")),
        "close": _num(r.get("stck_clpr")),
        "change": change,
        "change_sign": sign,
        "volume": _num(r.get("acml_vol")),
        "trading_value": _num(r.get("acml_tr_pbmn")),
        "extra": {
            k: r.get(k)
            for k in ("flng_cls_code", "prtt_rate", "mod_yn", "revl_issu_reas")
            if r.get(k) not in (None, "")
        },
    }


# ── 종목 마스터 파일 파서 ──────────────────────────────────────
# 출처: open-trading-api/stocks_info/kis_kospi_code_mst.py, kis_kosdaq_code_mst.py
_KOSPI_WIDTHS = [2, 1, 4, 4, 4, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
                 1, 9, 5, 5, 1, 1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1, 1, 1, 1, 1,
                 9, 9, 9, 5, 9, 8, 9, 3, 1, 1, 1]
_KOSPI_NAMES = ['그룹코드', '시가총액규모', '지수업종대분류', '지수업종중분류', '지수업종소분류',
                '제조업', '저유동성', '지배구조지수종목', 'KOSPI200섹터업종', 'KOSPI100',
                'KOSPI50', 'KRX', 'ETP', 'ELW발행', 'KRX100',
                'KRX자동차', 'KRX반도체', 'KRX바이오', 'KRX은행', 'SPAC',
                'KRX에너지화학', 'KRX철강', '단기과열', 'KRX미디어통신', 'KRX건설',
                'Non1', 'KRX증권', 'KRX선박', 'KRX섹터_보험', 'KRX섹터_운송',
                'SRI', '기준가', '매매수량단위', '시간외수량단위', '거래정지',
                '정리매매', '관리종목', '시장경고', '경고예고', '불성실공시',
                '우회상장', '락구분', '액면변경', '증자구분', '증거금비율',
                '신용가능', '신용기간', '전일거래량', '액면가', '상장일자',
                '상장주수', '자본금', '결산월', '공모가', '우선주',
                '공매도과열', '이상급등', 'KRX300', 'KOSPI', '매출액',
                '영업이익', '경상이익', '당기순이익', 'ROE', '기준년월',
                '시가총액', '그룹사코드', '회사신용한도초과', '담보대출가능', '대주가능']
_KOSDAQ_WIDTHS = [2, 1, 4, 4, 4, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 9, 5, 5,
                  1, 1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1, 1, 1, 1, 9, 9, 9, 5,
                  9, 8, 9, 3, 1, 1, 1]
_KOSDAQ_NAMES = ['그룹코드', '시가총액규모', '지수업종대분류', '지수업종중분류', '지수업종소분류', '벤처기업',
                 '저유동성', 'KRX', 'ETP', 'KRX100',
                 'KRX자동차', 'KRX반도체', 'KRX바이오', 'KRX은행', 'SPAC',
                 'KRX에너지화학', 'KRX철강', '단기과열', 'KRX미디어통신',
                 'KRX건설', '투자주의환기', 'KRX증권', 'KRX선박',
                 'KRX섹터_보험', 'KRX섹터_운송', 'KOSDAQ150', '기준가',
                 '매매수량단위', '시간외수량단위', '거래정지', '정리매매',
                 '관리종목', '시장경고', '경고예고', '불성실공시',
                 '우회상장', '락구분', '액면변경', '증자구분', '증거금비율',
                 '신용가능', '신용기간', '전일거래량', '액면가', '상장일자', '상장주수',
                 '자본금', '결산월', '공모가', '우선주', '공매도과열', '이상급등',
                 'KRX300', '매출액', '영업이익', '경상이익', '당기순이익', 'ROE',
                 '기준년월', '시가총액', '그룹사코드', '회사신용한도초과', '담보대출가능', '대주가능']
assert len(_KOSPI_WIDTHS) == len(_KOSPI_NAMES) and sum(_KOSPI_WIDTHS) == 227
assert len(_KOSDAQ_WIDTHS) == len(_KOSDAQ_NAMES) and sum(_KOSDAQ_WIDTHS) == 221

_LAYOUTS: dict[str, tuple[list[int], list[str]]] = {
    "KOSPI": (_KOSPI_WIDTHS, _KOSPI_NAMES),
    "KOSDAQ": (_KOSDAQ_WIDTHS, _KOSDAQ_NAMES),
}

# 증권그룹구분코드(종목마스터정보(코스피).h)
GROUP_CODE_TYPES = {
    "ST": "stock", "MF": "fund", "RT": "reit", "SC": "ship_fund", "IF": "infra", "DR": "depositary",
    "EW": "elw", "EF": "etf", "SW": "warrant", "SR": "warrant", "BC": "beneficiary", "FE": "etf",
    "FS": "foreign_stock", "EN": "etn",
}


def parse_master_zip(content: bytes, market: str) -> list[dict[str, Any]]:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        data = zf.read(name)
    return parse_master_text(data.decode("cp949", errors="replace"), market)


def parse_master_text(text: str, market: str) -> list[dict[str, Any]]:
    """고정폭 마스터 파일 파싱. 앞부분(단축코드 9, 표준코드 12, 한글명 가변) + 뒷부분(고정폭)."""
    if market not in _LAYOUTS:
        raise ValueError(f"지원하지 않는 시장: {market}")
    widths, names = _LAYOUTS[market]
    tail = sum(widths)
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.rstrip("\r\n")
        if len(line) <= tail + 21:
            continue
        head, rest = line[:-tail], line[-tail:]
        fields: dict[str, str] = {}
        pos = 0
        for w, n in zip(widths, names, strict=True):
            fields[n] = rest[pos:pos + w].strip()
            pos += w
        short = head[0:9].strip()
        out.append({
            # 주식·ETF는 6자리, ETN 등은 영문 접두(Q…)가 붙을 수 있으므로 자르지 않는다
            "short_code": short,
            "isin": head[9:21].strip(),
            "name": head[21:].strip(),
            "market": market,
            "fields": fields,
        })
    return out


def master_to_stock_attrs(rec: dict[str, Any]) -> dict[str, Any]:
    f = rec["fields"]
    group = f.get("그룹코드") or None
    sec_type = GROUP_CODE_TYPES.get(group or "", "other")
    if sec_type == "stock" and f.get("SPAC") == "Y":
        sec_type = "spac"
    if sec_type == "stock" and f.get("우선주") not in (None, "", "0"):
        sec_type = "preferred"
    if f.get("ETP") == "3" or f.get("ETP") == "4":
        sec_type = "etn"

    def to_int(s: str | None) -> int | None:
        try:
            return int(s) if s else None
        except ValueError:
            return None

    listing = f.get("상장일자")
    try:
        listing_date = datetime.strptime(listing, "%Y%m%d").date() if listing and listing != "00000000" else None
    except ValueError:
        listing_date = None
    return {
        "kis_group_code": group,
        "security_type": sec_type,
        "is_suspended": f.get("거래정지") == "Y",
        "is_administrative": f.get("관리종목") == "Y",
        "market_warning_code": f.get("시장경고") or None,
        "listing_date": listing_date,
        "par_value": to_int(f.get("액면가")),
        # 상장주수: 코스닥 헤더는 '(천)' 단위로 표기. 단위가 확정되지 않았으므로 원값은 flags에 보존.
        "flags": {
            k: f.get(k) for k in ("시가총액규모", "지수업종대분류", "지수업종중분류", "지수업종소분류",
                                  "정리매매", "불성실공시", "단기과열", "공매도과열", "이상급등",
                                  "KRX300", "KOSPI200섹터업종", "KOSDAQ150", "상장주수", "결산월")
            if f.get(k) not in (None, "")
        },
    }

