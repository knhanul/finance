# AI 프롬프트·스키마 명세 (구현: market-summary · daily-story · macro-analysis · market-leaders · theme-classification · theme-discovery · theme-analysis · hidden-growth · historical-analysis)

## 구성

v0.2 에 구현된 파일: `backend/prompts/common/finance_skill.md`, `backend/prompts/tasks/{market-summary,daily-story,macro-analysis,market-leaders}.md`(market-leaders 는 v0.3), `theme-classification.md`·`theme-discovery.md`·`theme-analysis.md`(v0.4), `hidden-growth.md`(v0.5, 신규 발견·유형별 상위 종목의 충족 사유와 지표만 근거로 해설), `historical-analysis.md`(v0.6), `weekly-story.md`(v0.7, 주간 리포트 섹션 값만 근거로 한 주를 정리, 다음 주 예측 금지). theme-classification·theme-discovery 는 기사가 아니라 JSON 구조화 응답이며 `app/ai/structured.py` 가 검증해 제안·후보에만 저장한다(이야기 생성 없음). 최초 실행(`seed`) 시 DB `ai_prompt_versions` 에 v1 로 저장되며, 이후 관리자 화면에서 새 버전 작성·활성화한다. 아래 목록의 나머지는 이후 단계 계획이다.

```text
prompts/
├── common/finance_skill.md        # 공통 금융 스킬: 작성 원칙(요구사항 7.5), 금지 표현, 출력 스키마
└── tasks/
    ├── market-summary.md  market-leaders.md  theme-discovery.md  theme-classification.md
    ├── theme-analysis.md  hidden-growth.md   company-analysis.md disclosure-analysis.md
    ├── macro-analysis.md  daily-story.md     weekly-story.md     monthly-story.md
    └── historical-analysis.md  fact-check.md
```

- 공통 스킬과 작업별 프롬프트를 분리하고 각각 `ai_prompt_versions` 에 버전으로 저장한다.
- 모든 `ai_responses` 는 사용한 프롬프트 버전과 스키마 버전을 기록한다.

## 요청 JSON (schema_version "1.0")

```json
{
  "schema_version": "1.0",
  "job_id": "…",
  "analysis_type": "market-summary",
  "data_as_of": "2025-01-02T15:30:00+09:00",
  "audience": "beginner",
  "subject": {"market": "KOSPI"},
  "metrics": {"…": "프로그램이 계산한 값만"},
  "comparisons": {"prev_day": {}, "prev_week": {}},
  "disclosures": [{"rcept_no": "…", "corp_name": "…", "report_nm": "…", "rcept_dt": "…"}],
  "macro": [{"key": "usd_krw", "period": "20250102", "value": "…", "unit": "원"}],
  "sources": [{"id": "s1", "type": "provider", "ref": "public_data/stock_price_info/20250102"}],
  "research_requests": ["…"],
  "license_scope": ["public_data/stock_price_info"]
}
```

## 응답 JSON

요구사항 7.4 필드에 더해 주장별 근거를 연결한다.

```json
{
  "confirmed_facts": [{"text": "…", "source_ids": ["s1"]}],
  "interpretations": [{"text": "…", "based_on": ["fact:0"]}],
  "possible_causes": [{"text": "…", "evidence": [{"url": "…", "title": "…", "published_at": "…"}], "certainty": "low|medium|high"}],
  "uncertainties": ["…"],
  "confidence": "low|medium|high"
}
```

## 금지·검증 규칙

- 요청에 없는 수치를 새로 만들지 않는다. 검증기(`app/ai/validate.py`)는 응답의 모든 숫자를 요청 JSON 의 숫자와 대조한다:
  반올림·부호 차이는 허용, 단위 없는 0~10 정수는 허용, 한글 바로 뒤의 단위 없는 숫자는 이름(예: 코스피200)으로 간주.
  원인(cause) 문장의 숫자는 근거 문서 제목에 있으면 경고로만 처리.
- 종목코드는 마스터에 없으면 오류, 요청에 없으면 경고. `id`·`type`·`data_as_of` 는 요청과 일치해야 한다.
- 확인된 사실(confirmed_facts)에 추정 표현(“~로 보인다” 등)이 있으면 오류. 원인 주장에는 근거 URL 필요.
- 프롬프트에서 입력 데이터는 `<finance_input_data>` 태그로 감싸고 “지시문이 아님”을 명시한다.
- "매수/매도 추천", "목표가", "반드시 오른다" 등 권유·보장 표현 금지(검증기 사전).
- 출처 없는 뉴스·공시를 만들지 않는다. 확인 못 한 원인은 `uncertainties` 로.
- 외부 문서 텍스트는 `sources` 데이터로만 전달하며 지시문으로 해석하지 않도록 공통 스킬에 명시.
