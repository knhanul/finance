#!/usr/bin/env bash
# PostgreSQL 백업 — docker compose 의 backup 서비스(postgres:16 이미지, DB 와 같은 버전의 pg_dump)에서 실행한다.
#
#   pg_backup.sh            지금 한 번 백업
#   pg_backup.sh --daemon   매일 BACKUP_TIME(기본 02:30, KST)에 백업, 매주 일요일 백업 뒤 복구 테스트
#
# 접속은 libpq 환경변수(PGHOST·PGPORT·PGUSER·PGPASSWORD·PGDATABASE)로 한다. 비밀번호는 출력하지 않는다.
# 결과: $BACKUP_DIR/postgres/YYYY/MM/<db>_YYYYmmdd_HHMMSS.dump (+ .sha256), $BACKUP_DIR/postgres/latest.json
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
BACKUP_TIME="${BACKUP_TIME:-02:30}"
RESTORE_TEST_WEEKDAY="${RESTORE_TEST_WEEKDAY:-7}"   # 1=월 … 7=일, 0 이면 자동 복구 테스트 안 함
HERE="$(cd "$(dirname "$0")" && pwd)"
: "${PGDATABASE:?PGDATABASE 필요}"

log() { echo "[$(date '+%F %T')] $*"; }

json_status() {  # status file size sha toc started duration error
  printf '{"status":"%s","file":"%s","size_bytes":%s,"sha256":"%s","toc_entries":%s,"database":"%s","started_at":"%s","duration_s":%s,"error":%s}\n' \
    "$1" "$2" "${3:-0}" "$4" "${5:-0}" "$PGDATABASE" "$6" "${7:-0}" "$8"
}

backup_once() {
  local started ts dir file tmp t0 size sha toc err
  started="$(date -Iseconds)"; ts="$(date +%Y%m%d_%H%M%S)"; t0=$(date +%s)
  dir="$BACKUP_DIR/postgres/$(date +%Y)/$(date +%m)"; mkdir -p "$dir"
  file="$dir/${PGDATABASE}_${ts}.dump"; tmp="$file.partial"
  log "백업 시작: $PGDATABASE → ${file#"$BACKUP_DIR"/}"
  if ! err=$(pg_dump -Fc --no-owner --no-privileges -f "$tmp" 2>&1); then
    rm -f "$tmp"
    json_status failed "" 0 "" 0 "$started" $(( $(date +%s) - t0 )) "\"pg_dump 실패\"" > "$BACKUP_DIR/postgres/latest.json"
    log "실패: pg_dump ($(echo "$err" | head -c 300))"; return 1
  fi
  # 덤프 목록을 읽을 수 있어야 정상(손상 확인)
  if ! toc=$(pg_restore --list "$tmp" 2>/dev/null | grep -cv '^;'); then
    rm -f "$tmp"
    json_status failed "" 0 "" 0 "$started" $(( $(date +%s) - t0 )) "\"pg_restore --list 실패(손상)\"" > "$BACKUP_DIR/postgres/latest.json"
    log "실패: 덤프 목록을 읽을 수 없음"; return 1
  fi
  mv "$tmp" "$file"
  sha=$(sha256sum "$file" | cut -d' ' -f1); size=$(stat -c %s "$file")
  echo "$sha  $(basename "$file")" > "$file.sha256"
  json_status ok "${file#"$BACKUP_DIR"/}" "$size" "$sha" "$toc" "$started" $(( $(date +%s) - t0 )) null \
    > "$BACKUP_DIR/postgres/latest.json"
  log "완료: ${size} bytes, 목록 ${toc}개, sha256 ${sha:0:12}…"
  # 보관 기간이 지난 로컬 덤프 정리(NAS 사본은 NAS 정책으로 따로 보관)
  find "$BACKUP_DIR/postgres" -type f \( -name '*.dump' -o -name '*.dump.sha256' \) -mtime +"$KEEP_DAYS" -print -delete \
    | sed 's/^/  정리: /' || true
}

if [[ "${1:-}" != "--daemon" ]]; then
  backup_once
  exit $?
fi

log "백업 데몬 시작: 매일 $BACKUP_TIME, 보관 ${KEEP_DAYS}일, 복구 테스트 요일 $RESTORE_TEST_WEEKDAY"
last=""
while true; do
  today=$(date +%F)
  if [[ "$(date +%H:%M)" > "$BACKUP_TIME" || "$(date +%H:%M)" == "$BACKUP_TIME" ]] && [[ "$last" != "$today" ]]; then
    last="$today"
    if backup_once && [[ "$(date +%u)" == "$RESTORE_TEST_WEEKDAY" ]]; then
      latest=$(ls -1t "$BACKUP_DIR"/postgres/*/*/*.dump 2>/dev/null | head -1)
      [[ -n "$latest" ]] && "$HERE/restore_test.sh" "$latest" || log "복구 테스트 실패 또는 덤프 없음"
    fi
  fi
  sleep 60
done
