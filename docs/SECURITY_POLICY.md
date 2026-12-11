# 보안 정책

## 1. 비밀정보

- 모든 인증정보는 서버의 `.env` 에만 둔다. `.env` 는 `.gitignore` 대상이며 `.env.example` 에는 항목명과 설명만 있다.
- DB 에 저장하는 비밀: KIS Access Token(`provider_auth_tokens`, 1일 유효). DB 접근 권한 = 토큰 접근 권한이므로 DB 포트를 외부에 열지 않는다.
- 관리자 화면에는 인증키 앞 4자리만 표시한다(`mask_value`).

## 2. 로그·기록 마스킹 (구현·테스트됨)

- `SecretRedactingFilter`: 모든 로그 레코드에서 설정된 비밀값 문자열과 `serviceKey=`, `crtfc_key=`, `appkey=` 등 파라미터 값을 `***` 로 치환
- httpx/httpcore 로거는 WARNING 이상만 출력(요청 URL 에 키가 포함되므로)
- `api_usage_logs.error`, `collection_errors.message`, Provider 예외 메시지, `storage_objects.request_meta` 모두 마스킹 후 저장
- ECOS 는 키가 URL 경로에 있으므로 `endpoint` 컬럼에 키를 넣지 않는다

## 3. 관리자 인증

- 단일 관리자 계정: `ADMIN_USERNAME` + `ADMIN_PASSWORD_HASH`(PBKDF2-SHA256 390,000회, `python -m app.cli hash-password`로 생성)
- 로그인 시 HMAC-SHA256 서명 토큰 발급(`SECRET_KEY`, 기본 12시간). 브라우저 `sessionStorage` 보관
- 로그인 실패 IP당 5분 5회 제한(프로세스 메모리 기준 — 다중 인스턴스 시 Redis/DB 로 이전 필요)
- `SECRET_KEY`·`ADMIN_PASSWORD_HASH` 미설정 시 관리자 기능 자체가 비활성(503)
- 해시 형식은 `pbkdf2_sha256:<iter>:<salt>:<hash>` — `$` 를 쓰지 않는다(Compose/셸 변수 치환 방지)

## 4. 네트워크

- Docker Compose 포트는 `127.0.0.1` 에만 바인딩. 외부 접속은 Caddy/Nginx 가 HTTPS 로 종단
- 운영(`APP_ENV=production`)에서 OpenAPI 문서(`/api/docs`) 비활성
- OpenClaw Gateway 는 인터넷에 노출하지 않는다(WireGuard 또는 인증된 HTTPS)
- 검색엔진 색인 차단(`robots: noindex`) — 초기 비공개 서비스

## 5. 기능 제한

- KIS 주문·거래 API 는 구현하지 않으며 `/trading/` 경로를 코드에서 차단(테스트됨)
- 관리자 화면·스케줄은 `REGISTRY` 에 등록된 작업 유형만 실행 가능

## 6. 점검 항목 (릴리스 전)

- [ ] `git log -p | grep -iE "appkey|secret|crtfc|serviceKey"` 로 저장소 이력 검사
- [ ] 운영 로그 샘플에서 키 노출 여부 검사
- [ ] DB·API 포트 외부 비노출 확인
- [ ] 관리자 비밀번호 12자 이상, `SECRET_KEY` 48바이트 이상 무작위
