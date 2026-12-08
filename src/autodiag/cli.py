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

from autodiag import __version__
from autodiag.contract import (
    Command,
    ExitCode,
    UsageError,
    UserError,
    render_error_json,
    render_error_text,
    render_json,
    render_text,
)
from autodiag.registry import all_commands


class _Parser(argparse.ArgumentParser):
    """argparse that raises a `UsageError` instead of printing usage and exiting."""

    def error(self, message: str) -> NoReturn:
        raise UsageError("bad_usage", f"{self.prog}: {message}", f"Run `{self.prog} --help` to see the arguments.")


def _add_json_flag(parser: argparse.ArgumentParser, default: Any) -> None:
    parser.add_argument("--json", action="store_true", default=default, help="print the result as JSON")


def add_command_arguments(command: Command, parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    if command.add_arguments is not None:
        command.add_arguments(parser)
    # SUPPRESS keeps a subcommand from resetting a top-level `--json` to False.
    _add_json_flag(parser, argparse.SUPPRESS)
    parser.set_defaults(_command=command)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="autodiag", description="Read-only OBD-II car diagnostics.")
    parser.add_argument("--version", action="version", version=f"autodiag {__version__}")
    _add_json_flag(parser, False)
    sub = parser.add_subparsers(title="commands", metavar="<command>")
    for command in all_commands().values():
        child = sub.add_parser(command.name, help=command.summary, description=command.description or command.summary)
        add_command_arguments(command, child)
    return parser


def _emit_error(err: UserError, as_json: bool) -> int:
    if as_json:
        print(render_error_json(err))
    else:
        print(render_error_text(err), file=sys.stderr)
    return int(err.exit_code)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in args
    parser = build_parser()
    try:
        ns, extras = parser.parse_known_args(args)
        command: Command | None = getattr(ns, "_command", None)
        if extras:
            # Name the subcommand in the error, not the top-level parser that collected the leftovers.
            prog = f"autodiag {command.name}" if command else "autodiag"
            _Parser(prog=prog).error(f"unrecognized arguments: {' '.join(extras)}")
        if command is None:
            parser.print_help()
            return int(ExitCode.OK)
        result = command.run(ns)
    except UserError as err:
        return _emit_error(err, as_json)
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
    print(render_json(command.name, result) if as_json else render_text(result))
    return int(ExitCode.OK)


if __name__ == "__main__":
    raise SystemExit(main())
