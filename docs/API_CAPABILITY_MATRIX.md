# API 기능·권한 비교표

> **검증 수준 표기**
> - **A — 공식 예제로 확인:** 제공처가 공개한 공식 코드/문서를 이 프로젝트 개발 중 직접 열어 확인함
> - **B — 명세 기반(미검증):** 개발 시점에 알려진 공식 가이드 내용을 바탕으로 구현했으나, 이 개발 환경에서 해당 사이트 접근이 네트워크 정책으로 차단되어 원문과 실호출을 확인하지 못함
> - **실호출:** 실제 인증키로 호출해 응답을 받아 봤는지 여부 (2026-12-11 기준 **전 제공처 미실시**)
>
> 실제 키를 넣은 뒤 관리자 화면의 「연결 테스트」와 `python -m app.cli test-providers` 로 확인하고, 이 표의 '실호출' 칸을 갱신한다.

## 1. 제공처 요약

| 항목 | 한국투자증권 Open API | 공공데이터포털(금융위원회) | OpenDART | 한국은행 ECOS |
|---|---|---|---|---|
| 검증 수준 | **A** (github.com/koreainvestment/open-trading-api) | B | B | B |
| 실호출 | 미실시 | 미실시 | 미실시 | 미실시 |
| 인증 | App Key/Secret → `POST /oauth2/tokenP` Access Token(유효 1일) | `serviceKey` 쿼리 파라미터 | `crtfc_key` 쿼리 파라미터 | URL 경로에 인증키 |
| 토큰 제약 | 발급 1분당 1회(EGW00133), 만료 시 EGW00123 | — | — | — |
| 호출 제한 | 실전 약 20건/초, 모의 약 2건/초 (공식 예제의 0.05초/0.5초 간격). 초과 시 EGW00201 | 개발계정 API별 일 10,000건 수준(신청 시 표시값 확인 필요) | 일 20,000건 수준(초과 시 status 020) | 명시 한도 확인 필요, 과도 호출 시 ERROR-602 |
| 성격 | 실시간·장중, 종목 단위 | **지연(기준일 다음 영업일 갱신)**, 전 종목 일괄 | 공시·재무 | 거시 통계 |
| 페이지네이션 | 기간별시세 1회 최대 100건 → 종료일을 당겨 반복 | `pageNo`/`numOfRows`, `totalCount` | `page_no`/`page_count(≤100)`, `total_page` | 경로의 시작/종료 건수, `list_total_count` |
| 오류 표현 | `rt_cd != "0"`, `msg_cd`, `msg1` (HTTP 500 과 함께 오기도 함) | `resultCode`(JSON) 또는 XML `returnReasonCode` | `status` 3자리 | `{"RESULT": {"CODE": "INFO-200"…}}` |
| 과거 데이터 | 일봉 장기 제공(범위 실측 필요) | 2020년 전후부터 일별(실측 필요) | 공시 1999년~, 재무 2015년~(API 기준, 확인 필요) | 통계별 상이 |
| 코드 위치 | `app/providers/kis.py` | `app/providers/public_data.py` | `app/providers/dart.py` | `app/providers/ecos.py` |

## 2. 데이터 항목별 매트릭스

| 데이터 | 1순위 | 보조/교차검증 | 구현 상태 |
|---|---|---|---|
| 전체 상장종목 목록(ISIN·단축코드·법인등록번호) | 공공데이터 KRX상장종목정보 `getItemInfo` | KIS 종목 마스터 파일 | ✅ |
| 종목 상태(거래정지·관리·증권그룹·상장일) | KIS 마스터 파일(`kospi_code.mst.zip` 등, 인증 불필요) | — | ✅ |
| 종목코드 ↔ 기업 고유번호 | OpenDART `corpCode.xml` | 공공데이터 crno | ✅ |
| 일별 시세(전 종목) | 공공데이터 `getStockPriceInfo` | KIS 기간별시세 | ✅ |
| 일별 시세(수정주가) | KIS `inquire-daily-itemchartprice` (`FID_ORG_ADJ_PRC=0`) | — | ✅ 종목별 |
| 현재가 | KIS `inquire-price` FHKST01010100 | — | ✅ |
| 지수 일별 | KIS `inquire-daily-indexchartprice` FHKUP03500100 | 공공데이터 지수시세정보(미구현) | ✅ 저장 v0.2 (Mock 테스트, 실호출 미확인) |
| 휴장일 | KIS `chk-holiday` CTCA0903R (실전 전용, 1일 1회 수준 권장) | 공공데이터 시세 존재일 | ✅ 저장 v0.2 (Mock 테스트) |
| 업종 마스터 | KIS `idxcode.mst.zip` (인증 불필요) | — | ✅ v0.2 (Mock 테스트) |
| 투자자별 매매동향 | KIS `inquire-investor-daily-by-market` FHPTJ04040000, `investor-trade-by-stock-daily` FHPTJ04160001 | — | ✅ 저장 v0.3 (Mock 테스트, 실호출 미확인) |
| 프로그램 매매 | KIS `program-trade-by-stock-daily` FHPPG04650201 | — | 이후 |
| 공매도 | KIS `daily-short-sale` FHPST04830000 | 공공데이터 주식대차정보 | 이후 |
| 순위(등락률·거래량·시총) | KIS `ranking/fluctuation` FHPST01700000, `volume-rank` FHPST01710000, `ranking/market-cap` FHPST01740000 | 자체 계산 | 자체 계산으로 대체(v0.3) |
| 멀티종목 시세 | KIS `intstock-multprice` FHKST11300006 | — | 이후(장중 주도주 분석과 함께) |
| 기업개황 | OpenDART `company.json` | 공공데이터 기업기본정보 | ✅ 저장 v0.4①(companies, Mock 테스트) |
| 사업보고서 원본 | OpenDART `list.json`(A001, 최종본) + `document.xml` | — | ✅ 수집·항목 추출 v0.4①(Mock 테스트, 실제 원본 구조 미확인) |
| 공시 목록 | OpenDART `list.json` | KIS 시황/공시 제목 FHKST01011800 | Provider ✅ / 저장 v0.4 |
| 재무제표 | OpenDART `fnlttMultiAcnt`(주요계정, 100사 묶음 — 구현) · `fnlttSinglAcntAll`(전체 — 메서드 구현, 현금흐름 보조), XBRL 미사용 | 공공데이터 기업 재무정보 | v0.5 구현(실호출 미확인) |
| 금리·환율·물가·통화·심리 | ECOS `StatisticSearch` | — | Provider ✅, 카탈로그 12개(코드 검증 전) |

