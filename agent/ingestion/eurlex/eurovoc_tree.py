"""Map an act's EUROVOC descriptors to the three label levels MultiEURLEX uses:
descriptor -broader*-> top concept (level_3) -topConceptOf-> microthesaurus
(level_2) -domain-> domain (level_1). The hierarchy is fetched once from the
SPARQL endpoint and cached as JSON."""

import json
from dataclasses import dataclass
from pathlib import Path

import httpx

from agent.ingestion.eurlex.sparql import EUROVOC_PREFIX, run_sparql

DEFAULT_CACHE_PATH = Path("data/eurovoc_hierarchy.json")

_PREFIX = "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"
_BROADER = _PREFIX + (
    "SELECT DISTINCT ?c ?b WHERE "
    "{ ?c skos:inScheme <http://eurovoc.europa.eu/100141> ; skos:broader ?b . }"
)
_TOP_CONCEPTS = _PREFIX + (
    "SELECT DISTINCT ?c ?mt WHERE { ?c skos:topConceptOf ?mt . "
    "?mt a <http://eurovoc.europa.eu/schema#MicroThesaurus> . }"
)
_DOMAINS = (
    "SELECT DISTINCT ?mt ?d WHERE { ?mt a <http://eurovoc.europa.eu/schema#MicroThesaurus> ; "
    "<http://eurovoc.europa.eu/schema#domain> ?d . }"
)


def _id(uri: str) -> str:
    return uri.removeprefix(EUROVOC_PREFIX)


@dataclass
class Hierarchy:
    broader: dict[str, list[str]]  # concept -> its broader concepts
    top: dict[str, list[str]]  # top concept -> microthesauri it heads
    domain: dict[str, str]  # microthesaurus -> domain

    def levels(self, descriptors: list[str]) -> tuple[list[str], list[str], list[str]]:
        """(level_1, level_2, level_3) ids for a document's descriptors."""
        l3: list[str] = []
        for descriptor in descriptors:
            for concept in self._tops_above(descriptor):
                if concept not in l3:
                    l3.append(concept)
        l2 = list(dict.fromkeys(mt for c in l3 for mt in self.top[c]))
        l1 = list(dict.fromkeys(self.domain[mt] for mt in l2 if mt in self.domain))
        return l1, l2, l3

    def _tops_above(self, concept: str) -> list[str]:
        # A descriptor can sit under several broader terms (polyhierarchy), so
        # every top concept it reaches counts.
        tops: list[str] = []
        seen: set[str] = set()
        stack = [concept]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            if current in self.top:
                tops.append(current)
            stack.extend(self.broader.get(current, []))
        return sorted(tops)


def fetch_hierarchy(client: httpx.Client | None = None) -> Hierarchy:
    broader: dict[str, list[str]] = {}
    for row in run_sparql(_BROADER, client):
        broader.setdefault(_id(row["c"]), []).append(_id(row["b"]))
    top: dict[str, list[str]] = {}
    for row in run_sparql(_TOP_CONCEPTS, client):
        top.setdefault(_id(row["c"]), []).append(_id(row["mt"]))
    domain = {_id(row["mt"]): _id(row["d"]) for row in run_sparql(_DOMAINS, client)}
    return Hierarchy(broader=broader, top=top, domain=domain)


def load_hierarchy(
    cache_path: Path = DEFAULT_CACHE_PATH, client: httpx.Client | None = None
) -> Hierarchy:
    if cache_path.exists():
        return Hierarchy(**json.loads(cache_path.read_text(encoding="utf-8")))
    hierarchy = fetch_hierarchy(client)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(hierarchy.__dict__), encoding="utf-8")
    return hierarchy
