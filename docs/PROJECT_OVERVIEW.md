# 프로젝트 개요 — 이야기가 있는 금융 (NUNI FINANCE)

> 숫자 너머의 이야기를 읽다.

원본 요구사항 전문은 [REQUIREMENTS.md](REQUIREMENTS.md)에 있다. 이 문서는 인계받는 개발자(사람·AI)가 빠르게 전체 맥락과 현재 상태를 파악하도록 요약한다.

## 무엇을 만드는가

국내 코스피·코스닥 데이터를 직접 수집·검증·분석하고, 그 결과의 의미를 AI가 일반 사용자 언어로 해설하는 반응형 웹 플랫폼. 단순 시세 조회나 뉴스 요약이 아니라 **변화를 발견하고 기록하고 해설**하는 서비스다.

## 지켜야 할 핵심 원칙 (요약)

| 원칙 | 구현상의 의미 |
|---|---|
| 수치는 프로그램이, 해설은 AI가 | 점수·지표는 분석 엔진이 계산한다. AI는 계산값을 입력으로 받아 해설만 한다 |
| 샘플 데이터 금지 | 화면·테스트 어디에서도 가짜 수치를 실제처럼 보이지 않는다. Mock 테스트 데이터는 테스트 코드 안에만 둔다 |
| 원본·가공·분석·해설 분리 | 원본 응답은 `storage_objects`(파일), 정제값은 제공처별 행, 분석·AI는 별도 테이블 |
| 과거 재현 가능성 | 덮어쓰기 대신 이력(`stock_code_history`, `economic_indicator_revisions`) |
| 권한 미확인 데이터 차단 | `data_licenses` 기본값 `unverified` → 외부 공개·AI 전달 불가 |
| 주문·자동매매 없음 | KIS `/trading/` 경로 호출을 코드에서 차단 |
| Mock ≠ 실제 연동 | 테스트 마커 `mock` / `live` 로 구분, 보고서도 구분 |

## 저장소 구조

```text
finance/
├── backend/            FastAPI · SQLAlchemy · Alembic (Python 3.12+)
│   ├── app/
│   │   ├── core/       설정, 보안(마스킹·인증), 시간대
│   │   ├── db/         모델, 세션
│   │   ├── providers/  KIS · 공공데이터 · DART · ECOS (공통 BaseProvider)
│   │   ├── storage/    원본 보관(로컬 스풀 → NAS WebDAV)
│   │   ├── services/   종목 마스터, 시세, 품질, 경제지표, seed
│   │   ├── jobs/       PostgreSQL 작업 큐, Worker, 스케줄러
│   │   ├── api/        관리자 API
│   │   └── cli.py      운영 명령
│   ├── alembic/        마이그레이션
│   └── tests/          Mock · DB 테스트
├── frontend/           Next.js 16 · React 19 · Tailwind 4 (관리자 화면)
├── docs/               설계·정책 문서 (이 폴더)
├── docker-compose.yml  단일 서버 배포 구성
└── .env.example        환경변수 목록(값 없음)
```

## 현재 상태

- **v0.1(금융 데이터 기반 구축) 진행 중.** 세부 체크 상태는 [DEVELOPMENT_CHECKLIST.md](DEVELOPMENT_CHECKLIST.md), 변경 이력은 [CHANGELOG.md](CHANGELOG.md).
- 실제 인증키가 없어 **외부 API 실호출 검증은 아직 0건**이다. 모든 Provider는 Mock 테스트까지만 통과했다.

## 빠른 시작

루트 [README.md](../README.md) 참조.
