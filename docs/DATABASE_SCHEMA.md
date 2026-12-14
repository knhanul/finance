# 데이터베이스 스키마

- 소스: `backend/app/db/models.py`, 마이그레이션: `backend/alembic/versions/`
- 운영 DB: PostgreSQL 16 (서버 로컬 SSD). 시간은 모두 `timestamptz`, 날짜 기준은 KST.

## 1. v0.1 구현 ERD

```mermaid
erDiagram
    data_providers ||--o{ data_licenses : "dataset 권한"
    data_providers ||--o{ provider_auth_tokens : "KIS 토큰"
    data_collection_jobs ||--o{ collection_errors : ""
    companies ||--o{ stocks : "발행"
    companies ||--o{ company_identifiers : "DART/crno/종목코드"
    stocks ||--o{ stock_code_history : "이름·시장·상태 변경"
    stocks ||--o{ stock_prices_daily : "제공처별 일봉"
    storage_objects ||--o{ stock_prices_daily : "raw_object_id"
    economic_indicator_catalog ||--o{ economic_indicators : ""
    economic_indicator_catalog ||--o{ economic_indicator_revisions : ""

    stocks {
        int id PK
        string isin UK "불변 식별자"
        string short_code "변경 가능 → history"
        string name
        string market "KOSPI/KOSDAQ/KONEX"
        string security_type "stock/preferred/etf/etn/reit/spac…"
        int company_id FK
        date listing_date
        date delisting_date
        string status "listed/delisted/unconfirmed"
        jsonb flags "KIS 마스터 원값, 목록 누락 표시"
        jsonb source_seen "제공처별 마지막 확인일"
    }
    stock_prices_daily {
        int stock_id PK
        date trade_date PK
        string provider_code PK
        bool adjusted PK "수정주가 여부"
        numeric open_high_low_close
        bigint volume "주"
        numeric trading_value "원"
        numeric market_cap "원"
        string quality_status "unchecked/verified/mismatch"
        bigint raw_object_id FK
    }
    companies {
        int id PK
        string dart_corp_code UK
        string crno "법인등록번호"
        string name
    }
    data_collection_jobs {
        bigint id PK
        string job_type
        string status "queued/running/succeeded/failed/cancelled"
        int priority
        string dedupe_key "활성 작업 부분 유니크"
        int attempts
        timestamptz run_after
    }
    storage_objects {
        bigint id PK
        string relative_path UK
        string sha256
        string sync_status "pending/synced/failed/disabled"
    }
```

## 2. 테이블 목록

### 시스템 관리 (구현)

| 테이블 | 용도 | 비고 |
|---|---|---|
| `data_providers` | 제공처 설정·상태·최근 테스트 결과 | 인증키는 별도 암호화 테이블 |
| `provider_credentials` | 관리자 화면에서 입력한 인증키(Fernet 암호문) | PK=항목명. `.env` 값이 우선 |
| `credential_audit_logs` | 인증키 입력·삭제 이력 | 값은 기록하지 않음 |
| `provider_auth_tokens` | KIS Access Token 캐시 | 프로세스 간 공유로 재발급 최소화(발급 1분당 1회 제한) |
| `data_licenses` | 데이터셋별 8개 이용 권한 | 기본 `unverified` |
| `api_usage_logs` | 모든 외부 호출 기록 | 일일 한도 계산에 사용 |
| `data_collection_jobs` | 작업 대기열 | 부분 유니크 인덱스 `uq_jobs_active_dedupe` |
| `collection_errors` | 작업 실패 상세 | |
| `data_quality_logs` | 교차 검증 불일치 등 | `resolution` 에 처리 근거 |
| `storage_objects` | 원본 파일 메타·해시·NAS 동기화 상태 | |
| `system_settings` | 스케줄 등 JSON 설정 | |

### 기업 및 종목 (구현)

| 테이블 | 용도 |
|---|---|
| `companies` | 기업(DART 고유번호 기준) |
| `company_identifiers` | 기업 식별자 매핑 이력(`dart_corp_code`, `crno`, `stock_code` …) |
| `stocks` | 종목(ISIN 기준) |
| `stock_code_history` | 종목명·시장·단축코드·상태·구분 변경 이력 |
| `market_calendar` | 개장일(공공데이터 시세 존재일, KIS 휴장일 API) |

### 시세 (구현)

| 테이블 | 용도 |
|---|---|
| `stock_prices_daily` | 일봉. **제공처·수정주가 여부별 별도 행** — 원본 값을 덮어쓰지 않고 교차 검증 |

