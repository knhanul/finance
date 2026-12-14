# 이야기가 있는 금융 (NUNI FINANCE)

> 숫자 너머의 이야기를 읽다.

국내 금융 데이터를 직접 수집·검증·분석하고, 그 의미를 사람의 언어로 해설하는 금융 지식 플랫폼.
현재 **v0.3 주도주 분석** 단계이다(v0.1 데이터 기반, v0.2 시장 분석·AI 해설 위에 투자자 수급·주도주 점수·순위 변화 추가). 문서 목록은 [docs/](docs/), 요약은 [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md).

## 구성

| 디렉터리 | 내용 |
|---|---|
| `backend/` | FastAPI · SQLAlchemy · Alembic. Provider(KIS·공공데이터·DART·ECOS), 작업 큐, Worker, 스케줄러, 관리자 API |
| `frontend/` | Next.js 16 공개 화면(홈·시장·거시·이야기)과 관리자 화면 |
| `backend/prompts/` | AI 공통 금융 스킬·작업별 프롬프트(최초 실행 시 DB 에 v1 로 저장) |
| `ai-worker/` | MacBook 에서 실행하는 AI Worker(서버 큐 → OpenClaw → 결과 제출) |
| `docs/` | 설계·정책·체크리스트 |

## 서버 배포 (Docker Compose)

```bash
cp .env.example .env
```

`.env` 에 DB 비밀번호와 각 인증키, 누니 ID 클라이언트(`NUNI_ID_*`)와 관리자 목록(`ADMIN_NUNI_SUBS`/`ADMIN_EMAILS`)을 입력하고 SECRET_KEY 를 만든다. 로그인은 누니 ID(카카오)만 있고 아이디/비밀번호 로그인은 없다.

```bash
docker compose run --rm --no-deps api python -m app.cli gen-secret
```

출력값을 `.env` 의 `SECRET_KEY` 에 넣고 기동한다.

```bash
docker compose up -d --build
```

- 관리자 화면: `http://127.0.0.1:3000/admin` (외부 공개는 Caddy/Nginx HTTPS 뒤에서)
- 기동 시 `migrate` 서비스가 스키마를 적용하고 기준 데이터(제공처·권한·지표 카탈로그)를 등록한다.

## 인증키 준비 (사용자 설정 필요)

| 환경변수 | 발급처 | 비고 |
|---|---|---|
| `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_ENVIRONMENT` | KIS Developers (apiportal.koreainvestment.com) | 시세 조회 전용. `real`/`demo` |
| `PUBLIC_DATA_SERVICE_KEY` | 공공데이터포털 — 「금융위원회_주식시세정보」「금융위원회_KRX상장종목정보」 활용신청 | **일반 인증키(Decoding)** 값 |
| `DART_API_KEY` | OpenDART 인증키 신청 | |
| `ECOS_API_KEY` | 한국은행 ECOS Open API 인증키 신청 | |
| `NAS_WEBDAV_URL` 등 | ipTIME NAS WebDAV (WireGuard 내부 주소 권장) | 미설정 시 서버 로컬에만 보관 |

### 관리자 화면에서 입력하기 (권장)

1. 암호화 키를 한 번 만들어 `.env` 의 `CREDENTIAL_ENCRYPTION_KEY` 에 넣고 api·worker 를 다시 기동한다.

```bash
docker compose run --rm --no-deps api python -m app.cli gen-encryption-key
```

```bash
docker compose up -d api worker scheduler
```

2. 관리자 화면 「데이터 제공처」에서 각 키를 입력하고 「암호화 저장」을 누른다.
   - 키는 Fernet 으로 암호화해 DB(`provider_credentials`)에 저장되고, 화면에는 앞 4자리만 표시된다.
   - 저장 즉시 다음 작업부터 적용된다(재기동 불필요). KIS 키를 바꾸면 기존 Access Token 은 폐기된다.
   - 같은 항목이 `.env` 에도 있으면 `.env` 값이 우선한다(화면 입력란이 숨겨진다).
   - 입력·삭제 이력은 `credential_audit_logs` 에 남는다(값은 기록하지 않음).
   - 암호화 키를 잃어버리면 저장된 키를 복구할 수 없으므로 다시 입력해야 한다. 암호화 키는 DB 백업과 따로 보관한다.

### `.env` 에 직접 넣기

위 표의 환경변수에 값을 넣고 기동한다.

키를 넣은 뒤 관리자 화면 「데이터 제공처 → 연결 테스트」 또는 아래 명령으로 실제 연결을 확인한다.

```bash
docker compose exec api python -m app.cli test-providers
```

## 첫 데이터 구축 순서

