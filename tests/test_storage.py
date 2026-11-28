from unittest.mock import MagicMock, patch

import pytest

from config import Config
from models import Chunk
from agent.storage.surreal import (
    _run_query,
    chunks_by_celex,
    close_connections,
    count_chunks,
    build_search_indexes,
    drop_search_indexes,
    ensure_schema,
    fts_search,
    get_db,
    insert_chunks,
    iter_chunk_rows,
    list_celex_ids,
    replace_documents,
    reset_schema,
    SearchFilters,
    vector_search,
)


def _fake_config() -> Config:
    return Config(
        surrealdb_url="ws://localhost:8000/rpc",
        surrealdb_user="root",
        surrealdb_pass="root",
        surrealdb_ns="compliance",
        surrealdb_db="compliance",
        llamacpp_url="http://localhost:8080/v1",
        llamacpp_model="test-model",
        ingest_limit=2,
    )


@pytest.fixture(autouse=True)
def _clean_connections():
    close_connections()
    yield
    close_connections()


def test_get_db_reuses_connection_for_same_config():
    config = _fake_config()
    with patch("agent.storage.surreal._connect", return_value=MagicMock()) as mock_connect:
        first = get_db(config)
        second = get_db(config)

    assert first is second
    mock_connect.assert_called_once_with(config)


def test_run_query_reconnects_once_on_failure():
    config = _fake_config()
    bad = MagicMock()
    bad.query.side_effect = RuntimeError("websocket closed")
    good = MagicMock()
    good.query.return_value = [{"ok": True}]

    with patch("agent.storage.surreal._connect", side_effect=[bad, good]):
        result = _run_query(config, "SELECT 1;", {})

    assert result == [{"ok": True}]
    bad.query.assert_called_once()
    good.query.assert_called_once()


def test_insert_chunks_batches_rows():
    config = _fake_config()
    chunks = [
        Chunk(text=f"t{i}", celex_id="A", labels=["100149"], chunk_index=i)
        for i in range(450)
    ]
    embeddings = [[0.0, 0.1]] * 450
    fake_db = MagicMock()

    with patch("agent.storage.surreal._connect", return_value=fake_db):
        insert_chunks(config, chunks, embeddings)

    assert fake_db.insert.call_count == 3  # 200 + 200 + 50
    first_table, first_batch = fake_db.insert.call_args_list[0].args
    assert first_table == "chunk"
    assert len(first_batch) == 200
    assert first_batch[0] == {
        "text": "t0",
        "celex_id": "A",
        "labels": ["100149"],
        "labels_l2": [],
        "labels_l3": [],
        "chunk_index": 0,
        "embedding": [0.0, 0.1],
    }


def test_list_celex_ids_returns_sorted_ids():
    config = _fake_config()
    rows = [{"celex_id": "B2"}, {"celex_id": "A1"}]
    with patch("agent.storage.surreal._run_query", return_value=rows) as mock_query:
        result = list_celex_ids(config)

    assert result == ["A1", "B2"]
    assert "GROUP BY celex_id" in mock_query.call_args.args[1]


def test_chunks_by_celex_orders_by_chunk_index():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query", return_value=[]) as mock_query:
        chunks_by_celex(config, "A1", limit=5)

    sql = mock_query.call_args.args[1]
    assert "ORDER BY chunk_index" in sql
    assert "LIMIT 5" in sql
    assert mock_query.call_args.args[2] == {"celex_id": "A1"}


def test_count_chunks_returns_count_field():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query", return_value=[{"count": 42}]) as mock_query:
        result = count_chunks(config)

    assert result == 42
    sql = mock_query.call_args.args[1]
    assert "count()" in sql
    assert "GROUP ALL" in sql


def test_count_chunks_empty_table_returns_zero():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query", return_value=[]):
        assert count_chunks(config) == 0


def test_fts_search_uses_search_score_and_limit():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query", return_value=[]) as mock_query:
        fts_search(config, "φορολογία ακινήτων", top_k=7)

    sql = mock_query.call_args.args[1]
    assert "@1@ $q" in sql
    assert "search::score(1)" in sql
    assert "LIMIT 7" in sql
    assert mock_query.call_args.args[2] == {"q": "φορολογία ακινήτων"}


