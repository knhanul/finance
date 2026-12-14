# 데이터 수집 정책

## 1. 수집 원칙

1. 공식 API 와 제공처가 공개한 파일만 사용한다(스크래핑 금지).
2. 모든 호출은 Provider 공통 경로(`BaseProvider.call`)를 거친다 — 호출 제한·재시도·기록·마스킹 일괄 적용.
3. 원본 응답은 가공 전에 보관한다(불변, 해시).
4. 제공처 값이 서로 달라도 덮어쓰지 않는다. 제공처별로 저장하고 우선순위로 선택한다.
5. 실시간(KIS)과 지연(공공데이터, D+1) 데이터를 구분한다. 공공데이터 시세는 "기준일 종가 확정값"으로 취급한다.

## 1-1. 수집 실행 구조 — n8n 트리거 + 서버 worker 수집 (`COLLECTION_SOURCE=server`, 기본값)

**실행 시각은 n8n 이 정하고, 실제 외부 API 호출과 저장은 서버 worker 가 한다.** 수집 코드의 호출 제한, 재시도, 원본 보관, 마스킹, 교차 검증을 그대로 쓰기 위해서다.

```
n8n(KST 일정) ──POST /api/scheduler/jobs (X-Scheduler-Token)──▶ data_collection_jobs ──▶ finance-worker ──▶ KIS·공공데이터·DART·ECOS
```

- **인증:** `SCHEDULER_API_TOKEN`(.env, 32자 이상 권장)을 `X-Scheduler-Token` 헤더로 보낸다. 토큰이 없거나 틀리면 401, 서버에 토큰이 설정되지 않았으면 503 이다.
  - 할 수 있는 일은 작업 등록 하나뿐이다. 등록할 수 있는 작업 유형은 관리자 화면과 같은 목록(`REGISTRY`)으로 제한된다. 등록하는 쪽은 `created_by=scheduler:n8n` 으로 기록된다.
  - n8n 은 Docker 내부망(`http://finance-api:8000`)으로 호출한다. 이 경로를 외부에 공개할 필요는 없다.
- **중복 방지:** n8n 은 작업·날짜별 `dedupe_key` 를 보낸다. 같은 키의 작업이 대기·실행 중이면 새로 만들지 않는다. 끝난 뒤 같은 키로 다시 보내면 새 작업이 된다.
- **내장 스케줄러와의 관계:** n8n 이 맡은 작업은 관리자 「수집 작업 → 일정」에서 **중지**로 둔다(현재 16개 중지). 나머지 분석·리포트·백업 일정은 내장 스케줄러가 계속 실행한다.

### n8n 워크플로 (2026-12-13 등록, KST)

| 워크플로 | 요일 | 작업 |
|---|---|---|
| `nuniFinanceDaily` | 매일 | 02:00 `nas.sync`(limit 20000), 06:00 `dart.corp_code_sync`, 23:30 `quality.missing_scan` |
| `nuniFinanceMorning` | 평일 | 07:00 `kis.holidays`, 07:30 `kis.master_sync`, 07:35 `kis.sector_sync`, 08:00 `ecos.collect` 12종(일별 9종 최근 45일, 월별 3종 `ccsi`·`cpi`·`m2` 최근 14개월) |
| `nuniFinanceAfternoon` | 평일 | 13:30 `public_data.listed_sync`, 13:45 `public_data.daily_prices`, 14:05 `kis.market_flows`, 14:10 `kis.investor_flows`, 14:30 `analysis.market_summary`, 14:35 `analysis.leaders`, 14:40·14:45·14:50 `ai.enqueue`(`market-summary`·`daily-story`·`market-leaders`), 15:50 `kis.index_daily` |

워크플로를 바꾸면 이 표와 관리자 일정의 중지 목록을 함께 맞춘다.

테마·기업관계 수집(`themes.naver_sync` 매일 07:00 → `themes.scores`, `relations.contract_sync` 평일 18:30)의 권장 일정과 주의점은 [OPERATIONS_MANUAL.md](OPERATIONS_MANUAL.md) 3-1 에 있다. n8n 에 추가하면 위 표에도 적는다.

### 네이버 증권 테마 수집 원칙

- 공식 제휴 API 가 아니다. 출처는 `NAVER_THEME_SOURCES` 순서(기본 `mobile_api,legacy_html`)로 쓰고, 앞 출처가 실패하면 다음 출처로 넘어간다.
  - `mobile_api`: 새 증권 사이트(stock.naver.com)가 쓰는 로그인·키 없는 공개 JSON — 목록 `https://m.stock.naver.com/api/stocks/theme?page=N&pageSize=100`, 종목 `https://m.stock.naver.com/api/stocks/theme/{번호}?page=N&pageSize=100`(편입 사유는 `themeItemInfoMap`).
  - `legacy_html`: 기존 웹 페이지 `finance.naver.com/sise/theme.naver`, 테마별 `sise_group_detail.naver`(2026-12 부터 새 사이트로 302 이동 중).
  - 테마 번호는 두 출처가 같다(slug `naver-<번호>`). 번호가 대거 바뀌면 반영하지 않는다(안전장치).
