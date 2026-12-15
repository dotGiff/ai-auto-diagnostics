"""`autodiag lean`: lean and vacuum-leak verdicts from saved logs (no adapter). `trims` judges test B (warm idle, then
about 2,500 RPM, then idle; a log from `autodiag log`) by where the fuel trims go: a vacuum leak is lean at idle and
near zero at 2,500. `spray` lists the hits in a leak-hunt or spray log (wideband lambda, else fuel trims) and, with
marks files, what each marked spot did. `mark LABEL` appends the time and a label to today's
logs/<date>_spray_marks.txt while you spray. See autodiag.analysis.lean_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import lean_check
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

FIX = "Record the log first (`autodiag log` for test B, `autodiag leak-hunt` to hunt), or pass the log's path."


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=("trims", "spray", "mark"),
        help="trims: test B verdict. spray: hits in a leak-hunt log. mark: note a sprayed spot now (or --at)",
    )
    parser.add_argument(
        "args", nargs="*", metavar="ARG", help="trims/spray: a log.csv (default: the newest matching log); mark: label"
    )
    parser.add_argument("--marks", action="append", metavar="FILE", help="spray: a marks file (repeatable)")
    parser.add_argument("--at", metavar="HH:MM:SS", help="mark: the time of the mark (default now)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=ns.action == "mark")
    if ns.action == "mark":
        if not ns.args:
            raise UsageError(
                "no_label", "mark needs a label.", 'Pass what you sprayed, e.g. `lean mark "intake front"`.'
            )
        argv = ["mark", *ns.args, "--dir", str(vdir), *(["--at", ns.at] if ns.at else [])]
        run = run_old(lean_check, argv, error="bad_mark", fix="Pass --at as HH:MM:SS.", vdir=vdir)
        return result(run, action="mark", details={"label": " ".join(ns.args)})
    if len(ns.args) > 1:
        raise UsageError("too_many_logs", f"{ns.action} takes one log, got {len(ns.args)}.", "Pass one log.csv.")
    argv = [ns.action, str(vdir), *[existing(a, vdir, "logs") for a in ns.args]]
    for m in ns.marks or []:
        argv += ["--marks", existing(m, vdir, "logs")]
    record = "analyse_trims" if ns.action == "trims" else "analyse_spray"
    run = run_old(lean_check, argv, error="no_log", fix=FIX, record=record)
    return result(run, action=ns.action, details=run.data)


COMMAND = Command(
    name="lean",
    summary="Lean and vacuum-leak verdicts from saved logs: test B trims, spray-test hits, spray marks.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("trims", "--vehicle", "kestrel"),
    error_argv=("trims", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
