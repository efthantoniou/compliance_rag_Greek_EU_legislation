"""Load acts straight from EUR-Lex: metadata and EUROVOC tags over SPARQL, the
Greek text from the Publications Office, by CELEX id."""

from agent.ingestion.eurlex.loader import IngestReport, load_eurlex_documents

__all__ = ["IngestReport", "load_eurlex_documents"]