- 리다이렉트는 네이버 도메인(`naver.com`, `*.naver.com`) 안에서만 최대 5번 따라가고, 다른 도메인으로 가면 이동할 주소(Location)를 오류에 남기고 실패한다.
- 개인·지인용 비공개 서비스 내부에서만 쓴다(`data_licenses` 의 `naver/theme_list`).
- 하루 1회, 요청 사이 `NAVER_REQUEST_INTERVAL_SECONDS`(기본 1.5초, 최소 1초) 대기, 식별용 `NAVER_USER_AGENT`, 요청마다 `NAVER_MAX_RETRIES`(기본 3)회 재시도 후 작업 중단.
- 받은 목록 전체를 JSON 으로 원본 보관소에 남긴다(`naver/theme_snapshot`).

### 외부 직접 수집 모드 (`COLLECTION_SOURCE=external`, 현재 사용 안 함)

외부 시스템이 API 를 직접 호출해 DB 에 넣는 구조로 바꿀 때만 쓴다. 이 모드에서는 외부 수집 작업 16종을 서버가 등록하지도 실행하지도 않는다.
- 막는 방식: 스케줄러는 건너뛴다. 관리자 화면·스케줄러 API 는 409, CLI 는 종료 코드 2 로 거부한다. 이미 대기열에 있던 작업은 worker 가 호출 없이 `cancelled` 로 처리한다.
- 막는 작업: KIS·공공데이터·DART·ECOS·네이버 테마 수집 16종(`themes.naver_sync`·`relations.contract_sync` 포함).
- **주의:** 서버 worker 로 수집 중일 때(예: 과거 시세 백필) 이 모드로 바꾸면 대기열의 수집 작업이 모두 취소된다.

외부 시스템이 채워야 하는 테이블:

| 서버가 막는 작업 | 채워야 하는 테이블 |
|---|---|
| `public_data.listed_sync`, `kis.master_sync`, `dart.corp_code_sync` | `companies`, `company_identifiers`, `stocks`, `stock_code_history` |
| `public_data.daily_prices`, `kis.daily_prices` | `stock_prices_daily`(제공처별 행, `provider_code`), `market_calendar` |
| `kis.index_daily`, `kis.holidays`, `kis.sector_sync` | `market_index_daily`, `market_calendar`, `sector_codes` |
| `kis.market_flows`, `kis.investor_flows` | `market_investor_flows`, `investor_flows_daily` |
| `dart.business_reports`, `dart.financials` | `business_reports`, `business_report_sections`, `financial_statements` |
| `ecos.verify_catalog`, `ecos.collect` | `economic_indicators`, `economic_indicator_revisions` |
| `themes.naver_sync` | `themes`(origin naver), `theme_stocks`(origin naver), `theme_membership_history` |
| `relations.contract_sync` | `supply_contract_disclosures`, `company_relationships`(origin contract) |

## 2. 제공처 우선순위

| 데이터 | 우선 | 다음 | 불일치 처리 |
|---|---|---|---|
| 일별 종가·거래량(원주가) | public_data | kis | `data_quality_logs`(cross_provider_mismatch) 기록, 화면은 public_data 사용, 두 값 모두 보존 |
| 수정주가 | kis(`adjusted=true`) | — | 액면분할·병합 시 v0.2에서 `corporate_actions` 와 대조 |
| 종목 목록 | public_data | kis 마스터 | 한쪽에만 있는 종목은 `source_seen` 으로 추적 |
| 종목 상태 플래그 | kis 마스터 | — | — |

## 3. 기본 일정 (KST, 관리자 화면에서 변경 가능)

| 시각 | 요일 | 작업 | 비고 |
|---|---|---|---|
| 06:00 | 매일 | `dart.corp_code_sync` | DART 고유번호(일 1회) |
| 07:30 | 평일 | `kis.master_sync` | 장 시작 전 종목 상태 |
| 13:30 | 평일 | `public_data.listed_sync` | 직전 평일 기준. **갱신 시각 실측 후 조정** |
| 13:45 | 평일 | `public_data.daily_prices` | 직전 평일 전 종목 시세 |
| 23:30 | 매일 | `quality.missing_scan` | 최근 30일 누락 탐색 |
| 02:00 | 매일 | `nas.sync` | 원본 NAS 전송 |

요구사항 12장의 장중·AI 일정(08:30 이야기 생성, 10:00/14:00 주도주 등)은 해당 기능 단계에서 추가한다. 정규시장 종료(15:30)와 최종 데이터 확정 시각(공공데이터 D+1)을 구분한다.

## 4. 과거 데이터 일괄 구축 절차

1. `public_data.listed_sync` (최근 기준일) → `kis.master_sync` → `dart.corp_code_sync`
2. `public_data.daily_prices` 를 월 단위 범위(`{"start","end"}`)로 나누어 등록 — 일일 한도(기본 10,000) 안에서 진행. 한 날짜 ≈ 3페이지(1,000건/페이지).
3. 빈 날짜(휴장일 또는 미제공)는 결과의 `empty_days` 로 확인
4. 필요한 종목은 `kis.daily_prices` (`adjusted: true`)로 수정주가 보완
5. `quality.cross_validate`, `quality.missing_scan` 실행 → 누락분 재수집

