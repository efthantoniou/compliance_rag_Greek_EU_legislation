import asyncio
import dataclasses
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

import click

from agent import AgentDeps, eurovoc
from agent.core.loop import Token, prompted_events
from agent.ingestion.chunking import chunk_document
from agent.ingestion.embeddings import Embedder
from agent.ingestion.eurlex import load_eurlex_documents
from agent.ingestion.eurlex.compare import compare, multi_eurlex_rows, summary_lines
from agent.ingestion.eurlex.fetch import Fetcher
from agent.ingestion.eurlex.sparql import greek_pdf_items, list_acts, list_statuses
from agent.ingestion.eurlex.update import decade_prefixes, status_changes, update_years
from agent.ingestion.loader import load_documents
from agent.retrieval import SearchFilters, search
from agent.storage.surreal import (
    act_statuses,
    build_search_indexes,
    count_chunks,
    drop_search_indexes,
    ensure_schema,
    insert_chunks,
    insert_rows,
    iter_chunk_rows,
    list_celex_ids,
    replace_documents,
    reset_schema,
    set_in_force,
)
from config import load_config
from evals.ground_truth import generate_ground_truth
from evals.runner import load_report, print_comparison, run_eval


@click.group()
def cli():
    pass


@cli.command()
@click.option("--limit", default=None, type=int, help="Number of documents to ingest.")
@click.option("--all", "ingest_all", is_flag=True, default=False,
              help="Ingest the entire Greek corpus (overrides --limit and the config default).")
def ingest(limit, ingest_all):
    config = load_config()
    doc_limit = None if ingest_all else (limit if limit is not None else config.ingest_limit)
    scope = "all" if doc_limit is None else f"up to {doc_limit}"
    click.echo(f"Loading {scope} Greek documents from multi_eurlex...")
    documents = load_documents(limit=doc_limit)
    click.echo(f"Loaded {len(documents)} documents. Chunking...")
    embedder = Embedder.from_pretrained()
    chunks = [
        chunk for doc in documents for chunk in chunk_document(doc, embedder.count_tokens)
    ]
    click.echo(f"Produced {len(chunks)} chunks. Embedding...")
    embeddings = embedder.embed_passages([chunk.text for chunk in chunks])
    click.echo("Writing to SurrealDB...")
    reset_schema(config)
    insert_chunks(config, chunks, embeddings)
    click.echo(f"Ingest complete: {len(chunks)} chunks stored.")


@cli.command(name="init-db")
@click.option("--force", is_flag=True, default=False, help="Skip the confirmation prompt.")
def init_db(force):
    """Create the SurrealDB schema (table + vector/FTS indexes). Wipes existing chunks."""
    config = load_config()
    if not force:
        click.confirm(
            "This drops and recreates the 'chunk' table, deleting all ingested data. Continue?",
            abort=True,
        )
    reset_schema(config)
    click.echo("Schema initialized: 'chunk' table with HNSW vector and BM25 full-text indexes.")


@cli.command(name="ingest-eurlex")
@click.option("--year", required=True, type=int, help="Year of the acts (from the CELEX id).")
@click.option("--types", default="RLD", show_default=True,
              help="CELEX act types: R regulations, L directives, D decisions.")
@click.option("--limit", default=None, type=int, help="Ingest only the first N acts.")
@click.option("--no-search-index", is_flag=True,
              help="Leave out the HNSW and full-text indexes (bulk loads); "
                   "run build-search-indexes afterwards.")
