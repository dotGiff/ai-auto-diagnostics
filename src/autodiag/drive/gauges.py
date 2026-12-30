"""What a phone app sees of the running drive (`autodiag serve`): the state, the car, each value with its age, and the
list of gauges. docs/phone-server.md is what the app is promised.

`Follower` finds the running drive by itself, reads its log as it grows, and answers from what it last read. It reads
files only: it never opens the adapter or takes its lock, and writes nothing in the data home.

How old a value is comes from the log's `t_s` and a steady clock, never from the time of day (a Pi has no battery
clock). A value may look older than it is for a moment (after a freeze or a sleep), never newer: see `_Span`. The
logger copies slow values into the rows between reads, so only a value the log's `read` column marks counts as read:
"x" and a hex number, bit 0 for the first column after `wall`. A log from an older autodiag has no such column; its
values go out with their age unknown.

Nothing personal is sent: no VIN, folder path, user name, file name, date or time of day. A problem gets this module's
own wording, since autodiag's errors can hold full paths.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import math
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from autodiag import home as home_mod
from autodiag import makes
from autodiag.capture import triggers
from autodiag.contract import DataError
from autodiag.drive import auto, control
from autodiag.drive.watch import Tail
from autodiag.j1979 import GAUGES
from autodiag.readers import READ_COL, readings

AGREEMENT = 1  # the version of what the app is promised; moves with the /v1 in the address
LOOK_S = 2.0  # how often to check which drive runs
STALL_S = 5.0  # no new row for this long: the logger has adapter trouble
NO_ANSWER_S = 5.0  # rows, but nothing read from the car for this long
KEEP_S = 60.0  # a value older than this is sent as null
WATCHER_S = 30.0  # the key-on watcher rewrites its state file at least this often
PROMPT_S = 1.0  # a row whose moment is known this closely is taken as just written
ENHANCED_OLD_S = 30  # the age limit of a make profile's column

MESSAGES = {
    "live": "Live",
    "starting": "The drive just started. The first readings take up to 40 seconds.",
    "no_answer": "The car stopped answering. The key may be off.",
    "stalled": "The drive log stopped getting new readings. Check the adapter.",
    "waiting": "Waiting for the key. The drive log starts by itself.",
    "off": "No drive is running, and none will start by itself.",
    "error": "autodiag can't read its files on the computer it runs on.",
}
JOINING = "A drive is running. Waiting for its next reading."
ADAPTER_SILENT = "The adapter isn't answering. If this lasts, unplug it and plug it back in."
POLL_S = {"waiting": 5, "off": 5, "error": 5}  # every other state: 1

_NUMBER = re.compile(r"[+-]?(\d+)(\.\d*)?([eE][+-]?\d+)?|[+-]?\.\d+([eE][+-]?\d+)?")


# time.monotonic stands still while a Mac or a Linux computer sleeps, so a value from before would look new after it.
# These two count the sleep: Linux has the first, macOS the second (on Linux that name is a clock that doesn't).
_STEADY = getattr(time, "CLOCK_BOOTTIME", None)
if _STEADY is None and sys.platform == "darwin":
    _STEADY = time.CLOCK_MONOTONIC_RAW


def steady():
    """Seconds on a clock that is never set and goes on while the computer sleeps (elsewhere: time.monotonic)."""
    return time.monotonic() if _STEADY is None else time.clock_gettime(_STEADY)


def number(cell):
    """A log cell as the number it holds, never rounded; None when blank or not a (finite) number."""
    m = _NUMBER.fullmatch(cell or "")
    if not m or len(cell) > 400:  # no number needs more, and Python refuses to read a really long one
        return None
    value = float(cell)
    if not math.isfinite(value):
        return None
    return int(cell) if m.group(1) and not (m.group(2) or m.group(3)) else value


def note(line):
    """Print one line where `autodiag serve` runs. Nobody may be reading it any more: that never stops the server."""
    with contextlib.suppress(OSError, ValueError):
        print(line, file=sys.stderr, flush=True)


def _short_hash(prefix, *parts):
    return f"{prefix}-{hashlib.sha256(chr(0).join(parts).encode()).hexdigest()[:8]}"


def _decimals(did):
    step = abs(did.mul / did.div)
    return 0 if step >= 1 or did.unit == "°C" else min(2, math.ceil(-math.log10(step)))


def gauge_entries(columns, vehicle_dir):
    """The gauge list for a log's columns: GAUGES' own order, then the make profile's columns (the profile's name and
    unit), then any other column under its own name."""
    own = {}
    if any(c not in GAUGES for c in columns):
        try:
            profile, _ = makes.for_vehicle(vehicle_dir)
            own = {d.column: d for d in profile.dids if d.column} if profile else {}
        except Exception:  # noqa: BLE001  a damaged profile or scan costs these columns their names, not the drive
            pass
    out = []
    for key in [k for k in GAUGES if k in columns] + [c for c in columns if c not in GAUGES]:
        g, did = GAUGES.get(key), own.get(key)
        if g and g.codes:
            entry = {"label": g.label, "short": g.short, "unit": None, "kind": "code", "codes": g.codes}
        elif g:
            entry = {"label": g.label, "short": g.short, "unit": g.unit, "kind": "number", "decimals": g.decimals}
            entry["scale"] = list(g.scale) if g.scale else None
        else:
            unit = did.unit if did and did.unit not in ("", "count", "raw") else None
            entry = {"label": did.name if did else key, "short": key, "unit": unit, "kind": "number"}
            entry |= {"decimals": _decimals(did) if did else 2, "scale": None}
        out.append({"key": key, **entry, "old_after_s": g.old_after_s if g else ENHANCED_OLD_S})
    return out


class _Span:
    """A stretch of the log with one answer to "when, on the server's clock, was `t_s` 0?".

    A row was written after the look that didn't have it yet and before the look that did, so each look gives an
    earliest (`lo`) and a latest (`hi`) answer. When they are close, the latest is right. When they are not (the server
    was frozen, or its check for the running drive took long), the earliest is used, so no value looks newer than it is,
    and the next rows start a new span. So do rows that show that `t_s` stood still for a while: the logger's clock
    stops when the computer sleeps. Values from the span before keep their own, true age."""

    def __init__(self):
        self.lo, self.hi = -math.inf, None

    def fits(self, lo):
        return self.hi is not None and self.close and lo <= self.hi + PROMPT_S

    def narrow(self, lo, hi):
        self.lo, self.hi = max(self.lo, lo), hi if self.hi is None else min(self.hi, hi)

    @property
    def close(self):
        return self.hi - self.lo <= PROMPT_S + 1e-6

    def at(self, t):
        """When `t_s` t was, on the server's clock. None for the rows that were there at the first look: the computer
        may have slept since, so how old they are can't be known."""
        return None if self.hi is None else (self.hi if self.close else self.lo) + t


