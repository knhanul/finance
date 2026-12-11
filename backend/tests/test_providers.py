"""Provider Mock 테스트. 응답 본문은 공식 문서/예제의 구조를 본뜬 가짜 데이터이며 실제 시세가 아니다."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
import respx

from app.providers.base import (
    AuthError,
    NoDataError,
    NullUsageRecorder,
    ProviderError,
    QuotaExceededError,
    RateLimitError,
)
from app.providers.dart import DartProvider, parse_corp_code_zip
from app.providers.ecos import EcosProvider
from app.providers.kis import (
    _KOSPI_NAMES,
    _KOSPI_WIDTHS,
    DOMAINS,
    EP_DAILY,
    EP_PRICE,
    KisProvider,
    master_to_stock_attrs,
    parse_master_text,
)
from app.providers.public_data import BASE_URL as PD_BASE
from app.providers.public_data import EP_LISTED, EP_STOCK_PRICE, PublicDataProvider
from tests.conftest import no_sleep

pytestmark = pytest.mark.mock

KIS = DOMAINS["real"]


def _kis(settings, **kw):
    return KisProvider(settings, sleep=no_sleep, **kw)


def _token_route(mock, expires_in_hours=24):
    exp = (datetime.now(timezone(timedelta(hours=9))) + timedelta(hours=expires_in_hours)).strftime("%Y-%m-%d %H:%M:%S")
    return mock.post(f"{KIS}/oauth2/tokenP").mock(return_value=httpx.Response(200, json={
        "access_token": "tok-abc", "token_type": "Bearer", "expires_in": 86400,
        "access_token_token_expired": exp}))


# ── KIS ─────────────────────────────────────────────────────────
@respx.mock
def test_kis_token_is_cached_and_price_parsed(settings):
    token = _token_route(respx)
    price = respx.get(f"{KIS}{EP_PRICE[0]}").mock(return_value=httpx.Response(200, json={
        "rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리", "output": {"stck_prpr": "1000"}}))
    usage = NullUsageRecorder()
    p = _kis(settings, usage=usage)
    p.dedupe_ttl_seconds = 0
    assert p.get_current_price("005930")["stck_prpr"] == "1000"
    assert p.get_current_price("005930")["stck_prpr"] == "1000"
    assert token.call_count == 1  # 토큰 재사용
    assert price.call_count == 2
    req = price.calls[0].request
    assert req.headers["tr_id"] == "FHKST01010100"
    assert req.headers["authorization"] == "Bearer tok-abc"
    assert req.headers["custtype"] == "P"
    # 사용량 기록에 비밀값이 남지 않음
    assert all("TESTAPPKEY" not in json.dumps(r, default=str) for r in usage.records)


@respx.mock
def test_kis_expired_token_refreshes_once(settings):
    token = _token_route(respx)
    respx.get(f"{KIS}{EP_PRICE[0]}").mock(side_effect=[
        httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다."}),
        httpx.Response(200, json={"rt_cd": "0", "msg_cd": "0", "msg1": "", "output": {"stck_prpr": "5"}}),
    ])
    p = _kis(settings)
    assert p.get_current_price("005930")["stck_prpr"] == "5"
    assert token.call_count == 2


@respx.mock
def test_kis_rate_limit_retries(settings):
    _token_route(respx)
    route = respx.get(f"{KIS}{EP_PRICE[0]}").mock(side_effect=[
        httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}),
        httpx.Response(200, json={"rt_cd": "0", "msg_cd": "0", "msg1": "", "output": {"stck_prpr": "7"}}),
    ])
    assert _kis(settings).get_current_price("005930")["stck_prpr"] == "7"
    assert route.call_count == 2


@respx.mock
def test_kis_business_error_not_retried(settings):
    _token_route(respx)
    route = respx.get(f"{KIS}{EP_PRICE[0]}").mock(return_value=httpx.Response(
        200, json={"rt_cd": "1", "msg_cd": "OPSQ0002", "msg1": "없는 종목"}))
    with pytest.raises(ProviderError) as ei:
        _kis(settings).get_current_price("999999")
    assert ei.value.code == "OPSQ0002"
    assert route.call_count == 1


def test_kis_blocks_trading_api(settings):
    with pytest.raises(ProviderError) as ei:
        _kis(settings).get("/uapi/domestic-stock/v1/trading/order-cash", "TTTC0802U", {})
    assert ei.value.code == "FORBIDDEN_TRADING_API"


@respx.mock
def test_kis_daily_paginates_100_rows(settings):
    _token_route(respx)

    def rows(end: date, n: int):
        return [{"stck_bsop_date": (end - timedelta(days=i)).strftime("%Y%m%d"), "stck_clpr": "100",
                 "stck_oprc": "99", "stck_hgpr": "101", "stck_lwpr": "98", "acml_vol": "10",
                 "acml_tr_pbmn": "1000", "prdy_vrss": "1", "prdy_vrss_sign": "2", "mod_yn": "N"} for i in range(n)]

    def handler(request: httpx.Request):
        end = datetime.strptime(request.url.params["FID_INPUT_DATE_2"], "%Y%m%d").date()
        assert request.url.params["FID_ORG_ADJ_PRC"] == "1"
        n = 100 if end == date(2024, 12, 31) else 30
        return httpx.Response(200, json={"rt_cd": "0", "msg_cd": "0", "msg1": "", "output1": {},
                                         "output2": rows(end, n)})

    route = respx.get(f"{KIS}{EP_DAILY[0]}").mock(side_effect=handler)
    out = _kis(settings).get_daily_prices("005930", date(2024, 1, 1), date(2024, 12, 31), adjusted=False)
    assert route.call_count == 2
    assert len(out) == 130
    assert out[0]["trade_date"] < out[-1]["trade_date"]
    assert out[-1]["close"] == "100" and out[-1]["extra"] == {"mod_yn": "N"}


def test_kis_not_configured(settings):
    s = settings.model_copy(update={"kis_app_key": None})
    r = KisProvider(s).test_connection()
    assert r.status == "not_configured" and not r.ok


def _master_line(code: str, isin: str, name: str, **fields: str) -> str:
    tail = ""
    for w, n in zip(_KOSPI_WIDTHS, _KOSPI_NAMES, strict=True):
        tail += fields.get(n, "").ljust(w)[:w]
    return f"{code:<9}{isin:<12}{name:<40}" + tail


def test_kis_master_parser():
    text = "\n".join([
        _master_line("005930", "KR7005930003", "삼성전자", 그룹코드="ST", 거래정지="N", 관리종목="N",
                     상장일자="19750611", 액면가="100"),
        _master_line("069500", "KR7069500007", "KODEX 200", 그룹코드="EF", 거래정지="Y"),
    ])
    recs = parse_master_text(text, "KOSPI")
    assert [r["short_code"] for r in recs] == ["005930", "069500"]
    assert recs[0]["name"] == "삼성전자" and recs[0]["isin"] == "KR7005930003"
    a = master_to_stock_attrs(recs[0])
    assert a["security_type"] == "stock" and a["listing_date"] == date(1975, 6, 11) and a["par_value"] == 100
    b = master_to_stock_attrs(recs[1])
    assert b["security_type"] == "etf" and b["is_suspended"] is True


# ── 공공데이터포털 ─────────────────────────────────────────────────
def _pd_body(items, total, page=1):
    return {"response": {"header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                         "body": {"numOfRows": 2, "pageNo": page, "totalCount": total,
                                  "items": {"item": items}}}}


@respx.mock
def test_public_data_pagination_and_key_decoding(settings):
    def handler(request: httpx.Request):
        # Encoding 키가 주어져도 한 번만 인코딩되어 전송되어야 한다
        assert request.url.params["serviceKey"] == "PUBLICKEY+1234567890=="
        page = int(request.url.params["pageNo"])
        items = [{"basDt": "20241230", "srtnCd": f"A0000{page}{i}", "isinCd": f"KR70000{page}{i}0003",
                  "mrktCtg": "KOSPI", "itmsNm": f"종목{page}{i}", "crno": "1101110000000", "corpNm": "회사"}
                 for i in range(2 if page == 1 else 1)]
        return httpx.Response(200, json=_pd_body(items, 3, page))

    respx.get(f"{PD_BASE}/{EP_LISTED}").mock(side_effect=handler)
    p = PublicDataProvider(settings, sleep=no_sleep)
    out = p.listed_items(date(2024, 12, 30))
    assert len(out) == 3
    assert out[0]["short_code"] == "000010"  # 'A' 접두 제거


@respx.mock
def test_public_data_single_item_dict_and_empty(settings):
    respx.get(f"{PD_BASE}/{EP_STOCK_PRICE}").mock(side_effect=[
        httpx.Response(200, json=_pd_body({"basDt": "20241230", "srtnCd": "005930", "clpr": "53000",
                                           "trqu": "100", "trPrc": "5300000"}, 1)),
        httpx.Response(200, json=_pd_body("", 0)),
    ])
    p = PublicDataProvider(settings, sleep=no_sleep)
    p.dedupe_ttl_seconds = 0
    rows = p.stock_prices(date(2024, 12, 30))
    assert rows[0]["close"] == "53000" and rows[0]["trade_date"] == date(2024, 12, 30)
    assert p.stock_prices(date(2024, 12, 31)) == []


@respx.mock
def test_public_data_xml_auth_error(settings):
    xml = ("<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
           "<returnAuthMsg>SERVICE_KEY_IS_NOT_REGISTERED_ERROR</returnAuthMsg>"
           "<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
    respx.get(f"{PD_BASE}/{EP_LISTED}").mock(return_value=httpx.Response(200, text=xml))
    r = PublicDataProvider(settings, sleep=no_sleep).test_connection()
    assert r.status == "auth_failed" and "SERVICE_KEY_IS_NOT_REGISTERED" in r.message


@respx.mock
def test_public_data_quota_not_retried(settings):
    xml = ("<OpenAPI_ServiceResponse><cmmMsgHeader><returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR"
           "</returnAuthMsg><returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>")
    route = respx.get(f"{PD_BASE}/{EP_LISTED}").mock(return_value=httpx.Response(200, text=xml))
    with pytest.raises(QuotaExceededError):
        PublicDataProvider(settings, sleep=no_sleep).listed_items(date(2024, 1, 2))
    assert route.call_count == 1


def test_daily_quota_enforced_locally(settings):
    usage = NullUsageRecorder()
    usage.records = [{"provider_code": "public_data"}] * 3
    p = PublicDataProvider(settings, usage=usage, daily_limit=3, sleep=no_sleep)
    with pytest.raises(QuotaExceededError):
        p.fetch_page(EP_LISTED, {}, 1)


# ── OpenDART ────────────────────────────────────────────────────
def _corp_zip() -> bytes:
    xml = """<?xml version="1.0" encoding="UTF-8"?><result>
