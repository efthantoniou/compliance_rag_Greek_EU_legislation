import pytest

from agent.core.actions import SearchAction, Done


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_search_action_defaults():
    a = SearchAction(query="φορολογία")
    assert a.query == "φορολογία"
    assert a.top_k == 5


def test_done_is_constructable():
    assert Done() is not None


def test_prompt_variants_exist_and_mention_protocol():
    from agent.core import prompts

    assert "SearchAction" in prompts.PLANNER_ASK
    assert "Done" in prompts.PLANNER_ASK
    assert "SearchAction" in prompts.PLANNER_CHECK
    # writer prompts keep the citation / no-compliance guidance
    assert "celex_id" in prompts.WRITER_ASK
    assert "compliant" in prompts.WRITER_CHECK


class _Chunk:
    def __init__(self, celex_id, text, title="", date=None, in_force=None):
        self.celex_id = celex_id
        self.text = text
        self.title = title
        self.date = date
        self.in_force = in_force


class _Result:
    def __init__(self, output):
        self.output = output

    def all_messages(self):
        return []


class _FakePlanner:
    """Returns queued outputs; records the prompts it was called with."""

    def __init__(self, outputs):
        self._outputs = list(outputs)
        self.prompts = []

    async def run(self, prompt, message_history=None):
        self.prompts.append(prompt)
        return _Result(self._outputs.pop(0))


class _FakeStream:
    def __init__(self, tokens):
        self._tokens = tokens

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def stream_text(self, delta=True):
        for t in self._tokens:
            yield t


class _FakeWriter:
    def __init__(self, tokens):
        self._tokens = tokens
        self.prompt = None

    def run_stream(self, prompt, message_history=None):
        self.prompt = prompt
        return _FakeStream(self._tokens)


async def _drain(agen):
    return [ev async for ev in agen]


@pytest.mark.anyio
async def test_loop_searches_then_streams():
    from agent.core.loop import ToolCall, Token, run_prompted

    planner = _FakePlanner([SearchAction(query="q1", top_k=3), Done()])
    writer = _FakeWriter(["Hel", "lo"])
    searched = []

    def search_fn(q, k):
        searched.append((q, k))
        return [_Chunk("CELEX1", "text one")]

    events = await _drain(
        run_prompted(planner, writer, search_fn, "user question", max_search_iters=5)
    )
    assert searched == [("q1", 3)]
    tool_calls = [e for e in events if isinstance(e, ToolCall)]
    assert len(tool_calls) == 1
    assert tool_calls[0].query == "q1"
    assert tool_calls[0].celex_ids == ["CELEX1"]
    assert [e.text for e in events if isinstance(e, Token)] == ["Hel", "lo"]
    assert "CELEX1" in writer.prompt


@pytest.mark.anyio
async def test_loop_respects_max_iters():
    from agent.core.loop import ToolCall, Token, run_prompted

    planner = _FakePlanner([SearchAction(query=f"q{i}") for i in range(10)])
    writer = _FakeWriter(["done"])

    def search_fn(q, k):
        return []

    events = await _drain(
        run_prompted(planner, writer, search_fn, "u", max_search_iters=2)
    )
    tool_calls = [e for e in events if isinstance(e, ToolCall)]
    assert len(tool_calls) == 2  # capped
    assert [e.text for e in events if isinstance(e, Token)] == ["done"]


@pytest.mark.anyio
async def test_loop_falls_back_to_writer_on_planner_parse_failure():
    from pydantic_ai.exceptions import UnexpectedModelBehavior

    from agent.core.loop import ToolCall, Token, run_prompted

    class _FailingPlanner:
        async def run(self, prompt, message_history=None):
            raise UnexpectedModelBehavior("could not parse output")

    writer = _FakeWriter(["fallback answer"])
    events = await _drain(
        run_prompted(_FailingPlanner(), writer, lambda q, k: [], "u", max_search_iters=5)
    )
    # no tool calls happened, but the writer still produced an answer
    assert not [e for e in events if isinstance(e, ToolCall)]
    assert [e.text for e in events if isinstance(e, Token)] == ["fallback answer"]


