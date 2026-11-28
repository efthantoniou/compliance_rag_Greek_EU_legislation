#!/usr/bin/env bash
# Finish the EUR-Lex ingest without the HNSW and full-text indexes, so
# SurrealDB's memory stays flat instead of growing by several GiB a year.
#
#   scripts/eurlex_resume.sh [FROM] [TO]      (default 2014 .. this year)
#
# Run on the compacted store that `BUILD_INDEXES=0 scripts/eurlex_rebuild_db.sh`
# leaves behind (no search indexes yet); refuses to run while the target
# database still has them, since every insert would update them. Ingests each
# year with --no-search-index, appending one line per year to
# data/eurlex_logs/ingest-full.txt. Safe to stop and rerun: ingest-eurlex
# replaces a year's documents, never duplicates. Afterwards, build the indexes:
#   SURREALDB_DB=eurlex uv run python main.py build-search-indexes
# Stop llama.cpp and the backend first; only SurrealDB needs to be up.
#
# Not done with drop-search-indexes: removing a 380k-row HNSW index is one huge
# transaction that outlasts the client's websocket keepalive and gets cancelled.
set -uo pipefail
cd "$(dirname "$0")/.."

FROM=${1:-2014}
TO=${2:-$(date +%Y)}
LOG=data/eurlex_logs/ingest-full.txt
CONTAINER=build-rag-system-surrealdb-1

docker compose --env-file .env.docker up -d surrealdb >/dev/null
ip=$(docker inspect "$CONTAINER" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}')
export SURREALDB_URL="ws://$ip:8000/rpc"
export SURREALDB_DB=${SURREALDB_DB:-eurlex}
until docker exec "$CONTAINER" /surreal isready -e http://localhost:8000 >/dev/null 2>&1; do sleep 2; done

indexes=$(uv run python -c "
from config import load_config
from agent.storage.surreal import SEARCH_INDEXES, _run_query
info = _run_query(load_config(), 'INFO FOR TABLE chunk;') or {}
print(' '.join(n for n in SEARCH_INDEXES if n in info.get('indexes', {})))
" 2>/dev/null) || { echo "Cannot reach '$SURREALDB_DB' at $SURREALDB_URL" >&2; exit 1; }
if [[ -n $indexes ]]; then
  echo "'$SURREALDB_DB' still has search indexes ($indexes); run" >&2
  echo "BUILD_INDEXES=0 scripts/eurlex_rebuild_db.sh first." >&2
  exit 1
fi
echo "== resume $FROM-$TO without search indexes ($(date -Is))" >> "$LOG"

failed=()
for year in $(seq "$FROM" "$TO"); do
  started=$SECONDS
  out=$(uv run python main.py ingest-eurlex --year "$year" --no-search-index 2>&1)
  rc=$?
  mem=$(docker stats --no-stream --format '{{.MemUsage}}' "$CONTAINER" | cut -d/ -f1 | xargs)
  summary=$(grep -E "^(Listed|  [0-9]+ (of them|PDF-only)|Ingest complete)" <<<"$out" | tr '\n' ' ')
  if [[ $rc -eq 0 ]]; then
    line="YEAR $year OK ($((SECONDS - started))s, surreal $mem): $summary"
  else
    line="YEAR $year FAIL ($((SECONDS - started))s, surreal $mem, exit $rc): $(tail -3 <<<"$out" | tr '\n' ' ')"
    failed+=("$year")
  fi
  echo "$line" | tee -a "$LOG"
done

if [[ ${#failed[@]} -gt 0 ]]; then
  echo "Failed years: ${failed[*]} — rerun: scripts/eurlex_resume.sh <year> <year>" | tee -a "$LOG"
  exit 1
fi
echo "== resume done ($(date -Is)); next: build-search-indexes" | tee -a "$LOG"