def test_insert_chunks_writes_known_metadata_only():
    config = _fake_config()
    chunks = [
        Chunk(text="t", celex_id="A", labels=[], title="Τίτλος", date="2024-06-13", in_force=False),
        Chunk(text="u", celex_id="B", labels=[]),
    ]
    fake_db = MagicMock()

    with patch("agent.storage.surreal._connect", return_value=fake_db):
        insert_chunks(config, chunks, [[0.0], [0.0]])

    first, second = fake_db.insert.call_args.args[1]
    assert (first["title"], first["date"], first["in_force"]) == ("Τίτλος", "2024-06-13", False)
    # option<...> fields reject NULL, so unknown metadata is omitted, not None.
    assert not {"title", "date", "in_force"} & second.keys()


def test_replace_documents_deletes_existing_chunks_then_inserts():
    config = _fake_config()
    chunks = [
        Chunk(text="t", celex_id="B", labels=[], chunk_index=0),
        Chunk(text="u", celex_id="A", labels=[], chunk_index=0),
        Chunk(text="v", celex_id="B", labels=[], chunk_index=1),
    ]
    calls = []
    with patch("agent.storage.surreal._run_query",
               side_effect=lambda *a: calls.append(("query", a))), \
         patch("agent.storage.surreal.insert_chunks",
               side_effect=lambda *a: calls.append(("insert", a))):
        replace_documents(config, chunks, [[0.0]] * 3)

    (kind, (_, sql, query_vars)), (next_kind, _) = calls
    assert kind == "query" and next_kind == "insert"
    assert sql.startswith("DELETE chunk WHERE celex_id IN $ids")
    assert query_vars == {"ids": ["A", "B"]}


def test_ensure_schema_never_removes_and_only_defines_missing():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query") as mock_query:
        ensure_schema(config)

    statements = [c.args[1] for c in mock_query.call_args_list]
    assert not any("REMOVE" in s for s in statements)
    assert all("IF NOT EXISTS" in s for s in statements)
    assert any("chunk_celex_idx" in s for s in statements)
    assert any("DEFINE FIELD IF NOT EXISTS in_force" in s for s in statements)


def test_reset_schema_removes_table_then_defines_it():
    config = _fake_config()
    with patch("agent.storage.surreal._run_query") as mock_query:
        reset_schema(config)

    statements = [c.args[1] for c in mock_query.call_args_list]
    assert statements[0] == "REMOVE TABLE IF EXISTS chunk;"
    assert "DEFINE TABLE chunk SCHEMAFULL;" in statements
    assert any("ANALYZER OVERWRITE greek_text" in s for s in statements)


def test_vector_index_stores_32_bit_floats():
    from agent.storage.surreal import ensure_schema

    with patch("agent.storage.surreal._run_query") as mock_run:
        ensure_schema(_fake_config())

    [hnsw] = [c.args[1] for c in mock_run.call_args_list if "HNSW" in c.args[1]]
    # The default (F64) doubles index memory for no gain with these embeddings.
    assert "TYPE F32" in hnsw


def test_ensure_schema_can_leave_out_search_indexes():
    with patch("agent.storage.surreal._run_query") as mock_query:
        ensure_schema(_fake_config(), search_indexes=False)

    statements = [c.args[1] for c in mock_query.call_args_list]
    assert not any("HNSW" in s or "FULLTEXT" in s for s in statements)
    # The celex_id index stays: replace_documents needs it.
    assert any("chunk_celex_idx" in s for s in statements)


def test_drop_search_indexes_removes_only_hnsw_and_fulltext():
    with patch("agent.storage.surreal._run_query") as mock_query:
        drop_search_indexes(_fake_config())

    statements = [c.args[1] for c in mock_query.call_args_list]
    assert statements == [
        "REMOVE INDEX IF EXISTS chunk_text_fts ON chunk;",
        "REMOVE INDEX IF EXISTS chunk_embedding_idx ON chunk;",
    ]


def test_build_search_indexes_builds_fulltext_then_hnsw_waiting_for_each():
    statuses = iter([
        {"building": {"status": "indexing", "initial": 10}},
        {"building": {"status": "ready"}},
        {},  # an index built without CONCURRENTLY reports no build state
    ])
    seen = []

    def fake_query(config, sql, query_vars=None):
        seen.append(sql)
        return next(statuses) if sql.startswith("INFO") else None

    with patch("agent.storage.surreal._run_query", side_effect=fake_query), \
         patch("agent.storage.surreal.time.sleep") as mock_sleep:
        build_search_indexes(_fake_config(), poll_seconds=5)

    defines = [s for s in seen if s.startswith("DEFINE")]
    assert "chunk_text_fts" in defines[0] and "HNSW" in defines[1]
    assert all("IF NOT EXISTS" in s and s.endswith("CONCURRENTLY;") for s in defines)
    mock_sleep.assert_called_once_with(5)


