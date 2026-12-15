"""`autodiag maintenance`: what service is due. `due --odometer N` lists due, overdue and unknown items from the car's
maintenance.json schedule (built from the owner's manual) against the repair log. `log ITEM --odometer N` adds a done
service to the repair log. `show` prints the schedule with its sources. The odometer always comes from the owner or a
receipt (it isn't read over OBD). No adapter. See autodiag.analysis.maintenance."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag.analysis import maintenance
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

FIX = "Check the item id (`maintenance show`), the odometer (miles, from the owner) and dates (YYYY-MM-DD)."
NO_SCHEDULE = "Write the car's maintenance.json from the owner's manual (see the maintenance skill), then retry."


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("due", "log", "show"), help="due, log (a done service) or show")
    parser.add_argument("item", nargs="?", help="log: the item id from `maintenance show`")
    parser.add_argument("--odometer", help="due/log: miles, from the owner or the receipt (required)")
    parser.add_argument("--date", help="due: today; log: the date the work was done (YYYY-MM-DD, default today)")
    parser.add_argument("--severe", action="store_true", help="due: use the special operating conditions schedule")
    parser.add_argument("--explain", action="store_true", help="due: show which repair-log row each item matched")
    parser.add_argument("--note", default="", help="log: free text for the notes column (shop, parts, price)")
    parser.add_argument("--schedule", help="schedule JSON (default: the vehicle's maintenance.json)")
    parser.add_argument("--log", help="repair log CSV (default: the vehicle's repair-log.csv)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=ns.action == "log")
    schedule = existing(ns.schedule, vdir, ".") if ns.schedule else str(vdir / "maintenance.json")
    if not (vdir / "maintenance.json").is_file() and not ns.schedule:
        raise UsageError("no_schedule", f"No maintenance schedule at {schedule}.", NO_SCHEDULE)
    if ns.action == "show":
        run = run_old(
            maintenance,
            ["show", str(vdir), "--schedule", schedule],
            error="bad_schedule",
            fix=NO_SCHEDULE,
            record="load_schedule",
        )
        return result(run, action="show", details=run.data)
    if ns.odometer is None:
        raise UsageError(
            "no_odometer",
            "--odometer is required: it isn't available over OBD.",
            "Ask the owner for the odometer reading (or read it off the receipt) and pass it.",
        )
    opts = ["--odometer", ns.odometer, "--schedule", schedule, *(["--date", ns.date] if ns.date else [])]
    if ns.log:
        opts += ["--log", existing(ns.log, vdir, ".")]
    if ns.action == "log":
        if not ns.item:
            raise UsageError("no_item", "log needs the item id.", "Pass an item id from `maintenance show`.")
        run = run_old(
            maintenance, ["log", str(vdir), ns.item, *opts, "--note", ns.note], error="bad_service", fix=FIX, vdir=vdir
        )
        log = Path(opts[opts.index("--log") + 1]) if "--log" in opts else vdir / "repair-log.csv"
        run.files = sorted({*run.files, str(log)})
        return result(run, action="log", details=None)
    opts += [*(["--severe"] if ns.severe else []), *(["--explain"] if ns.explain else [])]
    run = run_old(maintenance, ["due", str(vdir), *opts], error="bad_due", fix=FIX, record="due_list")
    return result(run, action="due", details=run.data)


COMMAND = Command(
    name="maintenance",
    summary="Service due at the owner's odometer, from the car's schedule and repair log; log a done service.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("due", "--odometer", "200000", "--date", "2026-12-08", "--vehicle", "kestrel"),
    error_argv=("due", "--odometer", "200000", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
