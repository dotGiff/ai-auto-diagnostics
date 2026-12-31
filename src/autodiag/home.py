"""The data home: the only module that knows where user data lives.

The data home is `~/autodiag/`, or `AUTODIAG_HOME` when set. Every other module asks this one for paths; nothing
else in `src/` names the folders inside it (a test checks). `docs/data-format.md` documents the layout.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import shlex
import unicodedata
from pathlib import Path
from typing import IO, Any

from autodiag.contract import DataError, UsageError, UserError

ENV_HOME = "AUTODIAG_HOME"
DEFAULT_HOME = "~/autodiag"

# The data format version this build reads and writes. Bump it with a `migrate` step and a test.
FORMAT_VERSION = 1
FORMAT_FILE = ".autodiag-format"
CONFIG_FILE = "config.toml"
AGENTS_FILE = "AGENTS.md"
CLAUDE_FILE = "CLAUDE.md"
ADAPTER_LOCK_FILE = ".adapter.lock"

VEHICLES_DIR = "vehicles"
LISTINGS_DIR = "listings"
UNFILED_DIR = "unfiled"  # drives that run, or wait until it is known which car they are of

# A vehicle folder name: lowercase words joined by hyphens, like `2014-honda-accord`.
_VEHICLE_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z")  # \Z: "$" would let a trailing newline through

_INIT_FIX = "Run `autodiag init` to create the data home, or set AUTODIAG_HOME to an existing one."


def home_dir() -> Path:
    """Where the data home is, whether or not it exists. An empty `AUTODIAG_HOME` counts as unset."""
    return as_home(os.environ.get(ENV_HOME, "").strip() or DEFAULT_HOME)


def as_home(raw: str | Path) -> Path:
    """`raw` as an absolute data home path, with `~` expanded."""
    return Path(raw).expanduser().absolute()


def format_path(home: Path) -> Path:
    return home / FORMAT_FILE


def config_path(home: Path) -> Path:
    return home / CONFIG_FILE


def adapter_lock_path(home: Path) -> Path:
    """The lock file that lets one process at a time own the OBD adapter's serial port."""
    return home / ADAPTER_LOCK_FILE


def vehicles_dir(home: Path) -> Path:
    return home / VEHICLES_DIR


def listings_dir(home: Path) -> Path:
    return home / LISTINGS_DIR


def unfiled_dir(home: Path) -> Path:
    return home / UNFILED_DIR


def old_vehicles_dir(old_checkout: Path) -> Path:
    """The cars folder of an old car-diag checkout. Same layout as the data home's, so `migrate` is a copy."""
    return old_checkout / VEHICLES_DIR


def code_checkout_marker(path: Path) -> Path | None:
    """The `pyproject.toml` that shows `path` is, or is inside, a code checkout; None if it is not.

    Checks `path` and every folder above it, so a data home can't land inside a repo (autodiag's own included) and
    get committed with the code.
    """
    resolved = path.resolve()
    for folder in (resolved, *resolved.parents):
        marker = folder / "pyproject.toml"
        if marker.exists():
            return marker
    return None


def read_format(home: Path) -> int | None:
    """The data format version written in the home, or None if the home has no format file."""
    path = format_path(home)
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DataError(
            "unreadable_format",
            f"Could not read {path}: {exc.strerror or exc}.",
            "Check the file's permissions, or rerun `autodiag init`.",
        ) from exc
    if not raw.isdigit():
        raise DataError(
            "bad_format",
            f"{path} should hold a format version number, but holds {raw[:40]!r}.",
            f"Put {FORMAT_VERSION} in it (the version this autodiag writes), or delete it and run `autodiag init`.",
        )
    return int(raw)


def check_format(home: Path, version: int, write: bool) -> None:
    """Refuse to write a data home in a format newer than this build knows. Reading an older one is fine."""
    if write and version > FORMAT_VERSION:
        raise DataError(
            "format_too_new",
            f"The data home {home} uses data format {version}; this autodiag knows up to {FORMAT_VERSION}.",
            "Upgrade autodiag (`pip install -U ai-auto-diagnostics`) before writing to this data home.",
        )


