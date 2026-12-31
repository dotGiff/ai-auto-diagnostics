"""The single `autodiag` entry point.

Builds one subcommand per registered `Command`, runs it, and renders its `Result` as text or `--json`. User errors
become `{error, cause, fix}` with the exit codes in `autodiag.contract.ExitCode`.

Text goes out styled on a terminal and plain otherwise (`autodiag.term`): piped output, NO_COLOR and `--plain` get
exactly `render_text`. `--json` is never styled.
"""

from __future__ import annotations

import argparse
import contextlib
import os
import re
import signal
import sys
import textwrap
from collections.abc import Sequence
from typing import Any, NoReturn

from autodiag import __version__, home, term
from autodiag.contract import (
    Command,
    DataError,
    ExitCode,
    Result,
    StopSignal,
    UsageError,
    UserError,
    add_command_arguments,
    add_json_flag,
    render_error_json,
    render_error_text,
    render_json,
    render_text,
)
from autodiag.registry import all_commands
from autodiag.scan_data import UnreadableFile

INTERRUPTED = 130  # 128 + SIGINT, what a shell reports for a Ctrl-C
INTERRUPTED_FIX = "Run the command again to finish; what it saved before the stop is listed in its folder."
# Stopping signals that take the Ctrl-C path (audit A-4): systemd stops the Pi service with SIGTERM, and a closed
# terminal sends SIGHUP. Without this they end the process before a module link puts the adapter back.
STOP_SIGNALS = tuple(getattr(signal, n) for n in ("SIGTERM", "SIGHUP") if hasattr(signal, n))


def _stop(signum: int, frame: object) -> None:
    """Raise once. Later SIGTERMs and SIGHUPs (a closed terminal sends SIGHUP more than once) are ignored, so they
    can't cut the restore short; stop_signals_as_ctrl_c puts the old handlers back on the way out."""
    for sig in STOP_SIGNALS:
        if signal.getsignal(sig) is _stop:
            signal.signal(sig, signal.SIG_IGN)
    StopSignal.came = True
    raise StopSignal(signal.Signals(signum).name, signum)


@contextlib.contextmanager
def stop_signals_as_ctrl_c():
    """While inside, SIGTERM and SIGHUP raise StopSignal (a KeyboardInterrupt); the old handlers come back after.
    A signal already ignored (SIGHUP under nohup) stays ignored. Off the main thread (where Python can't set
    handlers) it changes nothing."""
    old = {}
    StopSignal.came = False
    try:
        for sig in STOP_SIGNALS:
            if signal.getsignal(sig) is not signal.SIG_IGN:
                old[sig] = signal.signal(sig, _stop)
    except ValueError:
        pass
    try:
        yield
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)


class _Parser(argparse.ArgumentParser):
    """argparse that raises a `UsageError` instead of printing usage and exiting.

    Abbreviated options (`--js` for `--json`) are refused, so the output mode is never a guess.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise UsageError("bad_usage", message, f"Run `{self.prog} --help` to see the arguments.")


PLAIN_HELP = "plain text, no colour (the default when the output is not a terminal, or NO_COLOR is set)"


def _add_plain_flag(parser: argparse.ArgumentParser, default: Any) -> None:
    # Added here, not in `add_command_arguments`: it is about this terminal, not the command, so the catalog and
    # `autodiag commands --json` leave it out.
    parser.add_argument("--plain", action="store_true", default=default, help=PLAIN_HELP)


TERM_LINE = re.compile(r"\S+ {2,}\S")  # a definition term then two spaces: "auto   The key-on watcher ..."


def help_blocks(lines: list[str]) -> list[tuple[bool, list[int]]]:
    """A command description's lines (plain text) as blocks for --help: [(kept, line indexes)], with ([], kept)
    between paragraphs. A blank line ends a paragraph; an indented line (an example, an option table) is kept as
    written (kept=True); a run of other lines is one paragraph to rewrap (ticket 43: `log --help` was one
    unbroken paragraph)."""
    blocks: list[tuple[bool, list[int]]] = []
    for i, line in enumerate(lines):
        if not line.strip():
            if blocks and blocks[-1][1]:
                blocks.append((True, []))
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        # a term ("start  Checks ...") or a lead-in ("Wait first:") keeps its indented lines below it
        heads = line.rstrip().endswith(":") and nxt[:1].isspace() and bool(nxt.strip())
        kept = line[:1].isspace() or heads or bool(TERM_LINE.match(line))
        if blocks and blocks[-1][1] and blocks[-1][0] == kept:
            blocks[-1][1].append(i)
        else:
            blocks.append((kept, [i]))
    while blocks and not blocks[-1][1]:
        blocks.pop()
    return blocks


HANG = re.compile(r"\s*(?:- )?\S.*? {2,}(?=\S)|\s*- ")  # where a kept line's text starts: after a term or a bullet


def kept_spans(line: str, width: int) -> list[tuple[str, int, int]]:
    """A kept help line cut to width: [(lead, start, end)], each piece printed as lead + line[start:end]. A piece
    after the first hangs under the text (after a term or a bullet in the left half; else at the line's indent,
    at least 4). A line that
    fits, or a word too long to cut, stays whole."""
    line = line.rstrip()
    if len(line) <= width or not line.strip():
        return [("", 0, len(line))]
    head, indent = HANG.match(line), len(line) - len(line.lstrip())
    col = head.end() if head and head.end() <= width // 2 else (indent if indent >= 4 else indent + 4)
    lead, start, out = "", 0, []
    words = [m.span() for m in re.finditer(r"\S+", line)]
    for (_, we), nxt in zip(words, [*words[1:], None], strict=True):
        if nxt and len(lead) + nxt[1] - start > width and we > col:
            out.append((lead, start, we))
            start, lead = nxt[0], " " * col
    out.append((lead, start, len(line)))
    return out


def hanging_runs(lines: list[str], idx: list[int]) -> list[list[tuple[int, int]]]:
    """A kept block's lines as runs to cut as one: [[(line index, start)]]. A line indented to where the line
    above's text starts (after its term or bullet) carries that text on, so it joins it from its first word."""
    runs: list[list[tuple[int, int]]] = []
    col = None
    for i in idx:
        line = lines[i]
        indent = len(line) - len(line.lstrip())
        if runs and col is not None and indent == col and not HANG.match(line):
            runs[-1].append((i, indent))
            continue
        runs.append([(i, 0)])
        head = HANG.match(line)
        col = head.end() if head else None
    return runs


