# 데이터 Provider 명세

## 1. 공통 인터페이스 (`app/providers/base.py`)

```python
class BaseProvider(ABC):
    code: str; name: str; official_docs: str
    def is_configured(self) -> bool
    def capabilities(self) -> list[Capability]        # 구현/예정 기능 목록 (관리자 화면 표시)
    def test_connection(self) -> ConnectionTestResult  # 실제 API 최소 호출
    def call(method, url, *, endpoint, parse, params, json_body, headers, tr_id,
             max_retries, use_cache, on_auth_error)     # 모든 외부 호출의 단일 통로
```

`call()` 이 보장하는 것:

| 기능 | 방식 |
|---|---|
| 호출량 제한 | 스레드 안전 토큰 버킷(`TokenBucket`), 제공처별 기본값 + 관리자 화면에서 조정 |
| 일일 한도 | 호출 전 `UsageRecorder.count_today()` 확인 → 초과 시 `QuotaExceededError`(재시도 안 함, Worker 가 다음날 00:10 로 연기) |
| 자동 재시도 | `RateLimitError`, `TransientError`, 네트워크 오류 → 지수 백오프+full jitter (`HTTP_MAX_RETRIES`, 기본 4회) |
| 토큰 갱신 | `AuthError` 발생 시 `on_auth_error` 콜백으로 1회 재발급 후 재시도(KIS) |
| 중복 요청 방지 | 동일 요청(메서드·URL·파라미터·TR) 2초 응답 캐시 + 동시 요청 단일화 |
| 사용량 기록 | 성공·실패·시도 횟수·지연시간을 `api_usage_logs` 에 기록 |
| 비밀정보 보호 | 오류 메시지·로그·원본 메타데이터에서 키·토큰 마스킹 |
| 원본 보관 | `save_raw(RawPayload)` → 로컬 스풀 gzip + `storage_objects` |

오류 계층: `ProviderError` ⊃ `NotConfiguredError`, `AuthError`, `RateLimitError`(재시도), `TransientError`(재시도), `QuotaExceededError`, `NoDataError`, `ResponseFormatError`.

## 2. 제공처별

### 한국투자증권 (`kis.py`)
- 도메인: 실전 `https://openapi.koreainvestment.com:9443`, 모의 `https://openapivts.koreainvestment.com:29443`
- 공통 헤더: `authorization: Bearer`, `appkey`, `appsecret`, `tr_id`, `custtype: P`
- 토큰: 메모리 → `provider_auth_tokens` 순으로 재사용, 만료 30분 전 갱신. `access_token_token_expired`(KST) 기준
- 결과 판정: `rt_cd == "0"` 성공. `EGW00201` → RateLimit, `EGW00123/EGW00121` → 토큰 재발급, `EGW00133` → 토큰 발급 제한
- **주문 차단:** 경로에 `/trading/` 또는 `order` 가 포함되면 호출 전에 거부
- 마스터 파일: 고정폭(코스피 뒤 227자, 코스닥 221자) — 공식 `stocks_info/*.py` 필드 정의를 그대로 사용

### 공공데이터포털 (`public_data.py`)
- `https://apis.data.go.kr/1160100/{서비스}_V2/{오퍼레이션}_V2` (구 `/service/...` 경로는 폐기되어 `NO_OPENAPI_SERVICE_ERROR` 반환)
- 인증키: **Decoding 키** 사용. `%` 가 포함된 Encoding 키가 들어오면 자동 디코딩해 이중 인코딩을 방지
- 인증 오류가 JSON 요청에도 XML 로 오는 경우를 처리. 단건 응답(`item` 이 dict)과 빈 응답(`items: ""`) 처리
- 오류코드: 20·30·31·32·33 인증, 22 한도 초과, 01·02·04·05 일시 오류, 03 데이터 없음

### OpenDART (`dart.py`)
- `https://opendart.fss.or.kr/api/{path}?crtfc_key=…`
- `corpCode.xml` 은 ZIP. ZIP 시그니처(`PK`)가 아니면 오류 응답으로 해석
- status: 000 정상, 010·011·012·901 인증, 013·014 데이터 없음, 020 한도 초과, 800 점검

### ECOS (`ecos.py`)
- `https://ecos.bok.or.kr/api/{서비스}/{키}/json/kr/{시작}/{끝}/…`
- 인증키가 **URL 경로**에 들어가므로 `endpoint` 기록에는 키를 넣지 않는다(테스트로 검증)
- `INFO-200` 데이터 없음 → 빈 목록, `INFO-100` 인증, `ERROR-602` 과도 호출

## 3. 새 Provider 추가 절차

1. `BaseProvider` 상속 클래스 작성(위 규칙 준수, 정규화된 dict 반환)
2. `app/services/provider_runtime.py` 의 `PROVIDER_CLASSES` 에 등록
3. `app/services/seed.py` 에 권한 데이터셋 추가 후 `python -m app.cli seed`
4. `app/api/routes/admin.py` `PROVIDER_ENV` 에 인증 환경변수 추가, `.env.example` 갱신
5. Mock 테스트 작성(정상·오류·페이지네이션·마스킹), 실호출 후 [API_CAPABILITY_MATRIX.md](API_CAPABILITY_MATRIX.md) 갱신
