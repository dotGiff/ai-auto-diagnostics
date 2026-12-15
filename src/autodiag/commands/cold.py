"""`autodiag cold`: cold-start verdict from a saved log that starts at key-on with a cold engine: the coolant and
intake-air sensors agree after a soak, warm-up rate, and fuel trims while cold (compared with a warm-idle log when
given). No adapter. See autodiag.analysis.cold_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import cold_check
from autodiag.commands._analysis import add_file_argument, add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    add_file_argument(parser, "a cold-start log.csv")
    parser.add_argument("--warm", metavar="CSV", help="a warm-idle log to compare trims with (e.g. test B)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, listings=True)
    argv = [str(vdir), *([existing(ns.file, vdir, "logs")] if ns.file else [])]
    if ns.warm:
        argv += ["--warm", existing(ns.warm, vdir, "logs")]
    fix = "Log a cold start first (`autodiag log` at key-on after the car sat overnight), or pass the log's path."
    run = run_old(cold_check, argv, error="no_log", fix=fix, record="analyse")
    return result(run, details=run.data)


COMMAND = Command(
    name="cold",
    summary="Cold-start verdict from a saved key-on log: sensors after a soak, warm-up, cold fuel trims.",
    run=_run,
    result_keys=("details",),
    add_arguments=_add_arguments,
    example_argv=("2026-12-01_test_drive.csv", "--vehicle", "kestrel"),
    error_argv=("--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
