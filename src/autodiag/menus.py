"""Arrow-key menus for `go`'s questions with a fixed list of options (ticket 37), on termios alone.

Up and down move, Enter picks the highlighted option, and typing an option's number or letter then Enter works as
it does without a menu. `pick` returns the answer the person would have typed, so the caller checks a menu's answer
and a typed one with the same code. Typed text is returned as typed, whether or not it names an option.

Used only when `usable()`: a styled run (`term.active()`, so not `--plain`, NO_COLOR, TERM=dumb or a pipe) with
stdin a terminal and termios there (not Windows). Anything else gets the typed prompt. A confirm that needs a typed
"yes" never comes here.

Ctrl-C and end of input (Ctrl-D with nothing typed) raise KeyboardInterrupt and EOFError as input() does. The
terminal settings are put back however `pick` ends. The cursor is never hidden, so there is nothing else to undo."""

from __future__ import annotations

import codecs
import contextlib
import dataclasses
import os
import select
import signal
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator, Sequence
from typing import Any

from autodiag import term

try:
    import termios
except ImportError:  # Windows: typed answers
    termios = None  # type: ignore[assignment]

HINT = "Arrows and Enter, or type your choice: "
MIN_ROWS, MIN_COLS = 6, 20  # a smaller window gets the typed prompt
ESC_WAIT_S = 1.0  # an escape sequence's bytes may arrive apart (a slow link); after this a lone ESC was the Esc key
POLL_S = 0.25  # how often a waiting menu looks for a resized window or a return from Ctrl-Z


@dataclasses.dataclass(frozen=True)
class Option:
    """One line of a menu. `answer`: what it returns, and what a person types for it ("" is a bare Enter)."""

    answer: str
    label: str
    also: tuple[str, ...] = ()  # other typed answers that mean this option, like `yes`

    @property
    def line(self) -> str:
        if not self.answer:
            return self.label
        return f"{self.answer}{'.' if self.answer.isalnum() else ''} {self.label}"


def _size() -> tuple[int, int] | None:
    """The window's (columns, rows). None if stdout has no window or it reports no size."""
    try:
        cols, rows = os.get_terminal_size(sys.stdout.fileno())
    except (OSError, ValueError, AttributeError):
        return None
    return (cols, rows) if cols > 0 and rows > 0 else None


def usable() -> bool:
    """Whether a menu can be drawn and read here. False means: ask for a typed answer."""
    if termios is None or not term.active() or os.environ.get("TERM", "") in ("", "dumb", "unknown"):
        return False
    try:
        fd = sys.stdin.fileno()
        if not (os.isatty(fd) and os.isatty(sys.stdout.fileno())):
            return False
        termios.tcgetattr(fd)
    except (OSError, ValueError, AttributeError, termios.error):
        return False
    size = _size()
    return size is not None and size[0] >= MIN_COLS and size[1] >= MIN_ROWS


# ---- keys ----


class _Keys:
    """Bytes in, key names out: `up`, `down`, `enter`, `back`, `clear`, `word`, `eof`, or a printed character."""

    CONTROL = {
        "\r": "enter",
        "\n": "enter",
        "\x7f": "back",
        "\x08": "back",
        "\x15": "clear",
        "\x17": "word",
        "\x04": "eof",
        "\t": " ",
    }

    def __init__(self) -> None:
        self.decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        self.seq = ""  # an escape sequence so far
        self.at = 0.0  # when its last byte came

    def feed(self, byte: bytes) -> str | None:
        """The key this byte completes, or None."""
        ch = self.decoder.decode(byte)
        if not ch:
            return None
        now = time.monotonic()
        if self.seq and now - self.at > ESC_WAIT_S:
            self.seq = ""
        self.at = now
        if ch == "\x1b":
            self.seq = ch
            return None
        if self.seq == "\x1b":
            if ch in "[O":
                self.seq += ch
                return None
            self.seq = ""  # the Esc key, then an ordinary one
        elif self.seq:
            if ch < " ":  # not part of any sequence: a control key such as Enter still counts
                self.seq = ""
            elif self.seq == "\x1b[" and ch == "[":  # a Linux text console's F1 to F5: ESC [ [ A
                self.seq += ch
                return None
            elif not "@" <= ch <= "~":  # parameters, as in ESC [ 1 ; 5 A
                self.seq += ch
                return None
            else:
                function_key, self.seq = self.seq == "\x1b[[", ""
                return None if function_key else {"A": "up", "B": "down"}.get(ch)
        if ch in self.CONTROL:
            return self.CONTROL[ch]
        return None if unicodedata.category(ch) == "Cc" else ch  # Cc: control characters


