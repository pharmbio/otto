"""The work log: every tool call of a conversation, as a notebook.

The agent's model no longer sees tool traffic once its task segment is over
(see ``core.agents.context``). It is not lost: the checkpoint DB keeps it, and
this module writes it to ``outputs/<conversation_id>/work_log.ipynb`` so an agent
(or a person) can find the code or output behind a result.

The notebook is **generated from the stored messages**, never written by the
tools themselves: tool calls run in parallel threads, and a crash before the
agent stops would leave a gap. ``write_work_log`` rebuilds the whole file from the
message list each time, so it is idempotent (each tool call appears once, keyed
by its ``tool_call_id``) and ``/worklog`` can rebuild it from the database.

Everything is deterministic: no LLM call, no clock. The same messages always
give a byte-identical file. Cell contents come straight from the messages:

=========================  ================================================
cell                       taken from
=========================  ================================================
activation heading         agent name, round, what came before it
human / platform message   message text
narration, final message   AI message text, verbatim
code cell                  ``code`` argument of a ``python_executor`` call;
                           its output is the matching ToolMessage (capped)
``📄 read …`` line         ``file_path`` / ``offset`` of a ``read_file`` call
                           (no content: the file is on disk)
``🖼 viewed …`` line       ``file_path`` / ``crop`` of a ``view_image`` call
                           (the picture is not stored)
=========================  ================================================

Rounds count lab-platform events with ``status: finished`` (``platform_event``;
the old ``[Lab platform: run finished]`` messages too), so ``R2`` matches the
agent's ``plan_round2.md``.

The notebook is a log, not a reproducible analysis: cells ran in the agent's
sandbox, failed cells are included (marked), and a cell may depend on
variables an earlier cell defined. Conversations of the two-agent system keep
their agent names (``research_agent``, ``protocol_agent``) in the headings.

Reading it: ``read_file`` renders any ``.ipynb`` with ``render_notebook`` (raw
notebook JSON is twice the tokens and parses badly), and ``find_cells`` searches
it from inside ``python_executor``::

    from core.tools.work_log import find_cells
    find_cells(contains="plan_round1", round=1)
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from core.agents.context import is_lab_platform, recipient_of, text_of
from core.agents.handoff import split_handoff
from core.agents.message_kinds import ANSWER, NUDGE, REVISION, message_kind
from core.agents.platform_event import FINISHED, event_of
from core.tools.workspace import current_conversation, output_scope

WORK_LOG_NAME = "work_log.ipynb"

# Tool output kept per cell; the rest is in the conversation database.
OUTPUT_CAP = 20_000

# Per-cell cap on what find_cells returns, so one search cannot flood the context.
FIND_CELL_CAP = 4_000

_DECLINED_PREFIX = "⛔"


# ---------------------------------------------------------------------------- #
# Cells
# ---------------------------------------------------------------------------- #
def _lines(text: str) -> list[str]:
    """nbformat stores a multi-line string as a list of lines with their newlines."""
    return text.splitlines(keepends=True)


def _meta(**fields: Any) -> dict:
    return {"cagent": {k: v for k, v in fields.items() if v is not None}}


def _markdown(text: str, **meta: Any) -> dict:
    return {"cell_type": "markdown", "metadata": _meta(**meta), "source": _lines(text)}


def _code(source: str, output: Optional[str], stderr: bool = False, **meta: Any) -> dict:
    outputs = []
    if output is not None:
        outputs.append(
            {
                "name": "stderr" if stderr else "stdout",
                "output_type": "stream",
                "text": _lines(output),
            }
        )
    return {
        "cell_type": "code",
        "execution_count": None,
        "metadata": _meta(**meta),
        "outputs": outputs,
        "source": _lines(source),
    }


def _cap(text: str, cap: int = OUTPUT_CAP) -> str:
    if len(text) <= cap:
        return text
    return (
        text[:cap]
        + f"\n… [truncated: {cap} of {len(text)} characters shown; "
        "the full result is in the conversation database]"
    )


def _fence(text: str, lang: str = "") -> str:
    """A fenced block that survives backticks inside ``text``."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{text.rstrip()}\n{fence}"


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.strip().splitlines())


