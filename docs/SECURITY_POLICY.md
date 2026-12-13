# 보안 정책

## 1. 비밀정보

- 인증정보는 서버 `.env` 또는 관리자 화면 입력으로 설정한다. `.env` 는 `.gitignore` 대상이며 `.env.example` 에는 항목명과 설명만 있다. 소스코드·Git 에는 넣지 않는다.
- 관리자 화면 입력값은 `CREDENTIAL_ENCRYPTION_KEY`(Fernet, `.env` 에만 존재)로 암호화해 `provider_credentials` 에 저장한다. 암호화 키가 없으면 입력 API 는 503 으로 거부한다. DB 덤프만으로는 키를 복원할 수 없도록 암호화 키는 DB 백업과 분리 보관한다.
- 우선순위: `.env` > 화면 입력. 저장된 값은 API 응답·화면에 평문으로 돌려주지 않는다(앞 4자리 마스킹).
- 키 입력·삭제는 `credential_audit_logs` 에 항목명·작업·관리자·시각만 기록한다. 키 변경 시 해당 제공처의 Access Token 을 폐기한다.
- 화면 입력 키도 로그 마스킹 대상에 즉시 등록하며, 제공처 오류 메시지는 기록·응답 전에 마스킹한다(서버가 키를 되돌려 주는 경우 대비).
- DB 에 저장하는 비밀: KIS Access Token(`provider_auth_tokens`, 1일 유효), 암호화된 인증키. DB 포트를 외부에 열지 않는다.
- 관리자 화면에는 인증키 앞 4자리만 표시한다(`mask_value`).

## 2. 로그·기록 마스킹 (구현·테스트됨)

- `SecretRedactingFilter`: 모든 로그 레코드에서 설정된 비밀값 문자열과 `serviceKey=`, `crtfc_key=`, `appkey=` 등 파라미터 값을 `***` 로 치환
- httpx/httpcore 로거는 WARNING 이상만 출력(요청 URL 에 키가 포함되므로)
- `api_usage_logs.error`, `collection_errors.message`, Provider 예외 메시지, `storage_objects.request_meta` 모두 마스킹 후 저장
- ECOS 는 키가 URL 경로에 있으므로 `endpoint` 컬럼에 키를 넣지 않는다

## 3. 관리자 인증

- 로그인은 누니 ID(id.nuni.co.kr) 카카오 로그인만 사용(OIDC Authorization Code + PKCE, id_token RS256·JWKS 검증). 아이디/비밀번호 로그인 없음(`POST /api/auth/login` 410)
- 관리자: `ADMIN_NUNI_SUBS`(누니 회원 ID) 또는 `ADMIN_EMAILS`(검증된 이메일 — 누니 ID 는 현재 이메일을 보내지 않음). 요청마다 판정, 비로그인 401 / 일반 회원 403
- 세션: SECRET_KEY 서명 쿠키 `fin_session`(HttpOnly·Secure·SameSite=Lax, 7일). 쿠키 인증 쓰기 요청은 Origin 확인
- `SECRET_KEY` 미설정 시 관리자 기능 비활성(503), `NUNI_ID_*` 미설정 시 로그인 비활성

## 4. 네트워크

- Docker Compose 포트는 `127.0.0.1` 에만 바인딩. 외부 접속은 Caddy/Nginx 가 HTTPS 로 종단
- 운영(`APP_ENV=production`)에서 OpenAPI 문서(`/api/docs`) 비활성
- OpenClaw Gateway 는 인터넷에 노출하지 않는다(WireGuard 또는 인증된 HTTPS)
- 검색엔진 색인 차단(`robots: noindex`) — 초기 비공개 서비스

## 4-1. AI Worker·공개 화면 (v0.2)

- Worker API(`/api/ai-worker/*`)는 `FINANCE_WORKER_TOKEN`(Bearer, `hmac.compare_digest`)으로만 인증하며 관리자 권한이 없다. 토큰 미설정 시 503. `python -m app.cli gen-secret` 으로 생성
- Worker 설정 파일(`ai-worker/finance-ai-worker.env`)은 `.gitignore` 대상, 권한 600 권장
- 허용된 AI 제공처(`allowed_ai_providers`, 기본 `openclaw`) 외의 응답은 거부 — 승인되지 않은 유료 API 로 자동 전환하지 않음
- AI 입력 데이터는 `<finance_input_data>` 로 감싸 지시문이 아님을 명시하고, 응답의 지시문 흔적은 검증 오류로 보류
- 공개 API 는 `public_web` 허용 데이터만 반환. 이야기 발행도 같은 조건이며 관리자도 우회할 수 없다
- 공개 응답에 내부 오류·키·작업 정보는 포함하지 않는다

