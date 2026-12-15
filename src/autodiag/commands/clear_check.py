"""`autodiag clear-check`: were the trouble codes cleared recently? A seller who clears codes hides what was wrong
until the monitors run again. Reads the newest scan (or the one given): miles and warm-ups since the clear and the
monitors not ready, and the scan before it. Read-only; it never clears anything (that is `autodiag clear`). See
autodiag.analysis.clear_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import clear_check
from autodiag.commands._analysis import add_file_argument, add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    add_file_argument(parser, "a scan file")
    parser.add_argument(
        "--for",
        dest="audience",
        choices=["buyer", "owner"],
        default="buyer",
        help="word the verdict for a buyer (default) or the owner",
    )
    parser.add_argument("--speak", action="store_true", help="say the short verdict (only when voice is on)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, listings=True)
    argv = [existing(ns.file, vdir, "scans") if ns.file else str(vdir), "--for", ns.audience]
    if ns.speak:
        argv.append("--speak")
    run = run_old(clear_check, argv, error="no_scan", fix="Run `autodiag scan` first (key on).")
    return result(run, details=run.data)


COMMAND = Command(
    name="clear-check",
    summary="Were the codes cleared recently? Miles and warm-ups since the clear, from the newest scan.",
    run=_run,
    result_keys=("details",),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "kestrel"),
    error_argv=("--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
