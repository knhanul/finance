# AI 연동 (OpenClaw · Grok) — v0.2 서버·Worker 구현됨

> 현재 MacBook(Ubuntu)의 OpenClaw·텔레그램 설정은 **변경하지 않는다.** 서버 큐·검증·발행과 MacBook 용 Worker 스크립트(`ai-worker/`)는 구현·테스트됐다. Worker 가 실제로 호출할 OpenClaw 명령(`AI_COMMAND`)은 설치된 OpenClaw 버전에서 사용자가 확인해 설정한다. (이 개발 세션에서는 MacBook 접근 권한이 없어 실제 OpenClaw 호출은 확인하지 못함)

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
   GET  /api/ai-worker/ping                      ← 토큰 확인(--check)
   POST /api/ai-worker/jobs/next                 ← 요청 JSON(스키마 1.0)+프롬프트 수신, 서버가 lease 부여(204 = 작업 없음/일시정지/한도)
   (로컬) AI_COMMAND 에 프롬프트를 stdin 으로 전달 → stdout 응답 (OpenClaw 금융 세션 → Grok)
   POST /api/ai-worker/jobs/{id}/heartbeat       → lease 연장(Worker 가 자동)
   POST /api/ai-worker/jobs/{id}/result          → 응답 원문 제출(model, ai_provider, latency_ms)
   POST /api/ai-worker/jobs/{id}/fail            → 실패/구독 한도(quota=true → 전체 일시정지)
                                    │
[서버] 스키마 검증 → 수치 대조 → 권유 문구 검사 → ai_responses 저장 → 검증 통과 시 ai_stories(draft/published)
```

- MacBook Worker 는 **별도 프로세스(systemd 사용자 서비스)** 로 두어 기존 텔레그램 봇과 분리한다. OpenClaw 에는 금융 전용 에이전트/세션 이름(`finance`)과 스킬만 추가한다.
- 서버 엔드포인트는 관리자 세션과 별개인 `FINANCE_WORKER_TOKEN`(Bearer, 상수 시간 비교)과 `X-Worker-Id` 헤더로 인증한다. 토큰이 비어 있으면 503.
- Worker 설치: [ai-worker/README.md](../ai-worker/README.md)

## 3. 작업 큐 테이블 (v0.2 구현, 마이그레이션 0003)

```text
ai_jobs(id, job_type, dedupe_key, priority, status[queued|leased|completed|failed|cancelled],
        request_json, schema_version, prompt_version_ids, data_as_of, license_scope, attempts, max_attempts,
        lease_owner, lease_expires_at, run_after, created_by, created_at, started_at, finished_at, error)
ai_job_logs(id, job_id, event, detail, at)
ai_prompt_versions(id, job_type['common'|작업유형], version, content, active, note, created_by, created_at)
ai_responses(id, job_id, raw_text, parsed_json, validation, model, ai_provider, worker, latency_ms, received_at)
ai_stories(id, job_id, response_id, story_type, title, subtitle, summary, body, data_as_of, confidence,
           status[draft|held|published|unpublished|rejected], validation_passed, license_scope, published_at, …)
ai_story_sources(id, story_id, source_key, source_type, ref, url, title, published_at, verified)
ai_story_events(id, story_id, action, actor, detail, at)   # 수정 전 값·발행·상태 변경 이력 (story_revisions/publication_history 대체)
```

- `dedupe_key` 예: `market-summary:2025-01-02:close` → 같은 사건의 반복 생성 방지(데이터 큐와 같은 부분 유니크 인덱스)
- 사용량 관리: `system_settings.ai_settings` (기본 daily 20, hourly 6, lease 900초, `auto_publish=false`, `allowed_ai_providers=["openclaw"]`, paused). 관리자 화면 AI 작업에서 변경. 한도 도달 또는 구독 한도 오류 시 `paused=true` 로 전환하고 관리자에게 표시. **승인되지 않은 유료 API 로 자동 전환하지 않는다.**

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

검증 결과 처리:
- JSON 파싱/스키마 오류 → 재시도(최대 3회) 후 실패
- 내용 오류(수치 불일치, 금지 표현 등) → 이야기를 `held` 로 저장, 관리자 화면에 사유 표시
- 통과 → `draft`. 발행은 관리자가 수동으로(`auto_publish` 기본 off). `held` 발행은 사유(`override_reason`) 필수
- 사용 데이터셋 중 `public_web` 이 허용되지 않은 것이 있으면 **어떤 경우에도 발행 불가**
- 허용되지 않은 `ai_provider` 의 응답은 422 로 거부(승인되지 않은 유료 API 자동 전환 방지)

## 5-1. 작업 유형 (v0.2)

| 유형 | 필수 데이터셋 | 스케줄 |
|---|---|---|
| `market-summary` | 일별 시세, 지수 | 14:40 (`ai_market_summary`) |
| `daily-story` | 일별 시세, 지수 (+거시 허용 시 포함) | 14:45 (`ai_daily_story`) |
| `macro-analysis` | 거시 지표 | 관리자 수동 |
| `market-leaders` | 주도주 계산에 쓴 모든 데이터셋(시세·지수·수급) | 14:50 + 신규 주도주·주도권 교체 사건 시(v0.3) |
| `theme-classification` | `dart/document` (구조화 응답 → 연결 **제안**만 저장, 기사 아님) | 매일 03:20 `themes.ai_classify`, 하루 20건, 기업(접수번호)당 1회(v0.4) |
| `theme-discovery` | 일별 시세 (+`dart/document` 허용 시 사업 내용 요약) | 테마 후보 탐지 시(평일 14:45) + 관리자 재조사(v0.4) |
| `theme-analysis` | 테마 온도 계산에 쓴 모든 데이터셋 (+`dart/document` 허용 시 근거 발췌) | 평일 14:55 (`ai_theme_analysis`, v0.4) |
| `hidden-growth` | 숨은 상승주 탐색에 쓴 모든 데이터셋(시세·지수·수급·재무) | 탐색에서 신규 발견 시 자동(`ai_on_new`) + `ai.enqueue` 수동(v0.5) |
| `weekly-story` | 일별 시세 필수, 주간 리포트의 각 섹션은 계산 데이터셋의 `ai_transfer` 가 허용된 것만 | 토 08:20 (`ai_weekly_story`, v0.7). 최신 주간 리포트(저장된 계산 결과)만 전달 |
| `historical-analysis` | 일별 시세(시장 스냅샷) | `ai.enqueue` 수동(v0.6). 과거 유사 시장 검색 결과(날짜·특징 차이·이후 수익률 요약)만 전달하며 예측 금지 |

필수 데이터셋의 `ai_transfer` 가 허용되지 않으면 작업 생성이 거부된다(409). 선택 데이터셋은 요청에서 빠지고 `excluded_datasets` 에 기록된다.

## 6. 확인 필요 사항

- 설치된 OpenClaw 버전과 공식 HTTP API/CLI 지원 범위
- Grok 구독의 자동화(비대화형) 이용 허용 범위와 사용량 한도
- MacBook ↔ 서버 WireGuard 구성 여부(기존 NAS용 WireGuard 재사용 가능성)
- OpenClaw 에서 프롬프트를 stdin 으로 받아 응답만 stdout 으로 내는 비대화형 명령 형태(`AI_COMMAND` 래퍼)
- 구독 한도 초과 시 OpenClaw 출력 문구(Worker 의 quota 감지 정규식 조정 필요 여부)
