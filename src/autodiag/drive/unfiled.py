"""Drives that aren't under a car yet. Every drive runs in `unfiled/<drive>/` in the data home, laid out like a car's
folder, and is filed under its car when it ends. When it isn't sure which car that is, the drive waits there until the
user says (`autodiag car file`). autodiag never picks the car itself: the VIN says it, or the user does.

What another command saves (a scan, a log, a cat-temp capture) is held here the same way while its car isn't sure
(drive.for_car). It is a "drive" here too, named <date>_<HHMM>_<what>.

    unfiled/<drive>/logs/<drive>.csv ...   the drive's files, as in a car's logs/
    unfiled/<drive>/logs/<drive>_car.json  what is known about the car (docs/data-format.md); moves with the drive
    unfiled/<drive>/answer.json            the user's answer, until the drive is filed
    unfiled/<drive>/filing.json            only while its files are being moved: where to

Filing first writes down where the drive goes, then moves one file at a time, the CSV last. After a power cut the next
run carries on from there. No file is ever replaced. Nothing here goes by a file's time or the time of day: a computer
with no clock battery can have both wrong. A lock keeps two autodiag commands from filing at once.
"""

from __future__ import annotations

import contextlib
import dataclasses
import filecmp
import json
import os
import re
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from autodiag import home as homes
from autodiag import vin_check
from autodiag.adapter.lock import PortLock
from autodiag.capture import triggers, which_car
from autodiag.contract import DataError, UserError
from autodiag.drive import control, hunts

CAR = "_car.json"
FILING = "filing.json"
ANSWER = "answer.json"
LOCK = ".lock"  # in unfiled/: one command files at a time
BUSY_LOCK = ".busy.lock"  # in a drive's folder: a command is starting it, stopping it or making its notes
LOCK_WAIT_S = 10.0
JUNK = (".DS_Store",)

# how the car is known
BY_VIN, BY_TYPED, BY_ANSWER = "vin", "typed", "answered"
# why it isn't sure that the VIN read is the whole drive's
LOST = "lost"  # the car stopped answering and its VIN couldn't be read again
AFTER_GAP = "after_gap"  # the first VIN came only after the car had stopped answering for a while
OTHER_CAR = "other_car"  # `ended`: the log ended because another car's VIN was read

ON_FILE_NOW = "on_file_now"  # a `why` of car_question only
NEW_CAR = "autodiag car new <name> --year <year> --make <make> --model <model>"


@dataclass(frozen=True)
class Verdict:
    """Which car a drive is of: `folder` and how that is known, or `why` it can't be said."""

    folder: Path | None = None
    known_by: str | None = None
    why: str | None = None
    note: str | None = None  # the user named this car although the VIN says otherwise
    ending: str | None = None  # the VIN ending to save in the car's profile.md, which has none


@dataclass(frozen=True)
class Drive:
    """A drive in unfiled/."""

    name: str
    folder: Path
    facts: dict
    verdict: Verdict
    problem: str | None = None  # why the last try to file it stopped

    @property
    def log(self) -> Path:
        return self.folder / "logs" / f"{self.name}.csv"

    @property
    def vin_ending(self) -> str | None:
        return self.facts.get("vin_ending")


@dataclass(frozen=True)
class Outcome:
    """What became of a drive: "filed" (under `folder`), "saved" (the car is known; filed once the drive has ended),
    "held" (the user is asked) or "stuck" (`problem`)."""

    drive: str
    state: str
    folder: Path | None = None
    files: list[str] = field(default_factory=list)
    problem: str | None = None
    ending_saved: str | None = None
    held: Drive | None = None


# ------------------------------------------------------------------------------------------- small files
def _read(path: Path) -> dict:
    """A JSON object, {} when there is none or it doesn't read."""
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return got if isinstance(got, dict) else {}


def _text(d: dict, key: str) -> str | None:
    return d[key] if isinstance(d.get(key), str) else None


def cars(home: Path) -> dict[str, Path]:
    """Every saved car, by its folder's path inside the data home."""
    home = Path(home).absolute()
    return {p.relative_to(home).as_posix(): p for p, _ in homes.car_folders(home)}


def key_of(home: Path, folder: Path) -> str:
    try:
        return Path(folder).absolute().relative_to(Path(home).absolute()).as_posix()
    except ValueError:  # one of them by way of a symlink
        return Path(folder).resolve().relative_to(Path(home).resolve()).as_posix()


def name_of(key: str) -> str:
    return key.rsplit("/", 1)[-1]


def shown(home: Path, key: str) -> str:
    """The car `key` names, as the user is told it and can type it back."""
    return homes.car_name(Path(home).absolute() / key)


def car_json(log: str | Path) -> Path:
    return Path(log).with_name(Path(log).stem + CAR)


def read_facts(log: str | Path) -> dict:
    """`<drive>_car.json` beside the drive's CSV, its lists and texts checked."""
    got = _read(car_json(log))
    fits = got.get("cars")
    return {**got, "cars": [c for c in fits if isinstance(c, str)] if isinstance(fits, list) else []}


def held_folder(home: Path, log: object) -> Path | None:
    """unfiled/<drive>/ for the log of a drive that is there, else None (a drive in a car's folder)."""
    if not isinstance(log, str | Path) or not log:
        return None
    folder, root = Path(log).absolute().parent.parent, homes.unfiled_dir(Path(home).absolute())
    return root / folder.name if folder.parent.resolve() == root.resolve() else None  # (the home may be a symlink)


# ------------------------------------------------------------------------------------------- which car
def _on_file(folder: Path) -> list | None:
    """The VINs the car's folder has on file; None when they can't be read."""
    try:
        return vin_check.saved_vins(folder)
    except (OSError, ValueError):
        return None


