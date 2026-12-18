"""`autodiag report`: rewrite the car file, `reports/car-file.md` in the vehicle folder. A status line first, then
open codes, the last scan, open repair items (fix-check and the repair log), Mode 06 and trend summaries and the last
purchase grade. Assembled from what is already saved; no new verdicts, no adapter. Anything not read (a stopped scan,
a code list that wouldn't decode, a clear check not judged, pending scorecard checks) says so, never "none". The car
file is the one report this command replaces; the same files give the same car file. See autodiag.report."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag import config, home, report, views
from autodiag.commands._common import add_vehicle_argument
from autodiag.contract import Command, ExitCode, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "car", nargs="?", metavar="vehicle", help="vehicle folder name, the same as --vehicle (kept for old scripts)"
    )
    add_vehicle_argument(parser)
    parser.add_argument(
        "--out",
        metavar="PATH",
        help="write the car file to this exact path instead (relative to the current folder). Refuses a file that "
        "isn't a car file written by `autodiag report`.",
    )


def _target(ns: argparse.Namespace, vdir: Path) -> Path:
    if ns.out is None:
        return report.car_file_path(vdir)
    if not ns.out.strip():
        raise UsageError(
            "bad_out", "--out is empty.", "Pass a file path to --out, or leave --out off for reports/car-file.md."
        )
    out = Path(ns.out).expanduser().absolute()
    if out.is_symlink():
        raise UsageError(
            "out_is_symlink",
            f"--out {out} is a symlink, so the file it points at is left alone.",
            "Pass the real file's path, or a new path, to --out.",
        )
    if out.is_dir():
        raise UsageError("out_is_folder", f"--out {out} is a folder.", "Pass a file path, like car-file.md.")
    if out.exists() and not report.is_car_file(out):
        raise UsageError(
            "out_exists",
            f"{out} exists and isn't a car file written by `autodiag report`, so it is left alone.",
            "Pass a new path to --out, or leave --out off to write reports/car-file.md in the vehicle folder.",
        )
    return out


def _run(ns: argparse.Namespace) -> Result:
    h = home.require_home(write=True)
    if ns.car and ns.vehicle and ns.car != ns.vehicle:
        raise UsageError(
            "two_vehicles",
            f"report got two cars: {ns.car!r} and --vehicle {ns.vehicle!r}.",
            "Name the car once, with --vehicle.",
        )
    vdir = home.resolve_vehicle(h, config.get("defaults.vehicle", ns.vehicle or ns.car, h))
    out = _target(ns, vdir)
    car = report.build(vdir)
    changed = not (out.is_file() and out.read_text(encoding="utf-8", errors="replace") == car["text"])
    if changed:
        out.parent.mkdir(parents=True, exist_ok=True)
        home.replace_text(out, car["text"])
    text = car["status"] + ("" if changed else f"\ncar file unchanged: {out}")
    return Result(
        data={
            "vehicle": vdir.name,
            "path": str(out),
            "changed": changed,
            "status": car["status"],
            "codes": car["codes"],
            "last_scan": car["last_scan"],
            "open_repairs": car["open_repairs"],
            "purchase_grade": car["purchase_grade"],
        },
        text=text,
        files=[str(out)] if changed else [],
        view=lambda: views.report({"vehicle": vdir.name, "codes": car["codes"]}, text),
    )


COMMAND = Command(
    name="report",
    summary="Rewrite the car file (reports/car-file.md): status, codes, last scan, open repairs, trends, grade.",
    run=_run,
    result_keys=("vehicle", "path", "changed", "status", "codes", "last_scan", "open_repairs", "purchase_grade"),
    add_arguments=_add_arguments,
    example_argv=("kestrel",),
    error_argv=("no-such-car",),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
