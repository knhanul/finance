# 테마 분류 (v0.4 구현)

> 구현된 규칙·수치는 [ANALYSIS_ALGORITHMS.md](ANALYSIS_ALGORITHMS.md)의 v0.4 절, 테이블은 [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md)가 기준이다. 아래는 설계 개요다. 정보 기반 탐지(공시·웹 조사)는 아직 구현되지 않았다.

## 데이터 모델 요약

- `themes`: 계층(대/중/세부), 상태(신규 등장 … 소멸·재부상), 생성 경로(manual/dart/ai/market)
- `theme_relationships`: 상위·유사·연관 관계
- `theme_stocks`: 종목-테마 다대다. `relevance_score`, `relation_type`(direct/indirect/new_business/market_expectation/unverified), `evidence_summary`, `first_linked_at`, `last_verified_at`, `valid_until`
- `theme_evidence`: 근거 자료(공시 rcept_no, 사업보고서 섹션, 뉴스 URL+게시일, AI 조사 결과 id)
- `theme_membership_history`: 구성 변경 이력 — **과거 시점에는 당시 구성만 사용**
- `theme_candidates`: 신규 테마 후보(관리자 승인 전), `theme_lifecycle_history`

## 구축 단계

1. **초기 분류:** OpenDART 기업개황·사업보고서 "사업의 내용"(주요 제품·매출 구성) 추출 → 규칙 기반 키워드 매칭 → AI(`theme-classification`) 보완. AI 호출은 작업 큐로 일일 한도 내에서 순차 처리.
2. **정보 기반 탐지:** 신규 공시·사업 목적 변경·주요 계약, Grok 웹 조사에서 기존 사전에 없는 키워드 등장
3. **시장 데이터 기반 탐지:** 기존 테마로 설명되지 않는 동반 상승·거래대금 동반 증가 군집 → 공통점 AI 조사 작업 생성
4. **확정:** 가격 상관만으로 확정하지 않는다. 사업 내용·공시·뉴스 근거가 연결된 후보만 관리자 승인으로 `themes` 에 편입.

## 테마 온도 (0~100)

요구사항 표의 가중치(시장 대비 수익률 25, 거래대금 증가율 25, 상승 종목 비율 15, 뉴스 언급 증가율 15, 수급 10, 웹·SNS 10). 결측 항목은 제외 후 재정규화하고 확보율을 표시. **테마 온도 ≠ 위험도** — 화면에서 별도 지표로 표시.
