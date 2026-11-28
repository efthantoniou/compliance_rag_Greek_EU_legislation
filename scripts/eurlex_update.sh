#!/usr/bin/env bash
# Bring the EUR-Lex corpus up to date: add acts published since the last run
# and refresh which stored acts are still in force (main.py eurlex-update).
# Run weekly by the systemd user timer in scripts/systemd/; safe to run by hand
# and to rerun. Extra arguments go to eurlex-update, e.g. --no-status.
#
# Uses the backend image, so it runs the code the app serves: rebuild it after
# code changes (docker compose --env-file .env.docker build backend). Embeds on
# CPU so it never competes with llama.cpp and the backend for GPU memory; a
# week of new acts is a few hundred chunks. Only SurrealDB needs to be up.
set -euo pipefail
cd "$(dirname "$0")/.."

LOG=data/eurlex_logs/update.log
mkdir -p data/eurlex_logs
compose() { docker compose --env-file .env.docker "$@"; }

{
  echo "== eurlex-update $(date -Is)"
  compose up -d surrealdb
  compose run --rm --no-deps -T --user "$(id -u):$(id -g)" \
    -e HOME=/tmp -e USER=rag -e CUDA_VISIBLE_DEVICES= -e SURREALDB_DB="${SURREALDB_DB:-eurlex}" \
    -v "$PWD/data:/app/data" \
    backend python main.py eurlex-update "$@"
  echo "== done $(date -Is)"
} 2>&1 | tee -a "$LOG"