def _own(folder: Path) -> list | None:
    """`_on_file` without the adverts' VINs when there are others: an advert never outweighs those."""
    on_file = _on_file(folder)
    return [s for s in on_file or [] if not s.advertised] or on_file


def facts_of(home: Path, vin: str) -> dict:
    """What the whole VIN `vin`, read from the car, says about which saved car it is: the part of `<drive>_car.json`
    that `decide` goes by. Holds only its last 6."""
    got = which_car.find(home, vin)
    fits = [*got.cars, *got.disagree] if got.answer != which_car.MATCH else got.cars
    facts = {"vin": got.answer, "vin_ending": got.vin_ending, "cars": [key_of(home, c.folder) for c in fits]}
    if got.answer == which_car.UNKNOWN:  # the last 6 can't tell these from the car itself afterwards
        out = [
            k
            for k, f in cars(home).items()
            if any(s.fits(vin[-6:]) and not s.fits(vin) and not s.advertised for s in _on_file(f) or [])
        ]
        facts |= {"ruled_out": out} if out else {}
    return facts


def _fits_now(facts: dict, key: str, saved: list | None) -> bool:
    """Whether the VINs `saved` in the car `key` are all the one the drive read, as far as its last 6 say. False for a
    car whose whole VIN was another one when the drive read its own, and with nothing on file."""
    ending, out = _text(facts, "vin_ending"), facts.get("ruled_out")
    return bool(saved and ending) and not (isinstance(out, list) and key in out) and all(s.fits(ending) for s in saved)


def decide(home: Path, facts: dict, answer: str | None = None) -> Verdict:
    """The car, from what the logger read (`facts`), a `--vehicle` typed for this drive (`typed` in it) and the
    user's answer afterwards. The first line that fits wins."""
    known = cars(home)
    vin, ending, fits = facts.get("vin"), _text(facts, "vin_ending"), facts.get("cars") or []
    unsure, typed = _text(facts, "unsure"), _text(facts, "typed")
    if answer in known:  # the user decides, whatever the VIN says
        folder = known[answer]
        fresh = vin == which_car.UNKNOWN and not unsure and _on_file(folder) == []
        return Verdict(folder, BY_ANSWER, note=_against(home, facts, folder, answer), ending=ending if fresh else None)
    if unsure == AFTER_GAP and vin == which_car.MATCH and typed in fits and typed in known:
        return Verdict(known[typed], BY_VIN)
    if unsure:
        return Verdict(why=unsure)
    if typed and typed not in known:
        return Verdict(why="gone")
    if vin == which_car.MATCH:
        if typed and typed not in fits:
            return Verdict(why="other_car")
        car = typed or (fits[0] if fits else None)
        return Verdict(known[car], BY_VIN) if car in known else Verdict(why="gone")
    if vin == which_car.UNKNOWN:
        if not typed:
            return Verdict(why="which_or_new")
        on_file = _on_file(known[typed])
        if on_file == []:
            return Verdict(known[typed], BY_TYPED, ending=ending)
        # What an advert says never outweighs the user. The rest can fit by now: an earlier drive of the same car was
        # filed since, and saved the ending.
        own = [s for s in on_file or [] if not s.advertised]
        fine = bool(on_file) and (not own or _fits_now(facts, typed, own))
        return Verdict(known[typed], BY_TYPED) if fine else Verdict(why="other_vin")
    if vin in (which_car.SEVERAL, which_car.DISAGREE):
        if not typed:
            return Verdict(why="several")
        return Verdict(known[typed], BY_TYPED) if typed in fits else Verdict(why="not_among")
    return Verdict(known[typed], BY_TYPED) if typed else Verdict(why="no_vin")


def _against(home: Path, facts: dict, folder: Path, answer: str) -> str | None:
    """What speaks against the car the user named, for the drive's start record; None when nothing does."""
    vin, ending, fits = facts.get("vin"), _text(facts, "vin_ending"), facts.get("cars") or []
    if vin == which_car.UNKNOWN:
        own = _own(folder)
        if not own or _fits_now(facts, answer, own):
            return None
        other = f"{homes.car_name(folder)} has another VIN on file"
    elif vin in (which_car.MATCH, which_car.SEVERAL, which_car.DISAGREE) and answer not in fits:
        other = f"that is the VIN of {' or '.join(shown(home, f) for f in fits)}"
    else:
        return None
    said = f"The user said this drive is of {homes.car_name(folder)}."
    return f"The VIN read from the car ends {ending}, and {other}. {said}"


