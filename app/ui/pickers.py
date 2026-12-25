"""Arrow-key list selection, with a numbered fallback for non-TTY stdin.

The previous conversation picker drew *every* row into a ``Live`` panel: past
a couple of dozen conversations the list was taller than the terminal and the
selection scrolled off-screen. This one keeps a viewport, scrolls it with the
selection, and lets you type to filter — which is the actual way anyone finds
"the cell-painting one" among fifty.
"""

from __future__ import annotations

import sys
from typing import Callable, Optional, Sequence

from rich import box
from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from app.ui import keys

MIN_VIEWPORT = 3
VIEWPORT_MARGIN = 12  # rows reserved for the panel chrome, header and hints


def viewport(total: int, selected: int, height: int) -> tuple[int, int]:
    """Return the ``[start, end)`` slice of rows to draw, keeping ``selected``
    visible and centred once the list is longer than the window."""
    if total <= height:
        return 0, total
    start = max(0, min(selected - height // 2, total - height))
    return start, start + height


class ListPicker:
    """Interactive row selection over ``items`` rendered by ``row_cells``.

    ``row_cells(item) -> Sequence[str]`` supplies the cells for one row, and
    ``search_text(item) -> str`` is what typing filters against.
    """

    def __init__(
        self,
        console: Console,
        *,
        columns: Sequence[tuple[str, dict]],
        row_cells: Callable[[dict], Sequence[str]],
        search_text: Callable[[dict], str],
        border: str = "brand",
        searchable: bool = True,
    ) -> None:
        self.console = console
        self.columns = columns
        self.row_cells = row_cells
        self.search_text = search_text
        self.border = border
        # A short chooser (three fixed options) is navigated, not searched;
        # letting it capture letters would only add a stray filter line.
        self.searchable = searchable

    # ------------------------------ drawing ----------------------------- #
    def panel(
        self, items: list, selected: int, title: str, query: str, total: int
    ) -> Panel:
        table = Table(
            box=box.SIMPLE_HEAVY if self.searchable else None,
            border_style="muted",
            header_style="brand",
            expand=True,
            pad_edge=False,
            # A three-option chooser needs no column headings; the question in
            # the panel title already says what the rows are.
            show_header=self.searchable,
        )
        table.add_column(" ", width=2, no_wrap=True)
        for name, opts in self.columns:
            table.add_column(name, **opts)

        height = max(self.console.size.height - VIEWPORT_MARGIN, MIN_VIEWPORT)
        start, end = viewport(len(items), selected, height)
        for index in range(start, end):
            is_sel = index == selected
            table.add_row(
                "▶" if is_sel else " ",
                *self.row_cells(items[index]),
                style="selected" if is_sel else "",
            )

        lines = []
        if not items:
            lines.append(Text("  no match — backspace to widen the search", style="warn"))
        elif len(items) > (end - start):
            lines.append(
                Text(f"  showing {start + 1}–{end} of {len(items)}", style="muted")
            )
        if query:
            filtered = f"  filter: {query}"
            if len(items) != total:
                filtered += f"   ({len(items)} of {total})"
            lines.append(Text(filtered, style="accent"))
        hint = "  ↑/↓ move  ·  enter select  ·  esc cancel"
        if self.searchable:
            hint = "  ↑/↓ move  ·  type to filter  ·  enter select  ·  esc cancel"
        lines.append(Text(hint, style="muted"))
        return Panel(
            Group(table, *lines),
            title=f"[{self.border}]{title}[/]",
            title_align="left",
            border_style=self.border,
            box=box.ROUNDED,
            padding=(1, 1),
        )

    # ------------------------------ driving ----------------------------- #
    def pick(self, items: list, title: str) -> Optional[dict]:
        """Return the chosen item, or ``None`` if cancelled."""
        if not items:
            return None
        if keys.RAW_OK and sys.stdin.isatty():
            return self._interactive(items, title)
        return self._numeric(items, title)

    def _interactive(self, items: list, title: str) -> Optional[dict]:
        import termios
        import tty

        query = ""
        shown = list(items)
        selected = 0
        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        try:
            # TCSAFLUSH (the default) on purpose: buffered type-ahead must not
            # answer a permission prompt or pick a conversation for you.
            tty.setcbreak(fd)
            with Live(
                self.panel(shown, selected, title, query, len(items)),
                console=self.console,
                auto_refresh=False,
                transient=True,
            ) as live:
                while True:
                    key = keys.read_key(fd)
                    up = key in keys.UP or (not self.searchable and key == "k")
                    down = key in keys.DOWN or (not self.searchable and key == "j")
                    if up:
                        if shown:
                            selected = (selected - 1) % len(shown)
                    elif down:
                        if shown:
                            selected = (selected + 1) % len(shown)
                    elif key in ("\r", "\n"):  # ICRNL may rewrite enter
                        return shown[selected] if shown else None
                    elif key in ("", "\x1b", "\x03"):  # EOF / esc / ctrl+c
                        return None
                    elif key in ("q",) and not self.searchable:
                        return None
                    elif key in keys.BACKSPACE and self.searchable:
                        query = query[:-1]
                        shown = self._filter(items, query)
                        selected = 0
                    elif key == "\x15" and self.searchable:  # ctrl+u clears the filter
                        query = ""
                        shown = list(items)
                        selected = 0
                    elif key.startswith("\x1b") or (len(key) == 1 and ord(key) < 0x20):
                        continue
                    elif self.searchable:
                        query += key
                        shown = self._filter(items, query)
                        selected = 0
                    else:
                        continue
                    live.update(
                        self.panel(shown, selected, title, query, len(items)),
                        refresh=True,
                    )
        except KeyboardInterrupt:
            return None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)

    def _filter(self, items: list, query: str) -> list:
        if not query:
            return list(items)
        needle = query.lower()
        return [i for i in items if needle in self.search_text(i).lower()]

    def _numeric(self, items: list, title: str) -> Optional[dict]:
        from rich.prompt import Prompt

        table = Table(
            box=box.SIMPLE_HEAVY,
            border_style="muted",
            header_style="brand",
            expand=True,
            title=f"[brand]{title}[/]",
            title_justify="left",
        )
        table.add_column("#", justify="right", style="key", no_wrap=True)
        for name, opts in self.columns:
            table.add_column(name, **opts)
        for index, item in enumerate(items, start=1):
            table.add_row(str(index), *self.row_cells(item))
        self.console.print()
        self.console.print(table)
        self.console.print("[muted]Enter a number to select, or 'b' to cancel.[/]")
        choices = [str(i) for i in range(1, len(items) + 1)] + ["b"]
        try:
            pick = Prompt.ask(
                "[brand]select #[/]",
                console=self.console,
                choices=choices,
                default="b",
                show_choices=False,
            )
        except (KeyboardInterrupt, EOFError):
            self.console.print()
            return None
        if pick == "b":
            return None
        return items[int(pick) - 1]


def choose(
    console: Console, options: Sequence[dict], title: str, border: str = "warn"
) -> Optional[int]:
    """A compact one-column chooser (used by the permission prompt).

    Returns the chosen index, or ``None`` when cancelled.
    """
    picker = ListPicker(
        console,
        columns=[("option", {})],
        row_cells=lambda item: [item["label"]],
        search_text=lambda item: item["label"],
        border=border,
        searchable=False,
    )
    items = [dict(option, _index=index) for index, option in enumerate(options)]
    picked = picker.pick(items, title)
    return None if picked is None else picked["_index"]
