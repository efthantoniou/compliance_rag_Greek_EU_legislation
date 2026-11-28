from dataclasses import replace
from unittest.mock import MagicMock, patch

import click as _click
from click.testing import CliRunner

from main import cli
from config import Config
from agent.ingestion.eurlex import IngestReport
from models import Chunk, Document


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


def test_init_db_command_resets_schema_with_force():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.reset_schema") as mock_reset:
        result = runner.invoke(cli, ["init-db", "--force"])

    assert result.exit_code == 0, result.output
    mock_reset.assert_called_once()
    assert "Schema initialized" in result.output


def test_init_db_command_aborts_without_confirmation():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.reset_schema") as mock_reset:
        result = runner.invoke(cli, ["init-db"], input="n\n")

    assert result.exit_code != 0
    mock_reset.assert_not_called()


def test_stats_command_prints_counts():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.count_chunks", return_value=1270), \
         patch("main.list_celex_ids", return_value=["A1", "A2", "A3"]):
        result = runner.invoke(cli, ["stats"])

    assert result.exit_code == 0, result.output
    assert "1270" in result.output
    assert "3" in result.output


def test_ingest_command_runs_full_pipeline():
    runner = CliRunner()
    doc = Document(celex_id="A1", text="hello world", labels=["100149"])
    chunk = Chunk(text="hello world", celex_id="A1", labels=["100149"])

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.load_documents", return_value=[doc]) as mock_load, \
         patch("main.chunk_document", return_value=[chunk]), \
         patch("main.Embedder") as mock_embedder_cls, \
         patch("main.reset_schema") as mock_reset, \
         patch("main.insert_chunks") as mock_insert:
        mock_embedder_cls.from_pretrained.return_value.embed_passages.return_value = [[0.1, 0.2]]

        result = runner.invoke(cli, ["ingest", "--limit", "1"])

    assert result.exit_code == 0, result.output
    mock_load.assert_called_once_with(limit=1)
    mock_reset.assert_called_once()
    mock_insert.assert_called_once()
    assert "Ingest complete" in result.output


def test_ingest_eurlex_replaces_documents_and_never_resets():
    runner = CliRunner()
    doc = Document(celex_id="32024R1689", text="κείμενο", labels=["100149"])
    chunk = Chunk(text="κείμενο", celex_id="32024R1689", labels=["100149"])
    report = IngestReport(listed=2, loaded=1, missing=["32024R0001"])

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.load_eurlex_documents", return_value=([doc], report)) as mock_load, \
         patch("main.chunk_document", return_value=[chunk]), \
         patch("main.Embedder") as mock_embedder_cls, \
         patch("main.reset_schema") as mock_reset, \
         patch("main.ensure_schema") as mock_ensure, \
         patch("main.replace_documents") as mock_replace:
        mock_embedder_cls.from_pretrained.return_value.embed_passages.return_value = [[0.1]]

        result = runner.invoke(cli, ["ingest-eurlex", "--year", "2024", "--limit", "2"])

    assert result.exit_code == 0, result.output
    mock_load.assert_called_once_with(2024, "RLD", limit=2)
    mock_reset.assert_not_called()
    mock_ensure.assert_called_once()
    mock_replace.assert_called_once()
    assert "No Greek text: 32024R0001" in result.output
    assert "1 documents, 1 chunks stored" in result.output


def test_ingest_eurlex_with_nothing_loaded_skips_database():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.load_eurlex_documents", return_value=([], IngestReport(listed=0))), \
         patch("main.Embedder") as mock_embedder_cls, \
         patch("main.ensure_schema") as mock_ensure:
        result = runner.invoke(cli, ["ingest-eurlex", "--year", "2024"])

    assert result.exit_code == 0, result.output
    mock_embedder_cls.from_pretrained.assert_not_called()
    mock_ensure.assert_not_called()


def test_search_command_prints_no_results_message():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.Embedder"), \
         patch("main.search", return_value=[]):
        result = runner.invoke(cli, ["search", "some query"])

    assert result.exit_code == 0, result.output
    assert "No relevant passages found." in result.output


def test_search_command_prints_results():
    runner = CliRunner()
    chunk = Chunk(text="relevant passage text", celex_id="A1", labels=["100149"])

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.Embedder"), \
         patch("main.search", return_value=[chunk]):
        result = runner.invoke(cli, ["search", "some query"])

    assert result.exit_code == 0, result.output
    assert "A1" in result.output
    assert "relevant passage text" in result.output