def require_home(write: bool = False) -> Path:
    """The data home, or a `DataError` telling the user to run `autodiag init`.

    `write=True` also refuses a data home in a newer format than this build knows.
    """
    home = home_dir()
    if not home.is_dir():
        raise DataError("no_data_home", f"There is no data home at {home}.", _INIT_FIX)
    version = read_format(home)
    if version is None:
        raise DataError("no_data_home", f"{home} has no {FORMAT_FILE}, so it is not an autodiag data home.", _INIT_FIX)
    check_format(home, version, write)
    return home


def is_vehicle_name(name: str) -> bool:
    return bool(_VEHICLE_NAME.match(name))


def check_vehicle_name(name: str) -> str:
    """`name` if it is a valid vehicle folder name; a `UsageError` otherwise."""
    if not _VEHICLE_NAME.match(name):
        raise UsageError(
            "bad_vehicle_name",
            f"{name!r} is not a vehicle name. Names are lowercase letters, digits and hyphens, like 2014-honda-accord.",
            "Pass the vehicle's folder name. Run `autodiag init` if there is no data home yet.",
        )
    return name


def vehicle_dir(home: Path, name: str) -> Path:
    """The folder for vehicle `name`, whether or not it exists."""
    return vehicles_dir(home) / check_vehicle_name(name)


def resolve_vehicle(home: Path, name: str | None, *, listings: bool = False) -> Path:
    """The existing folder for vehicle `name`. `None` means no vehicle was given on the command line or in config.

    `listings`: a name with no folder under vehicles/ may be a car you are looking at, under listings/. Only the
    commands that read the car (scan, log, leak-hunt, drive and so on, not clear or module), cold, clear-check and `pi
    install` ask for this; vehicles/ wins over a listing that fits as well. Every saved car can be named, a folder like
    `My Car` too, in any case when only one fits: the answer is the folder's own name, the same on every system. When a
    car you own and a listing have the same name, `listings/<name>` is the listing. `vehicles/<name>` always is the
    owned car.
    """
    if not name:
        raise UsageError(
            "no_vehicle",
            "No vehicle given, and config.toml sets no default vehicle.",
            'Pass a vehicle name, or set `vehicle = "<name>"` under [defaults] in config.toml.',
        )
    kind, slash, rest = name.partition("/")
    kinds = {VEHICLES_DIR: True, LISTINGS_DIR: False}
    long = bool(slash) and kind in kinds and bool(rest.strip("/"))
    want = rest.strip("/") if long else name
    for same in (str, _fold):  # the exact name first
        for own in (kinds[kind],) if long else (True, False) if listings else (True,):
            fits = [p for p, owned in car_folders(home) if owned == own and same(p.name) == same(want)]
            if fits and not own and not listings:
                raise DataError(
                    "no_vehicle",
                    f"{name} is a listing, a car you are looking at, and this command only works on a car under "
                    f"{vehicles_dir(home)}.",
                    f"If it is your car now, move {fits[0]} there, or name the car you own.",
                )
            if len(fits) == 1:
                return fits[0]
            if fits:
                both = " and ".join(p.name for p in fits)
                raise UsageError(
                    "which_vehicle", f"{name!r} fits {both}.", "Type the name exactly as the folder has it."
                )
    path = vehicle_dir(home, want)
    if not path.is_dir() or long:
        known = [p.name for p, owned in car_folders(home) if owned == (kinds[kind] if long else True)]
        listed = ", ".join(known) if known else "none yet"
        where = home / kind if long else vehicles_dir(home)
        raise DataError(
            "no_vehicle",
            f"There is no vehicle named {want!r} in {where} (vehicles: {listed}).",
            "Check the name, or create the vehicle folder first.",
        )
    return path


def _fold(name: str) -> str:
    return unicodedata.normalize("NFC", name).casefold()


def car_name(folder: Path) -> str:
    """The name of a saved car's folder as `--vehicle` and `car file` take it: its own name, or `listings/<name>`
    (`vehicles/<name>`) when the plain name would reach the other folder of that name."""
    home = folder.parent.parent
    if folder.parent.name not in (VEHICLES_DIR, LISTINGS_DIR):
        return folder.name
    try:
        found = resolve_vehicle(home, folder.name, listings=True)
    except UserError:  # no folder has that name (any more), so nothing else is reached by it
        return folder.name
    return folder.name if found == folder else f"{folder.parent.name}/{folder.name}"


_BLANK = re.compile(r"<[^<>]+>")  # `<name>`: for the user to fill in


