# AI 연동 설계 (OpenClaw · Grok) — v0.2 구현 예정

> 현재 MacBook(Ubuntu)의 OpenClaw·텔레그램 설정은 **변경하지 않는다.** 아래는 설계이며, 실제 OpenClaw 버전과 공식 지원 연동 방식을 확인한 뒤 확정한다. (이 개발 세션에서는 MacBook 접근 권한이 없어 확인하지 못함)

## 1. 방식 선택: Worker(Pull) 방식 우선

| 방식 | 장점 | 단점 | 판단 |
|---|---|---|---|
| **MacBook Worker 가 서버 큐를 조회(Pull)** | Gateway 를 외부에 노출하지 않음. MacBook 이 꺼져도 서버 영향 없음. NAT 뒤에서도 동작 | 폴링 지연(수 초~수십 초) | **채택(1안)** |
| 서버 → OpenClaw HTTP API/Webhook(Push) | 지연 짧음 | Gateway 를 서버에서 접근 가능해야 함(WireGuard 필수), MacBook 다운 시 재시도 필요 | 2안 |
| 서버에서 OpenClaw CLI 원격 실행 | — | SSH 권한 필요, 결합도 높음 | 제외 |

## 2. 흐름

```text
[분석 엔진/스케줄러] ──create──▶ ai_jobs(queued)
                                    │
MacBook: finance-ai-worker ──(WireGuard 또는 HTTPS + FINANCE_WORKER_TOKEN)──▶
   GET  /api/ai-worker/jobs/next?types=…        ← 요청 JSON(스키마 v1) 수신, 서버가 lease 부여
   (로컬) OpenClaw 금융 전용 세션/스킬 호출 → Grok
   POST /api/ai-worker/jobs/{id}/result          → 응답 JSON 제출
   POST /api/ai-worker/jobs/{id}/heartbeat       → 장시간 작업 lease 연장
                                    │
[서버] 스키마 검증 → 수치 대조 → 권유 문구 검사 → ai_responses 저장 → 검증 통과 시 ai_stories(draft/published)
```

- MacBook Worker 는 **별도 프로세스(systemd 사용자 서비스)** 로 두어 기존 텔레그램 봇과 분리한다. OpenClaw 에는 금융 전용 에이전트/세션 이름(`finance`)과 스킬만 추가한다.
- 서버 엔드포인트는 관리자 토큰과 별개인 `FINANCE_WORKER_TOKEN` 으로 인증한다.

## 3. 작업 큐 테이블 (v0.2 마이그레이션 예정)

```text
ai_jobs(id, job_type, dedupe_key, priority, status[queued|leased|succeeded|failed|held|cancelled],
        request_json, schema_version, prompt_version_id, data_as_of, attempts, max_attempts,
        lease_owner, lease_expires_at, created_by, created_at, finished_at, error)
ai_job_logs(id, job_id, event, detail, at)
ai_prompt_versions(id, job_type, version, common_skill_md, task_prompt_md, created_at, active)
ai_responses(id, job_id, raw_text, parsed_json, validation[jsonb], model, provider, tokens, latency_ms, received_at)
ai_stories(id, response_id, story_type, title, subtitle, summary, story, data_as_of, status[draft|published|held], …)
ai_story_sources(id, story_id, claim_index, source_type, source_ref, url, title, published_at, verified)
story_revisions / story_publication_history
```

- `dedupe_key` 예: `market-summary:2025-01-02:close` → 같은 사건의 반복 생성 방지(데이터 큐와 같은 부분 유니크 인덱스)
- 사용량 관리: `system_settings.ai_limits = {daily: N, hourly: M, paused: bool}`. 한도 도달 또는 구독 한도 오류 시 `paused=true` 로 전환하고 관리자에게 표시. **승인되지 않은 유료 API 로 자동 전환하지 않는다.**

## 4. 요청/응답 스키마

- 요청: 요구사항 7.3 항목 + `license_scope`(전달 허용 데이터셋 목록). `data_licenses.ai_transfer` 가 `allowed`/`conditional` 이 아닌 데이터셋의 값은 **요청에 넣지 않는다.**
- 응답: 요구사항 7.4 구조 + 주장별 근거 연결(`confirmed_facts[i].source_ids`)
- 상세 프롬프트·스키마 버전은 [AI_PROMPT_SPEC.md](AI_PROMPT_SPEC.md)

## 5. 결과 검증(발행 전)

1. JSON 스키마 검증(Pydantic)
2. 응답 내 수치 ↔ 요청에 넣은 계산값 대조(허용 오차, 단위)
3. 종목코드 존재 여부, `data_as_of` 일치
4. 출처 URL/공시번호 존재 여부(공시는 `rcept_no` 로 DB 대조)
5. 사실/해석 구분 필드 사용 여부
6. 금지 표현 검사(매수·매도 권유, 수익 보장)
7. 외부 문서 내용은 요청 JSON 에서 "데이터" 필드로만 전달(프롬프트 인젝션 방어), 응답에 지시문 흔적이 있으면 보류

검증 실패 → `held` 로 보류하고 관리자 화면에 표시.

## 6. 확인 필요 사항

- 설치된 OpenClaw 버전과 공식 HTTP API/CLI 지원 범위
- Grok 구독의 자동화(비대화형) 이용 허용 범위와 사용량 한도
- MacBook ↔ 서버 WireGuard 구성 여부(기존 NAS용 WireGuard 재사용 가능성)
