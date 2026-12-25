"""Starting the GUI: the server, the browser window, and the one line of output.

``python otto.py`` lands here. The agent graph is *not* built at start-up —
``agent_runner`` defers that to the first turn — so the GUI opens, lists past
runs and browses files even with no API key and no model service, which is
exactly what the terminal app does.
"""

from __future__ import annotations

import logging
import threading
import webbrowser

import uvicorn

from app import agent_runner, db_lock
from web import config, session


def held_line(holder: dict) -> str:
    return db_lock.describe(holder)


def _open_when_ready(url: str, delay: float = 1.0) -> None:
    """Open the browser once uvicorn has had a moment to bind the port."""
    timer = threading.Timer(delay, lambda: webbrowser.open(url))
    timer.daemon = True
    timer.start()


def serve(host: str | None = None, port: int | None = None, open_browser: bool | None = None) -> None:
    """Serve the GUI until Ctrl-C."""
    host = host or config.host()
    port = port if port is not None else config.port()
    url = config.url() if port == config.port() else f"http://localhost:{port}"

    # The conversation store takes one writer at a time (app/db_lock.py).
    # The wait is what lets a container with `restart: unless-stopped` come up
    # by itself once the other front end lets go.
    try:
        db_lock.claim(
            agent_runner.PERSISTENCE_DIR,
            f"The web GUI on port {port}",
            wait=db_lock.STALE_AFTER + 5,
            on_wait=lambda held: print(f"\n  waiting for the conversation store: {held_line(held)}"),
        )
    except db_lock.StoreInUse as clash:
        print(f"\n  Otto will not start: {clash}")
        print("  Stop that one first, or wait for it to finish.\n")
        raise SystemExit(1) from None

    # The browser answers every approval from now on, for this process.
    session.install_approval_handler()

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    print(f"\n  Otto — the lab agent, in your browser\n  {url}\n  Ctrl-C to stop\n")
    if open_browser if open_browser is not None else config.open_browser():
        _open_when_ready(url)

    try:
        uvicorn.run(
            "web.app:app",
            host=host,
            port=port,
            log_level="warning",
            access_log=False,
            # One worker: the session layer keeps the running turn, the open
            # questions and the approval handler in this process's memory.
            workers=1,
        )
    finally:
        db_lock.release()


def main() -> None:
    serve()


if __name__ == "__main__":
    main()
