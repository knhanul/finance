# 데이터 이용 권한 정책

## 1. 기본 원칙

- 권한이 **확인되지 않은 데이터는 외부 공개하거나 외부 AI 서비스에 전달하지 않는다.**
- 권한 정보는 `data_licenses` 테이블에 데이터셋 단위로 관리하고, 관리자 화면 「데이터 이용 권한」에서 수정한다(수정자·시각 기록).
- 값: `allowed`(허용) · `conditional`(조건부 — notes 에 조건 기록) · `denied`(불가) · `unverified`(미확인, 기본값)

## 2. 권한 항목

| 항목 | 컬럼 | 적용 지점 |
|---|---|---|
| 개인적 이용 | `personal_use` | 수집 자체 |
| 장기 저장 | `long_term_storage` | NAS 장기 보관, 원본 보존 |
| 데이터 가공 | `processing` | 분석 엔진 입력 |
| 외부 AI 서비스 전달 | `ai_transfer` | **구현(v0.2)** AI 요청 생성기 — `allowed`/`conditional` 만 포함. 필수 데이터셋이 미허용이면 작업 생성 거부 |
| 제3자 제공 | `third_party` | 내보내기(exports) |
| 공개 웹사이트 제공 | `public_web` | **구현(v0.2)** 공개 API(`/api/public/*`)·화면과 이야기 발행 — 미허용 데이터는 관리자 인증 화면에서만. 조회할 때마다 다시 확인(권한을 되돌리면 즉시 비공개) |
| 상업적 이용 | `commercial` | 유료화 시 |
| 재배포 | `redistribution` | 원본·가공 데이터 배포 |

## 3. 등록된 데이터셋 (seed)

`kis/domestic_quotes`, `kis/master_file`, `public_data/stock_price_info`, `public_data/krx_listed_info`, `dart/corp_code`, `dart/company`, `dart/disclosure_list`, `ecos/statistics`, `kis/investor_flows`(v0.3), `dart/document`(v0.4, 사업보고서 원본·추출 내용), `dart/financial_statements`(v0.5, 정기보고서 재무정보) — 전부 `unverified` 로 시작한다.

`naver/theme_list`(네이버 증권 테마 목록·테마별 종목, 공식 제휴 API 아닌 공개 JSON·웹 페이지)도 같은 방식으로 `unverified` 로 시작하고, 용도(개인·지인용 비공개 서비스 내부 이용, 웹 공개·상업 이용·재배포 대상 아님)를 메모에 남긴다. 관리자가 확인한 범위만 「데이터 권한」에서 바꾼다(예: 개인 이용·가공·장기 저장 허용, 공개 웹·상업·재배포 거부). 테마 화면에는 테마 이름·구성 종목만 쓰고, 네이버 편입 사유 문구는 `public_web` 이 허용될 때만 보인다.

### v0.2 기능별 사용 데이터셋

