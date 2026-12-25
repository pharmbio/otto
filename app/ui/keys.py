"""Raw-terminal key decoding and the Otto input line editor.

Two problems the previous implementation had, both of which the user hits
within a minute of normal typing:

* **Escape sequences were assumed to be three bytes.** ``ESC`` + exactly two
  more bytes covers the arrows, but not the ``~``-terminated family — Delete
  (``\\x1b[3~``), Home (``\\x1b[1~``), End (``\\x1b[4~``), PageUp/PageDown — nor
  modified keys like ctrl+→ (``\\x1b[1;5C``). The trailing bytes were left in
  the buffer and arrived on the next read as printable text, so pressing
  Delete typed a stray ``~``. Here a sequence is read to its real terminator.

* **Every newline submitted.** Pasting a multi-line protocol fired the first
  line as a request and ran the remaining lines as separate turns. The editor
  now understands bracketed paste and holds a genuinely multi-line buffer;
  ``enter`` submits, ``ctrl+j`` / ``alt+enter`` insert a newline.

The renderer hard-wraps every row itself and joins rows with ``\\r\\n`` rather
than letting the terminal wrap. That costs one column and removes the entire
class of deferred-wrap glitches that make an edited, wrapped line duplicate
itself on screen.
"""

from __future__ import annotations

import os
import select
import sys
from typing import Callable, Optional, Sequence, Union

try:  # Raw-terminal key reading is POSIX-only; degrade gracefully elsewhere.
    import termios
    import tty

    RAW_OK = True
except ImportError:  # pragma: no cover - non-POSIX platforms
    RAW_OK = False

# Bracketed paste: the terminal brackets pasted text so it can be told apart
# from typing. Without this a pasted newline is indistinguishable from enter.
PASTE_ON = "\x1b[?2004h"
PASTE_OFF = "\x1b[?2004l"
PASTE_START = "\x1b[200~"
PASTE_END = "\x1b[201~"


class Signal:
    """A non-text outcome from the editor (ctrl+c, EOF)."""

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<{self.name}>"


INTERRUPT = Signal("interrupt")
EOF = Signal("eof")

Result = Union[str, Signal]


# --------------------------------------------------------------------------- #
# Key decoding
# --------------------------------------------------------------------------- #
def _readable(fd: int, timeout: float) -> bool:
    ready, _, _ = select.select([fd], [], [], timeout)
    return bool(ready)


def _decode_key(read_bytes, readable, esc_timeout: float = 0.05) -> str:
    """Decode one keypress from a byte source.

    ``read_bytes(n)`` returns up to ``n`` bytes (blocking for at least one) and
    ``readable(timeout)`` says whether more are available. Splitting the
    decoder from the file descriptor is what lets :class:`KeySource` replay
    bytes that were typed before the terminal changed modes.

    Returns ``""`` on EOF. Escape sequences come back whole: ``\x1b[A``,
    ``\x1b[3~``, ``\x1b[1;5C``, ``\x1bOH``, ``\x1b`` (a lone escape) or
    ``\x1b<char>`` for alt-combinations.
    """
    first = read_bytes(1)
    if not first:
        return ""
    byte = first[0]

    if byte == 0x1B:
        if not readable(esc_timeout):
            return "\x1b"  # a real, lone escape keypress
        second = read_bytes(1)
        if not second:
            return "\x1b"
        if second == b"[":
            return "\x1b[" + _read_csi(read_bytes, readable, esc_timeout)
        if second == b"O":  # SS3: one more byte (application-mode arrows)
            tail = read_bytes(1) if readable(esc_timeout) else b""
            return "\x1bO" + tail.decode("utf-8", "ignore")
        return "\x1b" + second.decode("utf-8", "ignore")  # alt+<key>

    if byte < 0x80:
        return chr(byte)

    # UTF-8 lead byte: pull the matching continuation bytes so accented and
    # non-ASCII characters survive raw mode.
    if byte >= 0xF0:
        extra = 3
    elif byte >= 0xE0:
        extra = 2
    elif byte >= 0xC0:
        extra = 1
    else:
        extra = 0
    rest = read_bytes(extra) if extra else b""
    return (first + rest).decode("utf-8", "ignore")


