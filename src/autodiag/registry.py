"""Finds every command. Each module in `autodiag.commands` that defines `COMMAND` is one subcommand.

There is no shared list to edit: adding a command means adding one module.
"""

from __future__ import annotations

import importlib
import pkgutil
from functools import cache

from autodiag import commands as commands_pkg
from autodiag.contract import Command


@cache
def all_commands() -> dict[str, Command]:
    found: dict[str, Command] = {}
    for info in pkgutil.iter_modules(commands_pkg.__path__):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{commands_pkg.__name__}.{info.name}")
        command = getattr(module, "COMMAND", None)
        if not isinstance(command, Command):
            raise RuntimeError(f"autodiag.commands.{info.name} has no COMMAND = Command(...)")
        if "_" in command.name:
            raise RuntimeError(f"the command name {command.name!r} has an underscore; use hyphens in command names")
        expected = command.name.replace("-", "_")
        if expected != info.name:
            raise RuntimeError(
                f"the command {command.name!r} must live in autodiag.commands.{expected}, not {info.name}"
            )
        found[command.name] = command
    return dict(sorted(found.items()))
