"""The key-on watcher: start the drive log by itself when the car turns on, and stop it after the car is switched
off. Ported from the old repo's auto_drive.py with its tests; thresholds, caps, start reasons and timing unchanged.

  autodiag drive auto run                               the watcher (what the Pi service runs; fine by hand too)
  autodiag drive auto status                            what the watcher is doing and its last log lines
  autodiag drive auto settings [KEY=VALUE ...]          show or change thresholds ([drive.auto] in config.toml)

Parked: every `poll_s` (5 s) it opens the port (exclusively), reads the battery voltage at the OBD port with
ATRV (the OBDLink EX answers from the port's always-live 12 V without waking the car), and closes the port
again, so a manual scan or `drive start` can take it between polls. It skips a poll when it sees another
process with the port open (or holding the adapter lock), and every autodiag command takes the adapter lock and
opens the port exclusively, so two never share it.
Start, whichever comes first:
  - key on: the voltage stays `wake_drop_v` (0.15 V) or more under its resting level for `wake_polls` (2)
    polls in a row (modules and fuel pump waking). Only then does it ask the PCM `0100`; an answer starts the
    drive before the crank. At most `probe_cap_per_h` (4) such requests an hour; after that it waits for the
    voltage to reach `start_v` before probing on a drop again. A door/dome-light dip can cost one 0100 each
    with the key off (a sleeping ECU just doesn't answer); steady key-off voltage costs none.
  - engine running: the voltage is at or above `start_v` (13.2 V, alternator charging), confirmed by one 0100
    answer. No answer = a charger, or surface charge right after a drive: no voltage start at that level until
    the voltage is under `start_v` again or rises LEVEL_V (0.2 V) over every silent level of the last hour
    (a cycling maintainer climbs back to the same level; its usual time under `start_v` is learned, and a
    return after a much longer or shorter time is asked about once). At most `confirm_cap_per_h` (6) silent
    checks an hour, and a charger climbing level after level may use only 4 of them (START_RESERVE keeps 2 for
    the next start and the paced checks under a charger, which can use both). The backup for a missed key on.
    On the first reading after the Pi boots it means "Pi booted after engine start".
  - the crank: a poll that lands under CRANK_V (11 V) asks 0100 once (silent = a flat battery, not a crank).
  - a drop under a charger's level that the PCM answers is labelled `car_on` (key on or running: can't tell);
    so is an answer to the periodic probe.
It then releases the port and runs the normal `drive start` (with `drive_args`), marked with the reason and
time (logs/<drive>_start.json, `drive status`). While the drive runs it never touches the port: it reads the
drive's CSV. Stop, then the normal `drive stop`:
  - no answer from the PCM (no new RPM in the log) for `no_answer_s` (60 s): key off. If the logger is still
    writing rows (its own 0100s go unanswered) that's the key off, with no extra request; if it stopped
    writing rows (stalled) the next poll asks 0100 once: silent = key off, an answer = the engine still runs
    (voltage can't tell on a smart alternator), so a new drive, at most `max_restarts` (3) times in a row.
  - RPM 0 and voltage under `stop_v` (12.8 V) for `stop_after_s` (60 s, as in #85): key on and no start, or a
    stall. Start-stop cars sit at RPM 0 and ~12.4 V at lights, so their owners set 600; when the engine runs
    again at the first check after such a stop, it logs START_STOP_ADVICE and `status` repeats it.
After an RPM-0 stop or a hand stop (`drive stop` while the engine runs) it stays disarmed until the PCM confirms
the engine is off: voltage only decides when to ask (a fall under `start_v`, or KEY_OFF_DROP_V (0.5 V) under
the highest reading since); an answer keeps it disarmed and the next check waits `offcheck_every_s` (300 s);
silence re-arms it. After a stop it ignores voltage drops for `settle_s` while the battery settles. A drive
someone started by hand is left alone. While a charger's level is held it asks 0100 every `charger_check_s`
(1200 s, inside the 6/h confirm cap): a charger can hide the key-on drop and the alternator, so such a drive
may start up to ~20 min late, and a shorter one may be missed (the documented limit). Its memory (armed,
back-offs, probe count) is kept in .auto_drive.json in the data home, so a service restart in the same boot carries on
where it was (pacing included); after a reboot only the record of missed drives and the hour's requests are kept.
The watcher belongs to the adapter, not to a car. When the adapter stops answering, or reads under NO_CAR_V (its OBD
plug is out of the car) for GONE_S over at least three polls, it forgets what it learned about the car it was on:
CAN or not, the voltages, a charger's levels, waiting for engine off. It then asks once whether the car it is in now
is on. A drive started by hand whose log kept writing rows with no answer from the car for `no_answer_s` counts as
such a move too; one whose log stood still doesn't, since the car may be the same. The other way round, a move
during a drive the watcher started, to a running car whose alternator stays under `start_v`, isn't noticed: that
would take one more key-off request after every drive. The hourly caps and the record of missed drives stay, so an
adapter that keeps dropping out never earns extra requests.
`probe_every_s` > 0 also asks 0100 that often while parked (opt-in: that does reach the car with the key off).
Smart alternators (running at 12.4-13.0 V much of the time) can hide a whole drive from the voltage rules when
the key-on drop is small and no poll lands on the crank: `autodiag drive auto status` says so when the last drive's
running volts were low, and `probe_every_s` 300 catches those drives (up to about 22 key-off 0100s an hour).
When the adapter's own protocol search finds nothing, one check is up to two 0100s: the second on protocol 2, which
the search can miss on GM Class 2 trucks. Both count under the hourly caps. Checks on a timer (probe_every_s,
charger_check_s) and a check with one 0100 left in the hour send one: the search, taking turns with protocol 2 when
that is what the car last answered on. A car seen answering on CAN is asked once, except at the first check after a
drive: the adapter may have moved to another car while the log ran, so that check may use both.
Read-only: the only OBD request is 0100 (Mode 01), through an allow-list wrapper (Guarded) that refuses anything
else, on top of the adapter session's read-only guard (autodiag.adapter.guard).
"""

from __future__ import annotations

import contextlib
import errno
import json
import math
import os
import re
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path

from autodiag import config, home
from autodiag.adapter import session
from autodiag.adapter.ports import IS_LINUX, IS_WIN, find_ports
from autodiag.capture.log import ECU_OK
from autodiag.contract import AdapterError, DataError, UsageError, UserError
from autodiag.drive import control, notes, unfiled
from autodiag.readers import newest_row

# Thresholds (issue #85). 13.2 / 12.8 V fit the repo: the clear guard treats >= 13.0 V as running and
# drive_watch's charging check expects 12.8-15.0 V with the engine running.
DEFAULTS = {
    "poll_s": 5,  # ATRV this often while parked
    "start_v": 13.2,  # at or above (and the PCM answers): engine running -> start
    "stop_v": 12.8,  # RPM 0 and under this for stop_after_s -> stop
    "stop_after_s": 60,  # key on, engine off (RPM 0, low volts): stop; start-stop cars raise it (600)
    "no_answer_s": 60,  # no new RPM in the log this long -> stop (key off, or the logger stalled)
    "wake_drop_v": 0.15,  # this far under the resting voltage ...
    "wake_polls": 2,  # ... for this many polls in a row = car waking: ask 0100
    "probe_tries": 1,  # 0100 requests per wake
    "probe_gap_s": 2,
    "probe_backoff_s": 30,  # after a wake with no answer, no new probe for this long
    "probe_cap_per_h": 4,  # most 0100 requests on voltage drops per hour; then wait for >= start_v
    "probe_every_s": 0,  # opt-in: also ask 0100 this often while parked (0 = never)
    "settle_s": 60,  # after a stop, ignore voltage drops this long (battery surface charge settling)
    "start_retry_s": 60,  # after a failed `drive start`
    "confirm_cap_per_h": 6,  # most unanswered (key-off) 0100s an hour asking the PCM whether the car is on
    "offcheck_every_s": 300,  # disarmed and the PCM still answering: ask again after this long (or a 0.5 V fall)
    "charger_check_s": 1200,  # a charger's level held: ask the PCM this often anyway (its voltage hides a key on)
    "max_restarts": 3,  # restarts in a row after the log stalled with the engine running
    "charger_clear_polls": 1,  # polls under start_v that end a charger back-off (charger unplugged)
    "drive_args": [],  # extra `drive start` arguments, e.g. ["--mic", "plughw:2,0"]
}
VOLTS = ("start_v", "stop_v")  # 9-16 V
POSITIVE = ("poll_s", "stop_after_s", "no_answer_s", "wake_drop_v")
NON_NEGATIVE = (
    "probe_gap_s",
    "probe_backoff_s",
    "probe_every_s",
    "settle_s",
    "start_retry_s",
    "offcheck_every_s",
    "charger_check_s",
)
COUNTS = {
    "wake_polls": 1,
    "probe_tries": 1,
    "probe_cap_per_h": 1,
    "max_restarts": 0,
    "charger_clear_polls": 1,
    "confirm_cap_per_h": 1,
}  # int, minimum
LEVEL_V = 0.2  # a silent PCM at >= start_v marks that level (a charger): ask again only once it rises this far over it
CRANK_V = 11.0  # a reading under this is the starter motor (or a flat battery): worth one PCM check
START_RESERVE = 2  # of confirm_cap_per_h, PCM checks a charger's rising levels or a flat battery may not use
CHARGER_STEP_V = 0.4  # a charger's next stage rises at most this much at once; an engine start jumps further
FORGET_LEVELS_S = 600  # away from a charger's level this long (from the first fall off it): unplugged, forget it
ADAPTER_MSGS = ("busy", "open", "none", "novolts", "nocar", "ok", "io")
KEY_OFF_DROP_V = 0.5  # while disarmed: a fall this far from the highest reading = worth asking the PCM (key off?)
START_STOP_ADVICE = "This car looks like start-stop: drives were split at a stop. Set stop_after_s=600."
START_STOP_STOP_S = 600  # stop_after_s at or over this: the start-stop advice is not given
LOW_ALTERNATOR_V = 13.4  # a logged drive's median running volts under this: start_v can't catch a missed key on
UNPLUG_V = 0.1  # a charger's off phase falling this far under its usual low point: unplugged (or a key on)
MISSED_EVERY_S = 300  # a held-back possible start is recorded again after this long if it's still held back
MISSED_KEEP = 20  # most recent "possible drive not logged" events kept for `auto_drive status`
SURFACE_HOLD_S = 1800  # a "surface charge after a short drive?" line is annotated if a charger shows within this
SURFACE_FALL_V = 0.3  # ... back at its level after falling this far under it (a maintainer's cycle, not ATRV jitter)
ROUTINE_KEYS = ("charger",)  # a maintainer's usual cycle: folded in `status` and evicted first (never a possible drive)
# repeating lines (dips under a charger, and any line repeating its own last one within 2 x MISSED_EVERY_S: the hour's
# checks still used, a charger's budget, a dome light's probe cap): possible drives, shown, but evicted before the
# lines tied to one event (a surface charge, and the first line of a crank, a key-on drop, a level the PCM couldn't be
# asked about, a stalled log, the car on after a stop)
NOISE_KEYS = ("chg-dip",)  # always repeating: one line per charger session anyway (a count)
TAGS = ("charger", "noise")  # an entry's third field: its eviction tier (none = tied to one event)
SESSION_KEYS = ("charger",)  # its usual cycle: once per charger session (levels known); a dip may be a key on
CHG_DIP_S = 120  # a dip under a charger's level that comes back to it within this: a key on the voltage can't show
STATE = ".auto_drive.json"  # in the data home (autodiag 0.6 and older: in the car's logs/)
LOG = "auto_drive.log"  # the same
NO_CAR_V = 5.0  # ATRV under this: the adapter has no car under it (a car's battery that low runs nothing)
GONE = (errno.ENOENT, errno.ENODEV, errno.ENXIO, errno.EIO)  # opening the port says the adapter isn't there
GONE_S = 20  # no poll has reached the adapter for this long: gone (a shorter gap is a glitch on the same car)
GONE_STEP_S = 10  # the most that the time between two such polls adds to that: nobody looked in between
SECTION = "drive.auto"  # the config.toml table the settings live in