def car_question(home: Path, d: Drive, running: bool | None = False, also: list[str] | None = None) -> dict:
    """The question about a drive whose car isn't sure, as every `--json` result gives it (docs/data-format.md).
    running: it hasn't ended, so the user may be driving; None when that can't be told.
    also: the names of others that wait."""
    fits = [shown(home, c) for c in d.facts.get("cars") or []]
    typed, why = shown(home, _text(d.facts, "typed") or ""), d.verdict.why or "no_vin"
    read = f"The car's VIN ends {d.vin_ending}"
    either = " or ".join(fits)
    if d.verdict.why in ("which_or_new", "other_vin") and d.vin_ending:  # a car added since the drive read its VIN
        whole = _scan_vin(d) or d.vin_ending
        saved = [(k, f, _own(f)) for k, f in cars(home).items()]
        has_it = [f for k, f, own in saved if _fits_now(d.facts, k, own) and all(s.fits(whole) for s in own)]
        if has_it:
            fits, why = [homes.car_name(f) for f in has_it], ON_FILE_NOW
    has = (
        "has that VIN on file now. Is it that car?" if len(fits) == 1 else "have that VIN on file now. Which one is it?"
    )
    said = {
        ON_FILE_NOW: f"{read}, and {' and '.join(fits)} {has}",
        "other_car": f"You said {typed}, but the car's VIN ends {d.vin_ending}, and that is {either}. Which car is it?",
        "other_vin": f"You said {typed}, but the car's VIN ends {d.vin_ending}, and {typed} has another VIN on file. "
        "Which car is it?",
        "which_or_new": f"{read}, and no saved car is known to have that VIN. Which car is it, or is it a new one?",
        "several": f"{read}, and it may be {either}. Which one is it?",
        "not_among": f"You said {typed}, but the car's VIN ends {d.vin_ending}, and that may be {either}. "
        "Which car is it?",
        "no_vin": "The car gave no VIN. Which car is it?",
        LOST: f"{read}, but it stopped answering partway and its VIN couldn't be read again, so the adapter may have "
        "moved to another car. Which car is it?",
        AFTER_GAP: f"{read}, but that was read only after the car had stopped answering for a while, so the start of "
        "the drive may be another car's. Which car is it?",
        "gone": "The folder of the car it belongs to isn't there any more. Which car is it?",
    }
    new_car = None
    if why in ("which_or_new", "no_vin", "other_vin", "gone", LOST, AFTER_GAP):
        sure = d.vin_ending and why in ("which_or_new", "other_vin")
        new_car = NEW_CAR + (f" --vin-ending {d.vin_ending}" if sure else "")
    return {
        "drive": d.name,
        "running": running,
        "why": why,
        "question": said.get(why, said["no_vin"]),
        "vin_ending": d.vin_ending,
        "cars": fits,
        "saved_cars": [homes.car_name(f) for f in cars(home).values()],
        "command": homes.command("car", "file", "<name>", d.name),
        "new_car_command": new_car,
        "also_waiting": also or [],
    }


def question_lines(q: dict) -> list[str]:
    """A `car_question` as text."""
    lines = [q["question"]]
    if q["why"] == ON_FILE_NOW:
        each = " or ".join(f"`{homes.command('car', 'file', n, q['drive'])}`" for n in q["cars"])
        return [*lines, f"To file the drive there: {each}."]
    if q["saved_cars"] and q["why"] != "several":
        lines.append(f"Saved cars: {', '.join(q['saved_cars'])}.")
    lines.append(f"To answer: `{q['command']}`.")
    if q["new_car_command"]:
        lines.append(f"For a car you haven't saved, first: `{q['new_car_command']}`.")
    return lines


def open_question(home: Path, log: object = None) -> dict | None:
    """`car_question` for what `--json` answers, None when nothing waits for one. Of several drives: the one of `log`,
    else the running one, else the newest. A drive whose car is known, but that can't be filed, isn't one of them.
    Never raises: the command that shows it has something else to do."""
    try:
        home = Path(home).absolute()
        now, told = None, False
        with contextlib.suppress(UserError):
            now, told = running(home), True
        # A folder that is gone by now was filed while it was read.
        asked = [d for d in _all(home) if d.name != now and d.verdict.folder is None and d.folder.is_dir()]
        busy = {d.name for d in asked if being_written(home, d)}  # a log or a scan that another command still writes
        asked = [d for d in asked if d.name not in busy or not unread(d)]
        asked.sort(key=lambda d: d.name in busy)
        live = get(home, now) if now else None
        if live and live.verdict.folder is None and not unread(live):
            asked.append(live)
        if not asked:
            return None
        mine = Path(log).stem if isinstance(log, str | Path) else None
        d = next((d for d in asked if d.name == mine), asked[-1])
        return car_question(
            home,
            d,
            running=d is live or d.name in busy or (False if told else None),
            also=[o.name for o in asked if o is not d],
        )
    except (UserError, OSError, TypeError, ValueError):  # the last two: a damaged file
        return None


def open_question_lines(q: dict | None) -> list[str]:
    """`open_question` as text, for a command that is about something else."""
    if not q:
        return []
    state = {
        True: "runs, and its car is not known yet",
        False: "waits for its car",
        None: "may still run; its car is not known",
    }
    first = f"The drive {q['drive']} {state[q['running']]}."
    more = len(q["also_waiting"])
    also = [f"{more} more {'waits' if more == 1 else 'wait'}: `autodiag car file` lists them all."] if more else []
    return [first, *question_lines(q), *also]


def nobody_knows(home: Path, log: object) -> bool:
    """The drive of `log` logged something, and which car it is of isn't sure."""
    try:
        held = held_folder(home, log)
        return held is not None and not empty(held) and known(home, log) is None
    except (UserError, OSError):  # said or not, the drive must be stopped
        return False


def question(home: Path, d: Drive) -> list[str]:
    """What to tell the user about a drive that waits, and the command that answers."""
    return [d.problem] if d.problem else question_lines(car_question(home, d))


# ------------------------------------------------------------------------------------------- the folder
@contextlib.contextmanager
def filing_lock(home: Path, wait: float | None = None):
    """One autodiag command at a time starts a drive's folder or files drives. True when it is ours; False when another
    command still had it after `wait` seconds (LOCK_WAIT_S)."""
    root = homes.unfiled_dir(Path(home))
    root.mkdir(exist_ok=True)
    lock, end = PortLock(root / LOCK), time.monotonic() + (LOCK_WAIT_S if wait is None else wait)
    while not lock.held and time.monotonic() < end:
        try:
            lock.acquire()
        except UserError as ex:
            if ex.error != "port_busy":
                raise DataError(
                    "cannot_write_unfiled", f"Could not write in {root}.", "Check the data home's permissions."
                ) from ex
            time.sleep(0.1)
    try:
        yield lock.held
    finally:
        lock.release()


