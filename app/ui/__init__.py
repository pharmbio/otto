"""Presentation layer for the Otto terminal app.

``app/cli.py`` used to hold the theme, the raw-mode line editor, the
event renderer, the list pickers and the approval prompt in one 1000-line
file. Splitting them out keeps each concern independently readable and
testable, and lets a non-CLI front-end reuse the pieces it wants.

  * :mod:`theme`     — colours, stage labels, text/time formatting helpers
  * :mod:`keys`      — raw-terminal key decoding and the input line editor
  * :mod:`render`    — turning agent events into rich renderables
  * :mod:`pickers`   — arrow-key list selection (with a non-TTY fallback)
  * :mod:`approvals` — the "may this tool run?" permission panel
"""
