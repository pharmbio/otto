"""Middleware of the lab agent (``create_agent``).

- ``SnapshotMiddleware`` (before_agent): records the runnable artifacts on disk
  (``artifacts.snapshot``) when no baseline is stored, so the graph can tell
  afterwards whether the agent wrote a process file or program to approve.
- ``CallLimitMiddleware`` (before_model): ``ModelCallLimitMiddleware`` with a
  tagged, readable stop message, so one activation cannot loop for ever and the
  graph knows why the agent stopped.
- ``RepeatedCallMiddleware`` (wrap_tool_call): refuses the Nth byte-identical
  tool call in a row without running it, so a deterministic tool cannot hold an
  activation until the call limit ends it.
- ``ContextViewMiddleware`` (wrap_model_call): the model gets
  ``context.visible_messages(...)`` instead of the whole stored history. It only
  changes the request; nothing is written to state.
- ``ImageViewMiddleware`` (wrap_model_call): puts the pictures of recent
  ``view_image`` results in front of the model (``view_image.attach_view_images``);
  also request-only, so no image bytes reach the state or the checkpoint DB.
- ``HandoffMiddleware`` (after_model): ``handoff.stop_at_handoff``, so the exit
  line and the tool calls of a message agree.
- ``WorkLogMiddleware`` (after_agent): once per activation, rewrite the
  conversation's ``work_log.ipynb`` from the stored messages. A failure is
  logged and never stops the agent; ``/worklog`` rebuilds the file.
"""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Optional

