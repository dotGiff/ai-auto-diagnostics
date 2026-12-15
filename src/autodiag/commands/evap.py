"""`autodiag evap`: EVAP (fuel vapor) verdicts, no adapter. `scan` reads a scan's evap codes, evap monitor and Mode 06
evap tests, judged per real test. `log` reads a drive log's purge and tank pressure. `monitor` explains why the evap
monitor hasn't run across the saved scans and logs, and how to get it to run. See autodiag.analysis.evap_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import evap_check
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

RECORD = {"scan": "scan_report", "log": "log_report", "monitor": "monitor_report"}


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=tuple(RECORD), help="scan, log or monitor")
    parser.add_argument("file", nargs="?", help="scan: a scan file; log: a log.csv (default: the newest)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns)
    if ns.file and ns.action == "monitor":
        raise UsageError("no_file_for_monitor", "monitor reads every scan and log.", "Leave the file out.")
    argv = [ns.action, str(vdir)]
    if ns.file:
        argv.append(existing(ns.file, vdir, "scans" if ns.action == "scan" else "logs"))
    fix = "Run `autodiag scan` first, or for `log` record a drive with `autodiag log`."
    run = run_old(evap_check, argv, error="evap_failed", fix=fix, record=RECORD[ns.action])
    return result(run, action=ns.action, details=run.data)


COMMAND = Command(
    name="evap",
    summary="EVAP verdicts: a scan's evap tests, a drive log's purge, and why the evap monitor hasn't run.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("scan", "--vehicle", "kestrel"),
    error_argv=("scan", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