def create(home: Path, now, typed: Path | None, what: str | None = None, file=None) -> Path:
    """A new drive's folder, unfiled/<date>_test_drive_<HHMM>/, or _2, _3 ... when a car or another drive has that
    name. typed: the car named with `--vehicle` for this drive. what: another command's result instead, in
    unfiled/<date>_<HHMM>_<what>/. file(name): where in a car's folder that goes; no car may have it already."""
    root = homes.unfiled_dir(home)
    root.mkdir(exist_ok=True)
    while True:
        folders = [*(root / d for d in _names(root)), *(p for p, _ in homes.car_folders(home))]
        drive = control.free_stem(
            [root, *(p / "logs" for p in folders)],
            now,
            f"{homes.stamp(now)}_{what}" if what else None,
            (lambda name, folders=folders: any((p / file(name)).exists() for p in folders)) if file else None,
        )
        folder = root / drive
        try:
            folder.mkdir()
        except FileExistsError:  # (a file of that name)
            continue
        (folder / "logs").mkdir()
        facts = {"car": None, "known_by": None, "vin": None, "vin_ending": None, "cars": []}
        facts["typed"] = key_of(home, typed) if typed else None
        control.write_state(car_json(folder / "logs" / f"{drive}.csv"), facts)
        return folder


def _names(root: Path) -> list[str]:
    with contextlib.suppress(OSError):
        return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    return []


# what a start leaves behind when the logger never wrote a row
START_FILES = (".csv", "_obd.out", "_watch.txt", "_watch.err", ".summary.txt", "_mic.out", "_memo.mka", "_start.json")


def empty(folder: Path) -> bool:
    """A start that failed, or was cut off by a power cut: no row, no recording, nothing but start messages."""
    log = folder / "logs" / f"{folder.name}.csv"
    if not folder.is_dir() or (folder / FILING).exists() or rows(log) or _recording(log):
        return False
    own = {f"{folder.name}{end}" for end in (*START_FILES, CAR)} | {ANSWER, BUSY_LOCK, *JUNK}
    return all(f in own or _half_written(f) for _, _, names in os.walk(folder) for f in names)


def drop_failed(home: Path) -> None:
    """Remove the folders of starts that logged nothing. Called by the next start, when no drive runs."""
    root = homes.unfiled_dir(home)
    for name in _names(root):
        lock = _take(home, root / name, name) if empty(root / name) else None
        if lock:
            shutil.rmtree(root / name, ignore_errors=True)
            lock.release()


def _recording(log: Path) -> bool:
    with contextlib.suppress(OSError):
        return log.with_name(f"{log.stem}_memo.mka").stat().st_size > 4096
    return False


def rows(log: Path) -> int:
    try:
        return max(0, log.read_bytes().count(b"\n") - 1)
    except OSError:
        return 0


def get(home: Path, name: str) -> Drive | None:
    """The drive `name` in unfiled/, or None."""
    home = Path(home).absolute()
    root = homes.unfiled_dir(home)
    if name not in _names(root):
        return None
    folder = root / name
    facts, plan = read_facts(folder / "logs" / f"{name}.csv"), _read(folder / FILING)
    given = _read(folder / ANSWER)
    answer, told = _text(given, "car"), given.get("told")
    if answer and isinstance(told, dict) and told != _known_now(facts):
        # the logger learned more since: when that speaks against the answer, the user hasn't been told yet
        facts = {**facts, "typed": answer}
        verdict = decide(home, facts)
        if verdict.known_by == BY_TYPED:
            verdict = dataclasses.replace(verdict, known_by=BY_ANSWER)
    else:
        verdict = decide(home, facts, answer)
    if plan:  # being filed: it goes on to where it was going
        to = cars(home).get(_text(plan, "to") or "")
        verdict = Verdict(to, _text(plan, "known_by") or BY_ANSWER) if to else Verdict(why="gone")
    return Drive(name, folder, facts, verdict)


def _known_now(facts: dict) -> dict:
    """What the logger knows about the car so far."""
    return {k: facts.get(k) for k in ("vin", "vin_ending", "cars", "unsure")}


def _all(home: Path) -> list[Drive]:
    """The drives in unfiled/, without starts that logged nothing and moves between two cars."""
    out = []
    for name in _names(homes.unfiled_dir(Path(home).absolute())):
        d = get(home, name)
        if d and not empty(d.folder) and not _read(d.folder / FILING).get("from"):
            out.append(d)
    return out


def running(home: Path) -> str | None:
    """The name of the drive that runs now, wherever it is; None for none. DataError when that can't be told."""
    st = control.load(home)
    return Path(st["log"]).stem if st and control.is_live(st) and isinstance(st.get("log"), str) else None


def known(home: Path, log: str | Path) -> Path | None:
    """The folder of the car a drive is of, None when that isn't sure."""
    held = held_folder(home, log)
    if held is None:
        return Path(log).parent.parent
    d = get(home, held.name)
    return d.verdict.folder if d else None


def about(home: Path, log: str | Path | None) -> tuple[dict, Drive | None]:
    """({"car", "known_by", "vin_ending"}, the drive if it is in unfiled/) for a drive's log. car: None while it isn't
    sure."""
    if not log:
        return {"car": None, "known_by": None, "vin_ending": None}, None
    held = held_folder(home, log)
    facts = read_facts(log)
    if held is None:
        car = homes.car_name(Path(log).absolute().parent.parent)
        return {"car": car, "known_by": _text(facts, "known_by"), "vin_ending": _text(facts, "vin_ending")}, None
    d = get(home, held.name)
    if d is None:
        return {"car": None, "known_by": None, "vin_ending": None}, None
    v = d.verdict
    car = homes.car_name(v.folder) if v.folder else None
    return {"car": car, "known_by": v.known_by, "vin_ending": d.vin_ending}, d


