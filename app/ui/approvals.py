"""The "may this tool run?" prompt.

The decision is only as good as what the user can see, so the panel shows the
tool's real arguments — syntax-highlighted, with line numbers, and honest
about anything it had to clip — rather than a 200-character preview.
"""

from __future__ import annotations

import threading
from typing import Callable, Optional

from rich import box
from rich.console import Console
from rich.panel import Panel

from app.ui.pickers import choose
from app.ui.render import argument_view


class ApprovalPrompt:
    """Serializes and renders tool-approval requests for the CLI.

    An agent step can fire several tool calls at once and LangGraph runs them
    in parallel worker threads, so requests land here concurrently. The lock
    guarantees only one prompt — and therefore one ``Live`` display and one
    stdin reader — is ever active; without it two would race and rich raises
    "only one live display may be active at once".
    """

    def __init__(
        self,
        console: Console,
        *,
        pause: Optional[Callable[[], None]] = None,
        resume: Optional[Callable[[], None]] = None,
    ) -> None:
        self.console = console
        self.pause = pause
        self.resume = resume
        self.always_allow: set[str] = set()
        self._lock = threading.Lock()

    def reset(self) -> None:
        """Forget session-wide "don't ask again" grants (used by ``/new``)."""
        self.always_allow.clear()

    def __call__(self, name: str, args: dict) -> tuple[bool, str]:
        with self._lock:
            if name in self.always_allow:
                return True, ""
            if self.pause:
                self.pause()
            try:
                return self._ask(name, args)
            finally:
                if self.resume:
                    self.resume()

    def _ask(self, name: str, args: dict) -> tuple[bool, str]:
        self.console.print()
        self.console.print(
            Panel(
                argument_view(name, args),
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
        index = choose(self.console, options, "allow this tool call?")
        # esc / cancel declines — the safe default — without further prompting.
        choice = options[index]["key"] if index is not None else "no"

        if choice == "once":
            self.console.print("[ok]✓ approved[/]")
            return True, ""
        if choice == "always":
            self.always_allow.add(name)
            self.console.print(f"[ok]✓ approved — won't ask again for {name}[/]")
            return True, ""

        # Declined. Only an *explicit* "no" gets to leave guidance for the agent.
        feedback = ""
        if index is not None:
            feedback = self._ask_feedback()
        self.console.print("[warn]✗ declined[/]")
        return False, feedback

    def _ask_feedback(self) -> str:
        from rich.prompt import Prompt

        try:
            answer = Prompt.ask(
                "[brand]what should it do instead?[/] [muted](enter to just decline)[/]",
                console=self.console,
                default="",
                show_default=False,
            )
        except (KeyboardInterrupt, EOFError):
            self.console.print()
            return ""
        return answer.strip()
