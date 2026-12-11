"""`autodiag scorecard`: the used-car purchase scorecard for a car you are looking at. Every standard check starts
pending; a scan, a drive log, the seller's answers and the photo walkthrough fill them in, and a check the scan
couldn't read stays unknown, never "none found". `init` creates the car under the data home's listings/ (or at a
path); the other actions take the car's name (the listings folder first, then vehicles) or its folder. Reports go to the
car's reports/ as new files, never replacing one. See autodiag.purchase.scorecard."""

from __future__ import annotations

import argparse

from autodiag.commands import _purchase as P
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.purchase import scorecard

ACTIONS = ("init", "fill-obd", "set", "status", "grade", "render", "sheet", "handoff")
WRITES = {"init", "fill-obd", "set", "grade", "render", "sheet", "handoff"}
INIT_TEXT = ("trim", "engine", "transmission", "drivetrain", "vin", "url", "source", "location")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="init: create the scorecard (all checks pending). fill-obd: fill the OBD checks from a scan (default: "
        "the newest) and a drive log. set <check_id> <status>: record one check by hand. status: what is still "
        "unknown. grade: compute and save the grade. render: the full HTML report. sheet: the phone offer sheet. "
        "handoff: the one-page mechanic handoff (.html + .txt).",
    )
    parser.add_argument("car", help="the car: a name in the listings or vehicles folder, or its folder")
    parser.add_argument("args", nargs="*", metavar="ARG", help="set: <check_id> <status>")
    g = parser.add_argument_group("init")
    g.add_argument("--year", type=int)
    g.add_argument("--make")
    g.add_argument("--model")
    for f in INIT_TEXT:
        g.add_argument(f"--{f}")
    g.add_argument("--title-status", choices=["clean", "salvage", "rebuilt", "lien", "unknown"])
    g.add_argument("--mileage", type=int)
    g.add_argument("--price", type=int, help="asking price")
    g = parser.add_argument_group("fill-obd")
    g.add_argument("--scan", help="a scan file (.md or .json; default: the newest in the car's scans/)")
    g.add_argument("--log", help="a drive log.csv")
    g = parser.add_argument_group("set")
    g.add_argument("--value")
    g.add_argument("--detail")
    g.add_argument("--supersede", metavar="WHY", help="why a photo-backed concern/fail is overruled")
    parser.add_argument("--all", action="store_true", help="status: list every pending check")
    parser.add_argument("--out", help="render/sheet/handoff: write this exact path instead")


def _argv(ns: argparse.Namespace, d) -> list[str]:
    argv = [ns.action, str(d), *ns.args]
    a = ns.action
    if a == "init":
        for f in ("year", "make", "model", *INIT_TEXT, "mileage", "price"):
            P.opt(argv, f"--{f}", getattr(ns, f))
        P.opt(argv, "--title-status", ns.title_status)
    P.opt(argv, "--scan", ns.scan if a == "fill-obd" else None)
    P.opt(argv, "--log", ns.log if a == "fill-obd" else None)
    if a == "set":
        for f in ("value", "detail", "supersede"):
            P.opt(argv, f"--{f}", getattr(ns, f))
    P.opt(argv, "--all", a == "status" and ns.all)
    P.opt(argv, "--out", ns.out if a in ("render", "sheet", "handoff") else None)
    return argv


def _run(ns: argparse.Namespace) -> Result:
    if ns.args and ns.action != "set":
        raise UsageError(
            "bad_usage",
            f"{ns.action} takes no extra arguments: {' '.join(ns.args)}",
            "See `autodiag scorecard --help`.",
        )
    if ns.action == "init":
        d = P.new_car_dir(ns.car)
        if (d / P.SCORECARD).exists():
            raise UsageError(
                "scorecard_exists",
                f"{d / P.SCORECARD} already exists.",
                "Pick a new name, or work on this car with the other actions.",
            )
    else:
        d = P.car_dir(ns.car, write=ns.action in WRITES)
    run = P.run(
        scorecard,
        _argv(ns, d),
        "scorecard",
        vdir=d,
        error="scorecard_" + ns.action.replace("-", "_"),
        fix="Check the car's files and the arguments (`autodiag scorecard --help`).",
    )
    return Result(data={"action": ns.action, "car": str(d), **P.scorecard_data(d)}, text=run.text, files=run.files)


COMMAND = Command(
    name="scorecard",
    summary="Used-car purchase scorecard: create, fill from a scan, record checks, grade, report, offer sheet.",
    run=_run,
    result_keys=("action", "car", "grade", "checks"),
    add_arguments=_add_arguments,
    example_argv=("status", "fusion"),
    error_argv=("status", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
