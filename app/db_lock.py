"""One writer at a time on the shared conversation store.

The database file is shared between the host app and the container, through a
bind mount (see the ``otto`` service in ``docker-compose.yml``). SQLite
normally keeps two processes off each other's toes with POSIX file locks — but
a Docker Desktop bind mount on macOS does not carry those locks across the
boundary, so for this one pairing the usual protection is not there and two
running copies could interleave their writes.

This is the stand-in: a small file beside the database saying who is using it,
refreshed for as long as that process lives. A claim older than
``STALE_AFTER`` belongs to a process that is gone, and is taken over.

It is advisory. It stops the accident this project is actually exposed to —
the terminal app left running while the container serves the GUI, or two
GUIs on different ports — not a determined second writer. Two processes
starting in the same instant can still both claim it; that is the price of
having no lock primitive that works across the mount.
"""

from __future__ import annotations

import atexit
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

#: How often the holder says it is still alive. Short on purpose: a process
#: killed outright (SIGTERM through uvicorn's own shutdown, a closed terminal,
#: `docker kill`) never runs its release, so the only thing that frees the
#: store again is the claim going stale. The heartbeat is one cheap 130-byte
#: write, and it buys a wait measured in seconds rather than a minute.
HEARTBEAT = 5.0
#: A claim not refreshed within this long is treated as abandoned.
STALE_AFTER = 20.0

LOCK_NAME = "store-in-use.json"


class StoreInUse(RuntimeError):
    """Raised instead of starting a second writer. Carries the holder's record."""

    def __init__(self, holder: dict[str, Any]):
        self.holder = holder
        super().__init__(describe(holder))


def _where() -> str:
    """Which side of the mount this process is on, in the words of the message."""
    if Path("/.dockerenv").exists() or os.environ.get("OTTO_IN_CONTAINER"):
        return "a container"
    return f"this machine ({socket.gethostname()})"


def describe(holder: dict[str, Any]) -> str:
    age = max(0, int(time.time() - float(holder.get("beat") or 0)))
    return (
        f"{holder.get('label', 'another Otto')} is using the conversation store "
        f"from {holder.get('where', 'somewhere')} (pid {holder.get('pid', '?')}), "
        f"last seen {age}s ago."
    )


class _Claim:
    """The claim this process holds, and the thread that keeps it fresh."""

    def __init__(self) -> None:
        self.path: Optional[Path] = None
        self.record: dict[str, Any] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, path: Path, label: str) -> None:
        self.path = path
        self.record = {
            "label": label,
            "where": _where(),
            "pid": os.getpid(),
            "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "beat": time.time(),
        }
        self._write()
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, name="store-claim", daemon=True)
        self._thread.start()

    def _write(self) -> None:
        if self.path is None:
            return
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(self.record), encoding="utf-8")
        os.replace(temp, self.path)

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT):
            self.record["beat"] = time.time()
            try:
                self._write()
            except OSError:
                return  # the file went away; nothing useful to do about it

    def stop(self) -> None:
        self._stop.set()
        if self.path is not None:
            try:
                held = json.loads(self.path.read_text(encoding="utf-8"))
                if held.get("pid") == os.getpid():
                    self.path.unlink()
            except (OSError, ValueError):
                pass
        self.path = None


_claim = _Claim()


def holder(directory: Path) -> Optional[dict[str, Any]]:
    """Who holds the store, or None when it is free (or the claim is stale)."""
    path = Path(directory) / LOCK_NAME
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("pid") == os.getpid() and record.get("where") == _where():
        return None  # our own claim
    if time.time() - float(record.get("beat") or 0) > STALE_AFTER:
        return None
    return record


def claim(directory: Path, label: str, wait: float = 0.0,
          on_wait: Optional[Callable[[dict[str, Any]], None]] = None) -> None:
    """Take the store for this process, or raise StoreInUse naming the holder.

    ``wait`` seconds of patience first: a holder that is shutting down, or one
    that was killed and left its claim behind, frees the store within
    ``STALE_AFTER``. ``on_wait`` is called once, with the holder's record, if
    the wait actually begins — somewhere to say so on screen.
    """
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + max(0.0, wait)
    announced = False
    while True:
        current = holder(directory)
        if current is None:
            break
        if time.time() >= deadline:
            raise StoreInUse(current)
        if not announced and on_wait is not None:
            on_wait(current)
            announced = True
        time.sleep(1.0)
    _claim.start(directory / LOCK_NAME, label)
    atexit.register(release)


def release() -> None:
    """Give the store up. Safe to call when nothing is held."""
    _claim.stop()
