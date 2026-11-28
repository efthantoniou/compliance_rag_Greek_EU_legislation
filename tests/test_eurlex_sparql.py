from unittest.mock import MagicMock

import httpx

from agent.ingestion.eurlex.sparql import acts_query, list_acts, parse_acts, run_sparql


def _row(celex, **extra):
    return {"celex": celex, "date": "2009-09-14", **extra}


def test_parse_acts_maps_fields_and_splits_eurovoc():
    rows = [_row(
        "32009L0122",
        inforce="1",
        title="Οδηγία 2009/122/ΕΚ",
        eurovoc="http://eurovoc.europa.eu/893 http://eurovoc.europa.eu/1837",
    )]

    [act] = parse_acts(rows)

    assert act.celex_id == "32009L0122"
    assert act.date == "2009-09-14"
    assert act.title == "Οδηγία 2009/122/ΕΚ"
    assert act.in_force is True
    assert act.eurovoc == ["1837", "893"]


def test_parse_acts_skips_corrigenda_and_duplicates_and_sorts():
    rows = [_row("32009R0002", inforce="0"), _row("32009L0033R(01)"), _row("32009R0001"),
            _row("32009R0002", inforce="1")]

    acts = parse_acts(rows)

    assert [a.celex_id for a in acts] == ["32009R0001", "32009R0002"]
    assert acts[0].in_force is None  # unknown, not "repealed"
    assert acts[1].in_force is False  # first row for an id wins
    assert acts[0].eurovoc == []


def test_acts_query_filters_year_and_types():
    query = acts_query(2024, "RL")
    assert 'STRSTARTS(STR(?celex), "32024")' in query
    assert 'IN ("R", "L")' in query
    assert "work_is_about_concept_eurovoc" in query


def test_run_sparql_flattens_bindings():
    client = MagicMock()
    client.request.return_value = httpx.Response(
        200,
        json={"results": {"bindings": [{"celex": {"type": "literal", "value": "32009L0122"}}]}},
        request=httpx.Request("POST", "https://example.test"),
    )

    assert run_sparql("SELECT ...", client) == [{"celex": "32009L0122"}]
    assert client.request.call_args.kwargs["data"] == {"query": "SELECT ..."}


def test_list_acts_runs_query_and_parses():
    client = MagicMock()
    client.request.return_value = httpx.Response(
        200,
        json={"results": {"bindings": [{"celex": {"value": "32009D0001"}}]}},
        request=httpx.Request("POST", "https://example.test"),
    )

    assert [a.celex_id for a in list_acts(2009, client=client)] == ["32009D0001"]


def test_pdf_items_prefer_pdfa1b_order_documents_and_batch():
    from agent.ingestion.eurlex.sparql import greek_pdf_items, parse_pdf_items

    base = "http://publications.europa.eu/resource/cellar/x"
    rows = [
        {"celex": "A1", "type": "pdf", "item": f"{base}.0002.01/DOC_1"},
        {"celex": "A1", "type": "pdfa1b", "item": f"{base}.0008.01/DOC_10"},
        {"celex": "A1", "type": "pdfa1b", "item": f"{base}.0008.01/DOC_2"},
        {"celex": "A2", "type": "print"},
        {"celex": "A3", "type": "pdf", "item": f"{base}.0003.01/DOC_1"},
    ]
    assert parse_pdf_items(rows) == {
        "A1": [f"{base}.0008.01/DOC_2", f"{base}.0008.01/DOC_10"],
        "A3": [f"{base}.0003.01/DOC_1"],
    }

    client = MagicMock()
    client.request.return_value = httpx.Response(
        200, json={"results": {"bindings": []}},
        request=httpx.Request("POST", "http://x.test"),
    )
    greek_pdf_items([f"3{i:09d}" for i in range(85)], client, batch=40)
    assert client.request.call_count == 3  # the endpoint refuses very large queries


def test_status_query_asks_only_for_in_force_under_a_celex_prefix():
    from agent.ingestion.eurlex.sparql import status_query

    query = status_query("3200")

    assert 'STRSTARTS(STR(?celex), "3200")' in query
    assert "resource_legal_in-force" in query
    assert "expression_title" not in query  # status only: titles make it 4x slower


def test_parse_statuses_maps_flags_and_skips_corrigenda():
    from agent.ingestion.eurlex.sparql import parse_statuses

    rows = [
        {"celex": "32004R0261", "inforce": "1"},
        {"celex": "31991R0295", "inforce": "0"},
        {"celex": "32005L0060", "inforce": "false"},
        {"celex": "32009L0033R(01)", "inforce": "1"},
    ]

    assert parse_statuses(rows) == {
        "32004R0261": True, "31991R0295": False, "32005L0060": False,
    }
