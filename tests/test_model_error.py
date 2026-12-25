"""A failed model call ends the turn; it does not crash the graph.

The agent is one graph node, so an exception out of the model call discards the
whole activation: LangGraph checkpoints at node boundaries and nothing inside
the node was saved. A run on 2026-12-22 lost 27 tool calls and 3.5 minutes to
one 503 from the model service. These tests pin the alternative: the turn ends
with a message, the state survives, and the human is asked how to go on.
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from core.agents.agent_system import _route_after_lab
from core.agents.message_kinds import MODEL_ERROR, message_kind, tagged
from core.agents.middleware import ModelErrorMiddleware, agent_middleware


def _result(middleware, boom):
    def handler(request):
        raise boom

    return middleware.wrap_model_call(object(), handler)


def test_a_failed_model_call_becomes_a_message() -> None:
    message = _result(ModelErrorMiddleware(), RuntimeError("Error code: 503"))
    assert isinstance(message, AIMessage)
    assert message_kind(message) == MODEL_ERROR


def test_the_message_names_the_error() -> None:
    message = _result(ModelErrorMiddleware(), RuntimeError("Error code: 503"))
    assert "503" in message.content
    assert "RuntimeError" in message.content


def test_a_working_model_call_is_untouched() -> None:
    answer = AIMessage(content="hello")
    assert ModelErrorMiddleware().wrap_model_call(object(), lambda _r: answer) is answer


def test_a_keyboard_interrupt_still_stops_the_run() -> None:
    """Only the provider's failures are swallowed, never the human's Ctrl-C."""
    with pytest.raises(KeyboardInterrupt):
        _result(ModelErrorMiddleware(), KeyboardInterrupt())


def test_the_guard_is_outermost() -> None:
    """It must wrap the other middleware, or their failures escape it."""
    stack = agent_middleware()
    wrappers = [type(m).__name__ for m in stack if hasattr(type(m), "wrap_model_call")]
    assert wrappers[0] == "ModelErrorMiddleware"


def test_a_model_error_asks_the_human() -> None:
    """Like the call limit: no exit line, but nudging a dead service is pointless."""
    state = {"messages": [HumanMessage(content="go"), tagged("stopped: 503", MODEL_ERROR)]}
    assert _route_after_lab(state) == "ask_human"
