"""
Human nodes.

- ``question_node``: the agent asked the human something (``HANDOFF: human``), or
  it kept stopping without an exit line (``NUDGE_LIMIT`` reminders in a row), or
  it ran out of model calls. The reply goes back to the agent, tagged ``answer``.
- ``nudge_node``: the agent stopped without an exit line; send the reminder
  (``NUDGE_TEXT``, tagged ``nudge``) and let it continue.
- ``human_approval_node``: the agent finished (``HANDOFF: done``) after writing or
  changing a process file or BlueWasher program (``artifacts``). The validator is
  re-run on each process file, and the human approves (→ lab_platform), asks for a
  revision (→ agent, tagged ``revision``), or ends.

``ask_human`` is shared with ``lab_platform``: it pauses the graph with ``interrupt``
and the CLI asks the human.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from langgraph.types import interrupt

from core.agents.artifacts import (
    PROCESS,
    PROGRAM,
    REPO_ROOT,
    Artifact,
    changed_artifacts,
    display_path,
    snapshot,
)
from core.agents.handoff import NUDGE_LIMIT, consecutive_nudges, handoff_marker
from core.agents.message_kinds import (
    ANSWER,
    CALL_LIMIT,
    MODEL_ERROR,
    NUDGE,
    REVISION,
    message_kind,
    tagged,
)
from core.prompts.prompts import HUMAN_HANDOFF, NUDGE_TEXT

logger = logging.getLogger(__name__)

PLATFORM_CONFIG = REPO_ROOT / "cage2_automation" / "platform_config.yaml"


def ask_human(payload: dict) -> tuple[str, str]:
    """Pause the graph on ``payload`` and return the human's ``(choice, message)``.

    The UI renders ``payload["options"]`` and resumes the graph with
    ``Command(resume={"choice": <option key>, "message": <text>})``. A bare
    string is taken as the choice, which is handy from a notebook.
    """
    answer = interrupt(payload)
    if isinstance(answer, str):
        return answer, ""
    answer = answer or {}
    return str(answer.get("choice") or ""), str(answer.get("message") or "").strip()


# ---------------------------------------------------------------------------- #
# Questions
# ---------------------------------------------------------------------------- #
# What the node adds when the human picks "Answer" but types nothing. The agent
# asks with a default for each question, so silence means "use your defaults".
NO_ANSWER = "(No answer given. Go ahead with the defaults you proposed.)"

ASKED = "The agent asked you a question (above). Your answer:"
NO_EXIT = (
    "The agent stopped {count} times in a row without saying whether it is finished or "
    "needs you (its last message is above). Tell it how to go on:"
)
OUT_OF_CALLS = (
    "The agent used up its model calls for this activation without finishing (above). "
    "Tell it how to go on:"
)


MODEL_FAILED = (
    "The agent's model service did not answer (above), so the turn ended early. "
    "Its work so far is saved. Tell it how to go on:"
)


def _question_intro(messages: list) -> str:
    last = messages[-1] if messages else None
    if handoff_marker(last) == HUMAN_HANDOFF:
        return ASKED
    if message_kind(last) == CALL_LIMIT:
        return OUT_OF_CALLS
    if message_kind(last) == MODEL_ERROR:
        return MODEL_FAILED
    return NO_EXIT.format(count=consecutive_nudges(messages) + 1)


def question_node(state: dict) -> dict[str, Any]:
    """Pause for the human's reply; ``answer`` goes back to the agent, else END.

    The agent's question (or the message it stopped on) is its last message,
    already on screen.
    """
    messages = state.get("messages") or []
    choice, message = ask_human(
        {
            "type": "question",
            "asker": "lab_agent",
            "question": _question_intro(messages),
            "options": [
                {"key": "answer", "label": "Answer", "message": True},
                {"key": "end", "label": "End the turn without answering"},
            ],
        }
    )
    if choice != "answer":
        return {"human_decision": "end"}
    return {"human_decision": "answer", "messages": [tagged(message or NO_ANSWER, ANSWER)]}


# ---------------------------------------------------------------------------- #
# Reminder
# ---------------------------------------------------------------------------- #
def nudge_node(state: dict) -> dict[str, Any]:
    """Send the reminder to add an exit line (``agent_system`` decides when)."""
    count = consecutive_nudges(state.get("messages") or []) + 1
    return {"messages": [tagged(NUDGE_TEXT, NUDGE, count=count, limit=NUDGE_LIMIT)]}


# ---------------------------------------------------------------------------- #
# Approval
# ---------------------------------------------------------------------------- #
def validation_summary(process_path: str) -> str:
    """One line per validator layer (``process_validate``), or why it could not run.

    The lab stack is imported here, not at module import: the graph must load
    without it (``/list``, ``/history``, tests).
    """
    try:
        from skills.protocol_generating.scripts.validation import process_validate
    except Exception as exc:  # pragma: no cover - depends on the installed lab stack
        return f"validator unavailable: {type(exc).__name__}: {exc}"
    try:
        _, results = process_validate(process_path, str(PLATFORM_CONFIG), verbose=False)
    except Exception as exc:
        return f"validator crashed: {type(exc).__name__}: {exc}"
    lines = [
        f"[{'PASS' if r.ok else 'FAIL'}] {r.layer}: {(r.message.splitlines() or [''])[0]}"
        for r in results
    ]
    if results and all(r.ok for r in results) and len(results) == 3:
        lines.append("ALL LAYERS PASSED")
    return "\n".join(lines)


def program_summary(program_path: str) -> str:
    """The linter's verdict on a BlueWasher program, or why it could not run.

    Imported here, not at module import, for the same reason as the validator.
    """
    try:
        from skills.bluewasher_programming.scripts.prog_lint import lint_prog
    except Exception as exc:  # pragma: no cover - depends on the skill being present
        return f"linter unavailable: {type(exc).__name__}: {exc}"
    try:
        report = lint_prog(program_path)
    except Exception as exc:
        return f"linter crashed: {type(exc).__name__}: {exc}"
    line = f"[{report.get('status')}] linter"
    seconds = report.get("estimated_seconds")
    if seconds:
        line += f", ~{round(float(seconds))} s per plate"
    first = (report.get("errors") or report.get("placeholders") or [None])[0]
    if first:
        detail = first.get("message") or first.get("placeholder") or ""
        if detail:
            line += f": {detail}"
    return line


# LangGraph runs a node again from the top when it resumes from ``interrupt``,
# so the approval node validates twice per pause. The validator takes seconds
# (CP-Solver), so results are kept per file version.
_validation_cache: dict[tuple, str] = {}


def _mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def _validated(path: Path) -> str:
    key = (str(path), _mtime_ns(path), _mtime_ns(PLATFORM_CONFIG), validation_summary)
    if key not in _validation_cache:
        if len(_validation_cache) > 64:
            _validation_cache.clear()
        _validation_cache[key] = validation_summary(str(path))
    return _validation_cache[key]


#: The check each kind of artifact gets before a human approves it. A kind
#: that has no checker is shown as a bare path, which is what the human then
#: has to go on.
_CHECKS = {PROCESS: lambda path: _validated(path),
           PROGRAM: lambda path: program_summary(str(path))}


def _file_entry(artifact: Artifact) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": artifact.kind, "path": display_path(artifact)}
    check = _CHECKS.get(artifact.kind)
    if check:
        entry["validation"] = check(artifact.path)
    return entry


def _platform_note(frozen: list[dict[str, Any]]) -> str:
    """What the lab platform would do with these files, in its own words.

    The adapter answers; the node stays service-agnostic. ``describe`` is
    optional, so an adapter that has nothing to say needs only the six names.
    """
    try:
        from core.platform.active import adapter

        describe = getattr(adapter, "describe", None)
        if not describe:
            return ""
        return describe(adapter.jobs_from(frozen)) or ""
    except Exception:  # the screen must open even when the platform is down
        logger.warning("could not describe the platform work", exc_info=True)
        return ""


def _frozen(artifact: Artifact) -> dict[str, Any]:
    """The artifact as the platform will submit it: its bytes, read here.

    What the human approved is this text, so a change to the file between now
    and the submission cannot change what runs.
    """
    try:
        text = artifact.path.read_text(encoding="utf-8")
    except OSError:
        text = ""
    return {"kind": artifact.kind, "path": display_path(artifact), "text": text}


def _newest_process(files: list[Artifact]) -> Optional[str]:
    return next((display_path(a) for a in files if a.kind == PROCESS), None)


def human_approval_node(state: dict) -> dict[str, Any]:
    """approve → lab_platform, revise (+ message) → agent, end → END.

    ``approve`` records the process file the run uses (``approved_process``: the
    newest changed one, else the one approved before), freezes every approved
    file's text for the platform (``approved_artifacts``), and marks a run as
    active.
    ``approve`` and ``end`` reset the artifact baseline (the human has seen the
    files); ``revise`` keeps it, so the revised files come back here.
    """
    files = changed_artifacts(state.get("artifact_snapshot"))
    frozen = [_frozen(a) for a in files]
    choice, message = ask_human(
        {
            "type": "human_approval",
            "question": "Approve these files for the lab platform?",
            "files": [_file_entry(a) for a in files],
            "platform": _platform_note(frozen),
            "options": [
                {"key": "approve", "label": "Approve"},
                {
                    "key": "revise",
                    "label": "Revise, and tell the agent what to change",
                    "message": True,
                },
                {"key": "end", "label": "End"},
            ],
        }
    )
    update: dict[str, Any] = {"human_decision": choice}
    if choice == "revise":
        update["messages"] = [tagged(message or "Please revise the files.", REVISION)]
        return update
    update["artifact_snapshot"] = snapshot()
    if choice == "approve":
        update["approved_process"] = _newest_process(files) or state.get("approved_process")
        update["approved_artifacts"] = frozen
        update["run_active"] = True
    return update
