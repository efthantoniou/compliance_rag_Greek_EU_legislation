"""Measure EUR-Lex documents against MultiEURLEX for the acts both have, to
check the new pipeline's text cleaning and label mapping before switching."""

import json
import statistics
import zipfile
from collections import Counter
from dataclasses import dataclass

from huggingface_hub import hf_hub_download

from agent.ingestion.loader import LANGUAGE, REPO_ID, ZIP_FILENAME
from models import Document

_SPLITS = ("train.jsonl", "dev.jsonl", "test.jsonl")


@dataclass
class MultiEurlexRow:
    celex_id: str
    text: str | None  # Greek text; None when the dataset has no Greek for it
    labels: tuple[list[str], list[str], list[str]]


def multi_eurlex_rows(year: int, types: str = "RLD") -> dict[str, MultiEurlexRow]:
    """Every MultiEURLEX act (all three splits) with a CELEX id from `year` of
    one of the given types (R regulation, L directive, D decision)."""
    zip_path = hf_hub_download(repo_id=REPO_ID, filename=ZIP_FILENAME, repo_type="dataset")
    prefix = f"3{year}"
    rows: dict[str, MultiEurlexRow] = {}
    with zipfile.ZipFile(zip_path) as archive:
        for split in _SPLITS:
            with archive.open(split) as f:
                for raw_line in f:
                    row = json.loads(raw_line)
                    celex_id = row["celex_id"]
                    if not celex_id.startswith(prefix) or celex_id[5:6] not in types:
                        continue
                    concepts = row["eurovoc_concepts"]
                    rows[row["celex_id"]] = MultiEurlexRow(
                        celex_id=row["celex_id"],
                        text=row["text"].get(LANGUAGE),
                        labels=(
                            concepts.get("level_1", []),
                            concepts.get("level_2", []),
                            concepts.get("level_3", []),
                        ),
                    )
    return rows


def word_overlap(a: str, b: str) -> float:
    """Dice coefficient over the two texts' word multisets: 1.0 is the same
    words the same number of times. Linear time, unlike difflib, which matters
    for acts that run to hundreds of thousands of characters."""
    wa, wb = Counter(a.split()), Counter(b.split())
    total = sum(wa.values()) + sum(wb.values())
    return 2 * sum((wa & wb).values()) / total if total else 1.0


def jaccard(a: list[str], b: list[str]) -> float:
    sa, sb = set(a), set(b)
    return len(sa & sb) / len(sa | sb) if sa | sb else 1.0


@dataclass
class DocComparison:
    celex_id: str
    overlap: float
    length_ratio: float  # EUR-Lex length / MultiEURLEX length
    label_agreement: tuple[float, float, float]  # Jaccard per level


@dataclass
class Comparison:
    both: list[DocComparison]
    only_multi_eurlex: list[str]
    multi_eurlex_without_greek: list[str]  # in MultiEURLEX, but not in Greek
    only_eurlex: list[str]


def compare(documents: list[Document], reference: dict[str, MultiEurlexRow]) -> Comparison:
    eurlex = {d.celex_id: d for d in documents}
    both: list[DocComparison] = []
    without_greek: list[str] = []
    for celex_id, row in sorted(reference.items()):
        doc = eurlex.get(celex_id)
        if doc is None:
            continue
        if row.text is None:
            without_greek.append(celex_id)
            continue
        both.append(DocComparison(
            celex_id=celex_id,
            overlap=word_overlap(row.text, doc.text),
            length_ratio=len(doc.text) / max(len(row.text), 1),
            label_agreement=(
                jaccard(row.labels[0], doc.labels),
                jaccard(row.labels[1], doc.labels_l2),
                jaccard(row.labels[2], doc.labels_l3),
            ),
        ))
    return Comparison(
        both=both,
        only_multi_eurlex=sorted(set(reference) - set(eurlex)),
        multi_eurlex_without_greek=without_greek,
        only_eurlex=sorted(set(eurlex) - set(reference)),
    )


def summary_lines(result: Comparison, worst: int = 10) -> list[str]:
    lines = [
        f"In both, with Greek in MultiEURLEX: {len(result.both)}",
        f"In both, but MultiEURLEX has no Greek text: {len(result.multi_eurlex_without_greek)}",
        f"Only in MultiEURLEX: {len(result.only_multi_eurlex)}",
        f"Only in EUR-Lex: {len(result.only_eurlex)}",
    ]
    if not result.both:
        return lines
    lines.append(
        "Word overlap: median "
        f"{statistics.median(c.overlap for c in result.both):.3f}, "
        f"min {min(c.overlap for c in result.both):.3f}"
    )
    lines.append(
        f"Length ratio (EUR-Lex / MultiEURLEX): median "
        f"{statistics.median(c.length_ratio for c in result.both):.3f}"
    )
    for level in range(3):
        values = [c.label_agreement[level] for c in result.both]
        exact = sum(v == 1.0 for v in values)
        lines.append(
            f"Label level_{level + 1}: mean Jaccard {statistics.mean(values):.3f}, "
            f"exact match {exact}/{len(values)}"
        )
    lines.append(f"Lowest word overlap ({worst}):")
    for c in sorted(result.both, key=lambda c: c.overlap)[:worst]:
        lines.append(
            f"  {c.celex_id}  overlap {c.overlap:.3f}  length ratio {c.length_ratio:.2f}"
        )
    return lines