관리자 화면 「수집 작업」에서 등록하거나 CLI 로 등록한다(Worker 가 처리).

```bash
docker compose exec api python -m app.cli enqueue public_data.listed_sync
```

이후 `kis.master_sync` → `dart.corp_code_sync` → `public_data.daily_prices`(`{"start":"2024-01-01","end":"2024-01-31"}` 처럼 월 단위) → `quality.missing_scan` 순서. 자세한 절차는 [docs/DATA_COLLECTION_POLICY.md](docs/DATA_COLLECTION_POLICY.md).

## v0.2 운영 (시장 분석 · AI 이야기)

1. **데이터 이용 권한 설정** — 관리자 「데이터 이용 권한」에서 약관을 확인한 뒤 `public_data/stock_price_info`, `kis/domestic_quotes`, `ecos/statistics` 의 `ai_transfer`(AI 전달)·`public_web`(공개 화면)을 설정한다. 설정 전에는 공개 화면에 “권한 확인 전” 안내만 나오고 AI 작업은 생성되지 않는다.
2. **Worker 토큰** — `docker compose exec api python -m app.cli gen-secret` 으로 만든 값을 서버 `.env` 의 `FINANCE_WORKER_TOKEN` 에 넣고 api 를 재시작한다.
3. **MacBook Worker** — [ai-worker/README.md](ai-worker/README.md) 대로 `finance-ai-worker.env` 를 만들고(같은 토큰, 서버 주소, OpenClaw 를 호출하는 `AI_COMMAND`), `--check` → `--once` 로 확인 후 systemd 사용자 서비스로 등록한다. 기존 OpenClaw·텔레그램 설정은 바꾸지 않는다.
4. **흐름** — 지수 수집(15:50)·일별 시세 → 시장 종합(14:30) → AI 시장 해설(14:40)·오늘의 이야기(14:45) 작업 → Worker 가 처리 → 검증 → 관리자 「콘텐츠 발행」에서 확인·발행 → 공개 화면에 표시. 수동 실행은 관리자 「시장 분석」「AI 작업」에서.

자세한 내용: [docs/AI_INTEGRATION.md](docs/AI_INTEGRATION.md), [docs/ANALYSIS_ALGORITHMS.md](docs/ANALYSIS_ALGORITHMS.md).

## v0.3 운영 (주도주 · 돈의 흐름)

1. **권한** — `kis/investor_flows`(투자자 매매동향) 권한을 확인·설정한다. 주도주는 계산에 쓴 데이터셋(시세·지수·수급) **모두**가 허용돼야 공개·AI 전달된다.
2. **수급 수집** — 관리자 「작업」에서 `kis.market_flows`(시장별), `kis.investor_flows`(거래대금 상위 300종목, `{"universe_size":500}` 등으로 조정) 실행. 매일 14:05·14:10 자동 실행.
3. **금액 단위 확인** — 관리자 「주도주·수급」에서 순매수 대금 단위(자동 판정값)를 확인하고 확정한다. 확정 전 판정이 안 되면 금액 없이 수량만 표시한다.
4. **과거 순위 쌓기** — 일별 시세가 쌓인 뒤 `analysis.leaders` 를 `{"start":"2026-06-01","end":"2026-12-11"}` 처럼 실행하면 기간별 순위 이력이 생긴다(AI 작업은 만들지 않음). 이력 5회 이상부터 신규·이탈을 감지한다. 매일 14:35 자동 계산, 사건이 있으면 14:50 AI 주도주 해설.
5. **가중치** — 관리자 「주도주·수급」에서 수정해 새 버전으로 저장·활성화. 과거 결과는 당시 버전으로 남는다.

## v0.4 운영 (테마 분석)