def unread(d: Drive) -> bool:
    """The logger hasn't tried to read the VIN yet, and the user hasn't answered."""
    return d.facts.get("vin") is None and d.verdict.known_by != BY_ANSWER


def sure(home: Path, log: str | Path) -> Path | None:
    """`known`, but None until the logger has tried to read the VIN: a car named with `--vehicle` can still turn out to
    be another one."""
    held = held_folder(home, log)
    if held is None:
        return Path(log).parent.parent
    d = get(home, held.name)
    return None if d is None or unread(d) else d.verdict.folder


def in_use(d: Drive) -> bool:
    """A command still writes in the drive's folder, or works on its files."""
    if not (d.folder / BUSY_LOCK).is_file():
        return False
    lock = PortLock(d.folder / BUSY_LOCK)
    try:
        lock.acquire()
    except UserError as ex:
        return ex.error == "port_busy"
    lock.release()
    return False


def being_written(home: Path, d: Drive) -> bool:
    """`in_use`, but not a drive that has ended and whose recording is being turned into text."""
    if not in_use(d):
        return False
    with contextlib.suppress(UserError):
        st = control.load(home)
        ours = st and isinstance(st.get("log"), str) and Path(st["log"]).stem == d.name
        return not ours or control.is_live(st)
    return True


def waiting(home: Path) -> list[Drive]:
    """The drives that have ended and need the user, in name order."""
    now = running(home)
    out = []
    for d in _all(home):
        if d.name != now:
            taken = _taken(_moves(home, d.name, d.folder, None, d.verdict.folder)) if d.verdict.folder else None
            if taken or not d.verdict.folder:
                out.append(Drive(d.name, d.folder, d.facts, d.verdict, _taken_text(taken) if taken else None))
    return out


# ------------------------------------------------------------------------------------------- filing
def _half_written(name: str) -> bool:
    """A state file a power cut stopped halfway (control.write_state); the whole one is beside it."""
    return name.startswith(".") and name.endswith(".tmp")


def _part_of(name: str, drive: str) -> bool:
    """Does the file `name` start with the drive's? Not `<drive>_2.csv`, which is another drive's."""
    rest = name.removeprefix(".").removeprefix(drive)
    return name.removeprefix(".") != rest and bool(re.match(r"[._]", rest)) and not re.match(r"_\d+[._]", rest)


def _own_files(logs: Path, drive: str) -> list[Path]:
    """The drive's files in a car's logs/, without those of another log whose name only starts the same."""
    names = [p.name for p in logs.iterdir() if p.is_file() and not _half_written(p.name)]
    made = {f"{drive}_annotated", f"{drive}_memo_notes"}  # CSVs made from this drive
    others = {n[:-4] for n in names if n.endswith(".csv") and n.startswith(f"{drive}_")} - made
    return [logs / n for n in sorted(names) if _part_of(n, drive) and not any(_part_of(n, o) for o in others)]


def _moves(home: Path, drive: str, held: Path, source: Path | None, to: Path) -> list[tuple[Path, Path]]:
    """(from, to) for each file of the drive, its CSV last. source: the car whose logs/ has it; None: `held` does."""
    if source:
        with contextlib.suppress(OSError):
            own = [*_own_files(source / "logs", drive), *(source / f for f in _elsewhere(drive, source, to))]
            return _csv_last([(p, to / p.relative_to(source)) for p in own if p.is_file()], drive)
        return []
    own = {held / n for n in (FILING, ANSWER, BUSY_LOCK)}
    files = [Path(d) / f for d, _, names in os.walk(held) for f in names if f not in JUNK and not _half_written(f)]
    return _csv_last([(p, to / p.relative_to(held)) for p in files if p not in own], drive)


def _elsewhere(drive: str, *folders: Path) -> list[str]:
    """The drive's files outside logs/ (a scan's), as its `_car.json` lists them, wherever that file is now."""
    for folder in folders:
        got = read_facts(folder / "logs" / f"{drive}.csv").get("files")
        if isinstance(got, list):
            return [f for f in got if isinstance(f, str) and re.fullmatch(r"scans/[^/\\]+", f)]
    return []


def _csv_last(moves, drive):
    return sorted(moves, key=lambda m: (m[0].name == f"{drive}.csv", str(m[0])))


def _taken(moves) -> list[Path]:
    """The names another file already has. One with the same content is a file an interrupted run moved."""
    return [to for old, to in moves if (to.exists() or to.is_symlink()) and not _same(old, to)]


def _taken_text(taken: list[Path]) -> str:
    more = f" (and {len(taken) - 1} more)" if len(taken) > 1 else ""
    return (
        f"Its car is known, but {taken[0]}{more} already exists and autodiag never replaces a file. Rename that one, "
        "then run `autodiag car file`."
    )


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b) or filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def _move(old: Path, new: Path) -> None:
    """Move a file and never replace one. Stopped anywhere, the file is whole under the old name, the new or both."""
    new.parent.mkdir(parents=True, exist_ok=True)
    part = new.with_name(f".{new.name}.autodiag-part")
    part.unlink(missing_ok=True)  # from a copy that was cut short
    if new.exists() and _same(old, new):  # an interrupted run got this far
        _keep(new.parent)
        old.unlink()
        return
    try:
        os.link(old, new)
    except FileExistsError:
        raise
    except OSError:  # no hard links here, or the car's folder is on another disk
        try:
            shutil.copy2(old, part)
            with open(part, "rb+") as f:
                os.fsync(f.fileno())
        except OSError:
            part.unlink(missing_ok=True)
            raise
        if new.exists():
            part.unlink()
            raise FileExistsError(17, "File exists", str(new)) from None
        os.rename(part, new)
    _keep(new.parent)
    old.unlink()


