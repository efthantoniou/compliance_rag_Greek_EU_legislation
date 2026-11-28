from agent.ingestion.eurlex.compare import (
    MultiEurlexRow,
    compare,
    jaccard,
    summary_lines,
    word_overlap,
)
from models import Document


def test_word_overlap_ignores_line_breaks_and_counts_repeats():
    assert word_overlap("α β\nγ", "α β γ") == 1.0
    assert word_overlap("α α", "α") == 2 / 3
    assert word_overlap("", "") == 1.0


def test_jaccard():
    assert jaccard(["a", "b"], ["b", "c"]) == 1 / 3
    assert jaccard([], []) == 1.0


def test_compare_splits_coverage_and_scores_overlap():
    reference = {
        "A1": MultiEurlexRow("A1", "α β", (["1"], ["2"], ["3"])),
        "A2": MultiEurlexRow("A2", None, ([], [], [])),
        "A3": MultiEurlexRow("A3", "γ", ([], [], [])),
    }
    documents = [
        Document(celex_id="A1", text="α β", labels=["1"], labels_l2=["2", "9"], labels_l3=["3"]),
        Document(celex_id="A2", text="δ", labels=[]),
        Document(celex_id="A4", text="ε", labels=[]),
    ]

    result = compare(documents, reference)

    [a1] = result.both
    assert a1.celex_id == "A1"
    assert a1.overlap == 1.0
    assert a1.label_agreement == (1.0, 0.5, 1.0)
    assert result.multi_eurlex_without_greek == ["A2"]
    assert result.only_multi_eurlex == ["A3"]
    assert result.only_eurlex == ["A4"]
    assert any("exact match 1/1" in line for line in summary_lines(result))