## 4-2. 주도주·수급 (v0.3)

- 주도주 공개 API 는 해당 계산에 쓴 모든 데이터셋의 `public_web` 을 확인한다(조회할 때마다). 시장 화면의 수급 부분은 `kis/investor_flows` 가 허용될 때만 보인다.
- 가중치 변경은 새 버전으로만 저장되며 작성자·사유가 남고, 과거 결과는 덮어쓰지 않는다.
- 점수는 투자 추천이 아니라는 안내를 공개 화면과 AI 프롬프트에 명시한다.

## 4-3. 개인화·텔레그램 (v0.7)

- 개인 API(`/api/me`)는 로그인 회원만, 쓰기 요청은 Origin 확인. 관심 목록·알림은 본인만 조회한다. 관리자 집계는 3명 이상 등록한 항목만 보여 개인을 특정할 수 없게 한다
- 회원은 언제든 개인 데이터(관심 목록·알림·설정·텔레그램 연결·발송 기록)를 모두 지울 수 있다
- 텔레그램 봇 토큰은 `.env`(`FINANCE_TELEGRAM_BOT_TOKEN`, SecretStr)에만 두고 화면·로그·오류 메시지에 노출하지 않는다(요청 URL 의 토큰은 오류에서 마스킹). **기존 텔레그램 봇과 다른 전용 봇**을 쓴다
- 연결 코드는 8자 1회용·15분 만료이며 해시만 저장한다. 봇은 개인 대화만 처리하고 메시지 본문은 저장하지 않는다. 회원이 봇을 차단하면(403) 연결을 자동 해제한다
- 서비스 워커는 `/api`·`/admin`·`/me` 를 캐시하지 않는다

## 4-4. v1.0 보안 점검

- API 응답 헤더: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`(문서 화면 제외). `/api/me`·`/api/admin`·`/api/auth`·`/api/ai-worker` 는 `Cache-Control: no-store`
- 웹 화면 헤더(next.config): nosniff·DENY·Referrer-Policy·Permissions-Policy(카메라·마이크·위치 등 차단)·CSP(`frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self'`)·HSTS, `X-Powered-By` 제거. `script-src` 제한(nonce)은 미적용
- `python -m app.cli security-check [--scan DIR] [--env-file .env]`: 설정 점검 + 키 형식 문자열 검사(개인키·텔레그램 봇 토큰·`*_KEY=값` 형태, 자리표시자 제외, **값은 출력하지 않음**). 운영에서 심각 항목은 `fail`, 종료 코드 1
- 테스트로 고정: OpenAPI 의 모든 경로가 권한 규칙(관리자·개인·Worker·공개) 중 하나에 속하고 비인증·일반 회원·다른 Origin 요청이 거부되는지, 권한 미확인 상태의 공개 응답에 시세 파생 숫자가 없는지
- `/api/health` 는 DB 장애 시 503 을 돌려주되 오류 상세(접속 주소 등)는 노출하지 않는다
- 2026-12-13 점검 결과: pip-audit 알려진 취약점 0, npm audit 0(운영·전체), Git 이력 키 형식 0건
- 외부 스케줄러 API(`/api/scheduler/jobs`): `SCHEDULER_API_TOKEN` 을 `X-Scheduler-Token` 으로 받아 상수 시간 비교한다. 작업 등록만 할 수 있고, 작업 유형은 `REGISTRY` 로 제한하며, 응답은 no-store 다. 관리자 세션 쿠키로는 쓸 수 없다. n8n 은 Docker 내부망으로 호출한다
- 요청 빈도 제한(rate limiting)은 앱에 없다. 리버스 프록시(Caddy/Nginx)에서 설정할 것

## 5. 기능 제한

- KIS 주문·거래 API 는 구현하지 않으며 `/trading/` 경로를 코드에서 차단(테스트됨)
- 관리자 화면·스케줄은 `REGISTRY` 에 등록된 작업 유형만 실행 가능

## 6. 점검 항목 (릴리스 전)

- [ ] `git log -p | grep -iE "appkey|secret|crtfc|serviceKey"` 로 저장소 이력 검사
- [ ] 운영 로그 샘플에서 키 노출 여부 검사
- [ ] DB·API 포트 외부 비노출 확인
- [ ] `SECRET_KEY` 48바이트 이상 무작위(관리자는 누니 ID 로그인, 비밀번호 없음)
- [ ] `docker compose exec api python -m app.cli security-check` fail 0
- [ ] `cd backend && .venv/bin/python -m app.cli security-check --scan ..` 키 형식 0건
- [ ] `pip-audit`, `npm audit --omit=dev` 확인
- [ ] 리버스 프록시에 요청 빈도 제한·HTTPS 설정