def test_build_search_indexes_raises_on_build_error():
    def fake_query(config, sql, query_vars=None):
        return {"building": {"status": "error", "error": "boom"}} if sql.startswith("INFO") else None

    with patch("agent.storage.surreal._run_query", side_effect=fake_query), \
         pytest.raises(RuntimeError, match="chunk_text_fts"):
        build_search_indexes(_fake_config())


def test_iter_chunk_rows_pages_by_last_id():
    pages = iter([[{"id": "chunk:a"}, {"id": "chunk:b"}], [{"id": "chunk:c"}], []])
    calls = []

    def fake_query(config, sql, query_vars=None):
        calls.append((sql, query_vars))
        return next(pages)

    with patch("agent.storage.surreal._run_query", side_effect=fake_query):
        got = list(iter_chunk_rows(_fake_config(), page_size=2))

    assert [len(p) for p in got] == [2, 1]
    assert calls[0][1] is None and "WHERE" not in calls[0][0]
    assert calls[1][1] == {"last": "chunk:b"} and "id > $last" in calls[1][0]
    assert calls[2][1] == {"last": "chunk:c"}


@pytest.mark.parametrize("top_k, expected", [(10, "<|10,40|>"), (50, "<|50,50|>"), (200, "<|200,200|>")])
def test_vector_search_ef_is_never_below_top_k(top_k, expected):
    # HNSW returns at most ef neighbours, so ef < k silently caps the results
    # (search_pool=50 used to get only 40 candidates back).
    with patch("agent.storage.surreal._run_query") as mock_query:
        vector_search(_fake_config(), [0.0], top_k=top_k)

    sql = mock_query.call_args.args[1]
    assert f"embedding {expected} $vec" in sql


_FILTERED = SearchFilters(label="100149", in_force_only=True, year_from=2000, year_to=2010)


@pytest.mark.parametrize("search_fn,arg", [(fts_search, "φόροι"), (vector_search, [0.0])])
def test_search_applies_label_in_force_and_year_filters(search_fn, arg):
    with patch("agent.storage.surreal._run_query", return_value=[]) as mock_query:
        search_fn(_fake_config(), arg, top_k=5, filters=_FILTERED)

    sql, query_vars = mock_query.call_args.args[1], mock_query.call_args.args[2]
    assert "$label IN labels" in sql
    # An act whose status is unknown stays in: only acts known to be repealed go.
    assert "in_force != false" in sql
    assert "date >= $date_from" in sql and "date <= $date_to" in sql
    assert query_vars["label"] == "100149"
    assert query_vars["date_from"] == "2000-01-01"
    assert query_vars["date_to"] == "2010-12-31"


@pytest.mark.parametrize("search_fn,arg", [(fts_search, "φόροι"), (vector_search, [0.0])])
def test_search_without_filters_adds_no_conditions(search_fn, arg):
    with patch("agent.storage.surreal._run_query", return_value=[]) as mock_query:
        search_fn(_fake_config(), arg, top_k=5)

    sql = mock_query.call_args.args[1]
    assert "labels" not in sql.split("WHERE", 1)[1]
    assert "in_force !=" not in sql and "$date_from" not in sql


def test_act_statuses_reads_one_row_per_act():
    from agent.storage.surreal import act_statuses

    rows = [{"celex_id": "A", "in_force": True}, {"celex_id": "B"}]
    with patch("agent.storage.surreal._run_query", return_value=rows) as mock_query:
        statuses = act_statuses(_fake_config())

    assert "chunk_index = 0" in mock_query.call_args.args[1]
    assert statuses == {"A": True, "B": None}


def test_set_in_force_updates_every_chunk_of_the_acts_in_batches():
    from agent.storage.surreal import set_in_force

    ids = [f"A{i}" for i in range(1201)]
    with patch("agent.storage.surreal._run_query") as mock_query:
        set_in_force(_fake_config(), ids, False)

    calls = mock_query.call_args_list
    assert len(calls) == 3  # 500 + 500 + 201
    sql, query_vars = calls[0].args[1], calls[0].args[2]
    assert "UPDATE chunk SET in_force = $value WHERE celex_id IN $ids" in sql
    assert query_vars["value"] is False and len(query_vars["ids"]) == 500
