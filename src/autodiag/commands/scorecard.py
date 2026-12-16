"""`autodiag scorecard`: the used-car purchase scorecard for a car you are looking at. Every standard check starts
pending; a scan, a drive log, the seller's answers and the photo walkthrough fill them in, and a check the scan
couldn't read stays unknown, never "none found". `init` creates the car under the data home's listings/ (or at a
path); the other actions take the car's name (the listings folder first, then vehicles) or its folder. Reports go to the
car's reports/ as new files, never replacing one. See autodiag.purchase.scorecard."""

from __future__ import annotations

import argparse
import re
from functools import partial
from pathlib import Path

from autodiag import views
from autodiag.commands import _purchase as P
from autodiag.commands.car import vin_check_digit_ok
from autodiag.commands.nhtsa import VIN
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError
from autodiag.purchase import scorecard

ACTIONS = ("init", "fill-obd", "set", "vin", "status", "grade", "render", "sheet", "handoff")
WRITES = {"init", "fill-obd", "set", "vin", "grade", "render", "sheet", "handoff"}
VIN_SOURCES = ("listing", "seller", "title")
INIT_TEXT = ("trim", "engine", "transmission", "drivetrain", "vin", "url", "source", "location")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="init: create the scorecard (all checks pending). fill-obd: fill the OBD checks from a scan (default: "
        "the newest) and a drive log. set <check_id> <status>: record one check by hand. vin <VIN> --source "
        "listing|seller|title: record the VIN the scan is compared with and where it came from. status: what is still "
        "unknown. grade: compute and save the grade. render: the full HTML report. sheet: the phone offer sheet. "
        "handoff: the one-page mechanic handoff (.html + .txt).",
    )
    parser.add_argument("car", help="the car: a name in the listings or vehicles folder, or its folder")
    parser.add_argument("args", nargs="*", metavar="ARG", help="set: <check_id> <status>. vin: <VIN>")
    g = parser.add_argument_group("init")
    g.add_argument("--year", type=int)
    g.add_argument("--make")
    g.add_argument("--model")
    for f in INIT_TEXT:
        if f == "source":
            g.add_argument("--source", help="init: where the listing is from. vin: listing, seller or title")
        else:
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
    P.opt(argv, "--source", ns.source if a == "vin" else None)
    P.opt(argv, "--all", a == "status" and ns.all)
    P.opt(argv, "--out", ns.out if a in ("render", "sheet", "handoff") else None)
    return argv


def _existing(arg: str | None, d: Path, sub: str, flag: str) -> str | None:
    """A file option as given, else under the car folder or its <sub>/ (a scan may name either twin)."""
    if arg is None:
        return None
    p = Path(arg).expanduser()
    for c in (p, d / p, d / sub / p.name):
        twins = (c, c.with_suffix(".md"), c.with_suffix(".json")) if sub == "scans" else (c,)
        if any(t.is_file() for t in twins):
            return str(c)
    raise DataError(
        "file_not_found",
        f"No file at {arg} (looked as given and in {d / sub}).",
        f"Pass an existing file to {flag}, or leave {flag} out for the newest in the car's {sub} folder.",
    )


def _check_set(args: list[str], d: Path) -> None:
    if len(args) != 2:
        raise UsageError("bad_usage", "set takes <check_id> <status>.", "See `autodiag scorecard --help`.")
    ids = [c["id"] for c in scorecard.load(d).get("checks", [])]
    if args[0] not in ids:
        raise UsageError(
            "unknown_check",
            f"Unknown check {args[0]!r}. Known: {', '.join(ids)}.",
            "Pick a check id from `autodiag scorecard status <car> --all`.",
        )


def _valid_vin(raw: str) -> str:
    """`raw` without spaces or dashes, upper case, or UsageError: 17 letters and digits (no I, O or Q) and, for a
    North American VIN, a check digit that matches. `vin` and `init --vin` share it (ticket 29)."""
    vin = re.sub(r"[\s-]", "", raw or "").upper()
    if not VIN.fullmatch(vin):
        raise UsageError(
            "bad_vin",
            "A VIN is 17 letters and digits (no I, O or Q).",
            "Pass the full VIN from the listing, the title or the door sticker.",
        )
    if vin[0] in "12345" and not vin_check_digit_ok(vin):
        raise UsageError(
            "bad_vin",
            "The VIN's check digit (position 9) doesn't match: a character is likely mistyped.",
            "Compare each character with the title or the door sticker and pass it again.",
        )
    return vin


def _check_vin(ns: argparse.Namespace) -> None:
    if len(ns.args) != 1:
        raise UsageError(
            "bad_usage", "vin takes one VIN.", "Run `autodiag scorecard vin <car> <VIN> --source listing|seller|title`."
        )
    vin = _valid_vin(ns.args[0])
    if ns.source not in VIN_SOURCES:
        raise UsageError(
            "bad_source",
            "vin needs --source listing, seller or title: where the VIN came from"
            + (f" (got {ns.source!r})." if ns.source else "."),
            "Add --source listing, --source seller or --source title.",
        )
    ns.args = [vin]


def _run(ns: argparse.Namespace) -> Result:
    if ns.args and ns.action not in ("set", "vin"):
        raise UsageError(
            "bad_usage",
            f"{ns.action} takes no extra arguments: {' '.join(ns.args)}",
            "See `autodiag scorecard --help`.",
        )
    if ns.action == "init":
        if ns.vin is not None:
            ns.vin = _valid_vin(ns.vin)
        d = P.new_car_dir(ns.car)
        if (d / P.SCORECARD).exists():
            raise UsageError(
                "scorecard_exists",
                f"{d / P.SCORECARD} already exists.",
                "Pick a new name, or work on this car with the other actions.",
            )
    else:
        d = P.car_dir(ns.car, write=ns.action in WRITES)
    if ns.action == "fill-obd":
        ns.scan = _existing(ns.scan, d, "scans", "--scan")
        ns.log = _existing(ns.log, d, "logs", "--log")
    if ns.action == "set":
        _check_set(ns.args, d)
    vin_warning = None
    if ns.action == "vin":
        _check_vin(ns)
        vin_warning = scorecard.vin_from_scan_warning(d, scorecard.load(d), ns.args[0])
    run = P.run(
        scorecard,
        _argv(ns, d),
        "scorecard",
        vdir=d,
        error="scorecard_" + ns.action.replace("-", "_"),
        fix="Check the car's files and the arguments (`autodiag scorecard --help`).",
    )
    data = {"action": ns.action, "car": str(d), **P.scorecard_data(d)}
    if ns.action == "vin":  # the last 6 only, never the full VIN
        data.update(vin_ending=ns.args[0][-6:], vin_source=ns.source, warning=vin_warning)
    view = None
    if ns.action in ("status", "grade") and run.text:
        view = partial(views.graded_panel, run.text, (data.get("grade") or {}).get("letter"))
    return Result(data=data, text=run.text, files=run.files, view=view)


COMMAND = Command(
    name="scorecard",
    summary="Used-car purchase scorecard: create, fill from a scan, record checks, grade, report, offer sheet.",
    run=_run,
    result_keys=("action", "car", "grade", "checks"),
    add_arguments=_add_arguments,
    example_argv=("status", "kestrel"),
    error_argv=("status", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