def ingest_eurlex(year, types, limit, no_search_index):
    """Add one year of acts straight from EUR-Lex, replacing any already stored
    under the same CELEX id. Never wipes the table. While trialling this source,
    point it at a scratch database: SURREALDB_DB=eurlex_test."""
    config = load_config()
    click.echo(
        f"Listing {types} acts from {year} on EUR-Lex (database '{config.surrealdb_db}')..."
    )
    documents, report = load_eurlex_documents(year, types, limit=limit)
    click.echo(
        f"Listed {report.listed}, loaded {report.loaded}, "
        f"no Greek text {len(report.missing)}, nothing parsed {len(report.empty)}."
    )
    if report.from_pdf:
        click.echo(f"  {len(report.from_pdf)} of them loaded from PDF (no Greek HTML).")
    if report.needs_ocr:
        click.echo(f"  {len(report.needs_ocr)} PDF-only acts skipped: text needs OCR.")
    for label, ids in (("No Greek text", report.missing), ("Nothing parsed", report.empty)):
        if ids:
            click.echo(f"  {label}: {', '.join(ids[:20])}{' ...' if len(ids) > 20 else ''}")
    label_ids = {i for d in documents for i in (*d.labels, *d.labels_l2, *d.labels_l3)}
    unnamed = sum(1 for i in label_ids if eurovoc.concept(i)["el"] == i)
    if unnamed:
        click.echo(f"  {unnamed} of {len(label_ids)} EUROVOC label ids have no bundled name yet.")
    if not documents:
        return
    embedder = Embedder.from_pretrained()
    chunks = [
        chunk for doc in documents for chunk in chunk_document(doc, embedder.count_tokens)
    ]
    click.echo(f"Produced {len(chunks)} chunks. Embedding...")
    embeddings = embedder.embed_passages([chunk.text for chunk in chunks])
    click.echo("Writing to SurrealDB...")
    ensure_schema(config, search_indexes=not no_search_index)
    replace_documents(config, chunks, embeddings)
    click.echo(f"Ingest complete: {len(documents)} documents, {len(chunks)} chunks stored.")


@cli.command(name="eurlex-update")
@click.option("--years", default=2, show_default=True, type=int,
              help="Re-list this year and the ones before it for new acts.")
@click.option("--types", default="RLD", show_default=True)
@click.option("--retry-missing-after", "retry_days", default=1.0, show_default=True,
              type=float, help="Ask again for acts whose Greek text was missing this many days ago.")
@click.option("--no-status", is_flag=True, help="Skip the in-force refresh.")
def eurlex_update(years, types, retry_days, no_status):
    """Bring the corpus up to date with EUR-Lex: add acts published since the
    last run (only those not yet stored, so nothing is re-embedded), and
    refresh which stored acts are still in force. Safe to rerun. Run it on
    SURREALDB_DB=eurlex; scripts/eurlex_update.sh does, weekly."""
    config = load_config()
    stored = act_statuses(config)
    click.echo(f"'{config.surrealdb_db}' holds {len(stored)} acts.")

    new_documents = []
    for year in update_years(years):
        documents, report = load_eurlex_documents(
            year, types, exclude=set(stored), retry_missing_after_days=retry_days
        )
        new_documents.extend(documents)
        click.echo(
            f"{year}: listed {report.listed}, already stored {report.skipped}, "
            f"{report.loaded} new, still no Greek text {len(report.missing)} "
            f"(asked again for {len(report.retried)}), nothing parsed {len(report.empty)}."
        )
    if new_documents:
        embedder = Embedder.from_pretrained()
        chunks = [
            chunk for doc in new_documents for chunk in chunk_document(doc, embedder.count_tokens)
        ]
        embeddings = embedder.embed_passages([chunk.text for chunk in chunks])
        ensure_schema(config)
        replace_documents(config, chunks, embeddings)
        added = ", ".join(d.celex_id for d in new_documents[:20])
        click.echo(f"Added {len(new_documents)} new acts ({len(chunks)} chunks): {added}"
                   f"{' ...' if len(new_documents) > 20 else ''}")
    else:
        click.echo("No new acts.")

    if no_status:
        return
    remote: dict[str, bool] = {}
    for prefix in decade_prefixes():
        remote.update(list_statuses(prefix))
    changes = status_changes(remote, stored)
    for value, ids in changes.items():
        set_in_force(config, ids, value)
    repealed, revived = changes.get(False, []), changes.get(True, [])
    click.echo(
        f"In-force status: checked {len(remote)} acts; {len(repealed)} no longer in force"
        f"{': ' + ', '.join(repealed[:20]) if repealed else ''}; "
        f"{len(revived)} now in force{': ' + ', '.join(revived[:20]) if revived else ''}."
    )


