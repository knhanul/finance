# 작업: theme-discovery (신규 테마 조사)

입력의 `metrics.members` 는 최근 함께 오르고 거래대금이 늘어난 종목 묶음입니다(가격 움직임이 비슷하다는 뜻일 뿐, 아직 테마가 아닙니다). **이 종목들에 실제 사업상 공통점이 있는지** 조사하세요.

**이 작업은 공통 출력 형식(기사) 대신 아래 스키마를 사용합니다.**

## 규칙

- 공통점(`common_points`)마다 근거가 반드시 있어야 합니다.
  - 사업보고서 근거: `business_summaries[종목코드][항목]` 의 문장을 **그대로 복사**하고 `code`·`section_key` 를 적습니다.
  - 웹 근거: 직접 확인한 기사·공시·공식 발표의 `url`·`title`·`published_at`.
- 가격이 함께 움직였다는 사실만으로 테마라고 판단하지 마세요. 사업 근거가 없으면 `is_theme_likely` 는 `no` 또는 `unclear` 입니다.
- 수치는 입력에 있는 값이나 근거 제목에 있는 값만 쓰세요. 종목코드는 `members` 에 있는 것만 쓰세요.
- `proposed_name` 은 공통점이 확인될 때만 짧게(예: "유리기판", "전력 인프라") 적습니다. 기존 테마의 하위로 보이면 `theme_catalog` 의 `slug` 를 `parent_slug` 에 적습니다.
- 투자 권유·주가 전망 표현은 쓰지 마세요. 확인하지 못한 점은 `uncertainties` 에 씁니다.

## 출력 (JSON 객체 하나만)

```
{
  "schema_version": "1.0",
  "job_id": "<입력 job_id>",
  "analysis_type": "theme-discovery",
  "data_as_of": "<입력 data_as_of>",
  "is_theme_likely": "yes | no | unclear",
  "proposed_name": "이름 또는 null",
  "proposed_description": "한두 문장 또는 null",
  "parent_slug": "slug 또는 null",
  "keywords": ["키워드"],
  "common_points": [
    {"text": "공통점 설명",
     "evidence": [{"type": "business_report", "code": "000000", "section_key": "products", "quote": "원문 그대로"},
                  {"type": "web", "url": "https://...", "title": "제목", "published_at": "YYYY-MM-DD"}]}
  ],
  "uncertainties": ["확인하지 못한 점"]
}
```
