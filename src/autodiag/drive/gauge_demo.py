"""`autodiag serve --demo`: a made-up car whose drive log grows as it runs, in a temporary data home, so the real server
follows it the way it follows a real drive. Each scene is one case an app must handle; with no scene named they play one
after another, over and over. Every number is invented, and no adapter or car is involved.
"""

from __future__ import annotations

import math
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from autodiag import home as home_mod
from autodiag.capture import which_car
from autodiag.capture.log import read_mark
from autodiag.drive import auto, control, unfiled
from autodiag.drive.gauges import steady
from autodiag.readers import READ_COL

WAGON, HATCH = "2015-example-wagon", "2012-sample-hatch"
FAST = {  # read on every row
    WAGON: ("rpm", "maf_gps", "stft1_pct", "ltft1_pct", "coolant_C", "speed_kph", "throttle_pct"),
    HATCH: ("rpm", "map_kPa", "coolant_C"),
}
SLOW = {  # read on every 4th row and copied into the rows between, as the logger does on most cars
    WAGON: ("fuel_sys", "load_pct", "iat_C", "fuel_level_pct", "module_V", "dtc_mil", "dtc_count"),
    HATCH: ("load_pct", "baro_kPa", "module_V", "dtc_mil", "dtc_count"),
}
RARE = ("dtc_mil", "dtc_count")  # read on every 16th row only
NEVER = ("iat_C",)  # the car lists it and never gives it


@dataclass(frozen=True)
class Part:
    """A stretch of a scene. Times are seconds into the part. car None: no drive runs."""

    at: float = 0
    car: str | None = WAGON
    never: tuple = NEVER  # columns the car never gives
    stops: dict = field(default_factory=dict)  # column -> when the car stops giving it
    rows_from: float = 0
    rows_until: float = math.inf
    answers_until: float = math.inf
    mute_from: float = math.inf
    parked: bool = False
    marks: bool = True  # the log has its `read` column
    watcher: bool = False  # the key-on watcher is alive
    broken: bool = False  # the drive's state file can't be read
    known_from: float = 0  # when it gets known which car it is


@dataclass(frozen=True)
class Scene:
    what: str
    seconds: float  # how long it plays when the scenes run one after another
    shows: float  # seconds into the scene when it shows what it is for (`--once`)
    parts: tuple


SCENES = {
    "waiting": Scene("no drive, and one starts at key on", 12, 1, (Part(car=None, watcher=True),)),
    "starting": Scene("a drive just started, no reading yet", 12, 5, (Part(rows_from=math.inf),)),
    "drive": Scene("a normal drive; intake air temperature never reports", 60, 40, (Part(),)),
    "stopped": Scene("engine running, car standing still: speed is a real 0", 10, 5, (Part(parked=True),)),
    "gauge-stops": Scene("system voltage stops partway, the rest carries on", 85, 30, (Part(stops={"module_V": 10}),)),
    "last-drive": Scene(
        "a second drive where system voltage, which worked on the first, never reports",
        40,
        20,
        (Part(), Part(at=12, never=(*NEVER, "module_V"))),
    ),
    "no-answer": Scene("the car stops answering, as when the key is turned off", 75, 18, (Part(answers_until=8),)),
    "stalled": Scene("the log stops growing, as when the adapter has trouble", 75, 18, (Part(rows_until=8),)),
    "off": Scene("no drive, and nothing starts one by itself", 12, 1, (Part(car=None),)),
    "other-car": Scene("a new drive on another car, with other gauges", 30, 20, (Part(), Part(at=12, car=HATCH))),
    "unknown-car": Scene(
        "it isn't known which car this is; 20 s later it is, in the same drive", 40, 10, (Part(known_from=20),)
    ),
    "old-log": Scene("a log from an older autodiag: ages unknown", 15, 6, (Part(marks=False),)),
    "no-reply": Scene("the server stops answering, as when the phone loses signal", 40, 12, (Part(mute_from=10),)),
    "error": Scene("the server can't read its files", 12, 1, (Part(car=None, broken=True),)),
}


def _speed(t):
    """km/h: 10 s standing, pull away, cruise, slow down, every 60 s."""
    t %= 60
    if t < 10:
        return 0.0
    if t < 25:
        return (t - 10) * 72 / 15
    return 72.0 if t < 45 else max(0.0, 72 - (t - 45) * 6)


def _value(col, t, parked):
    speed = 0.0 if parked else _speed(t)
    wave = math.sin(t)
    return {
        "rpm": lambda: round((760 + 8 * wave if speed < 1 else 1150 + speed * 14 + 20 * wave) * 4) / 4,
        "speed_kph": lambda: round(speed),
        "maf_gps": lambda: round(3 + speed / 6 + 0.2 * wave, 2),
        "map_kPa": lambda: round(32 + speed / 2 + wave),
        "stft1_pct": lambda: round(2.3 * wave, 1),
        "ltft1_pct": lambda: 1.6,
        "coolant_C": lambda: round(min(91, 60 + t / 4)),
        "throttle_pct": lambda: round(14 + speed / 5 + wave, 1),
        "fuel_sys": lambda: 1 if t < 6 else 2,
        "load_pct": lambda: round(20 + speed / 3 + wave, 1),
        "iat_C": lambda: 24,
        "fuel_level_pct": lambda: 48.2,
        "baro_kPa": lambda: 98,
        "module_V": lambda: round(14.1 + 0.05 * wave, 3),
        "dtc_mil": lambda: 0,
        "dtc_count": lambda: 0,
    }[col]()


