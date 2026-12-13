# 데이터 수집 정책

## 1. 수집 원칙

1. 공식 API 와 제공처가 공개한 파일만 사용한다(스크래핑 금지).
2. 모든 호출은 Provider 공통 경로(`BaseProvider.call`)를 거친다 — 호출 제한·재시도·기록·마스킹 일괄 적용.
3. 원본 응답은 가공 전에 보관한다(불변, 해시).
4. 제공처 값이 서로 달라도 덮어쓰지 않는다. 제공처별로 저장하고 우선순위로 선택한다.
5. 실시간(KIS)과 지연(공공데이터, D+1) 데이터를 구분한다. 공공데이터 시세는 "기준일 종가 확정값"으로 취급한다.

## 1-1. 수집 주체 — n8n (`COLLECTION_SOURCE=n8n`, 기본값)

외부 API 데이터 수집은 **n8n** 이 맡는다. 서버(`worker`·`scheduler`)는 외부 API 를 부르는 수집 작업 14종을 실행하지 않는다.

| 서버에서 막는 수집 작업 | n8n 이 채워야 하는 테이블 |
|---|---|
| `public_data.listed_sync`, `kis.master_sync`, `dart.corp_code_sync` | `companies`, `company_identifiers`, `stocks`, `stock_code_history` |
| `public_data.daily_prices`, `kis.daily_prices` | `stock_prices_daily`(제공처별 행, `provider_code`), `market_calendar` |
| `kis.index_daily`, `kis.holidays`, `kis.sector_sync` | `market_index_daily`, `market_calendar`, `sector_codes` |
| `kis.market_flows`, `kis.investor_flows` | `market_investor_flows`, `investor_flows_daily` |
| `dart.business_reports`, `dart.financials` | `business_reports`, `business_report_sections`, `financial_statements` |
| `ecos.verify_catalog`, `ecos.collect` | `economic_indicators`, `economic_indicator_revisions` |

- 막는 방식: 스케줄러가 이 작업을 일정에 올리지 않는다. 관리자 화면 등록·재실행은 409, CLI `enqueue`·`run-job` 은 종료 코드 2 로 거부한다. 이미 대기열에 있던 수집 작업은 worker 가 외부 호출 없이 `cancelled` 로 처리한다.
- **막지 않는 작업:** DB 만 읽는 작업은 그대로 동작한다. 분석(시장 종합·주도주·테마·숨은 상승주·스냅샷)과 점검(`quality.*`·`quality.accuracy`)이 해당한다. 사업보고서 재추출(`dart.business_reports_reparse`), 알림·리포트·텔레그램, AI, NAS·백업 작업도 마찬가지다.
- **n8n 완료 시각:** 분석 일정이 평일 14:30 부터이므로, n8n 은 그날 수집을 그 전에 끝내야 한다. 늦으면 관리자 「수집 작업」에서 분석 작업을 날짜를 지정해 다시 실행한다.
- **n8n 이 지킬 형식:** 아래 2장 우선순위와 단위 규칙(원·주·%)을 지킨다. 같은 키(종목·일자·제공처)는 upsert 한다. 데이터 정확성 점검(평일 15:30)이 누락·불일치를 찾아낸다.
- 관리자 「제공처 → 연결 테스트」는 키 확인용 단건 호출이라 막지 않는다.
- 서버가 다시 직접 수집하려면 `.env` 에 `COLLECTION_SOURCE=server` 를 넣고 api·worker·scheduler 를 재시작한다.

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

> 과거 상장폐지 종목은 공공데이터 기준일별 목록에 그 당시 존재하므로, 과거 시세 수집 시 해당 종목도 함께 들어온다(생존자 편향 방지). 단, `stocks` 에 없는 종목은 현재 `skipped_unknown_stock` 으로 건너뛴다 → **v0.2 과제: 과거 기준일 목록으로 마스터 소급 구축.**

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
