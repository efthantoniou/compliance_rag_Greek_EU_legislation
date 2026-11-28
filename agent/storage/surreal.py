import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from surrealdb import Surreal

from config import Config
from models import Chunk

TABLE = "chunk"
EMBEDDING_DIM = 768

_local = threading.local()


def _connect(config: Config) -> Surreal:
    db = Surreal(config.surrealdb_url)
    db.signin({"username": config.surrealdb_user, "password": config.surrealdb_pass})
    db.use(config.surrealdb_ns, config.surrealdb_db)
    return db


def get_db(config: Config) -> Surreal:
    connections = getattr(_local, "connections", None)
    if connections is None:
        connections = _local.connections = {}
    db = connections.get(config)
    if db is None:
        db = connections[config] = _connect(config)
    return db


def close_connections() -> None:
    connections = getattr(_local, "connections", None) or {}
    for db in connections.values():
        try:
            db.close()
        except Exception:
            pass
    _local.connections = {}


def _run_query(config: Config, sql: str, query_vars: dict | None = None):
    # WebSocket connections go stale (server restart, idle timeout);
    # reconnect once before giving up.
    try:
        return get_db(config).query(sql, query_vars)
    except Exception:
        close_connections()
        return get_db(config).query(sql, query_vars)


def reset_schema(config: Config) -> None:
    _run_query(config, f"REMOVE TABLE IF EXISTS {TABLE};")
    _define_schema(config)


def ensure_schema(config: Config, search_indexes: bool = True) -> None:
    """Create whatever part of the schema is missing, keeping existing rows.
    Re-runnable, so incremental (EUR-Lex) ingests never wipe the table.

    search_indexes=False leaves out the HNSW and full-text indexes: bulk loads
    then skip the per-row index updates that push SurrealDB past 12 GiB, and
    build_search_indexes builds both once at the end."""
    _define_schema(config, if_not_exists=True, search_indexes=search_indexes)


def _define_schema(
    config: Config, if_not_exists: bool = False, search_indexes: bool = True
) -> None:
    ine = " IF NOT EXISTS" if if_not_exists else ""
    _run_query(config, f"DEFINE TABLE{ine} {TABLE} SCHEMAFULL;")
    for name, kind in (
        ("text", "string"),
        ("celex_id", "string"),
        ("labels", "array<string>"),
        ("labels_l2", "array<string>"),
        ("labels_l3", "array<string>"),
        ("chunk_index", "int"),
        ("embedding", "array<float>"),
        ("title", "option<string>"),
        ("date", "option<string>"),
        ("in_force", "option<bool>"),
    ):
        _run_query(config, f"DEFINE FIELD{ine} {name} ON {TABLE} TYPE {kind};")
    # Lets replace_documents delete a document's chunks without a table scan.
    _run_query(config, f"DEFINE INDEX{ine} chunk_celex_idx ON {TABLE} FIELDS celex_id;")
    _run_query(
        config,
        f"DEFINE ANALYZER{' IF NOT EXISTS' if if_not_exists else ' OVERWRITE'} greek_text "
        "TOKENIZERS class FILTERS lowercase, snowball(greek);",
    )
    if search_indexes:
        for name in SEARCH_INDEXES:
            _run_query(config, _search_index_sql(name, ine))


# Built in this order by build_search_indexes: full-text first, then the HNSW
# index, the heaviest in memory, alone.
SEARCH_INDEXES = ("chunk_text_fts", "chunk_embedding_idx")


def _search_index_sql(name: str, ine: str, concurrently: bool = False) -> str:
    fields = {
        "chunk_text_fts": "FIELDS text FULLTEXT ANALYZER greek_text BM25",
        "chunk_embedding_idx": (
            f"FIELDS embedding HNSW DIMENSION {EMBEDDING_DIM} TYPE F32"
        ),
    }[name]
    suffix = " CONCURRENTLY" if concurrently else ""
    return f"DEFINE INDEX{ine} {name} ON {TABLE} {fields}{suffix};"


