"""What ``python otto.py`` runs: the GUI, or the terminal app.

The two front ends drive the same graph through the same ``agent_runner``, so
which one starts is only a matter of where the person wants to work:

    python otto.py            # the browser GUI on http://localhost:8080
    python otto.py --gui      # the same, said out loud
    python otto.py --tui      # the terminal app

``--port`` and ``--no-browser`` are conveniences for the GUI; the lasting
setting is ``OTTO_WEB_PORT`` (see ``web/config.py``).
"""

from __future__ import annotations

import argparse
from typing import Optional, Sequence


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="otto",
        description="Otto, the lab agent: design, generate and run lab protocols.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gui", action="store_true",
                      help="open the web interface in a browser (the default)")
    mode.add_argument("--tui", action="store_true",
                      help="use the terminal interface instead")
    parser.add_argument("--port", type=int, default=None,
                        help="serve the GUI on this port instead of OTTO_WEB_PORT / 8080")
    parser.add_argument("--host", default=None,
                        help="serve the GUI on this address (default 127.0.0.1)")
    parser.add_argument("--no-browser", action="store_true",
                        help="do not open a browser window on start")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> None:
    args = build_parser().parse_args(argv)
    if args.tui:
        from app.cli import main as run_terminal

        run_terminal()
        return
    from web.serve import serve

    serve(host=args.host, port=args.port,
          open_browser=False if args.no_browser else None)


if __name__ == "__main__":
    main()
