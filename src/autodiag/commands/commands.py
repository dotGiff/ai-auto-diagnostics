"""`autodiag commands`: list every command with its arguments and result keys."""

from __future__ import annotations

import argparse

from autodiag.catalog import describe_all
from autodiag.contract import Command, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name", nargs="?", help="show only this command")


def _run(ns: argparse.Namespace) -> Result:
    described = describe_all()
    if ns.name is not None:
        described = [d for d in described if d["name"] == ns.name]
        if not described:
            raise UsageError(
                "unknown_command",
                f"There is no command named {ns.name!r}.",
                "Run `autodiag commands` to list the command names.",
            )
    width = max(len(d["name"]) for d in described)
    text = "\n".join(f"{d['name'].ljust(width)}  {d['summary']}" for d in described)
    return Result(data={"commands": described}, text=text)


COMMAND = Command(
    name="commands",
    summary="List every command with its arguments and result keys.",
    run=_run,
    result_keys=("commands",),
    add_arguments=_add_arguments,
    example_argv=(),
    error_argv=("no-such-command",),
    needs_home=False,
)