### 거시경제 (구현)

| 테이블 | 용도 |
|---|---|
| `economic_indicator_catalog` | 수집 대상 지표 정의(`verified` 로 코드 검증 여부) |
| `economic_indicators` | 기간별 값(`period` = ECOS TIME) |
| `economic_indicator_revisions` | 값 변경 시 이전 값 보존 |

### 시장 분석 (v0.2 구현)

| 테이블 | 설명 |
|---|---|
| `market_index_daily` | 지수 일별(코스피 0001·코스닥 1001·코스피200 2001). PK (index_code, trade_date, provider_code). 거래대금은 단위 미확인이라 `trading_value_raw` |
| `sector_codes` | KIS 업종 마스터(`idxcode.mst`) 코드·이름 |
| `market_summaries` | 시장 종합 계산 결과. PK (trade_date, market[KOSPI/KOSDAQ/ALL]), metrics·states·datasets·coverage·algorithm_version |

### AI·콘텐츠 (v0.2 구현)

| 테이블 | 설명 |
|---|---|
| `ai_prompt_versions` | 공통 스킬/작업 프롬프트 버전 |
| `ai_jobs` | AI 작업 큐. 부분 유니크 인덱스 `uq_ai_jobs_active_dedupe`(queued/leased 상태의 dedupe_key) |
| `ai_job_logs` | 작업 이벤트 |
| `ai_responses` | 응답 원문·파싱 결과·검증 결과·모델·제공자 |
| `ai_stories` | 이야기(draft/held/published/unpublished/rejected) |
| `ai_story_sources` | 이야기 근거 |
| `ai_story_events` | 수정(이전 값)·발행·상태 변경 이력 |

### 수급·주도주 (v0.3 구현, 마이그레이션 0004)

| 테이블 | 설명 |
|---|---|
| `investor_flows_daily` | 종목별 투자자 순매수 수량(외국인·기관·개인), 종가, 순매수 대금 원값(`*_value_raw`, 단위 미확인). PK (stock_id, trade_date, provider_code) |
| `market_investor_flows` | 시장별(KOSPI/KOSDAQ) 투자자 순매수. PK (market, trade_date, provider_code) |
| `analysis_algorithm_versions` | 분석 알고리즘 파라미터 버전(kind, version `ls-N`, params, active) |
| `leader_runs` | 기준일·기간별 계산 정보(버전, 대상·순위 수, 사용 데이터셋, 벤치마크) |
| `leader_scores` | 종목별 점수·지표 구성·적용 가중치·확보율·전체/시장/규모별 순위·라벨. PK (trade_date, period, stock_id) |
| `leader_events` | 신규·강화·약화·후보·이탈·교체 사건. 유니크(trade_date, period, event_type, stock_id, NULLS NOT DISTINCT) |

### 사업보고서 (v0.4①, 마이그레이션 0005)

| 테이블 | 설명 |
|---|---|
| `business_reports` | 기업별 사업보고서(최종 정정본) 1건: 접수번호(유니크)·보고서명·사업연도 말·접수일·원본 ZIP(`storage_object_id`)·상태(parsed/partial/failed)·파서 버전·추출 항목·오류 |
| `business_report_sections` | 규칙 추출 항목 텍스트. PK (report_id, section_key). 키: business_full, overview, products, raw_materials, sales, contracts_rnd, risk, other_reference, affiliates, investments, new_business |

기업개황(`company.json`)은 `companies`(업종코드·대표자·설립일·결산월·홈페이지·법인등록번호)와 `companies.profile.dart` 에 반영한다.

### 테마 (v0.4②, 마이그레이션 0006)

| 테이블 | 설명 |
|---|---|
| `themes` | 계층형 테마(level 1 대·2 중·3 세부, parent_id), 상태(active·candidate·historical·merged), 키워드·다른 이름, 출처(seed·admin·ai·discovery), 병합 대상, 생애주기(④에서 계산) |
| `theme_relationships` | 유사(similar)·연관(related) 테마. (작은 id, 큰 id) 한 번만 |
| `theme_stocks` | 테마–종목 연결: 관계 유형(direct·indirect·new_business·market_expectation·unverified), 관련성 점수(0~100, 비우면 미평가), 이유, 최초 연결일, 마지막 검증일, 유효 기간, 상태(해제해도 삭제하지 않음) |
| `theme_membership_history` | 구성 변경 이력(연결·수정·검증·해제·병합/분리 이동), 전/후 값·사유·작업자 |
| `theme_evidence` | 연결 근거(사업보고서·공시·뉴스·관리자 메모). 사업보고서 근거는 저장된 원문에 있는 문장만, 접수번호·항목·원문 링크 기록 |

