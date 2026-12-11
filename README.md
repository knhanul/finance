# 이야기가 있는 금융 (NUNI FINANCE)

> 숫자 너머의 이야기를 읽다.

국내 금융 데이터를 직접 수집·검증·분석하고, 그 의미를 사람의 언어로 해설하는 금융 지식 플랫폼.
현재 **v0.1 금융 데이터 기반 구축** 단계이다. 문서 목록은 [docs/](docs/), 요약은 [docs/PROJECT_OVERVIEW.md](docs/PROJECT_OVERVIEW.md).

## 구성

| 디렉터리 | 내용 |
|---|---|
| `backend/` | FastAPI · SQLAlchemy · Alembic. Provider(KIS·공공데이터·DART·ECOS), 작업 큐, Worker, 스케줄러, 관리자 API |
| `frontend/` | Next.js 16 관리자 화면 |
| `docs/` | 설계·정책·체크리스트 |

## 서버 배포 (Docker Compose)

```bash
cp .env.example .env
```

`.env` 에 DB 비밀번호와 각 인증키를 입력한 뒤 관리자 비밀번호 해시와 SECRET_KEY 를 만든다.

```bash
docker compose run --rm --no-deps api python -m app.cli hash-password
```

```bash
docker compose run --rm --no-deps api python -m app.cli gen-secret
```

출력값을 `.env` 의 `ADMIN_PASSWORD_HASH`, `SECRET_KEY` 에 넣고 기동한다.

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