def load_settings(over):
    """DEFAULTS with `over` applied (from config.toml [drive.auto]). Raises ValueError on a bad key/value."""
    if over is None:
        over = {}
    if not isinstance(over, dict):
        raise ValueError(f"[{SECTION}] in config.toml must be a table of settings, not {type(over).__name__}")
    s = dict(DEFAULTS)
    for k, v in over.items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown auto_drive setting {k!r} (known: {', '.join(DEFAULTS)})")
        s[k] = parse_value(k, v)
    if not s["stop_v"] < s["start_v"]:
        raise ValueError(f"stop_v ({s['stop_v']}) must be under start_v ({s['start_v']})")
    return s


def parse_value(k, v):
    """One setting from JSON or the command line, checked. Raises ValueError with the key in the message."""
    want = DEFAULTS[k]
    if isinstance(want, list):
        out = list(v) if isinstance(v, list) else shlex.split(str(v))
        if not all(isinstance(x, str) for x in out):
            raise ValueError(f"{k}: must be a list of words")
        return out
    if isinstance(v, bool):
        raise ValueError(f"{k}: {v!r} is not a number")
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{k}: {v!r} is not a number") from None
    if not math.isfinite(x):
        raise ValueError(f"{k}: {v!r} must be a finite number")
    if k in COUNTS:
        if not x.is_integer() or x < COUNTS[k]:
            raise ValueError(f"{k}: {v!r} must be a whole number of at least {COUNTS[k]}")
        return int(x)
    if k in VOLTS and not 9 <= x <= 16:
        raise ValueError(f"{k}: {v!r} V is outside 9-16 V")
    if k == "wake_drop_v" and x > 3:
        raise ValueError(f"{k}: {v!r} V is too big a drop (0-3 V)")
    if k in POSITIVE and x <= 0:
        raise ValueError(f"{k}: {v!r} must be above 0")
    if k in NON_NEGATIVE and x < 0:
        raise ValueError(f"{k}: {v!r} can't be negative")
    return int(x) if isinstance(want, int) and x.is_integer() else x


# ---------------------------------------------------------------------------------------- adapter guard
class Refused(Exception):
    """A command the watcher may not send."""


CAN_PROTOCOL = re.compile(r"A?[6-9A-C]")  # an ATDPN reply that names a CAN protocol
ADAPTER_ONLY = {"ATI", "STI", "ATRV"}  # answered by the adapter itself; nothing goes on the car's bus


class Guarded:
    """The only way the watcher talks to the adapter. Allow-list: ATI/STI/ATRV, and 0100 only via key_on()
    (called after the voltage says the car woke or the engine runs). Everything else raises Refused."""

    def __init__(self, e):
        self.e = e
        self.asked = 0  # 0100s sent by the last key_on()

    def cmd(self, c, wait=5.0):
        n = "".join(str(c).split()).upper()  # as sent: no embedded CR can smuggle a second command
        if n not in ADAPTER_ONLY:
            raise Refused(f"{c!r} is not on the watcher's allow-list")
        return self.e.cmd(n, wait=wait)

    def volts(self):
        for line in self.cmd("ATRV", wait=2):
            try:
                return float(line.upper().rstrip("V"))
            except ValueError:
                continue
        return None

    def key_on(self, tries=2, class2_first=None):
        """Ask the PCM 0100: once, or twice when the adapter's search finds nothing and protocol 2 is tried too
        (session.connect; tries=1: once at most; class2_first: on which one).
        True if it answers (key on). `asked`: how many were sent."""
        self.asked = 0

        def send(request, wait):
            self.asked += 1
            return self.e.cmd(request, wait=wait)

        r = session.connect(self.e, wait=10, send=send, tries=tries, class2_first=class2_first)
        return bool(ECU_OK.search(" ".join(r)))


# ---------------------------------------------------------------------------------------- watcher
NEVER = float("-inf")