class _ParagraphHelp(argparse.HelpFormatter):
    """Plain --help that keeps a description's paragraphs and indented lines (help_blocks)."""

    def _fill_text(self, text: str, width: int, indent: str) -> str:
        lines, out = text.splitlines(), []
        for kept, idx in help_blocks(lines):
            if not idx:
                out.append("")
            elif kept:
                for run in hanging_runs(lines, idx):
                    line = " ".join(lines[i][a:].rstrip() for i, a in run)
                    out += [indent + lead + line[a:b] for lead, a, b in kept_spans(line, width - len(indent))]
            else:
                para = " ".join(lines[i].strip() for i in idx)
                out.append(textwrap.fill(para, width, initial_indent=indent, subsequent_indent=indent))
        return "\n".join(out)


def build_parser(styled: bool = False) -> argparse.ArgumentParser:
    """The parser. `styled`: coloured `--help` (rich-argparse); only on a terminal, so Rich loads only there."""
    kwargs: dict[str, Any] = {"formatter_class": _ParagraphHelp}
    if styled:
        from rich.text import Text
        from rich_argparse import RichHelpFormatter

        class _Help(RichHelpFormatter):
            # Help text holds literal brackets ([defaults], [seconds]): never read it as Rich markup.
            help_markup = False
            text_markup = False

            def _rich_fill_text(self, text: Text, width: int, indent: Text) -> Text:
                lines = text.split("\n", allow_blank=True)  # keeps each line's highlights
                out = Text()
                for kept, idx in help_blocks([ln.plain for ln in lines]):
                    if not idx:
                        out += "\n"
                    elif kept:
                        for run in hanging_runs([ln.plain for ln in lines], idx):
                            parts = [lines[i][a:] for i, a in run]
                            for part in parts:
                                part.rstrip()
                            line = Text(" ").join(parts)
                            for lead, a, b in kept_spans(line.plain, width - len(indent)):
                                out += indent + lead + line[a:b] + "\n"
                    else:
                        for i in idx:  # a paragraph line never starts with a space (help_blocks)
                            lines[i].rstrip()
                        filled = super()._rich_fill_text(Text(" ").join(lines[i] for i in idx), width, indent)
                        filled.rstrip()
                        out += filled + "\n"
                return out + "\n"

        kwargs["formatter_class"] = _Help
    parser = _Parser(prog="autodiag", description="Read-only OBD-II car diagnostics.", **kwargs)
    parser.add_argument("--version", action="version", version=f"autodiag {__version__}")
    add_json_flag(parser, False)
    _add_plain_flag(parser, False)
    sub = parser.add_subparsers(title="commands", metavar="<command>")
    for command in all_commands().values():
        # argparse %-formats help strings, so a literal `%` in a summary must be doubled.
        help_text = command.summary.replace("%", "%%")
        child = sub.add_parser(
            command.name, help=help_text, description=command.description or command.summary, **kwargs
        )
        add_command_arguments(command, child)
        _add_plain_flag(child, argparse.SUPPRESS)
    return parser


