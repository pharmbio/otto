"""Run the lab-agent graph and manage conversations.

Typical usage from ./experiment.ipynb:

    from app.agent_runner import run_agent

    result = run_agent(
        conversation_id="exp-001",
        request="Design a cell painting protocol for a 384-well plate.",
    )

Conversation state is persisted to a SQLite checkpointer at
``persistence/agent_checkpoints.sqlite``, keyed by ``conversation_id``
(used as the LangGraph ``thread_id``). Re-using the same ``conversation_id``
continues that conversation; a new id starts a fresh one.

A small companion table (``cagent_conversations``) in the same database tracks
lightweight metadata (title, timestamps, message count) so the CLI can list
and resume past conversations without loading any LLM / API key.
"""

from __future__ import annotations

import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command


from backend.chat_models import (
    REASONING_CHOICES,
    choose_reasoning,
    current_reasoning,
    reasoning_from_env,
)
from core.agents.agent_system import create_app
from core.agents.handoff import split_handoff
from core.agents.message_kinds import NUDGE, PLATFORM, message_kind
from core.tools import workspace
from core.tools.work_log import work_log_path, write_work_log

# Load OPENLLM_API_KEY (and anything else) from the repo-root .env once on import.
load_dotenv()

# Persistent SQLite store for conversation checkpoints + metadata.
PERSISTENCE_DIR = Path(__file__).resolve().parents[1] / "persistence"
DB_PATH = PERSISTENCE_DIR / "agent_checkpoints.sqlite"

_META_TABLE = "cagent_conversations"

#: How the database journals, and why it is not the default.
#:
#: ``SqliteSaver.setup()`` runs ``PRAGMA journal_mode=WAL``. WAL keeps committed
#: data in a side file (``-wal``) indexed through shared memory (``-shm``), and
#: needs mmap and real POSIX locking to do it. A Docker Desktop bind mount on
#: macOS provides neither, so the same database file opened from inside a
#: container and from the host does not agree about where the committed rows
#: are. On 2026-12-25 that cost this project every stored conversation: the
#: WAL was discarded at container shutdown and the main file was a husk.
#:
#: A rollback journal puts every committed byte in the database file itself
#: before the commit returns, which is what makes one file safe to share
#: between the host app and the container. Writes are slower; the checkpoints
#: survive. ``journal_mode`` is sticky in the file, but ``setup()`` sets WAL
#: again in each new process, so every connection re-asserts this.
JOURNAL_MODE = "DELETE"

# Graph steps per call (a model call with tool calls is three: model, after-model,
# tools). The agent's own limit is MODEL_CALL_LIMIT model calls per activation
# (core/agents/middleware.py); this cap is the backstop for the whole turn.
RECURSION_LIMIT = 300
# Cached graph (needs LLMs/API key) and a read-only checkpointer (does not).
_app = None
_app_checkpointer: Optional[SqliteSaver] = None
_read_checkpointer: Optional[SqliteSaver] = None


# --------------------------------------------------------------------------- #
# Low-level connections
# --------------------------------------------------------------------------- #
def _open(path: Path) -> sqlite3.Connection:
    """Every connection to the store is opened here, journalling as JOURNAL_MODE."""
    PERSISTENCE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
    return conn


def _saver(path: Path) -> SqliteSaver:
    """A SqliteSaver whose database stays out of WAL mode.

    ``setup()`` is what sets WAL, so it is run here, deliberately and once,
    before the journal mode is put back. Afterwards ``is_setup`` is true and
    the saver never touches the pragma again.
    """
    saver = SqliteSaver(_open(path))
    saver.setup()
    saver.conn.execute(f"PRAGMA journal_mode={JOURNAL_MODE}")
    saver.conn.commit()
    return saver