def drop_search_indexes(config: Config) -> None:
    """Remove the HNSW and full-text indexes, keeping every row (and the
    celex_id index). Rebuild them with build_search_indexes."""
    for name in SEARCH_INDEXES:
        _run_query(config, f"REMOVE INDEX IF EXISTS {name} ON {TABLE};")


def build_search_indexes(
    config: Config,
    on_progress: Callable[[str, dict], None] | None = None,
    poll_seconds: float = 30.0,
) -> None:
    """Build each missing search index over the rows already stored, one at a
    time, waiting for each to finish. CONCURRENTLY runs the build in the
    background so no single query has to outlast it; INFO FOR INDEX reports
    progress. An index that already exists is left as it is."""
    for name in SEARCH_INDEXES:
        _run_query(config, _search_index_sql(name, " IF NOT EXISTS", concurrently=True))
        while True:
            info = _run_query(config, f"INFO FOR INDEX {name} ON {TABLE};") or {}
            building = info.get("building") or {"status": "ready"}
            if on_progress is not None:
                on_progress(name, building)
            status = building.get("status")
            if status == "ready":
                break
            if status == "error":
                raise RuntimeError(f"Building index {name} failed: {building}")
            time.sleep(poll_seconds)


_INSERT_BATCH_SIZE = 200

# Columns every chunk read returns (everything except the embedding).
_CHUNK_FIELDS = (
    "text, celex_id, labels, labels_l2, labels_l3, chunk_index, title, date, in_force"
)


def insert_chunks(config: Config, chunks: list[Chunk], embeddings: list[list[float]]) -> None:
    rows = [
        {
            "text": chunk.text,
            "celex_id": chunk.celex_id,
            "labels": chunk.labels,
            "labels_l2": chunk.labels_l2,
            "labels_l3": chunk.labels_l3,
            "chunk_index": chunk.chunk_index,
            "embedding": embedding,
            # Optional metadata is left out when unknown: the fields are
            # option<...>, which accepts a missing value but not NULL.
            **{
                k: v
                for k, v in (
                    ("title", chunk.title or None),
                    ("date", chunk.date),
                    ("in_force", chunk.in_force),
                )
                if v is not None
            },
        }
        for chunk, embedding in zip(chunks, embeddings)
    ]
    insert_rows(config, rows)


def replace_documents(
    config: Config, chunks: list[Chunk], embeddings: list[list[float]]
) -> None:
    """Insert chunks, first deleting any already stored for the same documents,
    so re-ingesting a document replaces it instead of duplicating it."""
    celex_ids = sorted({chunk.celex_id for chunk in chunks})
    if celex_ids:
        _run_query(config, f"DELETE {TABLE} WHERE celex_id IN $ids;", {"ids": celex_ids})
    insert_chunks(config, chunks, embeddings)


def iter_chunk_rows(config: Config, page_size: int = 2000) -> Iterator[list[dict]]:
    """Every stored chunk row, ids and embeddings included, a page at a time in
    id order. Pages by id, not START, so a page never re-reads skipped rows."""
    last = None
    while True:
        if last is None:
            sql = f"SELECT * FROM {TABLE} ORDER BY id LIMIT {int(page_size)};"
        else:
            sql = f"SELECT * FROM {TABLE} WHERE id > $last ORDER BY id LIMIT {int(page_size)};"
        rows = _run_query(config, sql, None if last is None else {"last": last})
        if not rows:
            return
        yield rows
        last = rows[-1]["id"]


def insert_rows(config: Config, rows: list[dict]) -> None:
    """Insert rows as read by iter_chunk_rows, keeping their ids."""
    db = get_db(config)
    for i in range(0, len(rows), _INSERT_BATCH_SIZE):
        db.insert(TABLE, rows[i : i + _INSERT_BATCH_SIZE])


def count_chunks(config: Config) -> int:
    rows = _run_query(config, f"SELECT count() FROM {TABLE} GROUP ALL;")
    return rows[0]["count"] if rows else 0