def _keep(folder: Path) -> None:
    """The names in `folder` on the disk itself, so a power cut never keeps the removal of a file and loses its new
    name."""
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _record(old: Path, to: Path, drive: str, plan: dict) -> None:
    """The car in `<drive>_car.json`, and a disagreement the user settled in `<drive>_start.json`. A file that was moved
    already has it."""
    path = old / f"{drive}{CAR}"
    if not (to / path.name).exists() and (path.exists() or not plan.get("from")):
        facts = read_facts(old / f"{drive}.csv")
        control.write_state(path, {**facts, "car": name_of(plan["to"]), "known_by": plan.get("known_by")})
    start = old / f"{drive}_start.json"
    if not (to / start.name).exists():
        was = _read(start)
        now = {k: v for k, v in was.items() if k != "car_disagreement"}  # an earlier answer's, when a drive moves on
        if plan.get("note"):
            now["car_disagreement"] = plan["note"]
        if now != was:
            control.write_state(start, now)


def _carry_on(home: Path, held: Path) -> Outcome:
    """File the drive as filing.json says, from wherever an earlier run stopped. The caller has its lock (`_take`)."""
    plan, known_cars = _read(held / FILING), cars(home)
    drive, to = _text(plan, "drive") or held.name, known_cars.get(_text(plan, "to") or "")
    source = known_cars.get(_text(plan, "from") or "") if plan.get("from") else None
    if to is None or (plan.get("from") and source is None):
        gone = name_of(_text(plan, "from" if to else "to") or "")
        text = f"It was being moved when the folder of {gone} went. Put that folder back, then run `autodiag car file`."
        return Outcome(drive, "stuck", problem=text)
    moves = _moves(home, drive, held, source, to)
    if taken := _taken(moves):
        return Outcome(drive, "stuck", problem=_taken_text(taken))
    ending, saved = _text(plan, "ending"), None
    if ending:
        with contextlib.suppress(OSError, ValueError):  # a profile that can't be written never keeps a drive waiting
            vin_check.save_ending(to, ending)
            saved = ending if vin_check.profile_ending(to) == ending else None
    _record((source or held) / "logs", to / "logs", drive, plan)
    for old, new in _moves(home, drive, held, source, to):
        _move(old, new)
    _follow_state(home, source or held, to, drive)
    hunts.moved(home, (source or held) / "logs" / f"{drive}.csv", to / "logs" / f"{drive}.csv")
    for name in (ANSWER, BUSY_LOCK, FILING):
        (held / name).unlink(missing_ok=True)
    _remove_empty(held)
    files = [str(p) for p in (*(to / f for f in _elsewhere(drive, to)), *_own_files(to / "logs", drive)) if p.exists()]
    return Outcome(drive, "filed", to, files=files, ending_saved=saved)


def _remove_empty(folder: Path) -> None:
    for d, _, names in os.walk(folder, topdown=False):
        for f in names:
            if f in JUNK or _half_written(f):
                (Path(d) / f).unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # not empty: something came in since, and it stays
            os.rmdir(d)


def _follow_state(home: Path, old: Path, new: Path, drive: str) -> None:
    """The last drive's state names its files where they are now."""
    path = control.state_path(home)
    try:
        st = control.read_state(path)
    except DataError:
        return
    if not st or not isinstance(st.get("log"), str):
        return
    log = Path(st["log"])
    if log.name != f"{drive}.csv" or not _same_folder(log.parent.parent, old):
        return
    control.write_state(path, moved_paths(st, old, new))


def _same_folder(a: Path, b: Path) -> bool:
    """The same folder, by whatever name: a symlink, or on a disk that ignores case, in other letters."""
    try:
        return os.path.samefile(a, b)
    except OSError:  # one of them is gone
        return Path(a).resolve() == Path(b).resolve()


def moved_paths(d: dict, old: Path, new: Path) -> dict:
    """`d` with every path under `old` now under `new`."""

    def one(v):
        if isinstance(v, str) and v.startswith(os.sep) and "\n" not in v:
            up = next((p for p in Path(v).parents if _same_folder(p, old)), None)
            return str(new / Path(v).relative_to(up)) if up else v
        return [one(x) for x in v] if isinstance(v, list) else v

    return {k: one(v) for k, v in d.items()}


def _take(home: Path, folder: Path, drive: str) -> PortLock | None:
    """The drive's lock, to be released by the caller. None when it runs, another command works on its files, or
    whether it runs can't be told."""
    lock = PortLock(folder / BUSY_LOCK)
    try:
        return None if running(home) == drive else lock.acquire()
    except UserError:
        return None


def _file(home: Path, d: Drive) -> Outcome:
    """File one drive if its car is known and nothing uses it. The filing lock is held."""
    if d.verdict.folder is None:
        return Outcome(d.name, "held", held=d)
    lock = _take(home, d.folder, d.name)
    if lock is None:
        if not os.access(d.folder, os.W_OK):
            return Outcome(d.name, "stuck", problem=_unwritable(d.folder), held=d)
        return Outcome(d.name, "saved", d.verdict.folder, held=d)
    try:
        if not _read(d.folder / FILING):
            if taken := _taken(_moves(home, d.name, d.folder, None, d.verdict.folder)):
                return Outcome(d.name, "stuck", problem=_taken_text(taken), held=d)
            _finish(d.log)
            v = d.verdict
            plan = {"drive": d.name, "to": key_of(home, v.folder), "known_by": v.known_by}
            control.write_state(d.folder / FILING, {**plan, "note": v.note, "ending": v.ending})
        return _carry_on(home, d.folder)
    except OSError as ex:
        problem = f"Its files couldn't all be moved: {ex}. Run `autodiag car file` to carry on."
        return Outcome(d.name, "stuck", problem=problem, held=d)
    finally:
        lock.release()


