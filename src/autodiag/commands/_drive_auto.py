"""`autodiag drive auto run|status|settings`: the key-on watcher (autodiag.drive.auto), as `drive`'s `auto` action."""

from __future__ import annotations

import argparse
import sys

from autodiag import home
from autodiag.commands._common import live_output, text_of
from autodiag.contract import Result, UsageError
from autodiag.drive import auto

SUBS = ("run", "status", "settings")
HELP = "Run `autodiag drive auto run`, `autodiag drive auto status` or `autodiag drive auto settings [KEY=VALUE ...]`."


def run(ns: argparse.Namespace) -> Result:
    sub, rest = (ns.args[0], ns.args[1:]) if ns.args else (None, [])
    if sub not in SUBS:
        raise UsageError("bad_usage", f"`drive auto` takes run, status or settings, not {sub or 'nothing'}.", HELP)
    if rest and sub != "settings":
        raise UsageError("bad_usage", f"`drive auto {sub}` takes no extra arguments: {' '.join(rest)}.", HELP)
    if ns.port is not None and sub != "run":
        raise UsageError(
            "bad_flag", f"--port is for `drive auto run`, not `drive auto {sub}`.", "Run it without --port."
        )
    if sub == "settings" and ns.vehicle:
        raise UsageError(
            "bad_flag",
            "--vehicle is not for `drive auto settings`: they are for every car.",
            "Run it without --vehicle.",
        )
    if sub == "settings":
        h = home.require_home(write=bool(rest))
        with live_output() as tee:
            details = auto.cmd_settings(h, rest)
        files = [str(home.config_path(h))] if rest else []
        return Result(
            data={"action": "auto", "details": {"sub": sub, "settings": details}}, text=text_of(tee), files=files
        )
    h = home.require_home(write=sub == "run")
    if sub == "status":
        with live_output() as tee:
            if ns.vehicle:
                print("(--vehicle is not needed: there is one watcher, for the adapter, whichever car it is in)")
            details = auto.cmd_status(h)
        return Result(data={"action": "auto", "details": {"sub": sub, **details}}, text=text_of(tee))
    # run: until Ctrl-C or the service stops it. Its log lines go to stderr as they happen (never kept in memory:
    # it runs for days) and to auto_drive.log in the data home.
    status = auto.cmd_run(
        h, ns.port, out=lambda line, flush=True: print(line, file=sys.stderr, flush=flush), vehicle=ns.vehicle
    )
    files = [str(h / p) for p in (auto.STATE, auto.LOG) if (h / p).exists()]
    return Result(data={"action": "auto", "details": {"sub": sub, "state": status.get("state")}}, files=files)
