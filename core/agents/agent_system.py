"""The graph: one agent, the human, and the lab platform.

::

    START → lab ─┬─ HANDOFF: human ───────────────▶ ask_human ─ answer ─▶ lab
                 │                                             └ end ───▶ END
                 ├─ HANDOFF: done ─┬─ artifacts changed ─▶ human_approval
                 │                 ├─ run active ─────────▶ lab_platform
                 │                 └─ otherwise ──────────▶ END
                 ├─ no exit line ─── nudge ─▶ lab   (NUDGE_LIMIT in a row ─▶ ask_human)
                 └─ out of model calls ─────────────▶ ask_human

    human_approval ─ approve ─▶ lab_platform    lab_platform ─ finished ─▶ lab
                   ├ revise ──▶ lab                          ├ error ────▶ lab
                   └ end ─────▶ END                          └ end ──────▶ END

The agent decides what kind of work a request needs (answer, plan, build, fix,
analyse); the graph only knows whether the agent is finished or needs the human,
and checks the disk (``artifacts``) to decide whether there is something to
approve. ``lab_platform`` runs what the approved files say on the service behind
``core/platform/active.py``, and asks the human for the rest. ``run_active`` (set at approval, cleared when the run finishes or ends)
covers a step error the agent answered with operator instructions only: no file
changed, the run is still paused at the step, so ``done`` goes back to the
platform. It covers one more thing: a batch bigger than the platform. What the
service had no room for waits in ``platform_backlog`` and keeps ``run_active``
set, because the approval gate reads file mtimes and those were baselined when
the human approved — ``done`` is the only way back to an approved job that was
never sent.
"""

from __future__ import annotations

from typing import Any, Optional

from dotenv import load_dotenv
from langchain_core.messages import BaseMessage
from langgraph.graph import END, START, StateGraph, add_messages
from typing_extensions import Annotated, TypedDict

from backend.chat_models import OPENLLM_MODEL, build_chat_model
from core.agents.artifacts import changed_artifacts
from core.agents.handoff import NUDGE_LIMIT, consecutive_nudges, handoff_marker
from core.agents.human_approve import human_approval_node, nudge_node, question_node
from core.agents.lab_agent import build_lab_agent
from core.agents.lab_platform import lab_platform_node
from core.agents.message_kinds import CALL_LIMIT, MODEL_ERROR, message_kind
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF

load_dotenv()


class AgentGraphState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    user_id: str
    conversation_id: str
    human_decision: str            # the option the human picked at the last pause
    approved_process: Optional[str]  # the process file approved for the run
    approved_artifacts: list[dict]   # the approved files' frozen text, for the platform
    platform_refs: list[dict]        # the runs the platform accepted and we follow
    platform_backlog: list[dict]     # approved jobs the platform had no room for yet
    run_active: bool               # approved and not yet finished / ended
    artifact_snapshot: Optional[dict[str, int]]  # artifacts.snapshot() baseline
    platform_event: Optional[dict[str, Any]]     # the last PlatformEvent, as a dict


# The served id the one agent runs on. How it is called — endpoint, temperature,
# thinking off — is backend/chat_models.py; put another served id here to
# move the agent onto it.
LAB_MODEL = OPENLLM_MODEL


# ---------------------------------------------------------------------------- #
# Routing
# ---------------------------------------------------------------------------- #
def _last(state: AgentGraphState) -> BaseMessage | None:
    messages = state.get("messages") or []
    return messages[-1] if messages else None


def _route_after_lab(state: AgentGraphState) -> str:
    """Route on the exit line of the agent's last message (module docstring)."""
    last = _last(state)
    marker = handoff_marker(last)
    if marker == HUMAN_HANDOFF:
        return "ask_human"
    if marker == DONE_HANDOFF:
        if changed_artifacts(state.get("artifact_snapshot")):
            return "human_approval"
        if state.get("run_active"):
            return "lab_platform"
        return END
    if message_kind(last) in (CALL_LIMIT, MODEL_ERROR):
        return "ask_human"
    if consecutive_nudges(state.get("messages") or []) >= NUDGE_LIMIT:
        return "ask_human"
    return "nudge"


def _route_after_question(state: AgentGraphState) -> str:
    return "lab" if state.get("human_decision") == "answer" else END


def _route_after_approval(state: AgentGraphState) -> str:
    routes = {"approve": "lab_platform", "revise": "lab"}
    return routes.get(state.get("human_decision"), END)


def _route_after_platform(state: AgentGraphState) -> str:
    """finished / error → lab (the event message is the agent's input), end → END."""
    return "lab" if state.get("human_decision") in ("finished", "error") else END


# Modify agent graph here
def create_app(checkpointer):
    # The LLM is built here rather than at import: agent_runner imports this
    # module, and /list, /resume, /history must work without an API key.
    lab_llm = build_chat_model(LAB_MODEL)

    graph = StateGraph(AgentGraphState)
    graph.add_node("lab", build_lab_agent(lab_llm))
    graph.add_node("nudge", nudge_node)
    graph.add_node("ask_human", question_node)
    graph.add_node("human_approval", human_approval_node)
    graph.add_node("lab_platform", lab_platform_node)

    graph.add_edge(START, "lab")
    graph.add_conditional_edges(
        "lab", _route_after_lab, ["ask_human", "human_approval", "lab_platform", "nudge", END]
    )
    graph.add_edge("nudge", "lab")
    graph.add_conditional_edges("ask_human", _route_after_question, ["lab", END])
    graph.add_conditional_edges(
        "human_approval", _route_after_approval, ["lab_platform", "lab", END]
    )
    graph.add_conditional_edges("lab_platform", _route_after_platform, ["lab", END])

    return graph.compile(checkpointer=checkpointer)
