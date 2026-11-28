from unittest.mock import MagicMock, patch

from agent.ingestion.eurlex.eurovoc_tree import Hierarchy
from agent.ingestion.eurlex.loader import load_eurlex_documents
from agent.ingestion.eurlex.sparql import ActMeta

_ACT_HTML = '<html><body><div id="TexteOnly"><p>Άρθρο 1</p></div></body></html>'


def test_load_builds_documents_and_reports_gaps(tmp_path):
    acts = [
        ActMeta("A1", "2009-01-02", "Τίτλος", True, ["d1"]),
        ActMeta("A2", "2009-01-03", "", None, []),
        ActMeta("A3", "2009-01-04", "", False, []),
    ]
    fetcher = MagicMock()
    fetcher.greek_html.side_effect = [_ACT_HTML, None, "<html><body>nothing</body></html>"]
    fetcher.pdf_text.return_value = None
    hierarchy = Hierarchy(broader={"d1": ["T"]}, top={"T": ["M"]}, domain={"M": "D"})

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy", return_value=hierarchy):
        documents, report = load_eurlex_documents(2009, fetcher=fetcher)

    [doc] = documents
    assert doc.celex_id == "A1"
    assert doc.text == "Άρθρο 1"
    assert (doc.labels, doc.labels_l2, doc.labels_l3) == (["D"], ["M"], ["T"])
    assert (doc.title, doc.date, doc.in_force) == ("Τίτλος", "2009-01-02", True)
    assert report.listed == 3
    assert report.loaded == 1
    assert report.missing == ["A2"]
    assert report.empty == ["A3"]


def test_limit_applies_before_fetching():
    acts = [ActMeta(f"A{i}", None, "", None, []) for i in range(5)]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.return_value = None

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy"):
        _, report = load_eurlex_documents(2009, limit=2, fetcher=fetcher)

    assert report.listed == 2
    assert fetcher.greek_html.call_count == 2


def test_load_prefetches_in_parallel_before_parsing():
    acts = [ActMeta(f"A{i}", None, "", None, []) for i in range(3)]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.return_value = None

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy"):
        load_eurlex_documents(2009, fetcher=fetcher)

    fetcher.prefetch.assert_called_once_with(["A0", "A1", "A2"])


def test_load_falls_back_to_pdf_text_when_no_html():
    acts = [ActMeta("A1", None, "", None, []), ActMeta("A2", None, "", None, [])]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.side_effect = lambda cid: "Άρθρο 1\n\nΚείμενο." if cid == "A1" else None
    hierarchy = Hierarchy(broader={}, top={}, domain={})

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy", return_value=hierarchy):
        documents, report = load_eurlex_documents(1997, fetcher=fetcher)

    [doc] = documents
    assert doc.text == "Άρθρο 1\nΚείμενο."
    assert report.from_pdf == ["A1"]
    assert report.missing == ["A2"]


def test_load_skips_pdf_text_that_needs_ocr():
    acts = [ActMeta("A1", None, "", None, [])]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.return_value = "των αντιπροσωπευτικ)ν τιµ)ν κατ+ την εισαγωγ, Κοιν0τητα/"

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy"):
        documents, report = load_eurlex_documents(1999, fetcher=fetcher)

    assert documents == []
    assert report.needs_ocr == ["A1"]
    assert report.from_pdf == []


def test_exclude_skips_stored_acts_before_fetching():
    acts = [ActMeta(f"A{i}", None, "", None, []) for i in range(3)]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.return_value = None

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy"):
        _, report = load_eurlex_documents(2009, fetcher=fetcher, exclude={"A0", "A2"})

    fetcher.prefetch.assert_called_once_with(["A1"])
    assert report.listed == 3 and report.skipped == 2


def test_retry_missing_forgets_stale_markers_before_prefetching():
    acts = [ActMeta("A1", None, "", None, [])]
    fetcher = MagicMock()
    fetcher.greek_html.return_value = None
    fetcher.pdf_text.return_value = None
    fetcher.forget_missing.return_value = ["A1"]

    with patch("agent.ingestion.eurlex.loader.list_acts", return_value=acts), \
         patch("agent.ingestion.eurlex.loader.load_hierarchy"):
        _, report = load_eurlex_documents(2026, fetcher=fetcher, retry_missing_after_days=1)

    fetcher.forget_missing.assert_called_once_with(["A1"], older_than_days=1)
    assert fetcher.method_calls.index(
        next(c for c in fetcher.method_calls if c[0] == "forget_missing")
    ) < fetcher.method_calls.index(next(c for c in fetcher.method_calls if c[0] == "prefetch"))
    assert report.retried == ["A1"]
