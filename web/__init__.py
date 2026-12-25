"""The browser front end of the same agent the terminal app drives.

``web`` is a layer, not a fork: every turn still goes through
``app.agent_runner`` and every tool still asks
``core.tools.approvals``. Nothing under ``core`` knows this
package exists, so the graph, the prompts and the platform behave exactly as
they do under ``python otto.py --tui``.

Modules:

================  ============================================================
``config``        the port, the host and which folders the file manager may open
``session``       one turn at a time: the worker thread, its event queue and the
                  bridge that lets a browser answer an approval or an interrupt
``render``        Markdown, syntax highlighting and file previews, done on the
                  server so the page needs no JavaScript library
``files``         the confined file tree behind the file manager
``app``           the FastAPI application: JSON API, SSE stream, static files
``serve``         what ``python otto.py`` runs
================  ============================================================
"""