### 테마 자동 분류·발견 (v0.4③, 마이그레이션 0007)

| 테이블 | 설명 |
|---|---|
| `theme_link_suggestions` | 테마–종목 연결 제안: 출처(rule·ai), 관계 유형, 규칙 일치 점수 또는 AI 신뢰도, 근거(보고서 id·항목·인용), 접수번호, AI 작업 id, 상태(pending·accepted·rejected·superseded), 검토자 |
| `theme_candidates` | 신규 테마 후보: 출처(market·ai_report·admin), 탐지일, 제안 이름·설명·상위 테마·키워드, 구성 종목·통계(JSON), 근거, 중복 판정용 서명, AI 조사 결과, 상태(pending·approved·rejected), 편입 테마 id |

### 테마 온도·생애주기 (v0.4④, 마이그레이션 0008)

| 테이블 | 설명 |
|---|---|
| `theme_scores` | 테마별 일별 온도. PK (theme_id, trade_date). 기간·알고리즘 버전·점수·확보율·순위·지표 백분위·적용 가중치·원지표(평균 수익률·거래대금 비율·상승 비율·구성 종목 최대 50개)·구성 종목 수·생애주기·사용 데이터셋 |
| `theme_lifecycle_history` | 생애주기 변화(이전→이후 상태, 점수, 상세). 유니크 (theme_id, trade_date) |

### 재무·숨은 상승주·백테스트 (v0.5, 마이그레이션 0009–0011)

| 테이블 | 설명 |
|---|---|
| `financial_statements` | 정기보고서 재무(0009). 기업·사업연도·보고서 코드(분기)·연결/별도·접수번호·**접수일(사용 가능 시점)**·기간 말·통화·표준 계정 JSON(`{key:{name,amount,cum,prev,sj}}`)·출처. 유니크 (company_id, bsns_year, reprt_code, fs_div, rcept_no) — 정정 보고서는 새 행. 지표(`financial_metrics`)는 저장하지 않고 조회 시점 기준으로 계산 |
| `hidden_scans` | 숨은 상승주 탐색 실행(0010). PK trade_date. 알고리즘 버전·파라미터·대상 수·제외 수·유형별 수·사용 데이터셋·신규 발견 수 |
| `hidden_stock_scores` | 종목별 탐색 결과(0010). PK (trade_date, stock_id). 점수·확보율·지표·유형·신규 유형·유형별 사유 |
| `backtest_results` | 백테스트(0011). 종류·파라미터·요약(기간별 통계)·종목별 결과·주의 사항·사용 버전·데이터셋·실행자 |

### 금융 아카이브 (v0.6, 마이그레이션 0012–0013)

| 테이블 | 설명 |
|---|---|
| `market_snapshots` | 시장 스냅샷(0012). PK (trade_date, market). 시가총액 가중·중앙값 수익률, 상승 비율, 거래대금, 종목 수, 지수 수준(가중 수익률 누적), 특징 JSON(그날까지 자료로 계산), 버전 `snap-1`, 데이터셋 |
| `company_relationships` | 기업 간 관계(0013). from/to 기업, 관계 유형(affiliate·investment·supplier·customer·competitor·partner), 상태(suggested·active·rejected·removed), 출처(rule·admin·contract), 근거 JSON 목록(사업보고서 접수번호·항목·원문 문장 또는 관리자 메모), 검토자·검토 시각. 유니크 (from, to, 유형) |

### 개인화 (v0.7, 마이그레이션 0014)

| 테이블 | 설명 |
|---|---|
| `users` | 회원. 누니 ID 회원 ID(`nuni_sub`, 유니크)·닉네임·이메일(로그인 시 받은 값)·설정 JSON(알림 종류·가격 변동 기준·텔레그램 옵션)·텔레그램 chat id·연결 시각·연결 코드 **해시**와 만료·최근 접속. 개인 기능을 처음 쓸 때 생성, 회원이 삭제하면 아래 테이블까지 함께 삭제 |
| `watchlist_items` | 관심 항목. 회원·유형(stock·theme)·대상(단축코드·테마 slug)·메모. 유니크 (회원, 유형, 대상) |
| `user_notifications` | 알림. 종류·대상·거래일·제목·본문·링크·근거 데이터셋·중복 키(회원별 유니크)·읽음·텔레그램 발송 시각 |
| `finance_reports` | 일간·주간 리포트. 기간·제목·섹션 JSON(계산 결과와 데이터셋)·버전 `rp-1`. 유니크 (종류, 기간 끝) |
| `telegram_deliveries` | 텔레그램 발송 기록. 회원·종류·기간(유니크)·상태·오류(토큰 미포함). 메시지 본문은 저장하지 않음 |

