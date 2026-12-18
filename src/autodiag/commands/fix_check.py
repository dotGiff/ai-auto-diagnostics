"""`autodiag fix-check`: did the repair hold? `start` records a repair (codes, odometer from the owner, the
baseline scan) in fixes.json and the repair log. `cleared` notes a code clear after it. `status` judges each code
from the scans since the baseline: held, didn't hold, or waiting on its monitor (`--apply` saves the verdict to
fixes.json, profile.md and the repair log). `recipe CODE...` says which monitor proves each code and the drive that
runs it. No adapter. See autodiag.analysis.fix_check."""

from __future__ import annotations

import argparse
import datetime as dt
import re

from autodiag.analysis import fix_check
from autodiag.commands._analysis import add_vehicle_argument, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

CODE = re.compile(r"[PBCU][0-9A-F]{4}")


def _recipe(code: str) -> dict:
    key, mids = fix_check.code_monitor(code.upper())
    m = fix_check.MONITORS[key]
    return {
        "code": code.upper(),
        "monitor": m["name"],
        "continuous": m["continuous"],
        "mode06_mids": list(mids),
        "recipe": m["recipe"],
    }


FIX = "Take a scan first (`autodiag scan`), and record the repair with `fix-check start`."


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action", choices=("start", "cleared", "status", "recipe"), help="start, cleared, status, recipe"
    )
    parser.add_argument("codes", nargs="*", metavar="CODE", help="start/recipe: the trouble codes, e.g. P0420")
    parser.add_argument("--odometer", type=int, help="start/status --apply: miles now, from the owner (never a guess)")
    parser.add_argument("--work", default="", help="start: what was done")
    parser.add_argument("--date", help="start: YYYY-MM-DD (default today)")
    parser.add_argument("--baseline", help="start: scan stem or file (default: newest scan)")
    parser.add_argument("--cleared", action="store_true", help="start: codes were cleared at the repair")
    parser.add_argument("--parts-cost", type=float, default=0.0, help="start: parts cost")
    parser.add_argument("--no-log", action="store_true", help="start: don't add a repair-log row (it exists)")
    parser.add_argument("--anyway", action="store_true", help="start: use a baseline that couldn't read some parts")
    parser.add_argument("--fix", help="cleared/status: the fix id (default: the newest open one)")
    parser.add_argument("--at", help="cleared: YYYY-MM-DDTHH:MM (default: at the repair)")
    parser.add_argument("--scan", help="status: judge as of this scan (default: newest)")
    parser.add_argument("--drives", type=int, help="status: warm-up drives since the repair, when the car has no count")
    parser.add_argument("--apply", action="store_true", help="status: save to fixes.json, profile.md, repair-log.csv")
    add_vehicle_argument(parser)


def _opts(ns: argparse.Namespace, names: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for name in names:
        value = getattr(ns, name)
        flag = "--" + name.replace("_", "-")
        if value is True:
            out.append(flag)
        elif value is not None and value is not False and value != "":  # 0 is a count (0 == False in Python)
            out += [flag, str(value)]
    return out


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "recipe":
        if not ns.codes:
            raise UsageError(
                "no_codes", "recipe needs one or more codes.", "Pass codes, e.g. `fix-check recipe P0420`."
            )
        bad = [c for c in ns.codes if not CODE.fullmatch(c.upper())]
        if bad:
            raise UsageError("bad_code", f"Not a trouble code: {', '.join(bad)}.", "Pass codes like P0420 or U0100.")
        run = run_old(fix_check, ["recipe", *ns.codes], error="unknown_code", fix="Pass OBD-II codes like P0420.")
        return result(run, action="recipe", details=[_recipe(c) for c in ns.codes])
    vdir = vehicle_dir(ns, write=ns.action != "status" or ns.apply)
    if ns.action == "start":
        if not ns.codes or ns.odometer is None:
            raise UsageError(
                "start_needs_codes_and_miles",
                "start needs the repaired codes and --odometer.",
                "Pass the codes and the odometer from the owner, e.g. `start P0420 --odometer 100000`.",
            )
        bad = [c for c in ns.codes if not CODE.fullmatch(c.upper())]
        if bad:
            raise UsageError("bad_code", f"Not a trouble code: {', '.join(bad)}.", "Pass codes like P0420 or U0100.")
        if ns.date:
            try:
                dt.date.fromisoformat(ns.date)
            except ValueError:
                raise UsageError("bad_date", f"--date {ns.date} isn't a date.", "Pass YYYY-MM-DD.") from None
        if ns.odometer <= 0:
            raise UsageError("bad_odometer", "--odometer must be above 0.", "Pass the miles from the owner.")
        argv = ["start", str(vdir), "--codes", *ns.codes, "--odometer", str(ns.odometer)]
        argv += _opts(ns, ("work", "date", "baseline", "cleared", "parts_cost", "no_log", "anyway"))
        record = None
    elif ns.action == "cleared":
        argv, record = ["cleared", str(vdir), *_opts(ns, ("fix", "at"))], None
    else:
        if ns.apply and ns.odometer is None:
            raise UsageError(
                "apply_needs_odometer",
                "--apply needs --odometer.",
                "Ask the owner for the odometer reading; never guess it.",
            )
        argv = ["status", str(vdir), *_opts(ns, ("fix", "scan", "drives", "apply", "odometer"))]
        record = "evaluate"
    run = run_old(fix_check, argv, error="fix_check_failed", fix=FIX, record=record, vdir=vdir)
    return result(run, action=ns.action, details=run.data)


COMMAND = Command(
    name="fix-check",
    summary="Did the repair hold? Record a repair, then judge each code from the scans since.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("status", "--vehicle", "kestrel"),
    error_argv=("status", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
