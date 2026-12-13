# 백업 및 복구

> v1.0 에서 DB 백업 자동화와 복구 테스트를 구현했다. 아래 「복구 테스트 기록」은 **개발 환경의 가짜(Mock) 데이터 DB** 로 실제 `pg_dump`/`pg_restore` 를 돌린 결과다.
> 운영 서버·실제 NAS 에서의 첫 백업·복구 테스트는 아직 하지 않았다(운영 배포 후 1회 수행하고 이 문서에 기록한다).

## 1. 대상과 주기

| 대상 | 방법 | 주기 | 보관 위치 |
|---|---|---|---|
| PostgreSQL | `backup` 서비스: `pg_dump -Fc` + sha256 + `pg_restore --list` 검증 | 매일 02:30(`BACKUP_TIME`) | 서버 `backups` 볼륨(`BACKUP_KEEP_DAYS`, 기본 14일) → `backup.nas_upload`(03:00)가 NAS `finance/backups/postgres/YYYY/MM/` 로 복사 |
| 복구 테스트 | `restore_test.sh`: 임시 DB 에 복원 → 테이블별 행 수·마이그레이션 버전 대조 → 임시 DB 삭제 | 매주 일요일 백업 직후(`RESTORE_TEST_WEEKDAY`) | 결과 `backups/postgres/restore_check.json`, 관리자 「저장소」 |
| 원본 스풀 | `nas.sync` | 매일 02:00 | NAS `finance/raw/` |
| `.env` | 수동, 암호화(age/gpg) | 변경 시 | 오프라인 보관(NAS 평문 저장 금지). `CREDENTIAL_ENCRYPTION_KEY` 없이는 화면 입력 키를 복원할 수 없다 |
| NAS | NAS 자체 스냅샷 + 외부 디스크/클라우드 | 주 1회 | NAS 를 유일한 백업으로 두지 않는다 |

## 2. 자동화 구성

- `scripts/backup/pg_backup.sh` — DB 와 같은 버전의 `postgres:16` 이미지에서 실행. 접속은 libpq 환경변수(`PGHOST` 등)로 하고 비밀번호는 출력하지 않는다.
  - `*.dump.partial` 로 쓰고 목록 검증이 끝나야 `*.dump` 로 이름을 바꾼다(반쯤 쓴 파일이 백업으로 보이지 않게).
  - 결과를 `postgres/latest.json` 에 기록(`ok`/`failed`, 크기·sha256·목록 수·소요 시간).
  - `--daemon` 으로 매일 실행, 보관 기간이 지난 로컬 덤프 정리(NAS 사본은 NAS 정책으로 보관).
- `scripts/backup/restore_test.sh <dump> [--strict] [--keep]`
  - sha256 사이드카와 대조 → `<db>_restore_check` 에 복원(**운영 DB 이름과 같으면 거부**) → 테이블별 행 수·`alembic_version` 비교.
  - 백업 이후 운영 DB 에 쓰기가 있으면 행 수 차이는 `warning`(종료 0), `--strict` 에서는 `failed`(종료 1). 테이블 누락·버전 불일치·복원 오류는 항상 `failed`.
- `backup.nas_upload`(worker) — sha256 를 다시 확인한 뒤 덤프를 스트리밍 전송하고 원격 크기를 대조. 올린 파일은 `system_settings['backup.nas_uploaded']` 에 기록해 중복 전송하지 않는다. NAS 가 끊겨 있으면 다음 실행 때 다시 보낸다.
- 관리자 「저장소 → DB 백업·복구 테스트」(`GET /api/admin/backups`) — 상태가 `warning`/`error` 가 되는 조건: 백업 없음, 최근 백업 실패, 마지막 백업이 36시간 초과, 복구 테스트 기록 없음·실패, 최신 백업이 NAS 에 아직 없음.

## 3. 복구 절차 (운영 DB 덮어쓰기)

1. 현재 상태를 한 번 더 백업한다: `docker compose exec backup /scripts/pg_backup.sh`
2. 복원할 덤프를 고르고 먼저 복구 테스트로 확인한다:

