# 백업 및 복구

> v0.1 에서는 절차만 정의했다. 자동화(`backup.*` 작업)와 복구 테스트는 v0.2 이후 진행하며, 복구 테스트를 마치기 전까지는 "백업 완료"로 보고하지 않는다.

## 1. 대상과 주기

| 대상 | 방법 | 주기 | 보관 위치 |
|---|---|---|---|
| PostgreSQL | `pg_dump -Fc` | 매일 02:30 | NAS `finance/backups/postgres/YYYY/MM/` + 서버 외 2차 위치 |
| 원본 스풀 | `nas.sync` (이미 구현) | 매일 02:00 | NAS `finance/raw/` |
| `.env` | 수동, 암호화(age/gpg) | 변경 시 | 오프라인 보관(NAS 평문 저장 금지) |
| NAS | NAS 자체 스냅샷 + 외부 디스크/클라우드 | 주 1회 | NAS 를 유일한 백업으로 두지 않는다 |

## 2. 수동 백업 (현재 가능)

```bash
docker compose exec -T db pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB" > nuni_$(date +%Y%m%d).dump
sha256sum nuni_*.dump > nuni_$(date +%Y%m%d).sha256
```

## 3. 복구

```bash
docker compose stop api worker scheduler
docker compose exec -T db pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists < nuni_YYYYMMDD.dump
docker compose run --rm migrate      # 스키마 최신화
docker compose start api worker scheduler
```

원본 파일만 남아 있는 경우: `storage_objects` 와 파일 경로 규칙(데이터셋·기준일)으로 재처리 스크립트를 실행해 정제 데이터를 재구성한다(v0.2 과제: `reprocess` 명령).

## 4. 복구 테스트 체크리스트

- [ ] 별도 서버/컨테이너에 덤프 복원
- [ ] 행 수·최근 거래일 비교
- [ ] 원본 파일 무작위 100개 해시 대조(`storage_objects.sha256`)
- [ ] 소요 시간 기록