@cli.command(name="drop-search-indexes")
@click.option("--force", is_flag=True, help="Skip the confirmation prompt.")
def drop_search_indexes_cmd(force):
    """Remove the HNSW and full-text indexes, keeping every chunk. Search stops
    working until build-search-indexes runs."""
    config = load_config()
    if not force:
        click.confirm(
            f"Drop the search indexes of database '{config.surrealdb_db}'? "
            "Search is unavailable until they are rebuilt.",
            abort=True,
        )
    drop_search_indexes(config)
    click.echo(f"Dropped search indexes of '{config.surrealdb_db}'.")


@cli.command(name="build-search-indexes")
@click.option("--poll", default=30, show_default=True, type=int,
              help="Seconds between progress reports.")
def build_search_indexes_cmd(poll):
    """Build the missing full-text and HNSW indexes over the stored chunks, one
    at a time. Stop llama.cpp and the backend first: the HNSW build is the
    largest memory peak SurrealDB has."""
    config = load_config()
    started = time.monotonic()

    def report(name, building):
        click.echo(f"  [{time.monotonic() - started:.0f}s] {name}: {building}")

    build_search_indexes(config, on_progress=report, poll_seconds=poll)
    click.echo(f"Search indexes of '{config.surrealdb_db}' ready.")


@cli.command(name="copy-db")
@click.option("--to-url", required=True,
              help="SurrealDB to copy into, e.g. ws://172.19.0.3:8000/rpc.")
def copy_db(to_url):
    """Copy every chunk (ids and embeddings kept) from the configured database
    into the same namespace/database at TO_URL, without search indexes. A
    compact copy reclaims the space deleted and replaced rows leave behind."""
    source = load_config()
    target = dataclasses.replace(source, surrealdb_url=to_url)
    ensure_schema(target, search_indexes=False)
    expected = count_chunks(source)
    click.echo(f"Copying {expected} chunks of '{source.surrealdb_db}' to {to_url}...")
    copied = 0
    started = time.monotonic()
    for rows in iter_chunk_rows(source):
        insert_rows(target, rows)
        copied += len(rows)
        if copied % 20000 < len(rows):
            click.echo(f"  {copied}/{expected} ({time.monotonic() - started:.0f}s)")
    stored = count_chunks(target)
    if stored != expected:
        raise click.ClickException(
            f"Copied {copied}, target holds {stored}, source holds {expected}."
        )
    click.echo(f"Copy complete: {stored} chunks.")


@cli.command(name="eurlex-download")
@click.option("--from", "first", default=1958, show_default=True, type=int)
@click.option("--to", "last", default=date.today().year, show_default="this year", type=int)
@click.option("--types", default="RLD", show_default=True)
@click.option("--workers", default=4, show_default=True, type=int,
              help="Parallel downloads. Cellar publishes no limit; keep it under 5.")
def eurlex_download(first, last, types, workers):
    """Download the Greek text of every act from FIRST to LAST into the local
    cache, a year at a time. No database, no embedding. Safe to stop and
    rerun: cached acts are skipped and failed ones retried."""
    fetcher = Fetcher()
    failed_total = 0
    for year in range(first, last + 1):
        acts = list_acts(year, types)
        started = time.monotonic()
        result = fetcher.prefetch([act.celex_id for act in acts], workers=workers)
        failed_total += len(result.failed)
        click.echo(
            f"{year}: {len(acts)} acts, {result.cached} cached, {result.fetched} downloaded, "
            f"{len(result.missing)} without Greek text, {len(result.failed)} failed "
            f"({time.monotonic() - started:.0f}s)"
        )
        if result.failed:
            click.echo(f"  Failed: {', '.join(result.failed[:20])}"
                       f"{' ...' if len(result.failed) > 20 else ''}")
    if failed_total:
        click.echo(f"{failed_total} acts failed; rerun to retry them.")