def _unwritable(folder: Path, ex: OSError | None = None) -> str:
    why = f": {ex.strerror}" if ex and ex.strerror else ""
    fix = "Check its permissions, then run" if ex is None or isinstance(ex, PermissionError) else "Fix that, then run"
    return f"Could not write in {folder}{why}. {fix} the command again."


def _finish(log: Path) -> None:
    """What `drive stop` does to the files, for a drive that ended without it."""
    with contextlib.suppress(Exception):  # a damaged capture must not keep the drive waiting
        triggers.finish_open(str(log))
    control.drive_clock_of({"log": str(log)})


def file_drive(home: Path, name: str, busy: PortLock | None = None) -> Outcome:
    """File the drive `name` if its car is known. busy: the caller's lock from `using`, given up only once nobody else
    can file the drive."""
    home = Path(home).absolute()
    with filing_lock(home) as ours:
        if busy:
            busy.release()
        d = get(home, name)
        if d is None:
            return Outcome(name, "stuck", problem=f"{name} isn't in {homes.unfiled_dir(home)} any more.")
        if not ours:
            return Outcome(name, "saved" if d.verdict.folder else "held", d.verdict.folder, held=d)
        return _file(home, d)


def not_yet(home: Path) -> list[Outcome]:
    """The drives whose car is known and that are still in unfiled/: one that runs, or that another command uses."""
    return [Outcome(d.name, "saved", d.verdict.folder, held=d) for d in _all(home) if d.verdict.folder]


def sweep(home: Path) -> list[Outcome]:
    """File every drive that has ended and whose car is known, and carry on with what was interrupted. Returns those it
    filed and those that are stuck."""
    home, out = Path(home).absolute(), []
    if not _names(homes.unfiled_dir(home)):
        return out
    with filing_lock(home) as ours:
        if not ours:
            return out
        for d in _all(home):
            if d.verdict.folder:
                out.append(_file(home, d))
        out += _sweep_moves(home)
        for name in _names(homes.unfiled_dir(home)):  # filed, and cut off just before its folder was removed
            folder = homes.unfiled_dir(home) / name
            if all(f in (BUSY_LOCK, *JUNK) for _, _, names in os.walk(folder) for f in names):
                if lock := _take(home, folder, name):
                    with contextlib.suppress(OSError):
                        lock.path.unlink(missing_ok=True)
                        _remove_empty(folder)
                    lock.release()
    return [o for o in out if o.state in ("filed", "stuck")]


def _sweep_moves(home: Path) -> list[Outcome]:
    """Carry on with drives on their way from one car to another."""
    root, out = homes.unfiled_dir(home), []
    for name in _names(root):
        plan = _read(root / name / FILING)
        drive = _text(plan, "drive") or name
        if plan.get("from") and (got := _carry_on_move(home, root / name, drive)):
            out.append(got)
    return out


def moving(home: Path, log: object) -> tuple[bool, Path | None]:
    """(the user wants this drive moved from the car its log is under now, the car it goes to unless that is gone)"""
    if not isinstance(log, str | Path) or not log or held_folder(home, log):
        return False, None
    home, log = Path(home).absolute(), Path(log)
    for name in _names(homes.unfiled_dir(home)):
        plan = _read(homes.unfiled_dir(home) / name / FILING)
        source = cars(home).get(_text(plan, "from") or "")
        if source and plan.get("drive") == log.stem and _same_folder(source, log.parent.parent):
            return True, cars(home).get(_text(plan, "to") or "")
    return False, None


def _carry_on_move(home: Path, held: Path, drive: str) -> Outcome | None:
    """`_carry_on` for a move between two cars; None while the drive is in use."""
    lock = _take(home, held, drive)
    if lock is None:
        return None
    try:
        return _carry_on(home, held)
    except OSError as ex:
        problem = f"Its files couldn't all be moved: {ex}. Run `autodiag car file` to carry on."
        return Outcome(drive, "stuck", problem=problem)
    finally:
        lock.release()


def outcome_lines(home: Path, got: Outcome) -> list[str]:
    """What to tell the user about one drive."""
    if got.state == "filed":
        where = Path(got.files[0]).parent if got.files else got.folder / "logs"
        lines = [f"Filed {got.drive} under {homes.car_name(got.folder)} ({where})."]
        if got.ending_saved:
            lines.append(f"Saved the VIN ending {got.ending_saved} in {got.folder / vin_check.PROFILE}.")
        return lines
    if got.state == "saved":
        when = "It is filed there once it has ended and nothing uses its files."
        return [f"{got.drive} is of {homes.car_name(got.folder)}. {when}"]
    if got.state == "held":
        return [f"{got.drive} waits in {got.held.folder}.", *question(home, got.held)]
    return [f"{got.drive}: {got.problem}"]


def answer(home: Path, name: str, car: Path) -> list[Outcome]:
    """The user says the drive `name` is of `car`: file it, or save that until it has ended. Other drives of the same
    unknown VIN are that car's too. The named drive's outcome comes first."""
    home = Path(home).absolute()
    with filing_lock(home) as ours:
        first = get(home, name)
        if first is None:
            return [Outcome(name, "stuck", problem=f"{name} isn't in {homes.unfiled_dir(home)} any more.")]
        group = [name]
        if same_unknown(first):
            more = [d for d in _all(home) if d.name != name and same_unknown(d, first)]
            if not one_unknown(more):  # scans of different cars: the answer can't be about both
                more = [d for d in more if not _scan_vin(d)]
            group += [d.name for d in more]
        out = []
        for n in group:
            folder = homes.unfiled_dir(home) / n
            plan = _read(folder / FILING)
            if plan and cars(home).get(_text(plan, "to") or ""):  # half moved: it finishes, then `--from` can move it
                d = get(home, n)
                out.append(_file(home, d) if ours else Outcome(n, "saved", d.verdict.folder, held=d))
                continue
            if plan:  # the car it was going to is gone
                key = key_of(home, car)
                v = decide(home, read_facts(folder / "logs" / f"{n}.csv"), key)
                plan = {**plan, "to": key, "known_by": BY_ANSWER, "note": v.note, "ending": v.ending}
            try:
                if plan:
                    control.write_state(folder / FILING, plan)
                control.write_state(folder / ANSWER, _answer(get(home, n), folder, key_of(home, car)))
            except OSError as ex:
                out.append(Outcome(n, "stuck", problem=_unwritable(folder, ex)))
                continue
            d = get(home, n)
            out.append(_file(home, d) if ours else Outcome(n, "saved", d.verdict.folder, held=d))
        return out


