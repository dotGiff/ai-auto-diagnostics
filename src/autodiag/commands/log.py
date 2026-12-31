"""`autodiag log`: the Mode 01 logger (optionally with the make profile's enhanced columns). See
autodiag.capture.log."""

from __future__ import annotations

import argparse
import re

from autodiag import home
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter, wait_for_adapter
from autodiag.capture import log as log_mod
from autodiag.capture import triggers
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.drive import log_car, unfiled

TEST_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("test", help="test name, used in the file name (e.g. warm_idle_2500, test_drive)")
    parser.add_argument("seconds", nargs="?", type=float, default=300.0, help="how long to log (default 300)")
    parser.add_argument(
        "--wait",
        nargs="?",
        type=float,
        const=600.0,
        default=0.0,
        metavar="S",
        help="wait up to S seconds (default 600) for the adapter and key on before logging",
    )
    parser.add_argument("--cue", metavar="TEXT", help="say TEXT once the first row is saved")
    parser.add_argument("--out", metavar="PATH", help="write exactly this CSV (refuses to overwrite)")
    parser.add_argument("--enhanced", action="store_true", help="also log the make profile's Mode 22 columns")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    if not TEST_NAME.fullmatch(ns.test):
        raise UsageError(
            "bad_test_name",
            f"Test name {ns.test!r} can't be used in a file name.",
            "Use lowercase letters, digits, _ and - (e.g. warm_idle_2500).",
        )
    if ns.seconds <= 0:
        raise UsageError("bad_seconds", f"Seconds must be above 0, got {ns.seconds:g}.", "Pass e.g. 300.")
    h = home.require_home(write=True)
    held = unfiled.held_folder(h, ns.out)  # `drive start`'s logger: which car it is, is read from the car
    vdir = held or vehicle_dir(ns, write=True, listings=True)
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("log_failed", ADAPTER_FIX):
        if ns.wait:
            e = log_mod.wait_for_car(ns.wait, lambda left: wait_for_adapter(setting, lock_path, left))
        else:
            e = open_adapter(setting, lock_path)
        with e:
            path, rows, secs = log_mod.run(
                e,
                vdir,
                ns.test,
                ns.seconds,
                out=ns.out,
                cue=ns.cue,
                enhanced=ns.enhanced,
                primed=bool(ns.wait),
                car=log_car.LogCar(e, h, held) if held else None,
            )
    caps = [str(p) for p in triggers.captures_for(path)]
    data = {"log": str(path), "rows": rows, "seconds": round(secs, 1), "captures": caps}
    return Result(data=data, text=text_of(tee), files=[str(path), *caps])


COMMAND = Command(
    name="log",
    summary="Log Mode 01 live data to logs/<date>_<test>.csv (optionally the make profile's enhanced columns).",
    run=_run,
    result_keys=("log", "rows", "seconds", "captures"),
    add_arguments=_add_arguments,
    example_argv=("warm_idle", "1", "--vehicle", "demo-car"),
    error_argv=("warm_idle", "1", "--vehicle", "demo-car", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=log_mod.__doc__,
)
