#!/usr/bin/env python3
"""Entrypoint for Otto.

Run from the repository root:

    python otto.py            # the web GUI at http://localhost:8080
    python otto.py --tui      # the terminal app

The agent *is* this directory: ``app/``, ``core/``, ``web/``, ``backend/`` and
``skills/`` are top-level packages, and ``cage2_automation/`` is the lab they work on. The
line below guarantees the repo root is importable even when the launcher is
started by an absolute path from somewhere else.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.entry import main

if __name__ == "__main__":
    main()