@pytest.mark.anyio
async def test_loop_zero_search_answers_directly():
    from agent.core.loop import ToolCall, Token, run_prompted

    planner = _FakePlanner([Done()])
    writer = _FakeWriter(["ans"])
    events = await _drain(
        run_prompted(planner, writer, lambda q, k: [], "u", max_search_iters=5)
    )
    assert not [e for e in events if isinstance(e, ToolCall)]
    assert [e.text for e in events if isinstance(e, Token)] == ["ans"]


def test_format_writer_prompt_with_and_without_chunks():
    from agent.core.loop import format_writer_prompt

    with_chunks = format_writer_prompt("Q", [_Chunk("CX", "body")])
    assert "Q" in with_chunks and "CX" in with_chunks and "body" in with_chunks
    empty = format_writer_prompt("Q", [])
    assert "Q" in empty


@pytest.mark.anyio
async def test_prompted_events_wires_agents_and_search(monkeypatch):
    from types import SimpleNamespace

    import agent.core.loop as loop_mod
    from agent.core.loop import Token

    calls = {}

    def fake_planner(config, instructions):
        calls["planner_instructions"] = instructions
        return _FakePlanner([Done()])

    def fake_writer(config, instructions):
        calls["writer_instructions"] = instructions
        return _FakeWriter(["ok"])

    monkeypatch.setattr(loop_mod, "build_planner_agent", fake_planner)
    monkeypatch.setattr(loop_mod, "build_writer_agent", fake_writer)
    monkeypatch.setattr(loop_mod, "search_regulations", lambda deps, q, k: [])

    config = SimpleNamespace(max_search_iters=5)
    events = [
        ev
        async for ev in loop_mod.prompted_events(
            config, deps=object(), user_prompt="u", kind="ask"
        )
    ]
    assert [e.text for e in events if isinstance(e, Token)] == ["ok"]
    assert "SearchAction" in calls["planner_instructions"]  # PLANNER_ASK selected
    assert "celex_id" in calls["writer_instructions"]  # WRITER_ASK selected


@pytest.mark.anyio
async def test_prompted_sse_frames(monkeypatch):
    import backend.streaming as streaming_mod

    async def fake_events(config, deps, user_prompt, kind, conversation=()):
        from agent.core.loop import ToolCall, Token

        yield ToolCall(query="q")
        yield Token(text="A")

    monkeypatch.setattr(streaming_mod, "prompted_events", fake_events)

    frames = [
        f
        async for f in streaming_mod.prompted_sse_events(
            config=object(), deps=object(), prompt="u", kind="ask"
        )
    ]
    joined = "".join(frames)
    assert "event: status" in joined
    assert "event: tool" in joined and '"query": "q"' in joined
    assert "event: token" in joined and '"text": "A"' in joined
    assert "event: done" in joined


@pytest.mark.anyio
async def test_prompted_sse_sanitizes_errors(monkeypatch):
    import backend.streaming as streaming_mod

    async def boom(config, deps, user_prompt, kind, conversation=()):
        raise RuntimeError("secret internals")
        yield  # pragma: no cover

    monkeypatch.setattr(streaming_mod, "prompted_events", boom)
    frames = [
        f
        async for f in streaming_mod.prompted_sse_events(
            config=object(), deps=object(), prompt="u", kind="ask"
        )
    ]
    joined = "".join(frames)
    assert "event: error" in joined
    assert "secret internals" not in joined


