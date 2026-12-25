"""Turning the system's own output into something a person can read.

The terminal app leans on ``rich``; the browser needs HTML. Both libraries that
do the work here already ship with ``rich``, so the GUI adds no rendering
dependency of its own:

* **markdown-it-py** renders the agent's prose and the design briefs. Raw HTML is
  disabled, so text written by a model can never become markup on the page.
* **pygments** highlights code, configuration and logs. The token classes are
  styled by hand in ``static/app.css`` (three hues and a weight, no rainbow), and
  a small lexer for BlueWasher ``.prog`` programs is built from the command table
  the linter already owns, so the highlighting matches what the linter accepts.

Everything is rendered on the server. The page then needs no Markdown or
highlighting library, which matters on a lab machine with no npm and no CDN.
"""

from __future__ import annotations

import csv
import html
import io
import json
from pathlib import Path
from typing import Any, Optional

from markdown_it import MarkdownIt
from pygments import highlight as _pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexer import RegexLexer, words
from pygments.lexers import get_lexer_by_name, get_lexer_for_filename
from pygments.token import Comment, Keyword, Name, Number, Text as TextToken
from pygments.util import ClassNotFound

# ---------------------------------------------------------------------------- #
# Markdown
# ---------------------------------------------------------------------------- #
def _fence(code: str, language: str, _attrs: str) -> str:
    """Code fences inside prose: highlighted, but without line numbers.

    Numbers are for text somebody has to point at (a file, a failing step), not
    for an example in a sentence.
    """
    return code_html(code, language=language or None, line_numbers=False)


_MARKDOWN = (
    MarkdownIt("commonmark", {"html": False, "typographer": False, "highlight": _fence})
    .enable("table")
    .enable("strikethrough")
)


def markdown_html(text: str) -> str:
    """Markdown → HTML, with HTML in the source escaped rather than honoured."""
    return _MARKDOWN.render(text or "")


# ---------------------------------------------------------------------------- #
# BlueWasher programs
# ---------------------------------------------------------------------------- #
#: Used when the linter cannot be imported (it lives in a skill folder). The
#: lexer still works — unknown words simply fall back to plain text.
_PROG_FALLBACK = (
    "dispense", "prime", "wait", "doorclose", "dooropen", "rackhome", "rackwaitready",
    "rotormoveabs", "rotormoveendless", "rotormoverel", "rotormoverelfull", "rotorshake",
    "rotorwaitforpos", "stopcentrifugation", "suctionpumpon", "suctionpumpoff",
    "setsuctionrotor", "loop", "endloop", "endprog",
)


def _prog_commands() -> tuple[str, ...]:
    """Every command the ``.prog`` linter knows, longest first.

    Imported lazily: the linter is a skill script, and the GUI must still start
    when the skills folder is missing or broken.
    """
    try:
        from skills.bluewasher_programming.scripts.prog_lint import (
            COMMANDS,
            DISPENSES,
            PRIMES,
            RACK_MOVES,
            ROTOR_POSITION_MOVES,
        )

        names = set(COMMANDS) | set(DISPENSES) | set(PRIMES)
        names |= set(RACK_MOVES) | set(ROTOR_POSITION_MOVES)
    except Exception:  # pragma: no cover - depends on the skill being present
        names = set(_PROG_FALLBACK)
    return tuple(sorted(names | set(_PROG_FALLBACK), key=len, reverse=True))


class ProgLexer(RegexLexer):
    """BlueWasher firmware programs: a command per line, then numeric arguments.

    ``# washer-run:`` is marked apart from an ordinary comment because it is not
    one: the interface service reads that header to decide how many washes and
    coverage checks a submitted program stands for.
    """

    name = "BlueWasher program"
    aliases = ["prog"]
    filenames = ["*.prog"]

    # Every rule consumes at least one character: a zero-width match would spin
    # RegexLexer forever.
    tokens = {
        "root": [
            (r"[^\S\n]+", TextToken),
            (r"\n", TextToken),
            (r"#[ \t]*washer-run:.*", Comment.Preproc),
            (r"#.*", Comment.Single),
            (words(_prog_commands(), suffix=r"\b"), Keyword, "args"),
            (r"\S+", Name),
        ],
        "args": [
            (r"\n", TextToken, "#pop"),
            (r"#.*", Comment.Single),
            (r"[-+]?\d+(\.\d+)?", Number),
            (r"<[^>]*>", Name.Attribute),       # <TODO: ...> placeholders
            (r"[^\S\n]+", TextToken),
            (r"\S+", Name),
        ],
    }


# ---------------------------------------------------------------------------- #
# Code
# ---------------------------------------------------------------------------- #
_NUMBERED = HtmlFormatter(cssclass="hl", linenos="table", lineanchors="L", anchorlinenos=False)
_PLAIN = HtmlFormatter(cssclass="hl", nowrap=False)

#: Suffix → pygments lexer name, where the filename alone is not enough or where
#: we want a specific one.
_LEXER_BY_SUFFIX = {
    ".prog": "prog",
    ".jsonl": "json",
    ".env": "ini",
    ".log": "text",
    ".txt": "text",
}


def _lexer_for(language: Optional[str], filename: Optional[str]):
    if language == "prog" or (filename or "").endswith(".prog"):
        return ProgLexer()
    if language:
        try:
            return get_lexer_by_name(language)
        except ClassNotFound:
            pass
    if filename:
        suffix = Path(filename).suffix.lower()
        if suffix in _LEXER_BY_SUFFIX:
            try:
                return get_lexer_by_name(_LEXER_BY_SUFFIX[suffix])
            except ClassNotFound:
                pass
        try:
            return get_lexer_for_filename(filename)
        except ClassNotFound:
            pass
    return None