def test_ask_command_prints_agent_output():
    runner = CliRunner()

    async def fake_collect(config, deps, prompt, kind):
        return "Here is the answer with citation CELEX:A1."

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main._check_llamacpp_reachable"), \
         patch("main.Embedder"), \
         patch("main._collect_prompted_answer", fake_collect):
        result = runner.invoke(cli, ["ask", "what are the rules?"])

    assert result.exit_code == 0, result.output
    assert "Here is the answer" in result.output


def test_ask_command_fails_loudly_when_llamacpp_unreachable():
    runner = CliRunner()

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main._check_llamacpp_reachable", side_effect=_click.ClickException("unreachable")):
        result = runner.invoke(cli, ["ask", "what are the rules?"])

    assert result.exit_code != 0
    assert "unreachable" in result.output


def test_collect_prompted_answer(monkeypatch):
    import asyncio

    import main as main_mod

    async def fake_events(config, deps, user_prompt, kind):
        from agent.core.loop import ToolCall, Token

        yield ToolCall(query="q")
        yield Token(text="Hel")
        yield Token(text="lo")

    monkeypatch.setattr(main_mod, "prompted_events", fake_events)
    answer = asyncio.run(
        main_mod._collect_prompted_answer(
            config=object(), deps=object(), prompt="u", kind="ask"
        )
    )
    assert answer == "Hello"


def test_check_command_reads_file_and_prints_agent_output(tmp_path):
    runner = CliRunner()
    policy_file = tmp_path / "policy.txt"
    policy_file.write_text("We process personal data for marketing.", encoding="utf-8")

    async def fake_collect(config, deps, prompt, kind):
        return "Topic: data processing -> CELEX:A1"

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main._check_llamacpp_reachable"), \
         patch("main.Embedder"), \
         patch("main._collect_prompted_answer", fake_collect):
        result = runner.invoke(cli, ["check", str(policy_file)])

    assert result.exit_code == 0, result.output
    assert "Topic: data processing" in result.output


def test_eval_run_passes_options_through(tmp_path):
    runner = CliRunner()
    gt = tmp_path / "gt.yaml"
    gt.write_text("cases: []\n", encoding="utf-8")
    baseline = tmp_path / "q8.json"
    baseline.write_text("{}", encoding="utf-8")

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main._check_llamacpp_reachable"), \
         patch("main.Embedder"), \
         patch("main.run_eval", return_value=tmp_path / "q6.json") as run_eval:
        result = runner.invoke(cli, [
            "eval-run", "--ground-truth", str(gt), "--name", "q6", "--repeat", "3",
            "--baseline", str(baseline), "--no-rerank", "--limit", "4",
        ])

    assert result.exit_code == 0, result.output
    kwargs = run_eval.call_args.kwargs
    assert kwargs["name"] == "q6"
    assert kwargs["repeat"] == 3
    assert kwargs["baseline_path"] == baseline
    assert kwargs["rerank"] is False
    assert kwargs["limit"] == 4
    assert "q6.json" in result.output


def _eval_run_config(tmp_path, *args, db_env="eurlex"):
    """Invoke eval-run with the configured database set to db_env; return the
    Config run_eval received."""
    gt = tmp_path / "gt.yaml"
    gt.write_text("cases: []\n", encoding="utf-8")
    config = replace(_fake_config(), surrealdb_db=db_env)
    with patch("main.load_config", return_value=config), \
         patch("main._check_llamacpp_reachable"), \
         patch("main.Embedder"), \
         patch("main.run_eval", return_value=tmp_path / "r.json") as run_eval:
        result = CliRunner().invoke(cli, ["eval-run", "--ground-truth", str(gt), *args])
    assert result.exit_code == 0, result.output
    return run_eval.call_args.args[0]


def test_eval_run_searches_compliance_db_even_when_backend_uses_another(tmp_path):
    # The ground truth was generated from the compliance corpus; the Docker
    # backend's SURREALDB_DB (eurlex) must not leak into eval runs.
    assert _eval_run_config(tmp_path).surrealdb_db == "compliance"


def test_eval_run_db_option_overrides_the_database(tmp_path):
    assert _eval_run_config(tmp_path, "--db", "eurlex").surrealdb_db == "eurlex"


