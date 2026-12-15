"""`autodiag migrate <old-checkout>`: move a car-diag checkout's cars and settings into the data home.

Copies every car folder in the old checkout into the data home, skipping files already there and never deleting. Writes
`config.toml` from the old `.car-diag.json` (`voice` carries over, `sync` is dropped). Only reads the old checkout.
Fails when a file from the old checkout is not in the data home afterwards. Safe to run again.
"""

from __future__ import annotations

import argparse
import filecmp
import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from autodiag import config, home
from autodiag.commands import init
from autodiag.contract import Command, DataError, ExitCode, Result

OLD_SETTINGS = ".car-diag.json"
# Files at the top of the old cars folder that are not cars and need no note.
OLD_PLACEHOLDERS = {".gitkeep", ".DS_Store"}

# What each old `CAR_DIAG_*` env var became. None: autodiag 0.1 has no such setting.
ENV_RENAMES: dict[str, tuple[str | None, str]] = {
    "CAR_DIAG_VOICE": (config.SETTINGS["voice.enabled"].env, "same values (1/0, on/off)"),
    "CAR_DIAG_VEHICLES": (home.ENV_HOME, f"points at the data home, the folder that holds {home.VEHICLES_DIR}/"),
    "CAR_DIAG_CONFIG": (None, "settings live in config.toml in the data home"),
    "CAR_DIAG_MIC": (config.SETTINGS["drive.mic"].env, "the same device name or index ([drive] mic)"),
    "CAR_DIAG_UPDATE": (config.SETTINGS["pi.update"].env, "on or off ([pi] update); main becomes on"),
    "CAR_DIAG_NO_PULL": (config.SETTINGS["pi.update"].env, "set it to off ([pi] update)"),
    "CAR_DIAG_RC_NAME": (config.SETTINGS["agent.pi_command"].env, "the whole agent command ([agent] pi_command)"),
}
_OLD_FIX = "Pass the folder of your car-diag checkout, the one that holds .car-diag.json and the cars folder."
_NO_SETTING = "autodiag 0.1 has no such setting"


@dataclass
class VehicleCount:
    name: str
    old_files: int = 0
    in_home: int = 0
    copied: list[str] = field(default_factory=list)
    already_there: int = 0
    differ: list[str] = field(default_factory=list)  # in both places with different content; the data home's kept
    failed: list[str] = field(default_factory=list)  # could not be copied or listed
    skipped: int = 0  # links and special files, which are not copied
    made_dirs: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "old_files": self.old_files,
            "in_home": self.in_home,
            "copied": len(self.copied),
            "already_there": self.already_there,
            "differ": self.differ,
            "failed": self.failed,
            "skipped": self.skipped,
        }


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("old_checkout", help=f"the car-diag checkout folder, the one that holds {home.VEHICLES_DIR}/")


def _check_old(old: Path, target: Path) -> Path:
    """The old checkout's cars folder; a `DataError` if `old` is not a car-diag checkout or overlaps `target`."""
    if not old.is_dir():
        raise DataError(
            "not_old_checkout",
            f"{old} is not a folder.",
            _OLD_FIX,
        )
    vehicles = home.old_vehicles_dir(old)
    if vehicles.is_symlink():
        raise DataError(
            "old_vehicles_is_a_link",
            f"{vehicles} is a link, and migrate copies only a real folder.",
            f"Copy the linked folder's contents into a real {home.VEHICLES_DIR}/ folder in a copy of the checkout, "
            "and migrate that copy.",
        )
    if not vehicles.is_dir():
        raise DataError(
            "not_old_checkout",
            f"{old} has no {home.VEHICLES_DIR}/ folder, so it is not a car-diag checkout.",
            _OLD_FIX,
        )
    old_real, target_real = old.resolve(), target.resolve()
    if _inside(target_real, old_real) or target_real in old_real.parents:
        raise _overlap(target, old)
    return vehicles


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _overlap(path: Path, old: Path) -> DataError:
    return DataError(
        "home_overlaps_old_checkout",
        f"The data home at {path} reaches into the old checkout {old}, through its location or a link. migrate "
        "never writes to the old checkout.",
        f"Set AUTODIAG_HOME to a folder outside the old checkout, like {home.DEFAULT_HOME}, with no links into it.",
    )


