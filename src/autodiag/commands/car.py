"""`autodiag car new`: create a car you own in the data home's vehicles folder, with its profile.md (year, make, model,
trim, the last 6 of the VIN). Refuses a car that already exists. Takes only the last 6 VIN characters, never a full
VIN. A field you leave out is written as "not set". `--set-default` also makes it the default vehicle in config.toml;
without it, config.toml is not touched. A car you are thinking of buying goes under listings/ with `autodiag
scorecard init` instead.

`autodiag car which`: read the VIN of the car the adapter is plugged into and say which saved car has it, owned or a
listing. Read-only, and it saves nothing. A saved car is known by the VIN in its profile.md, its scorecard.json or its
newest scan. Once a scan gave the car's own VIN, an advertised one (from a listing, seller or title) no longer counts.
`answer` is one of:
  match     one saved car has this VIN (`car`)
  unknown   no saved car has it; the text names the command that adds the car
  no_vin    the car gave no VIN; `reason` is no_answer, refused or garbled
  several   more than one saved car has it (`cars`)
  disagree  a folder has this VIN in one file and another VIN in a second file (`disagree`)
Its `--json` keys: answer, reason, vin_ending, car, name, cars, disagree, adapter_restored.

`autodiag car file`: say which car a drive, a log or a scan is of. Each drive is filed under its car by itself when it
ends; one whose car isn't sure waits in the data home's unfiled folder.
  car file                             list the drives that wait and what is known about each, and file any that are
                                       ready
  car file <name> [<drive>]            file the drive under this car (owned or a listing). During the drive it is saved
                                       and filed when the drive ends. Without <drive>: the one that waits. The other
                                       drives with the same VIN, when no saved car has it, go along
  car file <name> <drive> --from <car> move a drive that is under the wrong car: its own files, and the marks made
                                       during it
A file is never replaced. Its `--json` keys: waiting (each drive's name, path, rows, vin_ending, cars and question),
filed (drive, car, path), saved (drives filed once they end), marks_left (with --from: files with marks that may be of
that log and stay under the old car).

Keys that belong to another action are null. Only the last 6 characters of a VIN are ever shown."""

from __future__ import annotations

import argparse
import os
import re
import tomllib
from pathlib import Path

from autodiag import config, home, vin_check
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.analysis import lean_check
from autodiag.capture import which_car
from autodiag.commands._common import live_output, text_of
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError, UserError
from autodiag.drive import notes, unfiled
from autodiag.makes import MAKE_LINE
from autodiag.vin_check import vin_check_digit_ok

ACTIONS = ("new", "which", "file")
NEW_KEYS = ("profile", "year", "make", "model", "trim", "default_set")  # null in another action's result
WHICH_KEYS = ("answer", "reason", "cars", "disagree", "adapter_restored")  # as above
FILE_KEYS = ("waiting", "filed", "saved", "marks_left")  # as above
NEEDED = ("year", "make", "model")  # by `new`
NOT_SET = "not set"
VIN_LEN = 17
VIN_ENDING_LEN = 6
VIN_ENDING = re.compile(r"^[A-HJ-NPR-Z0-9]{6}$")
MAX_TEXT = 60
MAX_NAME = 64
# Full-VIN detection (personal-data rule: autodiag never saves a full VIN).
# - Inside one word (text between spaces, or between hyphens in a folder name) with its other characters taken
#   out, any 17 VIN characters are a VIN: "1ABC-DE12/FGH..." is refused.
# - A whole value that is 17 VIN characters once everything but letters and digits is taken out is a VIN.
# - Across words (and across the joined year, make, model and trim) a 17-character run counts only when it ends in 3
#   digits and its check digit (position 9, 49 CFR 565) is right. Real model names like "Savana 3500 Cutaway 177"
#   would otherwise read as VINs. The cost: a VIN without a valid check digit (most non-North-American VINs), split
#   across words, can get through. The owner's own care is the last check there.
VIN_CHARS = re.compile(r"(?=([A-HJ-NPR-Z0-9]{17}))")
NOT_ALNUM = re.compile(r"[^A-Z0-9]")
EXAMPLES = {"--make": "Example", "--model": '"Demo Wagon"', "--trim": "Base"}
YEARS = range(1900, 2101)
DEFAULT_LINE = re.compile(r"^\s*#?\s*vehicle\s*=.*$")
SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(#.*)?$")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="new: create the car's folder and profile.md; which: read the VIN and say which saved car is plugged in; "
        "file: say which car a drive is of",
    )
    parser.add_argument(
        "name",
        nargs="?",
        help="new: folder name (default: <year>-<make>-<model>, lowercase, hyphens); file: the drive's car",
    )
    parser.add_argument("drive", nargs="?", help="file: the drive, like 2030-01-31_test_drive_0915")
    parser.add_argument(
        "--from", dest="from_car", metavar="CAR", help="file: the car the drive is under now, to move it from there"
    )
    parser.add_argument("--year", type=int, help="new (required): model year, like 2015")
    parser.add_argument("--make", help="new (required): maker, like Example")
    parser.add_argument("--model", help='new (required): model, like "Demo Wagon"')
    parser.add_argument("--trim", help="new: trim, like Base (default: not set)")
    parser.add_argument(
        "--vin-ending",
        metavar="XXXXXX",
        help="new: the last 6 characters of the VIN, never the full VIN (default: not set)",
    )
    parser.add_argument(
        "--set-default", action="store_true", help="new: also set [defaults] vehicle in config.toml to this car"
    )
    add_port_argument(parser)


