#!/usr/bin/env bash
# Rewrite the SurrealDB store compactly, then build the search indexes once.
# Stop llama.cpp and the backend first.
#
#   1. start a second SurrealDB on data/surreal.db.new
#   2. copy-db every database's chunks into it (ids and embeddings kept,
#      counts checked); the copy leaves behind the space that deleted and
#      replaced rows hold in the old store
#   3. swap: data/surreal.db -> data/surreal.db.old, .new -> data/surreal.db
#   4. build-search-indexes for every database (full-text, then HNSW);
#      BUILD_INDEXES=0 stops before this, to bulk-load more rows first
#      (scripts/eurlex_resume.sh) and build the indexes once afterwards
#
# The old store is kept; once searches look right: rm -rf data/surreal.db.old
set -euo pipefail
cd "$(dirname "$0")/.."

DATABASES=${DATABASES:-"compliance eurlex eurlex_test"}
BUILD_INDEXES=${BUILD_INDEXES:-1}
CONTAINER=build-rag-system-surrealdb-1
TEMP=rag-surreal-rebuild
compose() { docker compose --env-file .env.docker "$@"; }
ip_of() { docker inspect "$1" --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'; }
wait_ready() { until docker exec "$1" /surreal isready -e http://localhost:8000 >/dev/null 2>&1; do sleep 2; done; }

for dir in data/surreal.db.new data/surreal.db.old; do
  if [[ -e $dir ]]; then echo "$dir exists; move or remove it first." >&2; exit 1; fi
done

compose up -d surrealdb >/dev/null
wait_ready "$CONTAINER"
image=$(docker inspect "$CONTAINER" --format '{{.Config.Image}}')
network=$(docker inspect "$CONTAINER" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}}{{end}}')

echo "Starting $TEMP on data/surreal.db.new"
docker run -d --rm --name "$TEMP" --network "$network" \
  --user "$(id -u):$(id -g)" -v "$PWD/data:/data" \
  -e SURREAL_SURREALKV_BLOCK_CACHE_CAPACITY="${SURREAL_BLOCK_CACHE_BYTES:-4294967296}" \
  "$image" start --user "${SURREALDB_USER:-root}" --pass "${SURREALDB_PASS:-root}" \
  --bind 0.0.0.0:8000 surrealkv:///data/surreal.db.new >/dev/null
trap 'docker stop "$TEMP" >/dev/null 2>&1 || true' EXIT
wait_ready "$TEMP"

source_url="ws://$(ip_of "$CONTAINER"):8000/rpc"
target_url="ws://$(ip_of "$TEMP"):8000/rpc"
for db in $DATABASES; do
  SURREALDB_URL=$source_url SURREALDB_DB=$db uv run python main.py copy-db --to-url "$target_url"
done

echo "Swapping stores"
docker stop -t 300 "$TEMP" >/dev/null   # flushes its memtables; give it time
trap - EXIT
compose stop -t 300 surrealdb >/dev/null
mv data/surreal.db data/surreal.db.old
mv data/surreal.db.new data/surreal.db
compose up -d surrealdb >/dev/null
wait_ready "$CONTAINER"

url="ws://$(ip_of "$CONTAINER"):8000/rpc"
if [[ $BUILD_INDEXES == 0 ]]; then
  du -sh data/surreal.db.old data/surreal.db
  echo "Swapped; no search indexes built. For each of: $DATABASES"
  echo "  SURREALDB_URL=$url SURREALDB_DB=<db> uv run python main.py build-search-indexes"
  exit 0
fi
for db in $DATABASES; do
  echo "Building search indexes of '$db'"
  SURREALDB_URL=$url SURREALDB_DB=$db uv run python main.py build-search-indexes
done

du -sh data/surreal.db.old data/surreal.db
docker stats --no-stream --format 'SurrealDB memory: {{.MemUsage}}' "$CONTAINER"
echo "Done. Check a few searches, then: rm -rf data/surreal.db.old"