def _guard(path: Path, old_real: Path) -> None:
    """Refuse to write at `path` if it resolves, through any link, into the old checkout."""
    if _inside(path.resolve(), old_real):
        raise _overlap(path, old_real)


def _read_old_settings(old: Path, notes: list[str]) -> bool | None:
    """The old `voice` setting, or None if there is none to carry over. Adds a note for anything dropped."""
    path = old / OLD_SETTINGS
    if not path.exists():
        return None
    if not path.is_file():
        notes.append(f"{path} is not a regular file, so no settings carried over. Edit config.toml by hand.")
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        notes.append(f"Could not read {path} ({exc}), so no settings carried over. Edit config.toml by hand.")
        return None
    if not isinstance(data, dict):
        notes.append(f"{path} does not hold a JSON object, so no settings carried over. Edit config.toml by hand.")
        return None
    if "sync" in data:
        notes.append(
            "Dropped the sync settings from .car-diag.json: autodiag has no sync. Back up or sync the data home "
            "folder with any tool you like."
        )
    other = sorted(k for k in data if k not in ("voice", "sync"))
    if other:
        notes.append(f"Not carried over from .car-diag.json (autodiag 0.1 has no such settings): {', '.join(other)}.")
    voice = data.get("voice")
    if voice is None:
        return None
    if not isinstance(voice, bool):
        notes.append(f"voice in .car-diag.json is {voice!r}, not true or false, so it did not carry over.")
        return None
    return voice


def _write_config(target: Path, voice: bool | None, written: list[str], notes: list[str]) -> str:
    """Put the old voice setting in config.toml. Replaces only the untouched file `init` writes. Returns a summary."""
    if voice is None:
        return "no voice setting to carry over"
    path = home.config_path(target)
    wanted = config.template({"voice.enabled": voice})
    try:
        current = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DataError(
            "cannot_write_home", f"Could not read {path}: {exc.strerror or exc}.", "Check the file's permissions."
        ) from exc
    if current == wanted:
        return f"voice {_on_off(voice)} (already in config.toml)"
    if current == config.template():
        try:
            home.replace_text(path, wanted)
        except OSError as exc:
            raise DataError(
                "cannot_write_home", f"Could not write {path}: {exc.strerror or exc}.", "Check the file's permissions."
            ) from exc
        if str(path) not in written:
            written.append(str(path))
        return f"voice {_on_off(voice)} (carried over)"
    section = config.load_file(target).get("voice")
    if isinstance(section, dict) and section.get("enabled") is voice:
        return f"voice {_on_off(voice)} (already in config.toml)"
    notes.append(
        f"config.toml has your own edits, so migrate left it alone. To keep the old setting, put "
        f"`enabled = {str(voice).lower()}` under [voice] in {path}."
    )
    return f"voice {_on_off(voice)} not carried over (config.toml has your own edits)"


def _on_off(value: bool) -> str:
    return "on" if value else "off"


def _env_vars() -> list[dict[str, str | None]]:
    found = []
    for name in sorted(k for k in os.environ if k.startswith("CAR_DIAG_")):
        new, note = ENV_RENAMES.get(name, (None, _NO_SETTING))
        found.append({"old": name, "new": new, "note": note})
    return found


def _copy_new(src: Path, dest: Path) -> None:
    """Copy `src` to `dest`, which must not exist. Opens `src` read-only; removes a half-written `dest`."""
    with src.open("rb") as fin, dest.open("xb") as fout:
        try:
            shutil.copyfileobj(fin, fout)
        except BaseException:
            fout.close()
            dest.unlink(missing_ok=True)
            raise


def _copy_times(src: Path, dest: Path, rel: str, notes: list[str]) -> None:
    """Carry the old file's times and mode over. The bytes are what matter, so a failure here is only a note."""
    try:
        shutil.copystat(src, dest)
    except OSError as exc:
        notes.append(f"Copied {rel} but could not keep its date and permissions ({exc.strerror or exc}).")


def _same(src: Path, dest: Path) -> bool:
    return dest.is_file() and not dest.is_symlink() and filecmp.cmp(src, dest, shallow=False)


