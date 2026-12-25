"""Turn agent events into rich renderables.

The same renderer drives the live turn and the replayed transcript
(``/history``, ``/resume``), so a resumed conversation looks exactly like it
did when it happened. Tool output is rendered as plain ``Text`` — never as
markup — so a file whose contents happen to contain ``[bold]`` cannot repaint
the UI.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Optional

from rich import box
from rich.console import Console, Group, RenderableType
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from app.ui.theme import guess_language, stage_for, summarize_args, truncate

COLLAPSED_WIDTH = 100
COLLAPSED_LINES = 1


class EventRenderer:
    """Renders the UI event stream from ``app.agent_runner``."""

    def __init__(self, console: Console, expanded: bool = False) -> None:
        self.console = console
        self.expanded = expanded

    # ------------------------------ pieces ------------------------------ #
    def user(self, text: str) -> None:
        self.console.print(
            Panel(
                Text(text, style="white"),
                title="[user]You[/]",
                title_align="left",
                border_style="green",
                box=box.ROUNDED,
                padding=(0, 1),
            )
        )

    def stage_banner(self, stage: Optional[str]) -> None:
        label, color = stage_for(stage)
        self.console.print()
        self.console.print(Rule(Text(label, style="bold"), style=color, align="left"))

    def final(self, stage: Optional[str], text: str) -> None:
        if not text.strip():
            return
        label, color = stage_for(stage)
        self.console.print(
            Panel(
                Markdown(text),
                title=f"[bold]{label}[/]",
                title_align="left",
                border_style=color,
                box=box.ROUNDED,
                padding=(1, 2),
            )
        )

    def tool_call(self, name: Optional[str], args: dict) -> None:
        self.console.print(
            Text.assemble(
                ("⏺ ", "accent"),
                (name or "tool", "bold"),
                ("(", "muted"),
                (summarize_args(name, args), "muted"),
                (")", "muted"),
            )
        )

    def tool_result(self, content: str, status: Optional[str]) -> None:
        declined = (content or "").lstrip().startswith("⛔")
        marker = "warn" if declined else ("err" if status == "error" else "ok")
        text = (content or "").rstrip()
        if not text:
            self.console.print(Text.assemble(("  ⎿  ", marker), ("(no output)", "muted")))
            return
        lines = text.splitlines()

        if self.expanded:
            self.console.print(Text.assemble(("  ⎿  ", marker), (lines[0], "muted")))
            if len(lines) > 1:
                body = Text("\n".join(lines[1:]), style="muted")
                self.console.print(Padding(body, (0, 0, 0, 5)))
            return

        first = lines[0]
        truncated = len(first) > COLLAPSED_WIDTH
        if truncated:
            first = first[:COLLAPSED_WIDTH]
        hidden = len(lines) - COLLAPSED_LINES
        parts = [("  ⎿  ", marker), (first, "muted")]
        if truncated:
            parts.append(("…", "muted"))
        if hidden > 0 or truncated:
            note = f"+{hidden} lines · ctrl+o" if hidden > 0 else "ctrl+o"
            parts.append((f"  ({note})", "muted"))
        self.console.print(Text.assemble(*parts))

    # ------------------------------ driver ------------------------------ #
    def event(self, event: dict) -> None:
        """Render a single UI event (live or replayed). Honors ``expanded``."""
        kind = event.get("type")
        if kind == "user":
            self.user(event.get("text", ""))
        elif kind == "stage_banner":
            self.stage_banner(event.get("stage"))
        elif kind == "narration":
            text = (event.get("text") or "").strip()
            if text:
                self.console.print(Markdown(text))
        elif kind == "tool_call":
            self.tool_call(event.get("name"), event.get("args") or {})
        elif kind == "tool_result":
            self.tool_result(event.get("content") or "", event.get("status"))
        elif kind == "final":
            self.final(event.get("stage"), event.get("text") or "")


def with_banners(events: Iterable[dict]) -> Iterator[dict]:
    """Inject a one-time stage banner before each stage's tool activity."""
    seen: set = set()
    for event in events:
        if event.get("type") in ("narration", "tool_call", "tool_result"):
            stage = event.get("stage")
            if stage not in seen:
                seen.add(stage)
                yield {"type": "stage_banner", "stage": stage}
        yield event


# --------------------------------------------------------------------------- #
# Tool arguments, shown in full (the permission prompt and /debug)
# --------------------------------------------------------------------------- #
def argument_view(name: Optional[str], args: dict, max_lines: int = 40) -> RenderableType:
    """Show what a tool is about to do, in enough detail to judge it.

    Code arguments get real syntax highlighting with line numbers; anything
    else becomes a folded key/value grid. Nothing is silently cut — when the
    body is clipped the reader is told how much is missing and how to see it.
    """
    args = args or {}
    if name == "python_executor" and "code" in args:
        code = str(args["code"]).rstrip()
        lines = code.splitlines() or [""]
        clipped = lines[:max_lines]
        body: list[RenderableType] = [
            Text("will run this code:", style="muted"),
            Syntax(
                "\n".join(clipped),
                guess_language(code),
                theme="ansi_dark",
                line_numbers=True,
                word_wrap=True,
                background_color="default",
            ),
        ]
        if len(lines) > max_lines:
            body.append(
                Text(
                    f"… {len(lines) - max_lines} more lines "
                    "(decline and ask the agent to show them if unsure)",
                    style="muted",
                )
            )
        return Group(*body)
    if not args:
        return Text("(no arguments)", style="muted")
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="muted", justify="right", no_wrap=True)
    grid.add_column(overflow="fold")
    for key, value in args.items():
        grid.add_row(f"{key}:", truncate(str(value), 400))
    return grid


def transcript_markdown(events: Iterable[dict]) -> str:
    """Render an event stream as a portable Markdown transcript for ``/export``."""
    out: list[str] = []
    for event in events:
        kind = event.get("type")
        if kind == "user":
            out.append(f"## You\n\n{event.get('text', '').strip()}\n")
        elif kind == "narration":
            text = (event.get("text") or "").strip()
            if text:
                out.append(f"{text}\n")
        elif kind == "tool_call":
            name = event.get("name") or "tool"
            args = event.get("args") or {}
            if name == "python_executor" and "code" in args:
                out.append(f"**{name}**\n\n```python\n{str(args['code']).rstrip()}\n```\n")
            else:
                out.append(f"**{name}**(`{summarize_args(name, args)}`)\n")
        elif kind == "tool_result":
            content = (event.get("content") or "").rstrip()
            if content:
                out.append(f"```\n{content}\n```\n")
        elif kind == "final":
            label, _ = stage_for(event.get("stage"))
            out.append(f"### {label.strip()}\n\n{(event.get('text') or '').strip()}\n")
    return "\n".join(out)
