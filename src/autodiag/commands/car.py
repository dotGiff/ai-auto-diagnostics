"""`autodiag car new`: create a car you own in the data home's vehicles folder, with its profile.md (year, make, model,
trim, the last 6 of the VIN). Refuses a car that already exists. Takes only the last 6 VIN characters, never a full
VIN. A field you leave out is written as "not set". `--set-default` also makes it the default vehicle in config.toml;
without it, config.toml is not touched. A car you are thinking of buying goes under listings/ with `autodiag
scorecard init` instead."""

from __future__ import annotations

import argparse
import os
import re
import tomllib
from pathlib import Path

from autodiag import config, home
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError
from autodiag.makes import MAKE_LINE

ACTIONS = ("new",)
NOT_SET = "not set"
VIN_LEN = 17
VIN_ENDING_LEN = 6
VIN_ENDING = re.compile(r"^[A-HJ-NPR-Z0-9]{6}$")
MAX_TEXT = 60
MAX_NAME = 64
# A full VIN once spaces, hyphens, dots and underscores are taken out: 17 VIN characters ending in 3 digits (the
# serial). The digit tail keeps ordinary words, like a long model name, from reading as a VIN.
VIN_SEPARATORS = re.compile(r"[\s\-_.]")
FULL_VIN = re.compile(r"(?=[A-HJ-NPR-Z0-9]{14}[0-9]{3})")
EXAMPLES = {"--make": "Example", "--model": '"Demo Wagon"', "--trim": "Base"}
YEARS = range(1900, 2101)
DEFAULT_LINE = re.compile(r"^\s*#?\s*vehicle\s*=.*$")
SECTION = re.compile(r"^\s*\[([^\]]+)\]\s*(#.*)?$")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=ACTIONS, help="new: create the car's folder and profile.md")
    parser.add_argument("name", nargs="?", help="folder name (default: <year>-<make>-<model>, lowercase, hyphens)")
    parser.add_argument("--year", type=int, required=True, help="model year, like 2015")
    parser.add_argument("--make", required=True, help="maker, like Example")
    parser.add_argument("--model", required=True, help='model, like "Demo Wagon"')
    parser.add_argument("--trim", help="trim, like Base (default: not set)")
    parser.add_argument(
        "--vin-ending", metavar="XXXXXX", help="the last 6 characters of the VIN, never the full VIN (default: not set)"
    )
    parser.add_argument(
        "--set-default", action="store_true", help="also set [defaults] vehicle in config.toml to this car"
    )


def looks_like_vin(value: str) -> bool:
    """Whether `value` holds a full VIN, also when it is written with spaces, hyphens, dots or underscores."""
    return bool(FULL_VIN.search(VIN_SEPARATORS.sub("", value.upper())))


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
    name = ns.name if ns.name is not None else _default_name(ns.year, make, model)
    if looks_like_vin(name):
        raise UsageError(
            "full_vin", "The car's name looks like a full VIN.", "Name the car by year, make and model instead."
        )
    if len(name) > MAX_NAME:
        raise UsageError(
            "name_too_long",
            f"The car's name is {len(name)} characters; the most is {MAX_NAME}.",
            "Pass a shorter name, like my-car.",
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
        "session, check that the VIN ending a scan shows matches this file.\n"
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
    if (path.exists() and not os.access(path, os.W_OK)) or not os.access(h, os.W_OK):
        raise DataError(
            "cannot_write_config",
            f"{path} is not writable, so the default vehicle can't be set. Nothing was created.",
            f"Check the permissions of {path} and its folder, or run again without --set-default.",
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


def _run(ns: argparse.Namespace) -> Result:
    f = _check(ns)
    name = str(f["name"])
    h = home.require_home(write=True)
    car = home.vehicle_dir(h, name)
    profile = car / "profile.md"
    if car.exists():
        raise _exists(car)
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
    summary="Create a car you own: its folder in the vehicles folder and its profile.md. Never overwrites one.",
    run=_run,
    result_keys=("car", "name", "profile", "year", "make", "model", "trim", "vin_ending", "default_set"),
    add_arguments=_add_arguments,
    example_argv=("new", "--year", "2015", "--make", "Example", "--model", "Demo Wagon"),
    error_argv=("new", "demo-car", "--year", "2015", "--make", "Example", "--model", "Demo Wagon"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