1. `dart.corp_code_sync` 로 기업 ↔ 종목 연결 후, 관리자 「사업보고서」에서 「100개 기업 수집」으로 먼저 확인한다(기업당 OpenDART 호출 3회, 일 한도 안에서 이어서 수집).
2. 추출 상태(추출 완료·일부·실패)와 항목별 원문을 확인한다. 파서를 고치면 「다시 추출」로 보관 원본만 다시 처리한다(API 호출 없음).
3. `dart/document` 권한은 테마 분류(AI 전달) 단계 전에 확인한다.
4. **테마** — 관리자 「테마」에서 초기 분류 틀(종목 연결 없음)을 다듬고, 종목을 연결할 때 사업보고서 원문 문장을 근거로 붙인다. 병합·분리·해제는 모두 구성 변경 이력에 남는다.
5. **자동 분류** — `themes.rule_classify`(매일 03:10)가 키워드 일치 제안을 만든다. AI 분류(`themes.ai_classify`, 매일 03:20, 하루 20건)는 `dart/document` 의 AI 전달 권한이 허용돼야 생성된다. 관리자 「테마 검토」에서 제안을 승인해야 실제 연결이 된다.
6. **신규 테마 후보** — `themes.discover`(평일 14:45)가 시장 동반 움직임 묶음을 후보로 만들고(가격 상관만으로는 테마가 되지 않음), 공통점 AI 조사 후 「테마 검토」에서 승인·거절한다.
7. **테마 온도** — `themes.scores` 를 `{"start":"2026-06-01","end":"2026-12-11"}` 처럼 실행해 이력을 쌓는다(생애주기 판단에 필요). 이후 평일 14:40 자동 계산. 가중치는 관리자 「테마 온도」에서 새 버전으로 저장한다.
8. **공개** — 공개 「테마」 화면은 온도 계산에 쓴 시세(필요 시 지수·수급) 데이터셋의 공개 권한이 허용될 때만 값을 보여준다. 사업보고서 발췌·연결 이유는 `dart/document` 공개 권한이 있어야 표시된다. AI 테마 해설(`theme-analysis`)은 평일 14:55 생성, 관리자 검토 후 게시.

## v0.5 운영 (숨은 상승주 · 기업 분석)

1. **재무** — `dart.financials` 를 `{"years":[2024,2025]}` 처럼 먼저 실행해 과거 분기를 쌓는다(100사 묶음 × 연도 × 보고서 4종 호출, 일 한도 안에서). 이후 평일 21:00 자동. 관리자 「재무」에서 수집 현황·종목별 분기 값을 확인한다.
2. **숨은 상승주** — `analysis.hidden` 을 `{"start":"2026-06-01","end":"2026-12-11"}` 처럼 실행해 이력을 쌓는다(신규 발견·백테스트에 필요). 이후 평일 15:00 자동. 조건은 관리자 「숨은 상승주」에서 새 버전으로 저장한다.
3. **백테스트** — 관리자 「백테스트」에서 유형·기간을 골라 실행한다. 공개 화면에는 유형별 가장 최근 결과(신규 발견만 옵션 제외)가 요약된다.
4. **권한** — 공개 「숨은 상승주」는 탐색에 쓴 모든 데이터셋(시세, 필요 시 지수·수급·`dart/financial_statements`)의 `public_web` 이 허용돼야 표시된다. 「기업 이야기」(`/stocks/{code}`)는 섹션마다 따로 확인한다. AI `hidden-growth` 는 같은 데이터셋의 `ai_transfer` 가 필요하다.

## v0.6 운영 (금융 아카이브)

1. **시장 스냅샷** — 일별 시세가 쌓인 뒤 `archive.snapshots` 를 한 번 실행한다(전체 이력 재계산, 시장별 60거래일 이상 필요). 이후 평일 15:05 자동. 타임머신·유사 시장·장기 분석이 이 결과를 쓴다.
2. **과거 이력** — 타임머신·변화 역사는 **당시 저장된** 주도주 순위·테마 온도·숨은 상승주 결과를 보여주므로, v0.3–v0.5 운영의 과거 일괄 계산(`analysis.leaders`·`themes.scores`·`analysis.hidden` 의 `start`/`end`)을 먼저 해 둔다.
3. **AI 과거 유사 시장 해설** — 자동 일정 없음. 관리자 「작업」에서 `ai.enqueue` 를 `{"job_type":"historical-analysis"}` 로 실행(시세 `ai_transfer` 필요).
4. **기업 관계** — `relations.suggest`(매일 03:30)가 사업보고서 계열회사·타법인 출자 항목에서 제안을 만든다. 관리자 「기업 관계」에서 승인해야 공개된다. 공급사·고객사·경쟁사는 직접 추가(원문 문장 또는 확인 출처 메모 필요).
5. **권한** — 타임머신·유사 시장·변화 역사·장기 분석은 각 결과를 계산한 데이터셋(시세, 필요 시 지수·수급·재무)의 `public_web` 이 필요하다. 경제 지표 섹션·상관은 `ecos/statistics`, 관계 근거 문장은 `dart/document` 의 `public_web` 이 있어야 표시된다.

## v0.7 운영 (개인화)

