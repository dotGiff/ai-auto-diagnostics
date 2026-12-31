"""Helpers shared by the capture commands (not a command: the registry skips modules starting with `_`).

The capture modules were ported from the old repo with their printed progress lines intact. A command runs them
inside `live_output()`: their lines go to stderr as they happen (a log or a countdown can run for minutes) and are
kept for the result's text, so stdout carries only the rendered result. `old_exits()` turns the ported code's
`sys.exit("message")` into a UserError with the command's error code.
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import io
import sys
from collections.abc import Iterator
from pathlib import Path

from autodiag import config, home, term
from autodiag.contract import ExitCode, UserError


def add_vehicle_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--vehicle", metavar="NAME", help="vehicle folder name (default: [defaults] vehicle in config.toml)"
    )


def vehicle_dir(ns: argparse.Namespace, write: bool = False, listings: bool = False) -> Path:
    """The vehicle folder named by `--vehicle`, AUTODIAG_VEHICLE or config.toml. `listings`: a listing's name works
    too (an owned car of that name wins), for the commands a test drive needs. Only for commands that read saved files:
    one that reads a car asks the car which it is (commands._which)."""
    h = home.require_home(write=write)
    return home.resolve_vehicle(h, chosen_vehicle(ns, h, getattr(ns, "vehicle", None)), listings=listings)


def chosen_vehicle(ns: argparse.Namespace, h: Path, typed: str | None) -> str | None:
    """The car `typed`, else the default one. Then the command says which that is: on stderr, or as `default_vehicle`
    in the --json result (cli)."""
    name = config.get("defaults.vehicle", typed, h)
    if name and typed is None and getattr(ns, "default_vehicle", None) != name:
        ns.default_vehicle = name
        if not getattr(ns, "json", False):
            print(f"Car: {name} (the default vehicle; --vehicle names another).", file=sys.stderr)
    return name


class _Tee(io.TextIOBase):
    def __init__(self, out) -> None:
        self.out = out
        self.buf = io.StringIO()
        self.fresh: collections.deque[str] | None = None  # set by the live panel: the text it hasn't read yet

    def write(self, s: str) -> int:
        self.out.write(s)
        self.buf.write(s)
        if self.fresh is not None:
            self.fresh.append(s)
        return len(s)

    def flush(self) -> None:
        if not getattr(self.out, "closed", False):  # also runs from __del__, after the stream may be gone
            self.out.flush()


@contextlib.contextmanager
def live_output() -> Iterator[_Tee]:
    """Send what the wrapped code prints to stderr as it happens, and keep a copy (`.buf.getvalue()`). On a terminal
    a live panel shows the newest lines instead (`term.progress`)."""
    tee = _Tee(sys.stderr)
    with term.progress(tee), contextlib.redirect_stdout(tee):
        yield tee


def text_of(tee: _Tee) -> str:
    """The kept lines, without terminal bells and carriage-return progress lines."""
    lines = []
    for ln in tee.buf.getvalue().replace("\a", "").splitlines():
        ln = ln.rsplit("\r", 1)[-1].rstrip()
        if ln:
            lines.append(ln)
    return "\n".join(lines)


@contextlib.contextmanager
def old_exits(error: str, fix: str, exit_code: ExitCode = ExitCode.ADAPTER) -> Iterator[None]:
    """`sys.exit("message")` from ported code -> UserError(error, message, fix). sys.exit(0) / sys.exit() pass."""
    try:
        yield
    except SystemExit as ex:
        if ex.code in (None, 0):
            return
        msg = str(ex.code) if not isinstance(ex.code, int) else f"stopped with exit status {ex.code}"
        raise UserError(error, msg, fix, exit_code=exit_code) from None


ADAPTER_FIX = "Check the adapter is plugged in and the key is on (`autodiag probe`), then retry."
