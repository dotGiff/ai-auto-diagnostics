"""Colour and live progress on a terminal (ticket 30), with Rich.

Two output modes, picked once per run by `cli.py`:
- styled: stdout is a terminal, NO_COLOR is unset or empty, TERM isn't `dumb` and `--plain` wasn't given. Results,
  errors and `go`'s lines are drawn with Rich; long-running commands show a live panel instead of raw lines.
- plain: everything else. The exact text `contract.render_text` makes, as before; Rich is never imported.

`--json` is always plain and reads only `Result.data`. Styling never changes the words: a result without a `view`
prints the same characters as its plain text, only coloured. A `view` (a function returning a Rich renderable) is
used only here, so a command can hand over a table without touching its text or JSON.

Tests call `use(out, err)` with Consoles that write to a buffer (`force_terminal=True`, a fixed width).
"""

from __future__ import annotations

import collections
import contextlib
import functools
import os
import sys
import threading
import time
from collections.abc import Iterator
from typing import Any

# Rich styles by name; `autodiag.<name>` in the highlighter and in views.
STYLES = {
    "autodiag.heading": "bold magenta",
    "autodiag.label": "bold",
    "autodiag.code": "bold yellow",
    "autodiag.good": "green",
    "autodiag.bad": "bold red",
    "autodiag.warn": "yellow",
    "autodiag.command": "cyan",
    "autodiag.path": "blue",
    "autodiag.number": "cyan",
    "autodiag.dim": "dim",
    "autodiag.cause": "red",
    "autodiag.fix": "green",
    "autodiag.prompt": "bold cyan",
    "autodiag.tag": "bold magenta",
    "autodiag.choice": "bold cyan reverse",  # a menu's highlighted option (autodiag.menus)
}

# What the highlighter colours in plain result text. Order matters: a later match restyles an earlier one.
PATTERNS = (
    r"(?P<number>(?<![\w.-])[-+]?\d+(?:\.\d+)?\s?(?:V|mV|A|°C|°F|kPa|Pa|rpm|RPM|%|km/h|kph|mph|g/s|ms|s|Hz|°)(?!\w))",
    r"(?P<code>\b[PBCU][0-3][0-9A-F]{3}\b)",
    r"(?<!not )(?<!Not )(?<!n't )(?<!never )(?<!no )(?<!No )(?<!none )"
    r"(?P<good>\b(?:complete|ready|PASS(?:ED)?|[Pp]assed|OK|ok|none(?! complete)(?![^\n]*more may be missing)|"
    r"done|good|Good|GO|ran|saved|Saved|healthy)\b)",
    r"(?P<warn>\b(?:[Pp]ending|WARN(?:ING)?|[Ww]arn(?:ing)?|WATCH|[Ww]atch|[Ss]kipped|[Ss]tale|unknown|n/a|\?)\b)",
    r"(?P<bad>\b(?:[Ii]ncomplete|INCOMPLETE|NOT READY|[Nn]ot ready|[Nn]ot complete|FAIL(?:ED)?|[Ff]ail(?:ed|s)?|"
    r"[Rr]efused|[Ee]rror|STOP|NO.GO|[Ss]topped|[Bb]ad|[Mm]isfire)\b)",
    r"(?P<path>(?:<HOME>|~|\.{0,2}/)[^\s`'\"]*\.(?:md|json|csv|svg|html|txt|toml|jpg|png))",
    r"(?P<command>`[^`\n]+`)",
    r"(?P<good>✓)|(?P<bad>✕)|(?P<warn>(?<!\w)[!?](?=\d| ))",
    r"(?:(?<=Grade now: )|(?<=Grade: )|(?<=grade ))(?:(?P<good>[AB])|(?P<warn>C)|(?P<bad>[DF]))\b",
    r"(?:(?<=MIL \(check engine light\): )(?P<bad>ON)\b)",
    r"(?P<tag>\[(?:ask|run|car|pause|when|choose|show|agent)\])",
)

_state: dict[str, Any] = {"on": False, "forced": False, "out": None, "err": None, "title": "autodiag"}