class Watcher:
    """State machine: parked (polls volts) -> driving (reads the drive CSV, never the port) -> parked.
    "manual" = a drive someone else started: hands off until it's stopped.
    Dependencies are injected so tests drive it with a fake adapter, drive and clock.
    saved: status() from an earlier watcher in this same boot (a service restart), to carry on from.
    home: the data home, for the protocol the adapter last found a car on."""

    def __init__(
        self,
        s,
        open_adapter,
        drive,
        now=time.monotonic,
        wall=datetime.now,
        sleep=time.sleep,
        log=print,
        port_busy=lambda: False,
        saved=None,
        home=None,
    ):
        self.home = home
        self.lost_at = None  # when a poll last missed the adapter, if none has reached it since
        self.gone_s = 0  # how long polls have been missing it
        self.old_files = {}  # the 0.6 watchers' files as this watcher found them at its start (control.old_files)
        self.can = False  # this car answers on CAN, so protocol 2 is never worth a second 0100 with the key off
        self.skip_class2 = False  # the next single try goes to the search, not the remembered protocol 2
        self.unsure = False  # since a drive ended, no check has shown `can` still holds: nobody saw the adapter then
        self.heard = False  # the car answered since the last poll: this poll's ATDPN names its protocol
        self.s, self.open_adapter, self.drive = s, open_adapter, drive
        self.now, self.wall, self.sleep, self.log, self.port_busy = now, wall, sleep, log, port_busy
        self.state = "parked"
        self.last_volts = self.prev_volts = None
        self.said = {}  # message group -> last one-off message key (see _once)
        self.problem = None  # (since when, why) the last poll couldn't reach the adapter; `status` shows it
        self.missed = []  # [time, why]: possible starts held back (caps, charger, disarmed); status shows
        self.missed_at = {}  # reason key -> when it was last recorded (MISSED_EVERY_S)
        self.missed_v = {}  # reason key -> the voltage its hold-back's last event line was about
        self.moved_at = {}  # reason key -> when a voltage move last wrote its line again as an event
        self.event_v = (NEVER, None)  # (when, volts) of the last event line about a voltage, any key
        self.last_answer = self.off_since = self.row_id = self.last_row = None
        self.rebooted = False  # restored from a watcher of an earlier boot (see saved_state)
        self._fresh()
        if saved:
            self._restore(saved)
        if drive.is_running():
            self._adopt()
        elif self.was_driving:
            self.log("The drive ended while no watcher was running (stopped by hand, or the logger exited).")
            self._after_stop(engine_off=True)

    def _fresh(self):
        self.first = True  # no reading yet since the Pi booted
        self.was_driving = False  # a drive ran when the last watcher in this boot stopped
        self.new_car = False  # ask once whether the car is already on (the adapter was gone, or a start failed)
        self.rpm0_stop = False  # stopped by the RPM-0 backstop; the next PCM check tells start-stop from key on
        self.armed = True  # False after an engine-off / hand stop until the PCM is silent (key off)
        self.peak = None  # highest reading while disarmed since the last check (a fall from it = ask)
        self.recent = deque(maxlen=3)  # resting voltages (the baseline a key-on drop is measured from)
        self.dips = 0  # polls in a row under the baseline by wake_drop_v
        self.below = 0  # polls in a row under start_v (clears a charger back-off)
        self.quiet_until = self.next_probe = self.retry_at = self.next_offcheck = self.next_charger_check = NEVER
        self.chg_dip = None  # (since, level) a dip under a charger's level (recorded if it comes back)
        self.surface = None  # (since, volts, entry) a "surface charge after a short drive?" line to check
        self.session = set()  # routine charger lines already recorded while its levels are known
        self.dip_entry = None  # (entry, count, first HH:MM) the charger session's one chg-dip line
        self.stale = False  # last_volts is from before a drive: not a "previous poll"
        self.back = False  # this poll: back at a charger's level after a real fall
        self.asked_silent = False  # this poll: a PCM check was made and came back silent
        self.top_at = None  # last poll at (or over) the highest known charger level
        self.blocked_v = None  # >= start_v but silent at this level: no voltage start until under start_v
        self.silent = []  # (time, volts) of silent PCM checks at >= start_v in the last hour
        self.offs = []  # seconds away from a charger's level before it came back (its cycle)
        self.low_point = None  # lowest reading in a charger's usual off phases
        self.away = None  # [since, lowest reading] while away from a known charger level
        self.confirms = []  # times of 0100s confirming >= start_v (hourly cap)
        self.paced = []  # the entries of confirms that came from paced checks under a charger (the same values)
        self.saved_answer = self.saved_off = None  # a running drive's timers, from before a service restart
        self.last_probe = NEVER
        self.probes = []  # times of 0100 requests made on voltage drops (for the hourly cap)
        self.capped = False
        self.restarts = 0  # restarts in a row after a stalled log (engine confirmed still running)
        self.stalled = False
        self.check_stall = False  # after a no-data stop: is it key off, or a stalled log with the engine on?

    # ------------------------------------------------------------------ memory across a service restart
    DEADLINES = {
        "retry_at": "start_retry_s",
        "next_probe": "probe_backoff_s",
        "quiet_until": "settle_s",
        "next_offcheck": "offcheck_every_s",
        "next_charger_check": "charger_check_s",
    }

    def status(self):
        now, wall = self.now(), self.wall().timestamp()
        w = lambda t: None if t == NEVER else round(wall + (t - now), 1)  # noqa: E731
        return {
            "state": self.state,
            "armed": self.armed,
            "last_volts": self.last_volts,
            "adapter_problem": self._problem_now(),
            "updated": self.wall().strftime("%Y-%m-%d %H:%M:%S"),
            "capped": self.capped,
            "restarts": self.restarts,
            "stalled": self.stalled,
            "can": self.can,
            "unsure": self.unsure,
            "new_car": self.new_car,
            "gone_s": self.gone_s,
            "old_files": self.old_files,
            "clock": [wall, now],
            "check_stall": self.check_stall,
            "below": self.below,
            "probes": [w(t) for t in self.probes],
            "confirms": [w(t) for t in self.confirms],
            "paced": [w(t) for t in self.paced],
            "blocked_v": self.blocked_v,
            "peak": self.peak,
            "silent": [[w(t), v] for t, v in self.silent],
            "missed": self.missed,
            "offs": self.offs,
            "low_point": self.low_point,
            "last_probe": w(self.last_probe),
            "ages": self._ages(),
            "stale": self.stale,
            "top_at": None if self.top_at is None else w(self.top_at),
            "away": [w(self.away[0]), self.away[1]] if self.away else None,
            "last_answer": w(self.last_answer) if self.state == "driving" and self.last_answer is not None else None,
            "off_since": w(self.off_since) if self.state == "driving" and self.off_since is not None else None,
            **{k: w(getattr(self, k)) for k in self.DEADLINES},
        }

    def _problem_now(self):
        """`problem` for the state file. The start is placed by the steady clock: a Pi's time of day can jump days."""
        if self.problem is None:
            return None
        since = self.wall() - timedelta(seconds=self.now() - self.problem[0])
        return {"since": since.strftime("%Y-%m-%d %H:%M:%S"), "why": self.problem[1]}

    def _ages(self):
        """Seconds since each of this hour's 0100s (and the last probe, each missed-line key) on
        the watcher's own monotonic clock: after a reboot (no RTC: the wall clock can jump) they are placed that
        long before now, so the hourly caps keep counting them (downtime counts as zero: conservative). Not the
        charger levels: a reboot is often the crank browning the Pi out, after the charger was unplugged. Nor
        whether the car is on CAN: the Pi and its adapter may have moved to another car while they were off."""
        now = self.now()
        age = lambda t: round(now - t, 1)  # noqa: E731
        return {
            "probes": [age(t) for t in self.probes],
            "confirms": [age(t) for t in self.confirms],
            "paced": [age(t) for t in self.paced],
            "last_probe": None if self.last_probe == NEVER else age(self.last_probe),
            "missed_at": {k: age(t) for k, t in self.missed_at.items() if now - t < 3600},
        }

    def _restore_ages(self, ages):
        """After a reboot: this hour's checks from their ages (see _ages). Anything unreadable is skipped."""
        if not isinstance(ages, dict):
            return
        now = self.now()

        def ok(a):
            return isinstance(a, (int, float)) and not isinstance(a, bool) and math.isfinite(a) and 0 <= a < 3600

        def times(k):
            xs = ages.get(k) if isinstance(ages.get(k), list) else []
            return [now - a for a in xs if ok(a)]

        self.probes, self.confirms, self.paced = times("probes"), times("confirms"), times("paced")
        if ok(ages.get("last_probe")):
            self.last_probe = now - ages["last_probe"]
        m = ages.get("missed_at") if isinstance(ages.get("missed_at"), dict) else {}
        self.missed_at = {str(k): now - a for k, a in m.items() if ok(a)}

    def _restore(self, st):
        """Carry on from status() saved by the last watcher in this boot. Every field is type-checked (a
        wrong type keeps the fresh default) and deadlines are clamped to now + their setting; anything
        unreadable means a fresh start, with one log line, never a crash."""
        if isinstance(st, dict) and st.get("reboot") is True:  # a new boot: the record of missed drives, and
            self.missed = self._read_missed(st)  # this hour's 0100s (a reboot loop mustn't reset the battery caps)
            self.first = self.rebooted = st.get("same_boot") is not True  # same boot: a 0.6 watcher's (saved_state)
            self._restore_ages(st.get("ages"))
            if "same_boot" in st:
                self.log(f"Carried over from autodiag 0.6: {len(self.missed)} missed drives and the hour's requests.")
            return
        try:
            if not isinstance(st, dict):
                raise ValueError(f"not an object ({type(st).__name__})")
            now, wall = self.now(), self.wall().timestamp()

            def finite(x):
                return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)

            def flag(k, default):
                return st[k] if isinstance(st.get(k), bool) else default

            def count(k):
                x = st.get(k)
                return x if isinstance(x, int) and not isinstance(x, bool) and x >= 0 else 0

            self.armed = st["armed"] if isinstance(st.get("armed"), bool) else "armed" not in st  # junk = disarmed
            self.capped = flag("capped", False)
            self.stalled = flag("stalled", False)
            self.can = flag("can", False)
            self.unsure = flag("unsure", False)
            self.new_car = flag("new_car", False)
            self.was_driving = st.get("state") in ("driving", "manual")
            if finite(st.get("gone_s")):  # a restart during a move doesn't start its count over
                self.gone_s = max(0, min(GONE_S, st["gone_s"]))
            clock = st.get("clock")  # the times below were saved on the time of day, which may have been set since; the
            if isinstance(clock, list) and len(clock) == 2 and all(map(finite, clock)):  # steady clock runs on all boot
                wall = clock[0] + max(0, now - clock[1])
            self.check_stall = flag("check_stall", False)
            self.restarts = min(count("restarts"), self.s["max_restarts"])
            self.below = count("below")
            for k, setting in self.DEADLINES.items():
                x = st.get(k)
                if finite(x):
                    setattr(self, k, min(now + (x - wall), now + self.s[setting]))

            def times(k):
                xs = st.get(k) if isinstance(st.get(k), list) else []
                return [now + (x - wall) for x in xs if finite(x) and now - 3600 < now + (x - wall) <= now]

            self.probes, self.confirms, self.paced = times("probes"), times("confirms"), times("paced")
            b = st.get("blocked_v")
            self.blocked_v = float(b) if finite(b) and 9 <= b <= 16 else None
            xs = st.get("silent") if isinstance(st.get("silent"), list) else []
            self.silent = [
                (now + (x[0] - wall), float(x[1]))
                for x in xs
                if isinstance(x, list)
                and len(x) == 2
                and finite(x[0])
                and finite(x[1])
                and 9 <= x[1] <= 16
                and now - 3600 < now + (x[0] - wall) <= now
            ]
            xs = st.get("offs") if isinstance(st.get("offs"), list) else []
            self.offs = [float(x) for x in xs if finite(x) and 0 < x <= 3600][-6:]
            lp = st.get("low_point")
            self.low_point = float(lp) if finite(lp) and 9 <= lp <= 16 else None
            a = st.get("away")
            self.away = (
                [now + (a[0] - wall), float(a[1])]
                if isinstance(a, list)
                and len(a) == 2
                and finite(a[0])
                and finite(a[1])
                and 9 <= a[1] <= 16
                and now - 3600 < now + (a[0] - wall) <= now
                else None
            )
            self.missed = self._read_missed(st)
            lv = st.get("last_volts")  # the previous poll across a restart: a short drive while the service was
            self.last_volts = float(lv) if finite(lv) and 0 < lv < 20 else None  # down still shows as a rise
            self.stale = flag("stale", False)
            ta = st.get("top_at")
            self.top_at = max(now - 3600, min(now, now + (ta - wall))) if finite(ta) else None
            lp = st.get("last_probe")  # periodic probe pacing: a restart loop must not probe on every start
            if finite(lp):
                self.last_probe = max(now - 3600, min(now, now + (lp - wall)))
            p = st.get("peak")
            self.peak = float(p) if finite(p) and 9 <= p <= 16 and not self.armed else None
            for k, attr in (("last_answer", "saved_answer"), ("off_since", "saved_off")):
                x = st.get(k)
                if finite(x):
                    setattr(self, attr, max(now - 3600, min(now, now + (x - wall))))
        except Exception as ex:  # noqa: BLE001  (a corrupt file must never stop the watcher)
            self._fresh()
            self.log(f"Couldn't read the saved watcher state ({ex}); starting fresh.")
        self.first = False  # same boot: a running engine now is not "Pi booted after engine start"
        self.log(f"Carrying on from the last watcher in this boot (armed: {self.armed}).")

    @staticmethod
    def _read_missed(st):
        xs = st.get("missed") if isinstance(st.get("missed"), list) else []
        return Watcher._trim(
            [
                [str(x[0]), str(x[1])] + ([x[2]] if len(x) == 3 and x[2] in TAGS else [])
                for x in xs
                if isinstance(x, list) and len(x) in (2, 3)
            ]
        )

    # ------------------------------------------------------------------ helpers
    def _once(self, key, msg):
        """Log a repeating condition once until another message of its group (adapter / decision) is logged.
        An adapter message other than "ok" is also this poll's `problem`."""
        group = "adapter" if key in ADAPTER_MSGS else "why"
        if group == "adapter" and key != "ok":
            self.problem = (self.now(), msg)
        if self.said.get(group) != key:
            self.log(msg)
            self.said[group] = key

    def _adopt(self):
        if self.drive.started_by_watcher():
            self.log("A drive this watcher started is still running: watching its log.")
            self._driving_from(self.now())
            if self.saved_answer is not None:  # a service restart mid-drive doesn't restart the stop timers
                self.last_answer, self.off_since = self.saved_answer, self.saved_off
            self.saved_answer = self.saved_off = None
        else:
            if not getattr(self.drive, "said_unreadable", False):  # an unreadable .drive.json logs its own line
                self.log("A drive started by hand is running: leaving it alone until it's stopped.")
            self._driving_from(self.now())
            self.state = "manual"

    def _driving_from(self, t):
        self.stale = True  # the next parked poll has no previous reading (nothing polls ATRV during a drive)
        self.surface = None  # a drive's own voltages say nothing about an earlier surface-charge line
        self.state, self.last_answer, self.off_since, self.row_id, self.last_row = "driving", t, None, None, None
        self.mute_at = None  # a drive started by hand: its first new row with no answer, since the last answer

    def _lost(self, why):
        """A poll found no adapter. A move to another car takes longer than GONE_S; a USB glitch doesn't, and forgetting
        on one would start a drive again that the owner just stopped by hand. So at least three polls in a row must miss
        it, however slow they are. A move they can't tell from a glitch leaves a stopped drive stopped."""
        now = self.now()
        if self.lost_at is not None:
            self.gone_s += min(now - self.lost_at, GONE_STEP_S)
        self.lost_at = now
        if self.gone_s >= GONE_S:
            self._forget_car(why)

    def _found(self):
        self.lost_at, self.gone_s = None, 0

    def _forget_car(self, why):
        """The adapter stopped answering or lost the car's power, so the next car may be another one: drop everything
        learned about the last one, and ask once whether the next one is on (its voltage alone can't say so on a smart
        alternator). Kept, since they are the adapter's: this hour's requests with their caps and pacing, and the
        record of missed drives."""
        known = (self.last_volts, self.can, self.heard, self.recent, self.silent, self.blocked_v, not self.armed)
        self.can = self.unsure = self.skip_class2 = self.heard = False
        self.last_volts = self.prev_volts = self.peak = None
        self.armed, self.rpm0_stop = True, False
        self.recent.clear()
        self.dips = self.below = 0
        self.quiet_until = self.next_offcheck = self.next_charger_check = NEVER
        self.silent, self.offs, self.session = [], [], set()
        self.blocked_v = self.low_point = self.away = self.top_at = None
        self.chg_dip = self.surface = self.dip_entry = None
        self.missed_v, self.moved_at, self.event_v = {}, {}, (NEVER, None)
        self.restarts, self.stalled, self.check_stall = 0, False, False  # a stalled log was the last car's
        self.new_car = True
        if any(known):
            self.log(f"{why}: forgetting the car it was on (its voltages, its protocol, waiting for engine off).")

    # ------------------------------------------------------------------ one poll
    def tick(self):
        """One step. Returns the seconds to wait before the next."""
        before, self.problem = self.problem, None
        {"parked": self._parked, "driving": self._driving, "manual": self._manual}[self.state]()
        if before and self.problem:  # still can't reach it: since the first poll that couldn't
            self.problem = (before[0], self.problem[1])
        return self.s["poll_s"]

    def _moved_on(self):
        """The running drive's log ended because the adapter is in another car now: finish that drive, and look at the
        new car afresh. It wasn't stopped by hand, so there is no waiting for engine off."""
        if not getattr(self.drive, "other_car", lambda: False)():
            return False
        why = "the adapter is in another car now"
        self.log(f"Stopping the drive log: {why}.")
        self.drive.stop(why)
        self._after_stop(engine_off=False)
        self._forget_car("The adapter was moved")
        return True

    def _manual(self):
        if self._moved_on():
            return
        if self.drive.is_running():
            before = self.row_id
            now = self._read_row()
            if self.last_answer == now:
                self.mute_at = None
            elif self.mute_at is None and self.row_id != before:
                self.mute_at = now
            return
        if self.mute_at is None or self.last_row - self.mute_at < self.s["no_answer_s"]:
            self.log("The hand-started drive has stopped: watching again (after the engine has been off).")
            return self._after_stop(engine_off=True)
        self.log("The hand-started drive has stopped: watching again.")
        self._after_stop(engine_off=False, key_off=True)
        self._forget_car("The car had stopped answering before that drive ended")

    def _parked(self):
        if self.drive.is_running():
            return self._adopt()
        if self.port_busy():
            self._found()
            return self._once("busy", "The adapter port is in use by another program: not touching it.")
        try:
            e = self.open_adapter()
        except OSError as ex:  # busy (exclusive lock), unplugged mid-open, permission; SerialException is an OSError
            self._once("open", f"Can't open the adapter ({ex}); retrying.")
            if ex.errno in GONE:
                self._lost("The adapter is gone")
            else:  # there, but held or not ours to open
                self._found()
            return
        if e is None:
            self._lost("The adapter stopped answering")
            return self._once("none", "No answering adapter (unplugged, or its OBD plug isn't in the car).")
        trigger, first = None, self.first
        try:
            g = Guarded(e)
            if self.heard:
                found = getattr(e, "found", "")
                if found.lstrip("A") not in ("", "0"):  # an adapter that lost power since names none: keep what we knew
                    self.can = bool(CAN_PROTOCOL.fullmatch(found))
                self.heard = False
            v = g.volts()
            if v is None:
                self._lost("The adapter stopped answering")
                return self._once("novolts", "The adapter didn't answer ATRV; retrying.")
            if v < NO_CAR_V:
                self._lost(f"The adapter reads {v:.1f} V")
                return self._once("nocar", f"The adapter reads {v:.1f} V: its OBD plug isn't in a car.")
            self._found()
            self._once("ok", f"Adapter answering: {v:.1f} V. Watching for key on.")
            self.prev_volts, self.last_volts = (None if self.stale else self.last_volts), v
            self.stale = False
            self.back, self.asked_silent, cand = False, False, self.surface  # (judged on this poll even if it
            # records a new one)
            trigger = self._decide(g, v)
            if trigger is None and self.state == "parked" and cand is not None:  # (a start isn't a charger)
                if self._check_surface(cand, v, self.back) and self.surface is cand:
                    self.surface = None
        except OSError as ex:  # unplugged / I/O error mid-poll: drop this poll, keep watching
            self._once("io", f"The adapter stopped answering mid-poll ({ex}); retrying.")
            self._lost("The adapter stopped answering")
            trigger, self.first = None, first  # a first reading whose question failed is asked again
        finally:
            try:
                e.close()  # always release the port before anything else can want it
            except Exception:  # noqa: BLE001
                pass
        if trigger:
            self._start(*trigger)

    def _key_on(self, g, room):
        """Ask the PCM whether the car is on, with at most `room` 0100s left to spend: one on a car known to be CAN,
        else a second one when the search finds nothing (protocol 2). With room for one, a remembered protocol 2 and the
        search take turns, so a remembered value that is wrong can't keep hiding a key on."""
        remembered = session.remembered_protocol(self.home) is not None
        if room >= 2 and (remembered or self.unsure or not self.can):
            on = g.key_on()
            self.unsure = False
        else:
            on = g.key_on(tries=1, class2_first=remembered and not self.skip_class2)
            self.skip_class2 = remembered and not on and not self.skip_class2
        self.heard = self.heard or on
        return on

    def _confirm(self, g, v, paced=False, room=None):
        """Ask the PCM whether the car is on. A silent answer (key off) counts toward confirm_cap_per_h, once per 0100
        sent (`room`: fewer may be spent than the hour has left);
        silent at or above start_v also marks that level as a charger / surface charge (unless `paced`: the
        paced check under a known charger, which must not keep an unplugged charger's levels alive, and whose
        silent 0100s are recorded in self.paced too)."""
        left = self.s["confirm_cap_per_h"] - len(self.confirms)
        try:
            on = self._key_on(g, left if room is None else min(left, room))
        except OSError:  # each one sent may have reached the car, whether or not its answer could be read
            self._count_silent(self.now(), g.asked, paced)
            raise
        if on:  # an awake PCM: no key-off exposure, so not counted (answered checks are paced elsewhere)
            self.blocked_v, self.new_car = None, False
            return True
        now = self.now()
        self.new_car = False
        self.asked_silent = True
        self._count_silent(now, g.asked, paced)
        if v >= self.s["start_v"] and not paced:
            self.blocked_v = v if self.blocked_v is None else max(self.blocked_v, v)
            self.silent.append((now, v))
        return False

    def _count_silent(self, now, n, paced):
        """`n` silent 0100s sent now go toward the hourly cap; the paced ones are recorded as such."""
        self.confirms = [t for t in self.confirms if now - t < 3600] + [now] * n
        self.paced = [t for t in self.paced if now - t < 3600] + [now] * (n if paced else 0)

    def _missed(self, key, why, v=None):
        """A possible start held back (a cap, a charger's level, disarmed with the PCM answering): never silent.
        Recorded with its time for `auto_drive status`, again every MISSED_EVERY_S while it's still held back."""
        now = self.now()
        self.last_entry = None
        held = now - self.missed_at.get(key, NEVER) <= 2 * MISSED_EVERY_S + 60  # the same hold-back goes on
        # a held-back line about a voltage is written again at once, as a new event, only when the voltage crosses
        # start_v upward, or jumps more than a charger's stage (CHARGER_STEP_V) over the last event line about a
        # voltage while that was a parked level (under start_v + CHARGER_STEP_V: surface charge, a charger's float):
        # an engine started under a cap. At most once per MISSED_EVERY_S, so a regulating alternator or a hunting
        # or stepping charger can't flood the list
        lv = self.missed_v.get(key)
        ev = self.event_v[1] if now - self.event_v[0] <= 2 * MISSED_EVERY_S + 60 else None  # any key's, lately
        ref = None if lv is None else max(lv, ev or lv)
        moved = (
            held
            and v is not None
            and lv is not None
            and (
                lv < self.s["start_v"] <= v
                or ref < self.s["start_v"] + CHARGER_STEP_V - 1e-9
                and v > ref + CHARGER_STEP_V + 1e-9
            )
            and now - self.moved_at.get(key, NEVER) >= MISSED_EVERY_S
        )
        if now - self.missed_at.get(key, NEVER) < MISSED_EVERY_S and not moved:
            return None
        if key in SESSION_KEYS:  # a maintainer's cycle repeats all day: once while its levels are known
            if key in self.session:
                return None
            self.session.add(key)
        # a repeat of the same hold-back (a dome light's probe cap, a flat battery's crank cap, every
        # MISSED_EVERY_S) is noise; its first line, and every surface-charge line, is tied to one event
        repeat = key != "surface" and not moved and held
        self.missed_at[key] = now
        if moved:
            self.moved_at[key] = now
        if v is not None and not repeat:  # the voltage of the hold-back's last event line
            self.missed_v[key] = v
            self.event_v = (now, v)
        t = self.wall()
        entry = [t.strftime("%Y-%m-%d %H:%M:%S"), why] + (
            ["charger"] if key in ROUTINE_KEYS else ["noise"] if key.startswith(NOISE_KEYS) or repeat else []
        )
        if key == "chg-dip":  # one line per charger session: the count, first and last
            if self.dip_entry is not None and self.dip_entry[0] in self.missed:
                old, n, first = self.dip_entry
                self.missed.remove(old)
                n += 1
                entry[1] = f"{n} dips under a charger's level since {first}, the last {why}"
            else:
                n, first = 1, t.strftime("%H:%M")
            self.dip_entry = (entry, n, first)
        self.missed = self._trim(self.missed + [entry])
        self.log(f"Possible drive at {t.strftime('%H:%M')} not logged: {why}")
        self.last_entry = entry
        return None  # (callers return it: no start)

    @staticmethod
    def _trim(missed):
        """Keep MISSED_KEEP, dropping the oldest of the lowest tier first: a maintainer's routine cycle, then the
        repeating lines, then those tied to one event (so noise never pushes out a surface or crank line)."""
        missed = list(missed)
        while len(missed) > MISSED_KEEP:
            for tag in TAGS + (None,):
                i = next((i for i, m in enumerate(missed) if (m[2] if len(m) > 2 else None) == tag), None)
                if i is not None:
                    del missed[i]
                    break
        return missed

    def _charger_checks(self):
        """Silent checks this hour that count against the charger budget: the paced ones come first (their own
        3 an hour), so they don't use up what a charger's new levels may spend."""
        return (Counter(self.confirms) - Counter(self.paced)).total()

    def _checks_left(self):
        return max(0, self.s["confirm_cap_per_h"] - len(self.confirms))

    def _wall_at(self, t):
        return (self.wall() + timedelta(seconds=t - self.now())).strftime("%H:%M") if t != NEVER else "?"

    def _check_surface(self, cand, v, back):
        """A surface-charge line that turns out to look like a charger (the voltage back at its level after a real
        fall, a maintainer's cycle; or rising over it with the PCM asked on this poll and silent) gets "(probably a
        battery charger: ...)" added. A rise the PCM wasn't asked about (hourly checks used) says nothing either
        way: no note. The line stays in `missed` either way: a charger plugged in after a short drive mustn't hide
        that drive. Returns True when the line is settled (annotated, or SURFACE_HOLD_S passed)."""
        since, lv, entry = cand
        rose = v >= lv + LEVEL_V - 1e-9 and self.asked_silent
        why = (
            "back at that level after falling under it"
            if back
            else f"it rose to {v:.1f} V with the PCM silent"
            if rose
            else None
        )
        if why and entry in self.missed:
            entry[1] += f" (probably a battery charger: {why})"
            self.log(
                f"The possible drive at {entry[0][11:16]}: probably a battery charger ({why}); kept in the missed list."
            )
        return bool(why) or self.now() - since >= SURFACE_HOLD_S

    def _levels(self):
        return ([self.blocked_v] if self.blocked_v is not None else []) + [lv for _t, lv in self.silent]

    def _at_level(self, v):
        """At a known charger level (within LEVEL_V either way), not just under it."""
        return any(abs(v - lv) < LEVEL_V - 1e-9 for lv in self._levels())

    def _known_level(self, v):
        """A level where the PCM was silent (this episode, or within the hour): a charger, not the engine."""
        levels = ([self.blocked_v] if self.blocked_v is not None else []) + [lv for _t, lv in self.silent]
        # only a rise of LEVEL_V over the charger's level is new (the alternator); anything under it is the charger
        # (or a maintainer's off phase) with some load on. A key on under a charger is caught by the crank poll.
        return any(v < lv + LEVEL_V - 1e-9 for lv in levels)

    def _key_off(self):
        """The PCM is silent: the key is off. Restart counts and the probe cap start over."""
        self.restarts, self.stalled = 0, False
        if self.capped:
            self.capped = False
            self.log("Key off confirmed (PCM silent): voltage-drop probes allowed again.")

    def _ask(self, g, count):
        """One probe. count: it's on a voltage drop (each 0100 sent goes toward the hourly cap). A timed one
        (probe_every_s) is under no cap, so it never sends a second 0100. One cut off by an adapter error does count,
        and the next poll tries again while the cap has room."""
        room, now = self.s["probe_cap_per_h"] - len(self.probes), self.now()
        try:
            on = self._key_on(g, room if count else 1)
        except OSError:
            self.probes += [now] * g.asked
            if len(self.probes) >= self.s["probe_cap_per_h"]:
                self.last_probe = now
            raise
        if count:
            self.probes += [now] * g.asked
        self.last_probe = now
        return on

    def _decide(self, g, v):
        s, now = self.s, self.now()
        first, self.first = self.first, False
        dipped = self.dips > 0  # the last poll was under the resting / charger level (a key on?)
        self.probes = [t for t in self.probes if now - t < 3600]
        self.confirms = [t for t in self.confirms if now - t < 3600]
        self.silent = [(t, lv) for t, lv in self.silent if now - t < 3600]
        high = v >= s["start_v"]
        charger = high and self._known_level(v)  # >= start_v at a level where the PCM was silent: a charger
        # back at a charger's level after time away from it: its usual cycle (same length, no deeper fall), or
        # unplugged and now a key on with the engine at that level? The unknown case asks the PCM once.
        reentry = off = low = None
        at = high and self._at_level(v)
        # a dip under a charger's level that comes back to it: maybe a key on, too short or small to ask about
        p = self.prev_volts
        if (
            self.chg_dip is None
            and p is not None
            and p >= s["start_v"]
            and self._at_level(p)
            and p - v >= s["wake_drop_v"] - 1e-9
        ):
            self.chg_dip = (now, p)
        elif self.chg_dip is not None and (at or now - self.chg_dip[0] > CHG_DIP_S):
            since, lv = self.chg_dip
            self.chg_dip = None
            if at and now - since <= CHG_DIP_S:
                self._missed(
                    "chg-dip",
                    f"a {now - since:.0f} s dip under a charger's {lv:.1f} V (key on?), not "
                    "asked: the next paced PCM check is due by "
                    f"{self._wall_at(self.next_charger_check)}",
                )
        # (a dip that stayed >= start_v is a load on the charger, a dome light: the same level, not a re-entry)
        if at and self.away is not None and self.away[1] < s["start_v"]:
            off, low = now - self.away[0], self.away[1]
            usual = statistics.median(self.offs) if self.offs else None  # a maintainer's cycle is regular
            if (
                usual is not None
                and 0.6 * usual - s["poll_s"] <= off <= 1.5 * usual + 2 * s["poll_s"]
                and (self.low_point is None or low >= self.low_point - UNPLUG_V)
            ):
                self.offs = (self.offs + [off])[-6:]
                # still cycling: keep its level known past the hour (else its next climb costs a check, and a key
                # on during that climb would look like a running engine)
                self.silent = [(now if v < lv + LEVEL_V else t, lv) for t, lv in self.silent]
                self._missed(
                    "charger",
                    f"{v:.1f} V, back at the charger's level after {off:.0f} s: taken as its "
                    "usual cycle, the PCM not asked",
                )
            elif self._charger_checks() >= max(1, s["confirm_cap_per_h"] - START_RESERVE):
                self._missed(
                    f"chg-back{v:.1f}",
                    f"{v:.1f} V, back at a charger's level after {off:.0f} s away, "
                    f"and {len(self.confirms)} PCM checks this hour are used: taken as "
                    f"the charger, leaving {self._checks_left()} for the next start",
                )
            else:
                charger, reentry = False, off
        self.back = at and off is not None and low is not None and low <= v - SURFACE_FALL_V
        if at:
            self.away = None
        elif self._levels():
            if self.away is None:
                self.away = [now, v]  # the forget timer starts at the fall from the charger's level (unplug)
            self.away[1] = min(self.away[1], v)
            if now - self.away[0] >= FORGET_LEVELS_S:  # away this long: unplugged; forget its levels and cycle
                self.silent, self.blocked_v, self.offs, self.low_point, self.away = [], None, [], None, None
                charger = high and self._known_level(v)
        levels = self._levels()
        if not levels:
            self.top_at = None
        elif self.top_at is None or v >= max(levels) - LEVEL_V + 1e-9:
            self.top_at = now  # at the charger's top level (a steady charger, a maintainer's climb, a ramp's stage)
        elif now - self.top_at >= FORGET_LEVELS_S:
            # no rise back to its top level this long: unplugged, with surface charge (or a load) sitting at one of
            # its lower stages, so the fall-off-a-level timer never starts. Keep only the level it sits at (silent
            # there before); the higher ones (where the engine may run) are asked about again.
            keep = [lv for lv in levels if abs(v - lv) < LEVEL_V - 1e-9][:1] if high else []
            self.silent, self.blocked_v = [(now, lv) for lv in keep], (keep[0] if keep else None)
            self.offs, self.low_point, self.away, self.top_at = [], None, None, (now if keep else None)
            self.log(
                f"{v:.1f} V, not back at the charger's top level for {FORGET_LEVELS_S // 60} min: taken as "
                "unplugged; its higher levels are asked about again."
            )
            charger = high and self._known_level(v)
        if not self._levels():
            self.session.clear()
            self.dip_entry = None  # a new charger session (or none): its routine lines may be recorded again
        if self.capped and len(self.probes) < s["probe_cap_per_h"]:
            self.capped = False
            self.log("An hour since the probe cap was reached: voltage-drop probes allowed again.")
        if high:
            self.below = 0
            if not charger:  # a fall from the alternator's level isn't key on; a fall under a charger can be
                self.quiet_until = max(self.quiet_until, now + s["settle_s"])
            if self.capped and self.armed and not charger:
                self.capped = False
                self.log(f"{v:.1f} V: voltage-drop probes allowed again.")
        else:
            self.below += 1
            if self.blocked_v is not None and self.below >= s["charger_clear_polls"]:
                self.blocked_v = None
                self.log(f"{v:.1f} V, under {s['start_v']:.1f} V again: voltage starts allowed again.")
        if self.check_stall:  # the poll after a no-data stop: key off, or a stalled log with the engine on?
            # voltage can't tell (smart alternators, start-stop): the PCM decides
            if len(self.confirms) >= s["confirm_cap_per_h"]:
                return self._missed(
                    "stall-cap",
                    f"the drive log stopped and {len(self.confirms)} PCM checks "
                    "this hour are used: asking whether the engine still runs when one "
                    "frees up",
                )
            on = self._confirm(g, v)  # an adapter error here keeps check_stall: asked again on the next poll
            self.check_stall = False
            if on:
                if self.restarts >= s["max_restarts"]:
                    self._disarm()
                    return self._missed(
                        "restart-cap",
                        f"the drive log stopped {self.restarts + 1} times in a row "
                        "with the engine running: no more restarts until the key is off",
                    )
                self.restarts += 1
                self.stalled = True
                return "engine_running", "restarted: the drive log stopped updating while the engine ran"
            self._key_off()
            if high:
                self.log(
                    f"{v:.1f} V after key off but the PCM is silent (surface charge or a charger): "
                    f"no voltage start at that level until it's under {s['start_v']:.1f} V or rises "
                    f"{LEVEL_V} V."
                )
                return None
        # resting baseline (the poll that re-arms after a hand stop resets it to that reading)
        base = max(self.recent) if self.recent else None
        if not high and base is not None and base >= s["start_v"]:
            base = None  # from a charger's level to under start_v: unplugged (or its off phase), a new resting level
            self.recent.clear()
        if high and not charger:
            self.recent.clear()
            self.dips = 0
        elif base is not None and base - v >= s["wake_drop_v"] - 1e-9:
            self.dips += 1
        else:
            self.dips = 0
            self.recent.append(v)
        if not self.armed:  # after a hand stop / engine-off stop: wait for the PCM to go silent (key off)
            if self.peak is None or v > self.peak:
                self.peak = v
            fell = self.peak - v >= KEY_OFF_DROP_V - 1e-9
            # first check: under start_v or a fall from the peak; then every offcheck_every_s whatever the volts
            # (key off right after an engine-off stop can leave surface charge at 13.2 V with no fall)
            due = now >= self.next_offcheck and (not high or self.next_offcheck != NEVER)
            if not (fell or due):
                return None
            if len(self.confirms) >= s["confirm_cap_per_h"]:
                return self._missed(
                    "off-cap",
                    f"{v:.1f} V after a stop, and {len(self.confirms)} PCM checks this "
                    "hour are used: can't ask whether the key is off yet",
                )
            rpm0, self.rpm0_stop = self.rpm0_stop, False
            if self._confirm(g, v):
                self.peak, self.next_offcheck = v, now + s["offcheck_every_s"]
                if rpm0 and v >= s["stop_v"] and s["stop_after_s"] < START_STOP_STOP_S:  # the engine runs again
                    self.log(f"Advice: {START_STOP_ADVICE}")
                return self._missed(
                    "disarmed",
                    f"{v:.1f} V and the PCM still answers after a stop: the car is on, "
                    "and it's not being logged until the key goes off",
                )
            self.armed, self.peak, self.next_offcheck = True, None, NEVER
            self.recent.clear()  # key off: this reading is the new resting level, not a drop from the running one
            self.recent.append(v)
            self.dips = 0
            self._key_off()
            self.log(f"Key off ({v:.1f} V, PCM silent): ready to start the next drive.")
            return None
        if now < self.retry_at:
            return None
        if first and self.rebooted and not high and v >= CRANK_V:  # the first reading after a reboot (the crank can
            # brown the Pi out, and a smart alternator's low phase or a charger's level shows nothing): ask once
            if len(self.confirms) >= s["confirm_cap_per_h"]:
                self._missed(
                    "boot-cap",
                    f"{v:.1f} V at the first reading after a reboot, and "
                    f"{len(self.confirms)} PCM checks this hour are used: can't ask whether "
                    "the car is on",
                    v,
                )
            elif self._confirm(g, v):
                self.log(f"Pi booted with the car on ({v:.1f} V at the first reading): the crank isn't in this log.")
                return (
                    "booted_running",
                    f"Pi booted with the car on ({v:.1f} V at the first reading, PCM answered 0100)",
                )
        if self.new_car and not high and v >= CRANK_V:  # (at start_v and over, and on a crank, it asks anyway)
            used = len(self.confirms)
            most = max(1, s["confirm_cap_per_h"] - START_RESERVE)  # the rest are kept for a start at >= start_v
            if used >= most:
                self._missed(
                    "new-car-cap",
                    f"{v:.1f} V, and {used} PCM checks this hour are used: asking whether the car is on when one "
                    "frees up",
                    v,
                )
            elif self._confirm(g, v, room=most - used):
                return "car_on", (
                    f"the car was already on when the watcher could ask again ({v:.1f} V, PCM answered 0100: key on "
                    "or running)"
                )
        # a charger's level held: its voltage can hide a key on and the alternator, so ask the PCM on a timer
        if not self._levels() or not s["charger_check_s"]:
            self.next_charger_check = NEVER
        elif self.next_charger_check == NEVER:
            self.next_charger_check = now + s["charger_check_s"]
        elif now >= self.next_charger_check and len(self.confirms) >= s["confirm_cap_per_h"]:
            p = self.prev_volts  # a step up to a new level isn't waited on here: it's recorded below (ccap) at once
            if not (high and p is not None and v >= p + LEVEL_V - 1e-9 and not self._known_level(v)):
                return self._missed(
                    "chg-paced",
                    f"{v:.1f} V with a charger's or surface-charge level held, and "
                    f"{len(self.confirms)} PCM checks this hour are used: the paced "
                    "check waits for a free one",
                )
        elif now >= self.next_charger_check:
            self.next_charger_check = now + s["charger_check_s"]
            self.chg_dip = None
            if self._confirm(g, v, paced=True, room=1):  # one 0100 each time: a start may need the rest
                return "car_on", (
                    f"started on the paced PCM check at {v:.1f} V (0100 answered: key on or running; "
                    f"a charger's or surface-charge level over {s['start_v']:.1f} V hid the key on)"
                )
            return None
        if high and not charger:
            p = self.prev_volts  # straight up from a charger's level: its next stage, not a start after a key on
            ramp = (
                p is not None and p >= s["start_v"] and self._known_level(p) and not dipped and v - p <= CHARGER_STEP_V
            )  # a bigger jump is an alternator taking over: worth the reserve
            if ramp and self.silent and self._charger_checks() >= max(1, s["confirm_cap_per_h"] - START_RESERVE):
                self.blocked_v = max(self.blocked_v or 0.0, v)  # its level from now on (a drop under it = key on?)
                self.away = None
                return self._missed(
                    f"chg-budget{v:.1f}",
                    f"{v:.1f} V, a new level straight up from a charger's, "
                    f"and {len(self.confirms)} PCM checks this hour are used: "
                    f"taken as the charger, leaving {self._checks_left()} "
                    "for the next start",
                )
            if len(self.confirms) >= s["confirm_cap_per_h"]:
                return self._missed(
                    "ccap",
                    f"{v:.1f} V, and {len(self.confirms)} PCM checks this hour are used: "
                    "can't ask whether the engine runs",
                    v,
                )
            room = max(1, s["confirm_cap_per_h"] - START_RESERVE) - self._charger_checks()
            if self._confirm(g, v, room=room if self.silent and (ramp or reentry is not None) else None):
                if reentry is not None:  # back at a charger's level: the key-on drop and the engine look alike
                    return "car_on", (
                        f"started with a charger connected ({v:.1f} V after {reentry:.0f} s under "
                        f"{s['start_v']:.1f} V, PCM answered 0100: key on or running)"
                    )
                if first:
                    self.log(
                        f"Pi booted after engine start ({v:.1f} V at the first reading): the crank isn't in this log."
                    )
                    return "booted_running", f"Pi booted after engine start ({v:.1f} V at the first reading)"
                if p is None or v < p + LEVEL_V - 1e-9:  # no rise from the last poll: surface charge with the key
                    # on (or a start the volts don't show): the PCM says only that the car is on
                    return "car_on", (
                        f"started at {v:.1f} V with no rise from the last reading (PCM answered 0100: "
                        "key on or running)"
                    )
                if self._levels() or self.away is not None:  # a charger connected or just off its level: its
                    # next stage or return and a key on look alike
                    return "car_on", (
                        f"started at {v:.1f} V, up from a charger's level (PCM answered 0100: key on or running)"
                    )
                return (
                    "engine_running",
                    f"started after the engine was already running ({v:.1f} V charging; key on was missed)",
                )
            if reentry is not None:  # the charger back after `off` s away: that's its cycle
                self.offs = (self.offs + [off])[-6:]
                self.low_point = low if self.low_point is None else min(self.low_point, low)
            self.away = None
            self.log(
                f"{v:.1f} V but the PCM didn't answer 0100: a battery charger, not the engine. No start on "
                f"voltage at that level until it's under {s['start_v']:.1f} V or rises {LEVEL_V} V."
            )
            fell = reentry is not None and low <= v - SURFACE_FALL_V + 1e-9  # (a real fall, not ATRV jitter)
            if fell or (reentry is None and p is not None and p < s["start_v"]):  # up from resting: the surface charge
                # a short drive leaves (its key on and crank fell between polls, a smart alternator under the resting
                # level), or a charger plugged in / its cycle. It is annotated if it acts like a charger
                # (_check_surface). (No previous poll: just after a drive.)
                frm = (
                    f"back at a charger's level after {reentry:.0f} s down to {low:.1f} V"
                    if fell
                    else f"up from {p:.1f} V"
                )
                self._missed(
                    "surface",
                    f"{v:.1f} V with the PCM silent, {frm}: the surface charge after a short "
                    "drive that wasn't seen, or a charger plugged in or cycling",
                )
                if self.last_entry:
                    self.surface = (now, v, self.last_entry)
            return None
        if v < CRANK_V:  # a poll landed on the crank (or a flat battery)
            if self.prev_volts is not None and self.prev_volts < CRANK_V:
                return None  # still under it: a flat battery (a crank is 1-4 s), asked when it fell under
            if len(self.confirms) >= s["confirm_cap_per_h"] - START_RESERVE:  # a flat battery bobbing around
                # CRANK_V may not use the checks kept for a start at >= start_v
                return self._missed(
                    "crank-cap",
                    f"{v:.1f} V (a crank?), and {len(self.confirms)} PCM checks this "
                    f"hour are used ({self._checks_left()} left for >= {s['start_v']:.1f} V): "
                    "not asked",
                )
            if self._confirm(g, v, room=s["confirm_cap_per_h"] - START_RESERVE - len(self.confirms)):
                return "key_on", f"started at the crank ({v:.1f} V, PCM answered 0100)"
            self._once("flat", f"{v:.1f} V with the PCM silent: a flat battery, not a crank.")
            return None
        wake = self.dips >= s["wake_polls"] and now >= self.quiet_until and now >= self.next_probe
        if wake and (self.capped or len(self.probes) >= s["probe_cap_per_h"]):
            self.capped = True
            self._missed(
                "probe-cap",
                f"the voltage dropped {base - v:.2f} V (key on?), but {s['probe_cap_per_h']} "
                f"probes this hour found none: waiting for {s['start_v']:.1f} V instead",
            )
            wake = False
        periodic = s["probe_every_s"] > 0 and now - self.last_probe >= s["probe_every_s"]
        if not (wake or periodic):
            return None
        why = f"voltage {base - v:.2f} V under resting for {self.dips} polls" if wake else "periodic probe"
        for i in range(s["probe_tries"]):
            if wake and len(self.probes) >= s["probe_cap_per_h"]:
                break
            answered = self._ask(g, count=wake)
            if answered:
                if wake and base >= s["start_v"]:  # a drop under a charger's level: key on, or an alternator step
                    return "car_on", f"started with a charger connected ({why}, PCM answered 0100: key on or running)"
                if wake:
                    return "key_on", f"started at key on ({why}, PCM answered 0100)"
                return (
                    "car_on",
                    "started on a periodic 0100 (the car was on: key on or engine running; the key-on drop was missed)",
                )
            if i + 1 < s["probe_tries"]:
                self.sleep(s["probe_gap_s"])
        self.dips = 0
        self.recent.clear()
        self.recent.append(v)  # this is the new resting level
        if wake:  # a failed periodic probe doesn't hold off the next key-on drop
            self.next_probe = self.now() + s["probe_backoff_s"]
        self.log(f"{why[0].upper() + why[1:]} but the PCM didn't answer 0100: not key on.")
        if wake and len(self.probes) >= s["probe_cap_per_h"]:
            self.capped = True
            self.log(f"{len(self.probes)} voltage-drop probes this hour: no more until {s['start_v']:.1f} V.")
        return None

    def _start(self, reason, note):
        at = self.wall().replace(microsecond=0)
        self.log(f"Starting the drive log: {note}.")
        if self.drive.start(reason, at, note):
            self.new_car = False
            self._driving_from(self.now())
        else:
            self.retry_at = self.now() + self.s["start_retry_s"]
            self.new_car = True  # under start_v the volts alone wouldn't ask again
            self.log(f"`drive start` failed; trying again in {self.s['start_retry_s']:.0f} s if still needed.")

    def _read_row(self):
        """The running drive's newest row: when it came, when the car last answered, how long the engine is off."""
        now, row = self.now(), self.drive.latest_row()
        if row and row.get("t_s") != self.row_id:
            self.row_id, self.last_row = row.get("t_s"), now
            rpm, v = num(row.get("rpm")), num(row.get("module_V"))
            if rpm is not None:  # the PCM answered this row
                self.last_answer = now
                if rpm == 0 and (v is None or v < self.s["stop_v"]):
                    self.off_since = now if self.off_since is None else self.off_since
                else:
                    self.off_since = None
        return now

    def _driving(self):
        s = self.s
        if self._moved_on():
            return
        if not self.drive.is_running():
            self.log("The drive ended outside the watcher (stopped by hand, or the logger exited).")
            return self._after_stop(engine_off=True)
        now = self._read_row()
        if self.off_since is not None and now - self.off_since >= s["stop_after_s"]:
            why, engine_off = f"engine off (RPM 0, under {s['stop_v']:.1f} V) for {s['stop_after_s']:.0f} s", True
            self.rpm0_stop = True
        elif now - self.last_answer >= s["no_answer_s"]:
            # the logger still writing rows with no RPM = its own 0100s go unanswered: key off. No new rows at
            # all = the logger stalled: the next parked poll asks the PCM.
            logger_alive = self.last_row is not None and now - self.last_row < s["no_answer_s"] / 2
            why = f"no answer from the car for {s['no_answer_s']:.0f} s " + (
                "(key off)" if logger_alive else "(no new rows: key off, or the log stalled)"
            )
            engine_off = False
        else:
            return
        self.log(f"Stopping the drive log: {why}.")
        self.drive.stop(why)
        self._after_stop(engine_off, key_off=engine_off is False and logger_alive)

    def _disarm(self):
        # the first off-check is on a timer too: surface charge can sit at 13.2 V with no fall to trigger one
        self.armed, self.peak, self.next_offcheck = False, None, self.now() + self.s["offcheck_every_s"]

    def _after_stop(self, engine_off, key_off=False):
        """engine_off: RPM 0 for stop_after_s, or a hand stop: no new drive until the PCM is silent (key off).
        Otherwise (no data: key off, or the logger stalled) the next poll asks the PCM once: silent = key off;
        answering = the engine still runs, a new drive (max_restarts in a row)."""
        self.state, self.first, self.stale = "parked", False, True
        self._found()
        self.unsure = True
        if engine_off:
            self._disarm()
        elif key_off:
            self._key_off()
        else:
            self.check_stall = True
            self.can = self.heard = False  # nobody saw the adapter while the log stood still: another car, maybe
        self.quiet_until = self.now() + self.s["settle_s"]
        self.recent.clear()
        self.dips = 0
        self.said = {}
        getattr(self.drive, "file_ready", lambda: None)()  # `drive stop` files its own; this is for any other

    def run(self, state_path=None, boot=None):
        self.log("auto_drive watching: " + ", ".join(f"{k}={v}" for k, v in self.s.items()))
        self._keep(state_path, boot)  # before the first poll, so this hour's requests are never lost
        while True:
            delay = self.tick()
            self._keep(state_path, boot)
            self.sleep(delay)

    def _keep(self, state_path, boot):
        if state_path:
            with contextlib.suppress(OSError):
                control.write_state(Path(state_path), {**self.status(), "boot_id": boot})


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------------------- real adapter + drive
_baud = [None]