class _Drive:
    """One running drive's log, read as it grows."""

    def __init__(self, vehicle_dir, log, salt, now):
        self.vehicle_dir, self.log = vehicle_dir, log
        self.car = vehicle_dir.name
        # salted: without it the date and time in the file name could be found by trying them all
        self.id = _short_hash("d", salt, self.car, log.name)
        self.tail = None
        self.file = None  # which file `tail` reads
        self.started = False  # the first look at the log is done
        self.header, self.gauges, self.gauges_id = None, [], None
        self.before = now  # every row not read yet was written after this
        self._reset(now)

    def _reset(self, now):
        self.rows = False  # the log has a row
        self.since = now  # until a row arrives, how long the log has been quiet counts from here
        self.stopped = False  # the server (or the computer) stood still before a row was seen arriving
        self.span = _Span()
        self.began = None  # the first span whose moment is known closely, for the drive's length
        self.last_t = 0.0
        self.answered = None  # (span, t_s) of the newest row with a value read
        self.cells = {}  # column -> (value, span, t_s)

    def last_row(self):
        """When the newest row was written."""
        at = self.span.at(self.last_t) if self.rows else None
        return self.since if at is None else at

    def read(self, clock):
        before = clock()
        try:
            s = self.log.stat()
            if self.file != (s.st_dev, s.st_ino):  # the first look, or another file under the same name
                self.file = (s.st_dev, s.st_ino)
                self.tail = Tail(str(self.log))
                self.tail.from_end = False  # the whole log: what this drive has already given
            rows = self.tail.rows()
            whole = not self.tail.frag  # else the logger is in the middle of a row, which is older than this look
        except FileNotFoundError:  # not written yet (or gone: then no new rows, and the drive reads as stalled)
            rows, whole = [], self.tail is None
        except csv.Error:  # a cell far too long: these rows are lost, the next look goes on after them
            rows, whole = [], True
        now = clock()  # after the read: no row in it was written later
        arriving = self.started  # rows already there at the first look have an unknown age
        self.started = True
        if self.tail and self.tail.header is not None and self.tail.header is not self.header:
            if self.header is not None:  # the file was replaced
                self._reset(now)
                arriving = False
            self._columns(self.tail.header)
        timed = [(t, row) for row in rows if (t := number(row.get("t_s"))) is not None]
        paused = None  # (span, t_s) to date the first row's values by, instead of the row's own
        if timed and arriving:
            lo, hi = self.before - timed[0][0], now - timed[-1][0]
            if not self.span.fits(lo):
                old, self.span = self.span, _Span()
                if old.hi is not None and not old.close and lo <= old.hi + PROMPT_S:
                    self.span.lo, self.span.hi = old.lo, old.hi  # still true, so each look brings them closer
                if old.hi is not None:
                    known = old.at(0)
                else:  # nothing to compare it with but the server's own looks
                    known = -math.inf if self.stopped else math.inf
                if old.hi is None and self.rows:  # these rows were there at the first look, so written before it
                    known = min(known, self.since - self.last_t)
                if lo > known + PROMPT_S:  # `t_s` stood still, so this row's values may be from before that
                    paused = (old, self.last_t)
                if old.hi is None:  # from here on it can be told how long nothing was read
                    self.answered = (self.span, timed[0][0])
            self.span.narrow(lo, hi)
            if self.began is None and self.span.close:
                self.began = self.span
        for t, row in timed:
            self._add(t, row, *(paused or (self.span, t)))
            paused = None
        self.stopped = self.span.hi is None and (self.stopped or now - self.before > LOOK_S)
        if whole:
            self.before = before

    def _columns(self, header):
        self.header = header
        self.columns = [c for c in readings(header) if c not in ("t_s", "wall")]
        self.marked = READ_COL in header
        first = header.index("wall") + 1 if "wall" in header else 0
        self.bits = {c: 1 << (i - first) for i, c in enumerate(header) if i >= first and c in self.columns}
        self.gauges = gauge_entries(self.columns, self.vehicle_dir)
        self.gauges_id = _short_hash("g", self.car, json.dumps(self.gauges))

    def _add(self, t, row, span, read_t):
        if not self.rows:
            self.rows, self.answered = True, (self.span, t)
        self.last_t = t
        values = {c: number(row.get(c)) for c in self.columns}
        if self.marked:
            mark = row.get(READ_COL) or ""
            bits = int(mark[1:], 16) if re.fullmatch(r"x[0-9a-fA-F]+", mark) else 0  # a broken mark: nothing read
            values = {c: v for c, v in values.items() if bits & self.bits.get(c, 0)}
            answered = any(v is not None for v in values.values())
        else:  # copies can't be told from readings; rpm is read on every row and never copied
            answered = any(v is not None for c, v in values.items() if c == "rpm" or "rpm" not in values)
        if answered:
            self.answered = (self.span, t)
        self.cells.update({c: (v, span, read_t) for c, v in values.items() if v is not None})


