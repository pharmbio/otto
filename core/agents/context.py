"""What the agent's model sees: a filter on the stored message history.

The state keeps every message: the checkpoint DB, ``/history`` and the event
stream see everything, and tool traffic is also written to ``work_log.ipynb``
(``core.tools.work_log``). What one model call is given is decided here,
by ``visible_messages``; it never changes the state.

Most of what the agent's tools return is reading skill files (69-96% of the tool
traffic in the recorded conversations): large, stable text the agent can read again
at any time. The rest is work whose results are in files. So tool traffic is kept
in view only while it is about the task at hand, and the conversation itself
always is. The view has three parts:

1. **The spine, always.** Every human message (requests, answers, revisions,
   reminders), every lab-platform event, and every final message of the agent
   (no tool calls), with its exit line and ``Files:`` list.
2. **Tool traffic of the current task segment.** A segment starts at a message
   whose kind is in ``segment_starts`` (default: a new request or a platform
   event; see ``message_kinds``). The human's answer to a question, a revision
   asked for at approval, and a reminder continue the segment. Earlier segments'
   tool calls and results are hidden.
3. **A carry-over note**, view-only and written by code, right after the
   segment's first message: the skill files read in the previous segment, now
   hidden, so the agent re-reads only what it needs.

Rules kept from the two-agent view:

- An AI message with tool calls and its ToolMessages are shown or hidden together
  (OpenAI rejects a half pair). A tool call without a result (a crash mid-call) is
  hidden.
- Safety net: if the segment's tool traffic passes ``budget_tokens`` (characters /
  4), the oldest activations of the segment (runs of agent messages between two
  human messages) are hidden first. The current activation never is.

Every AI message counts as the agent's own, including those of the two-agent
system (``research_agent`` / ``protocol_agent``) in stored conversations.

Everything here is plain code over the message list: no LLM call, same input →
same output. Within a segment the view only grows at the end (prompt caching);
it changes shape only where a segment starts.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from core.agents.handoff import LEGACY_MARKERS, split_handoff
from core.agents.message_kinds import (
    PLATFORM,
    SEGMENT_STARTS,
    message_kind,
    starts_segment,
    text_of,
)

__all__ = [
    "CARRY_OVER_HEADER",
    "DEFAULT_OWN_TRAFFIC_BUDGET",
    "call_ids",
    "carry_over_note",
    "has_tool_calls",
    "is_lab_platform",
    "recipient_of",
    "segment_start_index",
    "skill_files_read",
    "text_of",
    "visible_messages",
]

# Shown tool traffic above this many (estimated) tokens hides the segment's oldest
# activations. A safety net for very long tasks.
DEFAULT_OWN_TRAFFIC_BUDGET = 60_000

# Rough token estimate: characters / 4. Deterministic and dependency-free; the
# budget is a safety net, not an exact limit.
CHARS_PER_TOKEN = 4

CARRY_OVER_HEADER = "[context note]"

SKILLS_PREFIX = "skills/"
_RESOLVED = re.compile(r"^\[resolved '.*?' → (.+?)\]")


# ---------------------------------------------------------------------------- #
# Message helpers (shared with the work log)
# ---------------------------------------------------------------------------- #
def is_lab_platform(message: BaseMessage) -> bool:
    """A lab-platform event (``platform_event``), tagged or from the old system."""
    return isinstance(message, HumanMessage) and message_kind(message) == PLATFORM


def has_tool_calls(message: BaseMessage) -> bool:
    return isinstance(message, AIMessage) and bool(
        message.tool_calls or message.invalid_tool_calls
    )


def call_ids(message: AIMessage) -> list[str]:
    calls = list(message.tool_calls or []) + list(message.invalid_tool_calls or [])
    return [c.get("id") for c in calls if c.get("id")]


def recipient_of(message: BaseMessage) -> str:
    """Who a final message is for: ``<agent>_agent`` for an old-system handoff, else ``human``."""
    _, target = split_handoff(text_of(message))
    return f"{target}_agent" if target in LEGACY_MARKERS.values() else "human"


def segment_start_index(
    messages: list[BaseMessage], segment_starts: frozenset = SEGMENT_STARTS
) -> int:
    """Index of the message that started the current segment, or -1 (no start yet)."""
    for i in range(len(messages) - 1, -1, -1):
        if starts_segment(messages[i], segment_starts):
            return i
    return -1


# ---------------------------------------------------------------------------- #
# Tool-call groups
# ---------------------------------------------------------------------------- #
def _tool_groups(messages: list[BaseMessage]) -> dict[int, list[int]]:
    """AI-with-tool-calls index → indices of the ToolMessages answering it."""
    owner: dict[str, int] = {}
    groups: dict[int, list[int]] = {}
    for i, message in enumerate(messages):
        if has_tool_calls(message):
            groups[i] = []
            for call_id in call_ids(message):
                owner[call_id] = i
        elif isinstance(message, ToolMessage) and message.tool_call_id in owner:
            groups[owner[message.tool_call_id]].append(i)
    return groups


def _complete(messages: list[BaseMessage], ai_index: int, results: list[int]) -> bool:
    answered = {messages[i].tool_call_id for i in results}
    wanted = call_ids(messages[ai_index])
    return bool(wanted) and set(wanted) <= answered


def _activations(messages: list[BaseMessage], indices: Iterable[int]) -> list[list[int]]:
    """Split tool-call indices into activations: runs between two human messages."""
    marks = set(indices)
    runs: list[list[int]] = []
    current: list[int] = []
    for i, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            if current:
                runs.append(current)
                current = []
            continue
        if i in marks:
            current.append(i)
    if current:
        runs.append(current)
    return runs


def _estimate_tokens(messages: list[BaseMessage], indices: Iterable[int]) -> int:
    chars = 0
    for i in indices:
        message = messages[i]
        chars += len(text_of(message))
        for call in getattr(message, "tool_calls", None) or []:
            chars += len(str(call.get("args") or ""))
    return chars // CHARS_PER_TOKEN


# ---------------------------------------------------------------------------- #
# Carry-over note
# ---------------------------------------------------------------------------- #
def _skill_path(call: dict, result: Optional[ToolMessage]) -> Optional[str]:
    """The skill file a successful ``read_file`` call read, repo-relative, or None."""
    if call.get("name") != "read_file" or result is None:
        return None
    output = text_of(result)
    if output.startswith("Error:"):
        return None
    candidates = [str((call.get("args") or {}).get("file_path") or "")]
    first = output.splitlines()[0] if output else ""
    resolved = _RESOLVED.match(first)
    if resolved:
        candidates.insert(0, resolved.group(1))
    for path in candidates:
        path = path.replace("\\", "/")
        if SKILLS_PREFIX in path:
            return path[path.index(SKILLS_PREFIX):]
    return None


def skill_files_read(messages: list[BaseMessage], start: int, end: int) -> list[str]:
    """Skill files read by tool calls in ``messages[start:end]``, first-read order."""
    results = {
        m.tool_call_id: m for m in messages[start:end]
        if isinstance(m, ToolMessage) and m.tool_call_id
    }
    seen: list[str] = []
    for message in messages[start:end]:
        if not has_tool_calls(message):
            continue
        for call in message.tool_calls or []:
            path = _skill_path(call, results.get(call.get("id")))
            if path and path not in seen:
                seen.append(path)
    return seen


def carry_over_note(paths: list[str]) -> HumanMessage:
    listed = "\n".join(f"- {path}" for path in paths)
    return HumanMessage(content=(
        f"{CARRY_OVER_HEADER} A new task started. Your tool calls from earlier tasks are "
        "hidden now (they are in work_log.ipynb). In the previous task you read these skill "
        f"files; re-read only what this task needs:\n{listed}"
    ))


# ---------------------------------------------------------------------------- #
# The view
# ---------------------------------------------------------------------------- #
def visible_messages(
    messages: list[BaseMessage],
    budget_tokens: Optional[int] = DEFAULT_OWN_TRAFFIC_BUDGET,
    segment_starts: frozenset = SEGMENT_STARTS,
) -> list[BaseMessage]:
    """The messages the agent's model is given, in order (see module docstring).

    Args:
        messages: The full stored history (not modified).
        budget_tokens: Cap on the segment's shown tool traffic; ``None`` disables it.
        segment_starts: Human-message kinds that start a new segment.
    """
    messages = list(messages)
    start = segment_start_index(messages, segment_starts)
    groups = _tool_groups(messages)

    # Complete tool-call groups of the current segment.
    shown_groups = [
        i for i, results in groups.items() if i > start and _complete(messages, i, results)
    ]

    if budget_tokens is not None and shown_groups:
        runs = _activations(messages, shown_groups)

        def cost(run: list[int]) -> int:
            return sum(_estimate_tokens(messages, [i, *groups[i]]) for i in run)

        total = sum(cost(run) for run in runs)
        # Drop whole activations, oldest first; never the current (last) one.
        while total > budget_tokens and len(runs) > 1:
            total -= cost(runs.pop(0))
        shown_groups = [i for run in runs for i in run]

    keep: set[int] = set()
    for i in shown_groups:
        keep.add(i)
        keep.update(groups[i])

    note = None
    if start >= 0:
        previous = segment_start_index(messages[:start], segment_starts)
        paths = skill_files_read(messages, max(previous, 0), start)
        note = carry_over_note(paths) if paths else None

    view: list[BaseMessage] = []
    for i, message in enumerate(messages):
        if isinstance(message, ToolMessage) or has_tool_calls(message):
            if i in keep:
                view.append(message)
        else:
            view.append(message)
        if i == start and note is not None:
            view.append(note)
    return view
