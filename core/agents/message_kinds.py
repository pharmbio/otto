"""What a message is, read from its metadata rather than its text.

Several parts of the system need to know what a ``HumanMessage`` is: the context
view (does it start a new task segment?), the work log (round counter, cell
kinds), the router (how many reminders in a row?) and the CLI (how to show it).
Reading that from the text breaks the moment a human types something that looks
like a platform header, so the nodes that create messages tag them instead::

    additional_kwargs["cagent"] = {"kind": "answer"}

Kinds of human messages:

- ``request``: typed by the human as a new request. Untagged messages are requests.
- ``answer``: the human's reply to the agent's question (``ask_human``).
- ``revision``: changes asked for at the approval step (``human_approval``).
- ``nudge``: the reminder sent when the agent stopped without an exit line.
- ``platform``: a lab-platform event (``lab_platform``; see ``platform_event``).

AI messages are ``agent``, except the message ``ModelCallLimitMiddleware``
writes when the agent runs out of model calls, which is tagged ``call_limit``.

Only ``additional_kwargs`` is used, never ``name``: langchain-openai sends a
message's ``name`` to the API, while the rest of ``additional_kwargs`` stays local.

Conversations recorded before the tags existed have untagged platform messages
starting with ``LEGACY_RUN_FINISHED_PREFIX`` or ``LEGACY_DEVICE_REPLY_PREFIX``;
those still count as ``platform``.
"""

from __future__ import annotations

import uuid
from typing import Any, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

META_KEY = "cagent"

REQUEST = "request"
ANSWER = "answer"
REVISION = "revision"
NUDGE = "nudge"
PLATFORM = "platform"
AGENT = "agent"
TOOL = "tool"
CALL_LIMIT = "call_limit"
MODEL_ERROR = "model_error"

# Human-message kinds that start a new task segment (see context.py).
SEGMENT_STARTS = frozenset({REQUEST, PLATFORM})

# Kinds an AI message may carry: both are a node stopping the agent, not the
# agent speaking. Anything else on an AI message is ignored (it is AGENT).
AI_KINDS = frozenset({CALL_LIMIT, MODEL_ERROR})

# First lines of the platform messages of the two-agent system.
LEGACY_DEVICE_REPLY_PREFIX = "[Lab platform reply]"
LEGACY_RUN_FINISHED_PREFIX = "[Lab platform: run finished]"


def text_of(message: BaseMessage) -> str:
    """Plain text of a message's content (string or content blocks)."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(str(block.get("text") or block.get("content") or ""))
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def meta_of(message: Any) -> dict:
    """The ``cagent`` metadata of a message, or ``{}``."""
    kwargs = getattr(message, "additional_kwargs", None) or {}
    meta = kwargs.get(META_KEY)
    return meta if isinstance(meta, dict) else {}


def tagged(content: str, kind: str, **extra: Any) -> HumanMessage:
    """A ``HumanMessage`` carrying its kind (and any extra metadata).

    It gets its id here rather than from ``add_messages``: the event stream
    dedupes by id (``agent_runner._identity_keys``), and a message first seen
    without one would be shown again when the agent's update repeats it.
    """
    return HumanMessage(
        content=content,
        id=str(uuid.uuid4()),
        additional_kwargs={META_KEY: {"kind": kind, **extra}},
    )


def legacy_platform_status(message: Any) -> Optional[str]:
    """``finished`` / ``error`` for an untagged platform message of the old system."""
    if not isinstance(message, HumanMessage) or meta_of(message):
        return None
    head = text_of(message).lstrip()
    if head.startswith(LEGACY_RUN_FINISHED_PREFIX):
        return "finished"
    if head.startswith(LEGACY_DEVICE_REPLY_PREFIX):
        return "error"
    return None


def message_kind(message: Any) -> Optional[str]:
    """The kind of a message (module docstring); ``None`` for anything else."""
    if isinstance(message, HumanMessage):
        kind = meta_of(message).get("kind")
        if isinstance(kind, str) and kind:
            return kind
        if legacy_platform_status(message):
            return PLATFORM
        return REQUEST
    if isinstance(message, AIMessage):
        # The agent writes its own messages, so only the kinds a node tags on
        # its behalf are trusted; anything else is ordinary agent output.
        kind = meta_of(message).get("kind")
        return kind if kind in AI_KINDS else AGENT
    if isinstance(message, ToolMessage):
        return TOOL
    return None


def starts_segment(message: Any, segment_starts: frozenset = SEGMENT_STARTS) -> bool:
    """A human message whose kind opens a new task segment."""
    return isinstance(message, HumanMessage) and message_kind(message) in segment_starts
