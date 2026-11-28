"""MCP server exposing the Compliance RAG backend as tools.

A thin HTTP client of the already-running FastAPI backend (see
`backend/routes.py`) — no model or database loading happens in this process,
so it starts instantly and requires the backend (and its SurrealDB/llama.cpp
dependencies) to already be up. Point it at a non-default backend with the
`COMPLIANCE_RAG_BACKEND_URL` environment variable.

Run directly (stdio transport, for Claude Desktop / Claude Code):
    uv run python -m mcp_server.server
"""

import json
import os

import httpx
from mcp.server.fastmcp import FastMCP

BACKEND_URL = os.environ.get("COMPLIANCE_RAG_BACKEND_URL", "http://localhost:9000")

# `ask`/`check` stream an answer through a local LLM and can take a while,
# especially on first use (reranker model download/load); search/labels/health
# are quick but share the same client for simplicity.
_TIMEOUT = httpx.Timeout(10.0, read=180.0)

mcp = FastMCP("compliance-rag")


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=BACKEND_URL, timeout=_TIMEOUT)


async def _get(path: str, params: dict | None = None) -> dict:
    async with _client() as client:
        resp = await client.get(path, params=params)
        resp.raise_for_status()
        return resp.json()


async def _post(path: str, payload: dict) -> dict:
    async with _client() as client:
        resp = await client.post(path, json=payload)
        resp.raise_for_status()
        return resp.json()


async def _stream_answer(path: str, payload: dict) -> str:
    """POST to an SSE endpoint (`/api/ask` or `/api/check`) and collect the
    streamed `token` frames into one string, raising on an `error` frame."""
    parts: list[str] = []
    error: str | None = None
    event_type = "message"
    data_lines: list[str] = []

    def flush() -> None:
        nonlocal event_type, data_lines, error
        if not data_lines:
            return
        data = json.loads("\n".join(data_lines))
        if event_type == "token":
            parts.append(data["text"])
        elif event_type == "error":
            error = data["message"]
        event_type, data_lines = "message", []

    async with _client() as client:
        async with client.stream("POST", path, json=payload) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line == "":
                    flush()
                elif line.startswith("event:"):
                    event_type = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())
            flush()

    if error:
        raise RuntimeError(f"Backend error: {error}")
    return "".join(parts)


@mcp.tool()
async def search_legislation(
    query: str,
    page: int = 1,
    page_size: int = 10,
    label: str | None = None,
    in_force_only: bool = True,
    year_from: int | None = None,
    year_to: int | None = None,
) -> str:
    """Hybrid (vector + BM25 + cross-encoder rerank) search over the Greek/EU
    legislation corpus. No LLM is involved — fast, raw retrieval for inspecting
    what the index returns. Only passages scoring at least 0.55 count; each
    document is returned once (its best passage, with how many of its passages
    matched), best first, a page at a time, with CELEX ids and EUROVOC domains.

    Args:
        query: Search query. Greek queries work best since the corpus is Greek
            EU-legislation text, but the embedding model is multilingual.
        page: 1-based page number; the header line says how many pages exist.
        page_size: Passages per page (1-50).
        label: Optional EUROVOC level_1 domain id to restrict results to (see
            `list_legislation_labels`).
        in_force_only: Leave out acts known to be repealed or expired (default).
            Set False to include historical law.
        year_from: Only acts dated in or after this year.
        year_to: Only acts dated in or before this year.
    """
    data = await _post(
        "/api/search",
        {
            "query": query, "page": page, "page_size": page_size, "label": label,
            "in_force_only": in_force_only, "year_from": year_from, "year_to": year_to,
        },
    )
    results = data["results"]
    if not results:
        return "No relevant passages found."
    first = (data["page"] - 1) * data["page_size"] + 1
    last = first + len(results) - 1
    pages = -(-data["total"] // data["page_size"])  # ceiling division
    blocks = [f"Results {first}-{last} of {data['total']} (page {data['page']} of {pages})."]
    for i, r in enumerate(results, start=first):
        domains = ", ".join(c["el"] for c in r["labels"]) or "none"
        matches = r.get("matches", 1)
        status = {True: "in force", False: "NO LONGER IN FORCE"}.get(r.get("in_force"))
        details = "; ".join(p for p in (r.get("date"), status) if p)
        title = r.get("title") or ""
        if details:
            title = f"{title} ({details})".strip()
        blocks.append(
            f"[{i}] celex_id={r['celex_id']} matching_passages={matches} "
            f"domains=[{domains}]\n" + (f"{title}\n" if title else "") + r["text"]
        )
    return "\n\n".join(blocks)


@mcp.tool()
async def ask_legislation(question: str) -> str:
    """Ask a natural-language question about Greek/EU legislation. A
    search-and-answer agent retrieves relevant passages and writes an answer
    with `[celex_id]` citations. If nothing relevant is found, it says so
    rather than guessing. Single-turn (no conversation memory). Runs a local
    LLM, so it is much slower than `search_legislation`.

    Args:
        question: The question, e.g. in Greek or English.
    """
    return await _stream_answer("/api/ask", {"question": question})


@mcp.tool()
async def check_document(document: str) -> str:
    """Paste a policy document's text; an agent extracts its topics and
    surfaces the closest-matching Greek/EU regulation(s) for each. It only
    surfaces relevant law — it never declares the document compliant or
    non-compliant. Runs a local LLM, so it is much slower than
    `search_legislation`.

    Args:
        document: The full text of the policy document to check.
    """
    return await _stream_answer("/api/check", {"document": document})


@mcp.tool()
async def list_legislation_labels() -> str:
    """List the 21 EUROVOC level_1 domains (broad legal subject areas) that
    can be passed as the `label` filter to `search_legislation`."""
    data = await _get("/api/labels")
    return "\n".join(f"{c['id']}: {c['el']} / {c['en']}" for c in data["labels"])


@mcp.tool()
async def check_service_health() -> str:
    """Check whether the Compliance RAG backend's dependencies (SurrealDB and
    the local llama.cpp server) are reachable."""
    data = await _get("/api/health")
    return json.dumps(data)


if __name__ == "__main__":
    mcp.run()