## 3. 이용 권한 (확인 필요 — 기본 차단)

이 표는 **사용자가 각 약관을 직접 확인한 뒤** 관리자 화면 「데이터 이용 권한」에서 기록한다. 시스템은 `unverified`/`denied` 인 데이터셋의 외부 공개·외부 AI 전달을 기본 차단하도록 설계되어 있다(v0.2 AI 연동 시 적용).

| 권한 | KIS | 공공데이터 | OpenDART | ECOS | 확인할 곳 |
|---|---|---|---|---|---|
| 개인적 이용 | 미확인 | 미확인 | 미확인 | 미확인 | 각 서비스 이용약관 |
| 장기 저장 | 미확인 | 미확인 | 미확인 | 미확인 | |
| 가공 | 미확인 | 미확인 | 미확인 | 미확인 | |
| 외부 AI 전달 | 미확인 | 미확인 | 미확인 | 미확인 | KIS 약관의 제3자 제공·재배포 조항 특히 주의 |
| 제3자 제공 | 미확인 | 미확인 | 미확인 | 미확인 | |
| 공개 웹사이트 | 미확인 | 미확인 | 미확인 | 미확인 | 공공데이터는 API별 '이용허락범위'(공공누리 유형) 확인 |
| 상업적 이용 | 미확인 | 미확인 | 미확인 | 미확인 | |
| 재배포 | 미확인 | 미확인 | 미확인 | 미확인 | KRX 시세 재배포는 별도 계약 대상일 수 있음 |

## 4. 실측해야 할 항목 (실호출 후 이 문서 갱신)

- [ ] 공공데이터 시세 API 갱신 시각(현재 스케줄은 13:30/13:45로 가정)과 `endBasDt` 포함/미포함 여부
- [ ] 공공데이터 `srtnCd` 형식(‘A’ 접두 유무), ETN·ELW 포함 범위
- [ ] 공공데이터 개발계정/운영계정 트래픽 한도
- [ ] KIS 기간별시세 과거 제공 범위, `mod_yn`·`flng_cls_code` 의미
- [ ] KIS 지수 `acml_tr_pbmn`(거래대금) 단위 — 확인 전까지 `trading_value_raw` 로만 저장
- [ ] OpenDART `document.xml` 실제 ZIP 구성·인코딩·제목 표기(SECTION/TITLE) — 파서 `br-1` 검증, 연도별 형식 차이
- [ ] KIS 투자자 매매동향 순매수 대금(`*_ntby_tr_pbmn`) 단위 — 자동 판정 후 관리자 확정, 시장별 응답이 여러 일자를 주는지
- [ ] KIS 종목별 투자자 매매동향 1회 응답 일수·연속조회 동작, 모의투자 지원 여부
- [ ] KIS 업종 마스터 코드와 종목 마스터 업종 분류 코드의 대응 관계
- [ ] KIS 마스터 파일의 `상장주수` 단위(코스닥 헤더는 '천주'로 표기)
- [ ] DART `corpCode.xml` 크기·갱신 주기, 일일 한도의 정확한 값
- [ ] ECOS 카탈로그 12개 지표 코드(`ecos.verify_catalog` 작업으로 자동 확인)
