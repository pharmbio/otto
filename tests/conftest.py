"""Shared fixtures: stored conversations, a scratch output root, a scripted chat model.

The JSON files in ``fixtures/`` are real conversations exported from the
checkpoint DB (``messages_to_dict``), with home-directory paths scrubbed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage, messages_from_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field

from core.tools import workspace
from core.tools.approvals import set_approval_handler

FIXTURES = Path(__file__).parent / "fixtures"
CONVERSATIONS = sorted(p.stem for p in FIXTURES.glob("*.json"))


def load_conversation(name: str) -> tuple[str, list[BaseMessage]]:
    data = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return data["conversation_id"], messages_from_dict(data["messages"])


@pytest.fixture(params=CONVERSATIONS)
def conversation(request) -> tuple[str, list[BaseMessage]]:
    return load_conversation(request.param)


@pytest.fixture
def output_root(tmp_path, monkeypatch) -> Path:
    """Outputs go to a temp dir; the current conversation is ``test-conv``."""
    root = tmp_path / "outputs"
    monkeypatch.setenv("OTTO_OUTPUT_ROOT", str(root))
    workspace.set_conversation("test-conv")
    set_approval_handler(None)
    yield root
    workspace.set_conversation(None)


class ScriptedChatModel(BaseChatModel):
    """Returns the scripted AI messages in order and records what it was sent."""

    responses: list[Any]
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls.append(list(messages))
        if not self.responses:
            raise AssertionError("the scripted model ran out of responses")
        message = self.responses.pop(0)
        return ChatResult(generations=[ChatGeneration(message=message.model_copy())])


def call(name: str, call_id: str, **args) -> dict:
    return {"name": name, "args": args, "id": call_id, "type": "tool_call"}


def assert_paired(messages: list[BaseMessage]) -> None:
    """Every tool call has its result after it, and every result its call before it."""
    open_calls: set[str] = set()
    for message in messages:
        if isinstance(message, AIMessage):
            assert not open_calls, f"tool calls without results: {open_calls}"
            open_calls = {c["id"] for c in message.tool_calls}
        elif isinstance(message, ToolMessage):
            assert message.tool_call_id in open_calls, f"orphan result {message.tool_call_id}"
            open_calls.discard(message.tool_call_id)
        else:
            assert not open_calls, f"tool calls without results: {open_calls}"
    assert not open_calls, f"tool calls without results: {open_calls}"


@pytest.fixture
def process_dir(tmp_path, monkeypatch) -> Path:
    """Where process files go for the test: an empty temp folder.

    In the app that is ``outputs/<task>/processes`` and moves with the
    conversation (``artifacts.process_dir``); a test drives the graph under its
    own thread id, so the folder is pinned here instead and the real mapping is
    covered by ``test_artifacts.py``.
    """
    from core.agents import artifacts

    folder = tmp_path / "processes"
    folder.mkdir()
    monkeypatch.setattr(artifacts, "process_dir", lambda scope=None: folder)
    return folder


@pytest.fixture
def validated(monkeypatch) -> list[str]:
    """Replaces the validator at the approval step; records the paths it was given."""
    from core.agents import human_approve

    seen: list[str] = []

    def fake(path: str) -> str:
        seen.append(path)
        return "[PASS] 1-parse: ok\n[PASS] 2-static: ok\n[PASS] 3-schedule: ok\nALL LAYERS PASSED"

    monkeypatch.setattr(human_approve, "validation_summary", fake)
    return seen


@pytest.fixture
def scripted_app(output_root, process_dir, validated, tmp_path, monkeypatch):
    """``make(responses, model_call_limit=None) -> (app, model)``.

    The full graph from ``create_app`` with a scripted chat model, an in-memory
    checkpointer, a temp process folder (``process_dir``) and a fake validator
    (``validated``). ``agent_runner`` is pointed at it and at a temp DB.
    """
    from langgraph.checkpoint.memory import InMemorySaver

    from app import agent_runner
    from core.agents import agent_system
    from core.agents.lab_agent import build_lab_agent
    from core.agents.middleware import agent_middleware

    def make(responses, model_call_limit=None):
        model = ScriptedChatModel(responses=list(responses))
        stack = agent_middleware(model_call_limit) if model_call_limit else None
        monkeypatch.setattr(agent_system, "build_chat_model", lambda *a, **k: None)
        monkeypatch.setattr(agent_system, "build_lab_agent",
                            lambda llm: build_lab_agent(model, middleware=stack))
        monkeypatch.setattr(agent_runner, "PERSISTENCE_DIR", tmp_path / "db")
        monkeypatch.setattr(agent_runner, "DB_PATH", tmp_path / "db" / "meta.sqlite")
        app = agent_system.create_app(InMemorySaver())
        monkeypatch.setattr(agent_runner, "_app", app)
        return app, model

    return make