@dataclass(frozen=True)
class _Seen:
    """Everything an answer needs, replaced whole after each look, so a request never waits for a read."""

    state: str  # "drive", "waiting", "off" or "error"
    car: str | None = None
    drive_id: str | None = None
    gauges_id: str | None = None
    keys: tuple = ()
    # every time below is on the server's clock; None: not known, since no row has been seen arriving
    cells: dict | None = None  # column -> (value, when it was read)
    rows: bool = False
    began: float | None = None
    last_t: float = 0.0
    last_row: float = 0.0
    answered: float | None = None
    marked: bool = True
    adapter_silent: bool = False


class Follower:
    """Call `tick()` a few times a second; `live()` and `gauge_list()` answer at any time, from any thread.

    clock: steady seconds, which should count the computer's sleep. wall: the time of day, only ever compared with
    file times on this computer. running: is the logger of this `.drive.json` alive (default: `drive.control`'s own
    check)."""

    def __init__(self, home, clock=steady, wall=time.time, running=None):
        self.home, self.clock, self.wall = Path(home), clock, wall
        self.running = running or (lambda st: control.ours(st, "log"))
        self.salt = control.boot_id() or secrets.token_hex(8)  # a drive never outlives a boot
        self.drive = None
        self.idle = _Seen("off")
        self.looked = None
        self.last_car = None
        self.list = {"gauges_id": None, "car": None, "gauges": []}
        self.watchers = {}  # vehicle folder -> (its state file's identity, steady time of its last change)
        self.bad = None  # what is wrong with the state files, after the last look
        self.trouble = None  # the last problem printed, so it is printed once
        self.seen = self.idle

    # ---------------------------------------------------------------------------------------- reading
    def tick(self):
        now = self.clock()
        try:
            look = self.looked is None or now - self.looked >= LOOK_S
            if look:
                gap = 0 if self.looked is None else now - self.looked
                if gap > 2 * LOOK_S:  # stopped or asleep: the watcher may have been too, so that time doesn't count
                    self.watchers = {k: (ident, at + gap) for k, (ident, at) in self.watchers.items()}
                self.looked = now
                self._look(now)
            if self.drive:
                self.drive.read(self.clock)
            self.seen = self._picture(self.clock())
            if look:
                self._report(self.bad)
        except Exception as ex:  # noqa: BLE001  never let one bad file end the server; the app gets the error state
            self._report(f"Can't read the drive: {type(ex).__name__}: {ex}")
            self.drive, self.looked = None, now
            self.idle = self.seen = _Seen("error", car=self.last_car)

    def _report(self, trouble):
        if trouble and trouble != self.trouble:
            note(trouble)
        self.trouble = trouble

    def _cars(self):
        if not self.home.is_dir():
            raise FileNotFoundError(f"no data home at {self.home}")
        for folder in (home_mod.vehicles_dir(self.home), home_mod.listings_dir(self.home)):
            if folder.is_dir():
                yield from sorted(p for p in folder.iterdir() if home_mod.is_vehicle_name(p.name) and p.is_dir())

    def _look(self, now):
        """Which drive runs; with none, whether the key-on watcher is alive."""
        cars, found, bad = list(self._cars()), [], {}
        for vdir in cars:
            try:
                st = control.load(vdir)
                running = bool(st) and self.running(st)
            except DataError as ex:
                bad[vdir.name] = f"{ex.cause} {ex.fix}"
                continue
            except (OSError, TypeError, ValueError, OverflowError) as ex:  # the last three: a value that is no pid
                bad[vdir.name] = f"Can't read {control.state_path(vdir)}: {ex}"
                continue
            if running:
                if isinstance(st.get("log"), str) and st["log"]:
                    found.append((vdir, Path(st["log"])))
                else:
                    bad[vdir.name] = f"{control.state_path(vdir)} doesn't say which log the drive writes."
        self.bad = " ".join(bad.values()) or None
        watcher = self._watcher(cars, now)
        if found:
            self._follow(found, now)
            return
        self.drive = None
        if watcher and watcher[1] and watcher[0] not in bad:  # another car's bad file doesn't stop this one
            self.idle = _Seen("waiting", car=watcher[0])
        elif bad:
            self.idle = _Seen("error", car=self.last_car if self.last_car in bad else next(iter(bad)))
        else:
            self.idle = _Seen("off", car=self.last_car or (watcher[0] if watcher else None))

    def _follow(self, found, now):
        cur = self.drive
        current = [f for f in found if cur and f == (cur.vehicle_dir, cur.log)]
        if current and (len(found) == 1 or now - cur.last_row() < STALL_S):
            return

        def grew(f):
            try:
                return f[1].stat().st_mtime_ns
            except OSError:
                return 0

        vdir, log = max(found, key=grew)
        if not current or (vdir, log) != current[0]:
            self.drive = _Drive(vdir, log, self.salt, now)
            self.last_car = vdir.name

    def _watcher(self, cars, now):
        """(car, is it alive) for the key-on watcher whose state file changed last, or None if none ever ran."""
        best = None
        for vdir in cars:
            try:
                s = (vdir / auto.STATE).stat()
            except OSError:  # none, or a logs folder that can't be read
                self.watchers.pop(vdir, None)
                continue
            ident = (s.st_mtime_ns, s.st_ino, s.st_size)
            old = self.watchers.get(vdir)
            if old is None:  # the first look has only the file's time to go by
                age = self.wall() - s.st_mtime
                self.watchers[vdir] = (ident, now - age if age >= 0 else -math.inf)
            elif old[0] != ident:
                self.watchers[vdir] = (ident, now)
            changed = self.watchers[vdir][1]
            if best is None or changed > best[1]:
                best = (vdir.name, changed)
        if best is None:
            return None
        quiet = now - best[1]
        return best[0], quiet < WATCHER_S or quiet < self._watcher_poll() * 3

    def _watcher_poll(self):
        try:
            return auto.settings_of(self.home)["poll_s"]
        except DataError:  # the watcher doesn't start on a bad setting either
            return 0

    def _picture(self, now):
        d = self.drive
        if d is None:
            return self.idle
        if d.gauges_id:
            self.list = {"gauges_id": d.gauges_id, "car": {"name": d.car}, "gauges": d.gauges}
        return _Seen(
            state="drive",
            car=d.car,
            drive_id=d.id,
            gauges_id=d.gauges_id,
            keys=tuple(g["key"] for g in d.gauges),
            cells={c: (v, span.at(t)) for c, (v, span, t) in d.cells.items()},
            rows=d.rows,
            began=(d.began or d.span).at(0),
            last_t=d.last_t,
            last_row=d.last_row(),
            answered=d.answered[0].at(d.answered[1]) if d.answered else None,
            marked=d.marked if d.header else True,
            adapter_silent=now - d.last_row() >= STALL_S and triggers.logger_paused(d.log, self.wall()),
        )

    # ---------------------------------------------------------------------------------------- answering
    @staticmethod
    def _state(s, now):
        """(state, message); the first that fits wins."""
        if s.state != "drive":
            return s.state, MESSAGES[s.state]
        if not s.rows:
            return "starting", MESSAGES["starting"]
        if now - s.last_row >= STALL_S:
            return "stalled", ADAPTER_SILENT if s.adapter_silent else MESSAGES["stalled"]
        if s.answered is None:
            return "starting", JOINING
        if s.last_row - s.answered > NO_ANSWER_S:
            return "no_answer", MESSAGES["no_answer"]
        if all(at is None for _, at in s.cells.values()):
            return "starting", JOINING if s.cells else MESSAGES["starting"]
        return "live", MESSAGES["live"]

    @staticmethod
    def _value(s, key, now):
        if key not in s.cells:
            return {"value": None, "age_s": None, "seen": False}
        value, at = s.cells[key]
        age = None if at is None else max(0.0, now - at)
        if age is None or age > KEEP_S:
            return {"value": None, "age_s": None, "seen": True}
        return {"value": value, "age_s": round(age, 1) if s.marked else None, "seen": True}

    def live(self):
        """The answer to /v1/live."""
        s, now = self.seen, self.clock()
        state, message = self._state(s, now)
        drive = None
        if s.state == "drive":
            elapsed = s.last_t if s.began is None else max(0.0, now - s.began)
            drive = {"id": s.drive_id, "elapsed_s": round(elapsed, 1)}
        return {
            "agreement": AGREEMENT,
            "state": state,
            "message": message,
            "poll_s": POLL_S.get(state, 1),
            "car": {"name": s.car} if s.car else None,
            "drive": drive,
            "gauges_id": s.gauges_id,
            "values": {key: self._value(s, key, now) for key in s.keys},
        }

    def gauge_list(self):
        """The answer to /v1/gauges: the running drive's list, or with no drive the last one seen."""
        s, last = self.seen, self.list
        if s.state == "drive" and not s.gauges_id:  # a new drive whose log has no columns yet
            last = {"gauges_id": None, "car": {"name": s.car}, "gauges": []}
        return {"agreement": AGREEMENT, **last}

    def joining(self):
        """Started mid-drive, and some values in the log weren't read again yet, so their age isn't known."""
        s = self.seen
        waits = s.rows and (s.answered is None or any(at is None for _, at in s.cells.values()))
        return waits and self._state(s, self.clock())[0] in ("starting", "live")