def _row_time(n):
    """t_s of row n: 1.2 s for a row that reads everything, 0.6 s for the three after it."""
    return n // 4 * 3.0 + 1.2 + n % 4 * 0.6


class Demo:
    """`step()` a few times a second plays the scenes into `home`, a data home made in `folder`. scene: stay on this
    one; None plays them all in turn. say: called with one line when a scene starts."""

    def __init__(self, folder, clock=steady, scene=None, say=None):
        self.home, self.clock, self.say = Path(folder), clock, say
        self.scene = scene
        for car in (WAGON, HATCH):
            (home_mod.vehicle_dir(self.home, car) / "logs").mkdir(parents=True, exist_ok=True)
        self.t0 = clock()
        self.playing = None  # (round, scene name, part number)
        self.log, self.logs = None, 0
        self.named = True  # the drive's car is known
        self.run = secrets.token_hex(4)  # in the log's name: a restarted demo is a new drive to the app
        self.part, self.t = Part(car=None), 0.0

    def running(self, st):
        """In place of "is the logger's process alive": the demo writes the log itself."""
        return self.log is not None and st.get("log") == str(self.log)

    def muted(self):
        return self.t >= self.part.mute_from

    def _now(self):
        """(round, scene name, seconds into the scene)."""
        t = self.clock() - self.t0
        if self.scene:
            return 0, self.scene, t
        rounds, t = divmod(t, sum(s.seconds for s in SCENES.values()))
        for name, s in SCENES.items():
            if t < s.seconds:
                return rounds, name, t
            t -= s.seconds
        return rounds, name, s.seconds + t  # only by a rounding error: the end of the last scene

    def step(self):
        rounds, name, t = self._now()
        parts = SCENES[name].parts
        i = max(i for i, p in enumerate(parts) if t >= p.at)
        if self.say and (self.playing is None or self.playing[:2] != (rounds, name)):
            self.say(f"Scene {name}: {SCENES[name].what}.")
        self.t = t - parts[i].at
        if self.playing != (rounds, name, i):
            self.playing, self.part = (rounds, name, i), parts[i]
            self._begin()
        self._watch()
        if self.log and not self.named and self.t >= self.part.known_from:
            self._name()
        self._write_rows()

    def _name(self):
        """What the logger writes once a second try gave it the car's VIN."""
        car = unfiled.key_of(self.home, home_mod.vehicle_dir(self.home, self.part.car))
        control.write_state(unfiled.car_json(self.log), {"vin": which_car.MATCH, "cars": [car]})
        self.named = True

    def _begin(self):
        control.state_path(self.home).unlink(missing_ok=True)
        if self.log:
            self.log.unlink(missing_ok=True)
            if held := unfiled.held_folder(self.home, self.log):
                shutil.rmtree(held, ignore_errors=True)
        self.log, self.n, self.last, self.beat = None, 0, {}, None
        if self.part.broken:
            control.state_path(self.home).write_text("{", encoding="utf-8")
        if self.part.car:
            self.logs += 1
            vdir = home_mod.vehicle_dir(self.home, self.part.car)
            drive = f"demo_drive_{self.run}_{self.logs}"
            self.named = not self.part.known_from
            if not self.named:  # as every real drive: in unfiled/ while it runs
                vdir = home_mod.unfiled_dir(self.home) / drive
                (vdir / "logs").mkdir(parents=True)
            self.log = vdir / "logs" / f"{drive}.csv"
            if not self.named:
                control.write_state(unfiled.car_json(self.log), {"vin": which_car.NO_VIN})
            self.fast, self.slow = FAST[self.part.car], SLOW[self.part.car]
            if self.part.rows_from == 0:
                cols = ["t_s", "wall", *self.fast, *self.slow, *([READ_COL] if self.part.marks else [])]
                self._append(cols)
            control.save(self.home, {"log": str(self.log)})

    def _watch(self):
        """The key-on watcher's state file, rewritten every 5 s while the part has one."""
        path = self.home / auto.STATE
        if not self.part.watcher:
            path.unlink(missing_ok=True)
        elif self.beat is None or self.t - self.beat >= 5:
            self.beat = self.t
            control.write_state(path, {"state": "parked", "beat": self.t})

    def _append(self, cells):
        with open(self.log, "ab") as f:
            f.write((",".join(str(c) for c in cells) + "\r\n").encode())

    def _write_rows(self):
        p = self.part
        while self.log and p.rows_from <= _row_time(self.n) <= min(self.t, p.rows_until):
            t = _row_time(self.n)
            asked = [*self.fast, *(c for c in self.slow if self.n % (16 if c in RARE else 4) == 0)]
            got = {
                c: _value(c, t, p.parked)
                for c in asked
                if t < p.answers_until and c not in p.never and t < p.stops.get(c, math.inf)
            }
            self.last.update({c: v for c, v in got.items() if c in self.slow})
            row = {**self.last, **got}
            cols = (*self.fast, *self.slow)
            cells = [f"{t:.2f}", f"00:{int(t) // 60 % 60:02d}:{int(t) % 60:02d}", *(row.get(c, "") for c in cols)]
            if p.marks:
                cells.append(read_mark(cols, got))
            self._append(cells)
            self.n += 1