def _copy_vehicle(src_root: Path, dest_root: Path, old_real: Path, notes: list[str]) -> VehicleCount:
    count = VehicleCount(src_root.name)

    def unlisted(exc: OSError) -> None:
        rel = Path(exc.filename or src_root).relative_to(src_root).as_posix()
        count.failed.append(f"{rel}/ (could not list: {exc.strerror or exc})")

    for folder, dirs, files in os.walk(src_root, onerror=unlisted):
        here = Path(folder)
        rel_folder = here.relative_to(src_root)
        for d in sorted(d for d in dirs if (here / d).is_symlink()):
            count.skipped += 1
            notes.append(f"Skipped {src_root.name}/{(rel_folder / d).as_posix()}: it is a link, not a folder.")
        dirs[:] = sorted(d for d in dirs if not (here / d).is_symlink())
        dest_folder = dest_root / rel_folder
        _guard(dest_folder, old_real)
        if not dest_folder.is_dir():
            try:
                # Empty folders (photos/, docs/) carry over too, so the car's layout matches.
                dest_folder.mkdir(parents=True, exist_ok=True)
                count.made_dirs = True
            except OSError:
                pass  # each file below then fails and is counted
        for name in sorted(files):
            src = here / name
            rel = (rel_folder / name).as_posix()
            if src.is_symlink() or not src.is_file():
                count.skipped += 1
                notes.append(f"Skipped {src_root.name}/{rel}: it is not a regular file.")
                continue
            count.old_files += 1
            dest = dest_folder / name
            try:
                if dest.exists() or dest.is_symlink():
                    if _same(src, dest):
                        count.already_there += 1
                    else:
                        count.differ.append(rel)
                else:
                    _copy_new(src, dest)
                    count.copied.append(str(dest))
                    _copy_times(src, dest, f"{src_root.name}/{rel}", notes)
            except OSError as exc:
                count.failed.append(f"{rel} ({exc.strerror or exc})")
            if dest.is_file() and not dest.is_symlink():
                count.in_home += 1
    return count


def _copy_vehicles(
    old_vehicles: Path, target: Path, old_real: Path, notes: list[str]
) -> tuple[list[VehicleCount], int]:
    counts = []
    skipped = 0
    for entry in sorted(old_vehicles.iterdir()):
        if entry.is_symlink():
            skipped += 1
            notes.append(f"Skipped {home.VEHICLES_DIR}/{entry.name}: it is a link, not a folder.")
        elif entry.is_dir():
            dest = home.vehicles_dir(target) / entry.name
            if dest.exists() and not dest.is_dir():
                raise DataError(
                    "cannot_write_home",
                    f"{dest} exists and is not a folder, so vehicle {entry.name!r} can't be copied there.",
                    f"Move {dest} aside, then run `autodiag migrate` again.",
                )
            counts.append(_copy_vehicle(entry, dest, old_real, notes))
            if not home.is_vehicle_name(entry.name):
                notes.append(
                    f"{home.VEHICLES_DIR}/{entry.name} is not a valid vehicle name, so autodiag commands won't list "
                    "it. Rename it to lowercase letters, digits and hyphens, like 2014-honda-accord."
                )
        elif entry.name not in OLD_PLACEHOLDERS:
            skipped += 1
            notes.append(f"Skipped {home.VEHICLES_DIR}/{entry.name}: it is a file, not a vehicle folder.")
    return counts, skipped


def _table(counts: list[VehicleCount]) -> list[str]:
    if not counts:
        return ["No vehicles in the old checkout."]
    rows = [("vehicle", "old", "in data home", "copied now", "differ")]
    rows += [(c.name, str(c.old_files), str(c.in_home), str(len(c.copied)), str(len(c.differ))) for c in counts]
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    return [
        "  ".join(cell.ljust(w) if i == 0 else cell.rjust(w) for i, (cell, w) in enumerate(zip(r, widths, strict=True)))
        for r in rows
    ]


def _old_vehicles_env_note(old_vehicles: Path, notes: list[str]) -> None:
    raw = os.environ.get("CAR_DIAG_VEHICLES", "").strip()
    if raw and Path(raw).expanduser().resolve() != old_vehicles.resolve():
        notes.append(
            "CAR_DIAG_VEHICLES points somewhere other than this checkout's cars folder, so the cars there were not "
            "copied. Rerun migrate on a checkout whose cars folder holds them."
        )


