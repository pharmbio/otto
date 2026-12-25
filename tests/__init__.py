"""The agent's own test suite (offline: scripted models, no API key).

A regular package on purpose: under pytest's default import mode this is
what puts the repository root on ``sys.path``, so ``core``, ``app`` and the
rest import the same way they do when the app runs.
"""
