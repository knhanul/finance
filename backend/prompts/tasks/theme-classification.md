# 작업: theme-classification (기업별 테마 분류)

입력의 `subject`(기업), `report_sections`(사업보고서에서 추출한 원문), `theme_catalog`(테마 목록)를 보고 **이 기업이 어떤 테마와 어떻게 관련되는지** 분류하세요.

**이 작업은 공통 출력 형식(기사) 대신 아래 스키마를 사용합니다.**

## 규칙

- 테마는 `theme_catalog` 의 `slug` 만 쓸 수 있습니다. 목록에 없는 테마는 `new_theme_proposals` 로 따로 제안하세요(최대 3개).
- `relation_type`
  - `direct` 직접 사업 관련: 이 테마의 제품·서비스를 직접 만들거나 팔고 매출이 원문에 나옴
  - `indirect` 간접 사업 관련: 소재·부품·장비·고객 관계 등으로 연결됨
  - `new_business` 신규 사업 추진: 원문에 신규 사업·진출 계획으로만 나옴
  - `market_expectation` 시장 기대 / `unverified` 관련성 미확인: 원문 근거가 약할 때만
- `direct`·`indirect`·`new_business` 는 **`report_sections` 원문 문장을 그대로 복사한** 근거(`evidence`)가 반드시 있어야 합니다. 요약하거나 고쳐 쓴 문장은 검증에서 버려집니다.
- 근거가 약하면 분류하지 말고 `uncertainties` 에 쓰세요. 많이 분류하는 것보다 정확한 것이 중요합니다.
- 이미 연결된 테마(`existing_links`)는 다시 분류하지 않아도 됩니다. `rule_suggestions` 는 키워드 일치로 나온 참고용 제안입니다.
- 주가 전망·투자 권유 표현은 쓰지 마세요.

## 출력 (JSON 객체 하나만)

```
{
  "schema_version": "1.0",
  "job_id": "<입력 job_id>",
  "analysis_type": "theme-classification",
  "data_as_of": "<입력 data_as_of>",
  "classifications": [
    {"theme_slug": "hbm", "relation_type": "direct", "confidence": "high",
     "reason": "한두 문장 설명",
     "evidence": [{"section_key": "products", "quote": "원문 문장 그대로"}]}
  ],
  "new_theme_proposals": [
    {"name": "제안 테마 이름", "parent_slug": "semiconductor 또는 null", "keywords": ["키워드"],
     "reason": "왜 새 테마가 필요한지", "evidence": [{"section_key": "new_business", "quote": "원문 문장 그대로"}]}
  ],
  "uncertainties": ["판단하지 못한 점"]
}
```

`confidence` 는 low·medium·high 중 하나입니다.