def _read_csi(read_bytes, readable, timeout: float) -> str:
    """Read a CSI body: parameter/intermediate bytes up to a final byte.

    Per ECMA-48 a CSI sequence is ``ESC [`` followed by parameter bytes
    (``0x30``-``0x3F``), intermediate bytes (``0x20``-``0x2F``) and exactly one
    final byte (``0x40``-``0x7E``). Reading to the final byte is what stops
    ``\x1b[3~`` from leaking a ``~`` into the input.
    """
    out = []
    while len(out) < 32:  # a sane bound; no real key sequence is this long
        if not readable(timeout):
            break
        chunk = read_bytes(1)
        if not chunk:
            break
        char = chunk.decode("latin-1")
        out.append(char)
        if 0x40 <= ord(char) <= 0x7E:  # final byte
            break
    return "".join(out)


def read_key(fd: int, esc_timeout: float = 0.05) -> str:
    """Decode one keypress straight from ``fd``."""
    return _decode_key(
        lambda n: os.read(fd, n), lambda t: _readable(fd, t), esc_timeout
    )


class KeySource:
    """A key stream over a file descriptor, with pushback.

    The pushback exists for one specific moment: whatever the user typed
    *while the agent was working* is already sitting in the terminal's buffer,
    and it was received under the terminal's normal settings — where ``ICRNL``
    turned their enter into ``\n``. The editor runs with ``ICRNL`` off, where
    ``\n`` means "insert a newline". Replaying those bytes through
    :meth:`adopt_pending` translates them back, so a request typed ahead of the
    prompt is sent rather than silently left dangling on the input line.
    """

    def __init__(self, fd: int) -> None:
        self.fd = fd
        self._buf = bytearray()

    def adopt_pending(self, translate_newlines: bool) -> None:
        """Take everything already buffered, re-interpreting enter if needed."""
        pending = bytearray()
        while _readable(self.fd, 0):
            try:
                chunk = os.read(self.fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            pending += chunk
        if translate_newlines:
            pending = bytearray(bytes(pending).replace(b"\n", b"\r"))
        self._buf += pending

    def _read(self, n: int) -> bytes:
        if n <= 0:
            return b""
        if self._buf:
            take = bytes(self._buf[:n])
            del self._buf[: len(take)]
            if len(take) < n:
                take += os.read(self.fd, n - len(take))
            return take
        return os.read(self.fd, n)

    def _readable(self, timeout: float) -> bool:
        return bool(self._buf) or _readable(self.fd, timeout)

    def read_key(self) -> str:
        return _decode_key(self._read, self._readable)

    def read_paste(self, timeout: float = 0.5) -> str:
        """Slurp a bracketed-paste payload up to (and discarding) the end marker."""
        buf = ""
        while PASTE_END not in buf:
            if not self._readable(timeout):
                break
            chunk = self._read(1)
            if not chunk:
                break
            buf += chunk.decode("utf-8", "ignore")
        return buf.split(PASTE_END)[0]


# Key aliases, so the editor body reads as intent rather than as byte soup.
LEFT = ("\x1b[D", "\x1bOD")
RIGHT = ("\x1b[C", "\x1bOC")
UP = ("\x1b[A", "\x1bOA")
DOWN = ("\x1b[B", "\x1bOB")
HOME = ("\x1b[H", "\x1bOH", "\x1b[1~", "\x1b[7~")
END = ("\x1b[F", "\x1bOF", "\x1b[4~", "\x1b[8~")
DELETE = ("\x1b[3~",)
BACKSPACE = ("\x7f", "\x08")
WORD_LEFT = ("\x1b[1;5D", "\x1b[1;3D", "\x1bb", "\x1b\x1b[D")
WORD_RIGHT = ("\x1b[1;5C", "\x1b[1;3C", "\x1bf", "\x1b\x1b[C")
ALT_ENTER = ("\x1b\r", "\x1b\n")  # always inserts a newline


def enter_editor_mode(fd: int) -> bool:
    """Put ``fd`` in editor mode: cbreak, no CR→NL rewrite, no ctrl+c signal.

    ``ICRNL`` is on by default and ``tty.setcbreak`` leaves it alone, so enter
    (``\r``) reaches the program as ``\n`` — indistinguishable from ctrl+j.
    Clearing it is what lets enter mean "send" while ctrl+j means "newline".

    Returns whether the two are actually distinguishable afterwards; when the
    terminal refuses, the caller must keep treating ``\n`` as enter or the user
    would be unable to submit anything at all.

    ``IXON`` goes too: a stray ctrl+s at the prompt otherwise stops the
    terminal dead, which reads as a crash and is undone by a key almost nobody
    knows (ctrl+q).

    ``IEXTEN`` is cleared because on BSD/macOS ``VDISCARD`` defaults to ctrl+O:
    with extended processing on, the line discipline eats that keypress to
    toggle output-discarding and the program never sees it. That is why the
    ctrl+o verbosity toggle — advertised in ``/help`` and in every truncated
    tool result — silently did nothing on macOS.

    ``ISIG`` is cleared as well, so ctrl+c arrives here as a plain ``\x03``
    byte the editor can act on — clearing the line rather than felling the
    session. ``tty.setcbreak`` leaves ``ISIG`` set, which is why ctrl+c used to
    raise ``KeyboardInterrupt`` all the way out of the chat loop and quit the
    app. Only the prompt runs in this mode: while the agent is working the
    terminal is back in its normal mode, so ctrl+c *there* is still a real
    SIGINT and still interrupts the turn.

    Uses ``TCSANOW`` rather than ``tty.setcbreak``'s default ``TCSAFLUSH``:
    flushing throws away whatever the user typed while the agent was still
    working, so a request typed ahead of the prompt would vanish. ``TCSADRAIN``
    would preserve it too but blocks until pending output has been transmitted,
    which never completes if the terminal is stopped (ctrl+s) — a hang with no
    way out. (The approval prompt and the pickers deliberately keep the
    flushing behaviour: there a stray buffered keypress must not answer the
    question for you.)
    """
    tty.setcbreak(fd, termios.TCSANOW)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] &= ~termios.ICRNL          # keep enter distinct from ctrl+j
        attrs[0] &= ~termios.IXON           # ctrl+s must not freeze the prompt
        attrs[3] &= ~termios.ISIG           # deliver ctrl+c as a byte, not SIGINT
        attrs[3] &= ~termios.IEXTEN         # ctrl+o is VDISCARD on macOS otherwise
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        return not (termios.tcgetattr(fd)[0] & termios.ICRNL)
    except (termios.error, OSError):  # pragma: no cover - exotic terminals
        return False


