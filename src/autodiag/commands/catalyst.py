"""`autodiag catalyst`: is a catalytic converter failing, and is it safe to replace yet? Reads the saved scans (codes,
catalyst monitor, Mode 06 catalyst tests and their trend), a cruise log's downstream O2 switching, and the gate
before any converter: misfires and lean running fixed first (test B). No adapter. See autodiag.analysis.cat_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import cat_check
from autodiag.commands._analysis import add_file_argument, add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    add_file_argument(parser, "a cruise log.csv for O2 switching")
    parser.add_argument("--test-b", metavar="LOG", help="test B log for the lean gate (default: newest *2500* log)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns)
    argv = [str(vdir), *([existing(ns.file, vdir, "logs")] if ns.file else [])]
    if ns.test_b:
        argv += ["--test-b", existing(ns.test_b, vdir, "logs")]
    run = run_old(cat_check, argv, error="catalyst_failed", fix="Run `autodiag scan` first.", record="analyse")
    return result(run, details=run.data)


COMMAND = Command(
    name="catalyst",
    summary="Catalytic converter verdict from saved scans and logs, and the gate before replacing one.",
    run=_run,
    result_keys=("details",),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "kestrel"),
    error_argv=("--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
