from dataclasses import dataclass, field
from pathlib import Path

from agent.ingestion.eurlex.eurovoc_tree import DEFAULT_CACHE_PATH, load_hierarchy
from agent.ingestion.eurlex.fetch import DEFAULT_CACHE_DIR, Fetcher
from agent.ingestion.eurlex.parse import html_to_text
from agent.ingestion.eurlex.pdf import clean as pdf_to_text
from agent.ingestion.eurlex.pdf import needs_ocr
from agent.ingestion.eurlex.sparql import list_acts
from models import Document


@dataclass
class IngestReport:
    listed: int = 0
    loaded: int = 0
    missing: list[str] = field(default_factory=list)  # no Greek text published
    empty: list[str] = field(default_factory=list)  # text published, nothing parsed out
    from_pdf: list[str] = field(default_factory=list)  # loaded from the PDF (no HTML)
    needs_ocr: list[str] = field(default_factory=list)  # PDF text unusable; skipped
    skipped: int = 0  # listed but excluded (already stored)
    retried: list[str] = field(default_factory=list)  # stale "missing" markers dropped


def load_eurlex_documents(
    year: int,
    types: str = "RLD",
    limit: int | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    hierarchy_path: Path = DEFAULT_CACHE_PATH,
    fetcher: Fetcher | None = None,
    exclude: set[str] | None = None,
    retry_missing_after_days: float | None = None,
) -> tuple[list[Document], IngestReport]:
    """Load one year's acts. `exclude` skips acts already stored (before any
    download or parsing); `retry_missing_after_days` asks again for acts
    remembered as having no Greek text, once that answer is that old."""
    acts = list_acts(year, types)
    if limit is not None:
        acts = acts[:limit]
    report = IngestReport(listed=len(acts))
    if exclude:
        acts = [act for act in acts if act.celex_id not in exclude]
        report.skipped = report.listed - len(acts)
    hierarchy = load_hierarchy(hierarchy_path)
    fetcher = fetcher or Fetcher(cache_dir)
    ids = [act.celex_id for act in acts]
    if retry_missing_after_days is not None:
        report.retried = fetcher.forget_missing(ids, older_than_days=retry_missing_after_days)
    fetcher.prefetch(ids)
    documents: list[Document] = []
    for act in acts:
        html = fetcher.greek_html(act.celex_id)
        if html is not None:
            text = html_to_text(html)
        else:
            # Some acts (mostly 1995-2001) exist in Greek only as a PDF; the
            # eurlex-pdf command fetches those.
            raw = fetcher.pdf_text(act.celex_id)
            if raw is None:
                report.missing.append(act.celex_id)
                continue
            text = pdf_to_text(raw)
            if needs_ocr(text):
                # Scans or a font that garbles accents; see docs_internal/ideas.md.
                report.needs_ocr.append(act.celex_id)
                continue
            report.from_pdf.append(act.celex_id)
        if not text:
            report.empty.append(act.celex_id)
            continue
        l1, l2, l3 = hierarchy.levels(act.eurovoc)
        documents.append(Document(
            celex_id=act.celex_id,
            text=text,
            labels=l1,
            labels_l2=l2,
            labels_l3=l3,
            title=act.title,
            date=act.date,
            in_force=act.in_force,
        ))
    report.loaded = len(documents)
    return documents, report