def code_html(
    text: str,
    language: Optional[str] = None,
    filename: Optional[str] = None,
    line_numbers: bool = True,
) -> str:
    """``text`` as a highlighted block, or as an escaped one when no lexer fits."""
    text = text or ""
    lexer = _lexer_for(language, filename)
    if lexer is None:
        body = html.escape(text)
        return f'<div class="hl plain"><pre>{body}</pre></div>'
    formatter = _NUMBERED if line_numbers else _PLAIN
    return _pygments_highlight(text, lexer, formatter)


def text_html(text: str) -> str:
    """Plain text, escaped, kept as-is (tool output, logs, device responses)."""
    return f'<div class="hl plain"><pre>{html.escape(text or "")}</pre></div>'


# ---------------------------------------------------------------------------- #
# Notebooks
# ---------------------------------------------------------------------------- #
def _source(cell: dict) -> str:
    source = cell.get("source") or ""
    return "".join(source) if isinstance(source, list) else str(source)


def _output_text(output: dict) -> str:
    """One output of a notebook cell as plain text."""
    kind = output.get("output_type")
    if kind == "stream":
        text = output.get("text") or ""
        return "".join(text) if isinstance(text, list) else str(text)
    if kind == "error":
        return "\n".join(output.get("traceback") or [output.get("evalue", "")])
    data = output.get("data") or {}
    for mime in ("text/plain", "text/markdown"):
        if mime in data:
            value = data[mime]
            return "".join(value) if isinstance(value, list) else str(value)
    if any(mime.startswith("image/") for mime in data):
        return "(image output)"
    return ""


def notebook_cells(notebook: dict) -> list[dict[str, Any]]:
    """A notebook as render-ready cells: Markdown rendered, code highlighted.

    The work log is the conversation's own notebook, so this is the view of a
    run's hidden work — the reason the GUI renders cells rather than the
    percent-format text the agent reads.
    """
    cells: list[dict[str, Any]] = []
    for cell in notebook.get("cells") or []:
        kind = cell.get("cell_type")
        source = _source(cell)
        if kind == "markdown":
            cells.append({"type": "markdown", "html": markdown_html(source)})
            continue
        outputs = "\n".join(filter(None, (_output_text(o) for o in cell.get("outputs") or [])))
        cells.append(
            {
                "type": "code",
                "html": code_html(source, language="python", line_numbers=False),
                "output": outputs.strip(),
            }
        )
    return cells


# ---------------------------------------------------------------------------- #
# Tabular data
# ---------------------------------------------------------------------------- #
CSV_ROW_LIMIT = 500


def csv_table(text: str, delimiter: Optional[str] = None) -> dict[str, Any]:
    """A delimited file as a header plus rows, capped at ``CSV_ROW_LIMIT``."""
    sample = text[:8192]
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header, body = (rows[0], rows[1:]) if rows else ([], [])
    return {
        "header": header,
        "rows": body[:CSV_ROW_LIMIT],
        "total_rows": len(body),
        "truncated": len(body) > CSV_ROW_LIMIT,
        "delimiter": delimiter,
    }


def jsonl_rows(text: str) -> list[str]:
    """JSON Lines, one pretty-printed record per entry (the submission journal)."""
    out: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.dumps(json.loads(line), indent=2, ensure_ascii=False))
        except json.JSONDecodeError:
            out.append(line)
    return out


# ---------------------------------------------------------------------------- #
# Graph stages
# ---------------------------------------------------------------------------- #
#: Node name → what the page calls it. The terminal app has the same table with
#: emoji in ``app/cli.py`` (STAGE_META); a new node needs a line in both, or it
#: shows up as the generic label below. The older names are the two-agent
#: system's, kept so its conversations still read correctly.
STAGE_LABELS = {
    "lab": "Otto",
    "lab_platform": "Lab platform",
    "research": "Research",
    "protocol": "Protocol",
    "protocol_design": "Protocol design",
    "report": "Report",
    "human": "You",
}


def stage_label(name: Optional[str]) -> str:
    """Live events name the node (``lab``), replayed ones the agent (``lab_agent``)."""
    key = (name or "").removesuffix("_agent")
    return STAGE_LABELS.get(key, "Agent")


# ---------------------------------------------------------------------------- #
# Tool calls
# ---------------------------------------------------------------------------- #
def truncate(text: str, limit: int) -> str:
    text = (text or "").replace("\n", " ⏎ ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def summarize_args(name: Optional[str], args: dict) -> str:
    """A one-line preview of a tool call, as the terminal app shows it.

    Deliberately the same rule as ``app/cli.py:_summarize_args`` so the
    two front ends describe the same call the same way.
    """
    args = args or {}
    if name == "python_executor" and "code" in args:
        code = str(args["code"]).strip()
        first = next((line for line in code.splitlines() if line.strip()), "")
        more = " …" if len(code.splitlines()) > 1 else ""
        return truncate(first, 70) + more
    if name == "read_file" and "file_path" in args:
        return truncate(str(args["file_path"]), 70)
    if not args:
        return ""
    return truncate(", ".join(f"{k}={truncate(str(v), 30)}" for k, v in args.items()), 70)


def tool_call_html(name: Optional[str], args: dict) -> Optional[str]:
    """The body of a tool call: the code it would run, or its arguments.

    ``None`` when there is nothing worth unfolding (a call with no arguments).
    """
    args = args or {}
    if name == "python_executor" and "code" in args:
        return code_html(str(args["code"]).rstrip(), language="python")
    if not args:
        return None
    rows = "".join(
        f"<tr><th>{html.escape(str(key))}</th>"
        f"<td><pre>{html.escape(str(value))}</pre></td></tr>"
        for key, value in args.items()
    )
    return f'<table class="args">{rows}</table>'
