"""List EU acts and their metadata from the Publications Office SPARQL endpoint
(public, no auth). The text itself comes from fetch.py."""

from dataclasses import dataclass, field

import httpx

from agent.ingestion.eurlex.http import request

SPARQL_URL = "https://publications.europa.eu/webapi/rdf/sparql"
EUROVOC_PREFIX = "http://eurovoc.europa.eu/"
GREEK = "http://publications.europa.eu/resource/authority/language/ELL"


@dataclass
class ActMeta:
    celex_id: str
    date: str | None  # ISO date of the act
    title: str
    in_force: bool | None
    eurovoc: list[str] = field(default_factory=list)  # descriptor ids, e.g. "1837"


def run_sparql(query: str, client: httpx.Client | None = None) -> list[dict[str, str]]:
    """Run a SELECT query; each row maps variable -> plain string value."""
    client = client or httpx.Client(timeout=180)
    response = request(
        client,
        "POST",
        SPARQL_URL,
        data={"query": query},
        headers={"Accept": "application/sparql-results+json"},
    )
    response.raise_for_status()
    bindings = response.json()["results"]["bindings"]
    return [{k: v["value"] for k, v in row.items()} for row in bindings]


def acts_query(year: int, types: str) -> str:
    """Sector-3 acts (legislation) of the given CELEX types adopted in `year`,
    tagged with at least one EUROVOC concept, as MultiEURLEX selects them.
    Corrigenda (CELEX ids like 32009L0033R(01)) are left out."""
    type_list = ", ".join(f'"{t}"' for t in types)
    return f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?celex ?date ?inforce (SAMPLE(?t) AS ?title)
       (GROUP_CONCAT(DISTINCT ?ev; separator=" ") AS ?eurovoc) WHERE {{
  ?w cdm:resource_legal_id_celex ?celex ;
     cdm:work_date_document ?date ;
     cdm:work_is_about_concept_eurovoc ?ev .
  FILTER(STRSTARTS(STR(?celex), "3{year}") && !CONTAINS(STR(?celex), "("))
  FILTER(SUBSTR(STR(?celex), 6, 1) IN ({type_list}))
  OPTIONAL {{ ?w cdm:resource_legal_in-force ?inforce }}
  OPTIONAL {{
    ?e cdm:expression_belongs_to_work ?w ;
       cdm:expression_uses_language <{GREEK}> ;
       cdm:expression_title ?t .
  }}
}} GROUP BY ?celex ?date ?inforce"""


def parse_acts(rows: list[dict[str, str]]) -> list[ActMeta]:
    acts: dict[str, ActMeta] = {}
    for row in rows:
        celex_id = row["celex"]
        if "(" in celex_id or celex_id in acts:
            continue
        in_force = row.get("inforce")
        acts[celex_id] = ActMeta(
            celex_id=celex_id,
            date=row.get("date"),
            title=row.get("title", ""),
            in_force=None if in_force is None else in_force in ("1", "true"),
            eurovoc=sorted(
                uri.removeprefix(EUROVOC_PREFIX) for uri in row.get("eurovoc", "").split()
            ),
        )
    return sorted(acts.values(), key=lambda a: a.celex_id)


def list_acts(year: int, types: str = "RLD", client: httpx.Client | None = None) -> list[ActMeta]:
    return parse_acts(run_sparql(acts_query(year, types), client))


def status_query(prefix: str) -> str:
    """In-force flag of every act whose CELEX id starts with `prefix` (e.g.
    "3200" for the 2000s). Status only: a decade answers in ~11 s, where the
    full listing with titles and EUROVOC tags takes ~45 s per year."""
    return f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?celex ?inforce WHERE {{
  ?w cdm:resource_legal_id_celex ?celex ;
     cdm:resource_legal_in-force ?inforce .
  FILTER(STRSTARTS(STR(?celex), "{prefix}") && !CONTAINS(STR(?celex), "("))
}}"""


def parse_statuses(rows: list[dict[str, str]]) -> dict[str, bool]:
    return {
        row["celex"]: row["inforce"] in ("1", "true")
        for row in rows
        if "(" not in row["celex"]
    }


def list_statuses(prefix: str, client: httpx.Client | None = None) -> dict[str, bool]:
    """celex id -> in force, for the acts under `prefix` that carry the flag.
    Acts without it are absent, not False."""
    return parse_statuses(run_sparql(status_query(prefix), client))


# Manifestation types holding a downloadable PDF, best first. "pdfa1b" is the
# archival scan with a Unicode text layer; plain "pdf" (1998-2001) sometimes
# uses a legacy font (see pdf.py). "print" has no downloadable item.
_PDF_TYPES = ("pdfa1b", "pdfa2a", "pdf", "pdfx")


def pdf_items_query(celex_ids: list[str]) -> str:
    values = " ".join(f'"{c}"^^<http://www.w3.org/2001/XMLSchema#string>' for c in celex_ids)
    return f"""PREFIX cdm: <http://publications.europa.eu/ontology/cdm#>
SELECT ?celex ?type ?item WHERE {{
  VALUES ?celex {{ {values} }}
  ?w cdm:resource_legal_id_celex ?celex .
  ?e cdm:expression_belongs_to_work ?w ;
     cdm:expression_uses_language <{GREEK}> .
  ?m cdm:manifestation_manifests_expression ?e ;
     cdm:manifestation_type ?type .
  OPTIONAL {{ ?item cdm:item_belongs_to_manifestation ?m }}
}}"""


def parse_pdf_items(rows: list[dict[str, str]]) -> dict[str, list[str]]:
    """celex id -> the item URLs of its best PDF manifestation, in document
    order (DOC_1, DOC_2, ... DOC_10). Acts with no PDF item are left out."""
    by_type: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        if row.get("type") in _PDF_TYPES and row.get("item"):
            by_type.setdefault(row["celex"], {}).setdefault(row["type"], []).append(row["item"])

    def doc_number(url: str) -> int:
        tail = url.rsplit("_", 1)[-1]
        return int(tail) if tail.isdigit() else 0

    items = {}
    for celex_id, types in by_type.items():
        best = next(t for t in _PDF_TYPES if t in types)
        items[celex_id] = sorted(set(types[best]), key=doc_number)
    return items


def greek_pdf_items(
    celex_ids: list[str], client: httpx.Client | None = None, batch: int = 40
) -> dict[str, list[str]]:
    """Greek PDF item URLs for the given acts. Queried in small batches: the
    endpoint answers 403 to a query naming a few hundred ids."""
    client = client or httpx.Client(timeout=180)
    items: dict[str, list[str]] = {}
    for start in range(0, len(celex_ids), batch):
        rows = run_sparql(pdf_items_query(celex_ids[start : start + batch]), client)
        items.update(parse_pdf_items(rows))
    return items
