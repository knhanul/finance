# 테스트 계획

## 1. 테스트 구분

| 마커 | 의미 | 외부 API | 실행 |
|---|---|---|---|
| `mock` | 외부 응답을 respx/MockTransport 로 대체 | 호출 안 함 | 항상 |
| `db` | 실제 PostgreSQL(마이그레이션 적용) 사용 | 호출 안 함 | `TEST_DATABASE_URL` 연결 가능할 때 |
| `live` | 실제 인증키로 외부 API 호출 | 호출 | `NUNI_LIVE_TESTS=1` (v0.1 미작성 — 키 확보 후 추가) |

**Mock 테스트 통과는 실제 API 연동 완료를 의미하지 않는다.** 연동 완료는 관리자 화면 연결 테스트·`test-providers` 실호출 성공과 실제 데이터 수집 결과 확인으로만 판단한다.

## 2. 실행

```bash
cd backend
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
# 테스트 DB (빈 DB 를 하나 만든다. 테스트가 스키마를 지우고 마이그레이션한다)
export TEST_DATABASE_URL=postgresql+psycopg://user:pass@localhost:5432/nuni_test
.venv/bin/pytest -q
.venv/bin/ruff check app tests
```

## 3. 현재 테스트 (81건)

| 파일 | 범위 |
|---|---|
| `test_core.py` | 마스킹, 로그 필터, 비밀번호 해시, 토큰 서명·만료, 토큰 버킷, 백오프 |
| `test_providers.py` | KIS 토큰 캐시·만료 재발급·EGW00201 재시도·업무오류 비재시도·주문 차단·100건 페이지네이션·마스터 파서, 공공데이터 페이지네이션·키 디코딩·단건/빈 응답·XML 인증오류·한도 초과, DART 고유번호 ZIP·status 코드·ZIP 아닌 오류·공시 페이지, ECOS 페이지·URL 키 마스킹·오류 코드 |
| `test_db_services.py` | 작업 큐 중복 방지·SKIP LOCKED·재시도, 종목 마스터 변경 이력·목록 누락 표시·DART 연결·원본 해시, 시세 upsert·교차검증·누락 탐색, Worker 실패/성공, 스케줄러 1일 1회, NAS 동기화 |
| `test_credentials.py` | 화면 키 입력 암호화 저장·마스킹·감사 기록·삭제, 입력 검증, 암호화 키 없을 때 503, `.env` 우선, 암호화 키 변경 시 무시, KIS 키 변경 시 토큰 폐기, 재기동 없이 Provider 에 적용·오류 메시지 마스킹 |
| `test_v02.py` | 지수·휴장일·업종 파서와 페이지네이션, 시장 종합 계산·상태 감지, 권한 차단, 응답 검증 거부 사례, Worker API 전체 흐름(lease→결과→이야기→발행), 한도·quota 일시정지·제공처 허용 목록, 재시도·lease 만료·강제 생성, 관리자 API, `ai.enqueue` 작업, Worker 스크립트 |
| `test_api.py` | 헬스체크, 인증 필요, 제공처 마스킹·미설정 테스트, 작업 등록·중복·취소·재실행, 권한 기본값·검증, 스케줄 검증, 기타 조회 |

## 4. 요구사항 17장 완료 기준 대비 (v0.1)

| 기준 | 상태 |
|---|---|
| 공식 API 문서 근거 실제 요청·응답 확인 | ❌ 키 없음, 공식 사이트 접근 차단(KIS 는 공식 예제 코드로 확인) |
| 인증키 연결 성공 | ❌ 키 없음 |
| 정상/오류 응답 처리 | ✅ Mock |
| 호출 제한 대응 | ✅ Mock |
| 페이지네이션 | ✅ Mock |
| 중복 방지 | ✅ 실DB |
| 누락 복구 | ✅ 탐색(실DB). 자동 재수집 작업 연결은 v0.2 |
| 수정 데이터 처리 | ✅ 이력·revision(실DB) |
| 단위 검증 | ⚠️ 정규화만. 실데이터 단위 실측 필요 |
| NAS 저장·재조회 | ✅ Mock WebDAV / ❌ 실제 NAS |
| OpenClaw 연결 | ⚠️ Worker·서버 흐름은 가짜 AI 명령으로 확인, 실제 OpenClaw 미확인 |
| AI 서버 장애 시 서비스 유지 | ✅ 구조상 분리(v0.1엔 AI 없음) |
| 관리자 기능 | ✅ API 테스트 + Playwright 화면 점검 |
| 모바일·데스크톱 화면 | ⚠️ 데스크톱 점검, 모바일 레이아웃 반응형 구현(실기기 미점검) |
| 데이터 공개 권한 적용 | ✅ AI 전달·공개 화면·발행에 적용(v0.2, 테스트) |
| 비밀정보 노출 검사 | ✅ 테스트(마스킹·사용량 기록·원본 메타) |
| 백업·복구 | ❌ 절차 문서화만([BACKUP_RECOVERY.md](BACKUP_RECOVERY.md)) |

## 5. 수동 점검 기록

- 2026-12-11: 로컬 PostgreSQL 16 + uvicorn + Next.js 16 → Playwright 로 로그인·제공처 연결 테스트(키 미설정 응답)·작업 등록·각 화면 렌더링 확인, 콘솔 오류 0건
- 2026-12-11: `docker compose up` 전체 기동 → migrate/seed 성공, 스케줄러가 시각에 맞는 작업 등록, Worker 가 키 미설정 작업을 재시도 없이 실패 처리, Next 프록시 경유 로그인 확인
- 2026-12-12 (v0.2): 로컬 PostgreSQL 에 **명백한 가짜 데이터**(“가짜종목”, “[스모크 테스트]”)로 시장 종합 계산 → 권한 미허용 시 공개 화면 차단·AI 작업 거부 확인 → 권한 허용 후 작업 생성 → 실제 `finance_ai_worker.py --once` + 가짜 AI 명령으로 결과 제출·검증 통과 → 관리자 화면 발행 → 공개 홈·시장·거시·이야기 화면 확인. 1280px·390px 가로 넘침 없음, 콘솔 오류 0건(의도된 409 제외). 스모크 DB 는 삭제