def list_celex_ids(config: Config) -> list[str]:
    rows = _run_query(config, f"SELECT celex_id FROM {TABLE} GROUP BY celex_id;")
    return sorted(row["celex_id"] for row in rows)


def act_statuses(config: Config) -> dict[str, bool | None]:
    """celex_id -> stored in-force flag, one row per act (its first chunk)."""
    rows = _run_query(config, f"SELECT celex_id, in_force FROM {TABLE} WHERE chunk_index = 0;")
    return {row["celex_id"]: row.get("in_force") for row in rows}


_UPDATE_BATCH_SIZE = 500


def set_in_force(config: Config, celex_ids: list[str], value: bool) -> None:
    """Set the in-force flag on every chunk of the given acts."""
    for i in range(0, len(celex_ids), _UPDATE_BATCH_SIZE):
        _run_query(
            config,
            f"UPDATE {TABLE} SET in_force = $value WHERE celex_id IN $ids;",
            {"value": value, "ids": celex_ids[i : i + _UPDATE_BATCH_SIZE]},
        )


def chunks_by_celex(config: Config, celex_id: str, limit: int = 20) -> list[dict]:
    sql = (
        f"SELECT {_CHUNK_FIELDS} FROM {TABLE} "
        f"WHERE celex_id = $celex_id ORDER BY chunk_index LIMIT {int(limit)};"
    )
    return _run_query(config, sql, {"celex_id": celex_id})


@dataclass(frozen=True)
class SearchFilters:
    """Restrictions applied inside both the vector and the full-text query."""

    label: str | None = None  # EUROVOC level_1 domain id
    # Drop acts known to be repealed or expired. Acts whose status is unknown
    # (MultiEURLEX rows, a few EUR-Lex ones) stay in.
    in_force_only: bool = False
    year_from: int | None = None  # by the act's date, inclusive
    year_to: int | None = None


def _filter_sql(filters: SearchFilters | None) -> tuple[str, dict]:
    """` AND ...` conditions and their query variables. Dates are ISO strings,
    so a year range is a string range; rows without a date fall outside it."""
    if filters is None:
        return "", {}
    sql, query_vars = "", {}
    if filters.label is not None:
        sql += " AND $label IN labels"
        query_vars["label"] = filters.label
    if filters.in_force_only:
        sql += " AND in_force != false"
    if filters.year_from is not None:
        sql += " AND date >= $date_from"
        query_vars["date_from"] = f"{filters.year_from:04d}-01-01"
    if filters.year_to is not None:
        sql += " AND date <= $date_to"
        query_vars["date_to"] = f"{filters.year_to:04d}-12-31"
    return sql, query_vars


def fts_search(
    config: Config,
    query_text: str,
    top_k: int,
    filters: SearchFilters | None = None,
) -> list[dict]:
    conditions, filter_vars = _filter_sql(filters)
    where = "text @1@ $q" + conditions
    query_vars: dict = {"q": query_text, **filter_vars}
    sql = (
        f"SELECT id, {_CHUNK_FIELDS}, "
        f"search::score(1) AS score "
        f"FROM {TABLE} WHERE {where} ORDER BY score DESC LIMIT {int(top_k)};"
    )
    return _run_query(config, sql, query_vars)


# Search breadth (candidate list size) of an HNSW query; raised to k when k is larger.
_HNSW_EF = 40


def vector_search(
    config: Config,
    query_embedding: list[float],
    top_k: int,
    filters: SearchFilters | None = None,
) -> list[dict]:
    # HNSW returns at most ef neighbours: keep ef >= k or results get capped.
    ef = max(_HNSW_EF, int(top_k))
    conditions, filter_vars = _filter_sql(filters)
    where = f"embedding <|{int(top_k)},{ef}|> $vec" + conditions
    query_vars: dict = {"vec": query_embedding, **filter_vars}
    sql = (
        f"SELECT id, {_CHUNK_FIELDS}, "
        f"vector::distance::knn() AS distance "
        f"FROM {TABLE} WHERE {where} ORDER BY distance;"
    )
    return _run_query(config, sql, query_vars)
