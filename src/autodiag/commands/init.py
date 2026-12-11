"""`autodiag init`: create the data home. Safe to run again; it never overwrites a file."""

from __future__ import annotations

import argparse
import shlex
from importlib import resources
from pathlib import Path

from autodiag import config, home
from autodiag.contract import Command, DataError, ExitCode, Result
from autodiag.skill_files import skills_dir

# How to add the skills to an agent harness. Slice 9 ships the plugin these lines install.
PLUGIN_INSTALL = (
    "Claude Code: /plugin marketplace add dotGiff/ai-auto-diagnostics",
    "Claude Code: /plugin install autodiag@ai-auto-diagnostics",
    "Any other agent: start it in the data home; it reads AGENTS.md; `autodiag commands` prints the skills folder.",
)


def _template(name: str) -> str:
    return resources.files("autodiag").joinpath("templates", name).read_text(encoding="utf-8")


def _files(path: Path) -> list[tuple[Path, str]]:
    return [
        (home.format_path(path), f"{home.FORMAT_VERSION}\n"),
        (home.config_path(path), config.template()),
        (path / home.AGENTS_FILE, _template(home.AGENTS_FILE)),
        (path / home.CLAUDE_FILE, _template(home.CLAUDE_FILE)),
    ]


def check_target(path: Path) -> None:
    """Refuse a data home target that is a code checkout, not a folder, or in a newer data format."""
    marker = home.code_checkout_marker(path)
    if marker is not None:
        raise DataError(
            "code_checkout",
            f"{path} is a code checkout ({marker} exists). The data home must be a folder of its own.",
            f"Pass a folder outside any code checkout, like {home.DEFAULT_HOME}, or set AUTODIAG_HOME to one.",
        )
    if path.exists() and not path.is_dir():
        raise DataError(
            "home_not_a_folder",
            f"{path} exists and is not a folder.",
            f"Move it aside, or pick another folder such as {home.DEFAULT_HOME}.",
        )
    if path.is_dir():
        version = home.read_format(path)
        if version is not None:
            home.check_format(path, version, write=True)


def _write_new(path: Path, text: str) -> bool:
    """Write `text` to `path` unless the file exists. True if it wrote."""
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(text)
    except FileExistsError:
        return False
    return True


def _make_dir(path: Path) -> bool:
    """Create the folder `path` unless it exists. True if it made it."""
    try:
        path.mkdir()
    except FileExistsError:
        return False
    return True


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("path", nargs="?", help=f"folder to use (default: $AUTODIAG_HOME, else {home.DEFAULT_HOME})")


def set_up(target: Path) -> tuple[list[str], bool]:
    """Create whatever the data home at `target` is missing. Returns the files written and whether anything changed.

    Call `check_target` first. Never overwrites a file.
    """
    try:
        target.mkdir(parents=True, exist_ok=True)
        written = [str(p) for p, text in _files(target) if _write_new(p, text)]
        made_dirs = [_make_dir(d) for d in (home.vehicles_dir(target), home.listings_dir(target))]
    except OSError as exc:
        raise DataError(
            "cannot_write_home",
            f"Could not set up {target}: {exc.strerror or exc}.",
            "Check the folder's permissions, or pick another folder.",
        ) from exc
    return written, bool(written) or any(made_dirs)


def _run(ns: argparse.Namespace) -> Result:
    target = home.as_home(ns.path) if ns.path else home.home_dir()
    check_target(target)
    written, changed = set_up(target)
    env_line = None if target == home.home_dir() else f"export {home.ENV_HOME}={shlex.quote(str(target))}"
    lines = [
        f"Data home: {target} (data format {home.FORMAT_VERSION})",
        "Set up." if changed else "Already set up; nothing changed.",
    ]
    if env_line:
        lines += ["", "Other commands look in AUTODIAG_HOME. Add this to your shell profile:", f"  {env_line}"]
    skills = skills_dir()
    lines += ["", "Add the skills to your agent:", *(f"  {line}" for line in PLUGIN_INSTALL)]
    lines += [f"  Skills folder: {skills if skills else 'not installed with this copy of autodiag'}"]
    return Result(
        data={
            "home": str(target),
            "data_format": home.FORMAT_VERSION,
            "already_set_up": not changed,
            "env_line": env_line,
            "plugin_install": list(PLUGIN_INSTALL),
            "skills_dir": str(skills) if skills else None,
        },
        text="\n".join(lines),
        files=written,
    )


COMMAND = Command(
    name="init",
    summary="Create the data home (~/autodiag, or AUTODIAG_HOME). Safe to run again.",
    run=_run,
    result_keys=("home", "data_format", "already_set_up", "env_line", "plugin_install", "skills_dir"),
    add_arguments=_add_arguments,
    example_argv=(),
    error_argv=("/dev/null",),
    error_exit=ExitCode.DATA,
    needs_home=False,
    description=(
        "Create the data home: config.toml, AGENTS.md, CLAUDE.md, .autodiag-format and the vehicles and listings "
        "folders. Refuses a code checkout. Never overwrites a file, so it is safe to run again."
    ),
)
