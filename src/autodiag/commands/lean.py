"""`autodiag lean`: lean and vacuum-leak verdicts from saved logs (no adapter). `trims` judges test B (warm idle, then
about 2,500 RPM, then idle; a log from `autodiag log`) by where the fuel trims go: a vacuum leak is lean at idle and
near zero at 2,500. `spray` lists the hits in a leak-hunt or spray log (wideband lambda, else fuel trims) and, with
marks files, what each marked spot did. `mark LABEL` writes the time and a label beside the log of the leak hunt that
runs, or of the last one, and says which log and car that is: the default vehicle is never used for it. The marks stay
with the log when it is filed or moved to another car. See autodiag.analysis.lean_check."""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

from autodiag import home
from autodiag.analysis import lean_check
from autodiag.capture import which_car
from autodiag.commands import _which
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError
from autodiag.drive import hunts, unfiled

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
    parser.add_argument(
        "--log", metavar="FILE", help="mark: the log it belongs to (default: the leak hunt that runs, or the last one)"
    )
    add_vehicle_argument(parser)


def _car_of(h: Path, log: Path) -> Path | None:
    """The saved car `log` is of, None when that isn't sure or it is in no car's folder."""
    if unfiled.held_folder(h, log):
        return unfiled.known(h, log)
    folder = log.resolve().parent.parent
    return next((p for p in unfiled.cars(h).values() if p.resolve() == folder), None)


def _is_of(h: Path, log: Path, typed: Path) -> bool:
    """Does `log` belong to the car the user typed? Also one that waits in unfiled/, when that car may be its car."""
    if not unfiled.held_folder(h, log):
        car = _car_of(h, log)
        return car is not None and car.resolve() == typed.resolve()
    facts, key = unfiled.read_facts(log), unfiled.key_of(h, typed)
    if facts.get("typed") == key and unfiled.known(h, log) is None:
        return True
    named = facts.get("vin") == which_car.MATCH and key in facts["cars"]
    if unfiled.known(h, log) is None and facts.get("typed") and not named:
        return False  # started for another car, and its VIN doesn't say it is this one
    # `unsure` (the car stopped answering partway) doesn't rule the car out
    car = unfiled.known(h, log) or unfiled.decide(h, {**facts, "typed": key, "unsure": None}).folder
    return car is not None and unfiled.key_of(h, car) == key


def _ask_for_log(logs: list[Path], why: str, at: str) -> DataError:
    listed = ", ".join(map(str, logs[:8])) + (f" and {len(logs) - 8} more" if len(logs) > 8 else "")
    fix = f"Name it: `autodiag lean mark <label> --at {at} --log <file>`. The logs: {listed}."
    return DataError("which_leak_hunt", why, fix)


def _named_log(h: Path, name: str, typed: Path | None, at: str) -> Path:
    """The log `--log` names: a path, or the name of a log in a car's folder or unfiled/."""
    path = Path(name).expanduser()
    if path.is_file():
        return path.absolute()
    found = hunts.named(h, path.name if path.suffix == ".csv" else f"{path.name}.csv")
    found = [p for p in found if typed is None or _is_of(h, p, typed)]
    if len(found) > 1:
        raise _ask_for_log(found, f"{len(found)} logs are named {found[0].name}.", at)
    if not found:
        raise DataError("file_not_found", f"No log {name}.", "Pass the log's path, or leave --log out.")
    return found[0]


def _marked_log(h: Path, typed: Path | None, at: str) -> Path | None:
    """The leak hunt a mark belongs to: the last one that started, which is the one that runs if one does. None: the
    car named with `--vehicle` has none on record."""
    for logs in hunts.noted(h):
        if logs := [p for p in logs if typed is None or _is_of(h, p, typed)]:
            if len(logs) > 1:
                raise _ask_for_log(
                    logs, f"The last leak hunt is {logs[0].name}, and {len(logs)} logs have that name.", at
                )
            return logs[0]
    if typed:
        return None
    logs = hunts.on_disk(h)
    if len(logs) > 1:
        raise _ask_for_log(logs, f"There are {len(logs)} leak hunts, and nothing says which was the last one.", at)
    if not logs:
        raise DataError(
            "no_leak_hunt",
            "There is no leak hunt to add a mark to.",
            "Start one first (`autodiag leak-hunt`, or `autodiag log spray_hunt`), or name the car with --vehicle.",
        )
    return logs[0]


def _mark(ns: argparse.Namespace) -> Result:
    if not ns.args:
        raise UsageError("no_label", "mark needs a label.", 'Pass what you sprayed, e.g. `lean mark "intake front"`.')
    at = ns.at or f"{dt.datetime.now():%H:%M:%S}"
    h, typed = _which.typed_car(ns)
    with unfiled.filing_lock(h) as ours:  # so the log isn't filed between finding it and writing beside it
        if not ours:
            raise DataError(
                "busy", "Another autodiag command is filing a log just now.", f"Run this again with `--at {at}`."
            )
        log = _named_log(h, ns.log, typed, at) if ns.log else _marked_log(h, typed, at)
        argv = ["mark", *ns.args, "--at", at, *(["--log", str(log)] if log else ["--dir", str(typed)])]
        run = run_old(lean_check, argv, error="bad_mark", fix="Pass --at as HH:MM:SS.", vdir=None if log else typed)
        if log:  # not a look at the whole folder: the log grows meanwhile, and `log --out` can be anywhere
            run.files = [str(log.with_name(f"{log.stem}{lean_check.MARKS}"))]
        car = _car_of(h, log) if log else typed
    if log is None:
        said = (
            f"Car: {home.car_name(car)}. No leak hunt of it is on record, so the mark is in the car's marks for today."
        )
    elif car:
        said = f"Log: {log}\nCar: {home.car_name(car)}"
    elif unfiled.held_folder(h, log):
        said = f"Log: {log}\nIt isn't sure yet which car this is. The marks are filed with the log."
    else:
        said = f"Log: {log}"
    run.text += f"\n{said}"
    details = {"label": " ".join(ns.args), "log": str(log) if log else None, "car": home.car_name(car) if car else None}
    return result(run, action="mark", details=details)


def _folder_of(ns: argparse.Namespace) -> Path | None:
    """For a log named by its path, in a car's folder or unfiled/: that folder, so the default car isn't used."""
    log = Path(ns.args[0]).expanduser() if ns.args and not ns.vehicle else None
    if log is None or not log.is_file():
        return None
    h, log = home.require_home(), log.absolute()
    return log.parent.parent if unfiled.held_folder(h, log) else _car_of(h, log)


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "mark":
        return _mark(ns)
    vdir = _folder_of(ns) or vehicle_dir(ns)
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
