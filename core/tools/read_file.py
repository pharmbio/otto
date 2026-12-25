"""read_file — the agent's only way to open a file.

Skill files link to each other the usual Markdown way, relative to the file doing the
linking: ``[mover.md](references/mover.md)`` in a SKILL.md, or a bare ``mover.md`` from
one reference to its sibling. A plain read resolves every relative path against the
working directory (the repo root), so such a link fails on the first try and the model
has to guess the full path. Two mechanisms fix that for every skill, present and future,
without touching the skill files:

1. **Base-directory hint.** A file read from under ``skills/<name>/`` comes back
   with a first line saying where its relative links point.
2. **Resolution fallback.** A relative path that does not exist from the working
   directory is tried against every skill folder and its ``references/`` folder. Exactly
   one real file (symlinked copies count once) → it is read, and the header names the
   path it resolved to. Several → an error listing them; the tool never guesses.

Before the skill lookup, a missing relative path is also tried inside the conversation's
output folder, since agents name the files they write (briefs, programs, figures) by
their output-scope path, the one they gave ``prepare_output_path``.

A ``.ipynb`` file (the conversation's ``work_log.ipynb``, analysis notebooks) is
returned as percent-format text, one ``# %%`` block per cell; paging works on
that text.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

from langchain.tools import tool

from core.tools.work_log import render_notebook
from core.tools.workspace import output_scope

LIMIT = 2000  # lines per read — fixed, not caller-controlled

SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"


# ---------------------------------------------------------------------------- #
# Skill-relative paths
# ---------------------------------------------------------------------------- #
def _display(path: Path) -> str:
    """Path relative to the working directory when it is inside it, else absolute."""
    try:
        return str(path.relative_to(Path.cwd()))
    except ValueError:
        return str(path)


def _skill_of(path: Path) -> Path | None:
    """The skill folder containing ``path`` (as written, symlinks not followed)."""
    try:
        relative = path.relative_to(SKILLS_DIR)
    except ValueError:
        return None
    return SKILLS_DIR / relative.parts[0] if len(relative.parts) > 1 else None


def _skill_hint(path: Path) -> str | None:
    skill = _skill_of(path)
    if skill is None:
        return None
    root = _display(skill) + "/"
    if path.parent == skill:
        return (f"[skill `{skill.name}` — relative paths in this file resolve against {root} "
                f"(e.g. references/x.md → {root}references/x.md)]")
    folder = _display(path.parent) + "/"
    return (f"[skill `{skill.name}` — a bare file name in this file resolves against {folder}; "
            f"SKILL.md, references/… and scripts/… against {root}]")


def _skill_candidates(file_path: str) -> list[Path]:
    """Existing files that a skill-relative ``file_path`` could mean, one per real file."""
    relative = Path(file_path)
    if relative.is_absolute() or ".." in relative.parts or not SKILLS_DIR.is_dir():
        return []
    found: dict[Path, Path] = {}
    for skill in sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir()):
        for base in (skill, skill / "references"):
            candidate = Path(os.path.normpath(base / relative))
            if candidate.is_file():
                real = candidate.resolve()
                # Prefer the owning copy over a symlink to it.
                if real not in found or candidate == real:
                    found[real] = candidate
    return list(found.values())


# ---------------------------------------------------------------------------- #
# Notebooks
# ---------------------------------------------------------------------------- #
def _render_notebook(path: Path) -> str | None:
    """A notebook as percent-format text, or None when it is not valid notebook JSON.

    Raw .ipynb JSON (each line a quoted string, outputs nested) costs about twice
    the tokens of the code in it and reads badly; the work log is read this way.
    """
    try:
        notebook = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(notebook, dict) or not isinstance(notebook.get("cells"), list):
        return None
    return render_notebook(notebook)


def _open_lines(path: Path, rendered: str | None):
    if rendered is not None:
        return io.StringIO(rendered)
    return open(path, "r", encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------- #
# Tool
# ---------------------------------------------------------------------------- #
@tool
def read_file(file_path: str, offset: int = 0) -> str:
    """Read a file by absolute or repository-relative path.

    Works on any file type. Large text files are returned in fixed-size
    windows; use `offset` to page through them. Relative links inside a skill
    file (`references/x.md`, a sibling `x.md`) may be passed as written: a path
    not found from the repository root is looked up in the skill folders.
    A .ipynb notebook is returned as text, one `# %%` block per cell.

    Args:
        file_path: Absolute or repo-relative path.
        offset: Line number to start reading from (0-based). Default 0.
    """
    notes: list[str] = []
    path = Path(file_path).expanduser()
    if not path.is_absolute():
        # abspath, not resolve(): keep symlinked skill copies under their own skill
        # so the base-directory hint names the folder the model is working in.
        path = Path(os.path.abspath(Path.cwd() / path))

    relative_input = not Path(file_path).expanduser().is_absolute()
    if not path.exists() and relative_input:
        # Files the agent wrote are addressed by their output-scope name
        # (what prepare_output_path(...) was given), e.g. protocol_designs/x.md.
        scoped = Path(os.path.normpath(output_scope() / file_path))
        if scoped.exists() and scoped.is_relative_to(output_scope()):
            path = scoped
            notes.append(f"[resolved '{file_path}' → {_display(path)} (this conversation's output folder)]")

    if not path.exists() and relative_input:
        candidates = _skill_candidates(file_path)
        if len(candidates) == 1:
            path = candidates[0]
            notes.append(f"[resolved '{file_path}' → {_display(path)}]")
        elif len(candidates) > 1:
            listed = "\n".join(f"  - {_display(c)}" for c in candidates)
            return (f"Error: no such file or directory: {file_path}\n"
                    f"It matches a file in several skills; pass the full path:\n{listed}")

    if not path.exists():
        return f"Error: no such file or directory: {file_path}"
    if path.is_dir():
        return f"Error: '{file_path}' is a directory, not a file"
    if not os.access(path, os.R_OK):
        return f"Error: permission denied: {file_path}"

    # Binary probe: NUL byte near the start => binary (git's heuristic).
    with open(path, "rb") as f:
        if b"\x00" in f.read(8192):
            return f"[binary file: {path.name}, {path.stat().st_size} bytes — not shown]"

    hint = _skill_hint(path)
    if hint:
        notes.append(hint)

    rendered = _render_notebook(path) if path.suffix.lower() == ".ipynb" else None
    if rendered is not None:
        notes.append("[notebook shown as text: one '# %%' block per cell, outputs as comments]")

    # Stream lines so we never load a huge file into memory.
    selected = []
    total = 0
    with _open_lines(path, rendered) as f:
        for i, line in enumerate(f):
            total = i + 1
            if i < offset:
                continue
            if len(selected) < LIMIT:
                selected.append(line)
            # keep counting `total` to the end so we can report it

    body = "".join(selected)
    end = offset + len(selected)
    if offset > 0 or end < total:
        notes.append(
            f"[showing lines {offset}-{end} of {total}; "
            f"call again with offset={end} for more]"
        )
    header = "\n".join(notes)
    return f"{header}\n{body}" if header else body
