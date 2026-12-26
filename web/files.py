"""The file manager: a confined view of the system's own working folders.

Everything a run produces already lives on disk — design briefs, washer
programs, figures, the work log, the process files the robots run. The terminal
app leaves finding them to the user's file explorer; the GUI shows them, and
that means a file API, which means a boundary.

The boundary is ``config.roots()``. A request names a root by key and a path
relative to it; ``resolve`` joins them, resolves symlinks, and then checks the
result is really inside that root. A path that climbs out (``..``), an absolute
path, or a symlink pointing elsewhere is refused before anything is opened.
Writes (upload, rename, delete, edit) additionally need the root to be writable,
which the skills root is not.

Previews are built here and rendered in ``render``; the split is deliberate, so
"which files may I touch" stays in one place and "how does a file look" in
another.
"""

from __future__ import annotations

import json
import mimetypes
import os
import tempfile
from pathlib import Path
from typing import Any, Optional

from web import config, render

#: Read at most this much of a text file into a preview. Bigger files are shown
#: from the top with a note; the whole file is still downloadable.
TEXT_LIMIT = 2_000_000

#: Names the file manager never lists: editor and OS droppings, Python caches.
HIDDEN_PREFIXES = (".",)
HIDDEN_NAMES = {"__pycache__"}

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
#: Shown as pictures too, but converted first — a browser cannot open a 16-bit
#: scientific TIFF.
CONVERTED_IMAGE_SUFFIXES = {".tif", ".tiff"}

MARKDOWN_SUFFIXES = {".md", ".markdown"}
TABLE_SUFFIXES = {".csv", ".tsv"}

#: Text we highlight. Anything else that is not binary still gets a plain view.
CODE_SUFFIXES = {
    ".py", ".prog", ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".sh",
    ".sql", ".txt", ".log", ".html", ".css", ".js", ".xml", ".env",
}


class FileAccessError(Exception):
    """A path outside the allowed roots, or an operation a root does not allow."""


# ---------------------------------------------------------------------------- #
# Paths
# ---------------------------------------------------------------------------- #
def resolve(root_key: str, rel: str = "") -> tuple[config.Root, Path]:
    """``(root, absolute path)`` for a request, or raise ``FileAccessError``.

    The check is done after ``resolve()``, so it also catches a symlink that
    points out of the root.
    """
    root = config.root_for(root_key)
    if root is None:
        raise FileAccessError(f"unknown file area: {root_key!r}")
    candidate = Path(rel or "")
    if candidate.is_absolute() or ".." in candidate.parts:
        raise FileAccessError(f"path must stay inside {root.label}: {rel!r}")
    base = root.path.resolve()
    target = (base / candidate).resolve()
    if target != base and base not in target.parents:
        raise FileAccessError(f"path must stay inside {root.label}: {rel!r}")
    return root, target


def _hidden(name: str) -> bool:
    return name.startswith(HIDDEN_PREFIXES) or name in HIDDEN_NAMES


def _rel(root: config.Root, path: Path) -> str:
    try:
        return path.resolve().relative_to(root.path.resolve()).as_posix()
    except ValueError:
        return path.name


