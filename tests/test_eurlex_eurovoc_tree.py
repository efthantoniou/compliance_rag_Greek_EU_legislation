import json

from agent.ingestion.eurlex.eurovoc_tree import Hierarchy, load_hierarchy


def _hierarchy() -> Hierarchy:
    # d1 -> b1 -> T1 (mt A, domain X); d2 sits under two top concepts (T1, T2);
    # T2 is itself a descriptor and heads two microthesauri (B in X, C in Y).
    return Hierarchy(
        broader={"d1": ["b1"], "b1": ["T1"], "d2": ["T1", "T2"]},
        top={"T1": ["A"], "T2": ["B", "C"]},
        domain={"A": "X", "B": "X", "C": "Y"},
    )


def test_levels_walks_broader_chain_to_top_concept():
    assert _hierarchy().levels(["d1"]) == (["X"], ["A"], ["T1"])


def test_levels_counts_every_parent_chain_and_dedupes():
    l1, l2, l3 = _hierarchy().levels(["d1", "d2"])
    assert l3 == ["T1", "T2"]
    assert l2 == ["A", "B", "C"]
    assert l1 == ["X", "Y"]


def test_top_concept_used_directly_and_unknown_ignored():
    assert _hierarchy().levels(["T2", "nope"]) == (["X", "Y"], ["B", "C"], ["T2"])


def test_load_hierarchy_reads_cache_without_network(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps(_hierarchy().__dict__), encoding="utf-8")

    assert load_hierarchy(path, client=None).levels(["d1"]) == (["X"], ["A"], ["T1"])
