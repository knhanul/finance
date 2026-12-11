# 개발 체크리스트

범례: ✅ 완료(검증 방법 표기) · 🟡 코드 완료, 실환경 검증 대기 · ⏳ 미착수 · ❌ 차단

## v0.1 금융 데이터 기반 구축

| 항목 | 상태 | 검증 |
|---|---|---|
| 기존 프로젝트 확인 | ✅ | 저장소가 비어 있었음(신규 구축) |
| 공통 아키텍처 설계 | ✅ | [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md) |
| 공식 API 문서 조사 | 🟡 | KIS: 공식 GitHub 예제로 확인. 공공데이터·DART·ECOS: 사이트 접근 차단 → 명세 기반, 실측 필요 |
| 제공처 비교표 | ✅ | [API_CAPABILITY_MATRIX.md](API_CAPABILITY_MATRIX.md) |
| ERD | ✅ | [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) |
| 저장 정책(PostgreSQL·NAS) | ✅ | [NAS_STORAGE_POLICY.md](NAS_STORAGE_POLICY.md) |
| OpenClaw 연동·AI 큐 설계 | ✅ 설계 | [AI_INTEGRATION.md](AI_INTEGRATION.md) (구현 v0.2) |
| 디렉터리 구조 | ✅ | backend/frontend/docs |
| PostgreSQL 스키마·마이그레이션 | ✅ | 실DB `alembic upgrade` + `alembic check` 무차분 |
| Provider 공통 인터페이스 | ✅ | Mock 테스트 |
| KIS Provider(토큰·현재가·일봉·지수·휴장일·마스터) | 🟡 | Mock. 실키 미검증 |
| 공공데이터 Provider(상장종목·시세) | 🟡 | Mock. 실키 미검증 |
| DART Provider(고유번호·기업개황·공시검색) | 🟡 | Mock. 실키 미검증 |
| ECOS Provider(통계표·항목·조회) | 🟡 | Mock. 실키 미검증, 지표 코드 미검증 |
| 전체 종목 마스터 구축 | 🟡 | 실DB+Mock 응답 |
| 기업코드 연결(DART) | 🟡 | 실DB+Mock 응답 |
| 과거 일별 시세 수집 | 🟡 | 실DB+Mock 응답. 대량 구축 미실행 |
| 교차 검증·누락 탐색 | ✅ | 실DB |
| 자동 수집(Worker·스케줄러)·오류 관리 | ✅ | 실DB 테스트 + Docker Compose 기동 확인 |
| 원본 보관(해시)·NAS 동기화 | 🟡 | 로컬 ✅, NAS 는 Mock WebDAV |
| 관리자 화면(API 설정·연결 테스트 등) | ✅ | API 테스트 + Playwright 점검 |
| 데이터 이용 권한 관리 | ✅ | 저장·수정. 적용 지점은 v0.2 |
| 비밀정보 마스킹 | ✅ | 테스트 |
| 관리자 화면 인증키 입력(암호화 저장) | ✅ | 실DB 테스트 + Playwright 점검 |
| Docker Compose 배포 구성 | ✅ | 이 개발 환경에서 전체 기동 확인 |
| 실제 인증키 연결 | ❌ | 키 미제공 |
| 백업·복구 | ⏳ | 절차 문서만 |
| `live` 테스트 | ⏳ | 키 확보 후 |

## v0.2 이후

[DEVELOPMENT_ROADMAP.md](DEVELOPMENT_ROADMAP.md) 참조. 각 단계 시작 시 이 문서에 표를 추가한다.