def _is_error(result: ToolMessage) -> bool:
    if getattr(result, "status", None) == "error":
        return True
    content = text_of(result).lstrip()
    # python_executor returns {"ok": false, "error_type": ..., ...} on a failed run.
    return content.startswith('{"ok": false')


def _tool_cells(call: dict, result: Optional[ToolMessage], **meta: Any) -> list[dict]:
    """Cells for one tool call and its result."""
    name = call.get("name") or "?"
    args = call.get("args") or {}
    call_id = call.get("id")
    output = text_of(result) if result is not None else None
    meta = dict(meta, tool_call_id=call_id, tool=name)

    if output is not None and output.lstrip().startswith(_DECLINED_PREFIX):
        detail = _fence(str(args.get("code")), "python") if name == "python_executor" else (
            _fence(json.dumps(args, ensure_ascii=False, indent=1, sort_keys=True), "json")
        )
        return [_markdown(f"⛔ declined by user: `{name}`\n\n{detail}", kind="declined", **meta)]

    if name == "python_executor" and isinstance(args.get("code"), str):
        if result is None:
            return [_code(args["code"], "[no result recorded]", stderr=True,
                          kind="code", failed=True, **meta)]
        failed = _is_error(result)
        return [_code(args["code"], _cap(output), stderr=failed,
                      kind="code", failed=True if failed else None, **meta)]

    if name == "read_file":
        path = args.get("file_path", "?")
        offset = args.get("offset") or 0
        line = f"📄 read `{path}`" + (f" from line {offset}" if offset else "")
        if output is not None and output.startswith("Error:"):
            line += f" — {output.splitlines()[0]}"
        return [_markdown(line, kind="read", **meta)]

    if name == "view_image":
        line = f"🖼 viewed `{args.get('file_path', '?')}`"
        if args.get("crop"):
            line += f" crop {args['crop']}"
        if output is not None and output.startswith("Error:"):
            line += f" — {output.splitlines()[0]}"
        return [_markdown(line, kind="view", **meta)]

    # Any other tool: its arguments and (capped) result.
    body = f"🔧 `{name}`\n\n" + _fence(
        json.dumps(args, ensure_ascii=False, indent=1, sort_keys=True), "json"
    )
    if output is not None:
        body += "\n\nresult:\n\n" + _fence(_cap(output))
    return [_markdown(body, kind="tool", **meta)]


def _setup_cells(conversation_id: Optional[str]) -> list[dict]:
    title = f"# Work log · {conversation_id or 'scratch'}"
    intro = (
        f"{title}\n\n"
        "Every tool call the agent made in this conversation, in order, generated from the "
        "conversation database (`/worklog` rebuilds it). It is a log, not an analysis: cells "
        "ran in the agent's sandbox, failed cells are included and marked, and a cell "
        "may use variables an earlier cell defined. Files the agent wrote are the source of "
        "truth; this notebook shows how they were made."
    )
    setup = (
        "# Run from the repository root to re-run single cells by hand: the agent's sandbox\n"
        "# injected these helpers (prepare_output_path, output_scope, ...) into every call.\n"
        "from core.tools import workspace\n"
        f"workspace.set_conversation({conversation_id!r})\n"
        "globals().update(workspace.scope_variables())"
    )
    return [_markdown(intro, kind="title"), _code(setup, None, kind="setup")]


_HUMAN_LABELS = {ANSWER: "human (answer)", REVISION: "human (revision)"}


def _exit_label(message: AIMessage) -> str:
    """Where a final message went: its exit line, or the old system's recipient."""
    _, target = split_handoff(text_of(message))
    if target == "done":
        return "human (done)"
    if target == "human":
        return "human (question)"
    if target is None:
        return "(no exit line)"
    return recipient_of(message)


