# 시스템 아키텍처

## 1. 전체 구성

```text
                    ┌──────────────── OVHCloud 서버 (Docker Compose) ────────────────┐
 [제공처]            │                                                                 │
 KIS Open API ──┐   │  scheduler ──enqueue──▶ ┌───────────────────────┐                │
 공공데이터포털 ─┤   │                         │ PostgreSQL (로컬 SSD)   │◀── api (FastAPI) ◀── web (Next.js) ◀── Caddy/Nginx(HTTPS)
 OpenDART ──────┼──▶│  worker ◀──claim──────  │  data_collection_jobs  │                │
 한국은행 ECOS ──┘   │    │ Provider 모듈        │  stocks / prices …    │                │
                    │    ▼                    └───────────────────────┘                │
                    │  원본 스풀(/data, gzip) ──nas.sync──▶ ipTIME NAS (WebDAV, WireGuard) │
                    └─────────────────────────────────────────────────────────────────┘
                                   ▲  (v0.2) AI 작업 대기열 조회/결과 반환
                    MacBook · OpenClaw · Grok  ── WireGuard/HTTPS, Worker(Pull) 방식
```

## 2. 프로세스

| 프로세스 | 명령 | 역할 | 장애 시 영향 |
|---|---|---|---|
| `db` | postgres:16 | 운영 DB | 전체 중단(유일한 필수 의존성) |
| `migrate` | `alembic upgrade head && seed` | 기동 시 1회 | — |
| `api` | uvicorn | 관리자 API, (v0.2) 공개 API | 화면만 중단, 수집은 계속 |
| `worker` | `python -m app.cli worker` | 작업 대기열 처리 | 작업이 대기열에 쌓였다가 재기동 시 처리 |
| `scheduler` | `python -m app.cli scheduler` | 일정에 따라 작업 등록 | 자동 수집만 멈춤, 수동 등록 가능 |
| `backup` | postgres:16 + `scripts/backup/pg_backup.sh --daemon` | 매일 DB 덤프·주간 복원 테스트(v1.0) | 백업만 멈춤, 관리자 「저장소」에 36시간 경고 |
| `web` | next start | 관리자/사용자 화면 | 화면만 중단 |

- 각 프로세스는 상태를 PostgreSQL에만 두므로 독립적으로 재시작·복구할 수 있다.
- Worker 를 여러 개 띄워도 `SELECT … FOR UPDATE SKIP LOCKED` 로 같은 작업을 중복 실행하지 않는다.
- Worker 가 비정상 종료해 `running` 으로 남은 작업은 2시간 후 자동으로 `queued` 로 되돌린다.
- **AI 서버(MacBook)가 중단되어도** 수집·화면은 영향이 없다(v0.2부터 AI 작업만 대기).
- **NAS 연결이 끊기면** 원본은 로컬 스풀에 `pending` 상태로 남고, 다음 `nas.sync` 에서 재전송된다. DB 백업 덤프도 로컬 `backups` 볼륨에 남고 `backup.nas_upload` 가 다시 보낸다.
- AI Worker 가 응답하지 않으면 lease 만료 후 재대기, 재시도 한도를 넘으면 실패 처리한다. 스케줄러는 같은 날 늦게 깨어나도 그날 작업을 한 번만 등록한다(`dedupe_key`).
- `/api/health` 는 DB 에 닿지 않으면 503 — 리버스 프록시·외부 모니터링에서 장애 판단에 쓴다. 운영 절차는 [OPERATIONS_MANUAL.md](OPERATIONS_MANUAL.md).

## 3. 데이터 흐름 (v0.1)

