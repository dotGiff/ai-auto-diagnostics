"""The command contract every `autodiag` command follows.

A command returns a `Result`. `cli.py` renders it as text (default) or JSON (`--json`). A user error is raised as a
`UserError` and rendered as `{error, cause, fix}` with a fixed exit code. Commands never print and never call
`sys.exit` themselves.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any

# Versions the `--json` envelope only. Bump when a key changes meaning or goes away; adding a key is not a bump.
# Separate from the data format version (`.autodiag-format`): result shapes and files change at different times.
# Bump on any removed or renamed key.
JSON_FORMAT = 1

# Keys every successful `--json` result carries, on top of the command's own `result_keys`.
BASE_KEYS = ("command", "format", "files")


class ExitCode(IntEnum):
    OK = 0
    INTERNAL = 1  # a bug, not a user error
    USAGE = 2
    ADAPTER = 3  # adapter or serial port
    DATA = 4  # data home or file format
    GUARD = 5  # refused by the read-only guard


class StopSignal(KeyboardInterrupt):
    """SIGTERM or SIGHUP, raised where a Ctrl-C would be (cli.stop_signals_as_ctrl_c), so every `with` block
    restores the adapter and frees the port and the lock exactly as on Ctrl-C. `signum`: the signal. `came`: one came
    during this command, even if the command ended its work normally after it."""

    came = False

    def __init__(self, name: str, signum: int) -> None:
        super().__init__(name)
        self.signum = signum


class UserError(Exception):
    """A problem the user can fix. `error` is a short stable code, `cause` says what happened, `fix` says what to do."""

    exit_code: ExitCode = ExitCode.USAGE

    def __init__(self, error: str, cause: str, fix: str, exit_code: ExitCode | None = None) -> None:
        if not (error and cause and fix):
            raise ValueError("UserError needs a non-empty error, cause and fix")
        super().__init__(cause)
        self.error = error
        self.cause = cause
        self.fix = fix
        if exit_code is not None:
            self.exit_code = exit_code

    def to_dict(self) -> dict[str, str]:
        return {"error": self.error, "cause": self.cause, "fix": self.fix}


class UsageError(UserError):
    exit_code = ExitCode.USAGE


class AdapterError(UserError):
    exit_code = ExitCode.ADAPTER


class DataError(UserError):
    exit_code = ExitCode.DATA


class GuardRefusal(UserError):
    exit_code = ExitCode.GUARD


@dataclass(frozen=True)
class Result:
    """What a command returns. `data` holds the command's `result_keys`; `files` lists every file it wrote.

    `view`: optional, a function returning a Rich renderable for a terminal (`autodiag.term`). Never used for
    `--json` or plain text, and called only on a terminal, so Rich is imported only there."""

    data: Mapping[str, Any]
    text: str | None = None
    files: Sequence[str] = ()
    view: Callable[[], Any] | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        clash = sorted(set(BASE_KEYS) & set(self.data))
        if clash:
            raise ValueError(f"Result.data must not set the base keys {clash}; `render_json` adds them")


@dataclass(frozen=True)
class Command:
    """One `autodiag` subcommand. Each lives in its own module under `autodiag.commands` as `COMMAND = Command(...)`.

    `example_argv` must succeed in the contract tests; `error_argv` must raise a `UserError` with `error_exit`.
    `needs_home`: the CLI checks the data home exists before `run`, and tells the user to run `autodiag init` if
    not. Only `init`, `migrate` and `commands` (which reads no data) set it False.
    """

    name: str
    summary: str
    run: Callable[[argparse.Namespace], Result]
    result_keys: tuple[str, ...]
    example_argv: tuple[str, ...] = ()
    error_argv: tuple[str, ...] | None = None
    error_exit: ExitCode = ExitCode.USAGE
    add_arguments: Callable[[argparse.ArgumentParser], None] | None = None
    description: str | None = None
    needs_home: bool = True

    def __post_init__(self) -> None:
        clash = sorted(set(BASE_KEYS) & set(self.result_keys))
        if clash:
            raise ValueError(f"command {self.name!r} lists the base keys {clash} in result_keys")


def add_json_flag(parser: argparse.ArgumentParser, default: Any) -> None:
    parser.add_argument("--json", action="store_true", default=default, help="print the result as JSON")


def add_command_arguments(command: Command, parser: argparse.ArgumentParser) -> None:
    """Add `command`'s own arguments and `--json` to `parser`. Used by the CLI and by the catalog."""
    if command.add_arguments is not None:
        command.add_arguments(parser)
    # SUPPRESS keeps a subcommand from resetting a top-level `--json` to False.
    add_json_flag(parser, argparse.SUPPRESS)
    parser.set_defaults(_command=command)


def render_json(command: str, result: Result) -> str:
    payload: dict[str, Any] = {"command": command, "format": JSON_FORMAT}
    payload.update(result.data)
    payload["files"] = list(result.files)
    return json.dumps(payload, indent=2, default=str)


def render_text(result: Result) -> str:
    if result.text is not None:
        body = result.text.rstrip("\n")
    else:
        body = "\n".join(f"{key}: {_plain(value)}" for key, value in result.data.items())
    parts = [body, *(f"wrote {path}" for path in result.files)]
    return "\n".join(part for part in parts if part)


def render_error_json(err: UserError) -> str:
    return json.dumps(err.to_dict(), indent=2)


def render_error_text(err: UserError) -> str:
    # Each part stays on one line, so the text form is always exactly two lines.
    return f"autodiag: {_one_line(err.cause)}\nfix: {_one_line(err.fix)}"


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _plain(value: Any) -> str:
    if isinstance(value, list | tuple):
        return ", ".join(str(v) for v in value)
    return str(value)