def command(*words: object) -> str:
    """An autodiag command to print, as a shell takes it: a name with a space is quoted."""
    return " ".join(["autodiag", *(w if _BLANK.fullmatch(w) else shlex.quote(w) for w in map(str, words))])


def list_vehicles(home: Path) -> list[str]:
    root = vehicles_dir(home)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and _VEHICLE_NAME.match(p.name))


def car_folders(home: Path) -> list[tuple[Path, bool]]:
    """Every saved car's folder and whether you own it: the vehicles, then the listings, each in name order."""
    return [
        (p, owned)
        for root, owned in ((vehicles_dir(home), True), (listings_dir(home), False))
        if root.is_dir()
        for p in sorted(root.iterdir())
        if p.is_dir() and not p.name.startswith(".")
    ]


def resolve_dir(arg: str | Path, *, home: Path | None = None) -> Path:
    """A vehicle folder from a path or a name, whether or not it exists.

    Logic from the old scorecard; names resolve under the data home instead of the old repo.

    An existing path, or any absolute one, is used as is (resolved when it exists). Otherwise `arg` is a name under
    the cars folder: `<cars folder>/<name>` and plain `<name>` both mean the same folder, and a name may have
    subfolders (`prospects/<name>`). `home` defaults to `home_dir()`. Unlike `resolve_vehicle`, it does not check
    the name or that the folder exists.
    """
    p = Path(arg).expanduser()
    if p.exists() or p.is_absolute():
        return p.resolve() if p.exists() else p
    home = home_dir() if home is None else home
    if str(arg).startswith(f"{VEHICLES_DIR}/"):
        return home / arg
    return vehicles_dir(home) / arg


def replace_text(path: Path, text: str) -> None:
    """Replace the file at `path` with `text` in one step, so a crash leaves the old or the new file, never half."""
    tmp = path.with_name(f".{path.name}.autodiag-tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def stamp(when: dt.datetime | None = None) -> str:
    """The time part of a file name: `YYYY-MM-DD_HHMM`, local time."""
    return (when or dt.datetime.now()).strftime("%Y-%m-%d_%H%M")


def open_new(path: Path, **kwargs: Any) -> tuple[IO[str], Path]:
    """Open a new text file for writing, never replacing one.

    If `path` is taken, tries `<stem>_2<suffix>`, `<stem>_3<suffix>` and so on. Exclusive create, so two processes
    never get the same name. Returns the open file and the path it got.
    """
    kwargs.setdefault("encoding", "utf-8")
    n = 1
    while True:
        candidate = path if n == 1 else path.with_name(f"{path.stem}_{n}{path.suffix}")
        try:
            return open(candidate, "x", **kwargs), candidate
        except FileExistsError:
            n += 1


def write_new_twins(path: Path, texts: dict[str, str]) -> list[Path]:
    """Write twin files `<stem><suffix>` (one per key of `texts`, e.g. {".md": ..., ".json": ...}), never replacing
    one: the first `<stem>`, `<stem>_2`, `<stem>_3`... where no twin's name is taken. Each name is reserved with an
    exclusive create before any is written, and if creating or writing any of them fails, the ones created are
    removed, so a failed save leaves nothing half-written. Returns the paths, in the order of `texts`."""
    n = 1
    while True:
        stem = path.stem if n == 1 else f"{path.stem}_{n}"
        paths = [path.with_name(stem + suffix) for suffix in texts]
        made: list[Path] = []
        try:
            for p, text in zip(paths, texts.values(), strict=True):
                with open(p, "x", encoding="utf-8") as f:
                    made.append(p)
                    f.write(text)
            return paths
        except FileExistsError:
            pass
        except BaseException:
            for p in made:
                p.unlink(missing_ok=True)
            raise
        for p in made:  # a twin's name was taken: give back the names this try reserved, try the next stem
            p.unlink(missing_ok=True)
        n += 1


def new_file(directory: Path, prefix: str, suffix: str, when: dt.datetime | None = None) -> tuple[IO[str], Path]:
    """Open a new timestamped file `<prefix>_<YYYY-MM-DD_HHMM><suffix>` in `directory`, never replacing one."""
    directory.mkdir(parents=True, exist_ok=True)
    return open_new(directory / f"{prefix}_{stamp(when)}{suffix}")