def build_cells(messages: Iterable[BaseMessage]) -> list[dict]:
    """The work-log cells for a message history (no title/setup cells)."""
    messages = list(messages)
    results = {
        m.tool_call_id: m for m in messages if isinstance(m, ToolMessage) and m.tool_call_id
    }
    cells: list[dict] = []
    round_no = 1
    activation = 0
    active: Optional[str] = None   # agent whose activation is open
    source = "human"               # what the next activation was started by

    for message in messages:
        if isinstance(message, HumanMessage):
            active = None
            text = text_of(message)
            if is_lab_platform(message):
                event = event_of(message)
                status = event.status if event else "?"
                if status == FINISHED:
                    round_no += 1
                cells.append(_markdown(f"**lab platform · {status}**\n\n{_quote(text)}",
                                       kind="platform", round=round_no))
                source = f"lab platform ({status})"
                continue
            kind = message_kind(message)
            if kind == NUDGE:
                cells.append(_markdown(f"**reminder**\n\n{_quote(text)}",
                                       kind="nudge", round=round_no))
                source = "reminder"
                continue
            label = _HUMAN_LABELS.get(kind, "human")
            cells.append(_markdown(f"**{label}**\n\n{_quote(text)}",
                                   kind="human", round=round_no))
            source = label
            continue

        if not isinstance(message, AIMessage):
            continue  # ToolMessages are placed with their call

        agent = message.name or "lab_agent"  # the call-limit stop message has no name
        if active != agent:
            activation += 1
            active = agent
            started_by = "continued" if source == f"message from {agent}" else source
            cells.append(_markdown(
                f"## R{round_no} · #{activation} · {agent} · started by: {started_by}",
                kind="heading", agent=agent, round=round_no, activation=activation,
            ))
        meta = {"agent": agent, "round": round_no, "activation": activation}
        text = text_of(message).strip()
        calls = list(message.tool_calls or []) + list(message.invalid_tool_calls or [])

        if calls:
            if text:
                cells.append(_markdown(text, kind="narration", **meta))
            for call in calls:
                cells.extend(_tool_cells(call, results.get(call.get("id")), **meta))
        else:
            if text:
                header = f"**{agent} → {_exit_label(message)}**"
                cells.append(_markdown(f"{header}\n\n{text}", kind="final", **meta))
            # A final message closes the activation.
            active = None
            source = f"message from {agent}"
    return cells


def build_notebook(messages: Iterable[BaseMessage], conversation_id: Optional[str] = None) -> dict:
    """The whole work-log notebook (nbformat v4) as a dict."""
    return {
        "cells": _setup_cells(conversation_id) + build_cells(messages),
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 4,
    }