from langchain.agents.middleware import (
    AgentMiddleware,
    AgentState,
    ModelCallLimitMiddleware,
    ModelRequest,
    ModelResponse,
    hook_config,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from typing_extensions import NotRequired

from core.agents.artifacts import snapshot
from core.agents.context import DEFAULT_OWN_TRAFFIC_BUDGET, visible_messages
from core.agents.handoff import stop_at_handoff
from core.agents.message_kinds import (
    CALL_LIMIT,
    META_KEY,
    MODEL_ERROR,
    SEGMENT_STARTS,
)
from langgraph.errors import GraphBubbleUp

from core.tools.view_image import attach_view_images
from core.tools.work_log import write_work_log

logger = logging.getLogger(__name__)

# Model calls one activation of the agent may make (a long build with a few
# validator iterations takes 30-50). Each call is three graph steps.
MODEL_CALL_LIMIT = 80

CALL_LIMIT_TEXT = (
    "I stopped: this activation reached its limit of {limit} model calls without "
    "finishing. My work so far is in the files above and in work_log.ipynb."
)


MODEL_ERROR_TEXT = (
    "I stopped: the model service did not answer this call ({error}). What I had "
    "done up to here is saved — the files I wrote are on disk and the steps are in "
    "work_log.ipynb. Tell me to continue and I will pick it up from there."
)


class ModelErrorMiddleware(AgentMiddleware):
    """End the turn when a model call fails, instead of failing the node.

    An exception out of the model call reaches LangGraph, which fails the node.
    The agent is one node, so the whole activation goes with it: LangGraph
    checkpoints at node boundaries, and nothing the agent did inside the node
    was ever written. One 503 from the model service on 2026-12-22 cost 27 tool
    calls and three and a half minutes of work, and left the conversation
    holding only the original request. Ending the turn with a message keeps the
    state, writes the work log, and lets the human say "continue".

    It must stay outermost in the stack, or it catches only its own failures.
    """

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        try:
            return handler(request)
        except GraphBubbleUp:
            raise  # LangGraph's own control flow (interrupt, command): not an error
        except Exception as exc:
            logger.warning("the model call failed; ending the turn", exc_info=True)
            return AIMessage(
                content=MODEL_ERROR_TEXT.format(error=f"{type(exc).__name__}: {exc}"),
                additional_kwargs={META_KEY: {"kind": MODEL_ERROR}},
            )


class SnapshotState(AgentState):
    artifact_snapshot: NotRequired[Optional[dict[str, int]]]


class SnapshotMiddleware(AgentMiddleware):
    """Store the artifact baseline when the agent starts and there is none (``artifacts``)."""

    state_schema = SnapshotState

    def before_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        if isinstance(state.get("artifact_snapshot"), dict):
            return None
        try:
            return {"artifact_snapshot": snapshot()}
        except OSError:
            logger.warning("could not snapshot the artifacts", exc_info=True)
            return None


class CallLimitMiddleware(ModelCallLimitMiddleware):
    """``ModelCallLimitMiddleware`` whose stop message is tagged ``call_limit``."""

    def __init__(self, run_limit: int = MODEL_CALL_LIMIT) -> None:
        super().__init__(run_limit=run_limit, exit_behavior="end")

    @hook_config(can_jump_to=["end"])  # an override does not inherit the parent's
    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        result = super().before_model(state, runtime)
        if result and result.get("messages"):
            result = {**result, "messages": [AIMessage(
                content=CALL_LIMIT_TEXT.format(limit=self.run_limit),
                additional_kwargs={META_KEY: {"kind": CALL_LIMIT}},
            )]}
        return result

    @hook_config(can_jump_to=["end"])
    async def abefore_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return self.before_model(state, runtime)


# ---------------------------------------------------------------------------- #
# The repeated-call guard
# ---------------------------------------------------------------------------- #
# Identical consecutive tool calls the agent may make before the next is refused
# rather than run. 1 and 2 are a call and a retry, which is legitimate after a
# transient failure; by 3 the agent has stopped choosing. 0 disables the guard.
TOOL_REPEAT_LIMIT = 3

REPEAT_REFUSAL_TEXT = (
    "Refused: this is call {attempt} of `{name}` with identical arguments, and it was "
    "not run. {previous} returned the same thing, so this one would too. Try another "
    "approach."
)


def _call_signature(tool_call: dict[str, Any]) -> str:
    """A stable key for "the same call again": the tool name and its arguments.

    Arguments are compared with their dict keys sorted, so two calls that differ only
    in the order the model happened to emit the keys count as the same call — which is
    what the agent experiences, since the tool does the same thing either way.
    """
    args = tool_call.get("args")
    if isinstance(args, dict):
        rendered = repr(sorted((str(key), repr(value)) for key, value in args.items()))
    else:
        rendered = repr(args)
    return f"{tool_call.get('name')}::{rendered}"


def _consecutive_repeats(messages: list[Any], signature: str, current_id: Any = None) -> int:
    """How many times this exact call was the agent's most recent call, unbroken.

    Walks the stored messages back, newest first, and stops at the first tool call that
    is something else: only an unbroken run counts, so an agent alternating between two
    calls is making a choice, however poor, while one that has sent the same call three
    times running has stopped choosing.

    Two things this does that the sister project's version does not, both because of
    how Otto's history is built:

    * ``current_id`` is skipped. By the time ``wrap_tool_call`` runs, the ``AIMessage``
      carrying the call is already in state, so counting it would refuse one call early.
      Matching on the id rather than on position also makes the count right for the
      parallel calls of one message, which arrive in any order.
    * A ``HumanMessage`` ends the walk. Every segment start is one (a new request, a
      platform event — ``message_kinds.SEGMENT_STARTS``), and re-reading a skill page
      at the start of a new task is normal work, not a loop. Within one activation no
      human message intervenes, which is where the real loop happens; across them
      ``NUDGE_LIMIT`` and ``CallLimitMiddleware`` already bound the agent.
    """
    repeats = 0
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            return repeats
        calls = getattr(message, "tool_calls", None)
        if not calls:
            continue
        for call in reversed(calls):
            if current_id is not None and call.get("id") == current_id:
                continue
            if _call_signature(call) != signature:
                return repeats
            repeats += 1
    return repeats


def _repeat_refusal(tool_call: dict[str, Any], repeats: int) -> ToolMessage:
    """The refusal, shaped exactly like the result the model was expecting."""
    previous = "The previous one" if repeats == 1 else f"The previous {repeats}"
    return ToolMessage(
        content=REPEAT_REFUSAL_TEXT.format(
            attempt=repeats + 1, name=tool_call.get("name"), previous=previous
        ),
        tool_call_id=tool_call["id"],
        name=tool_call.get("name"),
        status="error",
    )


class RepeatedCallMiddleware(AgentMiddleware):
    """Stop an agent that has stopped choosing, by refusing the Nth identical call.

    Named ``RefuseRepeatedToolCalls`` in the sister project this is ported from, where
    it was written for the same models Otto now runs on. Observed there on the Open
    LLM service: one byte-identical ``python_executor`` call re-sent 22 times against an
    unchanging result, and 107 times in another run, each ending at the recursion limit
    with nothing recorded. Neither was a decoding accident that sampling fixes — the
    tool is deterministic, so the result never changed, and nothing in the loop could
    make the next turn differ. Temperature is a contributing setting, not the cure:
    measured over four completions of one prompt, raising it from 0 to 0.7 moved
    distinct outputs from 1 of 4 to 3 of 4, and a real run looped anyway.

    Otto's tools are deterministic in exactly this way: ``read_file`` on the same
    skill page returns the same 2000 lines every time, and so does a ``python_executor``
    block that re-runs the validator on an unchanged file. ``CallLimitMiddleware`` and
    ``RECURSION_LIMIT`` already stop such a run, but only by spending the whole
    activation first; this ends it at the third call.

    The prompt telling the agent to change its approach rather than repeat it is not
    enough on its own: obeying that needs the model to notice the repeat, which is
    exactly what it is failing to do. So the rule is enforced where it can be checked
    rather than taught where it can be read past, and the refusal arrives the way the
    model is already listening for — as the tool result.

    Two consequences worth knowing. The refusal replaces the tool call, so the approval
    handler (``approvals.gate_tool``) never runs for it: the human is not asked to
    approve a call that will not happen. And the refusal answers its own
    ``tool_call_id``, so the call/result pairing that ``context.visible_messages`` and
    the chat API both require stays valid.
    """

    def __init__(self, limit: int = TOOL_REPEAT_LIMIT) -> None:
        super().__init__()
        self.limit = limit

    def _refusal(self, request: Any) -> Optional[ToolMessage]:
        if self.limit <= 0:
            return None
        state = request.state
        messages = (
            state.get("messages") if isinstance(state, dict) else getattr(state, "messages", None)
        ) or []
        tool_call = request.tool_call
        signature = _call_signature(tool_call)
        repeats = _consecutive_repeats(messages, signature, tool_call.get("id"))
        if repeats >= self.limit - 1:
            logger.info("refused repeat %d of %s", repeats + 1, tool_call.get("name"))
            return _repeat_refusal(tool_call, repeats)
        return None

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return self._refusal(request) or handler(request)

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        return self._refusal(request) or await handler(request)


class ContextViewMiddleware(AgentMiddleware):
    """Give the model the agent's view of the history, not the whole of it."""

    def __init__(
        self,
        budget_tokens: Optional[int] = DEFAULT_OWN_TRAFFIC_BUDGET,
        segment_starts: frozenset = SEGMENT_STARTS,
    ):
        super().__init__()
        self.budget_tokens = budget_tokens
        self.segment_starts = segment_starts

    def _view(self, request: ModelRequest) -> ModelRequest:
        view = visible_messages(request.messages, self.budget_tokens, self.segment_starts)
        return request.override(messages=view)

    def wrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]
    ) -> ModelResponse:
        return handler(self._view(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        return await handler(self._view(request))


class ImageViewMiddleware(AgentMiddleware):
    """Attach the pictures behind ``view_image`` results to the model request.

    Sits inside ``ContextViewMiddleware``, so it only sees what the agent may see.
    A no-op when the view holds no ``view_image`` result.
    """

    @staticmethod
    def _with_images(request: ModelRequest) -> ModelRequest:
        messages = attach_view_images(request.messages)
        return request if messages is request.messages else request.override(messages=messages)

    def wrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], ModelResponse]
    ) -> ModelResponse:
        return handler(self._with_images(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[ModelResponse]]
    ) -> ModelResponse:
        return await handler(self._with_images(request))


class HandoffMiddleware(AgentMiddleware):
    """Make a message's exit line and tool calls agree (see handoff.py)."""

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        return stop_at_handoff(state) or None


class WorkLogMiddleware(AgentMiddleware):
    """Rewrite the work log when the agent stops."""

    def after_agent(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        try:
            write_work_log(state.get("messages") or [])
        except Exception:  # the log must never break a run
            logger.warning("could not write the work log", exc_info=True)
        return None


def agent_middleware(
    model_call_limit: int = MODEL_CALL_LIMIT, tool_repeat_limit: int = TOOL_REPEAT_LIMIT
) -> list[AgentMiddleware]:
    """The lab agent's middleware stack."""
    return [
        ModelErrorMiddleware(),  # outermost: it must wrap the others
        SnapshotMiddleware(),
        CallLimitMiddleware(model_call_limit),
        RepeatedCallMiddleware(tool_repeat_limit),
        ContextViewMiddleware(),
        ImageViewMiddleware(),
        HandoffMiddleware(),
        WorkLogMiddleware(),
    ]
