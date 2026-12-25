"""One turn at a time, and a way for a browser to answer what a turn asks.

The terminal app is a loop: read a line, stream the events, and whenever the
agent needs something — may this tool run, is this program approved, keep
waiting? — block on the keyboard. The GUI runs the same loop on a worker
thread, publishes the same events to every open page, and blocks on a
``threading.Event`` that an HTTP request sets. Nothing about the graph changes:
``stream_events`` is called exactly as ``cli.run_turn`` calls it, and the tool
gate is the same ``approvals.set_approval_handler`` seam.

Why one turn at a time, for the whole process and not per conversation:
``workspace.set_conversation()`` points *the* output scope at a conversation,
and ``python_executor`` keeps one interpreter for everybody
(``_global_executor``). Two turns at once would write each other's files. So a
run holds ``RUN_LOCK``; other conversations stay open and readable meanwhile.

Three things ask the human, and all three go through ``Session.ask``:

===================  =========================================================
tool approval        from inside a tool, on a LangGraph worker thread
                     (``approvals.request_approval``)
graph interrupt      ``ask_human`` / ``human_approval`` / ``lab_platform``,
                     on the turn thread, between two ``stream_events`` calls
stop                 the human, through ``Session.stop`` — it answers whatever
                     is open with its safe default and declines what follows
===================  =========================================================
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Optional

from app import agent_runner
from app.errors import explain
from core.tools.approvals import set_approval_handler
from core.tools import workspace
from web import config, render

logger = logging.getLogger(__name__)

#: How much of a tool result travels to the page. The work log keeps the whole
#: thing; a browser does not need 40 MB of it in one event.
TOOL_RESULT_LIMIT = 200_000

#: Seconds between the keep-alive comments that stop a proxy or a sleeping
#: laptop from dropping an idle event stream.
HEARTBEAT = 15.0

IDLE, RUNNING, WAITING = "idle", "running", "waiting"


# ---------------------------------------------------------------------------- #
# Events for the page
# ---------------------------------------------------------------------------- #
def _platform_fields(text: str) -> list[dict[str, str]]:
    """``status: finished`` … → rows, for the platform block.

    ``platform_event.render`` wrote these lines; reading them back keeps the GUI
    from having to import the event type, and an unparsable line simply becomes
    a row with no name.
    """
    rows: list[dict[str, str]] = []
    for line in (text or "").splitlines():
        if line.startswith("[Lab platform]"):
            continue
        if line.startswith("  ") and rows:          # a field's continuation line
            rows[-1]["value"] += "\n" + line.strip()
            continue
        name, separator, value = line.partition(":")
        if separator and name and " " not in name.strip():
            rows.append({"name": name.strip(), "value": value.strip()})
        elif line.strip():
            rows.append({"name": "", "value": line.strip()})
    return rows


def ui_event(event: dict[str, Any]) -> Optional[dict[str, Any]]:
    """An ``agent_runner`` event, rendered for the page.

    Markdown becomes HTML here rather than in the browser, so the page carries
    no Markdown library and model-written text can never become markup.
    """
    kind = event.get("type")
    stage = event.get("stage")

    if kind == "narration":
        text = (event.get("text") or "").strip()
        if not text and not event.get("handoff_ignored"):
            return None
        return {
            "type": "narration",
            "stage": stage,
            "stage_label": render.stage_label(stage),
            "html": render.markdown_html(text),
            "handoff_ignored": event.get("handoff_ignored"),
        }

    if kind == "tool_call":
        name = event.get("name")
        args = event.get("args") or {}
        return {
            "type": "tool_call",
            "stage": stage,
            "stage_label": render.stage_label(stage),
            "id": event.get("id"),
            "name": name,
            "summary": render.summarize_args(name, args),
            "body": render.tool_call_html(name, args),
        }

    if kind == "tool_result":
        text = event.get("content") or ""
        clipped = len(text) > TOOL_RESULT_LIMIT
        shown = text[:TOOL_RESULT_LIMIT] if clipped else text
        lines = text.count("\n") + 1 if text else 0
        return {
            "type": "tool_result",
            "stage": stage,
            "id": event.get("id"),
            "name": event.get("name"),
            "status": event.get("status"),
            "declined": text.lstrip().startswith("⛔"),
            "first_line": (text.splitlines() or [""])[0],
            "lines": lines,
            "text": shown,
            "clipped": clipped,
        }

    if kind == "final":
        return {
            "type": "final",
            "stage": stage,
            "stage_label": render.stage_label(stage),
            "html": render.markdown_html(event.get("text") or ""),
            "text": event.get("text") or "",
            "handoff": event.get("handoff"),
        }

    if kind == "user":
        text = event.get("text") or ""
        if event.get("kind") == "platform":
            return {"type": "platform", "fields": _platform_fields(text), "text": text}
        if event.get("kind") == "nudge":
            return {"type": "nudge", "text": text}
        return {"type": "user", "kind": event.get("kind") or "request", "text": text}

    return None


def history_events(conversation_id: str) -> list[dict[str, Any]]:
    """The whole conversation, in the same event shape as the live stream."""
    messages = agent_runner.get_history(conversation_id)
    rendered = (ui_event(event) for event in agent_runner.events_from_messages(messages))
    return [event for event in rendered if event]


# ---------------------------------------------------------------------------- #
# What the human is being asked
# ---------------------------------------------------------------------------- #
def _file_link(display_path: str) -> Optional[dict[str, str]]:
    """Where the file manager can find a file the approval step names."""
    path = Path(display_path)
    for root in config.roots():
        try:
            relative = (config.REPO_ROOT / path).resolve().relative_to(root.path.resolve())
        except (ValueError, OSError):
            continue
        return {"root": root.key, "rel": relative.as_posix()}
    return None


def check_lines(text: str) -> list[dict[str, Any]]:
    """A validator or linter summary as rows the page can colour.

    ``[PASS] parse: 7 steps`` → ok, ``[FAIL] …`` → not ok, anything else (a
    crash, ``ALL LAYERS PASSED``) keeps its text and gets no verdict.
    """
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        verdict = None
        if line.startswith("[PASS]") or line == "ALL LAYERS PASSED":
            verdict = "pass"
        elif line.startswith("[FAIL]") or line.startswith("[ERROR]"):
            verdict = "fail"
        elif line.startswith("[PROVISIONAL]"):
            verdict = "warn"
        elif line.startswith("validator unavailable") or line.startswith("validator crashed") \
                or line.startswith("linter unavailable") or line.startswith("linter crashed"):
            verdict = "warn"
        rows.append({"verdict": verdict, "text": line})
    return rows


#: The graph's option labels read as a menu beside the question, which is how
#: the terminal shows them. Here each one is a button on its own, far from the
#: text, so a bare "Approve" would not say what it approves. These restate the
#: same choices (the keys the graph acts on are untouched); a label the graph
#: already spells out in full is left alone.
BUTTON_LABELS = {
    ("human_approval", "approve"): "Approve these files",
    ("human_approval", "end"): "End the turn",
    ("question", "answer"): "Send answer",
}


def _button_label(kind: str, option: dict[str, Any]) -> dict[str, Any]:
    label = BUTTON_LABELS.get((kind, option.get("key")))
    return dict(option, label=label) if label else dict(option)


def interrupt_gate(payload: dict[str, Any]) -> dict[str, Any]:
    """A graph interrupt, rendered: the question, the options, and the files."""
    payload = payload if isinstance(payload, dict) else {}
    files = []
    for item in payload.get("files") or []:
        if not isinstance(item, dict):
            continue
        files.append(
            {
                "kind": item.get("kind") or "file",
                "path": item.get("path"),
                "link": _file_link(str(item.get("path") or "")),
                "checks": check_lines(item.get("validation") or ""),
            }
        )
    kind = payload.get("type") or "question"
    options = payload.get("options") or [{"key": "end", "label": "End the turn"}]
    return {
        "kind": kind,
        "question": payload.get("question") or "The agent is waiting for you",
        "options": [_button_label(kind, o) for o in options if isinstance(o, dict)],
        "files": files,
        "platform": (payload.get("platform") or "").strip(),
    }


def tool_gate(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """A tool call waiting for permission, rendered."""
    return {
        "kind": "tool_approval",
        "question": f"Let the agent run {name}?",
        "tool": name,
        "summary": render.summarize_args(name, args),
        "body": render.tool_call_html(name, args),
        "options": [
            {"key": "once", "label": "Run it once"},
            {"key": "always", "label": f"Run it, and stop asking for {name}"},
            {"key": "no", "label": "Don't run it", "message": True},
        ],
    }


@dataclass
class Gate:
    """A question on screen, and the thread waiting for its answer."""

    id: str
    payload: dict[str, Any]
    default: dict[str, Any]
    ready: threading.Event = field(default_factory=threading.Event)
    answer: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------------------- #
# A conversation's live state
# ---------------------------------------------------------------------------- #
class Session:
    """One conversation as the browser sees it: a state, a stream, a question."""

    def __init__(self, conversation_id: str) -> None:
        self.id = conversation_id
        self.state = IDLE
        self.gate: Optional[Gate] = None
        self.always_allow: set[str] = set()
        self.turn_events: list[dict[str, Any]] = []
        self.started_with: list[dict[str, Any]] = []   # history as the turn began
        self._subscribers: list[Queue] = []
        self._lock = threading.RLock()
        self._ask_lock = threading.Lock()   # parallel tool calls ask one at a time
        self._stop = False
        self._seq = 0
        self._turn_active = False
        self._thread: Optional[threading.Thread] = None

    # ------------------------------ streaming ------------------------------ #
    def subscribe(self) -> Queue:
        queue: Queue = Queue()
        with self._lock:
            self._subscribers.append(queue)
        return queue

    def unsubscribe(self, queue: Queue) -> None:
        with self._lock:
            if queue in self._subscribers:
                self._subscribers.remove(queue)

    def publish(self, event: dict[str, Any], *, remember: bool = True) -> None:
        with self._lock:
            self._seq += 1
            event = {**event, "seq": self._seq}
            if remember:
                self.turn_events.append(event)
            subscribers = list(self._subscribers)
        for queue in subscribers:
            queue.put(event)

    def _publish_state(self) -> None:
        self.publish({"type": "state", "state": self.state}, remember=False)

    def snapshot(self) -> dict[str, Any]:
        """Everything a page needs to draw this conversation from scratch.

        While a turn runs, the history is the one taken when it started, plus
        the turn's own events — the checkpointer is already writing the turn to
        disk, so re-reading it here would show some of it twice.
        """
        with self._lock:
            # A turn owns the history: it snapshotted it at the start, and the
            # checkpointer has been writing the rest of it to disk ever since,
            # so re-reading now would show part of the turn twice. Outside a
            # turn (a question put to a session that is not running one) the
            # stored conversation is the whole truth.
            running = self._turn_active
            return {
                "id": self.id,
                "state": self.state,
                "seq": self._seq,
                "events": (self.started_with + self.turn_events) if running
                else history_events(self.id),
                "gate": None if self.gate is None
                else {"id": self.gate.id, **self.gate.payload},
                "always_allow": sorted(self.always_allow),
            }

    # ------------------------------ questions ------------------------------ #
    def ask(self, payload: dict[str, Any], default: dict[str, Any]) -> dict[str, Any]:
        """Put a question on screen and block until a browser answers it.

        ``default`` is what a stop (or a page that never answers) means: always
        the safe choice — decline the tool, end the step.
        """
        with self._ask_lock:
            if self._stop:
                return default
            gate = Gate(id=uuid.uuid4().hex[:12], payload=payload, default=default)
            with self._lock:
                self.gate = gate
                self.state = WAITING
            self.publish({"type": "gate", "gate": {"id": gate.id, **payload}})
            gate.ready.wait()
            answer = gate.answer or default
            with self._lock:
                self.gate = None
                self.state = RUNNING
            self.publish({"type": "gate_closed", "gate_id": gate.id, "answer": answer})
            return answer

    def answer(self, gate_id: str, choice: str, message: str = "") -> bool:
        """Answer the open question. False when it is not (or no longer) open."""
        with self._lock:
            gate = self.gate
            if gate is None or gate.id != gate_id:
                return False
        gate.answer = {"choice": choice, "message": message or ""}
        gate.ready.set()
        return True

    def stop(self) -> None:
        """Stop the run at its next decision point.

        A model call cannot be taken back mid-flight, so this answers whatever
        is on screen with its safe default and declines every tool call and
        interrupt that follows — which brings the graph to END rather than
        leaving a half-run turn alive.
        """
        with self._lock:
            self._stop = True
            gate = self.gate
        if gate is not None:
            gate.answer = gate.default
            gate.ready.set()
        self.publish({"type": "notice", "text": "Stopping after the current step."},
                     remember=False)

    # ------------------------- the agent's gates --------------------------- #
    def approve_tool(self, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        """``approvals`` handler: may this tool call run?"""
        if self._stop:
            return False, "The user stopped the run."
        if name in self.always_allow:
            return True, ""
        answer = self.ask(tool_gate(name, args), {"choice": "no", "message": ""})
        choice = answer.get("choice")
        if choice == "always":
            self.always_allow.add(name)
            return True, ""
        if choice == "once":
            return True, ""
        return False, answer.get("message") or ""

    def _answer_interrupt(self, payload: dict[str, Any]) -> dict[str, str]:
        gate = interrupt_gate(payload)
        answer = self.ask(gate, {"choice": "end", "message": ""})
        return {"choice": answer.get("choice") or "end", "message": answer.get("message") or ""}

    # ------------------------------- the turn ------------------------------ #
    def start(self, request: str) -> None:
        """Run one request on a worker thread. Raises when a run is already on."""
        with self._lock:
            if self.state != IDLE:
                raise RuntimeError("this conversation is already working")
            if not RUN_LOCK.acquire(blocking=False):
                raise RuntimeError("another conversation is working; wait for it to finish")
            self._stop = False
            self.state = RUNNING
            self._turn_active = True
            self.started_with = history_events(self.id)
            self.turn_events = []
        self.publish({"type": "user", "kind": "request", "text": request})
        self._thread = threading.Thread(
            target=self._run, args=(request,), name=f"otto-turn-{self.id}", daemon=True
        )
        self._thread.start()

    def _run(self, request: str) -> None:
        global _active
        _active = self
        started = time.monotonic()
        try:
            self._publish_state()
            resume: Any = None
            while True:
                pending: Optional[dict[str, Any]] = None
                stream = agent_runner.stream_events(
                    self.id, None if resume else request, resume=resume
                )
                for event in stream:
                    if event.get("type") == "interrupt":
                        pending = event.get("payload")
                        continue
                    rendered = ui_event(event)
                    if rendered:
                        self.publish(rendered)
                if pending is None:
                    break
                resume = self._answer_interrupt(pending)
        except Exception as exc:  # the session must survive any agent failure
            logger.exception("turn failed")
            friendly = explain(exc)
            self.publish(
                {
                    "type": "error",
                    "title": friendly.title,
                    "message": friendly.message,
                    "hints": friendly.hints,
                    "detail": friendly.detail,
                }
            )
        finally:
            _active = None
            with self._lock:
                self.state = IDLE
                self._turn_active = False
                self.gate = None
            RUN_LOCK.release()
            self.publish(
                {"type": "turn_end", "seconds": round(time.monotonic() - started, 1)},
                remember=False,
            )
            self._publish_state()


# ---------------------------------------------------------------------------- #
# The one running turn
# ---------------------------------------------------------------------------- #
#: Held for the length of a turn. See the module docstring: the output scope and
#: the sandbox interpreter are process-wide, so turns cannot overlap.
RUN_LOCK = threading.Lock()

_sessions: dict[str, Session] = {}
_sessions_lock = threading.Lock()
_active: Optional[Session] = None


def session_for(conversation_id: str) -> Session:
    with _sessions_lock:
        session = _sessions.get(conversation_id)
        if session is None:
            session = Session(conversation_id)
            _sessions[conversation_id] = session
        return session


def forget(conversation_id: str) -> None:
    with _sessions_lock:
        _sessions.pop(conversation_id, None)


def busy_with() -> Optional[str]:
    """The conversation whose turn is running, if any."""
    session = _active
    return session.id if session is not None else None


def _handler(name: str, args: dict) -> tuple[bool, str]:
    """Process-wide tool gate: ask the session whose turn is running.

    Outside a GUI turn (a notebook, a test) there is no session, and the
    unregistered behaviour applies: the call runs.
    """
    session = _active
    if session is None:
        return True, ""
    return session.approve_tool(name, args)


def install_approval_handler() -> None:
    set_approval_handler(_handler)


def event_stream(session: Session):
    """SSE payloads for one page: a snapshot first, then events as they happen."""
    queue = session.subscribe()
    try:
        yield {"type": "snapshot", **session.snapshot()}
        while True:
            try:
                yield queue.get(timeout=HEARTBEAT)
            except Empty:
                yield {"type": "ping", "t": time.time()}
    finally:
        session.unsubscribe(queue)


def output_scope_link(conversation_id: str) -> dict[str, str]:
    """Where a conversation's own files live, for the file manager."""
    scope = workspace.scope_for(conversation_id)
    root = config.root_for("outputs")
    try:
        rel = scope.resolve().relative_to(root.path.resolve()).as_posix()
    except (ValueError, OSError, AttributeError):
        rel = ""
    return {"root": "outputs", "rel": rel}