def open_port(setting=config.SETTINGS["adapter.port"].default, lock_path=None):
    """Open the adapter for one poll (session.open_for_poll: the adapter lock, then the port, exclusive, ATI, then
    the known state: ATDPN, ATD, ATE0, ATL0, ATS1, ATH0, ATTP<protocol>; no ATZ).
    None if nothing answers. A busy lock or port raises OSError, which the watcher reports and retries. Every write
    goes through the session's read-only guard as well as Guarded's allow-list."""
    try:
        e = session.open_for_poll(setting, lock_path, _baud[0])
    except AdapterError as ex:  # another autodiag process (a scan, `drive start`'s logger) has the adapter
        raise OSError(ex.cause) from None
    if e is not None:
        _baud[0] = e.baud
    return e


def port_busy(
    port=None,
    which=shutil.which,
    run=subprocess.run,
    linux=None,
    windows=None,
    proc=Path("/proc"),
    setting=config.SETTINGS["adapter.port"].default,
):
    """Does another process have the adapter's port open? Unsure = True (skip this poll).
    Linux: every /proc/<pid>/fd that can be read. A process that can't be looked into doesn't count, whoever owns it:
    under systemd there is always one of this user (`(sd-pam)`), and the adapter lock and the exclusive open still
    keep two programs apart. Windows: False (ports are exclusive: opening a busy one just fails).
    Elsewhere: lsof; missing, failing or timing out = busy."""
    linux = IS_LINUX if linux is None else linux
    windows = IS_WIN if windows is None else windows
    if port is None:
        ports = find_ports(setting)
        if not ports:
            return False
        port = ports[0]
    if windows:
        return False
    real = os.path.realpath(port)
    me = str(os.getpid())
    if linux:
        try:
            pids = [d for d in proc.iterdir() if d.name.isdigit() and d.name != me]
        except OSError:
            return True
        for d in pids:
            try:
                for fd in (d / "fd").iterdir():
                    if os.path.realpath(fd) == real:
                        return True
            except OSError:  # just exited, or not ours to look into
                continue
        return False
    exe = which("lsof")
    if not exe:
        return True
    try:
        r = run([exe, "-t", real], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return True
    if r.returncode not in (0, 1):  # 1 = nothing has it open
        return True
    return any(p.strip() and p.strip() != me for p in r.stdout.splitlines())


UNREADABLE = object()  # .drive.json is there but won't read


class DriveControl:
    """The normal `autodiag drive start` / `drive stop`, plus reading the running drive's state and CSV. home: the
    data home."""

    def __init__(self, home, drive_args=(), port=None, log=None):
        self.home, self.args, self.port = Path(home), list(drive_args), port
        self.log, self.said_unreadable, self.told = log, False, set()

    def _drive(self, *args):
        argv = [*control.AUTODIAG, "drive", *args]
        return subprocess.call(
            argv + (["--port", self.port] if self.port and args[0] == "start" else []),
            cwd=str(self.home),
            env=control.child_env(),
            stdout=sys.stderr,  # keep the watcher's own stdout for its result (`--json`)
        )

    def start(self, reason, at, note=""):
        """No car is named: the drive's logger reads the VIN."""
        return (
            self._drive(
                "start",
                *self.args,
                "--trigger",
                reason,
                "--trigger-at",
                at.strftime("%Y-%m-%d %H:%M:%S"),
                "--trigger-note",
                note,
            )
            == 0
        )

    def stop(self, why=""):
        return self._drive("stop") == 0

    def other_car(self):
        """The drive's logger ended its log because it read another car's VIN, and nobody has stopped the drive yet."""
        st = self._state()
        if not isinstance(st, dict) or st.get("stopped") or not isinstance(st.get("log"), str):
            return False
        return unfiled.read_facts(st["log"]).get("ended") == unfiled.OTHER_CAR and not control.ours(st, "log")

    def file_ready(self):
        """File the drives that have ended and whose car is known. A problem never stops the watcher."""
        try:
            done = unfiled.sweep(self.home)
        except (UserError, OSError) as ex:
            done = [unfiled.Outcome("Filing drives", "stuck", problem=getattr(ex, "cause", None) or str(ex))]
        for got in done:
            line = " ".join(unfiled.outcome_lines(self.home, got))
            if got.state == "filed" and (wrong := notes.finish(got.folder, got.drive, [])):
                line += f" {wrong}"
            if self.log and line not in self.told:  # one that is stuck is said once
                self.log(line)
                self.told.add(line)

    def _state(self):
        try:
            st = control.load(self.home)
        except DataError as ex:
            if self.log and not self.said_unreadable:  # once until it reads again: the watcher would go quiet
                self.log(f"{ex.cause} Leaving the port and the drive alone until it reads. {ex.fix}")
            self.said_unreadable = True
            return UNREADABLE
        self.said_unreadable = False
        return st

    def is_running(self):
        """A drive state file that won't read counts as a drive someone else is running: the watcher leaves the
        port and the drive alone (never a second logger) until it reads again."""
        st = self._state()
        if st is UNREADABLE:
            return True
        return bool(st) and control.is_live(st)

    def started_by_watcher(self):
        st = self._state() or {}
        if st is UNREADABLE:
            return False
        return (st.get("trigger") or {}).get("reason", "manual") != "manual"

    def latest_row(self):
        st = self._state() or {}
        if st is UNREADABLE:
            return None
        path = self.home / st.get("log", "")
        try:
            with open(path, "rb") as f:
                header = f.readline().decode("utf-8", "replace").strip().split(",")
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 16384))
                lines = [ln for ln in f.read().decode("utf-8", "replace").split("\n")[:-1] if ln.strip()]
        except OSError:
            return None
        if not lines or lines[-1].strip().split(",") == header:
            return None
        return newest_row(header, [ln.strip().split(",") for ln in lines[-40:] if ln.strip().split(",") != header])