1. `scheduler` 가 `system_settings.collection_schedule` 일정(KST)에 맞춰 작업을 등록한다. `dedupe_key = sched:{id}:{날짜}` 로 같은 날 중복 등록을 막는다.
2. `worker` 가 작업을 가져와 Provider 를 생성한다. Provider 는 다음을 공통으로 수행한다.
   - 토큰 버킷 호출 제한 → 일일 한도 확인 → HTTP 호출 → 제공처 결과코드 해석
   - 재시도 가능한 오류(초당 한도 초과, 5xx, 네트워크)는 지수 백오프+지터로 재시도
   - 모든 호출을 `api_usage_logs` 에 기록(비밀값 마스킹)
   - 원본 응답을 `/data/raw/...gz` 로 저장하고 SHA-256 과 함께 `storage_objects` 에 기록
3. 서비스 계층이 원본을 정규화해 `stocks`, `stock_prices_daily`, `companies` 등에 upsert 한다.
4. 품질 작업이 제공처 간 교차 검증(`quality.cross_validate`)과 누락 탐색(`quality.missing_scan`)을 수행한다.
5. `nas.sync` 가 원본을 NAS 로 올리고 크기·해시를 확인한다.

## 3-1. 데이터 흐름 (v0.2 추가)

```text
KIS 지수·휴장일·업종 ──▶ market_index_daily / market_calendar / sector_codes
일별 시세 + 지수 + 거시 ──▶ analysis.market_summary (ms-1) ──▶ market_summaries
market_summaries ──ai_transfer 확인──▶ ai_jobs(queued)
   ◀── MacBook finance-ai-worker (Pull, FINANCE_WORKER_TOKEN) ── OpenClaw → Grok
응답 ──검증(스키마·수치·금지표현)──▶ ai_responses, ai_stories(draft/held)
관리자 발행(public_web 확인) ──▶ 공개 화면 / · /market · /macro · /stories
```

스케줄(KST): 휴장일 07:00, 업종 07:35, 시장 종합 14:30, AI 시장 해설 14:40, 오늘의 이야기 14:45, 지수 15:50.

## 3-2. 데이터 흐름 (v0.3 추가)

```text
KIS 투자자 매매동향(시장·종목) ──▶ market_investor_flows / investor_flows_daily
시세 + 지수 + 수급 + 업종 ──▶ analysis.leaders (ls-N) ──▶ leader_runs / leader_scores / leader_events
신규 주도주·주도권 교체 ──▶ ai_jobs(market-leaders, 날짜당 1회) ──▶ Worker ──▶ 검증 ──▶ 발행
공개 화면 /leaders · /leaders/[code] · /flows, 관리자 /admin/leaders
```

추가 스케줄(KST): 시장별 수급 14:05, 종목별 수급 14:10, 주도주 계산 14:35, AI 주도주 해설 14:50.

## 4. 모듈 경계

| 계층 | 위치 | 규칙 |
|---|---|---|
| Provider | `app/providers/*` | 외부 API 형식을 숨기고 정규화된 dict 를 반환. DB 를 직접 쓰지 않는다(사용량·원본 기록은 주입된 인터페이스로) |
| Storage | `app/storage/*` | 파일 저장·NAS 전송 |
| Service | `app/services/*` | DB 반영, 이력·품질 규칙 |
| Jobs | `app/jobs/*` | 대기열, 실행, 일정. 허용된 `job_type` 만 실행(`REGISTRY`) |
| API | `app/api/*` | 인증·검증 후 서비스/큐 호출 |

새 제공처를 추가하려면 `BaseProvider` 를 상속하고 `PROVIDER_CLASSES` 에 등록한 뒤 `seed` 를 다시 실행한다.

## 5. 확장 계획

- v0.2: `ai_jobs` 테이블과 AI Worker(Pull) — [AI_INTEGRATION.md](AI_INTEGRATION.md)
- 시계열 증가 시 `stock_prices_minute` 등에 TimescaleDB, 장기 분석은 Parquet+DuckDB(NAS) — [NAS_STORAGE_POLICY.md](NAS_STORAGE_POLICY.md)
- 서비스 규모가 커지면 `worker` 를 작업 유형별로 분리(`run_one(job_types=[…])` 이미 지원)