def _run(ns: argparse.Namespace) -> Result:
    old = home.as_home(ns.old_checkout)
    target = home.home_dir()
    old_vehicles = _check_old(old, target)
    old_real = old.resolve()
    init.check_target(target)

    notes: list[str] = []
    voice = _read_old_settings(old, notes)
    _old_vehicles_env_note(old_vehicles, notes)
    written, set_up_changed = init.set_up(target)
    counts, skipped_top = _copy_vehicles(old_vehicles, target, old_real, notes)
    written += [path for c in counts for path in c.copied]
    try:
        voice_summary = _write_config(target, voice, written, notes)
    except DataError as err:
        voice_summary = "not carried over (config.toml could not be read or written)"
        notes.append(f"{err.cause} {err.fix}")
    env_vars = _env_vars()

    short = [c for c in counts if c.in_home != c.old_files or c.failed]
    if short:
        detail = "; ".join(
            f"{c.name}: {c.old_files} in the old checkout, {c.in_home} in the data home"
            + (f", could not copy {', '.join(c.failed[:3])}" if c.failed else "")
            for c in short
        )
        raise DataError(
            "count_mismatch",
            f"Not every file from the old checkout reached the data home ({detail}). The old checkout is unchanged.",
            "Fix the cause (disk space or permissions), then rerun `autodiag migrate`; it copies only what is missing.",
        )
    for c in counts:
        if c.differ:
            notes.append(
                f"{c.name}: {len(c.differ)} file(s) are in both places with different content; the data home's copy "
                f"was kept: {', '.join(c.differ[:5])}{' ...' if len(c.differ) > 5 else ''}."
            )

    total = sum(c.old_files for c in counts)
    copied = sum(len(c.copied) for c in counts)
    differ = sum(len(c.differ) for c in counts)
    skipped = skipped_top + sum(c.skipped for c in counts)
    summary = f"{total} files from the old checkout are in the data home: {copied} copied now, " + (
        f"{total - copied - differ} already there."
        if not differ
        else f"{total - copied - differ} already there, {differ} kept the data home's different copy."
    )
    lines = [f"Data home: {target}", f"Old checkout: {old} (read only, not changed)", "", *_table(counts), "", summary]
    if skipped:
        lines.append(f"{skipped} link(s) or special file(s) were not copied; the notes below name them.")
    changed = bool(written) or set_up_changed or any(c.made_dirs for c in counts)
    if not changed:
        lines.append("Already migrated; nothing changed.")
    lines.append(f"Settings: {voice_summary}.")
    if env_vars:
        lines += ["", "Old env vars are set. autodiag does not read CAR_DIAG_* names:"]
        lines += [
            f"  {e['old']}: use {e['new']} ({e['note']})" if e["new"] else f"  {e['old']}: {e['note']}"
            for e in env_vars
        ]
    if notes:
        lines += ["", *notes]
    return Result(
        data={
            "home": str(target),
            "old_checkout": str(old),
            "counts": [c.to_dict() for c in counts],
            "changed": changed,
            "voice": voice_summary,
            "env_vars": env_vars,
            "notes": notes,
        },
        text="\n".join(lines),
        files=written,
    )


COMMAND = Command(
    name="migrate",
    summary="Copy cars and settings from an old car-diag checkout into the data home. Safe to run again.",
    run=_run,
    result_keys=("home", "old_checkout", "counts", "changed", "voice", "env_vars", "notes"),
    add_arguments=_add_arguments,
    example_argv=("car-diag",),
    error_argv=("/dev/null",),
    error_exit=ExitCode.DATA,
    needs_home=False,
    description=(
        "Copy every car folder in <old-checkout> into the data home and write config.toml from .car-diag.json "
        "(voice carries over, sync is dropped). Sets up the data home if it is missing. Never writes to the old "
        "checkout, never deletes and never replaces a file. Prints file counts per vehicle and fails if any old "
        "file is missing from the data home afterwards. Prints the new AUTODIAG_* name for any CAR_DIAG_* env var "
        "that is set."
    ),
)