<list><corp_code>00126380</corp_code><corp_name>삼성전자</corp_name><corp_eng_name>SAMSUNG ELECTRONICS CO,.LTD</corp_eng_name><stock_code>005930</stock_code><modify_date>20240101</modify_date></list>
<list><corp_code>00999999</corp_code><corp_name>비상장사</corp_name><corp_eng_name></corp_eng_name><stock_code> </stock_code><modify_date>20230101</modify_date></list>
</result>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("CORPCODE.xml", xml.encode())
    return buf.getvalue()


@respx.mock
def test_dart_corp_codes(settings):
    respx.get("https://opendart.fss.or.kr/api/corpCode.xml").mock(return_value=httpx.Response(200, content=_corp_zip()))
    out = DartProvider(settings, sleep=no_sleep).corp_codes()
    assert out[0] == {"corp_code": "00126380", "corp_name": "삼성전자",
                      "corp_eng_name": "SAMSUNG ELECTRONICS CO,.LTD", "stock_code": "005930",
                      "modify_date": date(2024, 1, 1)}
    assert out[1]["stock_code"] is None
    assert len(parse_corp_code_zip(_corp_zip())) == 2


@respx.mock
def test_dart_status_codes(settings):
    route = respx.get("https://opendart.fss.or.kr/api/company.json")
    route.mock(return_value=httpx.Response(200, json={"status": "010", "message": "등록되지 않은 키입니다."}))
    r = DartProvider(settings, sleep=no_sleep).test_connection()
    assert r.status == "auth_failed"
    route.mock(return_value=httpx.Response(200, json={"status": "020", "message": "요청 제한을 초과하였습니다."}))
    with pytest.raises(QuotaExceededError):
        DartProvider(settings, sleep=no_sleep).company("00126380")
    route.mock(return_value=httpx.Response(200, json={"status": "013", "message": "조회된 데이타가 없습니다."}))
    with pytest.raises(NoDataError):
        DartProvider(settings, sleep=no_sleep).company("00000000")