def display_path(path: Path) -> str:
    """The path as the agent and the terminal would write it: repo-relative."""
    try:
        return path.resolve().relative_to(config.REPO_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def badge(path: Path) -> str:
    """The short type label the list shows instead of an icon."""
    suffix = path.suffix.lower().lstrip(".")
    if not suffix:
        return "—"
    return {"ipynb": "NB", "markdown": "MD", "jpeg": "JPG", "yml": "YAML"}.get(
        suffix, suffix.upper()[:5]
    )


def _preview_kind(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix == ".ipynb":
        return "notebook"
    if suffix in TABLE_SUFFIXES:
        return "table"
    if suffix == ".jsonl":
        return "records"
    if suffix in IMAGE_SUFFIXES or suffix in CONVERTED_IMAGE_SUFFIXES:
        return "image"
    if suffix in CODE_SUFFIXES:
        return "code"
    return "unknown"


def entry(root: config.Root, path: Path) -> dict[str, Any]:
    """One row of the file list."""
    try:
        stat = path.stat()
    except OSError:
        stat = None
    is_dir = path.is_dir()
    return {
        "name": path.name,
        "rel": _rel(root, path),
        "root": root.key,
        "kind": "dir" if is_dir else "file",
        "size": None if is_dir or stat is None else stat.st_size,
        "modified": None if stat is None else stat.st_mtime,
        "badge": None if is_dir else badge(path),
        "preview": None if is_dir else _preview_kind(path),
        "path": display_path(path),
    }


def list_dir(root_key: str, rel: str = "") -> dict[str, Any]:
    """A folder's contents: directories first, then files, newest first."""
    root, target = resolve(root_key, rel)
    if not target.exists():
        raise FileAccessError(f"no such folder: {rel or root.label}")
    if not target.is_dir():
        raise FileAccessError(f"not a folder: {rel}")

    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for child in target.iterdir():
        if _hidden(child.name):
            continue
        (dirs if child.is_dir() else files).append(entry(root, child))
    dirs.sort(key=lambda e: e["name"].lower())
    files.sort(key=lambda e: (e["modified"] or 0), reverse=True)

    parts = Path(rel).parts if rel else ()
    crumbs = [{"label": root.label, "rel": ""}]
    for index, part in enumerate(parts):
        crumbs.append({"label": part, "rel": "/".join(parts[: index + 1])})
    return {
        "root": root.key,
        "label": root.label,
        "note": root.note,
        "writable": root.writable,
        "rel": rel,
        "path": display_path(target),
        "breadcrumbs": crumbs,
        "dirs": dirs,
        "files": files,
    }


def tree_roots() -> list[dict[str, Any]]:
    return [
        {
            "key": root.key,
            "label": root.label,
            "note": root.note,
            "writable": root.writable,
            "exists": root.path.is_dir(),
            "path": display_path(root.path),
        }
        for root in config.roots()
    ]


# ---------------------------------------------------------------------------- #
# Reading
# ---------------------------------------------------------------------------- #
def _is_binary(path: Path) -> bool:
    """git's heuristic: a NUL byte near the start means binary."""
    try:
        with open(path, "rb") as handle:
            return b"\x00" in handle.read(8192)
    except OSError:
        return True


def _read_text(path: Path) -> tuple[str, bool]:
    """``(text, truncated)`` — never more than ``TEXT_LIMIT`` bytes."""
    data = path.read_bytes()
    truncated = len(data) > TEXT_LIMIT
    if truncated:
        data = data[:TEXT_LIMIT]
    return data.decode("utf-8", errors="replace"), truncated


def _prog_report(text: str) -> Optional[dict[str, Any]]:
    """The linter's verdict on a washer program, shown next to the program itself.

    It is the same check the approval step runs, and it is fast and offline, so
    the preview can always carry it. A missing skill folder simply means no
    report.
    """
    try:
        from skills.bluewasher_programming.scripts.prog_lint import lint_prog

        report = lint_prog(text)
    except Exception:
        return None
    return {
        "status": report.get("status"),
        "errors": report.get("errors") or [],
        "warnings": report.get("warnings") or [],
        "placeholders": report.get("placeholders") or [],
        "estimated_seconds": report.get("estimated_seconds"),
        "command_count": report.get("command_count"),
    }


def preview(root_key: str, rel: str) -> dict[str, Any]:
    """Everything the preview pane needs for one file.

    ``kind`` tells the page which view to use; an unsupported type comes back as
    ``kind="unsupported"`` with a sentence saying so, never as a blank pane.
    """
    root, path = resolve(root_key, rel)
    if not path.exists():
        raise FileAccessError(f"no such file: {rel}")
    if path.is_dir():
        raise FileAccessError(f"{rel} is a folder")

    stat = path.stat()
    head: dict[str, Any] = {
        "root": root.key,
        "rel": _rel(root, path),
        "name": path.name,
        "path": display_path(path),
        "size": stat.st_size,
        "modified": stat.st_mtime,
        "badge": badge(path),
        "writable": root.writable,
        "suffix": path.suffix.lower(),
    }
    kind = _preview_kind(path)

    if kind == "image":
        return {**head, "kind": "image", "converted": path.suffix.lower() in CONVERTED_IMAGE_SUFFIXES}

    if _is_binary(path) or kind == "unknown":
        mime = mimetypes.guess_type(path.name)[0] or "unknown type"
        return {
            **head,
            "kind": "unsupported",
            "message": f"No preview for {path.suffix or 'this file type'} ({mime}). "
                       "Download it to open it in another program.",
        }

    text, truncated = _read_text(path)
    head["truncated"] = truncated

    if kind == "markdown":
        return {**head, "kind": "markdown", "html": render.markdown_html(text), "source": text}

    if kind == "notebook":
        try:
            notebook = json.loads(text)
            return {**head, "kind": "notebook", "cells": render.notebook_cells(notebook)}
        except (json.JSONDecodeError, AttributeError, TypeError):
            return {**head, "kind": "code", "html": render.code_html(text, language="json")}

    if kind == "table":
        delimiter = "\t" if path.suffix.lower() == ".tsv" else None
        return {**head, "kind": "table", "table": render.csv_table(text, delimiter), "source": text}

    if kind == "records":
        return {**head, "kind": "records", "records": render.jsonl_rows(text)}

    out = {**head, "kind": "code", "html": render.code_html(text, filename=path.name)}
    if path.suffix.lower() == ".prog":
        out["lint"] = _prog_report(text)
    return out


def source(root_key: str, rel: str) -> dict[str, Any]:
    """The raw text of a file, for the editor, with what it takes to save it.

    Separate from ``preview`` on purpose. A preview is built for reading and
    carries rendered HTML; an editor wants the bytes as they are, and it wants
    them *now* rather than whenever the pane was last painted, because the
    agent writes into these same folders while someone is looking at them.
    ``modified`` is read here and handed back to ``write_text`` as the answer
    to "is this still the file I opened?".
    """
    root, path = resolve(root_key, rel)
    if not path.exists():
        raise FileAccessError(f"no such file: {rel}")
    if path.is_dir():
        raise FileAccessError(f"{rel} is a folder")
    if _is_binary(path):
        raise FileAccessError(f"{path.name} is not a text file, so it cannot be edited here.")

    text, truncated = _read_text(path)
    return {
        "root": root.key,
        "rel": _rel(root, path),
        "name": path.name,
        "text": text,
        "truncated": truncated,
        "modified": path.stat().st_mtime,
        "writable": root.writable,
    }


def write_text(root_key: str, rel: str, text: str, modified: Optional[float] = None) -> dict[str, Any]:
    """Save edited text over an existing file, or refuse and say why.

    Four things are checked before anything is written, because every one of
    them has a way of destroying work that cannot be got back:

    * the root is writable, so the skills library stays read-only;
    * the file exists already — editing changes a file, it does not create one,
      and a typo in a path should not quietly leave a new file behind;
    * it is not binary, so an image cannot be replaced by the text of its own
      mangled decoding;
    * it was not truncated on the way out. A file over ``TEXT_LIMIT`` is shown
      from the top only, and saving that back would silently drop everything
      past the cut.

    ``modified`` is the mtime the editor was opened with. If the file on disk
    has moved on since — the agent finished a turn and rewrote it — the save is
    refused rather than resolved, because only the person looking at both
    versions can say which one is right.

    The write itself goes to a temporary file in the same folder and is moved
    into place, so a crash or a full disk leaves the original untouched instead
    of half a file.
    """
    root, path = resolve(root_key, rel)
    _require_writable(root)
    if not path.exists():
        raise FileAccessError(f"no such file: {rel}")
    if path.is_dir():
        raise FileAccessError(f"{rel} is a folder")
    if _is_binary(path):
        raise FileAccessError(f"{path.name} is not a text file.")
    if path.stat().st_size > TEXT_LIMIT:
        raise FileAccessError(
            f"{path.name} is too big to edit here ({path.stat().st_size // 1_000_000} MB); "
            "the editor only ever held the first part of it.")
    if modified is not None and abs(path.stat().st_mtime - modified) > 1e-6:
        raise FileAccessError(
            f"{path.name} changed on disk since you opened it — the agent may have "
            "rewritten it. Close the editor and open it again to see the new version; "
            "your text has not been saved over it.")

    # textareas hand back CRLF; the lab's files are LF and the validator reads them
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    handle, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as writer:
            writer.write(body)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return {**entry(root, path), "modified": path.stat().st_mtime}


def image_bytes(root_key: str, rel: str) -> tuple[bytes, str]:
    """A picture a browser can show, converting the ones it cannot.

    Scientific TIFFs (16-bit, multi-channel) are read and contrast-stretched by
    the very code the agent's ``view_image`` tool uses, so the human and the
    agent are looking at the same rendering of the same file.
    """
    _, path = resolve(root_key, rel)
    suffix = path.suffix.lower()
    if suffix not in CONVERTED_IMAGE_SUFFIXES:
        return path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream"

    import io

    from PIL import Image

    from core.tools.view_image import _as_displayable, _read_array, _to_uint8

    array = _as_displayable(_to_uint8(_read_array(path), stretch=False))
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return buffer.getvalue(), "image/png"


# ---------------------------------------------------------------------------- #
# Writing
# ---------------------------------------------------------------------------- #
def _require_writable(root: config.Root) -> None:
    if not root.writable:
        raise FileAccessError(f"{root.label} is read-only")


def delete(root_key: str, rel: str) -> dict[str, Any]:
    """Delete a file, or a folder and everything in it. A root itself is kept."""
    root, path = resolve(root_key, rel)
    _require_writable(root)
    if not rel or path.resolve() == root.path.resolve():
        raise FileAccessError("the folder itself cannot be deleted")
    if not path.exists():
        raise FileAccessError(f"no such file: {rel}")
    if path.is_dir():
        import shutil

        shutil.rmtree(path)
        return {"deleted": rel, "kind": "dir"}
    path.unlink()
    return {"deleted": rel, "kind": "file"}


def count_contents(root_key: str, rel: str) -> int:
    """How many files a folder holds — what a delete confirmation has to say."""
    _, path = resolve(root_key, rel)
    if not path.is_dir():
        return 1
    return sum(1 for child in path.rglob("*") if child.is_file())


def rename(root_key: str, rel: str, new_name: str) -> dict[str, Any]:
    """Rename within the same folder; ``new_name`` is a name, not a path."""
    root, path = resolve(root_key, rel)
    _require_writable(root)
    new_name = (new_name or "").strip()
    if not new_name or "/" in new_name or "\\" in new_name or new_name in (".", ".."):
        raise FileAccessError(f"not a usable name: {new_name!r}")
    target = path.parent / new_name
    _, checked = resolve(root_key, _rel(root, target))
    if checked.exists():
        raise FileAccessError(f"{new_name} already exists here")
    path.rename(checked)
    return {"rel": _rel(root, checked), "name": new_name}


def save_upload(root_key: str, rel_dir: str, filename: str, data: bytes) -> dict[str, Any]:
    """Store an uploaded file in a folder, without overwriting what is there.

    Uploads are how a scientist hands the agent a plate image or a result file:
    dropped into a run's folder, it is reachable by ``read_file`` and
    ``view_image`` under the same name the agent would use.
    """
    root, folder = resolve(root_key, rel_dir)
    _require_writable(root)
    # A run's folder does not exist until the agent writes its first file, and
    # handing the agent a picture is a fair reason to be the one who creates it.
    folder.mkdir(parents=True, exist_ok=True)
    if not folder.is_dir():
        raise FileAccessError(f"not a folder: {rel_dir}")
    safe = Path(filename or "upload").name
    if not safe or safe.startswith("."):
        raise FileAccessError(f"not a usable file name: {filename!r}")
    target = folder / safe
    stem, suffix = target.stem, target.suffix
    index = 2
    while target.exists():
        target = folder / f"{stem}-{index}{suffix}"
        index += 1
    target.write_bytes(data)
    return entry(root, target)
