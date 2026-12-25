"""Exit lines: reading them, and making them mean what they say.

Every final message of the lab agent ends with an exit line, alone on the last line:

- ``HANDOFF: done`` (``DONE_HANDOFF``): the task is finished.
- ``HANDOFF: human`` (``HUMAN_HANDOFF``): a question only the human can answer.

``agent_system`` routes on it. A final message with neither is an early stop
(the model wrote "I'll now write the file" and made no tool call): the graph
sends a reminder (``nudge``) instead of treating it as finished.

One exception to "last line": the prompt asks for a list of the files written,
and models sometimes put it *after* the marker::

    HANDOFF: human

    Files:
    None

Read strictly, that message has no exit line (recorded in conversation
20261127-120549-3f1d91, with the old markers). So a marker followed only by a
files block still counts, and ``stop_at_handoff`` moves the marker back to the end.

``stop_at_handoff`` runs after every model call (``middleware.HandoffMiddleware``)
and settles a marker sent together with tool calls. An agent subgraph only ends on
a message without tool calls, so the two markers need opposite treatment:

- ``human`` with tool calls: the question is the point, so the tool calls are
  dropped and the subgraph ends on the question. (Without this, a recorded run
  asked a question, kept reading files, and answered it itself.)
- ``done`` with tool calls: an agent still calling tools is not done, so the
  marker line is dropped and the tools run. The exit that counts is the one on
  the message that finally makes no tool calls.

The markers of the two-agent system (``LEGACY_MARKERS``) are still recognised by
``split_handoff``, so stored conversations display their handoffs, but they no
longer route anything.

Kept apart from ``agent_system`` so the agent builders and the UI can import it
without a cycle.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from langchain_core.messages import AIMessage, HumanMessage

from core.agents.message_kinds import NUDGE, message_kind, text_of
from core.prompts.prompts import DONE_HANDOFF, HUMAN_HANDOFF

# marker -> what it means (agent_system routes on it)
HANDOFF_TARGETS: dict[str, str] = {
    HUMAN_HANDOFF: "human",
    DONE_HANDOFF: "done",
}

# Markers of the two-agent system -> the agent they handed to. Display only.
LEGACY_MARKERS: dict[str, str] = {
    "HANDOFF: protocol_agent": "protocol",
    "HANDOFF: research_agent": "research",
}

_ALL_MARKERS: dict[str, str] = {**HANDOFF_TARGETS, **LEGACY_MARKERS}

_MARKUP = re.compile(r"[*_#`>]")
_BULLET = re.compile(r"^[-*•]\s+")
_EXTENSION = re.compile(r"\w\.[A-Za-z0-9]+$")  # plan.md, washopt_0.prog
_NO_FILES = {"none", "none.", "(none)", "n/a", "-", "nothing", "no files"}


def _lines(text: str) -> list[str]:
    return [line.strip() for line in (text or "").splitlines() if line.strip()]


def _plain(line: str) -> str:
    return _MARKUP.sub("", line).strip()


def _is_file_entry(line: str) -> bool:
    """A line of a files list: a path (``- research/x/plan.md (new)``) or "None"."""
    entry = _BULLET.sub("", _plain(line)).strip()
    if entry.lower() in _NO_FILES:
        return True
    first = entry.split()[0].strip(",;:") if entry.split() else ""
    return "/" in first or bool(_EXTENSION.search(first))


def _is_files_block(lines: list[str]) -> bool:
    """``Files ...:`` followed by file entries; the header may hold the first entry."""
    if not lines:
        return False
    header = _plain(lines[0])
    if not header.lower().startswith("files") or ":" not in header:
        return False
    inline = header.split(":", 1)[1].strip()
    if inline and not _is_file_entry(inline):
        return False
    return all(_is_file_entry(line) for line in lines[1:])


def _marker_index(lines: list[str], markers: dict[str, str] = HANDOFF_TARGETS) -> Optional[int]:
    """Index of the line holding the marker, if the message has an exit line.

    The marker must be the last line, or be followed only by a files block. A
    marker quoted mid-text does not count.
    """
    if not lines:
        return None
    if lines[-1] in markers:
        return len(lines) - 1
    for i in range(len(lines) - 2, -1, -1):
        if lines[i] in markers:
            return i if _is_files_block(lines[i + 1:]) else None
    return None


def handoff_marker(message: Any) -> Optional[str]:
    """The exit line an AI message ends with (``HUMAN_HANDOFF`` / ``DONE_HANDOFF``), if any."""
    if not isinstance(message, AIMessage):
        return None
    lines = _lines(text_of(message))
    index = _marker_index(lines)
    return lines[index] if index is not None else None


def _without_marker(text: str, marker: str) -> str:
    """``text`` with its last line equal to ``marker`` removed, trailing space trimmed."""
    raw = text.splitlines()
    for i in range(len(raw) - 1, -1, -1):
        if raw[i].strip() == marker:
            before, after = raw[:i], raw[i + 1:]
            # don't leave two blank lines where the marker was
            if before and after and not before[-1].strip() and not after[0].strip():
                after = after[1:]
            return "\n".join(before + after).rstrip()
    return text.rstrip()


def split_handoff(text: str) -> tuple[str, Optional[str]]:
    """``(body, target)`` for a message text; ``target`` is None without a marker.

    ``target`` is ``"human"`` or ``"done"``, or, for a stored message of the
    two-agent system, ``"protocol"`` / ``"research"``. ``body`` is the text without
    the marker line (a files block after it stays).
    """
    lines = _lines(text)
    index = _marker_index(lines, _ALL_MARKERS)
    if index is None:
        return text, None
    marker = lines[index]
    return _without_marker(text, marker), _ALL_MARKERS[marker]


def stop_at_handoff(state: dict) -> dict:
    """After the model: make the exit line consistent with the tool calls (module docstring).

    Replaces the message (same id, so ``add_messages`` swaps it in place):

    - ``human`` with tool calls: the calls are dropped. They must go from
      ``additional_kwargs`` too: langchain-openai falls back to the raw
      ``tool_calls`` there, and an unanswered tool call makes the next request fail.
    - ``done`` with tool calls: the marker line is dropped, the calls stay.
    - A marker followed by a files block is moved to the last line.
    """
    messages = state.get("messages") or []
    last = messages[-1] if messages else None
    marker = handoff_marker(last)
    if not marker:
        return {}
    has_calls = bool(last.tool_calls or last.invalid_tool_calls)
    text_content = isinstance(last.content, str)

    if marker == DONE_HANDOFF and has_calls:
        if not text_content:
            return {}  # content blocks: leave the text; the calls keep the agent going
        return {"messages": [last.model_copy(update={"content": _without_marker(last.content, marker)})]}

    misplaced = text_content and _lines(last.content)[-1] != marker
    if not has_calls and not misplaced:
        return {}
    update: dict[str, Any] = {}
    if has_calls:
        update.update(
            tool_calls=[],
            invalid_tool_calls=[],
            additional_kwargs={k: v for k, v in last.additional_kwargs.items() if k != "tool_calls"},
        )
    if misplaced:
        update["content"] = f"{_without_marker(last.content, marker)}\n\n{marker}"
    return {"messages": [last.model_copy(update=update)]}


# ---------------------------------------------------------------------------- #
# Reminders
# ---------------------------------------------------------------------------- #
# After this many reminders in a row the agent still stopped without an exit
# line: the human is asked instead of sending another one.
NUDGE_LIMIT = 3


def consecutive_nudges(messages: list) -> int:
    """Reminders sent since the agent last ended with an exit line or the human wrote.

    Counted from the messages, so nothing has to be reset: a marker, or any human
    message that is not a reminder, ends the run of reminders.
    """
    count = 0
    for message in reversed(messages or []):
        if isinstance(message, HumanMessage):
            if message_kind(message) != NUDGE:
                break
            count += 1
        elif isinstance(message, AIMessage) and handoff_marker(message):
            break
    return count
