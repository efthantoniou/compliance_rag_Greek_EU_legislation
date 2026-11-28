"""Prompted-output tool loop: the model path for models (e.g. Krikri) whose
tool-call output llama.cpp's native parser rejects.

Phase 1 (planner): a PromptedOutput agent returns a SearchAction or Done per
turn; we run search ourselves and feed results back. Phase 2 (writer): a plain
agent streams the final answer token-by-token. Pure and injectable — no model
or DB is imported by ``run_prompted``, so it is unit-testable with fakes.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic_ai.exceptions import UnexpectedModelBehavior

from agent.core.actions import Done
from agent.core.deps import search_regulations
from agent.core.factory import build_planner_agent, build_writer_agent
from agent.core.prompts import (
    PLANNER_ASK,
    PLANNER_CHECK,
    WRITER_ASK,
    WRITER_CHECK,
)


# Per-document preview text sent to the UI with each search; the full chunk
# only goes to the writer.
SNIPPET_CHARS = 280


@dataclass
class ToolCall:
    query: str
    celex_ids: list[str] = field(default_factory=list)
    snippets: dict[str, str] = field(default_factory=dict)  # celex_id -> best chunk preview
    # celex_id -> {"title", "date", "in_force"}, so the UI can name each act
    acts: dict[str, dict] = field(default_factory=dict)


def _acts(chunks: list) -> dict[str, dict]:
    return {
        c.celex_id: {"title": c.title, "date": c.date, "in_force": c.in_force}
        for c in chunks
    }


_STATUS = {True: "in force", False: "NO LONGER IN FORCE"}


def act_header(chunk) -> str:
    """`[celex_id] title (date; status)` — what the models see above a passage,
    so they can name the act and tell repealed law from current law. Rows
    without metadata (MultiEURLEX) get the bare `[celex_id]`."""
    details = "; ".join(
        part for part in (chunk.date, _STATUS.get(chunk.in_force)) if part
    )
    header = f"[{chunk.celex_id}]"
    if chunk.title:
        header += f" {chunk.title}"
    if details:
        header += f" ({details})"
    return header


def _snippets(chunks: list) -> dict[str, str]:
    snippets: dict[str, str] = {}
    for c in chunks:  # ranked best-first, so the first chunk per document wins
        if c.celex_id not in snippets:
            text = c.text.strip()
            snippets[c.celex_id] = text if len(text) <= SNIPPET_CHARS else text[:SNIPPET_CHARS] + "…"
    return snippets


@dataclass
class Token:
    text: str


def _planner_feedback(query: str, chunks: list) -> str:
    if not chunks:
        return f"Search for '{query}' returned no results."
    lines = "\n".join(f"{act_header(c)}\n{c.text[:200]}" for c in chunks)
    return f"Results for '{query}':\n{lines}\n\nDecide the next action."


# A follow-up question carries the conversation so far. Only the most recent
# turns, and each earlier answer only up to a point: enough to resolve "that
# regulation" or "and for buses?", without crowding out the passages in the
# 32k context.
MAX_TURNS = 4
MAX_ANSWER_CHARS = 1500


def format_conversation(conversation: Sequence) -> str:
    """Earlier turns (objects with .question and .answer), oldest first."""
    lines = []
    for turn in list(conversation)[-MAX_TURNS:]:
        answer = turn.answer.strip()
        if len(answer) > MAX_ANSWER_CHARS:
            answer = answer[:MAX_ANSWER_CHARS] + "…"
        lines.append(f"User: {turn.question.strip()}\nAssistant: {answer}")
    return "\n\n".join(lines)


def _with_conversation(conversation: Sequence, label: str, user_prompt: str) -> str:
    earlier = format_conversation(conversation)
    if not earlier:
        return user_prompt
    return f"Earlier in this conversation:\n{earlier}\n\n{label}\n{user_prompt}"


def format_writer_prompt(user_prompt: str, chunks: list, conversation: Sequence = ()) -> str:
    if chunks:
        context = "\n\n".join(f"{act_header(c)}\n{c.text}" for c in chunks)
    else:
        context = "(no relevant passages were retrieved)"
    if format_conversation(conversation):
        question = _with_conversation(conversation, "Question to answer now:", user_prompt)
    else:
        question = f"Question/Document:\n{user_prompt}"
    return f"{question}\n\nRetrieved passages:\n{context}"


async def run_prompted(
    planner,
    writer,
    search_fn: Callable[[str, int], list],
    user_prompt: str,
    max_search_iters: int,
    conversation: Sequence = (),
) -> AsyncIterator["ToolCall | Token"]:
    history: list = []
    collected: list = []
    # The planner sees earlier turns so it can turn a follow-up into a search
    # query that stands on its own; the new question comes last.
    next_input = _with_conversation(conversation, "New question:", user_prompt)

    for _ in range(max_search_iters):
        try:
            result = await planner.run(next_input, message_history=history)
        except UnexpectedModelBehavior:
            # The planner could not produce a parseable SearchAction/Done even
            # after retries. Stop planning and answer with what we have (spec §4).
            break
        history = result.all_messages()
        action = result.output
        if isinstance(action, Done):
            break
        # SearchAction
        chunks = search_fn(action.query, action.top_k)
        collected.extend(chunks)
        yield ToolCall(
            query=action.query,
            celex_ids=[c.celex_id for c in chunks],
            snippets=_snippets(chunks),
            acts=_acts(chunks),
        )
        next_input = _planner_feedback(action.query, chunks)

    writer_prompt = format_writer_prompt(user_prompt, collected, conversation)
    async with writer.run_stream(writer_prompt) as stream:
        async for delta in stream.stream_text(delta=True):
            yield Token(text=delta)


_PLANNER = {"ask": PLANNER_ASK, "check": PLANNER_CHECK}
_WRITER = {"ask": WRITER_ASK, "check": WRITER_CHECK}


async def prompted_events(
    config,
    deps,
    user_prompt: str,
    kind: Literal["ask", "check"],
    conversation: Sequence = (),
) -> AsyncIterator["ToolCall | Token"]:
    """`conversation`: earlier turns of an Ask conversation (objects with
    .question and .answer), oldest first; empty for a first question."""
    planner = build_planner_agent(config, _PLANNER[kind])
    writer = build_writer_agent(config, _WRITER[kind])

    def search_fn(query: str, top_k: int) -> list:
        return search_regulations(deps, query, top_k)

    async for event in run_prompted(
        planner, writer, search_fn, user_prompt, config.max_search_iters, conversation
    ):
        yield event
