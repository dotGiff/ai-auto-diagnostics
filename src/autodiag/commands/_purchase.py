"""Helpers shared by the purchase commands (not a command: the registry skips modules starting with `_`).

A purchase car is a folder holding scorecard.json: a car you are looking at lives in the data home's listings
folder, a car you own in its vehicles folder. A command takes the car as a name (listings first, then vehicles) or
a path, runs the ported module's `main(argv)` once through `run_old`, and reads the saved scorecard back for its
data.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import ModuleType
from typing import Any

from autodiag import home
from autodiag.commands._analysis import OldRun, jsonable, run_old
from autodiag.contract import DataError, UsageError
from autodiag.purchase.scorecard import mask_vin_match

SCORECARD = "scorecard.json"
INIT_FIX = "Start one with `autodiag scorecard init <name> --year <year> --make <make> --model <model>`."


def car_dir(arg: str, *, write: bool = False) -> Path:
    """The folder of an existing purchase car: a path, or a name in the listings folder (then vehicles). A name with
    the folder in front, as `home.car_name` gives it, is that one."""
    h = home.require_home(write=write)
    p = Path(arg).expanduser()
    long = arg.startswith((f"{home.VEHICLES_DIR}/", f"{home.LISTINGS_DIR}/")) and (h / arg).is_dir()
    tried = [h / arg] if long else [p] if p.is_dir() else [home.listings_dir(h) / arg, home.vehicles_dir(h) / arg]
    for d in tried:
        if (d / SCORECARD).is_file():
            return d.resolve()
    where = str(p) if p.is_dir() else f"{home.listings_dir(h)} or {home.vehicles_dir(h)}"
    raise DataError("no_scorecard", f"No {SCORECARD} for {arg!r} in {where}.", INIT_FIX)


def new_car_dir(arg: str) -> Path:
    """The folder `scorecard init` creates: a name goes under listings/; a path is used as given. A name already used
    by a car you own is refused: the purchase commands would find the listing and the car commands the owned car."""
    h = home.require_home(write=True)
    if arg.startswith(f"{home.LISTINGS_DIR}/") and (h / arg).parent == home.listings_dir(
        h
    ):  # `listings/<name>`, wherever this is run from
        arg = arg.partition("/")[2]
    path = Path(arg).expanduser().resolve() if "/" in arg or arg.startswith((".", "~")) else None
    name = path.name if path is not None else home.check_vehicle_name(arg)
    if path is not None:
        refuse_code_checkout(path, h, name)
    if (home.vehicles_dir(h) / name).is_dir():
        raise UsageError(
            "name_taken",
            f"{name!r} is already a car you own ({home.vehicles_dir(h) / name}).",
            f"Pick another name for the listing, like {name}-listing.",
        )
    return path if path is not None else home.listings_dir(h) / name


def refuse_code_checkout(path: Path, h: Path, name: str) -> None:
    """A listing folder must not land in a code checkout or a git repo (other than the data home): its scorecard can
    hold a full VIN, one `git add -A` from a commit (audit C-21)."""
    data_home = h.resolve()
    if path == data_home or data_home in path.parents:
        return
    marker = home.code_checkout_marker(path)
    if marker is None:
        marker = next((f / ".git" for f in (path, *path.parents) if (f / ".git").exists()), None)
    if marker is not None:
        raise DataError(
            "code_checkout",
            f"{path} is inside a code checkout or git repo ({marker} exists). A listing can hold a full VIN, so it "
            "stays out of any repo.",
            f"Give the listing a name instead, like `autodiag scorecard init {name} ...`: it goes under "
            f"{home.listings_dir(h)}.",
        )


def run(
    module: ModuleType,
    argv: list[str],
    command: str,
    *,
    vdir: Path | None,
    error: str,
    fix: str,
    record: str | None = None,
    ok: tuple[int | None, ...] = (0, None),
) -> OldRun:
    """run_old, with the ported parser's own usage errors (exit status 2) as UsageErrors."""
    got = run_old(module, argv, error=error, fix=fix, record=record, vdir=vdir, ok=(*ok, 2))
    if got.status == 2 and 2 not in ok:
        lines = [x for x in got.text.splitlines() if x.strip()]
        cause = lines[-1].split(": error: ", 1)[-1] if lines else "bad arguments"
        raise UsageError("bad_usage", cause, f"See `autodiag {command} --help`.")
    return got


def scorecard_data(d: Path) -> dict[str, Any]:
    """The saved scorecard's grade and checks, as the commands' JSON data."""
    sc = mask_vin_match(json.loads((d / SCORECARD).read_text(encoding="utf-8")))  # VIN last 6 only (ticket 29)
    keep = ("id", "label", "status", "value", "detail", "scan_note", "incomplete", "year_warning")
    checks = [{k: c.get(k) for k in keep if k in c} for c in sc.get("checks") or []]
    return {"grade": jsonable(sc.get("grade") or {}), "checks": checks}


def opt(argv: list[str], flag: str, value: Any) -> None:
    """Append `flag value` (or a bare `flag` for True) when the option was given."""
    if value is None or value is False:
        return
    argv.extend([flag] if value is True else [flag, str(value)])