6. (v1.1) 상장폐지 종목 보강: 시세 행에 있으나 `stocks` 에 없는 종목은 **미확인(`status=unconfirmed`)** 으로 자동 등록하고 시세를 저장한다(`stock_master.ensure_from_price_rows`). 이전 버전으로 수집한 기간은 `reprocess.public_prices` 로 보관 원본을 다시 읽어 복구한다(아래).
7. (v1.1) 분석 이력 일괄 계산: 관리자 「과거 이력 구축」 또는 `history.backfill` 작업(아래).

> 과거 상장폐지 종목은 공공데이터 기준일별 시세에 그 당시 존재하므로 함께 저장해야 생존 편향이 없다.
> v1.0 까지는 마스터에 없는 종목을 `skipped_unknown_stock` 으로 버렸다. v1.1 부터는 미확인 종목으로 등록한다.

### 4-1. 미확인 종목(`unconfirmed`) 규칙

- 상장폐지로 **단정하지 않는다**(자동 상장폐지 처리 금지 원칙). 이후 `public_data.listed_sync` 목록에 보이면 `listed` 로 바뀌고 `stock_code_history` 에 남는다.
- `flags`: `source=price_history`, `first_price_date`·`last_price_date`(시세가 관측된 기간).
- 증권 유형 추정: 이름에 `스팩` → `spac`; 단축코드 끝자리가 0이 아니고 이름이 `우`·`2우B` 등으로 끝나면 `preferred`(‘미래에셋대우’처럼 우로 끝나는 보통주 오판 방지); 나머지 `unknown`(분석 대상에 포함).
- 현재 상태를 보여주는 화면·수집(상장 종목 수, 사업보고서·재무 수집 대상 등)은 `listed` 만 쓰므로 섞이지 않는다. 과거 날짜 분석(주도주·숨은 상승주·시장 종합)은 그날 시세가 있는 종목을 모두 쓴다.

### 4-2. 원본 재처리 `reprocess.public_prices`

- `storage_objects`(provider `public_data`, dataset `stock_price_info`)의 `as_of` 가 기간 안인 원본을 날짜·수집 순서대로 읽는다. **외부 API 를 호출하지 않으므로** `COLLECTION_SOURCE=external` 에서도 실행된다.
- 파일 sha256 을 확인하고 다르거나(`hash_mismatch`) 읽을 수 없거나(`bad_files`) 없으면(`missing_files`) 건너뛰고 개수만 남긴다.
- upsert 이므로 여러 번 돌려도 결과가 같다. 같은 날 파일이 여럿이면 나중에 수집한 값이 남는다.
- 전체 시장 조회 파일(`basDt`, 종목 지정 없음)에 행이 있던 날만 개장일로 기록한다.
- `max_days`(기본 120)일씩 처리하고 다음 구간 작업을 우선순위 200 으로 다시 등록한다.

### 4-3. 분석 이력 일괄 계산 `history.backfill`

- 시세 저장일마다 **오래된 날부터** 시장 종합 → 주도주 → 테마 온도 → 숨은 상승주를 계산하고, 끝나면 시장 스냅샷을 전체 재계산한다. ‘신규 진입·발견’ 사건은 직전 계산과 비교해 만들어지므로 순서가 중요하다.
- 진행 상태는 `system_settings['history_backfill']`. `chunk_days`(기본 20)일씩 작업 하나가 처리하고 다음 묶음을 등록한다(우선순위 200, 일상 작업 뒤). 워커가 멈췄다 다시 떠도 마지막 계산일 다음 날부터 이어진다.
- 하루·단계 오류는 기록(최대 200건 보관, 건수는 전부)하고 계속한다. 일시정지·재개·취소는 날짜 경계에서 반영된다.
- AI 해설은 만들지 않는다(`trigger_ai=False`).
- 한계: 테마 구성 종목과 종목 플래그(관리종목 등)는 **현재 상태**를 쓰므로 과거 날짜 결과에 사후 정보가 일부 섞인다. 시세·점수는 그날까지의 데이터만 쓴다.

## 5. 실패 처리

| 상황 | 처리 |
|---|---|
| 키 미설정 | 즉시 실패(재시도 없음), 관리자 화면 표시 |
| 인증 실패 | 재시도 없음, `data_providers.last_error` |
| 초당 한도 초과·5xx·네트워크 | Provider 내부 백오프 재시도 → 그래도 실패 시 작업 재시도(30초·60초·120초 …, 최대 3회) |
| 일일 한도 초과 | 다음날 00:10 으로 연기(시도 횟수 미차감) |
| 데이터 없음 | 정상 종료(행 0) |
| Worker 비정상 종료 | 2시간 후 `queued` 복귀 |

## 6. 중복 방지

- 작업: `dedupe_key` 부분 유니크 인덱스(활성 작업 1개)
- 스케줄: `scheduler_state` 에 엔트리별 마지막 실행일
- 데이터: upsert(PK 충돌 시 갱신) — 재수집해도 행이 늘지 않음
- 요청: 2초 응답 캐시