| 기능 | 데이터셋 |
|---|---|
| 일별 시세 기반 시장 종합(등락·거래대금·상위 종목) | `public_data/stock_price_info` |
| 지수·휴장일·업종 | `kis/domestic_quotes` |
| 투자자 매매동향(시장·종목) | `kis/investor_flows` (v0.3 추가) |
| 사업보고서 추출 항목 | `dart/document` (v0.4 추가). `ai_transfer` 가 허용돼야 AI 테마 분류 작업이 생성되고(테마 후보 조사·테마 해설에는 선택적으로 포함), `public_web` 이 허용돼야 공개 테마 화면에 사업보고서 발췌·연결 이유를 표시한다 |
| 테마 온도 | 계산에 쓴 데이터셋(시세, 필요 시 지수·수급)을 행마다 기록. 공개·AI 전달 시 그 데이터셋 모두의 권한을 확인한다. 테마 구성(이름·종목)은 관리자가 정리한 정보라 권한이 없어도 공개하되 시세 파생값은 숨긴다 |
| 주도주 점수·순위 | 계산에 쓴 모든 데이터셋(시세·지수·수급). 공개·AI 전달 모두 **전부 허용**이어야 함(파생값이므로) |
| 재무(기업 상세·실적 지표) | `dart/financial_statements` (v0.5). PER·PBR 은 시가총액을 쓰므로 시세 공개 권한도 필요(없으면 그 두 값만 숨김) |
| 숨은 상승주 탐색·백테스트 | 탐색에 쓴 모든 데이터셋(시세·지수·수급·재무). 공개·AI 전달 모두 **전부 허용**이어야 함 |
| 기업 상세 | 섹션별: 기업개황 `dart/company`, 주가 `public_data/stock_price_info`, 재무 `dart/financial_statements`, 사업보고서 발췌 `dart/document`, 탐색·주도주는 계산 데이터셋 |
| 거시 지표 | `ecos/statistics` |
| 시장 스냅샷·유사 시장·장기 분석(v0.6) | `public_data/stock_price_info` (스냅샷은 시세 파생값). 지표 상관은 `ecos/statistics` 도 필요 |
| 금융 타임머신(v0.6) | 섹션별: 시장 `public_data/stock_price_info`(+지수 `kis/domestic_quotes`), 주도주·테마·숨은 상승주는 당시 계산 데이터셋, 경제 지표 `ecos/statistics`, 공시 `dart/document` |
| 기업 관계·지식 그래프(v0.6) | 관계·테마 구성·업종은 관리자 확정 구조 정보라 권한 없이 공개. 사업보고서 근거 문장은 `dart/document` 의 `public_web` 이 있어야 표시(없으면 접수번호·보고서 링크만) |
| 개인 대시보드·알림(v0.7) | 섹션·알림마다 근거 데이터셋의 `public_web`. 알림은 생성 시와 조회 시 두 번 확인(권한이 바뀌면 본문을 숨김). 사업보고서 공시 알림은 `dart/disclosure_list` |
| 일간·주간 리포트(v0.7) | 섹션별 계산 데이터셋의 `public_web`(공개 화면), `ai_transfer`(`weekly-story`) |
| 텔레그램 브리핑(v0.7) | 섹션·알림마다 `public_web` **과** `third_party`(제3자 서비스 전송) 모두 허용. 하나라도 없으면 그 섹션은 빼고 “권한 확인 전” 한 줄만 보낸다 |

공개 홈·시장·거시 화면과 AI 작업은 위 데이터셋의 `public_web`/`ai_transfer` 를 각각 `allowed`(또는 `conditional`)로 바꾸기 전까지 “권한 확인 전” 안내만 표시한다.

## 3-1. 공개 권한 검토 화면 (v1.0)

관리자 「공개 권한 검토」(`GET /api/admin/license-review`)는 공개 화면·AI·텔레그램 기능 26개마다 필요한 데이터셋과 권한 범위를 현재 설정과 대조해 `open`(모두 허용)·`partial`(일부 섹션만)·`blocked` 로 보여 준다. 데이터셋 기록 문제도 함께 표시한다.

- `allowed` 인데 확인일·확인자가 없음, 약관 URL 이 없음
- `conditional` 인데 조건(메모)이 없음
- `third_party` 는 허용인데 `public_web` 은 아님, `public_web` 은 허용인데 `redistribution` 은 확인 안 됨

공개 경로 목록은 테스트로 이 화면의 목록과 일치하도록 고정했다(새 공개 화면을 추가하면 검토 목록에도 넣어야 테스트가 통과한다).

## 4. 확인 시 참고 (사용자 직접 확인 필요)

- 한국투자증권: Open API 서비스 이용약관(시세 정보의 제3자 제공·재배포 제한 조항). 시세는 거래소(KRX) 정보이용 규정의 적용을 받을 수 있다.
- 공공데이터포털: API별 상세 페이지의 '이용허락범위'(공공누리 유형 표시)
- OpenDART: 이용약관 및 공시정보 이용 안내
- ECOS: 이용약관(출처 표시 의무 등)
- 뉴스·웹 검색 결과(v0.4~): 원문 저장·재배포 권한을 별도 데이터셋으로 등록

> 이 문서는 법률 자문이 아니다. 공개 서비스 전환 전 금융정보 제공 관련 법률과 데이터 제공 계약을 검토한다(v1.0 체크리스트).