@cli.command(name="eurlex-pdf")
@click.option("--from", "first", default=1958, show_default=True, type=int)
@click.option("--to", "last", default=date.today().year, show_default="this year", type=int)
@click.option("--workers", default=4, show_default=True, type=int)
def eurlex_pdf(first, last, workers):
    """For acts eurlex-download found no Greek HTML for, fetch the Greek PDF
    instead (mostly 1995-2001) and cache its text. Run after eurlex-download;
    safe to stop and rerun. Ingest picks the text up from the cache."""
    fetcher = Fetcher()
    failed_total = 0
    for year in range(first, last + 1):
        ids = fetcher.html_missing_ids(f"3{year}")
        if not ids:
            continue
        started = time.monotonic()
        found = greek_pdf_items(ids)
        result = fetcher.fetch_pdfs({i: found.get(i, []) for i in ids}, workers=workers)
        failed_total += len(result.failed)
        click.echo(
            f"{year}: {len(ids)} acts without HTML, {result.fetched} PDFs extracted, "
            f"{len(result.missing)} without PDF, {len(result.failed)} failed "
            f"({time.monotonic() - started:.0f}s)"
        )
        if result.failed:
            click.echo(f"  Failed: {', '.join(result.failed[:20])}"
                       f"{' ...' if len(result.failed) > 20 else ''}")
    if failed_total:
        click.echo(f"{failed_total} acts failed; rerun to retry them.")


@cli.command(name="eurlex-compare")
@click.option("--year", required=True, type=int)
@click.option("--types", default="RLD", show_default=True)
@click.option("--worst", default=10, type=int, help="How many lowest-overlap acts to list.")
def eurlex_compare(year, types, worst):
    """Compare one year of EUR-Lex documents with MultiEURLEX (all splits):
    coverage, text overlap and EUROVOC label agreement. No database involved;
    downloads whatever is not cached yet."""
    documents, report = load_eurlex_documents(year, types)
    click.echo(
        f"EUR-Lex: listed {report.listed}, loaded {report.loaded}, "
        f"no Greek text {len(report.missing)}, nothing parsed {len(report.empty)}."
    )
    for line in summary_lines(compare(documents, multi_eurlex_rows(year, types)), worst):
        click.echo(line)


@cli.command()
def stats():
    """Show corpus stats: total chunks and distinct documents in SurrealDB."""
    config = load_config()
    chunk_count = count_chunks(config)
    doc_count = len(list_celex_ids(config))
    click.echo(f"Chunks: {chunk_count}")
    click.echo(f"Distinct documents (celex_id): {doc_count}")


@cli.command(name="search")
@click.argument("query")
@click.option("--top-k", default=5, type=int)
@click.option("--label", default=None, type=str)
@click.option("--in-force-only", is_flag=True, help="Leave out acts known to be repealed.")
@click.option("--year-from", default=None, type=int)
@click.option("--year-to", default=None, type=int)
def search_command(query, top_k, label, in_force_only, year_from, year_to):
    config = load_config()
    embedder = Embedder.from_pretrained()
    filters = SearchFilters(
        label=label, in_force_only=in_force_only, year_from=year_from, year_to=year_to
    )
    results = search(config, embedder, query, top_k=top_k, filters=filters)
    if not results:
        click.echo("No relevant passages found.")
        return
    for i, chunk in enumerate(results, start=1):
        domains = ", ".join(c["el"] for c in eurovoc.concepts(chunk.labels))
        status = {True: "in force", False: "not in force"}.get(chunk.in_force, "status unknown")
        click.echo(f"\n[{i}] celex_id={chunk.celex_id} ({chunk.date or 'no date'}, {status}) [{domains}]")
        if chunk.title:
            click.echo(chunk.title)
        click.echo(chunk.text[:300])


async def _collect_prompted_answer(config, deps, prompt, kind) -> str:
    parts: list[str] = []
    async for event in prompted_events(config, deps, prompt, kind):
        if isinstance(event, Token):
            parts.append(event.text)
    return "".join(parts)