# ---- the terminal ----


def _ready(fd: int, wait: float = 0) -> bool:
    return bool(select.select([fd], [], [], wait)[0])


def _set(fd: int, mode: list[Any]) -> None:
    """Set the terminal, whatever arrives meanwhile: a Ctrl-C in the middle is raised only once it is set. A
    terminal that is gone (closed window) has nothing to restore."""
    late: KeyboardInterrupt | None = None
    while True:
        try:
            with contextlib.suppress(termios.error):
                termios.tcsetattr(fd, termios.TCSANOW, mode)
            break
        except KeyboardInterrupt as ex:
            late = ex
    if late is not None:
        raise late


@contextlib.contextmanager
def _keys_at_once(fd: int, resumed: list[bool]) -> Iterator[None]:
    """Keys come as they are pressed and aren't echoed. Ctrl-C and Ctrl-Z stay signals. After Ctrl-Z and `fg` the
    mode is set again and `resumed` gets an entry. The old settings come back on the way out, and before Ctrl-\\
    (which ends Python on the spot) takes effect."""
    old = termios.tcgetattr(fd)
    mode = termios.tcgetattr(fd)
    mode[3] &= ~(termios.ICANON | termios.ECHO)
    mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0

    def back(signum: int, frame: Any) -> None:
        _set(fd, mode)
        resumed.append(True)

    def end(signum: int, frame: Any) -> None:
        _set(fd, old)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    main = threading.current_thread() is threading.main_thread()
    before = signal.getsignal(signal.SIGCONT) if main else None
    ends = main and signal.getsignal(signal.SIGQUIT) == signal.SIG_DFL
    try:
        if main:
            signal.signal(signal.SIGCONT, back)
        if ends:
            signal.signal(signal.SIGQUIT, end)
        _set(fd, mode)
        yield
    finally:
        try:
            if ends:
                signal.signal(signal.SIGQUIT, signal.SIG_DFL)
            if main:
                signal.signal(signal.SIGCONT, before if before is not None else signal.SIG_DFL)
        finally:
            _set(fd, old)


# ---- the menu ----


