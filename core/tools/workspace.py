from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

#: The repository root: the agent's packages (app, core, web, ...) sit directly
#: under it, so this is two levels up from core/tools/.
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUTPUT_ROOT = REPO_ROOT / "outputs"

_lock = threading.Lock()
_conversation_id: Optional[str] = None

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")

# Top-level repo folders that are never output names (see prepare_output_path).
# A name starting with one of these is a repository path the model wrote by
# mistake, not a file of its own.
REPO_TOP_LEVEL = {"app", "backend", "cage2_automation", "core", "skills", "tests", "web"}


def set_conversation(conversation_id: Optional[str]) -> None:
    """Tell the tools which conversation's outputs they are writing."""
    global _conversation_id
    with _lock:
        _conversation_id = conversation_id


def current_conversation() -> Optional[str]:
    with _lock:
        return _conversation_id


def output_root() -> Path:
    """The parent directory holding every conversation's outputs."""
    override = os.environ.get("OTTO_OUTPUT_ROOT")
    return Path(override).expanduser().resolve() if override else DEFAULT_OUTPUT_ROOT


def scope_for(conversation_id: Optional[str]) -> Path:
    """A conversation's output directory; ``scratch`` when there is none."""
    return output_root() / (_SAFE.sub("-", conversation_id) if conversation_id else "scratch")


def output_scope() -> Path:
    """This conversation's output directory (not created until asked for)."""
    return scope_for(current_conversation())


def ensure_output_dir(*parts: str) -> Path:
    """Create (if needed) and return a directory inside the conversation scope."""
    path = output_scope().joinpath(*[_SAFE.sub("-", str(p)) for p in parts])
    path.mkdir(parents=True, exist_ok=True)
    return path


def prepare_output_path(name: str) -> Path:
    """Return a writable path for ``name`` inside the scope, parents created.

    ``name`` may contain sub-directories (``figures/plate1.png``). It is always
    resolved *inside* the scope: absolute paths and ``..`` are rejected, so a
    generated filename cannot escape the conversation's folder.
    """
    candidate = Path(str(name))
    if candidate.is_absolute() or ".." in candidate.parts:
        raise ValueError(
            f"output name must be relative to the conversation scope, got {name!r}"
        )
    if candidate.parts and candidate.parts[0] in REPO_TOP_LEVEL:
        # A repo path given to the output helper would silently land at
        # outputs/<conversation>/cage2_automation/..., where nothing discovers it.
        raise ValueError(
            f"{name!r} is a repository path, not an output name. Everything this "
            f"conversation writes goes in its own folder, named relative to it: a "
            f"process file is 'processes/<name>.py', a brief "
            f"'protocol_designs/<experiment>.md'. Drop the leading "
            f"{candidate.parts[0]!r} and pass the rest."
        )
    parts = [_SAFE.sub("-", part) for part in candidate.parts]
    if not parts:
        raise ValueError("output name is empty")
    path = output_scope().joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def scope_variables() -> dict[str, Any]:
    """The names injected into the sandbox before each ``python_executor`` run."""
    scope = output_scope()
    return {
        "conversation_id": current_conversation(),
        "output_root": str(output_root()),
        "output_root_path": output_root(),
        "output_scope": str(scope),
        "output_scope_path": scope,
        "ensure_output_dir": ensure_output_dir,
        "prepare_output_path": prepare_output_path,
    }


def written_files() -> list[Path]:
    """Files present in this conversation's scope, newest first (for ``/files``)."""
    scope = output_scope()
    if not scope.exists():
        return []
    files = [p for p in scope.rglob("*") if p.is_file()]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)