1. **회원** — 누니 ID(카카오)로 로그인한 회원이 「내 금융」에서 관심 종목·테마를 등록하면 그때 `users` 행이 생긴다. 회원은 「알림·텔레그램 설정」에서 개인 데이터를 모두 지울 수 있다.
2. **알림** — `alerts.generate`(평일 15:15)가 시세·주도주·숨은 상승주·테마 계산이 끝난 뒤 관심 항목의 변화를 알림으로 만든다. 근거 데이터셋의 `public_web` 이 허용돼야 한다(사업보고서 공시 알림은 `dart/disclosure_list`).
3. **리포트** — `reports.build` 가 일간(평일 15:20)·주간(토 08:10) 리포트를 만든다. 수동: 관리자 「개인화·리포트」 또는 `{"kind":"weekly","date":"2026-12-11"}`. AI 주간 금융 이야기(`weekly-story`, 토 08:20)는 시세 `ai_transfer` 가 필요하다.
4. **텔레그램 브리핑(선택)** — 기존 텔레그램 봇·OpenClaw 설정은 건드리지 않는다. BotFather 에서 **금융 전용 봇을 새로 만들어** 서버 `.env` 에 `FINANCE_TELEGRAM_BOT_TOKEN`·`FINANCE_TELEGRAM_BOT_USERNAME` 을 넣고 api·worker 를 재시작한 뒤, 관리자 「개인화·리포트」의 「봇 확인」으로 연결을 확인한다. 브리핑에는 `public_web` 과 `third_party`(제3자 서비스 전송)가 **모두** 허용된 데이터셋만 실린다. 일간 평일 15:40, 주간 토 09:10(`telegram.briefing`).
5. **PWA** — HTTPS 로 서비스하면 모바일 브라우저에서 「홈 화면에 추가」로 설치된다. 서비스 워커는 금융 수치·개인 화면을 캐시하지 않는다.

## v1.0 운영 (정식 서비스)

운영 절차 전체는 [docs/OPERATIONS_MANUAL.md](docs/OPERATIONS_MANUAL.md)(매일 확인·작업 일정·장애 대응·키 교체·배포 체크리스트).

1. **백업** — `backup` 서비스가 매일 02:30 DB 를 덤프(sha256·목록 검증, 14일 보관)하고 매주 일요일 임시 DB 에 복원해 대조한다. NAS 가 설정돼 있으면 `backup.nas_upload`(03:00)가 `finance/backups/postgres/` 로 복사한다. 상태는 관리자 「저장소」. 복구 절차: [docs/BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md)
2. **데이터 정확성** — `quality.accuracy`(평일 15:30)가 시세·지수·재무·분석 결과를 12가지로 대조한다. 관리자 「데이터 정확성」
3. **보안 점검** — 배포 전 `docker compose exec api python -m app.cli security-check` 가 fail 0 이어야 한다. 요청 빈도 제한은 리버스 프록시에서 설정
4. **공개 권한 검토** — 관리자 「공개 권한 검토」에서 기능별로 필요한 데이터 권한과 확인 기록을 점검한 뒤 공개한다
5. **헬스체크** — `/api/health` 는 DB 장애 시 503

## 개발

```bash
cd backend && python -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

```bash
cd backend && TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/nuni_test .venv/bin/pytest -q
```

```bash
cd frontend && npm install && BACKEND_URL=http://localhost:8000 npm run dev
```

테스트 구분(Mock / 실DB / 실제 API)은 [docs/TEST_PLAN.md](docs/TEST_PLAN.md) 참조. **Mock 테스트 통과는 실제 API 연동 완료를 뜻하지 않는다.**

## 하지 않는 것

주식 주문·자동매매·매수/매도 실행, 매수·매도 권유, 샘플 데이터를 실제처럼 제공하는 것.

## 투자 레이더 확장판

장중 분봉 기반 탐지, 신호 이력과 비용 반영 가상 성과, AI 조건부 전망 해설을 추가했습니다. 기존 홈페이지는 `/past`에서 확인할 수 있습니다. 배포 설정·권한·제약 및 미완료 기능은 [투자 레이더 개편 가이드](docs/RADAR_UPGRADE.md)를 참고하세요.

## 투자 레이더 2차
자동 관찰군 및 장중 순위·테마 분석: [적용 안내](docs/RADAR_DISCOVERY.md).

### 투자 레이더 3차
실시간 체결·호가 및 선택형 장중 순위/수급 추정 수집: [운영 안내](docs/RADAR_LIVE.md).

## 투자 레이더 4차 — 미래 전망

`/outlook`에서 장전·장후 전망, 스윙 관찰, 신규 테마 후보, 후발 관계 및 뉴스·공시를 확인합니다. 기본 비활성, 이용 권한 확인 후 활성화합니다. 상세 설정과 제한은 [4차 전망 안내](docs/RADAR_OUTLOOK.md)를 참조하세요.

### 5차: 학습형 예측 연구
관리자 `/admin/prediction`, 공개 `/prediction`에서 예측 연구 및 성적표를 이용합니다. 설정/배포/검증 기준: [RADAR_PREDICTION.md](docs/RADAR_PREDICTION.md). 실제 거래 주문은 수행하지 않습니다.