def test_writer_prompts_specify_bracketed_citation_format():
    # Without an explicit format the model wrote "(celex_id: 32004R2230, ...)",
    # leaking the field name into the answer. The frontend links `[id]` only.
    from agent.core import prompts

    for prompt in (prompts.WRITER_ASK, prompts.WRITER_CHECK):
        assert "[32016R0679]" in prompt
        assert "never write the word" in prompt
        # It also put paragraph refs inside the brackets: "[32004R2230 (παρ. 1)]".
        assert "after the closing bracket" in prompt


@pytest.mark.anyio
async def test_loop_tool_call_carries_one_snippet_per_document():
    # The UI previews a cited document; the first (best-ranked) chunk per
    # document is the snippet, trimmed so the stream stays small.
    from agent.core.loop import SNIPPET_CHARS, ToolCall, run_prompted

    planner = _FakePlanner([SearchAction(query="q1", top_k=3), Done()])
    writer = _FakeWriter(["ok"])
    long_text = "λ" * (SNIPPET_CHARS + 50)

    def search_fn(q, k):
        return [_Chunk("A1", long_text), _Chunk("B2", "δεύτερο"), _Chunk("A1", "later chunk")]

    events = await _drain(run_prompted(planner, writer, search_fn, "q", max_search_iters=5))
    (call,) = [e for e in events if isinstance(e, ToolCall)]
    assert call.snippets == {"A1": "λ" * SNIPPET_CHARS + "…", "B2": "δεύτερο"}


@pytest.mark.anyio
async def test_prompted_sse_tool_frame_lists_documents_with_snippets(monkeypatch):
    import json

    import backend.streaming as streaming_mod

    async def fake_events(config, deps, user_prompt, kind, conversation=()):
        from agent.core.loop import ToolCall

        yield ToolCall(
            query="q", celex_ids=["A1", "B2", "A1"], snippets={"A1": "πρώτο", "B2": "δεύτερο"}
        )

    monkeypatch.setattr(streaming_mod, "prompted_events", fake_events)

    frames = [
        f
        async for f in streaming_mod.prompted_sse_events(
            config=object(), deps=object(), prompt="u", kind="ask"
        )
    ]
    (tool,) = [f for f in frames if f.startswith("event: tool")]
    data = json.loads(tool.split("data: ", 1)[1])
    assert data == {
        "query": "q",
        "documents": [
            {"celex_id": "A1", "snippet": "πρώτο", "title": "", "date": None, "in_force": None},
            {"celex_id": "B2", "snippet": "δεύτερο", "title": "", "date": None, "in_force": None},
        ],
    }


_REPEALED = _Chunk(
    "32009R0443", "120 g CO2/km", title="Κανονισμός (ΕΚ) αριθ. 443/2009", date="2009-04-23",
    in_force=False,
)
_CURRENT = _Chunk("32019R0631", "95 g CO2/km", title="Κανονισμός (ΕΕ) 2019/631",
                  date="2019-04-17", in_force=True)


def test_writer_prompt_labels_each_passage_with_title_date_and_status():
    from agent.core.loop import format_writer_prompt

    prompt = format_writer_prompt("Q", [_REPEALED, _CURRENT, _Chunk("X1", "no metadata")])

    assert "[32009R0443] Κανονισμός (ΕΚ) αριθ. 443/2009 (2009-04-23; NO LONGER IN FORCE)" in prompt
    assert "[32019R0631] Κανονισμός (ΕΕ) 2019/631 (2019-04-17; in force)" in prompt
    # MultiEURLEX rows carry no metadata: the bare id, as before.
    assert "[X1]\nno metadata" in prompt


def test_planner_feedback_shows_which_acts_are_no_longer_in_force():
    from agent.core.loop import _planner_feedback

    feedback = _planner_feedback("q", [_REPEALED])

    assert "NO LONGER IN FORCE" in feedback and "443/2009" in feedback


def test_writer_prompts_require_flagging_acts_no_longer_in_force():
    from agent.core import prompts

    for prompt in (prompts.WRITER_ASK, prompts.WRITER_CHECK):
        assert "NO LONGER IN FORCE" in prompt


