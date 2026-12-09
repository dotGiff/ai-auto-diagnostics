"""The single `autodiag` entry point.

Builds one subcommand per registered `Command`, runs it, and renders its `Result` as text or `--json`. User errors
become `{error, cause, fix}` with the exit codes in `autodiag.contract.ExitCode`.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from typing import Any, NoReturn

from autodiag import __version__, home
from autodiag.contract import (
    Command,
    ExitCode,
    Result,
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

INTERRUPTED = 130  # 128 + SIGINT, what a shell reports for a Ctrl-C


class _Parser(argparse.ArgumentParser):
    """argparse that raises a `UsageError` instead of printing usage and exiting.

    Abbreviated options (`--js` for `--json`) are refused, so the output mode is never a guess.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

    def error(self, message: str) -> NoReturn:
        raise UsageError("bad_usage", message, f"Run `{self.prog} --help` to see the arguments.")


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="autodiag", description="Read-only OBD-II car diagnostics.")
    parser.add_argument("--version", action="version", version=f"autodiag {__version__}")
    add_json_flag(parser, False)
    sub = parser.add_subparsers(title="commands", metavar="<command>")
    for command in all_commands().values():
        # argparse %-formats help strings, so a literal `%` in a summary must be doubled.
        help_text = command.summary.replace("%", "%%")
        child = sub.add_parser(command.name, help=help_text, description=command.description or command.summary)
        add_command_arguments(command, child)
    return parser


def _json_requested(args: Sequence[str]) -> bool:
    """Whether `--json` is on the command line. Used only when parsing fails before argparse can say."""
    for arg in args:
        if arg == "--":
            return False
        if arg == "--json":
            return True
    return False


def _run(command: Command, ns: argparse.Namespace) -> Result:
    if command.needs_home:
        home.require_home()
    try:
        result = command.run(ns)
    except SystemExit as exc:
        raise RuntimeError(f"command {command.name!r} called sys.exit({exc.code!r}) instead of returning") from exc
    if not isinstance(result, Result):
        raise RuntimeError(f"command {command.name!r} returned {type(result).__name__}, not a Result")
    return result


def _emit_error(err: UserError, as_json: bool) -> int:
    if as_json:
        print(render_error_json(err))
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
    as_json = _json_requested(args)
    try:
        parser = build_parser()
        ns, extras = parser.parse_known_args(args)
        as_json = ns.json
        command: Command | None = getattr(ns, "_command", None)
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
        output = render_json(command.name, result) if as_json else render_text(result)
    except UserError as err:
        if os.environ.get("AUTODIAG_DEBUG") and _from_a_bug(err):
            raise  # the bug's traceback, as the fix text promises
        return _emit_error(err, as_json)
    except KeyboardInterrupt:
        # Ctrl-C: the command's `with` blocks have already closed the port and released the adapter lock.
        print("Stopped (Ctrl-C). Files already written are kept.", file=sys.stderr)
        return INTERRUPTED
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
