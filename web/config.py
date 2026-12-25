"""Where the GUI listens, and which folders it is allowed to open.

The port lives here and nowhere else (requirement: one configurable setting),
with ``OTTO_WEB_PORT`` as the override, so moving the GUI off 8080 is one
environment variable or one line.

The file manager is confined to the folders below. They are the system's own
working folders: the conversation outputs (where the agent writes everything it
produces, process files included), the lab's own process library, and the skill
pages it reads. Everything the file API does
resolves a path and then checks it is inside one of these roots, so a crafted
path cannot reach the rest of the machine.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from core.tools import workspace

# ---------------------------------------------------------------------------- #
# Server
# ---------------------------------------------------------------------------- #
#: The port the GUI is served on. Change it here, or set OTTO_WEB_PORT.
DEFAULT_PORT = 8080

#: Loopback by default: no login step, so the GUI must not be on the network
#: unless somebody deliberately puts it there (OTTO_WEB_HOST=0.0.0.0).
DEFAULT_HOST = "127.0.0.1"


def _flag(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off", "")


def port() -> int:
    try:
        return int(os.environ.get("OTTO_WEB_PORT", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def host() -> str:
    return os.environ.get("OTTO_WEB_HOST", DEFAULT_HOST)


def open_browser() -> bool:
    """Whether starting the app also opens a browser window on it."""
    return _flag("OTTO_WEB_OPEN_BROWSER", True)


def url() -> str:
    shown = "localhost" if host() in ("127.0.0.1", "0.0.0.0", "::1") else host()
    return f"http://{shown}:{port()}"


STATIC_DIR = Path(__file__).resolve().parent / "static"
REPO_ROOT = workspace.REPO_ROOT


# ---------------------------------------------------------------------------- #
# File roots
# ---------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Root:
    """A folder the file manager may show.

    ``writable`` covers upload, rename and delete; a read-only root can still be
    read, previewed and downloaded.
    """

    key: str
    label: str
    path: Path
    writable: bool
    note: str


def roots() -> list[Root]:
    """The file roots, newest definition each call.

    ``OTTO_OUTPUT_ROOT`` can move the output folder between calls, so the
    outputs root is resolved here rather than at import.
    """
    return [
        Root(
            key="outputs",
            label="Agent output",
            path=workspace.output_root(),
            writable=True,
            note="What the agent wrote for each task: process files, design briefs, "
                 "washer programs, figures, data and the work log.",
        ),
        Root(
            key="processes",
            label="Process library",
            path=REPO_ROOT / "cage2_automation" / "processes",
            writable=True,
            note="The lab's own pythonlab processes: the BasicProcess base class and "
                 "the worked examples the agent reads. What the agent writes for a "
                 "task goes to that task's folder under Agent output.",
        ),
        Root(
            key="skills",
            label="Skills",
            path=workspace.REPO_ROOT / "skills",
            writable=False,
            note="The instructions the agent reads while it works. Read-only.",
        ),
    ]


def root_for(key: str) -> Root | None:
    return next((r for r in roots() if r.key == key), None)