# ---------------------------------------------------------------------------------------- settings in config.toml
SETTINGS_FIX = "Fix it with `autodiag drive auto settings KEY=VALUE`, or edit [drive.auto] in config.toml."


def stored(h):
    """The [drive.auto] table as config.toml has it ({} if none). DataError if it isn't a table."""
    drive = config.load_file(h).get("drive") or {}
    if not isinstance(drive, dict):
        return {}  # config.get reports a bad [drive] for the drive settings themselves
    over = drive.get("auto", {})
    if not isinstance(over, dict):
        raise DataError("bad_config", f"[{SECTION}] in {home.config_path(h)} is not a table of settings.", SETTINGS_FIX)
    return dict(over)


def settings_of(h):
    """DEFAULTS with config.toml's [drive.auto] applied. DataError (exit 4) naming the bad key."""
    try:
        return load_settings(stored(h))
    except ValueError as ex:
        raise DataError("bad_config", f"Bad [{SECTION}] setting in {home.config_path(h)}: {ex}.", SETTINGS_FIX) from ex


def _toml_value(v):
    if isinstance(v, list):
        return "[" + ", ".join(json.dumps(x) for x in v) + "]"
    if isinstance(v, str):
        return json.dumps(v)
    return repr(v)


def _key_line(line, k, v):
    """`k = v` for an existing line of key k, keeping the line's own inline comment when that still parses."""
    import tomllib

    new = f"{k} = {_toml_value(v)}"
    hashes = [n for n, ch in enumerate(line) if ch == "#"]
    for n in hashes:  # the first # that leaves a line which parses back to the old value starts the comment
        try:
            tomllib.loads(line[:n])
        except tomllib.TOMLDecodeError:
            continue
        indent = line[: len(line) - len(line.lstrip())]
        return f"{indent}{new}  {line[n:].strip()}" if tomllib.loads(new + "  " + line[n:]) == {k: v} else new
    return new