class _Menu:
    def __init__(self, options: Sequence[Option], start: int, hint: str, free_text: bool) -> None:
        self.options, self.current, self.hint, self.free_text = options, start, hint, free_text
        self.typed = ""
        self.top = 0  # the first option on screen
        self.drawn: list[int] = []  # the width of each line on screen, to find the first one again
        self.size = _size() or (80, 24)

    def named(self) -> int | None:
        """The option the typed text names, if any."""
        text = self.typed.strip().lower()
        for i, opt in enumerate(self.options):
            if text and text in (opt.answer.lower(), *opt.also):
                return i
        return None

    def highlighted(self) -> int | None:
        """What Enter gives now: the typed text's option (None if it names none), else the current one."""
        return self.named() if self.typed else self.current

    def move(self, by: int) -> None:
        here = self.highlighted()
        if here is None and self.free_text:  # the text is the answer: an arrow must not throw it away
            return
        self.current = ((self.current if here is None else here) + by) % len(self.options)
        self.typed = ""

    def _wrapped(self, i: int, width: int) -> list[Any]:
        """Option i as Rich Text lines no wider than `width`, marked with `>` when highlighted."""
        from rich.text import Text

        on = i == self.highlighted()
        label = "".join(c for c in " ".join(self.options[i].line.split()) if c.isprintable())
        style = "autodiag.choice" if on else ""
        lines = Text(label, style=style).wrap(term.console(), width - 4)
        return [Text.assemble("  > " if on and not n else "    ", line) for n, line in enumerate(lines)]

    def lines(self) -> list[Any]:
        """The whole menu as Rich Text lines that fit the window: the options (scrolled when there are more than
        fit), then the hint with what is typed."""
        from rich.cells import chop_cells
        from rich.text import Text

        cols, rows = self.size
        width = max(cols - 1, 8)  # the last column stays empty, so the terminal never wraps a line itself
        tail = [Text(s, style="autodiag.prompt") for s in chop_cells(self.hint + self.typed, width)]
        tail = tail[-max(rows - 4, 1) :]
        blocks = [self._wrapped(i, width) for i in range(len(self.options))]
        room = max(rows - len(tail), 1)
        if sum(map(len, blocks)) <= room:
            return [line for block in blocks for line in block] + tail
        room = max(room - 2, 1)  # two lines say how many more there are
        here = self.highlighted()
        here = self.current if here is None else here

        def height(a: int, b: int) -> int:
            return sum(len(block) for block in blocks[a:b])

        self.top = min(self.top, here)
        while self.top < here and height(self.top, here + 1) > room:
            self.top += 1
        end = here + 1
        while end < len(blocks) and height(self.top, end + 1) <= room:
            end += 1
        while self.top > 0 and height(self.top - 1, end) <= room:
            self.top -= 1
        shown = [line for block in blocks[self.top : end] for line in block][:room]
        above, below = self.top, len(blocks) - end
        first = Text(f"    ({above} more above)" if above else "", style="autodiag.dim")
        last = Text(f"    ({below} more below)" if below else "", style="autodiag.dim")
        first.truncate(width)
        last.truncate(width)
        return [first, *shown, last, *tail]

    def _erase(self) -> str:
        """Back to the menu's first line, and clear from there down. Lines a narrower window has wrapped count as
        the rows they take now."""
        if not self.drawn:
            return ""
        cols = self.size[0]
        rows = sum(max(1, -(-w // cols)) for w in self.drawn)
        return "\r" + (f"\x1b[{rows - 1}A" if rows > 1 else "") + "\x1b[J"

    def _write(self, lines: list[Any], end: str) -> None:
        console = term.console()
        with console.capture() as cap:
            for i, line in enumerate(lines):
                console.print(line, end=end if i == len(lines) - 1 else "\n", soft_wrap=True)
        console.file.write(self._erase() + cap.get())
        console.file.flush()

    def draw(self) -> None:
        self.size = _size() or self.size
        lines = self.lines()
        self._write(lines, "")
        self.drawn = [line.cell_len for line in lines]

    def finish(self) -> str:
        """Replace the menu with the one line that was picked, and return the answer."""
        from rich.text import Text

        i = self.highlighted()
        answer = self.typed if self.typed else self.options[self.current].answer
        self.size = _size() or self.size
        shown = self.typed if i is None else self.options[i].line
        self._write([Text.assemble("  > ", (shown, "autodiag.prompt"))], "\n")
        return answer


def pick(
    options: Sequence[Option], start: int = 0, hint: str = HINT, early_enter: bool = True, free_text: bool = False
) -> str:
    """Show the menu with option `start` highlighted and return the answer: the picked option's, or the text typed.

    `early_enter=False`: an Enter pressed before the menu was on screen (left over from the step before) is
    dropped, for a question where a bare Enter was never an answer. Text typed ahead is kept.
    `free_text=True`: any text is an answer, so an arrow leaves typed text that names no option alone."""
    fd = sys.stdin.fileno()
    sys.stdout.flush()
    menu, keys, resumed = _Menu(options, start, hint, free_text), _Keys(), []
    with _keys_at_once(fd, resumed):
        early = _ready(fd)  # until what was typed before the menu came up has been read
        menu.draw()
        due = False  # a key has been read that isn't on screen yet
        while True:
            while not _ready(fd, POLL_S):
                early = False
                if resumed:  # the shell has written below the menu: draw a new one
                    resumed.clear()
                    menu.drawn = []
                    menu.draw()
                elif _size() not in (None, menu.size):
                    menu.draw()
            try:
                byte, was_early = os.read(fd, 1), early
            except OSError:  # Linux: the terminal is gone
                raise EOFError from None
            early = early and _ready(fd)
            if not byte:
                raise EOFError
            key = keys.feed(byte)
            if key == "enter":
                if menu.typed or early_enter or not was_early:
                    return menu.finish()
            elif key == "eof":
                if not menu.typed:
                    raise EOFError
            elif key in ("up", "down"):
                menu.move(-1 if key == "up" else 1)
            elif key == "back":
                menu.typed = menu.typed[:-1]
            elif key == "clear":
                menu.typed = ""
            elif key == "word":
                menu.typed = "".join(menu.typed.rstrip().rpartition(" ")[:2])
            elif key is not None and (menu.typed or not key.isspace()):  # a space first is nothing typed yet
                menu.typed += key
            # A paste is drawn once, at its end, even if that end is a key that does nothing: what is highlighted
            # must always be what Enter gives.
            due = due or key is not None
            if due and not _ready(fd):
                menu.draw()
                due = False
