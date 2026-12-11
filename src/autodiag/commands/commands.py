"""`autodiag commands`: list every command with its arguments and result keys, and where the skills are."""

from __future__ import annotations

import argparse

from autodiag.catalog import describe_all
from autodiag.contract import Command, Result, UsageError
from autodiag.skill_files import skills_dir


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
    skills = skills_dir()
    text += f"\n\nSkills: {skills if skills else 'not installed with this copy of autodiag'}"
    return Result(data={"commands": described, "skills_dir": str(skills) if skills else None}, text=text)


COMMAND = Command(
    name="commands",
    summary="List every command with its arguments and result keys.",
    run=_run,
    result_keys=("commands", "skills_dir"),
    add_arguments=_add_arguments,
    example_argv=(),
    error_argv=("no-such-command",),
    needs_home=False,
)
