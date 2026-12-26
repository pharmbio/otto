"""A Claude-Code-style terminal UI for the Otto lab agent.

Launch it from the repository root:

    python otto.py

Features:
  * Boots straight into a new conversation; /new starts another.
  * Resume any previous conversation from an interactive arrow-key list
    (falls back to a numbered prompt when stdin is not a TTY).
  * A chat loop that streams the agent's work (tool calls, results, final
    messages) and the lab platform's events, with slash commands for navigation.
"""

from __future__ import annotations

import os
import select as _select
import sys
import threading
from typing import Optional

from rich import box
from rich.align import Align
from rich.console import Console, Group
from rich.live import Live
from rich.markdown import Markdown
from rich.padding import Padding
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.rule import Rule
from rich.table import Table
from rich.text import Text
from rich.theme import Theme

# Raw-terminal key reading is POSIX-only; gracefully degrade elsewhere.
try:
    import termios
    import tty

    _RAW_OK = True
except ImportError:  # pragma: no cover - non-POSIX platforms
    _RAW_OK = False

from app import db_lock
from app.agent_runner import (
    PERSISTENCE_DIR,
    delete_conversation,
    events_from_messages,
    get_history,
    list_conversations,
    new_conversation_id,
    reasoning_state,
    rebuild_work_log,
    set_conversation_title,
    set_reasoning,
    stream_events,
)
from core.tools.approvals import set_approval_handler