def test_eval_generate_samples_from_compliance_db_by_default(tmp_path):
    config = replace(_fake_config(), surrealdb_db="eurlex")
    with patch("main.load_config", return_value=config), \
         patch("main._check_llamacpp_reachable"), \
         patch("main.generate_ground_truth", return_value=3) as generate:
        result = CliRunner().invoke(
            cli, ["eval-generate", "--output", str(tmp_path / "gt.yaml")]
        )
    assert result.exit_code == 0, result.output
    assert generate.call_args.args[0].surrealdb_db == "compliance"


def test_eval_compare_prints_report_against_baseline(tmp_path):
    runner = CliRunner()
    report_path = tmp_path / "q6.json"
    baseline_path = tmp_path / "q8.json"
    report_path.write_text("{}", encoding="utf-8")
    baseline_path.write_text("{}", encoding="utf-8")
    loaded = {report_path: "q6-report", baseline_path: "q8-report"}

    with patch("main.load_report", side_effect=lambda p: loaded[p]), \
         patch("main.print_comparison") as print_comparison:
        result = runner.invoke(cli, ["eval-compare", str(report_path), str(baseline_path)])

    assert result.exit_code == 0, result.output
    print_comparison.assert_called_once_with("q6-report", "q8-report")


def test_eurlex_download_fills_cache_year_by_year_without_database():
    from agent.ingestion.eurlex.fetch import PrefetchResult
    from agent.ingestion.eurlex.sparql import ActMeta

    runner = CliRunner()
    acts = {1958: [ActMeta("31958R0001", None, "", None, [])], 1959: []}

    with patch("main.list_acts", side_effect=lambda year, types: acts[year]) as mock_list, \
         patch("main.Fetcher") as mock_fetcher_cls, \
         patch("main.load_config") as mock_config:
        mock_fetcher_cls.return_value.prefetch.return_value = PrefetchResult(
            fetched=1, failed=["31958R0002"]
        )
        result = runner.invoke(
            cli, ["eurlex-download", "--from", "1958", "--to", "1959", "--workers", "3"]
        )

    assert result.exit_code == 0, result.output
    assert [c.args for c in mock_list.call_args_list] == [(1958, "RLD"), (1959, "RLD")]
    mock_fetcher_cls.return_value.prefetch.assert_any_call(["31958R0001"], workers=3)
    mock_config.assert_not_called()
    assert "1958: 1 acts" in result.output
    assert "31958R0002" in result.output
    assert "rerun to retry" in result.output


def test_eurlex_pdf_looks_up_and_fetches_pdfs_for_acts_without_html():
    from agent.ingestion.eurlex.fetch import PrefetchResult

    runner = CliRunner()
    with patch("main.Fetcher") as mock_fetcher_cls, \
         patch("main.greek_pdf_items", return_value={"31997R0001": ["u1"]}) as mock_items:
        fetcher = mock_fetcher_cls.return_value
        fetcher.html_missing_ids.side_effect = lambda prefix: (
            ["31997R0001", "31997R0002"] if prefix == "31997" else []
        )
        fetcher.fetch_pdfs.return_value = PrefetchResult(fetched=1, missing=["31997R0002"])

        result = runner.invoke(cli, ["eurlex-pdf", "--from", "1997", "--to", "1998"])

    assert result.exit_code == 0, result.output
    mock_items.assert_called_once_with(["31997R0001", "31997R0002"])
    fetcher.fetch_pdfs.assert_called_once_with(
        {"31997R0001": ["u1"], "31997R0002": []}, workers=4
    )
    assert "1997: 2 acts without HTML, 1 PDFs extracted, 1 without PDF, 0 failed" in result.output
    assert "1998" not in result.output  # nothing to do that year


def test_ingest_eurlex_no_search_index_skips_hnsw_and_fulltext():
    runner = CliRunner()
    doc = Document(celex_id="32024R1689", text="κείμενο", labels=["100149"])
    chunk = Chunk(text="κείμενο", celex_id="32024R1689", labels=["100149"])

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.load_eurlex_documents", return_value=([doc], IngestReport(listed=1, loaded=1))), \
         patch("main.chunk_document", return_value=[chunk]), \
         patch("main.Embedder") as mock_embedder_cls, \
         patch("main.ensure_schema") as mock_ensure, \
         patch("main.replace_documents"):
        mock_embedder_cls.from_pretrained.return_value.embed_passages.return_value = [[0.1]]
        result = runner.invoke(cli, ["ingest-eurlex", "--year", "2024", "--no-search-index"])

    assert result.exit_code == 0, result.output
    assert mock_ensure.call_args.kwargs == {"search_indexes": False}