# --------------------------------------------------------------------------- #
# Screen layout
# --------------------------------------------------------------------------- #
class Block:
    """A rendered input block: hard-wrapped rows plus the cursor's row/column."""

    def __init__(self, rows: list[str], cursor_row: int, cursor_col: int) -> None:
        self.rows = rows
        self.cursor_row = cursor_row
        self.cursor_col = cursor_col


def layout(
    text: str,
    pos: int,
    cols: int,
    prompt: str,
    continuation: str,
    extra_rows: Sequence[str] = (),
) -> Block:
    """Hard-wrap ``text`` into terminal rows and locate the cursor.

    ``prompt`` prefixes the first row, ``continuation`` every row after it, so
    a multi-line request stays visually aligned. ``extra_rows`` are appended
    below the input (the slash-command menu) and never hold the cursor.

    One column is deliberately left unused on each row: it keeps the cursor
    from ever needing to sit in column ``cols``, which is where terminals
    disagree about whether the line has wrapped yet.
    """
    cols = max(cols, 8)
    plain_prompt = _visible(prompt)
    plain_cont = _visible(continuation)
    width = max(len(plain_prompt), len(plain_cont))

    rows: list[str] = []
    cursor_row = 0
    cursor_col = width
    consumed = 0

    for index, line in enumerate(text.split("\n")):
        prefix = prompt if index == 0 else continuation
        pad = " " * (width - (len(plain_prompt) if index == 0 else len(plain_cont)))
        avail = max(cols - width - 1, 8)
        chunks = [line[i : i + avail] for i in range(0, len(line), avail)] or [""]
        for chunk_index, chunk in enumerate(chunks):
            head = (prefix + pad) if chunk_index == 0 else " " * width
            rows.append(head + chunk)
        # Where does the cursor fall inside this logical line?
        start, end = consumed, consumed + len(line)
        if start <= pos <= end:
            offset = pos - start
            chunk_index = min(offset // avail, len(chunks) - 1)
            cursor_row = len(rows) - len(chunks) + chunk_index
            cursor_col = width + (offset - chunk_index * avail)
        consumed = end + 1  # +1 for the "\n" we split on

    rows.extend(extra_rows)
    return Block(rows, cursor_row, min(cursor_col, cols - 1))


def _visible(text: str) -> str:
    """Strip ANSI SGR codes so a coloured prompt reports its printed width."""
    out = []
    i = 0
    while i < len(text):
        if text[i] == "\x1b":
            while i < len(text) and text[i] not in "mK":
                i += 1
            i += 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def repaint(block: Block, prev_rows: int, prev_cursor_row: int) -> str:
    """ANSI to erase the previous block and draw ``block`` in its place.

    Rows are emitted with explicit ``\\r\\n`` separators; nothing relies on the
    terminal's own wrapping, so redrawing an edited multi-row input can never
    leave a duplicated row behind.
    """
    seq: list[str] = []
    # Walk down to the last row of the old block, then clear upward.
    below = max(prev_rows - 1 - prev_cursor_row, 0)
    if below:
        seq.append(f"\x1b[{below}B")
    for _ in range(max(prev_rows - 1, 0)):
        seq.append("\r\x1b[2K\x1b[1A")
    seq.append("\r\x1b[2K")
    # Draw.
    seq.append("\r\n".join(block.rows))
    # Park the cursor.
    up = len(block.rows) - 1 - block.cursor_row
    if up:
        seq.append(f"\x1b[{up}A")
    seq.append("\r")
    if block.cursor_col:
        seq.append(f"\x1b[{block.cursor_col}C")
    return "".join(seq)


# --------------------------------------------------------------------------- #
# The editor
# --------------------------------------------------------------------------- #
_WORD = str.isalnum


class LineEditor:
    """A small raw-mode line editor with history, completion and paste.

    Supports emacs-style motion (ctrl+a/e/k/u/w, word jumps), ↑/↓ history that
    turns into cursor movement once the buffer is multi-line, bracketed paste,
    a live slash-command menu, and a ctrl+o hook for the caller.
    """

    def __init__(
        self,
        *,
        width: Callable[[], int],
        history: list[str],
        commands: Sequence[tuple[str, str]] = (),
        on_toggle_expand: Optional[Callable[[], None]] = None,
        prompt: str = "\x1b[1;32m› \x1b[0m",
        continuation: str = "\x1b[90m· \x1b[0m",
        menu_limit: int = 6,
    ) -> None:
        self.width = width
        self.history = history
        self.commands = list(commands)
        self.on_toggle_expand = on_toggle_expand
        self.prompt = prompt
        self.continuation = continuation
        self.menu_limit = menu_limit

    # ---------------------------- completion --------------------------- #
    def _matches(self, text: str) -> list[tuple[str, str]]:
        """Commands matching a partial ``/word`` at the start of the buffer."""
        if not text.startswith("/") or " " in text or "\n" in text:
            return []
        return [c for c in self.commands if c[0].startswith(text.lower())]

    def _menu_rows(self, matches: list[tuple[str, str]], selected: int) -> list[str]:
        if not matches:
            return []
        shown = matches[: self.menu_limit]
        pad = max(len(name) for name, _ in shown)
        rows = []
        for index, (name, desc) in enumerate(shown):
            if index == selected:
                rows.append(f"\x1b[1;30;48;2;217;119;87m ▸ {name:<{pad}}  {desc} \x1b[0m")
            else:
                rows.append(f"\x1b[90m   {name:<{pad}}  {desc}\x1b[0m")
        if len(matches) > len(shown):
            rows.append(f"\x1b[90m   … {len(matches) - len(shown)} more\x1b[0m")
        return rows

    # ------------------------------ reading ---------------------------- #
    def read(self) -> Result:
        """Read one submission. Returns the text, ``INTERRUPT`` or ``EOF``."""
        fd = sys.stdin.fileno()
        old_attrs = termios.tcgetattr(fd)
        buf = ""
        pos = 0
        hist_index = len(self.history)
        stash = ""
        menu_selected = 0
        menu_open = True
        prev_rows, prev_cursor_row = 1, 0

        def draw() -> None:
            nonlocal prev_rows, prev_cursor_row
            matches = self._matches(buf) if menu_open else []
            extra = self._menu_rows(matches, min(menu_selected, max(len(matches) - 1, 0)))
            block = layout(
                buf, pos, self.width(), self.prompt, self.continuation, extra
            )
            sys.stdout.write(repaint(block, prev_rows, prev_cursor_row))
            sys.stdout.flush()
            prev_rows, prev_cursor_row = len(block.rows), block.cursor_row

        def finish() -> None:
            """Park the cursor below the block so printed output starts clean."""
            nonlocal prev_rows, prev_cursor_row, menu_open, pos
            menu_open = False
            pos = len(buf)
            draw()
            sys.stdout.write("\r\n")
            sys.stdout.flush()

        sys.stdout.write("\n")  # blank line before the prompt
        try:
            crlf_distinct = enter_editor_mode(fd)
            submit_keys = ("\r",) if crlf_distinct else ("\r", "\n")
            newline_keys = ALT_ENTER + (("\n",) if crlf_distinct else ())
            source = KeySource(fd)
            source.adopt_pending(translate_newlines=crlf_distinct)
            sys.stdout.write(PASTE_ON)
            draw()
            while True:
                key = source.read_key()
                matches = self._matches(buf) if menu_open else []

                if key == "":                                   # closed stdin
                    finish()
                    return EOF
                if key == PASTE_START:
                    pasted = source.read_paste().replace("\r\n", "\n").replace("\r", "\n")
                    buf = buf[:pos] + pasted + buf[pos:]
                    pos += len(pasted)
                    draw()
                    continue
                if key in submit_keys:                          # enter
                    # An open menu with a partial word completes first; a second
                    # enter (now an exact match) submits.
                    if matches and buf.lower() != matches[min(menu_selected, len(matches) - 1)][0]:
                        buf = matches[min(menu_selected, len(matches) - 1)][0]
                        pos = len(buf)
                        menu_selected = 0
                        draw()
                        continue
                    finish()
                    return buf
                if key in newline_keys:                         # ctrl+j / alt+enter
                    buf = buf[:pos] + "\n" + buf[pos:]
                    pos += 1
                    draw()
                    continue
                if key == "\t":                                 # tab completes
                    if matches:
                        buf = matches[min(menu_selected, len(matches) - 1)][0]
                        pos = len(buf)
                        menu_selected = 0
                    draw()
                    continue
                if key == "\x03":                               # ctrl+c
                    if buf:
                        # Abandon the line, the way bash does — the user wants
                        # to start over, not to be asked about quitting.
                        buf, pos = "", 0
                        menu_open = True
                        menu_selected = 0
                        draw()
                        continue
                    finish()
                    return INTERRUPT
                if key == "\x04":                               # ctrl+d
                    if not buf:
                        finish()
                        return EOF
                    if pos < len(buf):                          # ...else delete
                        buf = buf[:pos] + buf[pos + 1 :]
                        draw()
                    continue
                if key == "\x0f":                               # ctrl+o
                    termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
                    sys.stdout.write(PASTE_OFF)
                    pos_save = pos
                    pos = len(buf)
                    draw()
                    sys.stdout.write("\r\n")
                    sys.stdout.flush()
                    if self.on_toggle_expand:
                        self.on_toggle_expand()
                    enter_editor_mode(fd)
                    source.adopt_pending(translate_newlines=crlf_distinct)
                    sys.stdout.write(PASTE_ON)
                    prev_rows, prev_cursor_row = 1, 0           # screen re-rendered
                    pos = pos_save
                    draw()
                    continue
                if key == "\x1b":                               # esc closes the menu
                    menu_open = False
                    draw()
                    continue
                if key in BACKSPACE:
                    if pos > 0:
                        buf = buf[: pos - 1] + buf[pos:]
                        pos -= 1
                        menu_open = True
                        draw()
                    continue
                if key in DELETE:
                    if pos < len(buf):
                        buf = buf[:pos] + buf[pos + 1 :]
                        draw()
                    continue
                if key in LEFT:
                    pos = max(pos - 1, 0)
                    draw()
                    continue
                if key in RIGHT:
                    pos = min(pos + 1, len(buf))
                    draw()
                    continue
                if key in WORD_LEFT:
                    pos = _word_left(buf, pos)
                    draw()
                    continue
                if key in WORD_RIGHT:
                    pos = _word_right(buf, pos)
                    draw()
                    continue
                if key in UP:
                    if matches:                                 # menu selection
                        menu_selected = (menu_selected - 1) % min(len(matches), self.menu_limit)
                    elif "\n" in buf:                           # move a line up
                        pos = _line_move(buf, pos, -1)
                    elif self.history and hist_index > 0:
                        if hist_index == len(self.history):
                            stash = buf
                        hist_index -= 1
                        buf = self.history[hist_index]
                        pos = len(buf)
                    draw()
                    continue
                if key in DOWN:
                    if matches:
                        menu_selected = (menu_selected + 1) % min(len(matches), self.menu_limit)
                    elif "\n" in buf:
                        pos = _line_move(buf, pos, 1)
                    elif self.history and hist_index < len(self.history):
                        hist_index += 1
                        buf = self.history[hist_index] if hist_index < len(self.history) else stash
                        pos = len(buf)
                    draw()
                    continue
                if key in HOME or key == "\x01":                # home / ctrl+a
                    pos = buf.rfind("\n", 0, pos) + 1
                    draw()
                    continue
                if key in END or key == "\x05":                 # end / ctrl+e
                    nxt = buf.find("\n", pos)
                    pos = len(buf) if nxt == -1 else nxt
                    draw()
                    continue
                if key == "\x0b":                               # ctrl+k kill to end
                    nxt = buf.find("\n", pos)
                    cut = len(buf) if nxt == -1 else nxt
                    buf = buf[:pos] + buf[cut:]
                    draw()
                    continue
                if key == "\x15":                               # ctrl+u kill to start
                    start = buf.rfind("\n", 0, pos) + 1
                    buf = buf[:start] + buf[pos:]
                    pos = start
                    draw()
                    continue
                if key == "\x17":                               # ctrl+w kill word back
                    start = _word_left(buf, pos)
                    buf = buf[:start] + buf[pos:]
                    pos = start
                    menu_open = True
                    draw()
                    continue
                if key.startswith("\x1b"):                      # other escapes: ignore
                    continue
                if len(key) == 1 and ord(key) < 0x20:           # other control chars
                    continue
                buf = buf[:pos] + key + buf[pos:]
                pos += len(key)
                menu_open = True
                menu_selected = 0
                draw()
        except KeyboardInterrupt:
            # A SIGINT that got through anyway (a terminal that refuses to give
            # up ISIG, or a signal from another process). Same outcome as \x03.
            finish()
            return INTERRUPT
        finally:
            sys.stdout.write(PASTE_OFF)
            sys.stdout.flush()
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)


def _word_left(text: str, pos: int) -> int:
    while pos > 0 and not _WORD(text[pos - 1]):
        pos -= 1
    while pos > 0 and _WORD(text[pos - 1]):
        pos -= 1
    return pos


def _word_right(text: str, pos: int) -> int:
    length = len(text)
    while pos < length and not _WORD(text[pos]):
        pos += 1
    while pos < length and _WORD(text[pos]):
        pos += 1
    return pos


def _line_move(text: str, pos: int, delta: int) -> int:
    """Move the cursor one logical line up/down, keeping the column."""
    start = text.rfind("\n", 0, pos) + 1
    col = pos - start
    if delta < 0:
        if start == 0:
            return 0
        prev_start = text.rfind("\n", 0, start - 1) + 1
        return min(prev_start + col, start - 1)
    nxt = text.find("\n", pos)
    if nxt == -1:
        return len(text)
    line_end = text.find("\n", nxt + 1)
    line_end = len(text) if line_end == -1 else line_end
    return min(nxt + 1 + col, line_end)