### 품질 (v1.0, 마이그레이션 0015)

| 테이블 | 설명 |
|---|---|
| `data_accuracy_runs` | 데이터 정확성 점검 실행. 기준일·기간(일)·상태(ok·warning·error)·점검별 결과 JSON(상태·건수·예시 행)·소요 ms. 인덱스 `ix_accuracy_runs_as_of` |

### 테마·기업관계 자동 수집 (마이그레이션 0021)

| 테이블 | 설명 |
|---|---|
| `supply_contract_disclosures` | DART 「단일판매·공급계약체결」 공시 1건 = 1행(PK 접수번호). 공시 회사·계약명·계약상대방(이름·상장사면 company_id)·계약금액·매출액 대비·계약 시작/종료일·계약일·정정 여부·원문 링크·원본 보관 id·읽은 항목 원문(JSON)·파서 버전, 처리 결과(linked·existing·masked·unlisted·ambiguous·self·no_company·parse_failed), 만든 관계 id |

- 네이버 테마는 기존 테이블에 담는다: `themes.origin='naver'`·slug `naver-<번호>`, `theme_stocks.origin='naver'`, `theme_membership_history.actor='naver_sync'`. 컬럼 변경 없음.
- 동기화 결과는 `system_settings['ops.sync.naver_themes']`·`['ops.sync.supply_contracts']`(상태 ok·warning·error, 마지막 성공·오류)에 두고 「운영 상태」에 보인다.
- 0021 은 저장된 내장 일정(`collection_schedule`)의 `theme_rule_classify`·`relation_suggest` 를 「중지」로 바꾼다(되돌리기에서 다시 켜지 않음).

DB 백업 NAS 복사 기록은 테이블 대신 `system_settings['backup.nas_uploaded']`(파일 → 복사 시각)에 둔다.

과거 분석 이력 일괄 계산(v1.1) 진행 상태는 `system_settings['history_backfill']`(기간·단계·cursor·완료 일수·오류)에 둔다.

### 계획 (요구사항 8.3 기준, 구현 단계)

| 그룹 | 테이블 | 단계 |
|---|---|---|
| 시세·수급 | `stock_prices_minute`, `stock_price_snapshots`, `sector_indices`, `program_trading`, `short_selling` | 이후(장중 수집과 함께) |
| 기업 | `industry_classifications`, `listing_history`, `corporate_actions` | v0.2–v0.5 |
| 공시·재무 | `disclosures`, `disclosure_documents`, `disclosure_revisions`, `dividends`, `shareholder_history` | 이후 |
| 거시 | `economic_calendar`, `exchange_rates`, `interest_rates`(카탈로그 뷰로 대체 검토) | v0.2 |

## 3. 설계 결정

1. **ISIN 을 종목 불변키로 사용.** 단축코드는 재사용·변경될 수 있으므로 이력으로 관리한다.
2. **상장폐지 자동 처리 금지.** 공공데이터 목록에서 사라진 종목은 `flags.missing_from_public_data` 로 표시만 하고, 관리자 확인(또는 v0.2의 상장폐지 데이터 연동) 후 `delisted` 로 바꾼다. 생존자 편향 방지를 위해 행은 삭제하지 않는다.
3. **제공처별 시세 병존.** `(stock_id, trade_date, provider_code, adjusted)` PK. 서비스 화면은 우선순위(public_data → kis)로 선택한다.
4. **시점 재현(point-in-time).** 경제지표 값 변경은 revisions 로, 종목 속성 변경은 history 로 남긴다. 재무 데이터(v0.5)는 공시 접수일(`rcept_date`)을 사용 가능 시점으로 저장하고, 탐색·백테스트는 기준일 이전 접수분만 쓴다.
5. **단위.** 가격 원, 거래량 주, 거래대금·시가총액 원, 등락률 %. 제공처 단위가 다르면 정규화 단계에서 변환한다.
