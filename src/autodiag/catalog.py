"""Describes every command as plain data: name, summary, arguments, result keys.

`autodiag commands --json`, `docs/commands.md` and `llms.txt` all come from here.
"""

from __future__ import annotations

import argparse
from typing import Any

from autodiag.contract import BASE_KEYS, Command
from autodiag.registry import all_commands

_HIDDEN_DESTS = {"help", "json"}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    return str(value)


def describe_arguments(command: Command) -> list[dict[str, Any]]:
    from autodiag.cli import add_command_arguments

    parser = argparse.ArgumentParser(prog=f"autodiag {command.name}", add_help=False)
    add_command_arguments(command, parser)
    out: list[dict[str, Any]] = []
    for action in parser._actions:
        if action.dest in _HIDDEN_DESTS:
            continue
        positional = not action.option_strings
        out.append(
            {
                "name": action.dest if positional else max(action.option_strings, key=len),
                "positional": positional,
                "required": bool(positional and action.nargs not in ("?", "*")) or bool(action.required),
                "help": action.help or "",
                "default": None if action.default is argparse.SUPPRESS else _json_safe(action.default),
                "choices": _json_safe(list(action.choices)) if action.choices else None,
            }
        )
    return out


def describe(command: Command) -> dict[str, Any]:
    return {
        "name": command.name,
        "summary": command.summary,
        "usage": f"autodiag {command.name}" + "".join(_usage_part(a) for a in describe_arguments(command)),
        "arguments": describe_arguments(command),
        "result_keys": list(BASE_KEYS) + list(command.result_keys),
        "error_keys": ["error", "cause", "fix"],
    }


def describe_all() -> list[dict[str, Any]]:
    return [describe(c) for c in all_commands().values()]


def _usage_part(arg: dict[str, Any]) -> str:
    token = f"<{arg['name']}>" if arg["positional"] else arg["name"]
    return f" {token}" if arg["required"] else f" [{token}]"