def _meta_conn() -> sqlite3.Connection:
    """Open a connection to the metadata DB, ensuring the table exists.

    Independent of the agent graph, so listing/inspecting conversations never
    requires an API key or building any LLM.
    """
    conn = _open(DB_PATH)
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_META_TABLE} (
            conversation_id TEXT PRIMARY KEY,
            title           TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL,
            message_count   INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.commit()
    return conn


def _get_read_checkpointer() -> SqliteSaver:
    """A SqliteSaver used purely for reads (history) — no LLM required."""
    global _read_checkpointer
    if _read_checkpointer is None:
        _read_checkpointer = _saver(DB_PATH)
    return _read_checkpointer


def _get_app():
    """Build (once) and return the compiled graph backed by a SQLite checkpointer."""
    global _app, _app_checkpointer
    if _app is None:
        if _app_checkpointer is None:
            # check_same_thread=False so the connection is usable across notebook cells.
            _app_checkpointer = _saver(DB_PATH)
        _app = create_app(_app_checkpointer)
    return _app


# --------------------------------------------------------------------------- #
# Reasoning: what the front ends set, and what the next turn is built with
# --------------------------------------------------------------------------- #
# The model is built with the graph (``create_app`` -> ``build_chat_model``), so a
# changed setting reaches the service only in a model built after it. Dropping the
# cached graph is how that happens; the checkpointer is kept, because it owns the
# one connection to the store (CLAUDE.md: one writer, and never a second WAL).
# A turn already streaming holds its own reference and finishes as it started.
#: What a front end is told when ``.env`` holds a switch the service would refuse.
#: Nothing is in force then: the next model build raises the same error.
UNREADABLE = {"choice": None, "thinking": None, "effort": None, "budget": None,
              "chosen": False}


def reasoning_state() -> dict[str, Any]:
    """What the interfaces show: the setting in force, and what ``.env`` would say.

    Never raises. A bad switch in ``.env`` already stops every model call; the
    page that would let someone pick their way out of it must still render.
    """
    try:
        from_file = reasoning_from_env().choice
        trouble = None
    except RuntimeError as exc:  # a switch in .env the service would refuse
        from_file, trouble = None, str(exc)
    try:
        state = current_reasoning().as_dict()
    except RuntimeError as exc:  # no choice made, and the file is the bad one
        state = dict(UNREADABLE)
        trouble = trouble or str(exc)
    state.update(env_choice=from_file, env_error=trouble, options=list(REASONING_CHOICES))
    return state


def set_reasoning(choice: Optional[str]) -> dict[str, Any]:
    """Pick the reasoning from a front end; it holds from the next turn on.

    ``choice`` is one of ``REASONING_CHOICES``; ``env`` or ``None`` hands the
    setting back to ``.env``. Raises ``ValueError`` for anything else.
    """
    global _app
    choose_reasoning(choice)
    _app = None
    return reasoning_state()


# --------------------------------------------------------------------------- #
# Conversation metadata
# --------------------------------------------------------------------------- #
def new_conversation_id() -> str:
    """Generate a fresh, human-readable, unique conversation id."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _make_title(request: str, max_words: int = 6) -> Optional[str]:
    """A short, human-friendly title: the first few words of the request.

    Truncated requests get a trailing ``...`` (e.g. "Design a cell painting
    protocol...").
    """
    words = (request or "").split()
    if not words:
        return None
    head = " ".join(words[:max_words])
    return f"{head}..." if len(words) > max_words else head


def register_conversation(conversation_id: str, title: Optional[str] = None) -> None:
    """Create a metadata row for a conversation if it doesn't already exist.

    An existing row's title is preserved; only ``updated_at`` is refreshed.
    """
    conn = _meta_conn()
    try:
        now = _now_iso()
        exists = conn.execute(
            f"SELECT 1 FROM {_META_TABLE} WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if exists is None:
            conn.execute(
                f"INSERT INTO {_META_TABLE} "
                "(conversation_id, title, created_at, updated_at, message_count) "
                "VALUES (?, ?, ?, ?, 0)",
                (conversation_id, title, now, now),
            )
        elif title:
            # Keep the original title; fill it in only if it was empty.
            conn.execute(
                f"UPDATE {_META_TABLE} "
                "SET updated_at = ?, title = COALESCE(title, ?) "
                "WHERE conversation_id = ?",
                (now, title, conversation_id),
            )
        else:
            conn.execute(
                f"UPDATE {_META_TABLE} SET updated_at = ? WHERE conversation_id = ?",
                (now, conversation_id),
            )
        conn.commit()
    finally:
        conn.close()


def set_conversation_title(conversation_id: str, title: str) -> None:
    """Set (or overwrite) a conversation's title, creating the row if needed."""
    conn = _meta_conn()
    try:
        now = _now_iso()
        exists = conn.execute(
            f"SELECT 1 FROM {_META_TABLE} WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if exists is None:
            conn.execute(
                f"INSERT INTO {_META_TABLE} "
                "(conversation_id, title, created_at, updated_at, message_count) "
                "VALUES (?, ?, ?, ?, 0)",
                (conversation_id, title, now, now),
            )
        else:
            conn.execute(
                f"UPDATE {_META_TABLE} SET title = ?, updated_at = ? "
                "WHERE conversation_id = ?",
                (title, now, conversation_id),
            )
        conn.commit()
    finally:
        conn.close()


def _touch_conversation(conversation_id: str, message_count: int) -> None:
    conn = _meta_conn()
    try:
        conn.execute(
            f"UPDATE {_META_TABLE} SET updated_at = ?, message_count = ? "
            "WHERE conversation_id = ?",
            (_now_iso(), message_count, conversation_id),
        )
        conn.commit()
    finally:
        conn.close()


def _distinct_threads(conn: sqlite3.Connection) -> list[str]:
    """Thread ids present in the checkpointer (covers convs created elsewhere)."""
    try:
        rows = conn.execute("SELECT DISTINCT thread_id FROM checkpoints").fetchall()
        return [r[0] for r in rows]
    except sqlite3.OperationalError:
        return []  # checkpoints table not created yet


def list_conversations() -> list[dict[str, Any]]:
    """Return all known conversations, most-recently-updated first.

    Each item: ``{id, title, created_at, updated_at, message_count}``.
    Works without any API key.
    """
    conn = _meta_conn()
    try:
        rows = conn.execute(
            f"SELECT conversation_id, title, created_at, updated_at, message_count "
            f"FROM {_META_TABLE} ORDER BY updated_at DESC"
        ).fetchall()
        known = {r[0] for r in rows}
        convs = [
            {
                "id": r[0],
                "title": r[1],
                "created_at": r[2],
                "updated_at": r[3],
                "message_count": r[4],
            }
            for r in rows
        ]
        # Surface any checkpointed threads that lack a metadata row.
        for thread_id in _distinct_threads(conn):
            if thread_id not in known:
                convs.append(
                    {
                        "id": thread_id,
                        "title": None,
                        "created_at": None,
                        "updated_at": None,
                        "message_count": None,
                    }
                )
    finally:
        conn.close()
    return convs


def delete_conversation(conversation_id: str) -> None:
    """Permanently remove a conversation: its metadata row and all of its
    checkpointer state (checkpoints + pending writes for that thread)."""
    conn = _meta_conn()
    try:
        conn.execute(
            f"DELETE FROM {_META_TABLE} WHERE conversation_id = ?",
            (conversation_id,),
        )
        for table in ("checkpoints", "writes"):
            try:
                conn.execute(
                    f"DELETE FROM {table} WHERE thread_id = ?", (conversation_id,)
                )
            except sqlite3.OperationalError:
                pass  # table not created yet
        conn.commit()
    finally:
        conn.close()


def conversation_exists(conversation_id: str) -> bool:
    conn = _meta_conn()
    try:
        if conn.execute(
            f"SELECT 1 FROM {_META_TABLE} WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone():
            return True
        try:
            return bool(
                conn.execute(
                    "SELECT 1 FROM checkpoints WHERE thread_id = ? LIMIT 1",
                    (conversation_id,),
                ).fetchone()
            )
        except sqlite3.OperationalError:
            return False
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Running the agent
# --------------------------------------------------------------------------- #
def _graph_input(request: Optional[str], resume: Any) -> Any:
    """A new request starts a turn; ``resume`` answers the interrupt the graph
    is paused on (ask_human / human_approval / lab_platform)."""
    if resume is not None:
        return Command(resume=resume)
    return {"messages": [HumanMessage(content=request)]}


def _use_conversation(conversation_id: str) -> None:
    """Point the tools' output scope (and the work log) at this conversation.

    Without it every conversation wrote into ``outputs/scratch/``, and the work
    logs of different conversations would overwrite each other.
    """
    workspace.set_conversation(conversation_id)


def run_agent(
    conversation_id: str, request: Optional[str], resume: Any = None
) -> dict[str, Any]:
    """Run the agent graph for one user request (blocking).

    Args:
        conversation_id: Stable id for this conversation; persisted as the
            LangGraph thread_id. Re-use it to continue the same conversation.
        request: The user's request text.
        resume: Answer to a pending interrupt instead of a new request, e.g.
            ``{"choice": "revise", "message": "..."}`` or just ``"approve"``.

    Returns:
        The final graph state (a dict containing the full ``messages`` list).
        If the graph paused for the human, it also holds ``__interrupt__``.
    """
    register_conversation(conversation_id, title=_make_title(request))
    _use_conversation(conversation_id)
    app = _get_app()
    config = {"configurable": {"thread_id": conversation_id}, 'recursion_limit': RECURSION_LIMIT}
    result = app.invoke(_graph_input(request, resume), config=config)
    _touch_conversation(conversation_id, len(result.get("messages") or []))
    return result


def stream_agent(conversation_id: str, request: Optional[str], resume: Any = None):
    """Stream graph updates for one user request (handy for watching progress).

    Yields one dict per node update, e.g. ``{"lab": {...}}``.
    Metadata is refreshed once the stream is fully consumed.
    """
    register_conversation(conversation_id, title=_make_title(request))
    _use_conversation(conversation_id)
    app = _get_app()
    config = {"configurable": {"thread_id": conversation_id}, 'recursion_limit': RECURSION_LIMIT}
    yield from app.stream(
        _graph_input(request, resume),
        config=config,
        stream_mode="updates",
    )
    try:
        snapshot = app.get_state(config)
        msgs = snapshot.values.get("messages", []) if snapshot else []
        _touch_conversation(conversation_id, len(msgs))
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# Semantic event stream (tool calls / results / text), for a rich UI
# --------------------------------------------------------------------------- #
# The agent ("lab") is a `create_agent` *subgraph* whose internal nodes are
# "model" (the LLM turn), the middleware hooks and "tools" (tool execution).
# Streaming the top graph alone only surfaces the agent's final merged state —
# so tool calls/results are invisible. Streaming with
# ``subgraphs=True`` exposes those internal updates; we translate the raw
# message deltas into small, render-ready event dicts:
#
#   {"type": "narration",    "stage": str, "text": str}
#   {"type": "tool_call",    "stage": str, "name": str, "args": dict, "id": str}
#   {"type": "tool_result",  "stage": str, "name": str, "content": str,
#                            "id": str, "status": str | None}
#   {"type": "final",        "stage": str, "text": str, "handoff": str | None}
#   {"type": "user",         "text": str, "kind": str}   # a human-side message
#   {"type": "interrupt",    "payload": dict}            # graph paused for the human
#
# ``handoff`` is the exit line of a final message: "done" or "human" (and, in
# conversations of the two-agent system, "research" / "protocol"); the marker
# line is stripped from ``text``. In a stored narration (text + tool calls) a
# marker never took effect: the tools ran and the agent went on. That happened
# before ``handoff.stop_at_handoff`` existed, and such a narration carries
# ``handoff_ignored`` so replayed history shows it.
#
# ``user`` events: the replayed history has one per human message, with its
# ``kind`` (message_kinds: request, answer, revision, nudge, platform). Live,
# only reminders and platform events are emitted: the human just typed the rest.
#
# ``stage`` is the top-level node name ("lab"; old conversations "research_agent",
# "protocol_agent").


def _text_of(message: Any) -> str:
    """Best-effort plain-text extraction from a message's content."""
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                parts.append(block.get("text") or block.get("content") or "")
            else:
                parts.append(str(block))
        return "".join(parts)
    return str(content)


def _identity_keys(message: BaseMessage) -> set:
    """Every identifier a message can be recognised by across re-emissions.

    A message is streamed twice: once as its own node's update, then again in
    the parent graph's merged update. Keying on ``id`` alone is not enough —
    when a step fires **parallel** tool calls, each ``ToolMessage`` is emitted
    with ``id=None`` (LangGraph's ``add_messages`` reducer stamps the uuid
    afterwards), so the second sighting carries a key the first never had and
    the result is rendered a second time. AI messages keep their model-assigned
    id both times, which is why the duplicates showed up as a block of callless
    tool results after the stage's answer.

    So key on what is fixed at creation: the tool-call id a result answers (or,
    for an AI message, the calls it makes), the id once assigned, and object
    identity as a last resort for messages that have neither.
    """
    keys = set()
    message_id = getattr(message, "id", None)
    if message_id:
        keys.add(("id", message_id))
    call_id = getattr(message, "tool_call_id", None)          # ToolMessage
    if call_id:
        keys.add(("result_of", call_id))
    for call in getattr(message, "tool_calls", None) or []:   # AIMessage
        if call.get("id"):
            keys.add(("calls", call["id"]))
    return keys or {("object", id(message))}


def _events_for_message(message: BaseMessage, stage: Optional[str], live: bool = False):
    """Yield UI events for a single AI/Tool message.

    ``live``: the message comes straight from the model node, before the
    after-model middleware (``stop_at_handoff``), whose replacement is deduped by
    id and never rendered. So the live event shows what that middleware is about
    to make of it: a question (``HANDOFF: human``) with tool calls is rendered as
    final, since its calls are dropped; ``HANDOFF: done`` with tool calls as a
    narration, since its marker is dropped and the tools run.
    """
    if isinstance(message, AIMessage):
        text, handoff = split_handoff(_text_of(message).strip())
        tool_calls = getattr(message, "tool_calls", None) or []
        if tool_calls and not (live and handoff == "human"):
            if text:
                event = {"type": "narration", "stage": stage, "text": text}
                if handoff and not live:
                    event["handoff_ignored"] = handoff
                yield event
            for call in tool_calls:
                yield {
                    "type": "tool_call",
                    "stage": stage,
                    "name": call.get("name"),
                    "args": call.get("args") or {},
                    "id": call.get("id"),
                }
        elif text or handoff:
            yield {"type": "final", "stage": stage, "text": text, "handoff": handoff}
    elif isinstance(message, ToolMessage):
        yield {
            "type": "tool_result",
            "stage": stage,
            "name": getattr(message, "name", None),
            "content": _text_of(message),
            "id": getattr(message, "tool_call_id", None),
            "status": getattr(message, "status", None),
        }


def events_from_messages(messages: list[BaseMessage]):
    """Turn a persisted message history into the same UI event stream.

    Keeps the live view (``stream_events``) and the replayed view (``/history``,
    ``/resume``) visually identical. ``stage`` is taken from each AI message's
    ``name`` and carried onto the tool results that follow it.
    """
    stage: Optional[str] = None
    for message in messages or []:
        if isinstance(message, HumanMessage):
            yield {"type": "user", "text": _text_of(message), "kind": message_kind(message)}
        elif isinstance(message, AIMessage):
            stage = getattr(message, "name", None) or stage
            yield from _events_for_message(message, stage)
        elif isinstance(message, ToolMessage):
            yield from _events_for_message(message, stage)


# Human-side messages a node writes that the human has not just typed.
_LIVE_USER_KINDS = frozenset({NUDGE, PLATFORM})


def stream_events(
    conversation_id: str, request: Optional[str] = None, resume: Any = None
):
    """Stream UI events for one user request, including in-stage tool activity.

    Yields the event dicts documented above as the agent works, so a UI can show
    tool calls and their results live (not just each stage's final answer).
    When the graph pauses for the human it yields an ``interrupt`` event last;
    call again with ``resume=<answer>`` to continue.
    """
    register_conversation(conversation_id, title=_make_title(request))
    _use_conversation(conversation_id)
    app = _get_app()
    config = {"configurable": {"thread_id": conversation_id}, "recursion_limit": RECURSION_LIMIT}

    # The same message object is emitted both inside its subgraph and again in
    # the parent's merged update; dedupe so each is rendered exactly once.
    #
    # Seed the set with every message already persisted for this conversation:
    # each `create_agent` node returns its *full* accumulated `messages`
    # list as its parent-graph update, so on a continued turn that merged update
    # re-emits all of the prior turns' AI/tool messages. Without this seeding,
    # they would be re-rendered before the new answer (the set is recreated per
    # call, so within-turn dedup alone can't catch them).
    seen: set = set()
    try:
        snapshot = app.get_state(config)
        for message in (snapshot.values.get("messages", []) if snapshot else []):
            seen |= _identity_keys(message)
    except Exception:
        pass

    for namespace, update in app.stream(
        _graph_input(request, resume),
        config=config,
        stream_mode="updates",
        subgraphs=True,
    ):
        if not isinstance(update, dict):
            continue
        # namespace like ("lab:<uuid>",); () for the top graph.
        ns_stage = namespace[0].split(":")[0] if namespace else None
        for node_name, node_update in update.items():
            if node_name == "__interrupt__":
                for item in node_update:
                    yield {"type": "interrupt", "payload": item.value}
                continue
            if not isinstance(node_update, dict):
                continue
            messages = node_update.get("messages") or []
            if isinstance(messages, BaseMessage):
                messages = [messages]
            stage = ns_stage or node_name
            for message in messages:
                keys = _identity_keys(message)
                if keys & seen:
                    continue
                seen |= keys
                if isinstance(message, HumanMessage):
                    kind = message_kind(message)
                    if kind in _LIVE_USER_KINDS:
                        yield {"type": "user", "text": _text_of(message), "kind": kind}
                    continue
                yield from _events_for_message(message, stage, live=True)

    try:
        snapshot = app.get_state(config)
        msgs = snapshot.values.get("messages", []) if snapshot else []
        _touch_conversation(conversation_id, len(msgs))
    except Exception:
        pass


def get_history(conversation_id: str) -> list[BaseMessage]:
    """Return the persisted message history for a conversation, or [] if none.

    Uses a read-only checkpointer, so it works without an API key.
    """
    config = {"configurable": {"thread_id": conversation_id}, "recursion_limit": RECURSION_LIMIT}
    try:
        tup = _get_read_checkpointer().get_tuple(config)
    except Exception:
        return []
    if not tup or not tup.checkpoint:
        return []
    return tup.checkpoint.get("channel_values", {}).get("messages", []) or []


def rebuild_work_log(conversation_id: str) -> Optional[Path]:
    """Rewrite ``outputs/<conversation_id>/work_log.ipynb`` from the database.

    The agent rewrites it whenever it stops; this repairs it after a crash or an
    interrupted run. Returns the path, or None when the conversation has no
    messages. Works without an API key.
    """
    messages = get_history(conversation_id)
    if not messages:
        return None
    return write_work_log(
        messages,
        path=work_log_path(workspace.scope_for(conversation_id)),
        conversation_id=conversation_id,
    )


def last_message(result: dict[str, Any]) -> str:
    """Convenience: pull the final message's text out of a run_agent result."""
    messages = result.get("messages") or []
    if not messages:
        return ""
    content = messages[-1].content
    return content if isinstance(content, str) else str(content)