def test_copy_db_copies_pages_to_target_and_checks_count():
    runner = CliRunner()
    pages = [[{"id": "chunk:a"}, {"id": "chunk:b"}], [{"id": "chunk:c"}]]

    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.ensure_schema") as mock_ensure, \
         patch("main.count_chunks", side_effect=[3, 3]) as mock_count, \
         patch("main.iter_chunk_rows", return_value=iter(pages)), \
         patch("main.insert_rows") as mock_insert:
        result = runner.invoke(cli, ["copy-db", "--to-url", "ws://other:8000/rpc"])

    assert result.exit_code == 0, result.output
    target = mock_ensure.call_args.args[0]
    assert target.surrealdb_url == "ws://other:8000/rpc"
    assert target.surrealdb_db == "compliance"
    assert mock_ensure.call_args.kwargs == {"search_indexes": False}
    assert [c.args for c in mock_insert.call_args_list] == [(target, pages[0]), (target, pages[1])]
    assert mock_count.call_args_list[1].args == (target,)
    assert "Copy complete: 3 chunks" in result.output


def test_copy_db_fails_when_counts_differ():
    runner = CliRunner()
    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.ensure_schema"), \
         patch("main.count_chunks", side_effect=[3, 2]), \
         patch("main.iter_chunk_rows", return_value=iter([[{"id": 1}] * 3])), \
         patch("main.insert_rows"):
        result = runner.invoke(cli, ["copy-db", "--to-url", "ws://other:8000/rpc"])

    assert result.exit_code != 0
    assert "target holds 2" in result.output


def test_drop_search_indexes_command_with_force():
    runner = CliRunner()
    with patch("main.load_config", return_value=_fake_config()), \
         patch("main.drop_search_indexes") as mock_drop:
        result = runner.invoke(cli, ["drop-search-indexes", "--force"])

    assert result.exit_code == 0, result.output
    mock_drop.assert_called_once()


def test_eurlex_update_adds_only_new_acts_then_refreshes_statuses():
    from models import Document

    config = replace(_fake_config(), surrealdb_db="eurlex")
    stored = {"32026R0001": True, "31991R0295": True}
    new_doc = Document(celex_id="32026R0002", text="Άρθρο 1", labels=[], in_force=True)
    report = MagicMock(listed=2, loaded=1, skipped=1, missing=[], empty=[], retried=[],
                       needs_ocr=[], from_pdf=[])
    embedder = MagicMock()
    embedder.count_tokens = lambda t: len(t.split())
    embedder.embed_passages.return_value = [[0.0]]

    with patch("main.load_config", return_value=config), \
         patch("main.act_statuses", return_value=stored), \
         patch("main.update_years", return_value=[2026]), \
         patch("main.load_eurlex_documents", return_value=([new_doc], report)) as load, \
         patch("main.Embedder.from_pretrained", return_value=embedder), \
         patch("main.ensure_schema"), \
         patch("main.replace_documents") as replace_docs, \
         patch("main.list_statuses", return_value={"31991R0295": False}) as statuses, \
         patch("main.set_in_force") as set_status:
        result = CliRunner().invoke(cli, ["eurlex-update"])

    assert result.exit_code == 0, result.output
    assert load.call_args.kwargs["exclude"] == set(stored)
    assert load.call_args.kwargs["retry_missing_after_days"] == 1
    assert {c.celex_id for c in replace_docs.call_args.args[1]} == {"32026R0002"}
    assert statuses.call_count == 8  # one status query per decade since 1958
    set_status.assert_called_once_with(config, ["31991R0295"], False)
    assert "1 new" in result.output and "1 no longer in force" in result.output


def test_eurlex_update_with_nothing_new_skips_embedding():
    config = replace(_fake_config(), surrealdb_db="eurlex")
    report = MagicMock(listed=1, loaded=0, skipped=1, missing=[], empty=[], retried=[],
                       needs_ocr=[], from_pdf=[])
    with patch("main.load_config", return_value=config), \
         patch("main.act_statuses", return_value={"A": True}), \
         patch("main.update_years", return_value=[2026]), \
         patch("main.load_eurlex_documents", return_value=([], report)), \
         patch("main.Embedder.from_pretrained") as from_pretrained, \
         patch("main.list_statuses", return_value={}), \
         patch("main.set_in_force") as set_status:
        result = CliRunner().invoke(cli, ["eurlex-update"])

    assert result.exit_code == 0, result.output
    from_pretrained.assert_not_called()
    set_status.assert_not_called()