def wants_style(plain: bool, stream: Any = None) -> bool:
    """Whether to style: `stream` (stdout) is a terminal, and neither `--plain`, NO_COLOR nor TERM=dumb says no."""
    if plain or os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    if _state["forced"]:  # Consoles set by `use` (tests) stand for a terminal
        return True
    isatty = getattr(sys.stdout if stream is None else stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except ValueError:  # a closed stream
        return False


def start(on: bool, title: str = "autodiag") -> None:
    """Pick the mode for this run. Consoles set by `use` are kept."""
    _state["on"] = on
    _state["title"] = title


def stop() -> None:
    """The run is over: back to plain. Consoles set by `use` stay until `reset`; others are dropped, so the next
    run in this process looks at its own streams."""
    _state.update(on=False, title="autodiag")
    if not _state["forced"]:
        _state.update(out=None, err=None)


def reset() -> None:
    """Forget the Consoles too (tests)."""
    _state.update(on=False, forced=False, out=None, err=None, title="autodiag")


def active() -> bool:
    return bool(_state["on"])


def use(out: Any, err: Any = None) -> None:
    """Tests: draw to these Rich Consoles, as if stdout were a terminal, until `reset()`."""
    _state.update(on=True, forced=True, out=out, err=err if err is not None else out)


def _theme() -> Any:
    from rich.theme import Theme

    return Theme(STYLES)


def make_console(stderr: bool = False, **kwargs: Any) -> Any:
    """A Rich Console with autodiag's styles. Tests pass `file`, `force_terminal=True` and a fixed `width`."""
    from rich.console import Console

    return Console(stderr=stderr, theme=_theme(), highlight=False, **kwargs)


def console(stderr: bool = False) -> Any:
    """The Rich Console for stdout (or stderr), made on first use."""
    key = "err" if stderr else "out"
    if _state[key] is None:
        _state[key] = make_console(stderr=stderr)
    return _state[key]


@functools.cache
def highlighter() -> Any:
    from rich.highlighter import RegexHighlighter

    class _Highlighter(RegexHighlighter):
        base_style = "autodiag."
        highlights = list(PATTERNS)

    return _Highlighter()


def styled(text: str) -> Any:
    """Plain result text as a Rich Text: the same characters, with headings, labels, codes and verdicts coloured."""
    from rich.text import Text

    out = Text()
    lines = text.split("\n")
    for i, line in enumerate(lines):
        part = Text(line)
        stripped = line.strip()
        if stripped.startswith("#") or (stripped.startswith("----") and stripped.endswith("----")):
            part.stylize("autodiag.heading")
        elif i == 0:  # the first line is the headline
            part.stylize("bold")
        elif stripped.endswith(":") and len(stripped) < 60 and not stripped.startswith("-"):
            part.stylize("autodiag.label")
        else:
            label = _label_end(line)
            if label:
                part.stylize("autodiag.label", 0, label)
        out.append_text(part)
        if i < len(lines) - 1:
            out.append("\n")
    return highlighter()(out)


def _label_end(line: str) -> int:
    """The end of a `Label: value` line's label (a short label at the line's start), or 0."""
    head, sep, _ = line.partition(": ")
    body = head.strip()
    if not sep or not body or len(body) > 32 or body.startswith(("-", "`", "$")) or not body[0].isalpha():
        return 0
    return len(head) + 1


def print_result(result: Any) -> None:
    """Draw a command's Result on stdout: its `view` if it has one, else its text, then the files it wrote."""
    from rich.text import Text

    out = console()
    view = None
    if result.view is not None:
        try:
            view = result.view()
        except Exception:  # the command worked: a view that can't draw falls back to the text, same exit code
            if os.environ.get("AUTODIAG_DEBUG"):
                raise
    if view is not None:
        out.print(view)
    else:
        from autodiag.contract import Result, render_text

        body = render_text(Result(data=result.data, text=result.text))  # the plain text, without the files
        if body:
            out.print(styled(body), soft_wrap=True)
    for path in result.files:
        line = Text("wrote ", style="autodiag.dim")
        line.append(str(path), style="autodiag.path")
        out.print(line, soft_wrap=True)


def print_error(err: Any) -> None:
    """The two error lines, cause in red and fix in green, on stderr. Same words as the plain form."""
    from rich.text import Text

    from autodiag.contract import render_error_text

    cause_line, fix_line = render_error_text(err).split("\n")
    line = Text.assemble(("autodiag: ", "autodiag.bad"), (cause_line.removeprefix("autodiag: "), "autodiag.cause"))
    fix = Text.assemble(("fix: ", "bold green"))
    fix.append_text(highlighter()(Text(fix_line.removeprefix("fix: "), style="autodiag.fix")))
    console(stderr=True).print(line, soft_wrap=True)
    console(stderr=True).print(fix, soft_wrap=True)


def print_note(text: str) -> None:
    """A one-line note on stderr (Ctrl-C and such), dimmed."""
    from rich.text import Text

    console(stderr=True).print(Text(text, style="yellow"), soft_wrap=True)


# ---- go: the person's lines and prompts ----


def say(text: str) -> None:
    """One of `go`'s lines, styled: step headers stand out, the rest like result text."""
    from rich.text import Text

    stripped = text.strip()
    if stripped.startswith("Step ") or (stripped.startswith("----") and stripped.endswith("----")):
        line = Text(text, style="bold magenta")
    elif stripped.startswith("$ "):
        line = Text(text, style="autodiag.command")
    else:
        line = styled(text)
    console().print(line, soft_wrap=True)


def ask(prompt: str) -> str:
    """input(prompt) with the prompt in colour. Raises EOFError and KeyboardInterrupt as input() does."""
    from rich.text import Text

    return console().input(Text(prompt, style="autodiag.prompt"))


# ---- live progress for long commands ----


class _Tail:
    """The live panel: a spinner, the command, the time it has run, and the last lines it printed. It keeps the
    lines it has split, so a redraw only splits the text printed since the last one (same lines as _all_lines)."""

    LINES = 8

    def __init__(self, tee: Any, title: str) -> None:
        self.tee, self.title, self.t0 = tee, title, time.monotonic()
        self.frag = ""  # the text after the last line break: a line still being written
        self.done: collections.deque[str] = collections.deque(maxlen=self.LINES)  # the last whole lines
        self.lock = threading.Lock()  # Live redraws from its own thread too
        # The tee hands over each write (popleft and append are atomic: no write lost or read twice); what it
        # holds already is read once, here.
        self.fresh: collections.deque[str] = collections.deque([tee.buf.getvalue()])
        tee.fresh = self.fresh

    def lines(self) -> list[str]:
        with self.lock:
            parts = []
            while self.fresh:
                parts.append(self.fresh.popleft())
            new = "".join(parts)
            if new:
                *whole, self.frag = (self.frag + new).split("\n")
                for ln in whole:
                    if ln := _line(ln):
                        self.done.append(ln)
                self.frag = self.frag[self.frag.rfind("\r") + 1 :]  # only its last update shows: keep that
            last = _line(self.frag)
            return ([*self.done, last] if last else list(self.done))[-self.LINES :]

    def __rich__(self) -> Any:
        from rich.console import Group
        from rich.spinner import Spinner
        from rich.text import Text

        secs = int(time.monotonic() - self.t0)
        head = Text.assemble((self.title, "bold"), (f"  {secs // 60}:{secs % 60:02d}", "autodiag.dim"))
        tail = self.lines()
        body = Text()
        for i, ln in enumerate(tail):
            body.append_text(styled(ln) if i == len(tail) - 1 else Text(ln, style="autodiag.dim"))
            if i < len(tail) - 1:
                body.append("\n")
        return Group(Spinner("dots", text=head, style="cyan"), body)


class _Bells:
    """Where a live command's printed text goes while the panel shows it: nowhere, except a terminal bell."""

    def __init__(self, stream: Any) -> None:
        self.stream = stream

    def write(self, s: str) -> int:
        if "\a" in s:
            self.stream.write("\a")
            self.stream.flush()
        return len(s)

    def flush(self) -> None:
        pass


@contextlib.contextmanager
def progress(tee: Any) -> Iterator[None]:
    """While a command runs: on a terminal, a live panel on stderr in place of the raw lines `tee` gets. The panel
    goes away at the end, since the result shows the same lines; if the command stops on an error (or sets
    `tee.keep` because it will report one), the lines so far stay on screen above it. Plain mode: nothing changes."""
    # The stream is fixed now: the wrapped code may redirect sys.stderr (to capture what it prints), and the panel
    # must not draw into that. A stderr that isn't a terminal (`2>file`) gets the raw lines, as in plain mode.
    stream = sys.stderr
    if not active() or not (_state["forced"] or wants_style(False, stream)):
        yield
        return
    from rich.live import Live

    err = _state["err"] if _state["forced"] else make_console(stderr=True, file=stream)
    old_out, tee.out = tee.out, _Bells(err.file)
    ok = False
    try:
        with Live(_Tail(tee, _state["title"]), console=err, transient=True, redirect_stdout=False):
            yield
        ok = True
    finally:
        tee.out, tee.fresh = old_out, None
        if not ok or getattr(tee, "keep", False):
            kept = "\n".join(_all_lines(tee))
            if kept:
                from rich.text import Text

                err.print(Text(kept, style="autodiag.dim"), soft_wrap=True)


def _all_lines(tee: Any) -> list[str]:
    """The tee's lines as `text_of` keeps them: no bells, only the last of each carriage-return update."""
    lines = (_line(ln) for ln in tee.buf.getvalue().split("\n"))
    return [ln for ln in lines if ln]


def _line(ln: str) -> str:
    """One printed line as shown: no bells, only its last carriage-return update, no trailing spaces."""
    return ln.replace("\a", "").rsplit("\r", 1)[-1].rstrip()