def _answer(d: Drive, folder: Path, car: str) -> dict:
    """answer.json. `corrected`: another car's name may have been shown for this drive, so for the phone app it is
    another drive from now on. `told`: what the logger knew about the car when the user answered."""
    old, typed, fits = _read(folder / ANSWER), _text(d.facts, "typed"), d.facts.get("cars") or []
    said = _text(read_facts(folder / "logs" / f"{d.name}.csv"), "typed")  # d.facts can have an earlier answer there
    named = d.facts.get("vin") == which_car.MATCH and (not said or said in fits)
    unsure = d.facts.get("unsure")
    if unsure == AFTER_GAP or (not named and not unsure):  # the VIN never settled it, so none of these was shown
        fits = []
    shown = {typed, _text(old, "car"), *fits} - {None, car}
    return {"car": car, "corrected": bool(shown or old.get("corrected")), "told": _known_now(d.facts)}


def corrected(home: Path, log: str | Path) -> str:
    """The name of the car the user corrected this drive to, else ""."""
    held = held_folder(home, log)
    got = _read(held / ANSWER) if held else {}
    return name_of(_text(got, "car") or "") if got.get("corrected") else ""


def same_unknown(d: Drive, other: Drive | None = None) -> bool:
    """The drive waits because no saved car has its VIN (the one `other` has)."""
    unknown = d.facts.get("vin") == which_car.UNKNOWN and not d.facts.get("unsure") and bool(d.vin_ending)
    if not unknown or other is None:
        return unknown
    vins = {v for v in (_scan_vin(d), _scan_vin(other)) if v}  # whole VINs can differ before the last 6
    return d.vin_ending == other.vin_ending and d.verdict.why == "which_or_new" and len(vins) < 2


def one_unknown(drives: list[Drive]) -> bool:
    """Whether they all wait for the same unknown car, as far as their VINs say."""
    return all(same_unknown(a, b) for a in drives for b in drives)


def _scan_vin(d: Drive) -> str | None:
    """The whole VIN in the scan a held scan is; None for a drive, or a scan that has none."""
    files = d.facts.get("files")
    for f in files if isinstance(files, list) else []:
        if isinstance(f, str) and f.endswith(".json"):
            return vin_check.whole_vin(_read(d.folder / f).get("vin"))
    return None


def move(
    home: Path, drive: str, source: Path, to: Path, before: Callable[[Path], object] = lambda source: None
) -> Outcome:
    """Move a drive that is under the wrong car (`source`) to `to`: its own files in logs/, nothing else. A drive that
    still runs there is moved once it has ended. before(source): called once nothing stands in the way."""
    home = Path(home).absolute()
    root = homes.unfiled_dir(home)
    with filing_lock(home) as ours:
        if not ours:
            return Outcome(drive, "stuck", problem="Another autodiag command is filing drives. Try again in a moment.")
        n, held = 1, root / drive
        while held.exists() and _read(held / FILING).get("from") != key_of(home, source):
            n += 1
            held = root / f"{drive}_{n}"
        begun = cars(home).get(_text(_read(held / FILING), "to") or "")
        if begun and begun != to:  # a move to another car was cut short: finish it, then move the whole drive on
            got = _carry_on_move(home, held, drive)
            if got and got.state != "filed":
                return got
            source = begun if got else source
        if taken := _taken(_moves(home, drive, source, source, to)):
            text = (
                f"{taken[0]} already exists and autodiag never replaces a file, so nothing was moved. Rename it first."
            )
            return Outcome(drive, "stuck", problem=text)
        try:
            before(source)
        except OSError as ex:
            return Outcome(drive, "stuck", problem=_unwritable(source / "logs", ex))
        facts, key = read_facts(source / "logs" / f"{drive}.csv"), key_of(home, to)
        verdict = decide(home, facts, key)
        plan = {"drive": drive, "from": key_of(home, source), "to": key, "known_by": BY_ANSWER}
        try:
            held.mkdir(exist_ok=True)
            control.write_state(held / FILING, {**plan, "note": verdict.note, "ending": verdict.ending})
        except OSError as ex:
            return Outcome(drive, "stuck", problem=_unwritable(held, ex))
        return _carry_on_move(home, held, drive) or Outcome(drive, "saved", to)


@contextlib.contextmanager
def using(held: Path | None):
    """A command works on the drive's files (starts it, stops it, turns its recording into text): nobody files it
    meanwhile. Yields the lock, for `file_drive`. held: None for a drive in a car's folder, which is never filed."""
    lock = PortLock((held or Path()) / BUSY_LOCK)
    end = time.monotonic() + LOCK_WAIT_S
    while held and held.is_dir() and not lock.held:
        try:
            lock.acquire()
        except UserError as ex:  # another command has it; and a drive goes on without it in the end
            if ex.error != "port_busy" or time.monotonic() > end:
                break
            time.sleep(0.05)
    try:
        yield lock
    finally:
        lock.release()