def _checked_vin_in(compact: str) -> bool:
    """A 17-character run in `compact` (letters and digits only) that ends in 3 digits and has a valid check digit."""
    return any(m[-3:].isdigit() and vin_check_digit_ok(m) for m in VIN_CHARS.findall(compact))


def looks_like_vin(value: str, word_breaks: str = r"\s+") -> bool:
    """Whether `value` holds a full VIN, however it is split up (see the rules above VIN_CHARS)."""
    upper = value.upper()
    if any(VIN_CHARS.search(NOT_ALNUM.sub("", word)) for word in re.split(word_breaks, upper)):
        return True
    compact = NOT_ALNUM.sub("", upper)
    return bool(re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", compact)) or _checked_vin_in(compact)


def _text(flag: str, value: str | None, required: bool = False) -> str | None:
    """A one-line text field, stripped. Refuses an empty value, a line break, an overlong value or a full VIN."""
    if value is None:
        return None
    value = value.strip()
    if not value or any(ord(c) < 32 for c in value) or len(value) > MAX_TEXT:
        either = "" if required else ", or leave it out"
        raise UsageError(
            "bad_value",
            f"{flag} must be one line of 1 to {MAX_TEXT} characters.",
            f"Pass {flag} as plain text, like {flag} {EXAMPLES[flag]}{either}.",
        )
    if looks_like_vin(value):
        raise UsageError(
            "full_vin",
            f"{flag} looks like a full VIN. autodiag never saves a full VIN.",
            "Pass only the last 6 characters, with --vin-ending.",
        )
    return value


def _vin_ending(raw: str | None) -> str | None:
    """The last 6 VIN characters, uppercase. Never echoes what was passed, in case it is a full VIN."""
    if raw is None:
        return None
    value = re.sub(r"[\s-]", "", raw).upper()
    if len(value) == VIN_LEN:
        raise UsageError(
            "full_vin",
            "--vin-ending got a full 17-character VIN. autodiag never saves a full VIN.",
            "Pass only the last 6 characters of the VIN, like --vin-ending 100023.",
        )
    if not VIN_ENDING.match(value):
        raise UsageError(
            "bad_vin_ending",
            f"--vin-ending must be the last {VIN_ENDING_LEN} characters of the VIN (letters except I, O, Q, and "
            "digits).",
            "Pass the last 6 characters of the VIN, like --vin-ending 100023, or leave it out.",
        )
    return value


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _default_name(year: int, make: str, model: str) -> str:
    """`<year>-<make>-<model>`. Refuses text that would be lost (anything outside ASCII) or a model that leaves no
    part of the name, so the default never silently names a different car."""
    if not (make + model).isascii() or not _slug(make) or not _slug(model):
        raise UsageError(
            "no_default_name",
            "Could not make a folder name from --make and --model without dropping part of them.",
            "Pass a name before the flags, like `autodiag car new my-car --year 2015 ...` (lowercase letters, "
            "digits and hyphens).",
        )
    return _slug(f"{year} {make} {model}")


def _check(ns: argparse.Namespace) -> dict[str, object]:
    if ns.year not in YEARS:
        raise UsageError(
            "bad_year", f"--year {ns.year} is not a model year.", "Pass the 4-digit model year, like --year 2015."
        )
    make = _text("--make", ns.make, required=True)
    if not MAKE_LINE.fullmatch(f"- Make: {make}"):
        raise UsageError(
            "bad_make",
            "--make must start with a letter and hold only letters, spaces, dots, hyphens and apostrophes.",
            "Pass the maker's name, like --make Example.",
        )
    model = _text("--model", ns.model, required=True)
    fields = {
        "year": ns.year,
        "make": make,
        "model": model,
        "trim": _text("--trim", ns.trim),
        "vin_ending": _vin_ending(ns.vin_ending),
    }
    title = NOT_ALNUM.sub("", " ".join(str(v) for v in (ns.year, make, model, fields["trim"]) if v).upper())
    if _checked_vin_in(title):  # a VIN split across fields
        raise UsageError(
            "full_vin",
            "--model and --trim together look like a full VIN. autodiag never saves a full VIN.",
            "Pass only the last 6 characters, with --vin-ending.",
        )
    name = ns.name if ns.name is not None else _default_name(ns.year, make, model)
    if len(name) > MAX_NAME:
        raise UsageError(
            "name_too_long",
            f"The car's name is {len(name)} characters; the most is {MAX_NAME}.",
            "Pass a shorter name, like my-car." if ns.name is not None else "Pass a name, like my-car.",
        )
    if looks_like_vin(name, word_breaks=r"[\s-]+"):
        raise UsageError(
            "full_vin", "The car's name looks like a full VIN.", "Name the car by year, make and model instead."
        )
    fields["name"] = home.check_vehicle_name(name)
    return fields


def profile_text(f: dict[str, object]) -> str:
    """profile.md in the demo car's format: a title, then one `- Key: value` line per field."""
    title = " ".join(str(f[k]) for k in ("year", "make", "model", "trim") if f[k])

    def show(key: str) -> object:
        return f[key] if f[key] else NOT_SET

    return (
        f"# {title}\n\n"
        f"- Year: {f['year']}\n"
        f"- Make: {f['make']}\n"
        f"- Model: {f['model']}\n"
        f"- Trim: {show('trim')}\n"
        f"- VIN ending: {show('vin_ending')}\n\n"
        "Made by `autodiag car new`. Add what you know below (engine, transmission, bank layout, history). Each "
        "session, `autodiag scan`, `module` and `clear` check the car's VIN against the VIN ending above.\n"
    )


def _with_default(text: str, name: str) -> str:
    """config.toml text with `vehicle = "<name>"` under [defaults]: replaces the live or commented line, else adds
    one under the header, else adds the section."""
    setting = config.SETTINGS["defaults.vehicle"]
    line = f'vehicle = "{name}"   # {setting.help}; env {setting.env}'
    newline = "\r\n" if "\r\n" in text else "\n"  # keep the file's own line endings
    lines = text.splitlines()
    section, header_at, live_at, comment_at = None, None, None, None
    for i, ln in enumerate(lines):
        m = SECTION.match(ln)
        if m:
            section = m.group(1).strip()
            if section == "defaults" and header_at is None:
                header_at = i
            continue
        if section == "defaults" and DEFAULT_LINE.match(ln):
            if ln.lstrip().startswith("#"):
                comment_at = i if comment_at is None else comment_at
            elif live_at is None:
                live_at = i
    at = live_at if live_at is not None else comment_at
    if at is not None:
        lines[at] = line
    elif header_at is not None:
        lines.insert(header_at + 1, line)
    else:
        lines += ["", "[defaults]", line]
    return newline.join(lines) + newline


def _default_config(h: Path, name: str) -> tuple[Path, str]:
    """The config.toml path and its new text, checked to parse, to give `name` as the default vehicle and to be
    writable. Runs before anything is created, so a config problem leaves the data home as it was."""
    path = home.config_path(h)
    if path.exists() and not os.access(path, os.W_OK):
        raise DataError(
            "cannot_write_config",
            f"{path} is not writable, so the default vehicle can't be set. Nothing was created.",
            f"Check the permissions of {path}, or run again without --set-default.",
        )
    if not os.access(h, os.W_OK):  # config.toml is replaced through a new file in this folder
        raise DataError(
            "cannot_write_config",
            f"The data home folder {h} is not writable, so config.toml can't be updated. Nothing was created.",
            f"Check the permissions of {h}, or run again without --set-default.",
        )
    try:
        old = path.read_bytes().decode("utf-8")  # bytes, so CRLF line endings survive
    except FileNotFoundError:
        return path, config.template({"defaults.vehicle": name})
    except (OSError, UnicodeDecodeError) as exc:
        raise DataError(
            "bad_config", f"Could not read {path}: {getattr(exc, 'strerror', None) or exc}.", "Check the file."
        ) from exc
    config.load_file(h)  # a broken config.toml stops here, with its own fix
    new = _with_default(old, name)
    try:
        ok = tomllib.loads(new).get("defaults", {}).get("vehicle") == name
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise DataError(
            "cannot_set_default",
            f"Could not add the default vehicle to {path} without breaking it.",
            f'Put `vehicle = "{name}"` under [defaults] in {path} by hand.',
        )
    return path, new


def _exists(car: Path) -> DataError:
    fix = "Pick another name (`autodiag car new <name> ...`)."
    if car.is_dir():
        fix = f"Pick another name (`autodiag car new <name> ...`), or edit {car / 'profile.md'} by hand."
    return DataError("car_exists", f"{car} already exists. autodiag never overwrites a car or its profile.", fix)


def _undo(car: Path, profile: Path) -> None:
    """Remove the car folder and profile this run made, so a retry starts clean."""
    profile.unlink(missing_ok=True)
    try:
        car.rmdir()
    except OSError:
        pass  # something else is in it now; leave it


def _check_action(ns: argparse.Namespace) -> None:
    """The arguments that go with the action: `new` needs its fields, `which` and `file` take none of them."""
    if ns.action != "file" and (ns.drive is not None or ns.from_car is not None):
        what = "a drive" if ns.drive is not None else "--from"
        raise UsageError("bad_usage", f"car {ns.action} doesn't take {what}.", "It is for `autodiag car file`.")
    if ns.action == "new":
        missing = [f"--{n}" for n in NEEDED if getattr(ns, n) is None]
        if missing:
            raise UsageError(
                "bad_usage",
                f"car new needs {', '.join(missing)}.",
                "Run `autodiag car new <name> --year <year> --make <make> --model <model>`.",
            )
        return
    given = ["a name"] if ns.name is not None and ns.action == "which" else []
    given += [f"--{n}" for n in (*NEEDED, "trim") if getattr(ns, n) is not None]
    given += ["--vin-ending"] if ns.vin_ending is not None else []
    given += ["--set-default"] if ns.set_default else []
    if ns.action == "file":
        given += ["--port"] if ns.port is not None else []
        if given:
            raise UsageError(
                "bad_usage", f"car file doesn't take {', '.join(given)}.", "Run `autodiag car file <name> <drive>`."
            )
        if ns.from_car is not None and ns.drive is None:
            raise UsageError(
                "bad_usage",
                "--from needs the car the drive belongs to and the drive.",
                f"Run `{home.command('car', 'file', '<name>', '<drive>', '--from', ns.from_car)}`.",
            )
        return
    if given:
        raise UsageError(
            "bad_usage",
            f"car which doesn't take {', '.join(given)}: it reads the car.",
            "Run `autodiag car which`, or `autodiag car new` to add a car.",
        )


def _car_data(car: which_car.SavedCar) -> dict:
    return {
        "car": str(car.folder),
        "name": home.car_name(car.folder),
        "owned": car.owned,
        "matched_by": list(car.matched_by),
        "compared": "whole VIN" if car.whole else "last 6",
        "vin_endings": dict(car.sources),
    }


def _shown(car: which_car.SavedCar) -> str:
    return f"{home.car_name(car.folder)} ({'a car you own' if car.owned else 'a listing'}, {car.folder})"


def _differ(car: which_car.SavedCar) -> str:
    """One line for a folder whose files give different VINs."""
    sources = [(source, ending) for source, ending in car.sources if source not in car.left_out]
    says = " and ".join(f"{source} says it ends {ending}" for source, ending in sources)
    same = " (they differ before the last 6 characters)" if len({end for _, end in sources}) == 1 else ""
    return f"{_shown(car)}: its files give different VINs, {says}{same}. Fix the wrong one."


NO_VIN_TEXT = {
    which_car.NO_ANSWER: "The car did not answer the request for its VIN.",
    which_car.REFUSED: "The car refused the request for its VIN.",
    which_car.GARBLED: "The car's VIN reply was garbled.",
}


def _which_text(got: which_car.WhichCar) -> str:
    ending = f" --vin-ending {got.vin_ending}" if got.vin_ending else ""
    add = (
        f"To add a car you own: `autodiag car new <name> --year <year> --make <make> --model <model>{ending}`. For one "
        "you are looking at: `autodiag scorecard init <name> --year <year> --make <make> --model <model>`."
    )
    read = f"This car's VIN ends {got.vin_ending}"
    if got.answer == which_car.MATCH:
        by = got.car.matched_by
        lines = [f"This is {_shown(got.car)}.", f"{read}, as {' and '.join(by)} {'says' if len(by) == 1 else 'say'}."]
        lines += [f"It is also saved as {_shown(c)}." for c in got.cars[1:]]
    elif got.answer == which_car.UNKNOWN:
        lines = [f"{read}. No saved car has that VIN.", add]
        if got.advertised:
            lines[0] = f"{read}. No saved car is known to be this one."
            lines[1:1] = [
                f"It is the VIN advertised for {_shown(c)}, but the last scan saved there read another car's."
                for c in got.advertised
            ]
    elif got.answer == which_car.SEVERAL:
        lines = [f"{read}. More than one saved car has that VIN:", *(f"- {_shown(c)}" for c in got.cars)]
        lines.append("Pass the right one with --vehicle <name>.")
    elif got.answer == which_car.DISAGREE:
        lines = [f"{read}. autodiag can't say which saved car it is."]
        lines += [f"{_shown(c)} has that VIN." for c in got.cars]
    else:
        lines = [f"{NO_VIN_TEXT[got.reason]} autodiag can't say which car this is."]
        if got.reason != which_car.REFUSED:
            lines.append("Check the key is fully ON and the adapter is all the way in, then run it again.")
        lines += ["If it is a saved car, pass it with --vehicle <name>.", add]
    lines += [_differ(c) for c in got.disagree]
    if not got.restored:
        lines.append("The adapter didn't confirm it is back to normal: unplug it and plug it back in.")
    return "\n".join(lines)


def _which(ns: argparse.Namespace) -> Result:
    h = home.require_home()
    with open_adapter(*port_setting(ns)) as e:
        got = which_car.which_car(e, h)
    return Result(
        data={
            **dict.fromkeys((*NEW_KEYS, *FILE_KEYS)),
            "answer": got.answer,
            "reason": got.reason,
            "vin_ending": got.vin_ending,
            "car": str(got.car.folder) if got.car else None,
            "name": home.car_name(got.car.folder) if got.car else None,
            "cars": [_car_data(c) for c in got.cars],
            "disagree": [_car_data(c) for c in got.disagree],
            "adapter_restored": got.restored,
        },
        text=_which_text(got),
    )


def _run(ns: argparse.Namespace) -> Result:
    _check_action(ns)
    return {"new": _new, "which": _which, "file": _file}[ns.action](ns)


def _waits(h: Path, d: unfiled.Drive) -> list[str]:
    """What `car file` prints for one drive that waits."""
    rows = f" ({unfiled.rows(d.log)} rows)" if d.log.is_file() else ""  # a scan has none
    now = ", still running" if unfiled.being_written(h, d) else ""
    return [f"{d.name}{rows}{now}", *(f"  {line}" for line in unfiled.question(h, d))]


def _open_drives(h: Path) -> list[unfiled.Drive]:
    """The drives the user can answer for without naming one: those that wait, and the running one while its car isn't
    sure."""
    now = unfiled.running(h)
    live = unfiled.get(h, now) if now else None
    unsure = live is not None and (live.verdict.folder is None or unfiled.unread(live))
    return unfiled.waiting(h) + ([live] if unsure else [])


def _one_drive(h: Path, car: Path) -> str:
    """The drive `car file <name>` means: the only one, or any of several with the same VIN that no saved car has."""
    drives = _open_drives(h)
    if not drives:
        raise UsageError(
            "nothing_waiting",
            "No drive is waiting to be filed.",
            "To move a drive that is under the wrong car: "
            f"`{home.command('car', 'file', home.car_name(car), '<drive>', '--from', '<car>')}`.",
        )
    if len(drives) > 1 and not all(unfiled.same_unknown(d, drives[0]) for d in drives):
        listed = " ".join(f"{d.name}: {unfiled.question(h, d)[0]}" for d in drives)
        raise UsageError(
            "which_drive",
            f"{len(drives)} drives are waiting. {listed}",
            f"Name the one you mean: `{home.command('car', 'file', home.car_name(car), '<drive>')}`.",
        )
    return drives[0].name


def _car_for(h: Path, ns: argparse.Namespace) -> Path:
    try:
        return home.resolve_vehicle(h, ns.name, listings=True)
    except DataError as ex:
        drives = [d for d in _open_drives(h) if ns.drive in (None, d.name)]
        endings = {d.vin_ending for d in drives if d.verdict.why in ("which_or_new", "other_vin")}
        ending = f" --vin-ending {next(iter(endings))}" if len(drives) == 1 and None not in endings and endings else ""
        saved = ", ".join(home.car_name(p) for p, _ in home.car_folders(h)) or "none"
        if ns.name.startswith(f"{home.LISTINGS_DIR}/"):  # `car new` makes a car you own
            ex.fix = f"Name one of the saved cars: {saved}."
            raise
        new = ns.name.rpartition("/")[2]
        ex.fix = (
            f"To add it: `autodiag car new {new} --year <year> --make <make> --model <model>{ending}`, then run "
            f"this again. Saved cars: {saved}."
        )
        raise


def _move(h: Path, ns: argparse.Namespace, car: Path) -> tuple[list[unfiled.Outcome], list[str], list[str]]:
    """Move a drive from the car it is under now. (outcomes, extra lines to show, files with marks
    that may be its own and stay)"""
    source = home.resolve_vehicle(h, ns.from_car, listings=True)
    if source == car:
        raise UsageError(
            "same_car", f"--from names the same car, {home.car_name(car)}.", "Pass the car it is under now."
        )
    logs = _filed(source)
    drive = ns.drive if ns.drive in logs else _named(source, ns.drive)
    if drive not in logs:
        if (source / "scans" / f"{Path(drive).stem}.md").is_file():
            raise _straight(source, drive, car)
        raise DataError(
            "no_drive",
            f"{home.car_name(source)} has no drive {drive}.",
            f"Its newest: {', '.join(logs[-5:]) or 'none'}. Pass one of the names in {source / 'logs'}.",
        )
    facts = unfiled.read_facts(source / "logs" / f"{drive}.csv")
    marks, unsure, more = 0, [], []

    def with_marks(folder: Path) -> None:
        nonlocal marks, unsure
        taken = (car / "logs" / f"{drive}{lean_check.MARKS}").exists()  # never add to another log's file
        # A hunt of the same time that was moved out before can still have them, so every car's logs count.
        others = [f for f, _ in home.car_folders(h) if f != folder] + list(home.unfiled_dir(h).glob("*"))
        rivals = [p for f in others for p in (f / "logs").glob(f"{drive[:10]}_*.csv") if p.stem != drive]
        marks, unsure = lean_check.claim_marks(folder / "logs" / f"{drive}.csv", take=not taken, rivals=rivals)

    got = unfiled.move(h, drive, source, car, before=with_marks)
    if got.state == "filed":
        ending = facts.get("vin_ending")
        if ending and vin_check.profile_ending(source) == ending:
            more.append(f"{source / 'profile.md'} still says that VIN ending, {ending}. If it is wrong, fix it there.")
        if marks:
            more.append(
                f"{marks} {'mark' if marks == 1 else 'marks'} made during it went with it, from the day's marks."
            )
        for f in unsure:
            log = car / "logs" / f"{drive}.csv"
            use = home.command("lean", "spray", str(log), "--marks", str(f))
            more.append(f"{f} has marks that may be this log's, and stays there. To use them with it: `{use}`.")
        if list((source / "reports").glob(f"{drive[:10]}_drive-notes*")):
            more.append(f"The voice notes report of that day stays in {source / 'reports'}.")
    return [got], more, [str(f) for f in unsure] if got.state == "filed" else []


def _filed(folder: Path) -> list[str]:
    """The names of what `car file --from` can move out of a car's folder."""
    logs = {p.stem for p in (folder / "logs").glob("*.csv") if not p.stem.endswith(("_annotated", "_notes"))}
    held = {p.name.removesuffix(unfiled.CAR) for p in (folder / "logs").glob(f"*{unfiled.CAR}")}  # a scan has no CSV
    return sorted(logs | held)


def _named(folder: Path, name: str) -> str:
    """The name `car file` knows a scan by, when `name` is its file's."""
    for d in _filed(folder):
        files = unfiled.read_facts(folder / "logs" / f"{d}.csv").get("files")
        if isinstance(files, list) and any(isinstance(f, str) and Path(f).stem == Path(name).stem for f in files):
            return d
    return name


def _file(ns: argparse.Namespace) -> Result:
    h = home.require_home(write=True)
    done, more, marks_left = [], [], []
    if ns.name is not None:
        car = _car_for(h, ns)
        if ns.from_car is not None:
            done, more, marks_left = _move(h, ns, car)
        else:
            drive = ns.drive or _one_drive(h, car)
            if unfiled.get(h, drive) is None:
                raise _not_waiting(h, drive, car)
            done = unfiled.answer(h, drive, car)
        if done[0].state == "stuck":
            also = [got for got in done if got.state == "filed"]
            others = [f"{got.drive} was filed under {home.car_name(got.folder)}." for got in also]
            with live_output():
                others += [w for got in also if (w := notes.finish(got.folder, got.drive, []))]
            raise DataError(
                "not_filed", " ".join([done[0].problem, *others]), "Then run `autodiag car file` to see what is left."
            )
    done += [got for got in unfiled.sweep(h) if got.drive not in {o.drive for o in done}]
    files = [f for got in done for f in got.files]
    filed = [got for got in done if got.state == "filed"]
    lines = [line for got in done if got.state != "stuck" for line in unfiled.outcome_lines(h, got)] + more
    if filed and ns.from_car is None:
        with live_output() as tee:
            wrong = [w for got in filed if (w := notes.finish(got.folder, got.drive, files))]
        lines += [t for t in (text_of(tee), *wrong) if t]
    left = _open_drives(h)
    stuck = [got for got in done if got.state == "stuck" and got.drive not in {d.name for d in left}]
    said = {got.drive for got in done} | {d.name for d in left}
    later = [got for got in unfiled.not_yet(h) if got.drive not in said]
    for got in later:
        lines += unfiled.outcome_lines(h, got)
    for d in left:
        lines += _waits(h, d)
    for got in stuck:  # on its way from one car to another
        lines += unfiled.outcome_lines(h, got)
    if not lines:
        lines = ["No drive is waiting: each one is under its car."]
    car = done[0].folder if ns.name is not None else None
    return Result(
        data={
            **dict.fromkeys((*NEW_KEYS, *WHICH_KEYS, "vin_ending")),
            "car": str(car) if car else None,
            "name": home.car_name(car) if car else None,
            "waiting": [
                {
                    "drive": d.name,
                    "path": str(d.folder),
                    "rows": unfiled.rows(d.log),
                    "vin_ending": d.vin_ending,
                    "cars": [unfiled.shown(h, c) for c in d.facts.get("cars") or []],
                    "question": " ".join(unfiled.question(h, d)),
                }
                for d in left
            ]
            + [
                {
                    "drive": got.drive,
                    "path": str(home.unfiled_dir(h) / got.drive),
                    "rows": None,
                    "vin_ending": None,
                    "cars": [],
                    "question": got.problem,
                }
                for got in stuck
            ],
            "filed": [{"drive": g.drive, "car": home.car_name(g.folder), "path": str(g.folder)} for g in filed],
            "saved": [g.drive for g in [*done, *later] if g.state == "saved"],
            "marks_left": marks_left,
        },
        text="\n".join(lines),
        files=files,
    )


def _straight(folder: Path, drive: str, car: Path) -> UsageError:
    """The user named a scan that was saved straight to its car, so it never waited."""
    scan = Path(drive).stem
    fix = "There is nothing to do."
    if folder != car:
        fix = (
            f"`car file` can't move it, as it never waited for its car. If it is of {home.car_name(car)}, move "
            f"{scan}.md and {scan}.json to {car / 'scans'}."
        )
    return UsageError("already_filed", f"{scan} is a scan under {home.car_name(folder)}.", fix)


def _not_waiting(h: Path, drive: str, car: Path) -> UserError:
    """The drive the user named isn't in unfiled/: say where it is."""
    for folder, _ in home.car_folders(h):
        known = _named(folder, drive)
        if known in _filed(folder):
            if folder == car:
                return UsageError(
                    "already_filed", f"{drive} is already under {home.car_name(car)}.", "There is nothing to do."
                )
            names = (home.car_name(car), known, "--from", home.car_name(folder))
            return UsageError(
                "already_filed",
                f"{drive} is under {home.car_name(folder)}.",
                f"To move it: `{home.command('car', 'file', *names)}`.",
            )
        if (folder / "scans" / f"{Path(drive).stem}.md").is_file():
            return _straight(folder, drive, car)
    names = ", ".join(d.name for d in _open_drives(h)) or "none"
    return DataError("no_drive", f"There is no drive {drive}.", f"Waiting now: {names}.")


def _new(ns: argparse.Namespace) -> Result:
    f = _check(ns)
    name = str(f["name"])
    h = home.require_home(write=True)
    car = home.vehicle_dir(h, name)
    profile = car / "profile.md"
    if car.exists():
        raise _exists(car)
    listing = home.listings_dir(h) / name
    if listing.is_dir():  # the car commands would find the owned car and the purchase commands the listing
        raise UsageError(
            "name_taken",
            f"{name!r} is already a listing, a car you are looking at ({listing}).",
            f"Pick another name for your car, like {name}-car.",
        )
    # Only --set-default reads config.toml. Without it a broken config.toml does not stop the car being created: the
    # car folder doesn't depend on it, and the command that next reads the config names the problem.
    cfg = _default_config(h, name) if ns.set_default else None
    try:
        home.vehicles_dir(h).mkdir(exist_ok=True)
        car.mkdir()
    except FileExistsError as exc:
        raise _exists(car) from exc
    except OSError as exc:
        raise DataError(
            "cannot_write_car",
            f"Could not create {car}: {exc.strerror or exc}.",
            "Check the data home's permissions, then run the command again.",
        ) from exc
    try:
        with profile.open("x", encoding="utf-8") as fh:
            fh.write(profile_text(f))
    except OSError as exc:
        _undo(car, profile)
        raise DataError(
            "cannot_write_car",
            f"Could not write {profile}: {exc.strerror or exc}. Nothing was kept.",
            "Check the data home's permissions, then run the command again.",
        ) from exc
    if cfg:
        try:
            home.replace_text(*cfg)
        except OSError as exc:
            _undo(car, profile)
            raise DataError(
                "cannot_write_config",
                f"Could not write {cfg[0]}: {exc.strerror or exc}. The car was not kept, so you can run this again.",
                f"Check the permissions of {cfg[0]} and its folder, or run again without --set-default.",
            ) from exc
    files = [str(profile)] + ([str(cfg[0])] if cfg else [])
    lines = [f"Created {car}"]
    if cfg:
        lines.append(f"Set {name} as the default vehicle in {cfg[0]}.")
    else:
        lines.append(f"Pass --vehicle {name} to commands, or set it as the default under [defaults] in config.toml.")
    if not f["vin_ending"]:
        lines.append(f"VIN ending: {NOT_SET}. `autodiag scan` reads it; add the last 6 to profile.md.")
    return Result(
        data={
            **dict.fromkeys((*WHICH_KEYS, *FILE_KEYS)),
            "car": str(car),
            "name": name,
            "profile": str(profile),
            "year": f["year"],
            "make": f["make"],
            "model": f["model"],
            "trim": f["trim"],
            "vin_ending": f["vin_ending"],
            "default_set": bool(cfg),
        },
        text="\n".join(lines),
        files=files,
    )


COMMAND = Command(
    name="car",
    summary="Create a car you own (new: its folder and profile.md, never overwriting one), read the VIN and say "
    "which saved car is plugged in (which), or say which car a drive is of (file).",
    run=_run,
    result_keys=("car", "name", "vin_ending", *NEW_KEYS, *WHICH_KEYS, *FILE_KEYS),
    add_arguments=_add_arguments,
    example_argv=("new", "--year", "2015", "--make", "Example", "--model", "Demo Wagon"),
    error_argv=("new", "demo-car", "--year", "2015", "--make", "Example", "--model", "Demo Wagon"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