@respx.mock
def test_dart_corp_code_error_is_not_zip(settings):
    respx.get("https://opendart.fss.or.kr/api/corpCode.xml").mock(return_value=httpx.Response(
        200, content='<?xml version="1.0"?><result><status>011</status><message>사용할 수 없는 키</message></result>'.encode()))
    with pytest.raises(AuthError):
        DartProvider(settings, sleep=no_sleep).corp_codes()


@respx.mock
def test_dart_disclosure_pages(settings):
    def handler(request):
        page = int(request.url.params["page_no"])
        return httpx.Response(200, json={"status": "000", "message": "정상", "page_no": page, "total_page": 2,
                                         "list": [{"rcept_no": f"2024000{page}"}]})

    respx.get("https://opendart.fss.or.kr/api/list.json").mock(side_effect=handler)
    out = DartProvider(settings, sleep=no_sleep).disclosures(date(2024, 1, 1), date(2024, 1, 31))
    assert [x["rcept_no"] for x in out] == ["20240001", "20240002"]


# ── ECOS ────────────────────────────────────────────────────────
@respx.mock
def test_ecos_search_paging_and_key_masking(settings):
    usage = NullUsageRecorder()

    def handler(request: httpx.Request):
        parts = request.url.path.split("/")
        start = int(parts[6])
        rows = [{"STAT_CODE": "722Y001", "ITEM_CODE1": "0101000", "TIME": f"2024{start:04d}", "DATA_VALUE": "3.5",
                 "UNIT_NAME": "연%"}]
        return httpx.Response(200, json={"StatisticSearch": {"list_total_count": 2, "row": rows}})

    route = respx.get(url__regex=r"https://ecos\.bok\.or\.kr/api/StatisticSearch/.*").mock(side_effect=handler)
    p = EcosProvider(settings, usage=usage, sleep=no_sleep)
    out = p._paged("StatisticSearch", "722Y001", "D", "20240101", "20240131", "0101000",
                   dataset="t", page_size=1)
    assert len(out) == 2 and route.call_count == 2
    assert "/StatisticSearch/ECOSKEY1234567890ABC/json/kr/1/1/722Y001/D/20240101/20240131/0101000" in str(
        route.calls[0].request.url)
    assert all("ECOSKEY" not in r["endpoint"] for r in usage.records)


@respx.mock
def test_ecos_errors(settings):
    route = respx.get(url__regex=r"https://ecos\.bok\.or\.kr/api/.*")
    route.mock(return_value=httpx.Response(200, json={"RESULT": {"CODE": "INFO-100", "MESSAGE": "인증키가 유효하지 않습니다."}}))
    r = EcosProvider(settings, sleep=no_sleep).test_connection()
    assert r.status == "auth_failed" and "ECOSKEY" not in r.message
    route.mock(return_value=httpx.Response(200, json={"RESULT": {"CODE": "INFO-200", "MESSAGE": "해당하는 데이터가 없습니다."}}))
    assert EcosProvider(settings, sleep=no_sleep).search("722Y001", "D", "20240101", "20240102", "0101000") == []
    route.mock(return_value=httpx.Response(200, json={"RESULT": {"CODE": "ERROR-602", "MESSAGE": "과도한 호출"}}))
    with pytest.raises(RateLimitError):
        EcosProvider(settings, sleep=no_sleep).request("KeyStatisticList", 1, 1)