def _check_llamacpp_reachable(config) -> None:
    try:
        urllib.request.urlopen(f"{config.llamacpp_url}/models", timeout=3)
    except (urllib.error.URLError, OSError) as exc:
        raise click.ClickException(
            f"Could not reach llama.cpp server at {config.llamacpp_url}: {exc}"
        )


@cli.command()
@click.argument("question")
def ask(question):
    config = load_config()
    _check_llamacpp_reachable(config)
    embedder = Embedder.from_pretrained()
    deps = AgentDeps(config=config, embedder=embedder)
    answer = asyncio.run(_collect_prompted_answer(config, deps, question, "ask"))
    click.echo(answer)


# The ground truth in eval_data/ was generated from the MultiEURLEX corpus in
# the compliance database, and saved reports were scored against it. Evals
# default to it even where SURREALDB_DB points elsewhere (the Docker backend
# searches eurlex), so runs stay comparable.
EVAL_DB = "compliance"
_eval_db_option = click.option(
    "--db", "db", default=EVAL_DB, show_default=True,
    help="SurrealDB database to evaluate against, regardless of SURREALDB_DB.",
)


def _eval_config(db):
    return dataclasses.replace(load_config(), surrealdb_db=db)


@cli.command(name="eval-generate")
@click.option("--sample", default=5, type=int, help="Number of documents to sample.")
@click.option("--questions", default=3, type=int, help="Q&A pairs per document.")
@click.option("--seed", default=None, type=int, help="Random seed for reproducible sampling.")
@click.option("--output", default="eval_data/ground_truth.yaml", type=click.Path(dir_okay=False))
@_eval_db_option
def eval_generate(sample, questions, seed, output, db):
    config = _eval_config(db)
    _check_llamacpp_reachable(config)
    written = generate_ground_truth(
        config,
        sample_size=sample,
        questions_per_doc=questions,
        output_path=Path(output),
        seed=seed,
    )
    click.echo(f"Wrote {written} Q&A pairs to {output}")


@cli.command(name="eval-run")
@click.option("--ground-truth", default="eval_data/ground_truth.yaml",
              type=click.Path(exists=True, dir_okay=False),
              help="Dataset YAML/JSON (a legacy ground_truth.jsonl also loads).")
@click.option("--limit", default=None, type=int, help="Evaluate only the first N cases.")
@click.option("--no-rerank", is_flag=True, default=False,
              help="Disable cross-encoder reranking (hybrid-only baseline).")
@click.option("--name", default=None,
              help="Experiment name; the report is saved as eval_data/reports/<name>.json.")
@click.option("--repeat", default=1, type=int,
              help="Run each case N times to see run-to-run noise.")
@click.option("--baseline", default=None, type=click.Path(exists=True, dir_okay=False),
              help="Saved report to diff this run against.")
@_eval_db_option
def eval_run(ground_truth, limit, no_rerank, name, repeat, baseline, db):
    config = _eval_config(db)
    _check_llamacpp_reachable(config)
    embedder = Embedder.from_pretrained()
    path = run_eval(
        config,
        embedder,
        Path(ground_truth),
        name=name,
        limit=limit,
        rerank=not no_rerank,
        repeat=repeat,
        baseline_path=Path(baseline) if baseline else None,
    )
    click.echo(f"Report saved to {path}")


@cli.command(name="eval-compare")
@click.argument("report", type=click.Path(exists=True, dir_okay=False))
@click.argument("baseline", type=click.Path(exists=True, dir_okay=False))
def eval_compare(report, baseline):
    """Diff two saved reports, e.g. a Q6_K run against a Q8_0 baseline."""
    print_comparison(load_report(Path(report)), load_report(Path(baseline)))


@cli.command()
@click.argument("file", type=click.Path(exists=True, dir_okay=False))
def check(file):
    config = load_config()
    _check_llamacpp_reachable(config)
    with open(file, encoding="utf-8") as f:
        document_text = f.read()
    embedder = Embedder.from_pretrained()
    deps = AgentDeps(config=config, embedder=embedder)
    answer = asyncio.run(_collect_prompted_answer(config, deps, document_text, "check"))
    click.echo(answer)


if __name__ == "__main__":
    cli()