def _flag_given(args: Sequence[str], flag: str) -> bool:
    """Whether `flag` is on the command line, before any `--`. Used before argparse has parsed, so a usage error
    still comes out as JSON (`--json`) or plain (`--plain`)."""
    for arg in args:
        if arg == "--":
            return False
        if arg == flag:
            return True
    return False


def _json_requested(args: Sequence[str]) -> bool:
    """Whether `--json` is on the command line. Used only when parsing fails before argparse can say."""
    return _flag_given(args, "--json")


def _run(command: Command, ns: argparse.Namespace) -> Result:
    if command.needs_home:
        home.require_home()
    try:
        result = command.run(ns)
    except SystemExit as exc:
        raise RuntimeError(f"command {command.name!r} called sys.exit({exc.code!r}) instead of returning") from exc
    if not isinstance(result, Result):
        raise RuntimeError(f"command {command.name!r} returned {type(result).__name__}, not a Result")
    if used := getattr(ns, "default_vehicle", None):  # the user named no car: say which one this is about
        result.data["default_vehicle"] = used
    return result


def _emit_error(err: UserError, as_json: bool) -> int:
    if as_json:
        print(render_error_json(err))
    elif term.active():
        term.print_error(err)
    else:
        print(render_error_text(err), file=sys.stderr)
    return int(err.exit_code)


def _from_a_bug(err: UserError) -> bool:
    """Whether a user error was raised from a bug: the first exception of its cause chain is neither a UserError
    nor an adapter error (OSError). A partial scan that stopped on a bug is reported this way."""
    root: BaseException = err
    while root.__cause__ is not None:
        root = root.__cause__
    return root is not err and not isinstance(root, (UserError, OSError))


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        with stop_signals_as_ctrl_c():
            return _main(args)
    finally:
        term.stop()


def _main(args: list[str]) -> int:
    as_json = _json_requested(args)
    term.start(not as_json and term.wants_style(_flag_given(args, "--plain")))
    try:
        parser = build_parser(styled=term.active())
        ns, extras = parser.parse_known_args(args)
        as_json = ns.json
        command: Command | None = getattr(ns, "_command", None)
        if as_json:
            term.start(False)
        elif command is not None:
            term.start(term.active(), title=f"autodiag {command.name}")
        if extras:
            # Name the subcommand in the error, not the top-level parser that collected the leftovers.
            prog = f"autodiag {command.name}" if command else "autodiag"
            _Parser(prog=prog).error(f"unrecognized arguments: {' '.join(extras)}")
        if command is None:
            if as_json:
                raise UsageError(
                    "no_command", "No command given.", "Run `autodiag commands --json` to list the commands."
                )
            parser.print_help()
            return int(ExitCode.OK)
        result = _run(command, ns)
        # Render inside the try so data that cannot be rendered is an internal error, not a traceback.
        if term.active():
            term.print_result(result)
            return int(ExitCode.OK)
        output = render_json(command.name, result) if as_json else render_text(result)
    except UserError as err:
        if os.environ.get("AUTODIAG_DEBUG") and _from_a_bug(err):
            raise  # the bug's traceback, as the fix text promises
        return _emit_error(err, as_json)
    except KeyboardInterrupt as ex:
        # Ctrl-C (or SIGTERM / SIGHUP): the command's `with` blocks have already put the adapter back, closed the
        # port and released the adapter lock.
        why = str(ex) if isinstance(ex, StopSignal) else "Ctrl-C"
        stopped = f"Stopped ({why}). Files already written are kept."
        if as_json:  # the contract's {error, cause, fix} on stdout, so a harness that stops a command can parse it
            print(render_error_json(UserError("interrupted", stopped, INTERRUPTED_FIX)))
        elif term.active():
            term.print_note(stopped)
        else:
            print(stopped, file=sys.stderr)
        return INTERRUPTED
    except UnreadableFile as exc:  # a damaged data file outside run_old (scorecard set, inspection): name it
        from autodiag.commands._analysis import UNREADABLE_FIX

        return _emit_error(DataError("unreadable_file", str(exc), UNREADABLE_FIX), as_json)
    except Exception as exc:
        if os.environ.get("AUTODIAG_DEBUG"):
            raise
        internal = UserError(
            "internal",
            f"Unexpected {type(exc).__name__}: {exc}",
            "This is a bug. Rerun with AUTODIAG_DEBUG=1 for the full traceback and file an issue.",
            exit_code=ExitCode.INTERNAL,
        )
        return _emit_error(internal, as_json)
    print(output)
    return int(ExitCode.OK)


if __name__ == "__main__":
    raise SystemExit(main())