def section_text(text, over):
    """config.toml's text with the [drive.auto] table set to `over` (added at the end if there was none). The
    rest of the file is kept as it is, and so are comments and blank lines inside the table: a key already there is
    rewritten in place (its inline comment kept), a key no longer set is dropped, a new key goes after the last."""
    import re

    lines = text.split("\n") if text else []
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{SECTION}]"), None)
    if start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        block = [f"[{SECTION}]"] + [f"{k} = {_toml_value(v)}" for k, v in over.items()]
        return "\n".join(lines + ([""] if lines else []) + block) + "\n"
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))
    body, done, last = [], set(), 0
    for ln in lines[start + 1 : end]:
        m = re.match(r"\s*([A-Za-z0-9_]+)\s*=", ln)
        if m is None:  # a comment, a blank line (or something tomllib will refuse in the check that follows)
            body.append(ln)
            continue
        k = m.group(1)
        if k in over and k not in done:
            body.append(_key_line(ln, k, over[k]))
            done.add(k)
            last = len(body)
    new = [f"{k} = {_toml_value(v)}" for k, v in over.items() if k not in done]
    if not done:  # no key kept: new keys go right under the header, before any trailing blank lines
        last = len(body) - next((n for n, ln in enumerate(reversed(body)) if ln.strip()), len(body))
    body[last:last] = new
    return "\n".join(lines[: start + 1] + body + lines[end:]).rstrip("\n") + "\n"


