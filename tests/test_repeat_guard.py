"""The repeated-call guard: an agent that has stopped choosing is stopped.

Replays what the Open LLM service did on a real run of the sister project this guard
is ported from: one byte-identical ``python_executor`` call re-sent 22 times against an
unchanging result, until the recursion limit ended the run with nothing recorded; 107
times in another. Otto's own tools are deterministic in the same way — ``read_file``
on a skill page answers the same thing every time — so without the guard every call
below would run and the activation would be spent on nothing.

The last test drives the real graph, which is what pins the behaviour that matters:
``wrap_tool_call`` sees the ``AIMessage`` carrying the current call already in state,
so the guard has to leave that one out of the count or it refuses a call too early.
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app import agent_runner
from core.agents.middleware import (
    TOOL_REPEAT_LIMIT,
    RepeatedCallMiddleware,
    _call_signature,
    _consecutive_repeats,
)
from core.prompts.prompts import DONE_HANDOFF
from tests.conftest import assert_paired, call

SKILL = "skills/protocol_design/SKILL.md"
CONV = "repeat-conv"


def _ai(code: str, call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[call("python_executor", call_id, code=code)])


class _Request:
    """Stands in for ToolCallRequest: the guard reads only these two things."""

    def __init__(self, messages: list[Any], code: str, call_id: str) -> None:
        self.state = {"messages": messages}
        self.tool_call = call("python_executor", call_id, code=code)


# ---------------------------------------------------------------------------- #
# The signature and the count
# ---------------------------------------------------------------------------- #
def test_the_signature_ignores_argument_order_but_not_arguments():
    same = _call_signature({"name": "t", "args": {"a": 1, "b": 2}})
    reordered = _call_signature({"name": "t", "args": {"b": 2, "a": 1}})
    assert same == reordered, "key order is not a different call"
    assert same != _call_signature({"name": "t", "args": {"a": 1, "b": 3}})
    assert same != _call_signature({"name": "u", "args": {"a": 1, "b": 2}})


def test_only_an_unbroken_run_counts():
    """An agent alternating between two calls is choosing badly, not looping."""
    a, b = _ai("print(1)", "c1"), _ai("print(2)", "c2")
    signature = _call_signature(a.tool_calls[0])
    assert _consecutive_repeats([], signature) == 0
    assert _consecutive_repeats([a], signature) == 1
    assert _consecutive_repeats([a, a], signature) == 2
    assert _consecutive_repeats([a, a, b], signature) == 0
    assert _consecutive_repeats([a, b, a], signature) == 1


def test_the_call_being_judged_is_not_counted_as_one_of_its_own_repeats():
    """In the graph the current AIMessage is already in state when the guard runs."""
    a = _ai("print(1)", "c1")
    signature = _call_signature(a.tool_calls[0])
    assert _consecutive_repeats([a], signature, "c1") == 0
    assert _consecutive_repeats([a, _ai("print(1)", "c2")], signature, "c2") == 1


def test_a_human_message_ends_the_walk():
    """A new request or a platform event starts a segment; re-reading a skill is work."""
    a = _ai("print(1)", "c1")
    signature = _call_signature(a.tool_calls[0])
    assert _consecutive_repeats([a, a, HumanMessage(content="now do X")], signature) == 0


# ---------------------------------------------------------------------------- #
# The refusal
# ---------------------------------------------------------------------------- #
def test_the_third_identical_call_is_refused_and_never_runs():
    guard = RepeatedCallMiddleware()
    ran: list[str] = []

    def handler(request):
        ran.append(request.tool_call["id"])
        return ToolMessage(content="same result", tool_call_id=request.tool_call["id"])

    history: list[Any] = [HumanMessage(content="go")]
    results = []
    for index in range(5):
        request = _Request(list(history), "print(1)", f"c{index}")
        message = guard.wrap_tool_call(request, handler)
        results.append(message)
        history.append(_ai("print(1)", f"c{index}"))
        history.append(message)

    assert ran == ["c0", "c1"], ran
    assert [m.status for m in results] == ["success", "success", "error", "error", "error"]
    assert results[2].content == (
        "Refused: this is call 3 of `python_executor` with identical arguments, and it "
        "was not run. The previous 2 returned the same thing, so this one would too. "
        "Try another approach."
    )
    assert results[2].tool_call_id == "c2", "the refusal must answer its own call"


def test_a_differing_argument_resets_the_count():
    """Changing the code is the response the refusal asks for; it must work."""
    guard = RepeatedCallMiddleware()
    ran: list[str] = []

    def handler(request):
        ran.append(request.tool_call["id"])
        return ToolMessage(content="r", tool_call_id=request.tool_call["id"])

    history = [HumanMessage(content="go"), _ai("print(1)", "c0"), _ai("print(1)", "c1")]
    assert guard.wrap_tool_call(_Request(list(history), "print(1)", "c2"), handler).status == "error"
    assert guard.wrap_tool_call(_Request(list(history), "print(2)", "c3"), handler).status == "success"
    assert ran == ["c3"], ran


def test_a_zero_limit_disables_the_guard():
    guard = RepeatedCallMiddleware(0)

    def handler(request):
        return ToolMessage(content="r", tool_call_id=request.tool_call["id"])

    history = [_ai("print(1)", "c0"), _ai("print(1)", "c1"), _ai("print(1)", "c2")]
    assert guard.wrap_tool_call(_Request(history, "print(1)", "c3"), handler).status == "success"


def test_the_async_hook_refuses_the_same_way():
    guard = RepeatedCallMiddleware()
    ran: list[str] = []

    async def handler(request):
        ran.append(request.tool_call["id"])
        return ToolMessage(content="same", tool_call_id=request.tool_call["id"])

    async def drive():
        history: list[Any] = [HumanMessage(content="go")]
        out = []
        for index in range(4):
            message = await guard.awrap_tool_call(
                _Request(list(history), "print(1)", f"c{index}"), handler
            )
            out.append(message)
            history.append(_ai("print(1)", f"c{index}"))
            history.append(message)
        return out

    results = asyncio.run(drive())
    assert ran == ["c0", "c1"], ran
    assert [m.status for m in results] == ["success", "success", "error", "error"]


# ---------------------------------------------------------------------------- #
# Through the real graph
# ---------------------------------------------------------------------------- #
def _read(call_id: str) -> AIMessage:
    return AIMessage(content="", tool_calls=[call("read_file", call_id, file_path=SKILL)])


def test_the_real_graph_runs_the_tool_twice_and_refuses_the_rest(scripted_app):
    """Five identical read_file calls; the skill file is read twice, not five times."""
    app, model = scripted_app([
        _read("r0"), _read("r1"), _read("r2"), _read("r3"), _read("r4"),
        AIMessage(content=f"I kept re-reading one page; stopping.\n{DONE_HANDOFF}"),
    ])
    events = list(agent_runner.stream_events(CONV, "Design a cell painting run."))

    results = [e for e in events if e["type"] == "tool_result"]
    assert len(results) == 5, [r["name"] for r in results]
    refused = [r for r in results if "Refused:" in r["content"]]
    assert len(refused) == 3, [r["content"][:60] for r in results]
    # The two that ran really read the file; the refusals never touched it.
    assert all("Refused:" not in r["content"] for r in results[:2])
    assert results[2]["content"].startswith("Refused: this is call 3 of `read_file`")

    messages = app.get_state({"configurable": {"thread_id": CONV}}).values["messages"]
    assert_paired(messages)
    assert [e["text"] for e in events if e["type"] == "final"] == [
        "I kept re-reading one page; stopping."
    ]


def test_the_guard_is_in_the_shipped_stack():
    """A guard the stack does not install protects nothing."""
    from core.agents.middleware import agent_middleware

    assert any(isinstance(m, RepeatedCallMiddleware) for m in agent_middleware())
    assert TOOL_REPEAT_LIMIT == 3