def dumps(notebook: dict) -> str:
    """Stable serialisation (sorted keys), so a rebuild is byte-identical."""
    return json.dumps(notebook, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


# ---------------------------------------------------------------------------- #
# Writing
# ---------------------------------------------------------------------------- #
def work_log_path(scope: Optional[Path] = None) -> Path:
    return (scope or output_scope()) / WORK_LOG_NAME


def write_work_log(
    messages: Iterable[BaseMessage],
    path: Optional[Path] = None,
    conversation_id: Optional[str] = None,
) -> Path:
    """Write the work log for ``messages`` (default: the current conversation's).

    The file is replaced atomically and left untouched when nothing changed.
    """
    conversation_id = conversation_id if conversation_id is not None else current_conversation()
    path = Path(path) if path is not None else work_log_path()
    text = dumps(build_notebook(messages, conversation_id))
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".work_log.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


# ---------------------------------------------------------------------------- #
# Reading
# ---------------------------------------------------------------------------- #
def _joined(value: Any) -> str:
    return "".join(value) if isinstance(value, list) else str(value or "")


def _output_text(output: dict) -> tuple[str, bool]:
    """``(text, is_error)`` of one nbformat output."""
    kind = output.get("output_type")
    if kind == "stream":
        return _joined(output.get("text")), output.get("name") == "stderr"
    if kind == "error":
        return f"{output.get('ename')}: {output.get('evalue')}", True
    data = output.get("data") or {}
    if "text/plain" in data:
        return _joined(data["text/plain"]), False
    return "[" + ", ".join(sorted(data)) + "]", False


def _cell_label(index: int, cell: dict) -> str:
    info = (cell.get("metadata") or {}).get("cagent") or {}
    parts = [f"cell {index}"]
    for key in ("agent", "tool_call_id"):
        if info.get(key):
            parts.append(str(info[key]))
    if info.get("round"):
        parts.append(f"R{info['round']}")
    return " · ".join(parts)


def _commented(text: str) -> str:
    return "\n".join(f"# {line}" if line else "#" for line in text.rstrip("\n").splitlines())


def render_cell(index: int, cell: dict) -> str:
    """One cell in jupytext percent format, outputs as comments."""
    label = _cell_label(index, cell)
    source = _joined(cell.get("source"))
    if cell.get("cell_type") != "code":
        return f"# %% [markdown] {label}\n{_commented(source)}"
    parts = [f"# %% {label}", source.rstrip("\n")]
    for output in cell.get("outputs") or []:
        text, error = _output_text(output)
        parts.append("# ---- error" if error else "# ---- output")
        parts.append(_commented(text))
    return "\n".join(parts)


def render_notebook(notebook: dict) -> str:
    """A notebook as readable text: what ``read_file`` returns for ``.ipynb``."""
    return "\n\n".join(
        render_cell(i, cell) for i, cell in enumerate(notebook.get("cells") or [])
    ) + "\n"


def load_notebook(path: Optional[Path] = None) -> dict:
    path = Path(path) if path is not None else work_log_path()
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _cell_text(cell: dict) -> str:
    texts = [_joined(cell.get("source"))]
    texts += [_output_text(o)[0] for o in cell.get("outputs") or []]
    return "\n".join(texts)


def find_cells(
    contains: Optional[str] = None,
    regex: Optional[str] = None,
    agent: Optional[str] = None,
    round: Optional[int] = None,
    kind: Optional[str] = None,
    limit: int = 10,
    path: Optional[str] = None,
) -> str:
    """Search the work log; returns the matching cells as text.

    Matches cell source and outputs. All given filters must hold.

    Args:
        contains: Substring, case-insensitive.
        regex: Regular expression (``re.search``, case-insensitive).
        agent: ``"lab_agent"`` (old conversations: ``"research_agent"``,
            ``"protocol_agent"``).
        round: Round number (1 = before the first finished run).
        kind: ``code``, ``read``, ``view``, ``narration``, ``final``, ``human``,
            ``nudge``, ``platform``, ``declined``, ``heading`` or ``tool``.
        limit: Most cells returned; the newest matches are kept.
        path: Another notebook instead of this conversation's work log.
    """
    try:
        notebook = load_notebook(Path(path) if path else None)
    except FileNotFoundError:
        return f"No work log at {path or work_log_path()} yet."
    pattern = re.compile(regex, re.IGNORECASE) if regex else None
    needle = contains.lower() if contains else None

    matches: list[str] = []
    for index, cell in enumerate(notebook.get("cells") or []):
        info = (cell.get("metadata") or {}).get("cagent") or {}
        if agent and info.get("agent") != agent:
            continue
        if round is not None and info.get("round") != round:
            continue
        if kind and info.get("kind") != kind:
            continue
        text = _cell_text(cell)
        if needle and needle not in text.lower():
            continue
        if pattern and not pattern.search(text):
            continue
        rendered = render_cell(index, cell)
        if len(rendered) > FIND_CELL_CAP:
            rendered = rendered[:FIND_CELL_CAP] + (
                f"\n# … [cell truncated; read_file('{WORK_LOG_NAME}') and page to cell {index}]"
            )
        matches.append(rendered)

    if not matches:
        return "No matching cells."
    shown = matches[-limit:] if limit > 0 else matches
    head = f"{len(matches)} matching cells" + (
        f", showing the last {len(shown)}" if len(shown) < len(matches) else ""
    )
    return head + "\n\n" + "\n\n".join(shown)
