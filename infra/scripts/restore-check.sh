#!/usr/bin/env bash
#
# Prove a backup restores. Loads a dump into a SCRATCH database next to the
# live one, compares row counts table by table, then drops the scratch copy.
# The live database is only read, never written.
#
#   ./infra/scripts/restore-check.sh                       # newest ./backups dump
#   ./infra/scripts/restore-check.sh backups/hospitalityos-20261201T030000Z.sql.gz
#   KEEP=1 ./infra/scripts/restore-check.sh ...            # keep the scratch db
#
# Exits non-zero if the restore errors or any table's count differs. Run it
# after the first backup on a new server and then monthly: a backup nobody
# has restored is a guess.
#
# Counts can legitimately drift if guests are chatting between the dump and
# the comparison; run it at a quiet hour, or compare against the dump time.

set -euo pipefail

cd "$(dirname "$0")/../.."

COMPOSE_FILE="${COMPOSE_FILE:-infra/docker/docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
COMPOSE="docker compose -f $COMPOSE_FILE --env-file $ENV_FILE"
[ -f "$ENV_FILE" ] || { echo "error: $ENV_FILE not found" >&2; exit 1; }

FILE="${1:-$(ls -1t ./backups/hospitalityos-*.sql.gz 2>/dev/null | head -1 || true)}"
[ -n "$FILE" ] && [ -f "$FILE" ] || { echo "error: no dump given and none in ./backups" >&2; exit 1; }

DB=$(grep -E '^POSTGRES_DB=' "$ENV_FILE" | cut -d= -f2- || echo hospitalityos)
USER=$(grep -E '^POSTGRES_USER=' "$ENV_FILE" | cut -d= -f2- || echo hospitalityos)
SCRATCH="restore_check_$(date -u +%Y%m%d%H%M%S)"
PSQL="$COMPOSE exec -T postgres psql -U $USER -v ON_ERROR_STOP=1 -q"

cleanup() {
  if [ "${KEEP:-0}" != "1" ]; then
    $PSQL -d "$DB" -c "DROP DATABASE IF EXISTS $SCRATCH" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

echo "==> Restoring $FILE into scratch database $SCRATCH"
$PSQL -d "$DB" -c "CREATE DATABASE $SCRATCH" >/dev/null
started=$(date +%s)
gunzip -c "$FILE" | $PSQL -d "$SCRATCH" >/dev/null
echo "    restored in $(( $(date +%s) - started ))s"

echo "==> Comparing row counts (live vs restored)"
COUNT_SQL="SELECT string_agg(t || '=' || n, ' ' ORDER BY t) FROM (
  SELECT table_name AS t,
         (xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I', table_name), false, true, '')))[1]::text AS n
  FROM information_schema.tables
  WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
) x"
live=$($PSQL -d "$DB" -tAc "$COUNT_SQL")
restored=$($PSQL -d "$SCRATCH" -tAc "$COUNT_SQL")

status=0
printf '    %-24s %10s %10s\n' table live restored
for pair in $live; do
  table=${pair%%=*}; want=${pair#*=}
  got=$(tr ' ' '\n' <<<"$restored" | grep -E "^${table}=" | cut -d= -f2 || true)
  mark=""; [ "$want" = "${got:-missing}" ] || { mark="  <-- MISMATCH"; status=1; }
  printf '    %-24s %10s %10s%s\n' "$table" "$want" "${got:-missing}" "$mark"
done

echo "==> Schema version"
echo "    live:     $($PSQL -d "$DB" -tAc 'SELECT version_num FROM alembic_version')"
echo "    restored: $($PSQL -d "$SCRATCH" -tAc 'SELECT version_num FROM alembic_version')"

if [ "$status" = 0 ]; then
  echo "OK: the dump restores and every table matches."
else
  echo "FAILED: counts differ - see above." >&2
fi
[ "${KEEP:-0}" = "1" ] && echo "Scratch database kept: $SCRATCH"
exit "$status"
