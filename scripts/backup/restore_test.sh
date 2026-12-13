#!/usr/bin/env bash
# 복구 테스트: 덤프를 임시 DB(<db>_restore_check)에 실제로 복원하고, 운영 DB 와 테이블별 행 수를 비교한다.
#
#   restore_test.sh <dump 파일> [--strict] [--keep]
#
# - 운영 DB 는 읽기만 한다(행 수 집계). 임시 DB 는 끝나면 지운다(--keep 이면 남김).
# - 백업 이후 운영 DB 에 쓰기가 있었다면 행 수가 조금 다를 수 있어 기본은 '경고'로만 표시한다.
#   --strict 이면 차이가 있을 때 실패(조용한 시간대의 점검·이 스크립트의 테스트용).
# 결과: $BACKUP_DIR/postgres/restore_check.json, 종료 코드 0(성공·경고) / 1(복원 실패·테이블 누락·strict 차이)
set -euo pipefail

DUMP="${1:?덤프 파일 경로 필요}"; shift || true
STRICT=0; KEEP=0
for a in "$@"; do case "$a" in --strict) STRICT=1 ;; --keep) KEEP=1 ;; esac; done
BACKUP_DIR="${BACKUP_DIR:-/backups}"
: "${PGDATABASE:?PGDATABASE 필요}"
LIVE="$PGDATABASE"; TARGET="${RESTORE_DATABASE:-${LIVE}_restore_check}"
[[ "$TARGET" != "$LIVE" ]] || { echo "복원 대상이 운영 DB 와 같습니다: 중단"; exit 1; }
log() { echo "[$(date '+%F %T')] $*"; }
OUT="$BACKUP_DIR/postgres/restore_check.json"; mkdir -p "$(dirname "$OUT")"
started="$(date -Iseconds)"; t0=$(date +%s)

fail() {
  printf '{"status":"failed","dump":"%s","started_at":"%s","duration_s":%s,"error":"%s"}\n' \
    "${DUMP#"$BACKUP_DIR"/}" "$started" $(( $(date +%s) - t0 )) "$1" > "$OUT"
  log "실패: $1"
  [[ $KEEP == 1 ]] || dropdb --if-exists "$TARGET" >/dev/null 2>&1 || true
  exit 1
}

# 체크섬 확인(있으면)
if [[ -f "$DUMP.sha256" ]]; then
  (cd "$(dirname "$DUMP")" && sha256sum -c --status "$(basename "$DUMP").sha256") || fail "sha256 불일치"
fi
log "복원: ${DUMP#"$BACKUP_DIR"/} → $TARGET"
dropdb --if-exists "$TARGET" >/dev/null 2>&1 || true
createdb "$TARGET" || fail "임시 DB 생성 실패"
if ! err=$(pg_restore --no-owner --no-privileges --exit-on-error -d "$TARGET" "$DUMP" 2>&1); then
  fail "pg_restore 오류: $(echo "$err" | head -1 | tr '"' "'")"
fi

COUNT_SQL="select string_agg(format('%s=%s', c.relname,
  (xpath('/row/n/text()', query_to_xml(format('select count(*) as n from %I.%I', n.nspname, c.relname), false, true, '')))[1]::text),
  ',' order by c.relname)
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where c.relkind = 'r' and n.nspname = 'public'"
live=$(psql -X -At -d "$LIVE" -c "$COUNT_SQL")
rest=$(psql -X -At -d "$TARGET" -c "$COUNT_SQL")
ver_live=$(psql -X -At -d "$LIVE" -c "select version_num from alembic_version" 2>/dev/null || echo "")
ver_rest=$(psql -X -At -d "$TARGET" -c "select version_num from alembic_version" 2>/dev/null || echo "")

declare -A L R
IFS=',' read -ra a <<< "$live"; for kv in "${a[@]}"; do L[${kv%%=*}]=${kv#*=}; done
IFS=',' read -ra b <<< "$rest"; for kv in "${b[@]}"; do R[${kv%%=*}]=${kv#*=}; done
missing=(); diffs=(); total=0
for t in "${!L[@]}"; do
  if [[ -z "${R[$t]+x}" ]]; then missing+=("$t"); continue; fi
  total=$(( total + R[$t] ))
  [[ "${L[$t]}" == "${R[$t]}" ]] || diffs+=("$t:${L[$t]}→${R[$t]}")
done
status=ok
(( ${#diffs[@]} == 0 )) || status=warning
[[ "$ver_live" == "$ver_rest" ]] || status=warning
(( ${#missing[@]} == 0 )) || status=failed
(( STRICT == 0 || ${#diffs[@]} == 0 )) || status=failed

join() { local IFS=','; echo "$*"; }
q() { local out="" x; for x in "$@"; do out+="${out:+,}\"$x\""; done; echo "[$out]"; }
printf '{"status":"%s","dump":"%s","database":"%s","tables":%s,"rows":%s,"alembic_live":"%s","alembic_restored":"%s","missing_tables":%s,"count_diffs":%s,"started_at":"%s","duration_s":%s}\n' \
  "$status" "${DUMP#"$BACKUP_DIR"/}" "$LIVE" "${#R[@]}" "$total" "$ver_live" "$ver_rest" "$(q "${missing[@]}")" \
  "$(q "${diffs[@]}")" "$started" $(( $(date +%s) - t0 )) > "$OUT"
[[ $KEEP == 1 ]] || dropdb --if-exists "$TARGET"
log "복구 테스트 $status: 테이블 ${#R[@]}개, 행 $total, 누락 ${#missing[@]}, 행 수 차이 ${#diffs[@]} $(join "${diffs[@]:0:5}"), 소요 $(( $(date +%s) - t0 ))초"
[[ $status != failed ]]