# --------------------------------------------------------------------------- #
# Styling
# --------------------------------------------------------------------------- #
THEME = Theme(
    {
        "brand": "bold #d97757",        # warm terracotta accent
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
# research / protocol / protocol_design / report: conversations of older graphs.
STAGE_META: dict[str, tuple[str, str]] = {
    "lab": ("🧫  Otto", "cyan"),
    "lab_platform": ("🏭  Lab platform", "blue"),
    "research": ("🔬  Research", "dark_orange"),
    "protocol": ("🧪  Protocol", "cyan"),
    "protocol_design": ("🧪  Protocol Design", "cyan"),
    "report": ("📝  Report", "magenta"),
    "human": ("🙋  You", "green"),   # target of HANDOFF: human (a question for you)
}

# Exit lines of the lab agent (handoff.py) -> panel subtitle. Anything else is
# a handoff of the two-agent system, shown as "hands off to <stage>".
EXIT_LABELS: dict[str, str] = {
    "done": "[bold green]✓ done[/]",
    "human": "[bold green]? asks you[/]",
}

HELP_LINES = [
    ("ctrl+o", "toggle full / short tool output"),
    ("alt+enter", "add a newline (pasted multi-line text stays one message)"),
    ("/expand", "show full tool output (same as ctrl+o)"),
    ("/collapse", "shorten tool output again"),
    ("/new", "start a new conversation"),
    ("/resume", "pick a previous conversation (↑/↓, enter)"),
    ("/rename_conv", "rename this conversation"),
    ("/delete_conv", "delete a conversation (↑/↓, enter)"),
    ("/history", "re-print the full conversation"),
    ("/id", "show this conversation's id"),
    ("/worklog", "rebuild this conversation's work_log.ipynb from the database"),
    ("/thinking", "how hard the model thinks: off | on | low | medium | xhigh | env"),
    ("/list", "browse & switch conversations (↑/↓, enter)"),
    ("/help", "show this help"),
    ("/exit", "quit Otto"),
]

# How a setting reads in a sentence. The GUI says the same words in its status
# bar: a level is a ceiling the model need not use, so neither of them promises
# "careful" or "fast", only how far the thinking may go.
THINKING_WORDS = {
    "off": "off",
    "on": "on, at the model's own level",
    "low": "on, low",
    "medium": "on, medium",
    "xhigh": "on, xhigh",
}


def thinking_line(state: dict) -> str:
    """One line describing the reasoning setting in force."""
    if state["choice"] is None:  # .env holds something the service would refuse
        return f"[warn]thinking[/] unreadable — {state['env_error']}"
    words = THINKING_WORDS.get(state["choice"], state["choice"])
    where = "picked here" if state["chosen"] else "as .env says"
    cap = f", at most {state['budget']} tokens a call" if state.get("budget") else ""
    return f"[key]thinking[/] {words} [muted]— {where}{cap}[/]"


SLASH_HINT = (
    "[muted]Type your request.  [key]ctrl+o[/] expands tool output.  "
    "Commands: /new /resume /history /list /help /exit[/]"
)


def _stage_key(name: Optional[str]) -> str:
    """Live events name the graph node ("lab"), replayed ones the agent
    ("lab_agent"); both map to the same key."""
    return (name or "").removesuffix("_agent")


def _stage_for(name: Optional[str]) -> tuple[str, str]:
    return STAGE_META.get(_stage_key(name), ("🤖  Assistant", "magenta"))


def _truncate(text: str, limit: int) -> str:
    text = text.replace("\n", " ⏎ ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _set_cbreak(fd: int) -> None:
    """Enter cbreak mode without the line-discipline conveniences that would
    eat our keys.

    ``tty.setcbreak`` only clears ECHO/ICANON, so IEXTEN stays on and on
    macOS/BSD ctrl+o is swallowed as VDISCARD before the editor ever sees it
    (and ctrl+s/ctrl+q would freeze output).
    """
    tty.setcbreak(fd)
    mode = termios.tcgetattr(fd)
    mode[0] &= ~termios.IXON      # iflag: no ^S / ^Q flow control
    mode[3] &= ~termios.IEXTEN    # lflag: no ^O discard, no ^V literal-next
    termios.tcsetattr(fd, termios.TCSADRAIN, mode)


def _summarize_args(name: Optional[str], args: dict) -> str:
    """A compact, one-line preview of a tool call's arguments."""
    args = args or {}
    if name == "python_executor" and "code" in args:
        code = str(args["code"]).strip()
        first = next((ln for ln in code.splitlines() if ln.strip()), "")
        more = " …" if len(code.splitlines()) > 1 else ""
        return _truncate(first, 70) + more
    if name == "read_file" and "file_path" in args:
        return _truncate(str(args["file_path"]), 70)
    if not args:
        return ""
    parts = [f"{key}={_truncate(str(value), 30)}" for key, value in args.items()]
    return _truncate(", ".join(parts), 70)


class OttoCLI:
    APP_NAME = "OTTO"
    SUBTITLE = "Agentic AI in Combination with Lab Automation"

    def __init__(self) -> None:
        self.console = Console(theme=THEME, highlight=False)
        # Tool-output verbosity, toggled with ctrl+o (Claude-Code style).
        self.expanded = False
        # Events of the most recent turn, so ctrl+o can re-render it in place.
        self._last_turn: list[dict] = []
        # In-session input history for ↑/↓ recall at the prompt.
        self._history: list[str] = []
        # True when the request was already drawn in its "You" panel while the
        # user typed it, so the turn must not print a second copy.
        self._input_echoed = False
        # Bytes read ahead of what was needed (the tail of a paste), consumed
        # before the next os.read.
        self._pending: bytes = b""
        # Tool names the user chose to auto-approve ("yes, don't ask again").
        self._always_allow: set[str] = set()
        # An agent step can fire several tool calls at once; LangGraph runs them
        # in parallel worker threads. Serialize approvals so only one prompt (and
        # one rich Live display, and one stdin reader) is ever active at a time.
        self._approval_lock = threading.Lock()
        # The live spinner of the current turn, so the approval prompt can
        # pause it while asking and resume afterwards.
        self._status = None
        # Tools ask here before running (no-op for non-CLI callers).
        set_approval_handler(self._approve_tool)

    # ----------------------------- chrome -------------------------------- #
    def banner(self) -> None:
        body = Group(
            Align.center(Text("o t t o", style="brand")),
            Align.center(Text(self.SUBTITLE, style="muted")),
        )
        self.console.print(
            Panel(
                body,
                box=box.DOUBLE,
                border_style="brand",
                padding=(1, 6),
            )
        )
        if not os.environ.get("OPENLLM_API_KEY"):
            self.console.print(
                Panel(
                    "OPENLLM_API_KEY is not set — browsing works, but running the "
                    "agent will fail. Add it to your .env and restart.",
                    border_style="warn",
                    box=box.ROUNDED,
                    title="[warn]heads up[/]",
                )
            )

    def _ask(self, prompt: str, **kwargs) -> str:
        """Prompt wrapper that turns Ctrl-C / Ctrl-D into a clean '/exit'."""
        try:
            return Prompt.ask(prompt, console=self.console, **kwargs)
        except (KeyboardInterrupt, EOFError):
            self.console.print()
            return "/exit"

    def _confirm(self, question: str, default: bool = False) -> bool:
        """Yes/no prompt; treats Ctrl-C / Ctrl-D as the (safe) default."""
        try:
            return Confirm.ask(question, console=self.console, default=default)
        except (KeyboardInterrupt, EOFError):
            self.console.print()
            return default

    def _read_line(self) -> str:
        """Read a request from the user.

        The request is drawn inside its "You" panel while it is being typed —
        no separate input line that gets echoed back afterwards — and the panel
        stays on screen once the line is sent. Falls back to a plain rich
        prompt when stdin isn't an interactive TTY, where ctrl+o is unavailable
        but the /expand command still works.
        """
        self._input_echoed = False
        if not (_RAW_OK and sys.stdin.isatty()):
            return self._ask("\n[user]›[/]")

        text = self._edit_line()
        if text is None:                        # EOF / ctrl+d on an empty line
            return "/exit"
        stripped = text.strip()
        if stripped:
            # Reprint the panel the editor just erased, now that we know what
            # was actually sent; it renders identically, so it reads as the
            # same box simply staying put.
            self.render_user(stripped)
            self._input_echoed = True
        return text

    def _edit_line(self) -> Optional[str]:
        """The raw-mode line editor behind :meth:`_read_line`.

        Insert, backspace, ←/→, ↑/↓ history and home/end, painted into a live
        "You" panel with a block cursor, so we can intercept ctrl+o without
        losing basic editing. Multi-line input is supported: bracketed paste
        keeps a pasted block whole (its newlines become part of the message
        instead of submitting it line by line), and alt/option+enter inserts a
        newline by hand. Returns the typed text, or None on EOF / ctrl+d.
        """
        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        buf: list[str] = []
        pos = 0
        history = self._history
        hist_idx = len(history)
        stash = ""
        # Transient: the panel is erased when the editor exits, so a cancelled
        # or empty line leaves nothing behind; _read_line reprints it for a
        # line that was really sent.
        live = Live(
            self._user_panel(self._input_body("", 0)),
            console=self.console,
            auto_refresh=False,
            transient=True,
            vertical_overflow="visible",
        )

        def redraw() -> None:
            live.update(
                self._user_panel(self._input_body("".join(buf), pos)), refresh=True
            )

        def insert(text: str) -> None:
            """Add text (possibly several lines) at the cursor and repaint."""
            nonlocal pos
            if not text:
                return
            for ch in text:
                buf.insert(pos, ch)
                pos += 1
            redraw()

        self.console.print()  # blank line before the prompt
        try:
            _set_cbreak(fd)
            # Ask the terminal to wrap pasted text in ESC[200~ … ESC[201~ so a
            # paste arrives as one payload instead of a burst of keystrokes
            # whose newlines would each submit the line.
            sys.stdout.write("\x1b[?2004h")
            sys.stdout.flush()
            live.start(refresh=True)
            while True:
                key = self._read_key()
                if key in ("\r", "\n"):                 # submit
                    if self._input_pending():           # …unless it is a paste
                        # A terminal without bracketed paste delivers the
                        # newline with the rest of the payload right behind it.
                        insert("\n")
                        continue
                    return "".join(buf)
                if key == "":                           # EOF / closed stdin
                    return None
                if key == "\x04":                       # ctrl+d
                    if not buf:
                        return None
                    continue
                if key == "\x03":                       # ctrl+c
                    raise KeyboardInterrupt
                if key == "\x0f":                       # ctrl+o → toggle verbosity
                    # The re-rendered turn prints above the live panel, which
                    # keeps following it down the screen.
                    termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
                    self._toggle_expand()
                    _set_cbreak(fd)
                    redraw()
                    continue
                if key == "\x1b[200~":                  # bracketed paste
                    insert(self._read_paste())
                    continue
                if key == "\x1b[201~":                  # stray paste terminator
                    continue
                if key in ("\x1b\r", "\x1b\n"):          # alt/option+enter
                    insert("\n")
                    continue
                if key in ("\x7f", "\x08"):             # backspace
                    if pos > 0:
                        del buf[pos - 1]
                        pos -= 1
                        redraw()
                    continue
                if key in ("\x1b[D", "\x1bOD"):         # ←
                    if pos > 0:
                        pos -= 1
                        redraw()
                    continue
                if key in ("\x1b[C", "\x1bOC"):         # →
                    if pos < len(buf):
                        pos += 1
                        redraw()
                    continue
                if key in ("\x1b[A", "\x1bOA"):         # ↑ older history
                    if history and hist_idx > 0:
                        if hist_idx == len(history):
                            stash = "".join(buf)
                        hist_idx -= 1
                        buf = list(history[hist_idx])
                        pos = len(buf)
                        redraw()
                    continue
                if key in ("\x1b[B", "\x1bOB"):         # ↓ newer history
                    if history and hist_idx < len(history):
                        hist_idx += 1
                        buf = list(history[hist_idx]) if hist_idx < len(history) else list(stash)
                        pos = len(buf)
                        redraw()
                    continue
                if key in ("\x1b[H", "\x1bOH"):         # home
                    pos = 0
                    redraw()
                    continue
                if key in ("\x1b[F", "\x1bOF"):         # end
                    pos = len(buf)
                    redraw()
                    continue
                if key.startswith("\x1b"):              # other escape seq: ignore
                    continue
                if len(key) == 1 and ord(key) < 0x20:   # other control char: ignore
                    continue
                for ch in key:                          # printable (maybe multibyte)
                    buf.insert(pos, ch)
                    pos += 1
                redraw()
        finally:
            live.stop()                                # erases the live panel
            sys.stdout.write("\x1b[?2004l")            # bracketed paste off
            sys.stdout.flush()
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)

    # ----------------------------- conversations ------------------------- #
    def select_conversation(self, title: str = "conversations") -> Optional[str]:
        """Show the conversation list and return the chosen id, or None.

        Uses interactive ↑/↓ navigation when stdin is a real terminal, and
        falls back to a numbered prompt otherwise (piped input, dumb shells).
        """
        convs = list_conversations()
        if not convs:
            self.console.print(
                Panel(
                    "No previous conversations yet — use /new to start one.",
                    border_style="muted",
                    box=box.ROUNDED,
                )
            )
            return None
        if _RAW_OK and sys.stdin.isatty():
            return self._interactive_pick(convs, title)
        return self._numeric_pick(convs, title)

    def _conv_panel(self, convs: list, selected: int, title: str) -> Panel:
        """Render the conversation list with one row highlighted."""
        table = Table(
            box=box.SIMPLE_HEAVY,
            border_style="muted",
            header_style="brand",
            expand=True,
            pad_edge=False,
        )
        table.add_column(" ", width=2, no_wrap=True)
        table.add_column("title", ratio=3)
        table.add_column("msgs", justify="right", no_wrap=True)
        table.add_column("updated", no_wrap=True)
        table.add_column("id", no_wrap=True)
        for index, conv in enumerate(convs):
            is_sel = index == selected
            count = conv["message_count"]
            table.add_row(
                "▶" if is_sel else " ",
                conv["title"] or "(untitled)",
                "—" if count is None else str(count),
                (conv["updated_at"] or "—").replace("T", " "),
                conv["id"],
                style="selected" if is_sel else "",
            )
        footer = Text("  ↑/↓ move   ·   enter select   ·   esc cancel", style="muted")
        return Panel(
            Group(table, footer),
            title=f"[brand]{title}[/]",
            title_align="left",
            border_style="brand",
            box=box.ROUNDED,
            padding=(1, 1),
        )

    def _read_raw(self, count: int) -> bytes:
        """Read up to ``count`` bytes, draining anything an earlier over-read
        left behind (the tail of a paste) before touching stdin."""
        if self._pending:
            out, self._pending = self._pending[:count], self._pending[count:]
            return out
        return os.read(sys.stdin.fileno(), count)

    def _input_pending(self, timeout: float = 0.0) -> bool:
        """True when a byte is already available — buffered here or on the wire."""
        if self._pending:
            return True
        ready, _, _ = _select.select([sys.stdin.fileno()], [], [], timeout)
        return bool(ready)

    def _read_paste(self) -> str:
        """Collect a bracketed-paste payload (the ``ESC[200~`` opener is already
        consumed) up to its ``ESC[201~`` terminator.

        Newlines are kept — that is the whole point, a pasted request stays one
        message — while carriage returns, tabs and other control characters are
        normalized into something the line editor can render.
        """
        end = b"\x1b[201~"
        data = b""
        while True:
            cut = data.find(end)
            if cut >= 0:
                # Anything past the terminator is real typing; hand it back.
                self._pending = data[cut + len(end):] + self._pending
                data = data[:cut]
                break
            if not self._input_pending(0.5):  # terminator lost — take what we have
                break
            chunk = self._read_raw(4096)
            if not chunk:
                break
            data += chunk
        text = data.decode("utf-8", "ignore")
        text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
        text = "".join(ch for ch in text if ch == "\n" or ord(ch) >= 0x20)
        return text.rstrip("\n")  # a trailing newline would leave an empty row

    def _read_key(self) -> str:
        """Read one keypress: an escape sequence, a control char, or a (possibly
        multibyte) printable character. Returns "" on EOF."""
        first = self._read_raw(1)
        if not first:
            return ""  # EOF
        byte = first[0]
        if byte == 0x1b:  # ESC — maybe the start of a CSI/SS3 sequence
            if not self._input_pending(0.05):
                return "\x1b"  # a bare esc
            seq = first + self._read_raw(1)
            if seq[1:2] in (b"[", b"O"):
                # Consume through the sequence's final byte (0x40-0x7e) so
                # longer ones — the paste markers ESC[200~ / ESC[201~ — arrive
                # whole instead of being split into three bogus keys.
                while len(seq) < 32 and self._input_pending(0.05):
                    nxt = self._read_raw(1)
                    if not nxt:
                        break
                    seq += nxt
                    if 0x40 <= nxt[0] <= 0x7E:
                        break
            return seq.decode("utf-8", "ignore")
        if byte < 0x80:
            return chr(byte)
        # UTF-8 lead byte: pull the matching number of continuation bytes so
        # typing accented / non-ASCII characters survives raw mode.
        if byte >= 0xF0:
            extra = 3
        elif byte >= 0xE0:
            extra = 2
        elif byte >= 0xC0:
            extra = 1
        else:
            extra = 0
        rest = self._read_raw(extra) if extra else b""
        return (first + rest).decode("utf-8", "ignore")

    def _interactive_pick(self, convs: list, title: str) -> Optional[str]:
        selected = 0
        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)  # no echo/line-buffering; Ctrl-C still interrupts
            with Live(
                self._conv_panel(convs, selected, title),
                console=self.console,
                auto_refresh=False,
                transient=True,
            ) as live:
                while True:
                    key = self._read_key()
                    if key in ("\x1b[A", "\x1bOA", "k"):       # up
                        selected = (selected - 1) % len(convs)
                    elif key in ("\x1b[B", "\x1bOB", "j"):     # down
                        selected = (selected + 1) % len(convs)
                    elif key in ("\r", "\n"):                  # enter → select
                        return convs[selected]["id"]
                    elif key in ("", "\x1b", "q", "\x03"):     # EOF / esc / q / Ctrl-C
                        return None
                    live.update(self._conv_panel(convs, selected, title), refresh=True)
        except KeyboardInterrupt:
            return None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)

    def _numeric_pick(self, convs: list, title: str) -> Optional[str]:
        table = Table(
            box=box.SIMPLE_HEAVY,
            border_style="muted",
            header_style="brand",
            expand=True,
            title=f"[brand]{title}[/]",
            title_justify="left",
        )
        table.add_column("#", justify="right", style="key", no_wrap=True)
        table.add_column("title", ratio=3)
        table.add_column("msgs", justify="right", style="accent", no_wrap=True)
        table.add_column("updated", style="muted", no_wrap=True)
        table.add_column("id", style="muted", no_wrap=True)
        for index, conv in enumerate(convs, start=1):
            count = conv["message_count"]
            table.add_row(
                str(index),
                conv["title"] or "[muted](untitled)[/]",
                "—" if count is None else str(count),
                (conv["updated_at"] or "—").replace("T", " "),
                conv["id"],
            )
        self.console.print()
        self.console.print(table)
        self.console.print("[muted]Enter a number to select, or 'b' to cancel.[/]")
        choices = [str(i) for i in range(1, len(convs) + 1)] + ["b"]
        pick = self._ask(
            "[brand]select #[/]", choices=choices, default="b", show_choices=False
        )
        if pick in ("b", "/exit"):
            return None
        return convs[int(pick) - 1]["id"]

    # ----------------------------- rendering ----------------------------- #
    def _user_panel(self, body: Text) -> Panel:
        """The "You" box — shared by the live input editor and the transcript,
        so a request looks the same while it is typed and after it is sent."""
        return Panel(
            body,
            title="[user]You[/]",
            title_align="left",
            border_style="green",
            box=box.ROUNDED,
            padding=(0, 1),
        )

    @staticmethod
    def _input_body(text: str, pos: int) -> Text:
        """The panel body while typing: the buffer with a block cursor at
        ``pos`` (drawn on a space when it sits at the end of a line)."""
        body = Text(style="white")
        body.append(text[:pos])
        if pos >= len(text) or text[pos] == "\n":
            body.append(" ", style="reverse")
            body.append(text[pos:])
        else:
            body.append(text[pos], style="reverse")
            body.append(text[pos + 1:])
        return body

    def render_user(self, text: str) -> None:
        self.console.print(self._user_panel(Text(text, style="white")))

    def render_stage(
        self, name: Optional[str], text: str, handoff: Optional[str] = None
    ) -> None:
        """A stage's final answer. ``handoff``: its exit line ("done", "human"),
        or the stage an old two-agent message passed the turn to, shown on the
        panel's bottom edge."""
        if not text.strip() and not handoff:
            return
        label, color = _stage_for(name)
        subtitle = None
        if handoff in EXIT_LABELS:
            subtitle = EXIT_LABELS[handoff]
        elif handoff:
            to_label, to_color = _stage_for(handoff)
            subtitle = f"[bold {to_color}]↪ hands off to {to_label.strip()}[/]"
        self.console.print(
            Panel(
                Markdown(text) if text.strip() else Text("(no message)", style="muted"),
                title=f"[bold]{label}[/]",
                title_align="left",
                subtitle=subtitle,
                subtitle_align="right",
                border_style=color,
                box=box.ROUNDED,
                padding=(1, 2),
            )
        )

    # --------------------- tool-activity rendering ----------------------- #
    def _render_stage_banner(self, stage: Optional[str]) -> None:
        label, color = _stage_for(stage)
        self.console.print()
        self.console.print(Rule(Text(label, style="bold"), style=color, align="left"))

    def _render_tool_call(self, name: Optional[str], args: dict) -> None:
        summary = _summarize_args(name, args)
        line = Text.assemble(
            ("⏺ ", "accent"),
            (name or "tool", "bold"),
            ("(", "muted"),
            (summary, "muted"),
            (")", "muted"),
        )
        self.console.print(line)

    def _render_tool_result(self, content: str, status: Optional[str]) -> None:
        declined = (content or "").lstrip().startswith("⛔")
        is_error = status == "error"
        marker_style = "warn" if declined else ("err" if is_error else "ok")
        text = (content or "").rstrip()
        if not text:
            self.console.print(Text.assemble(("  ⎿  ", marker_style), ("(no output)", "muted")))
            return
        lines = text.splitlines()

        if self.expanded:
            # Full output, indented under the ⎿ marker; rendered as plain Text
            # so tool output can never be mistaken for rich markup.
            self.console.print(Text.assemble(("  ⎿  ", marker_style), (lines[0], "muted")))
            if len(lines) > 1:
                body = Text("\n".join(lines[1:]), style="muted")
                self.console.print(Padding(body, (0, 0, 0, 5)))
            return

        # Collapsed: just the first line + a hint about what's hidden.
        first = lines[0]
        truncated = len(first) > 100
        if truncated:
            first = first[:100]
        hidden = len(lines) - 1
        parts = [("  ⎿  ", marker_style), (first, "muted")]
        if truncated:
            parts.append(("…", "muted"))
        if hidden > 0 or truncated:
            note = f"+{hidden} lines · ctrl+o" if hidden > 0 else "ctrl+o"
            parts.append((f"  ({note})", "muted"))
        self.console.print(Text.assemble(*parts))

    def _render_event(self, event: dict) -> None:
        """Render a single UI event (live or replayed). Honors self.expanded."""
        kind = event.get("type")
        if kind == "user":
            self._render_human_side(event)
        elif kind == "stage_banner":
            self._render_stage_banner(event.get("stage"))
        elif kind == "narration":
            text = (event.get("text") or "").strip()
            if text:
                self.console.print(Markdown(text))
            if event.get("handoff_ignored"):
                target = event["handoff_ignored"]
                what = (f"exit line ({target})" if target in EXIT_LABELS
                        else f"handoff to {_stage_for(target)[0].strip()}")
                self.console.print(Text(
                    f"⚠ {what} ignored: the same message called "
                    "tools, so the agent kept going",
                    style="warn",
                ))
        elif kind == "tool_call":
            self._render_tool_call(event.get("name"), event.get("args") or {})
        elif kind == "tool_result":
            self._render_tool_result(event.get("content") or "", event.get("status"))
        elif kind == "final":
            self.render_stage(
                event.get("stage"), event.get("text") or "", event.get("handoff")
            )

    def _render_human_side(self, event: dict) -> None:
        """A human-side message: typed by the human, a reminder, or a platform event."""
        text = event.get("text", "")
        kind = event.get("kind")
        if kind == "nudge":
            self.console.print(Text(
                "↻ reminder sent: the agent stopped without a HANDOFF line", style="muted"
            ))
        elif kind == "platform":
            label, color = _stage_for("lab_platform")
            self.console.print(Panel(
                Text(text, style="white"), title=f"[bold]{label}[/]", title_align="left",
                border_style=color, box=box.ROUNDED, padding=(0, 2),
            ))
        else:
            self.render_user(text)

    def _with_banners(self, events):
        """Inject a stage banner whenever tool activity switches stage.

        Every switch gets one, not just a stage's first appearance (old
        two-agent conversations switch between agents within a turn). A final
        answer is its own titled panel, so it switches the stage silently; a
        user message starts a new turn, so the next stage is bannered again.
        """
        current = None
        for event in events:
            kind = event.get("type")
            if kind == "user":
                current = None
            elif kind in ("narration", "tool_call", "tool_result", "final"):
                stage = _stage_key(event.get("stage"))
                if stage != current:
                    current = stage
                    if kind != "final":
                        yield {"type": "stage_banner", "stage": event.get("stage")}
            yield event

    def render_history(self, conversation_id: str) -> None:
        messages = get_history(conversation_id)
        if not messages:
            self.console.print("[muted]No messages yet — say something to begin.[/]")
            return
        self.console.print(Rule("[muted]transcript[/]", style="muted"))
        for event in self._with_banners(events_from_messages(messages)):
            self._render_event(event)
        self.console.print(Rule(style="muted"))

    def _toggle_expand(self) -> None:
        """Flip tool-output verbosity and re-render the most recent turn so the
        change is visible immediately (the Claude-Code ctrl+o behavior)."""
        self.expanded = not self.expanded
        state = "full" if self.expanded else "short"
        self.console.print(
            f"[muted]— tool output: [key]{state}[/] · ctrl+o to toggle —[/]"
        )
        if self._last_turn:
            self._replay_last_turn()
        else:
            self.console.print("[muted](no recent tool output to re-render)[/]")

    def _replay_last_turn(self) -> None:
        self.console.print(Rule("[muted]re-render[/]", style="muted"))
        for event in self._last_turn:
            if event.get("type") == "user":
                continue  # the request is already shown above
            self._render_event(event)
        self.console.print(Rule(style="muted"))

    # ----------------------- tool permission gate ----------------------- #
    def _permission_body(self, name: Optional[str], args: dict):
        """Show what is about to run so the user can make an informed call."""
        args = args or {}
        if name == "python_executor" and "code" in args:
            code = str(args["code"]).rstrip()
            lines = code.splitlines() or [""]
            shown = "\n".join(lines[:25])
            if len(lines) > 25:
                shown += f"\n… (+{len(lines) - 25} more lines)"
            return Group(Text("will run this code:", style="muted"), Text(shown))
        if not args:
            return Text("(no arguments)", style="muted")
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="muted", justify="right", no_wrap=True)
        grid.add_column(overflow="fold")
        for key, value in args.items():
            grid.add_row(f"{key}:", _truncate(str(value), 200))
        return grid

    def _approve_tool(self, name: str, args: dict) -> tuple[bool, str]:
        """Approval handler invoked from inside a tool, before it runs.

        Returns ``(approved, feedback)``. Auto-approves tools the user has
        allowed for the session; otherwise pauses the spinner and asks.

        Held under ``_approval_lock`` because parallel tool calls land here from
        several worker threads at once — without serializing, two would open a
        rich Live picker simultaneously ("only one live display may be active").
        """
        with self._approval_lock:
            if name in self._always_allow:
                return True, ""
            status = self._status
            if status is not None:
                status.stop()
            try:
                return self._prompt_approval(name, args)
            finally:
                if status is not None:
                    status.start()

    def _choice_panel(
        self, options: list, selected: int, title: str = "allow this tool call?"
    ) -> Panel:
        """Render the approval options with one row highlighted (↑/↓ picker)."""
        table = Table(
            box=box.SIMPLE_HEAVY,
            border_style="muted",
            expand=True,
            pad_edge=False,
            show_header=False,
        )
        table.add_column(" ", width=2, no_wrap=True)
        table.add_column("option")
        for index, option in enumerate(options):
            is_sel = index == selected
            table.add_row(
                "▶" if is_sel else " ",
                option["label"],
                style="selected" if is_sel else "",
            )
        footer = Text("  ↑/↓ move   ·   enter select   ·   esc cancel", style="muted")
        return Panel(
            Group(table, footer),
            title=f"[warn]{title}[/]",
            title_align="left",
            border_style="warn",
            box=box.ROUNDED,
            padding=(1, 1),
        )

    def _interactive_choice(self, options: list, **panel) -> Optional[int]:
        """Arrow-key selection over ``options``; returns the index or None.

        Mirrors ``_interactive_pick`` (the /list conversation picker): a Live,
        transient panel navigated with ↑/↓ (or j/k), enter to choose, and
        esc / q / Ctrl-C to cancel.
        """
        selected = 0
        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)  # no echo/line-buffering; Ctrl-C still interrupts
            with Live(
                self._choice_panel(options, selected, **panel),
                console=self.console,
                auto_refresh=False,
                transient=True,
            ) as live:
                while True:
                    key = self._read_key()
                    if key in ("\x1b[A", "\x1bOA", "k"):       # up
                        selected = (selected - 1) % len(options)
                    elif key in ("\x1b[B", "\x1bOB", "j"):     # down
                        selected = (selected + 1) % len(options)
                    elif key in ("\r", "\n"):                  # enter → select
                        return selected
                    elif key in ("", "\x1b", "q", "\x03"):     # EOF / esc / q / Ctrl-C
                        return None
                    live.update(self._choice_panel(options, selected, **panel), refresh=True)
        except KeyboardInterrupt:
            return None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)

    def _numeric_choice(self, options: list) -> Optional[int]:
        """Non-TTY fallback: print the options and read a number."""
        for index, option in enumerate(options, start=1):
            self.console.print(f"  [key]{index}[/]  {option['label']}")
        choices = [str(i) for i in range(1, len(options) + 1)]
        pick = self._ask(
            "[brand]choose[/]", choices=choices, default="1", show_choices=False
        )
        if pick == "/exit":
            return None
        return int(pick) - 1

    def _prompt_approval(self, name: str, args: dict) -> tuple[bool, str]:
        self.console.print()
        self.console.print(
            Panel(
                self._permission_body(name, args),
                title=f"[warn]Permission required[/] · [bold]{name}[/]",
                title_align="left",
                border_style="warn",
                box=box.ROUNDED,
                padding=(1, 2),
            )
        )
        options = [
            {"key": "once", "label": "Yes, run it once"},
            {"key": "always", "label": f"Yes, and don't ask again for {name}"},
            {"key": "no", "label": "No, and tell the agent what to do instead"},
        ]
        if _RAW_OK and sys.stdin.isatty():
            index = self._interactive_choice(options)
        else:
            index = self._numeric_choice(options)
        # esc / cancel → decline (the safe default), without further prompting.
        choice = options[index]["key"] if index is not None else "no"

        if choice == "once":
            self.console.print("[ok]✓ approved[/]")
            return True, ""
        if choice == "always":
            self._always_allow.add(name)
            self.console.print(f"[ok]✓ approved — won't ask again for {name}[/]")
            return True, ""
        # Declined. Only an *explicit* "no" gets to leave guidance for the agent.
        feedback = ""
        if index is not None:
            answer = self._ask(
                "[brand]what should it do instead?[/] [muted](enter to just decline)[/]"
            )
            if answer != "/exit":
                feedback = answer.strip()
        self.console.print("[warn]✗ declined[/]")
        return False, feedback

    # ------------------ graph interrupts (human nodes) ------------------ #
    def _prompt_interrupt(self, payload: dict) -> dict:
        """Answer the graph's human node (ask_human / human_approval / lab_platform).

        The node sends its question and options (and, for approval, the files with
        their validator results); the answer is what the graph resumes with.
        esc / Ctrl-C picks "end", the safe default.
        """
        payload = payload if isinstance(payload, dict) else {}
        question = payload.get("question") or "The agent is waiting for you"
        options = payload.get("options") or [{"key": "end", "label": "End"}]
        self.console.print()
        self._render_files(payload.get("files") or [], payload.get("platform") or "")
        if _RAW_OK and sys.stdin.isatty():
            index = self._interactive_choice(options, title=question)
        else:
            self.console.print(f"[warn]{question}[/]")
            index = self._numeric_choice(options)
        if index is None:
            self.console.print("[warn]✗ ended[/]")
            return {"choice": "end", "message": ""}
        option = options[index]
        self.console.print(f"[ok]→ {option['label']}[/]")
        message = ""
        if option.get("message"):
            self.console.print("[muted]Type your message for the agent.[/]")
            message = self._read_line().strip()
            if message == "/exit":
                message = ""
            elif message and not self._input_echoed:
                self.render_user(message)
        return {"choice": option["key"], "message": message}

    def _render_files(self, files: list, platform: str = "") -> None:
        """The files an approval is about: each file's check, then the platform's note.

        The human is approving a run on real hardware, so the panel has to carry
        what that run would be, not only which files it would use.
        """
        if not files:
            return
        parts = []
        for entry in files:
            if not isinstance(entry, dict):
                continue
            parts.append(Text.assemble(
                (f"{entry.get('kind') or 'file'}  ", "muted"), (str(entry.get("path")), "bold")
            ))
            validation = (entry.get("validation") or "").strip()
            if validation:
                passed = validation.endswith("ALL LAYERS PASSED") or validation.startswith("[PASS]")
                parts.append(Padding(Text(validation, style="ok" if passed else "warn"), (0, 0, 0, 2)))
        if platform.strip():
            parts.append(Text(""))
            parts.append(Text(platform.strip(), style="muted"))
        self.console.print(Panel(
            Group(*parts), title="[bold]for approval[/]", title_align="left",
            border_style="accent", box=box.ROUNDED, padding=(0, 2),
        ))

    def render_error(self, exc: Exception) -> None:
        self.console.print(
            Panel(
                Text(f"{type(exc).__name__}: {exc}", style="err"),
                title="[err]agent error[/]",
                title_align="left",
                border_style="err",
                box=box.ROUNDED,
            )
        )

    def show_help(self) -> None:
        grid = Table.grid(padding=(0, 3))
        grid.add_column(style="key", justify="right")
        grid.add_column(style="white")
        for cmd, desc in HELP_LINES:
            grid.add_row(cmd, desc)
        self.console.print(
            Panel(grid, title="[brand]commands[/]", title_align="left",
                  border_style="muted", box=box.ROUNDED)
        )

    # ----------------------------- chat ---------------------------------- #
    def _status_for(self, event: dict) -> Optional[str]:
        """Spinner caption reflecting what the agent is doing right now."""
        kind = event.get("type")
        if kind == "tool_call":
            return f"[muted]{event.get('name') or 'tool'} running…[/]"
        if kind == "tool_result":
            return "[muted]thinking…[/]"
        if kind in ("stage_banner", "narration"):
            label, _ = _stage_for(event.get("stage"))
            return f"[muted]{label.strip()} …[/]"
        if kind == "final" and event.get("handoff") == "human":
            return "[muted]waiting for you …[/]"
        if kind == "final" and event.get("handoff") and event["handoff"] not in EXIT_LABELS:
            label, _ = _stage_for(event["handoff"])
            return f"[muted]handing off to {label.strip()} …[/]"
        return None

    def run_turn(self, conversation_id: str, request: str, echo: bool = True) -> None:
        if echo:  # already on screen when it was typed into the live panel
            self.render_user(request)
        turn: list[dict] = [{"type": "user", "text": request}]
        produced = False
        resume = None
        try:
            while True:
                pending = None
                with self.console.status("[muted]thinking…[/]", spinner="dots") as status:
                    self._status = status  # let the approval prompt pause/resume it
                    stream = stream_events(
                        conversation_id, None if resume else request, resume=resume
                    )
                    for event in self._with_banners(stream):
                        if event.get("type") == "interrupt":
                            pending = event.get("payload")
                            continue
                        turn.append(event)
                        self._render_event(event)
                        caption = self._status_for(event)
                        if caption:
                            status.update(caption)
                        if event.get("type") in ("final", "narration", "tool_result"):
                            produced = True
                # The graph paused at a human node: ask, then resume it.
                if pending is None:
                    break
                resume = self._prompt_interrupt(pending)
        except Exception as exc:  # keep the session alive on any agent failure
            self._last_turn = turn
            self.render_error(exc)
            return
        finally:
            self._status = None
        self._last_turn = turn
        if not produced:
            self.console.print("[warn]The agent produced no text output.[/]")

    def chat(self, conversation_id: str) -> Optional[str]:
        """Drive one conversation.

        Returns the id of the conversation to switch to next (from /new or
        /resume), or ``None`` to quit the app.
        """
        title = next(
            (c["title"] for c in list_conversations() if c["id"] == conversation_id),
            None,
        )
        header = Text.assemble(
            ("conversation ", "muted"),
            (conversation_id, "key"),
            (f"  ·  {title}" if title else "", "white"),
        )
        self.console.print()
        self.console.print(Rule(header, style="brand"))
        self.render_history(conversation_id)
        self.console.print(SLASH_HINT)

        while True:
            raw = self._read_line()
            text = raw.strip()
            if not text:
                continue
            if not self._history or self._history[-1] != text:
                self._history.append(text)

            if text.startswith("/"):
                command = text.lower()
                if command in ("/exit", "/quit", "/q"):
                    return None
                if command in ("/expand", "/verbose"):
                    if self.expanded:
                        self.console.print("[muted]Already showing full tool output.[/]")
                    else:
                        self._toggle_expand()
                    continue
                if command in ("/collapse", "/short"):
                    if not self.expanded:
                        self.console.print("[muted]Already showing short tool output.[/]")
                    else:
                        self._toggle_expand()
                    continue
                if command == "/new":
                    return self._create_new()
                if command in ("/resume", "/list", "/switch"):
                    picked = self.select_conversation()
                    if picked is None:
                        self.console.print("[muted]Cancelled — staying here.[/]")
                    elif picked == conversation_id:
                        self.console.print("[muted]Already in that conversation.[/]")
                    else:
                        return picked
                    continue
                if command in ("/rename_conv", "/rename"):
                    self._rename(conversation_id)
                    continue
                if command in ("/delete_conv", "/delete", "/rm"):
                    switch_to = self._delete_flow(conversation_id)
                    if switch_to is not None:
                        return switch_to
                    continue
                if command in ("/help", "/h", "/?"):
                    self.show_help()
                    continue
                if command == "/history":
                    self.render_history(conversation_id)
                    continue
                if command == "/id":
                    self.console.print(f"[key]{conversation_id}[/]")
                    continue
                if command == "/worklog":
                    path = rebuild_work_log(conversation_id)
                    if path is None:
                        self.console.print("[muted]No messages yet, so no work log.[/]")
                    else:
                        self.console.print(f"[ok]Work log rebuilt:[/] {path}")
                    continue
                if command.split()[0] in ("/thinking", "/reasoning"):
                    self._thinking(text.split(maxsplit=1)[1].strip() if " " in text else "")
                    continue
                self.console.print(f"[warn]Unknown command: {text}[/] (try /help)")
                continue

            self.run_turn(conversation_id, text, echo=not self._input_echoed)

    def _thinking(self, argument: str) -> None:
        """Show how hard the model thinks, or pick it for the rest of this run.

        ``.env`` holds the lab's default; a word here outranks it until Otto is
        restarted. It reaches the service in the next turn's model, never in one
        already running.
        """
        if not argument:
            self.console.print(thinking_line(reasoning_state()))
            self.console.print(
                "[muted]/thinking off · on · low · medium · xhigh, "
                "or env to follow .env again.[/]"
            )
            return
        try:
            state = set_reasoning(argument)
        except ValueError as exc:
            self.console.print(f"[warn]{exc}[/]")
            return
        self.console.print(thinking_line(state))
        self.console.print("[muted]From your next request on.[/]")

    def _rename(self, conversation_id: str) -> None:
        new_title = self._ask("[brand]new title[/]").strip()
        if not new_title or new_title == "/exit":
            self.console.print("[muted]Rename cancelled.[/]")
            return
        set_conversation_title(conversation_id, new_title)
        self.console.print(f"[ok]Renamed to[/] “{new_title}”")

    def _delete_flow(self, conversation_id: str) -> Optional[str]:
        """Pick a conversation, confirm, and delete it.

        Returns a new conversation id to switch to when the *active*
        conversation was deleted, otherwise None (stay where we are).
        """
        target = self.select_conversation(title="delete which conversation?")
        if target is None:
            self.console.print("[muted]Delete cancelled.[/]")
            return None
        label = next(
            (c["title"] for c in list_conversations() if c["id"] == target), None
        ) or "(untitled)"
        is_current = target == conversation_id
        note = " [warn](the active conversation)[/]" if is_current else ""
        if not self._confirm(
            f"Delete “{label}” [muted]{target}[/]{note}? This cannot be undone",
            default=False,
        ):
            self.console.print("[muted]Delete cancelled.[/]")
            return None
        delete_conversation(target)
        self.console.print(f"[ok]Deleted[/] [muted]{target}[/]")
        if is_current:
            self.console.print("[muted]Starting a fresh conversation…[/]")
            return self._create_new()
        return None

    # ----------------------------- lifecycle ----------------------------- #
    def _create_new(self, announce: bool = True) -> str:
        """Mint a fresh conversation id. The title is derived from the first
        request, so nothing is persisted until the user sends a message."""
        conversation_id = new_conversation_id()
        if announce:
            self.console.print(f"[ok]New conversation[/] [key]{conversation_id}[/]")
        return conversation_id

    def run(self) -> None:
        self.console.clear()
        self.banner()
        conversation_id: Optional[str] = self._create_new(announce=False)
        try:
            while conversation_id is not None:
                conversation_id = self.chat(conversation_id)
        except (KeyboardInterrupt, EOFError):
            pass
        self.console.print("\n[brand]Goodbye 👋[/]\n")


def main() -> None:
    # The conversation store takes one writer at a time (app/db_lock.py):
    # the GUI, this, or the container — not two of them.
    try:
        db_lock.claim(PERSISTENCE_DIR, "The terminal app")
    except db_lock.StoreInUse as clash:
        print(f"\nOtto will not start: {clash}")
        print("Stop that one first. A claim left behind by a process that was "
              f"killed clears itself after {int(db_lock.STALE_AFTER)}s.\n")
        raise SystemExit(1) from None
    try:
        OttoCLI().run()
    finally:
        db_lock.release()


if __name__ == "__main__":
    main()
