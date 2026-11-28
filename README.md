# Compliance RAG — Greek & EU Legislation

A fully local Retrieval-Augmented Generation system over Greek translations of EU
legislation. It ingests the Greek text of EU acts **straight from EUR-Lex** (every
regulation, directive and decision from 1958 to today), stores chunks in **SurrealDB**
(vector + BM25 full-text indexes), retrieves
with a **hybrid search + cross-encoder reranker**, and answers questions through
**pydantic-ai** agents backed by a local **llama.cpp** server. A **FastAPI** backend
streams answers to a **Next.js** frontend, and a CLI-driven **eval harness** measures
retrieval and answer quality.

Nothing leaves your machine: the LLM, embeddings, reranker, and vector store all run
locally. (Building the EUR-Lex corpus downloads public acts from the EU Publications
Office; answering questions makes no outside calls.)

### Two corpora, two databases

SurrealDB holds each corpus in its own database (same `compliance` namespace):

| Database     | Source | Size (measured 2026-11-28) | Used by |
|--------------|--------|------|---------|
| `eurlex`     | EUR-Lex direct: SPARQL metadata + Greek HTML/PDF text, 1958–2026 | 102,665 acts, 610,679 passages | **The app** (backend, UI, MCP) |
| `compliance` | [MultiEURLEX](https://huggingface.co/datasets/nlpaueb/multi_eurlex) (HuggingFace) | 11,000 acts, 52,153 passages | **Evals** (the ground truth was generated from it) |

The Docker backend reads `SURREALDB_DB` (default `eurlex`); the CLI, `ingest` and
evals default to `compliance`. See [Which corpus evals search](#which-corpus-evals-search).

---

## What it does

- **Ask** — natural-language questions about Greek/EU legislation, answered with
  `[celex_id]` citations. If nothing relevant is retrieved, the agent says so rather
  than guessing. The agent sees each passage's act title, date and in-force status,
  and says so when it relies on an act that is no longer in force; the Sources list
  shows the same title and status. **Follow-up questions** work: Ask keeps a
  conversation ("and for buses?", "is it still in force?"), each answer with its own
  searches and sources, until you start a new one. The browser holds the conversation
  and sends earlier turns with each question (`history` on `/api/ask`); the agent reads
  the last 4, each earlier answer capped at 1,500 characters, rewrites the follow-up
  into self-contained Greek searches, and answers only from passages retrieved for
  the new question. Check stays single-document.
- **Check** — paste a policy document; the agent extracts its topics and surfaces the
  closest matching regulation(s) for each. It surfaces relevant law only — it never
  declares a document compliant or non-compliant.
- **Search** — raw hybrid retrieval, no LLM, for inspecting what the index returns.
  Only passages the reranker scores at **0.55 or higher** count. Each document is shown
  **once**, with its official title, whether it is **still in force**, its best passage,
  its relevance as a percentage (e.g. `relevance 92%`) and how many of its passages
  matched, best first, **10 per page**; a query with nothing above the bar gets an
  explicit refusal. Filters: EUROVOC domain, **in force only** (on by default; acts of
  unknown status stay in) and a **year range** by the act's date.
- **Evaluate** — generate ground-truth Q&A from the corpus and score the RAG against
  it with deterministic retrieval metrics, and diff runs against a baseline.

### How retrieval works

1. **Chunking** — documents are split on paragraph boundaries and packed to a
   480-token budget (the embedding model truncates at 512), preserving structure.
2. **Embedding** — `intfloat/multilingual-e5-base` (768-dim), stored in SurrealDB
   with an HNSW index.
3. **Hybrid retrieval** — a vector KNN search and a Greek-analyzer **BM25 full-text**
   search run in parallel and are fused with **Reciprocal Rank Fusion** (RRF). This
   catches both semantic matches and exact tokens (CELEX ids, regulation numbers)
   that pure cosine similarity misses.
4. **Reranking** — a `BAAI/bge-reranker-v2-m3` cross-encoder reorders the fused
   candidates and keeps the top `k`, so the LLM sees fewer, better passages.

---

## Architecture

```
EUR-Lex (SPARQL list + EUROVOC tags, Greek HTML, or PDF text when no HTML)
  └─► local cache (data/eurlex_cache) ─► parse to plain text ─► chunk ─► embed
        └─► SurrealDB db "eurlex": chunk table (HNSW vector + BM25 FTS indexes)

MultiEURLEX (HuggingFace)  ─► same chunk/embed path ─► SurrealDB db "compliance"

Query
  └─► embed query
        ├─► vector KNN  ┐
        └─► BM25 FTS    ┴─► RRF fusion ─► cross-encoder rerank ─► top-k chunks
              └─► pydantic-ai agent (llama.cpp) ─► answer with [celex_id] citations
```

Services (Docker Compose):

| Service     | Image / build            | Port  | Role                                   |
|-------------|--------------------------|-------|----------------------------------------|
| `surrealdb` | `surrealdb/surrealdb`    | 8000* | Vector + full-text store               |
| `llama`     | `llama.cpp:server-cuda`  | 8080* | Local LLM (OpenAI-compatible API, GPU) |
| `backend`   | `backend/Dockerfile`     | 9000  | FastAPI: search / ask / check / labels / health |
| `frontend`  | `frontend/Dockerfile`    | 3000  | Next.js UI                             |
| `ingest`    | `backend/Dockerfile`     | —     | One-shot corpus ingestion (profile)    |

\* Internal-only by default; uncomment their `ports:` in `docker-compose.yml` to reach them from the host.

---

## Project structure

```
config.py                 # environment configuration (all tunables + secrets)
main.py                   # CLI entrypoint (ingest, search, ask, check, eval-*)
models/                   # shared pydantic models: Document, Chunk
agent/
  core/                   # prompts, AgentDeps + search tool, agent factory
  retrieval/              # hybrid search + RRF fusion, cross-encoder reranker
  ingestion/              # MultiEURLEX loader, chunking, embeddings
    eurlex/               # EUR-Lex pipeline: SPARQL listing, Cellar fetch + cache,
                          #   HTML/PDF parsing, EUROVOC level mapping, MultiEURLEX compare
  storage/                # SurrealDB layer (schema, inserts, vector/FTS search)
  eurovoc.py              # resolve EUROVOC concept IDs → Greek/English names
  eurovoc_descriptors.json # bundled level_1/2/3 descriptor lookup
backend/                  # FastAPI app: routes, SSE streaming, schemas
mcp_server/               # MCP server exposing the backend as tools (search/ask/check/labels/health)
evals/                    # pydantic-evals dataset, evaluators, LLM judge, runner
frontend/                 # Next.js UI
scripts/                  # EUR-Lex bulk-load, weekly update (+ systemd timer), compaction
tests/                    # pytest suite (unit + integration + backend)
```

---

## Prerequisites

- **Docker** + **Docker Compose**.
- **NVIDIA GPU** with the [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)
  (llama.cpp runs on CUDA):
  ```bash
  sudo nvidia-ctk runtime configure --runtime=docker
  sudo systemctl restart docker
  docker run --rm --gpus all ubuntu nvidia-smi   # verify the GPU is visible
  ```
- A **GGUF model file** for llama.cpp in a directory on the host. For this Greek/EU
  legal corpus a Greek-specialized model is recommended — e.g.
  [`llama-krikri-8b-instruct-q8_0.gguf`](https://huggingface.co/ilsp/Llama-Krikri-8B-Instruct-GGUF)
  (~8.7 GB, fits a 16 GB GPU at near-lossless Q8_0) — but any GGUF works.
- Free host ports **3000** and **9000** (and 8000/8080 if you expose them).

For local (non-Docker) development you additionally need **Python 3.11+**,
[**uv**](https://docs.astral.sh/uv/), and **Node.js 20+**.

---

## Quick start (Docker — recommended)

### 1. Configure

```bash
cp .env.docker.example .env.docker
```

Edit `.env.docker` and set the paths for your machine:

| Variable              | Required | Description                                                        |
|-----------------------|----------|--------------------------------------------------------------------|
| `LLAMA_MODELS_DIR`    | yes      | Host directory containing your GGUF model(s).                      |
| `LLAMACPP_MODEL_FILE` | yes      | GGUF filename inside that directory.                              |
| `HF_CACHE_DIR`        | yes      | Host HuggingFace cache (reuses downloaded embedding model + data). |
| `HOST_UID` / `HOST_GID` | yes    | User that owns `./data`; SurrealDB runs as this uid. Use `id -u`/`id -g`. |
| `LOGFIRE_TOKEN`       | no       | Send agent traces to Logfire; otherwise they print to backend logs. |
| `RERANKER_MODEL`      | no       | Cross-encoder model (default `BAAI/bge-reranker-v2-m3`).           |
| `RERANKER_DEVICE`     | no       | `cuda` in the Docker backend (fits a 16 GB GPU next to the Q6_K model); `cpu` is the `config.py` default for local runs. |
| `RETRIEVAL_MIN_SCORE` | no       | Search keeps results scoring at least this (default `0.55`, range 0–1). |
| `SEARCH_POOL`         | no       | Candidates reranked per search query, which caps the result count (default `50`). |
| `SURREALDB_DB`        | no       | Database the backend searches (default `eurlex`; `compliance` for the MultiEURLEX corpus). |
| `SURREAL_BLOCK_CACHE_BYTES` | no | SurrealKV block cache (default 4 GiB). Unlimited, it grows to half of RAM during big ingests and starves llama.cpp and the backend. |

### 2. Ingest the corpus

The vector store starts empty and `./data` is not committed, so a first ingest is
**required**. Build the images first (needed after any code change):

```bash
docker compose --env-file .env.docker build backend ingest
```

**Quick start — EUR-Lex, one year.** Enough to try the app; run it from the host with
`uv` (see [Local development](#local-development-without-docker)) against the Compose
SurrealDB. SurrealDB's port isn't published, so use its container IP:

```bash
docker compose --env-file .env.docker up -d surrealdb
export SURREALDB_URL="ws://$(docker inspect build-rag-system-surrealdb-1 \
  --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'):8000/rpc"
export SURREALDB_DB=eurlex
uv run python main.py ingest-eurlex --year 2009          # add --limit 50 for a smoke test
```

`ingest-eurlex` adds or replaces one year's acts and never wipes the table, so years
can be loaded in any order and rerun safely.

**Full EUR-Lex corpus (1958 → today).** Several hours and ~6 GB of cache; every step
is safe to stop and rerun:

```bash
# 1. Download the Greek text of every act into data/eurlex_cache (no DB, no GPU)
uv run python main.py eurlex-download --from 1958
# 2. For acts with no Greek HTML (mostly 1995–2001), fetch and extract the Greek PDF
uv run python main.py eurlex-pdf --from 1958
# 3. Bulk-load without search indexes (keeps SurrealDB memory flat), year by year,
#    with SURREALDB_URL and SURREALDB_DB=eurlex exported as in the quick start
for y in $(seq 1958 "$(date +%Y)"); do
  uv run python main.py ingest-eurlex --year "$y" --no-search-index
done
#    To resume an interrupted load from YEAR (logs to data/eurlex_logs/ingest-full.txt;
#    refuses to run while the search indexes exist): scripts/eurlex_resume.sh YEAR
# 4. Build the full-text and HNSW indexes once, with llama.cpp and the backend stopped
SURREALDB_DB=eurlex uv run python main.py build-search-indexes
```

**Keeping it current.** `eurlex-update` adds acts published since the last run and
refreshes which stored acts are still in force (see [Keeping the corpus
current](#keeping-the-corpus-current)); a weekly timer runs it.

PDF-only acts whose text layer is missing (they would need OCR) are skipped and
counted in the ingest summary. Right after `build-search-indexes` on a large table,
vector search can run 2–5 s for about an hour before settling to ~0.03 s.

**MultiEURLEX (the eval corpus).** Drops and recreates the `compliance` database's
schema, then embeds the dataset:

```bash
# Smoke test: ingest a small sample (~300 docs)
docker compose --env-file .env.docker --profile ingest run --rm ingest

# Or the entire Greek MultiEURLEX corpus (~55k docs)
docker compose --env-file .env.docker --profile ingest run --rm ingest python main.py ingest --all
```

The reranker model (~2 GB) downloads into the mounted HF cache the first time it is
used, not during ingest.

### 3. Run

```bash
docker compose --env-file .env.docker up -d
curl -s localhost:9000/api/health        # {"surrealdb": true, "llamacpp": true}
```

Open **http://localhost:3000**. The first `ask` request pulls and loads the reranker,
so it lags before streaming; later requests are fast.

```bash
docker compose --env-file .env.docker down   # stop everything
```

> After changing any Python code, rebuild the affected image(s) — `backend` serves the
> API and `ingest` runs the pipeline; both use `backend/Dockerfile`:
> `docker compose --env-file .env.docker build backend ingest && docker compose --env-file .env.docker up -d backend`.

---

## CLI

All commands run through `main.py` (inside the container: `docker compose ... exec backend python main.py ...`).

```bash
python main.py init-db [--force]               # create schema + indexes (wipes chunks)
python main.py ingest [--limit N | --all]      # MultiEURLEX corpus (default limit 300; wipes the table)
python main.py stats                           # total chunks + distinct documents

# EUR-Lex (set SURREALDB_DB=eurlex; never wipes the table)
python main.py eurlex-download [--from Y] [--to Y] [--workers 4]   # fill data/eurlex_cache
python main.py eurlex-pdf [--from Y] [--to Y]  # Greek PDF text for acts with no HTML
python main.py ingest-eurlex --year Y [--types RLD] [--limit N] [--no-search-index]
python main.py eurlex-compare --year Y         # EUR-Lex vs MultiEURLEX: coverage, text, labels
python main.py eurlex-update [--years 2] [--no-status]  # add new acts, refresh in-force status

# Index and store maintenance
python main.py drop-search-indexes [--force]   # remove HNSW + FTS indexes, keep chunks
python main.py build-search-indexes            # build missing indexes, one at a time
python main.py copy-db --to-url ws://HOST:8000/rpc  # copy all chunks to another SurrealDB

python main.py search "φορολογία ακινήτων" [--in-force-only] [--year-from Y] [--year-to Y]  # no LLM
python main.py ask "Ποιες είναι οι υποχρεώσεις;"  # agent answer with citations
python main.py check policy.txt                # surface relevant law for a document
python main.py eval-generate --sample 5 --seed 42   # make ground-truth Q&A [--db D]
python main.py eval-run [--no-rerank] [--name N] [--baseline R] [--db D]  # run RAG + judge
python main.py eval-compare REPORT BASELINE    # diff two saved reports
```

Every command works on the database `SURREALDB_DB` names (default `compliance`),
except the eval commands, which take `--db`. `ingest` calls `init-db` internally, so a
standalone `init-db` is only needed to create or wipe the schema without re-embedding.
Use `stats` to confirm the store is populated.

### Keeping the corpus current

`eurlex-update` (run on `SURREALDB_DB=eurlex`) does two things, and is safe to rerun:

1. **New acts.** It re-lists this year and the previous one (EUROVOC tagging lags
   publication, so acts can appear in the listing weeks late), skips every act already
   stored, and downloads, embeds and stores only the rest. Acts EUR-Lex listed before
   their Greek text was published are remembered as missing; once that answer is a day
   old (`--retry-missing-after`), they are asked for again.
2. **In-force status.** It reads the in-force flag of every act from EUR-Lex (one
   status-only SPARQL query per decade, ~1–2 min) and updates stored acts whose status
   changed, e.g. an old act repealed by a new one. An act EUR-Lex returns no flag for
   keeps its stored status.

`scripts/eurlex_update.sh` runs it in the backend image (so it runs the code the app
serves: rebuild `backend` after code changes), embeds on CPU so it never competes with
llama.cpp for GPU memory, and appends to `data/eurlex_logs/update.log`. A run with
nothing new takes ~3–5 minutes.

Run it weekly with a systemd user timer (Mondays 04:00, catching up after the machine
was off):

```bash
scripts/systemd/install.sh            # install + enable the timer
systemctl --user list-timers rag-eurlex-update.timer
journalctl --user -u rag-eurlex-update.service   # last runs
scripts/systemd/install.sh --remove   # uninstall
```

User timers run while you are logged in; to run them otherwise, enable lingering
(`loginctl enable-linger $USER`).

### Store maintenance

Deleted and replaced rows leave dead space in SurrealKV. `scripts/eurlex_rebuild_db.sh`
rewrites the store compactly: it starts a second SurrealDB, `copy-db`s every database
into it (counts checked), swaps the directories (keeping `data/surreal.db.old`) and
rebuilds the search indexes. Stop llama.cpp and the backend first; once searches look
right, `rm -rf data/surreal.db.old`. With `BUILD_INDEXES=0` it stops before the index
build, so `scripts/eurlex_resume.sh` can bulk-load more years first.

---

## Evaluation

The eval harness is built on [pydantic-evals](https://pydantic.dev/docs/ai/evals/evals/)
and is fully local: by default the same llama.cpp model generates ground truth,
answers, and judges.

```bash
# 1. Generate ground truth from ingested documents
python main.py eval-generate --sample 5 --seed 42
#    → writes eval_data/ground_truth.yaml (+ a JSON schema for editor autocomplete);
#      hand-edit it to fix or add cases. A legacy ground_truth.jsonl still loads.

# 2. Run the RAG against it and score each case
python main.py eval-run --name q6-rerank
#    → prints a per-case table and averages; saves eval_data/reports/q6-rerank.json

# 3. Compare against a baseline — another config, or a saved earlier run
python main.py eval-run --name q6-norerank --no-rerank --baseline eval_data/reports/q6-rerank.json
python main.py eval-compare eval_data/reports/q6-rerank.json eval_data/reports/q8-rerank.json

# Run each case N times to see whether a difference is real or run-to-run noise
python main.py eval-run --name q6-rerank-x3 --repeat 3
```

Per case it reports:

| Kind | Name | Source |
|------|------|--------|
| assertion | `retrieval_hit`, `hit@1` | a relevant act (`celex_id` or `also_relevant`) among / first in retrieved sources |
| score | `reciprocal_rank` | 1 / rank of the first relevant act (0 if missed) |
| assertion | `primary_hit` | the case's own `celex_id` among retrieved sources |
| assertion | `greek_queries` | every planner search query is Greek script (the corpus and reranker are Greek-only) |
| score | `factual_correctness`, `completeness`, `citation_quality`, `no_hedging` | LLM judge |
| label | `verdict` | LLM judge (`correct` / `partially_correct` / `incorrect`, notes as reason) |
| metric | `searches`, `requests`, tokens | planner searches; model usage recorded by pydantic-ai |

The retrieval and `greek_queries` checks are deterministic and don't depend on the
local judge's quality — the most reliable numbers to track. Each report stores the
run settings (`rag_model`, `judge_model`, `rerank`, `reranker_device`, …), and the
diff header shows what changed between two runs.

**Comparing RAG models (e.g. Q8_0 vs Q6_K).** llama.cpp serves one model at a time, so
run one, swap `LLAMACPP_MODEL_FILE` and restart `llama`, run the other with
`--baseline` (or diff afterwards with `eval-compare`). Unless `JUDGE_LLAMACPP_URL` /
`JUDGE_LLAMACPP_MODEL` point at a separate, fixed judge server, the judge swaps along
with the RAG model; the comparison then warns that judge scores are not comparable,
and only the deterministic checks should be trusted.

**The EUR-Lex eval set.** `eval_data/ground_truth_eurlex.yaml` holds 11 hand-written
questions (air passengers, car CO2, GMO labelling, professional qualifications, money
laundering, display-screen work, GDPR erasure, working time, consumer withdrawal,
product liability, package travel). Each expected answer is grounded in the stored
text of its act. A case names the act the answer rests on (`celex_id`) and, where
several acts answer it, the others (`also_relevant`: an amending act, a successor or
predecessor). Retrieving any of them counts for `retrieval_hit` / `hit@1` /
`reciprocal_rank`; `primary_hit` reports whether the main act itself was retrieved.
Run it against the full corpus:

```bash
python main.py eval-run --ground-truth eval_data/ground_truth_eurlex.yaml --db eurlex --name eurlex-baseline
```

<a id="which-corpus-evals-search"></a>**Which corpus evals search.** Ground truth is generated from the MultiEURLEX corpus in
the `compliance` database, and saved reports were scored against it, so `eval-generate`
and `eval-run` search `compliance` regardless of `SURREALDB_DB` (the Docker backend searches `eurlex`).
Pass `--db eurlex` to evaluate another database. Each report records the database it
searched, and comparing runs from different databases prints a warning.

**In Docker**, the backend image has no `eval_data` volume, so mount one (as your
user, so files aren't root-owned) and the current source:

```bash
docker compose --env-file .env.docker run --rm --no-deps --user "$(id -u):$(id -g)" \
  -e HOME=/tmp -e USER=eval -v "$PWD/eval_data:/app/eval_data" \
  backend python main.py eval-run --name q6-rerank
```

Rebuild `backend` first if you changed code. The eval container loads its own copy of
the embedder and reranker; add `-e RERANKER_DEVICE=cpu -e CUDA_VISIBLE_DEVICES=` if
the GPU has no headroom next to the running backend.

---

## MCP server

`mcp_server/server.py` exposes the backend as MCP tools (`search_legislation`,
`ask_legislation`, `check_document`, `list_legislation_labels`,
`check_service_health`) so any MCP client — Claude Desktop, Claude Code, etc. —
can query the corpus directly. It's a thin HTTP client of the FastAPI backend
(no model/DB loading in the MCP process), so the backend must already be
running (`docker compose ... up -d` or `uvicorn backend.main:app`).

Register it with Claude Code:

```bash
claude mcp add compliance-rag -- uv --directory /path/to/this/repo run python -m mcp_server.server
```

Or add it manually to a client's MCP config:

```json
{
  "mcpServers": {
    "compliance-rag": {
      "command": "uv",
      "args": ["--directory", "/path/to/this/repo", "run", "python", "-m", "mcp_server.server"]
    }
  }
}
```

If the backend isn't at `http://localhost:9000`, set `COMPLIANCE_RAG_BACKEND_URL`
(as an `env` entry in the MCP config, or in your shell before running it directly).

---

## Local development (without Docker)

You need a running SurrealDB and llama.cpp server reachable via the URLs in your
environment.

```bash
uv sync                                   # install Python dependencies

# Configure via a local .env (see the env vars in config.py); LLAMACPP_MODEL is required.
export LLAMACPP_MODEL=your-model-name

uv run python main.py ingest --limit 100  # ingest a small MultiEURLEX sample
SURREALDB_DB=eurlex uv run python main.py ingest-eurlex --year 2009 --limit 50  # or EUR-Lex
uv run uvicorn backend.main:app --port 9000   # run the API

# Frontend (separate terminal)
cd frontend && npm install && npm run dev # http://localhost:3000
```

Configuration lives in [`config.py`](config.py); every value has an environment-variable
override (`SURREALDB_URL`, `SURREALDB_DB`, `LLAMACPP_URL`, `INGEST_LIMIT`,
`RERANKER_DEVICE`, …). Only `LLAMACPP_MODEL` is mandatory. Locally `SURREALDB_DB`
defaults to `compliance`; set it to `eurlex` to serve the full corpus.

---

## Testing

```bash
uv run pytest                 # unit tests (integration tests are deselected by default)
uv run pytest -m integration  # requires a live SurrealDB at SURREALDB_URL
```

---

## Notes

- **Sources & labels** — EUR-Lex acts come with their title, date and in-force status
  (stored on every chunk; shown in the UI, given to the agent, and filterable in
  Search) and EUROVOC descriptors, mapped to
  the same three levels MultiEURLEX uses (level_1 domains, level_2 microthesauri,
  level_3 concepts) via the EUROVOC hierarchy cached in `data/eurovoc_hierarchy.json`.
  MultiEURLEX rows (`nlpaueb/multi_eurlex`, Greek `el`) carry the labels but no title or
  date. Names resolve through the bundled `agent/eurovoc_descriptors.json`; acts without
  Greek text are skipped. `eurlex-compare` checks the EUR-Lex text cleaning and label
  mapping against MultiEURLEX for the acts both have.
- **`data/` holds everything local**: `surreal.db` (the store), `eurlex_cache/` (gzipped
  downloads, ~6 GB, so reingesting needs no network), `eurlex_logs/`.
- **A schema/chunking change requires a re-ingest.** `ingest` (MultiEURLEX) drops and
  recreates the `chunk` table of its database. `ingest-eurlex` only creates what is
  missing and replaces documents by CELEX id; to re-chunk the EUR-Lex corpus, reingest
  the years (from the cache) and rebuild the indexes.
- **`ask` is single-turn** today.
- If SurrealDB logs `Permission denied` on `./data`, set `HOST_UID`/`HOST_GID` in
  `.env.docker` to your `id -u` / `id -g`.