def save_settings(h, over):
    """Write [drive.auto] into config.toml, only once the new file reads back to exactly `over`."""
    import tomllib

    path = home.config_path(h)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    new = section_text(text, over)
    try:
        back = (tomllib.loads(new).get("drive") or {}).get("auto")
    except tomllib.TOMLDecodeError as ex:
        back = ex
    if back != over:
        raise DataError(
            "bad_config",
            f"Couldn't write [{SECTION}] into {path} safely (the file's layout).",
            f"Edit [{SECTION}] in {path} by hand.",
        )
    home.replace_text(path, new)
    return path


# ---------------------------------------------------------------------------------------- commands
def file_logger(h, out=print):
    """The watcher's log: each line printed and appended to auto_drive.log in the data home."""
    path = Path(h) / LOG

    def log(msg):
        line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
        out(line, flush=True)
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    return log


def _read(path):
    """A watcher's state file, or None: none there, unreadable, or not an object."""
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def state_file(h):
    """The watcher's state file: the data home's, or while a 0.6 watcher runs (until its service restarts), the one in
    its car's logs/. None if no watcher ever ran."""
    path, old = Path(h) / STATE, control.old_watchers(h)
    if old:
        return old[0]
    return path if path.exists() else next(iter(control.old_changed(h, STATE, None)), None)


