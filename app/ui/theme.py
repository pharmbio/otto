"""Colours, stage labels and the small text helpers shared by the UI.

Everything here is pure formatting — no I/O — so it can be imported by any
front-end (and unit-tested) without a terminal.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from rich.theme import Theme

THEME = Theme(
    {
        "brand": "bold #d97757",                # warm terracotta accent
        "selected": "bold #1a1a1a on #d97757",  # highlighted list row
        "muted": "grey58",
        "accent": "cyan",
        "user": "bold green",
        "ok": "green",
        "warn": "yellow",
        "err": "bold red",
        "key": "bold cyan",
    }
)

# Per-graph-stage presentation: node name -> (label, border style).
# A copy of app/cli.py's table (nothing imports this module at the moment).
STAGE_META: dict[str, tuple[str, str]] = {
    "lab": ("🧫  Otto", "cyan"),
    "lab_platform": ("🏭  Lab platform", "blue"),
    "research": ("🔬  Research", "dark_orange"),
    "protocol": ("🧪  Protocol", "cyan"),
    "protocol_design": ("🧪  Protocol Design", "cyan"),
    "report": ("📝  Report", "magenta"),
    "human": ("🙋  You", "green"),   # target of HANDOFF: human (a question for you)
}

DEFAULT_STAGE = ("🤖  Assistant", "magenta")


def stage_for(name: Optional[str]) -> tuple[str, str]:
    """Map a graph node name to its ``(label, border style)``."""
    key = (name or "").removesuffix("_agent")
    return STAGE_META.get(key, DEFAULT_STAGE)


def truncate(text: str, limit: int) -> str:
    """One-line preview of ``text``, with newlines made visible."""
    text = text.replace("\n", " ⏎ ")
    if limit <= 1 or len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def human_duration(seconds: float) -> str:
    """``9s`` / ``1m 04s`` / ``1h 02m`` — short enough for a spinner caption."""
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m"


def relative_time(iso: Optional[str]) -> str:
    """Turn a stored ISO timestamp into "3m ago" / "yesterday" / a date.

    Conversation lists are scanned, not read: "2m ago" answers "is this the one
    I was just in?" at a glance, where "2026-09-02T11:31:04" does not. Falls
    back to the raw string if it cannot be parsed.
    """
    if not iso:
        return "—"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return iso.replace("T", " ")
    delta = (datetime.now() - when).total_seconds()
    if delta < 0:
        return "just now"
    if delta < 60:
        return "just now"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    if delta < 86400:
        return f"{int(delta // 3600)}h ago"
    if delta < 172800:
        return "yesterday"
    if delta < 604800:
        return f"{int(delta // 86400)}d ago"
    return when.strftime("%d %b %Y")


def summarize_args(name: Optional[str], args: dict) -> str:
    """A compact, one-line preview of a tool call's arguments."""
    args = args or {}
    if name == "python_executor" and "code" in args:
        code = str(args["code"]).strip()
        first = next((ln for ln in code.splitlines() if ln.strip()), "")
        more = " …" if len(code.splitlines()) > 1 else ""
        return truncate(first, 70) + more
    if name == "read_file" and "file_path" in args:
        return truncate(str(args["file_path"]), 70)
    if not args:
        return ""
    parts = [f"{key}={truncate(str(value), 30)}" for key, value in args.items()]
    return truncate(", ".join(parts), 70)


def guess_language(code: str) -> str:
    """Lexer name for syntax-highlighting a tool argument. Python or bust."""
    return "python"
