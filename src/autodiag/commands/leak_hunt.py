"""`autodiag leak-hunt [minutes]`: hunt for a vacuum leak at idle. Spray carb cleaner around the intake; when the
short-term fuel trims or wideband lambda drop sharply it says "Hit. bank N". Fan and idle-up cycles are ignored.
Every sample goes to <vehicle>/logs/<date>_<HHMM>_leak_hunt.csv. Needs PIDs 0C, 10, 06, 08, 34 and 38. Read-only.
See autodiag.capture.leak_hunt."""

from __future__ import annotations

import argparse

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import leak_hunt
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("minutes", nargs="?", type=float, default=30.0, help="how long to hunt (default 30)")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    if ns.minutes <= 0:
        raise UsageError("bad_minutes", f"Minutes must be above 0, got {ns.minutes:g}.", "Pass e.g. 20.")
    vdir = vehicle_dir(ns, write=True)
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("leak_hunt_failed", ADAPTER_FIX), open_adapter(setting, lock_path) as e:
        path, rows, hits = leak_hunt.run(e, vdir, ns.minutes)
    return Result(data={"log": str(path), "rows": rows, "hits": hits}, text=text_of(tee), files=[str(path)])


COMMAND = Command(
    name="leak-hunt",
    summary="Hunt for a vacuum leak at idle: says when the fuel trims drop as you spray (logs every sample).",
    run=_run,
    result_keys=("log", "rows", "hits"),
    add_arguments=_add_arguments,
    example_argv=("0.01", "--vehicle", "demo-car"),
    error_argv=("0.01", "--vehicle", "demo-car", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=__doc__,
)