def saved_state(h, boot):
    """What the last watcher knew: all of it if it ran in this same boot, else its record of missed drives and the
    hour's requests. If autodiag 0.6 wrote a file since (or no newer one ever ran), the missed drives come from all the
    files, 0.6's and the data home's, and the requests from those of this boot if there are any. What 0.6 says about a
    car is left behind. A damaged file is a fresh start: which 0.6 files were read before isn't known."""
    st = _read(Path(h) / STATE)
    if st is None and (Path(h) / STATE).exists():
        return None
    old = [o for o in map(_read, control.old_changed(h, STATE, st)) if o]
    if not old:
        if st is None or boot and st.get("boot_id") == boot:
            return st
        # a new boot: timing starts fresh except the hour's 0100s (by age), and the record of misses stays
        return {"reboot": True, "missed": st.get("missed"), "ages": st.get("ages")}
    missed = sorted({tuple(m): m for o in [*old, st] if o for m in Watcher._read_missed(o)}.values())
    here = [o for o in [*old, st] if o and boot and o.get("boot_id") == boot]
    if here == [st]:  # 0.6 didn't run in this boot: a car's folder was copied in
        return {**st, "missed": missed}
    files = here or [o for o in [*old, st] if o]
    ages = {k: a for o in reversed(files) if isinstance(o.get("ages"), dict) for k, a in o["ages"].items()}
    for k in ("probes", "confirms", "paced"):
        n = [a[k] if isinstance(a := o.get("ages"), dict) and isinstance(a.get(k), list) else [] for o in files]
        mine = n.pop() if files[-1] is st else []  # the data home's own are on top of what 0.6 sent
        ages[k] = max(n, key=len, default=[]) + mine
    asked = [o["ages"].get("last_probe") for o in files if isinstance(o.get("ages"), dict)]
    ages["last_probe"] = min((a for a in asked if type(a) in (int, float)), default=None)
    return {"reboot": True, "same_boot": bool(here), "missed": missed, "ages": ages}


def cmd_run(h, port=None, out=print, vehicle=None):
    """The watcher, until Ctrl-C (or the service stops it). A bad setting is logged and raised before any poll
    (DataError, exit 4: the Pi service doesn't restart-loop on it). vehicle: the car a service file from autodiag 0.6
    still names; not used, only mentioned."""
    log = file_logger(h, out)
    try:
        s = settings_of(h)
    except DataError as ex:
        log(f"{ex.cause} {ex.fix} Not starting.")
        raise
    if vehicle:
        log(
            f"--vehicle {vehicle} is ignored: the watcher follows the adapter, whichever car it is in. "
            "`autodiag pi install` writes a service without it."
        )
    setting = config.get("adapter.port", port, h)
    lock_path = home.adapter_lock_path(h)
    drive = DriveControl(h, s["drive_args"], port, log)
    drive.file_ready()  # drives a power cut left behind
    boot, old_files = control.boot_id(), control.old_files(h, STATE)
    if (Path(h) / STATE).exists() and _read(Path(h) / STATE) is None:
        log(f"{Path(h) / STATE} can't be read: its missed drives and the hour's request counts are lost.")
    w = Watcher(
        s,
        open_adapter=lambda: open_port(setting, lock_path),
        drive=drive,
        log=log,
        port_busy=lambda: port_busy(setting=setting),
        saved=saved_state(h, boot),
        home=h,
    )
    w.old_files = old_files
    try:
        w.run(state_path=Path(h) / STATE, boot=boot)
    except KeyboardInterrupt:
        log("auto_drive stopped (a running drive keeps logging; `autodiag drive stop` ends it).")
    return w.status()


def alternator_advice(logs):
    """One advice line when the newest drive log's median running volts are under LOW_ALTERNATOR_V (a smart
    alternator: start_v never catches a missed key on), else None."""
    import csv

    try:
        logs_csv = sorted(p for p in Path(logs).glob("*_test_drive_*.csv") if not p.name.endswith("_annotated.csv"))
        if not logs_csv:
            return None
        with open(logs_csv[-1], newline="", encoding="utf-8", errors="replace") as f:
            volts = [
                v
                for r in csv.DictReader(f)
                if (rpm := num(r.get("rpm"))) is not None and rpm >= 400 and (v := num(r.get("module_V")))
            ]
    except OSError:
        return None
    if len(volts) < 20:
        return None
    med = statistics.median(volts)
    if med >= LOW_ALTERNATOR_V:
        return None
    return (
        f"Advice: this car's alternator runs low ({med:.1f} V median while running, {logs_csv[-1].name}); "
        "set probe_every_s 300 so a missed key-on is still caught (up to about 22 key-off requests an hour): "
        "`autodiag drive auto settings probe_every_s=300`."
    )


def start_stop_advice(log_text, stop_after_s):
    """The start-stop advice line when the watcher logged a split at a stop and stop_after_s is still low."""
    if stop_after_s >= START_STOP_STOP_S or START_STOP_ADVICE not in log_text:
        return None
    return f"Advice: {START_STOP_ADVICE} `autodiag drive auto settings stop_after_s=600`."


def adapter_problem(h, st=None):
    """{"since", "why"} when the watcher's last poll couldn't reach the adapter, else None. st: its saved state, if
    already read."""
    if st is None:
        path = state_file(h)
        st = _read(path) if path else None
    p = st.get("adapter_problem") if isinstance(st, dict) else None
    if not isinstance(p, dict) or not all(isinstance(p.get(k), str) for k in ("since", "why")):
        return None
    return {"since": p["since"], "why": p["why"]}


def problem_text(p):
    """In the past tense: the watcher that saved it may have stopped since."""
    return f"couldn't reach the adapter at its last check (since {p['since']}): {p['why']}"


def _last_drive_logs(h):
    """The logs/ folder the last drive was written into, or None: no drive yet, or its state won't read."""
    try:
        folder = control.car_folder(control.load(h) or {})
    except DataError:
        return None
    return folder / "logs" if folder else None


def cmd_status(h):
    """Prints what the watcher is doing, why it couldn't reach the adapter if it couldn't, its held-back possible
    drives, its last log lines and any advice. Returns the same as data."""
    out = {
        "state": None,
        "armed": None,
        "last_volts": None,
        "updated": None,
        "adapter_problem": None,
        "missed": [],
        "log_lines": [],
        "advice": [],
    }
    try:
        path = state_file(h)
        st = json.loads(path.read_text(encoding="utf-8")) if path else {}
        v = st.get("last_volts")
        print(
            f"watcher: {st['state']}{'' if st.get('armed', True) else ' (waiting for engine off)'}, "
            f"last {v if v is not None else '?'} V, updated {st['updated']}"
        )
        out.update(state=st["state"], armed=st.get("armed", True), last_volts=v, updated=st["updated"])
        out["adapter_problem"] = adapter_problem(h, st)
        if out["adapter_problem"]:
            print(f"watcher: {problem_text(out['adapter_problem'])}")
        kept = [m for m in st.get("missed") or [] if isinstance(m, list) and len(m) in (2, 3)]
        out["missed"] = [{"at": m[0], "why": m[1], "kind": m[2] if len(m) == 3 else None} for m in kept]
        drives = [m for m in kept if len(m) == 2 or m[2] != "charger"]  # a maintainer's routine cycle is folded
        missed, earlier = drives[-5:], drives[:-5]
        chg = [m for m in kept if len(m) == 3 and m[2] == "charger"]
        if missed or chg:  # never silent: every held-back possible start, newest last
            print(
                "missed (possible drives not logged):"
                + (
                    f"\n  + {len(earlier)} earlier possible drives, from {earlier[0][0][11:16] or earlier[0][0]} "
                    "(all in auto_drive.log)"
                    if earlier
                    else ""
                )
                + "".join(f"\n  {m[0][11:16] or m[0]}  not logged: {m[1]}" for m in missed)
                + (
                    f"\n  + {len(chg)} of a battery maintainer's usual cycle (the PCM not asked), at "
                    + ", ".join(m[0][11:16] for m in chg[-6:])
                    if chg
                    else ""
                )
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("watcher: no state yet (never run)")
    try:
        text = ((state_file(h) or Path(h) / STATE).parent / LOG).read_text(encoding="utf-8")  # a 0.6 one: its own
    except OSError:
        text = ""
    lines = text.splitlines()[-5:]
    out["log_lines"] = lines
    print("last log lines:" + "".join(f"\n  {ln}" for ln in lines) if lines else "log: none yet")
    try:
        cur = settings_of(h)
    except DataError:
        cur = DEFAULTS
    logs = _last_drive_logs(h)
    for advice in (
        alternator_advice(logs) if logs and not cur["probe_every_s"] else None,
        start_stop_advice(text, cur["stop_after_s"]),
    ):
        if advice:
            print(advice)
            out["advice"].append(advice)
    return out


def cmd_settings(h, pairs):
    """Show the settings, or change them (KEY=VALUE ...) and save them in config.toml [drive.auto]. Nothing is
    saved unless every pair is good. Returns {key: {"value", "default"}}."""
    over = stored(h)
    try:
        for p in pairs:
            if "=" not in p:
                raise ValueError(f"settings take KEY=VALUE, got {p!r}")
            k, v = p.split("=", 1)
            if k not in DEFAULTS:
                raise ValueError(f"unknown setting {k!r} (known: {', '.join(DEFAULTS)})")
            over[k] = parse_value(k, v)
        s = load_settings(over)
    except ValueError as ex:
        raise UsageError(
            "bad_setting",
            f"Not saved: {ex}.",
            "Pass KEY=VALUE pairs with known keys and values in range, e.g. stop_after_s=600.",
        ) from ex
    if pairs:
        save_settings(h, over)
    for k, v in s.items():
        print(f"  {k} = {v}{'' if k in over else '  (default)'}")
    return {k: {"value": v, "default": k not in over} for k, v in s.items()}
