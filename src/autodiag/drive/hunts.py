"""Which leak hunt is the last one? `autodiag lean mark` adds a mark to it, and a hunt that runs is always the last one
that started, as one command at a time has the adapter.

`.leak_hunt.json` in the data home lists the logs of the last hunts, by their paths in the data home, in the order they
started. No time is compared: a computer with no clock battery can have it wrong after every start.
"""

from __future__ import annotations

import json
from pathlib import Path

from autodiag import home as homes
from autodiag.contract import UserError
from autodiag.drive import control

STATE = ".leak_hunt.json"
KEEP = 50
WORDS = ("leak_hunt", "spray")  # in the name of a log you spray and mark during


def is_hunt(name: str) -> bool:
    return any(w in name for w in WORDS)


def _load(home: Path) -> list[str]:
    try:
        got = json.loads((Path(home) / STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    logs = got.get("logs") if isinstance(got, dict) else None
    return [x for x in logs if isinstance(x, str)] if isinstance(logs, list) else []


def _key(home: Path, log: Path) -> str:
    """The log's path in the data home, whole when it is elsewhere (`log --out`)."""
    home, log = Path(home).resolve(), Path(log).resolve()
    return log.relative_to(home).as_posix() if log.is_relative_to(home) else str(log)


def started(home: Path, log: str | Path) -> None:
    """The hunt that writes `log` has started. A record that can't be written never stops the hunt."""
    from autodiag.drive import unfiled  # (it imports this module)

    try:
        key = _key(home, Path(log))
        with unfiled.filing_lock(home, wait=1):  # a filing command changes the record too; the log mustn't wait long
            control.write_state(Path(home) / STATE, {"logs": [*(x for x in _load(home) if x != key), key][-KEEP:]})
    except (OSError, UserError) as ex:
        print(f"Couldn't note this log for `autodiag lean mark` ({ex}): name it with --log.", flush=True)


def moved(home: Path, old: Path, new: Path) -> None:
    """A log was filed, or moved to another car."""
    logs = _load(home)
    was, now = _key(home, old), _key(home, new)
    if was in logs:
        control.write_state(Path(home) / STATE, {"logs": [now if x == was else x for x in logs]})


def _folders(home: Path) -> list[Path]:
    """Every car's folder, and every one in unfiled/."""
    root = Path(home).absolute()
    folders = [p for p, _ in homes.car_folders(root)]
    held = homes.unfiled_dir(root)
    folders += [p for p in held.iterdir() if p.is_dir()] if held.is_dir() else []
    return folders


def named(home: Path, name: str) -> list[Path]:
    """The logs of that file name, wherever they are."""
    return [p / "logs" / name for p in _folders(home) if (p / "logs" / name).is_file()]


def noted(home: Path) -> list[list[Path]]:
    """The hunts on record, the last one first, each as the log it wrote: more than one when somebody moved it by hand
    and two cars have that name now; none that is gone."""
    out = []
    for key in reversed(_load(home)):
        path = Path(home).absolute() / key
        if found := [path] if path.is_file() else named(home, path.name):
            out.append(found)
    return out


def on_disk(home: Path) -> list[Path]:
    """Every hunt's log, for hunts from before there was a record or from another computer."""
    made = ("_annotated.csv", "_notes.csv")
    return sorted(
        p for f in _folders(home) for p in (f / "logs").glob("*.csv") if is_hunt(p.name) and not p.name.endswith(made)
    )
