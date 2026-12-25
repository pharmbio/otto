"""Which runnable artifacts the agent wrote or changed: the trigger for the approval step.

With one agent there is no "protocol agent finished" to send the human to
approval: the same ``HANDOFF: done`` ends a question, a plan and a build. What
tells them apart is on disk. An artifact the robots will run was written or
changed:

- a process file, ``processes/*.py`` inside the conversation's output folder
  (``PROCESS_SUBDIR``);
- a BlueWasher program, ``*.prog`` anywhere in that same folder.

Both live in the conversation's own output folder: a process file is this task's
product, not a change to the repository, so two tasks can each hold a process of
the same name without overwriting one another. ``cage2_automation/processes`` keeps only the
hand-written base class and the examples the skills cite, and is never scanned.

``snapshot()`` records their modification times; ``changed_artifacts(baseline)``
lists the files that are new or newer since. The baseline is the state key
``artifact_snapshot``: ``SnapshotMiddleware`` (``middleware.py``) sets it when the
agent starts and none is stored, and ``human_approval_node`` resets it once the
human approved or dismissed the files. "Changed" therefore means "changed since
the human last saw the files" (or since the conversation started), however many
questions and reminders came in between. A revision keeps the old baseline, so
the revised file is shown again even if the agent left it as it was.

A deleted file is not an artifact to approve, so deletions are ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from core.tools import workspace

REPO_ROOT = workspace.REPO_ROOT

#: Process files are the ``processes/`` folder of a conversation's output scope.
#: Only that one folder: any other ``.py`` the agent writes (an analysis script,
#: a helper) is work, not something the robots run.
PROCESS_SUBDIR = "processes"
PROCESS_GLOB = "*.py"
PROGRAM_GLOB = "*.prog"

PROCESS = "process"
PROGRAM = "program"


@dataclass(frozen=True)
class Artifact:
    kind: str   # PROCESS or PROGRAM
    key: str    # the snapshot key: both kinds by their path inside the scope
    path: Path  # absolute


def _display(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def process_dir(scope: Optional[Path] = None) -> Path:
    """Where this conversation's process files go."""
    scope = scope if scope is not None else workspace.output_scope()
    return scope / PROCESS_SUBDIR


def _scan(scope: Optional[Path] = None) -> list[Artifact]:
    scope = scope if scope is not None else workspace.output_scope()
    found: list[Artifact] = []
    processes = process_dir(scope)
    if processes.is_dir():
        for path in sorted(processes.glob(PROCESS_GLOB)):
            if path.is_file() and path.name != "__init__.py":
                found.append(Artifact(PROCESS, f"process:{path.name}", path))
    if scope.is_dir():
        for path in sorted(scope.rglob(PROGRAM_GLOB)):
            if path.is_file():
                found.append(Artifact(PROGRAM, f"program:{path.relative_to(scope).as_posix()}", path))
    return found


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def snapshot(scope: Optional[Path] = None) -> dict[str, int]:
    """``key -> mtime (ns)`` for every artifact now on disk."""
    return {a.key: _mtime(a.path) for a in _scan(scope)}


def changed_artifacts(baseline: Optional[dict], scope: Optional[Path] = None) -> list[Artifact]:
    """Artifacts new or modified since ``baseline``; newest first.

    With no baseline (a conversation that never started the agent) nothing
    counts as changed: there is nothing to compare with.
    """
    if not isinstance(baseline, dict):
        return []
    changed = [
        a for a in _scan(scope)
        if a.key not in baseline or _mtime(a.path) > int(baseline.get(a.key) or 0)
    ]
    return sorted(changed, key=lambda a: _mtime(a.path), reverse=True)


def display_path(artifact: Artifact) -> str:
    """A path for messages: repo-relative when inside the repo."""
    return _display(artifact.path)
