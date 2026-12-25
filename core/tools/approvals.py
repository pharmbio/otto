"""Human-in-the-loop approval gate for tool calls.

The agent graph runs synchronously in a single thread, so a tool call can be
gated simply by asking the user *inside* the tool, right before it executes —
no LangGraph interrupt/resume or checkpoint surgery required.

A front-end (the CLI) registers a single approval handler with
``set_approval_handler``. Each gated tool then calls ``request_approval`` before
doing any work:

  * approved      -> the real tool runs as usual.
  * approved-always (a UI concern) -> the handler simply keeps returning approve.
  * declined      -> the tool returns a short message telling the model the user
                     refused (and optionally what to do instead), so the agent
                     can adapt — the Claude-Code "No, do something else" flow.

When no handler is registered (notebooks, tests, scripted runs) tools execute
without prompting, so non-interactive callers are never blocked.
"""

from __future__ import annotations

import functools
from typing import Any, Callable, Optional, Tuple

# (tool_name, args) -> (approved, feedback). ``feedback`` is free-text the user
# gave when declining; it is surfaced to the model so it can change course.
ApprovalHandler = Callable[[str, dict], Tuple[bool, str]]

_handler: Optional[ApprovalHandler] = None


def set_approval_handler(handler: Optional[ApprovalHandler]) -> None:
    """Register (or clear, with ``None``) the process-wide approval handler."""
    global _handler
    _handler = handler


def request_approval(tool_name: str, args: dict) -> Tuple[bool, str]:
    """Ask the registered handler whether ``tool_name`` may run with ``args``.

    Returns ``(approved, feedback)``. With no handler registered, everything is
    approved. A handler that raises (e.g. the user hit Ctrl-C at the prompt) is
    treated as a decline so the run stays alive.
    """
    if _handler is None:
        return True, ""
    try:
        return _handler(tool_name, args)
    except (KeyboardInterrupt, EOFError):
        return False, "The user interrupted the approval prompt."


def _denial_message(tool_name: str, feedback: str) -> str:
    """The tool-result text shown to the model when a call is declined."""
    msg = f"⛔ The user declined to run `{tool_name}`. Do not retry this exact call."
    feedback = (feedback or "").strip()
    if feedback:
        msg += f" The user's instructions instead: {feedback}"
    else:
        msg += " Pause and ask the user how they would like to proceed."
    return msg


def gate_tool(tool):
    """Wrap a LangChain tool so it requests approval before executing.

    The tool's underlying callable is replaced in place, preserving its name,
    description and argument schema (the model sees an unchanged tool). Safe to
    call more than once on the same tool — the second call is a no-op.
    """
    original = getattr(tool, "func", None)
    if original is None or getattr(original, "__approval_gated__", False):
        return tool

    @functools.wraps(original)
    def gated(*args: Any, **kwargs: Any):
        approved, feedback = request_approval(tool.name, dict(kwargs))
        if not approved:
            return _denial_message(tool.name, feedback)
        return original(*args, **kwargs)

    gated.__approval_gated__ = True
    tool.func = gated
    return tool