```bash
docker compose exec backup /scripts/restore_test.sh /backups/postgres/2026/12/nuni_20261213_023000.dump
```

3. 쓰기를 멈춘다:

```bash
docker compose stop api worker scheduler web
```

4. 복원(NAS 에서 가져온 덤프라면 `backups` 볼륨에 복사한 뒤 sha256 확인):

```bash
docker compose exec backup bash -c 'pg_restore --clean --if-exists --no-owner --no-privileges -d "$PGDATABASE" /backups/postgres/2026/12/nuni_20261213_023000.dump'
```

5. 스키마 최신화 후 재기동, 확인:

```bash
docker compose run --rm migrate
```

```bash
docker compose start api worker scheduler web
```

6. `/api/health`, 관리자 「데이터 정확성」 수동 실행, 「작업」에서 백업 시점 이후 날짜의 수집·분석 작업을 날짜를 지정해 다시 실행한다(스케줄러는 지난 날짜를 소급하지 않는다).

원본 파일만 남아 있는 경우: `storage_objects` 와 파일 경로 규칙(데이터셋·기준일)으로 정제 데이터를 재구성한다(재처리 명령은 아직 없음 — 미완료).

## 4. 자동 복구(장애 내성)

| 상황 | 동작 | 테스트 |
|---|---|---|
| worker 가 작업 중 죽음 | 2시간 넘게 `running` 인 작업을 다음 루프에서 `queued` 로 되돌림(같은 작업 중복 등록 없음) | `test_v10_recovery.py` |
| AI Worker 응답 없음 | lease 만료 시 재대기, `max_attempts`(기본 3) 초과 시 `failed` | 〃 |
| scheduler 재시작·늦은 기동 | 그날 지난 시각의 작업을 1회만 등록, 상태 기록이 사라져도 `dedupe_key` 로 중복 없음 | 〃 |
| DB 장애 | `/api/health` 가 503(오류 상세 미노출) | 〃 |
| NAS 장애 | 원본·백업은 로컬에 남고 다음 실행 때 재전송 | `test_v10_recovery.py`(WebDAV Mock) |

## 5. 복구 테스트 기록

| 일시 | 환경 | 덤프 | 결과 |
|---|---|---|---|
| 2026-12-13 | 개발 컨테이너, PostgreSQL 16, **가짜 데이터** 스모크 DB | 343,715 bytes, 목록 448개 | `--strict` **ok**: 테이블 60개, 행 7,995, 누락 0, 행 수 차이 0, alembic 0015=0015, 약 1초. 임시 DB 삭제 확인 |
| 2026-12-13 | 〃 | 백업 뒤 운영 DB 에 1행 추가 | 기본 `warning`(종료 0) / `--strict` `failed`(종료 1) — 차이 `system_settings:1→0` 보고 |
| 2026-12-13 | 〃 | 덤프 앞 100KB 만 남긴 손상 파일 | sha256 있음: 「sha256 불일치」로 실패 / sha256 없음: `pg_restore` 오류로 실패(모두 종료 1) |
| 매 테스트 실행 | pytest(`test_backup_and_restore_scripts_against_test_db`) | 테스트 DB 실제 덤프 | `pg_dump` 가 있으면 백업 → `--strict` 복원 대조 → 손상 감지까지 자동 확인 |
| — | **운영 서버·실제 NAS** | — | **미실시** |

## 6. 복구 테스트 체크리스트 (운영 첫 배포 후)

- [ ] `backup` 서비스 로그에 첫 백업 완료, 관리자 「저장소」 상태 정상
- [ ] `restore_test.sh --strict` 수동 1회 ok
- [ ] `backup.nas_upload` 후 NAS `finance/backups/postgres/` 에 파일·`.sha256` 존재, NAS 사본을 내려받아 sha256 대조
- [ ] 원본 파일 무작위 100개 해시 대조(`storage_objects.sha256`)
- [ ] 별도 서버에서 NAS 사본으로 전체 복원 리허설, 소요 시간 기록