@pytest.mark.anyio
async def test_loop_tool_call_carries_act_metadata_per_document():
    from agent.core.loop import ToolCall, run_prompted

    planner = _FakePlanner([SearchAction(query="q1", top_k=3), Done()])
    events = await _drain(run_prompted(
        planner, _FakeWriter(["ok"]), lambda q, k: [_REPEALED, _REPEALED], "q", max_search_iters=5
    ))
    (call,) = [e for e in events if isinstance(e, ToolCall)]

    assert call.acts == {
        "32009R0443": {"title": "Κανονισμός (ΕΚ) αριθ. 443/2009", "date": "2009-04-23",
                       "in_force": False},
    }


class _Turn:
    def __init__(self, question, answer):
        self.question, self.answer = question, answer


_AIR = _Turn(
    "Τι αποζημίωση δικαιούται ο επιβάτης αν ακυρωθεί η πτήση;",
    "250, 400 ή 600 ευρώ ανάλογα με την απόσταση [32004R0261].",
)


def test_format_conversation_keeps_recent_turns_and_caps_answers():
    from agent.core.loop import MAX_ANSWER_CHARS, MAX_TURNS, format_conversation

    turns = [_Turn(f"Q{i}", "α" * (MAX_ANSWER_CHARS + 100)) for i in range(MAX_TURNS + 2)]
    text = format_conversation(turns)

    assert "Q0" not in text and "Q1" not in text  # only the last MAX_TURNS
    assert f"Q{MAX_TURNS + 1}" in text
    assert "α" * MAX_ANSWER_CHARS + "…" in text and "α" * (MAX_ANSWER_CHARS + 1) not in text
    assert format_conversation([]) == ""


@pytest.mark.anyio
async def test_follow_up_shows_the_conversation_to_planner_and_writer():
    from agent.core.loop import run_prompted

    planner = _FakePlanner([Done()])
    writer = _FakeWriter(["ok"])
    await _drain(run_prompted(
        planner, writer, lambda q, k: [], "Και για τα λεωφορεία;", max_search_iters=5,
        conversation=[_AIR],
    ))

    planner_input = planner.prompts[0]
    assert _AIR.question in planner_input and "[32004R0261]" in planner_input
    # The new question comes last, so it is what the planner acts on.
    assert planner_input.rstrip().endswith("Και για τα λεωφορεία;")
    assert _AIR.question in writer.prompt
    assert writer.prompt.index(_AIR.question) < writer.prompt.index("Και για τα λεωφορεία;")


@pytest.mark.anyio
async def test_first_question_reaches_the_planner_unchanged():
    from agent.core.loop import run_prompted

    planner = _FakePlanner([Done()])
    await _drain(run_prompted(planner, _FakeWriter(["ok"]), lambda q, k: [], "Q?", max_search_iters=5))

    assert planner.prompts[0] == "Q?"


def test_ask_prompts_explain_follow_ups():
    from agent.core import prompts

    assert "follow-up" in prompts.PLANNER_ASK
    # Earlier answers give context; only this turn's passages are evidence.
    assert "earlier answers" in prompts.WRITER_ASK
    # Seen 2026-11-28: a Greek follow-up after a Greek exchange answered in English.
    assert "language of the latest question" in prompts.WRITER_ASK


@pytest.mark.anyio
async def test_prompted_sse_passes_the_conversation_through(monkeypatch):
    import backend.streaming as streaming_mod

    seen = {}

    async def fake_events(config, deps, user_prompt, kind, conversation=()):
        seen["conversation"] = conversation
        return
        yield  # pragma: no cover

    monkeypatch.setattr(streaming_mod, "prompted_events", fake_events)
    [f async for f in streaming_mod.prompted_sse_events(
        config=object(), deps=object(), prompt="u", kind="ask", conversation=[_AIR]
    )]

    assert seen["conversation"] == [_AIR]
