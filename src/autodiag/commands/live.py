"""`autodiag live [seconds]`: print coolant, RPM and total fuel trims (both banks) once a second, for `seconds` or
until Ctrl-C. Nothing is saved; use `autodiag log` for a CSV. Raw Mode 01 through the guarded session.
Ported from the old repo's `obd_log --watch`. See autodiag.capture.log.watch."""

from __future__ import annotations

import argparse

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import log as log_mod
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError, UserError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("seconds", nargs="?", type=float, help="how long to watch (default: until Ctrl-C)")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    if ns.seconds is not None and ns.seconds <= 0:
        raise UsageError("bad_seconds", f"Seconds must be above 0, got {ns.seconds:g}.", "Pass e.g. 30.")
    try:
        vdir = vehicle_dir(ns, listings=True)
    except UserError:  # only a hint about the car's protocol: live needs no vehicle
        vdir = None
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("live_failed", ADAPTER_FIX), open_adapter(setting, lock_path) as e:
        n, last = log_mod.watch(e, ns.seconds, vdir)
    return Result(data={"readings": n, "last": last}, text=text_of(tee))


COMMAND = Command(
    name="live",
    summary="Print coolant, RPM and fuel trims once a second (nothing saved).",
    run=_run,
    result_keys=("readings", "last"),
    add_arguments=_add_arguments,
    example_argv=("1",),
    error_argv=("1", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=__doc__,
)
