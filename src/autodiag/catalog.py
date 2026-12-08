"""Describes every command as plain data: name, summary, arguments, result keys.

`autodiag commands --json`, `docs/commands.md` and `llms.txt` all come from here.
"""

from __future__ import annotations

import argparse
from typing import Any

from autodiag.contract import BASE_KEYS, Command, add_command_arguments
from autodiag.registry import all_commands

_HIDDEN_DESTS = {"help", "json"}
# nargs values that accept zero values. argparse may still mark such a positional `required`, but leaving it out
# is never an error, so the catalog calls it optional.
_ZERO_OK_NARGS = ("?", "*", argparse.REMAINDER)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    return str(value)


def describe_arguments(command: Command) -> list[dict[str, Any]]:
    parser = argparse.ArgumentParser(prog=f"autodiag {command.name}", add_help=False)
    add_command_arguments(command, parser)
    formatter = parser._get_formatter()
    out: list[dict[str, Any]] = []
    for action in parser._actions:
        if action.dest in _HIDDEN_DESTS:
            continue
        positional = not action.option_strings
        metavar = action.metavar if isinstance(action.metavar, str) else action.dest
        out.append(
            {
                "name": action.dest if positional else max(action.option_strings, key=len),
                "positional": positional,
                "required": bool(action.required) and action.nargs not in _ZERO_OK_NARGS,
                "takes_value": action.nargs != 0,
                "nargs": _json_safe(action.nargs),
                "metavar": metavar,
                # The help as `--help` shows it: argparse expands `%(default)s` and `%%`.
                "help": formatter._expand_help(action) if action.help else "",
                "default": None if action.default is argparse.SUPPRESS else _json_safe(action.default),
                "choices": _json_safe(list(action.choices)) if action.choices else None,
            }
        )
    return out


def describe(command: Command) -> dict[str, Any]:
    arguments = describe_arguments(command)
    return {
        "name": command.name,
        "summary": command.summary,
        "usage": f"autodiag {command.name}" + "".join(_usage_part(a) for a in arguments),
        "arguments": arguments,
        "result_keys": list(BASE_KEYS) + list(command.result_keys),
        "error_keys": ["error", "cause", "fix"],
    }


def describe_all() -> list[dict[str, Any]]:
    return [describe(c) for c in all_commands().values()]


def _usage_part(arg: dict[str, Any]) -> str:
    value = f"<{arg['metavar']}>"
    nargs = arg["nargs"]
    if nargs in ("+", "*", argparse.REMAINDER):
        value += "..."
    elif isinstance(nargs, int) and nargs > 1:
        value = " ".join([value] * nargs)
    if arg["positional"]:
        token = value
    else:
        token = f"{arg['name']} {value}" if arg["takes_value"] else arg["name"]
    return f" {token}" if arg["required"] else f" [{token}]"
