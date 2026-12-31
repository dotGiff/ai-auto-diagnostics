"""Start, stop and report a logged drive: the logger, the drive watcher and an optional cabin mic, as background
processes that keep running if the terminal or SSH session drops. Ported from the old repo's drive.py; the
`autodiag drive` command (autodiag.commands.drive) is the way in.

Files, all in unfiled/<stem>/logs/ until the drive ends and is filed under its car, or waits for the user to say which
car it is (`unfiled`); stem = <date>_test_drive_<HHMM>, then _2, _3 ... on a same-minute restart, so no earlier drive is
ever overwritten:
  <stem>.csv            the drive log (`autodiag log`, speed and throttle every row, new-code captures)
  <stem>_obd.out        the logger's own output
  <stem>_watch.txt      the watcher's agent stream (ALERT, WATCH, CUE, RESUMED, ENDED)
  <stem>_watch.err      the watcher's own notes and errors (kept off the agent stream)
  <stem>.summary.txt    the watcher's routine lines (WATCHING, MOVING, SUMMARY every 5 min)
  <stem>_memo.mka       with --mic: the cabin recording (Matroska audio: still readable if power is cut)
  <stem>_mic.out        ffmpeg's own output
  <stem>_start.json     why and when the drive started, then the drive clock once the car has moved
  <stem>_car.json       which car the drive is of, and how that is known
What is running now is in .drive.json in the data home, replaced by the next drive: one adapter, so one drive at a
time, whichever car it is on. autodiag 0.6 and older kept it in the car's logs/ (see `find`).

Read-only with respect to the car: only the logger talks to the adapter, through the read-only guard, and it only
reads. The watcher and the mic never open a port. Nothing is sent anywhere.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from autodiag import home as home_mod
from autodiag.capture import triggers as capture
from autodiag.contract import AdapterError, DataError, UsageError, UserError
from autodiag.drive import clock as drive_clock
from autodiag.drive import notes, unfiled
from autodiag.drive import watch as drive_watch
from autodiag.readers import newest_row
from autodiag.voice import say_cue

IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

# How the logger is started: `autodiag log` in a child process (tests point this at a fake adapter).
AUTODIAG = [sys.executable, "-P", "-m", "autodiag"]
WATCHER = [sys.executable, "-P", "-m", "autodiag.drive.watch"]
START_WAIT_S = 40  # adapter init takes 10-15 s: the first request searches protocols
SUMMARY_EVERY_S = 300

# What each background process's command line contains, so a PID left in .drive.json from before a reboot
# (or a crash) that now belongs to some other program is never signalled.
EXPECT = {"log": ("autodiag", " log test_drive_"), "watch": ("autodiag.drive.watch",), "mic": ("ffmpeg",)}
KEYS = ("log", "watch", "mic")

DRIVE_CLOCK_RULE = (
    "drive time = first sustained movement (speed above 0 for 20 s) to the last, traffic stops "
    "included, stops over 3 min left out; logging may start earlier and run on after parking"
)
FFMPEG_FIX = "Install ffmpeg (macOS: brew install ffmpeg; Linux: sudo apt install ffmpeg), or drive without --mic."


STATE = ".drive.json"
WATCHER_STATE = ".auto_drive.json"


def state_path(home):
    return Path(home) / STATE


def old_path(vdir, name=STATE):
    """Where autodiag 0.6 and older kept a file the data home has now: in the car's logs/."""
    return Path(vdir) / "logs" / name


def car_folders(home):
    """Every car's folder in the data home, listings too."""
    out = []
    for folder in (home_mod.vehicles_dir(home), home_mod.listings_dir(home)):
        with contextlib.suppress(OSError):  # not there, or not ours to look into
            out += sorted(p for p in folder.iterdir() if not p.name.startswith(".") and p.is_dir())
    return out


def car_folder(st):
    """The folder the drive is written into, from its log's path (<folder>/logs/<drive>.csv); None if it names none."""
    log = st.get("log")
    return Path(log).parent.parent if isinstance(log, str) and log else None


# ---------------------------------------------------------------------------- process helpers
def child_env():
    """The environment for an autodiag child run in the car's folder: UTF-8, unbuffered, and an absolute data home
    (a relative AUTODIAG_HOME would resolve inside the car's folder)."""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    if os.environ.get("AUTODIAG_HOME"):
        env["AUTODIAG_HOME"] = str(Path(os.environ["AUTODIAG_HOME"]).absolute())
    return env


def spawn(argv, out_path, cwd, err_path=None):
    """Start a background process that survives this one; stdout goes to out_path, stderr there too or to
    err_path."""
    with open(out_path, "ab") as out, open(err_path or os.devnull, "ab") as err:  # the child keeps its own handles
        return subprocess.Popen(
            argv,
            stdout=out,
            stderr=err if err_path else subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=str(cwd),
            # -P in AUTODIAG/WATCHER: no .py in the car's folder is ever imported; an absolute data home, since
            # the children run in the car's folder
            env=child_env(),
            start_new_session=True,
            # a parent that ignores SIGINT (some background shells) would leave Python/ffmpeg ignoring it too
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        ).pid


def boot_id():
    """An id that changes every boot (Linux boot_id, macOS boot session UUID), or None if unknown.
    Unlike a boot time it doesn't move when a Pi with no RTC syncs its clock mid-drive."""
    try:
        if IS_LINUX:
            return Path("/proc/sys/kernel/random/boot_id").read_text().strip() or None
        if IS_MAC:
            r = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True, timeout=5)
            return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def same_boot(then, now):
    """False only when both ids are known and say the computer rebooted in between."""
    if not then or not now:
        return True
    return then == now


def proc_cmdline(pid):
    """The process's command line, "" if it doesn't exist, None if unknown."""
    try:
        r = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10)
        return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def alive(pid):
    """Is a process with this PID running (and not a zombie we started)?"""
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # another user's process: we start ours as this user, so it isn't one of ours
        return False
    try:  # a finished child we started is a zombie until reaped; treat it as gone
        return os.waitpid(pid, os.WNOHANG) == (0, 0)
    except ChildProcessError:
        return True


def ours(st, key):
    """Is st[key_pid] still the process this drive started? Checks it's alive, that the computer hasn't
    rebooted since (boot id), and that its command line is the expected program. Unsure: not ours, so a
    stranger is never signalled."""
    pid = st.get(key + "_pid")
    if not alive(pid):
        return False
    if not same_boot(st.get("boot_id"), boot_id()):
        return False
    cmd = proc_cmdline(pid)
    if cmd is None:  # can't tell what it is: only trust it if the boot id proved this is the same boot
        return bool(st.get("boot_id") and boot_id())
    return all(part in f" {cmd.lower()} " for part in EXPECT[key])


def stop_pid(pid, wait=12):
    """Ask nicely (SIGINT: the logger saves, ffmpeg finalizes), then force. Returns how it ended.
    Call only for a PID `ours()` vouched for."""
    if not alive(pid):
        return "already stopped"
    try:
        os.kill(pid, signal.SIGINT)
        for _ in range(wait * 4):
            time.sleep(0.25)
            if not alive(pid):
                return "stopped"
        os.kill(pid, signal.SIGTERM)
        time.sleep(1)
        if alive(pid):
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return "stopped"
    return "forced"


def stop_one(st, key, wait=12):
    """Stop st's <key> process if it's still ours; never raises (one stuck process mustn't block the rest)."""
    if not st.get(key + "_pid"):
        return None
    try:
        if not ours(st, key):
            if alive(st[key + "_pid"]):  # the PID runs, but we can't confirm it's ours: say so, don't claim "stopped"
                return (
                    f"left alone (PID {st[key + '_pid']} can't be confirmed as this drive's; if it is, stop it by hand)"
                )
            return "already stopped"
        return stop_pid(st[key + "_pid"], wait=wait)
    except OSError as ex:
        return f"couldn't stop ({ex})"


def free_stem(folders, now, base=None, taken=None):
    """<date>_test_drive_<HHMM> (or `base`), plus _2, _3 ... if any of `folders` already has a file or folder of that
    drive (a restart in the same minute, or a clock that is wrong, must never lead to two drives with one name).
    taken(stem): also passed over when it says so."""
    base = base or f"{now:%Y-%m-%d}_test_drive_{now:%H%M}"
    n = 1
    exts = (".csv", "_obd.out", "_watch.txt", "_watch.err", ".summary.txt", "_memo.mka", "_mic.out", "_start.json")
    exts = ("", *exts, "_car.json")
    while True:
        stem = base + (f"_{n}" if n > 1 else "")
        if not any((Path(folder) / f"{stem}{ext}").exists() for folder in folders for ext in exts) and not (
            taken and taken(stem)
        ):
            return stem
        n += 1


def tail_text(p, chars=1200):
    try:
        lines = Path(p).read_text(encoding="utf-8", errors="replace").replace("\r", "\n").splitlines()
        return "\n".join(ln for ln in lines if ln.strip())[-chars:]
    except OSError:
        return ""


def alerts_in(p):
    """What the watcher warned of. The line that asks which car it is isn't a warning, and it may be answered since:
    `car_question` says what is asked now."""
    try:
        return [
            ln
            for ln in Path(p).read_text(encoding="utf-8", errors="replace").splitlines()
            if ln.startswith(("ALERT ", "WATCH ")) and drive_watch.CAR_UNKNOWN not in ln
        ]
    except OSError:
        return []


# ---------------------------------------------------------------------------- checks
def clock_note():
    """Linux (e.g. a Pi with no RTC): warn if the clock never synced. Log and memo share the clock, so
    alignment is still right; only the dates/times in reports would be off."""
    if not IS_LINUX or not shutil.which("timedatectl"):
        return None
    r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True)
    if r.stdout.strip() == "yes":
        return None
    return (
        "clock not synced to the internet yet (no hotspot at boot?): log times may be wrong. "
        "Voice notes still line up; turn the hotspot on to fix the times."
    )


# ---------------------------------------------------------------------------- mic
def ffmpeg():
    ff = shutil.which("ffmpeg")
    if not ff:
        raise UsageError("no_ffmpeg", "Recording the mic needs ffmpeg, and it isn't installed.", FFMPEG_FIX)
    return ff


def mic_argv(device, out):
    """macOS: an AVFoundation audio index (default 0). Linux: an ALSA device (default "default"; a USB mic on a Pi is
    usually plughw:<card>,0, see `autodiag drive mics`)."""
    src = ["-f", "avfoundation", "-i", f":{device or '0'}"] if IS_MAC else ["-f", "alsa", "-i", device or "default"]
    return [
        ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        *src,
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-f",
        "matroska",
        "-y",
        str(out),
    ]


def list_mics():
    """[(the --mic value, its name)] for this computer's microphones."""
    if IS_LINUX and shutil.which("arecord"):
        r = subprocess.run(["arecord", "-l"], capture_output=True, text=True)
        out = []
        for m in re.finditer(r"card (\d+): [^\[]*\[([^\]]*)\], device (\d+): [^\[]*\[([^\]]*)\]", r.stdout):
            out.append((f"plughw:{m.group(1)},{m.group(3)}", f"{m.group(2)}: {m.group(4)}"))
        return out or [("default", "ALSA default capture device")]
    ff = ffmpeg()
    if IS_MAC:
        r = subprocess.run(
            [ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
        )
        txt = r.stderr.split("audio devices:")[-1]
        return [(m.group(1), m.group(2).strip()) for m in re.finditer(r"\[(\d+)\] (.+)", txt)]
    return [("default", "ALSA default capture device")]


# ---------------------------------------------------------------------------- state
def read_state(path):
    """The drive state in `path`, or None if there is none. A file that won't read is a DataError naming the fix,
    never "no drive": a drive may still be running, and a second logger must not start."""
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as ex:
        st = ex
    if isinstance(st, dict):
        for k in KEYS:
            pid = st.get(k + "_pid")
            if pid and not (type(pid) is int and 0 < pid < 2**31):
                st = ValueError(f"{k}_pid is no process number")
                break
    if not isinstance(st, dict):
        raise DataError(
            "bad_drive_state",
            f"{path} can't be read ({st if isinstance(st, Exception) else 'not a JSON object'}), so whether a drive is "
            "running is unknown.",
            "Stop any drive processes still running (`autodiag log`, `autodiag.drive.watch`, its ffmpeg), "
            f"then delete {path} and retry.",
        )
    return st


def find(home, live=None):
    """(path, state) of the drive to act on: the running one, else the last one (state None: no drive yet).

    A drive that autodiag 0.6 or older started has its state in its car's logs/. It counts only while it runs, so it
    works until it ends; after that those files are never used again. One that won't read is passed over: the adapter
    lock still keeps a second logger off. live(state): is that drive running (default: any of its processes)."""
    live = live or is_live
    path = state_path(home)
    st = _with_logger(home, read_state(path))
    if st and live(st):
        return path, st
    for vdir in car_folders(home):
        old = old_path(vdir)
        try:
            was = read_state(old)
            if was and isinstance(was.get("log"), str) and live(was):
                return old, was
        except (DataError, OSError, TypeError, ValueError, OverflowError):  # no drive to be found there
            continue
    return path, st


def _with_logger(home, st):
    """`st` with the logger's pid when the start was killed before saving it: the adapter lock names who has the
    adapter, and that process counts only when it writes this drive's log."""
    if not st or st.get("stopped") or "log_pid" in st or not isinstance(st.get("log"), str):
        return st
    with contextlib.suppress(OSError, ValueError):
        pid = int(home_mod.adapter_lock_path(Path(home)).read_text(encoding="utf-8"))
        if pid > 0 and st["log"] in (proc_cmdline(pid) or ""):
            return {**st, "log_pid": pid}
    return st


def load(home):
    return find(home)[1]


def old_files(home, name):
    """{path in the data home: a hash of what it says} of each file `name` autodiag 0.6 left in a car's logs/, the last
    written first. Saved with a new state, it tells later whether 0.6 has written one since (`old_changed`). File times
    can't: a Pi with no battery clock can be hours off, and a copy gets a new one."""
    found = {}
    for vdir in car_folders(home):
        path = old_path(vdir, name)
        with contextlib.suppress(OSError):
            text = hashlib.sha256(path.read_bytes()).hexdigest()
            found[path.relative_to(home).as_posix()] = (path.stat().st_mtime_ns, text)
    return {rel: text for rel, (_, text) in sorted(found.items(), key=lambda f: f[1], reverse=True)}


def old_changed(home, name, st):
    """The files `name` that autodiag 0.6 wrote since the state `st` was saved (None: every one of them). One in a
    folder renamed or copied since says the same, so it isn't new."""
    seen = (st or {}).get("old_files")
    seen = list(seen.values()) if isinstance(seen, dict) else []
    return [Path(home) / rel for rel, text in old_files(home, name).items() if text not in seen]


def old_watchers(home):
    """The state files of 0.6 key-on watchers that may be running: written in this boot, and not the way the new
    watcher found them when it last started. After the update a 0.6 one runs until its service restarts."""

    def read(path):
        with contextlib.suppress(OSError, ValueError):
            st = json.loads(path.read_text(encoding="utf-8"))
            return st if isinstance(st, dict) else None

    changed = old_changed(home, WATCHER_STATE, read(Path(home) / WATCHER_STATE))
    return [p for p in changed if (st := read(p)) and same_boot(st.get("boot_id"), boot_id())]


def _unfinished(home, last):
    """(path, state) of a drive autodiag 0.6 started after the drive `last`, that ended by itself with no `drive stop`;
    None if there is none."""
    for path in old_changed(home, STATE, last):
        with contextlib.suppress(DataError):
            st = read_state(path)
            text = st and all(isinstance(st.get(k), str) for k in ("log", "started"))
            if text and any(st.get(k + "_pid") for k in KEYS) and not st.get("stopped"):
                return path, st
    return None


def save(home, st):
    write_state(state_path(home), {**st, "old_files": old_files(home, STATE)})


def write_state(path, st):
    """Atomically: a temp file then os.replace, so a crash or power cut mid-write leaves the last whole state."""
    tmp = path.with_name("." + path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps(st, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def running(st):
    return {k: ours(st, k) for k in KEYS if st.get(k + "_pid")}


def is_live(st):
    return any(ours(st, k) for k in KEYS)


def _new_state_path(home, vdir):
    """Where the watcher of this car looks for a new drive's state: the data home. The one exception is a car whose 0.6
    key-on watcher still runs after the update (it runs its old code until its service restarts): it looks in the car's
    logs/. Not finding it there, it would never stop one it asked for, and would start another after one stopped by
    hand."""
    return old_path(vdir) if old_path(vdir, WATCHER_STATE) in old_watchers(home) else state_path(home)


def _save_new(home, st):
    """Save a new drive's state in the data home, with a copy for each 0.6 watcher that may still run
    (`_new_state_path`). It only reads the copy, to see that the drive runs and where its log is. The copy goes first,
    so that the state knows it (`old_files`) and `_unfinished` never takes it for a drive 0.6 began."""
    for path in {_new_state_path(home, vdir) for vdir in car_folders(home)} - {state_path(home)}:
        with contextlib.suppress(OSError):  # the drive runs all the same
            write_state(path, st)
    save(home, st)


def _none_runs(home):
    st = load(home)
    if st and is_live(st):
        raise UsageError(
            "drive_running",
            f"A drive is already running (started {st.get('started')}, log {st.get('log')}).",
            "Run `autodiag drive status` to see it, or `autodiag drive stop` to end it first.",
        )


def start(
    home,
    typed=None,
    *,
    port=None,
    mic=None,
    hours=4.0,
    watch=True,
    evap=False,
    enhanced=False,
    drive_cue=None,
    ready_cue=True,
    trigger=None,
    trigger_at=None,
    trigger_note=None,
):
    """Start the logger, the watcher (unless watch=False) and with mic (a device, "" for the default) the
    recording, in a folder of its own in unfiled/. typed: the folder of the car the user named for this drive; the VIN
    decides otherwise, and `stop` files it. With a trigger it is a 0.6 watcher's setting, not the user's word.
    Prints progress; returns the state it saved (`find`). mic=None: no recording."""
    home = Path(home).absolute()  # its log's path is read from other folders too
    typed = Path(typed).absolute() if typed else None
    _none_runs(home)
    if mic is not None:
        ffmpeg()  # before anything starts: a missing ffmpeg must not leave a logger running
    now = dt.datetime.now()
    name = f"test_drive_{now:%H%M}"  # "drive" in the test name: the logger reads speed + throttle every row
    with contextlib.ExitStack() as starting:  # until the state names the logger: no second start, and nothing filed
        ours_to_clean = starting.enter_context(unfiled.filing_lock(home))
        _none_runs(home)  # one that began while this one waited
        if ours_to_clean:
            unfiled.drop_failed(home)
        folder = unfiled.create(home, now, None if trigger else typed)
        starting.enter_context(unfiled.using(folder))
        stem = folder / "logs" / folder.name
        csv_path = Path(str(stem) + ".csv")
        st = {
            "started": now.strftime("%Y-%m-%d %H:%M:%S"),
            "start_hms": now.strftime("%H:%M:%S"),
            "log": str(csv_path),
            "out": str(stem) + "_obd.out",
            "start_json": str(stem) + "_start.json",
            "boot_id": boot_id(),
        }
        reason = trigger or "manual"
        st["trigger"] = {
            "reason": reason,
            "at": trigger_at or st["started"],
            "note": trigger_note or ("started by hand" if reason == "manual" else reason),
        }
        # the drive's own record of why/when it started (.drive.json is replaced by the next drive)
        # two clocks: logging starts now; the drive clock starts at the first sustained movement
        rec = {
            **st["trigger"],
            "started": st["started"],
            "logging_started": st["started"],
            "log": csv_path.relative_to(folder).as_posix(),
            "drive_clock": DRIVE_CLOCK_RULE,
            "first_moving_wall": None,
        }
        Path(st["start_json"]).write_text(json.dumps(rec, indent=2), encoding="utf-8")
        # --out: the logger writes exactly the file the watcher, status and stop read (it never renames it)
        argv = [*AUTODIAG, "log", name, str(int(hours * 3600)), "--out", str(csv_path)]
        argv += ["--port", port] if port else []
        argv += ["--enhanced"] if enhanced else []
        _save_new(home, st)  # before the logger runs: killed right after, its drive is still known (`_with_logger`)
        st["log_pid"] = spawn(argv, st["out"], folder)
        _save_new(home, st)  # after each start, so `drive stop` finds whatever is running if a later start fails
    if watch:
        st["watch"] = str(stem) + "_watch.txt"
        st["summary"] = str(drive_watch.summary_path(csv_path))
        argv = [*WATCHER, str(csv_path), "--speak", "--every", str(SUMMARY_EVERY_S), "--summary", st["summary"]]
        argv += ["--evap"] if evap else []
        argv += ["--drive-cue", f"{drive_cue:g}"] if drive_cue else []
        argv += ["--no-ready-cue"] if not ready_cue else []
        # only the agent stream on stdout: the watcher's notes and any traceback go to their own file
        st["watch_err"] = str(stem) + "_watch.err"
        st["watch_pid"] = spawn(argv, st["watch"], folder, err_path=st["watch_err"])
        _save_new(home, st)
    if mic is not None:
        st["memo"] = str(stem) + "_memo.mka"
        st["mic_out"] = str(stem) + "_mic.out"
        st["mic_pid"] = spawn(mic_argv(mic, st["memo"]), st["mic_out"], folder)
        st["start_hms"] = dt.datetime.now().strftime("%H:%M:%S")  # recording starts about now
        # when the recording started, kept with the drive: lining voice notes up with the log needs it
        rec["recording_started"] = st["start_hms"]
        Path(st["start_json"]).write_text(json.dumps(rec, indent=2), encoding="utf-8")
    _save_new(home, st)

    # confirm things actually came up
    print(f"Starting drive {st['started']} ...")
    ok_log = False
    for _ in range(START_WAIT_S):
        time.sleep(1)
        if csv_path.exists() and csv_path.stat().st_size > 200:
            ok_log = True
            break
        if not alive(st["log_pid"]):
            break
    st["mic_ok"] = mic is None or alive(st.get("mic_pid"))
    if ok_log:
        print(f"  Logger running: {csv_path}")
    if st.get("watch"):
        print(f"  Spoken alerts on: {st['watch']} (summaries in {st['summary']})")
    if mic is not None:
        if st["mic_ok"]:
            print(f'  Recording: {st["memo"]} (talk normally: "idle", "hard accelerate", "clunk over that bump")')
        else:
            print(f"  Mic recording failed: {tail_text(str(stem) + '_mic.out')} (see `autodiag drive mics`)")
            say_cue("Microphone problem.")
    note = clock_note()
    if note:
        print("  " + note)
    if not ok_log:  # don't leave a watcher saying "data stopped" or a mic recording nothing useful
        exited = not alive(st["log_pid"])
        for k in ("watch", "mic", "log"):
            stop_one(st, k, wait=3)
            st.pop(k + "_pid", None)
        st["stopped"] = "start failed"
        if st.get("memo") and not unfiled.rows(csv_path):  # it only heard this start fail
            Path(st["memo"]).unlink(missing_ok=True)
        _save_new(home, st)
        say_cue("Logger problem. Check the adapter.")
        raise AdapterError(
            "logger_failed",
            f"The logger isn't writing{' (it exited)' if exited else ''}; nothing is running now. Its output: "
            + (tail_text(st["out"], 400) or "none"),
            "Check the adapter is plugged in and the key is on (`autodiag probe`), then `autodiag drive start` again.",
        )
    print("Stop after parking: autodiag drive stop")
    _save_new(home, st)
    if not st["mic_ok"]:  # the drive runs, but say so with an error: the exit code alone must not read "recording"
        raise UsageError(
            "mic_failed",
            f"The drive is logging to {csv_path}, but the mic recording failed: "
            + (tail_text(str(stem) + "_mic.out", 400) or "ffmpeg exited"),
            "`autodiag drive status` shows the running drive. Find the device with `autodiag drive mics`, then "
            "`autodiag drive stop` and `autodiag drive start --mic <DEVICE>`; or carry on without the recording.",
        )
    return st


def csv_stats(path):
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    if len(lines) < 2:
        return {"rows": 0}
    hdr = lines[0].split(",")
    first, last = lines[1].split(","), lines[-1].split(",")

    def g(row, k):
        return row[hdr.index(k)] if k in hdr and hdr.index(k) < len(row) else ""

    return {
        "rows": len(lines) - 1,
        "from": g(first, "wall"),
        "to": g(last, "wall"),
        "last": newest_row(hdr, [ln.split(",") for ln in lines[-40:] if ln != lines[0]]),
    }


def start_json(st):
    p = st.get("start_json")
    if p:
        return Path(p)
    log = str(st.get("log") or "")
    return Path(log[:-4] + "_start.json") if log.endswith(".csv") else None


def drive_clock_of(st, wrote=None):
    """(the drive clock dict, its line for the driver). Once the car has moved, when it first moved goes into
    <stem>_start.json (added to the `wrote` list when it changed). Never raises: a summary line must not break
    status or stop."""
    try:
        p = start_json(st)
        rec = json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else None
        c = drive_clock.clock(st["log"])
        if c and c["moved"] and rec is not None:
            new = {**rec, **drive_clock.record(c)}
            new.setdefault("drive_clock", DRIVE_CLOCK_RULE)
            if new != rec:  # only when a value changed: `status` is run often
                p.write_text(json.dumps(new, indent=2), encoding="utf-8")
                if wrote is not None:
                    wrote.append(str(p))
        return c, (drive_clock.describe(c) if c else None)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, None


def clock_data(c, line):
    if not c:
        return None
    return {"moved": c["moved"], **drive_clock.record(c), "line": line}


def trigger_line(st):
    t = st.get("trigger")
    return f"Why it started: {t['note']} ({t['reason']}, {t['at']})" if t else None


def _cap(line):
    return f"{line[0].upper()}{line[1:]}"


def status(home, wrote=None):
    """What's running, the drive clock, the latest log row and the last alerts. Prints; returns the details.
    wrote: a list the files it changed are added to."""
    st = load(home)
    if not st:
        print("No drive started yet.")
        _say_others(home, None)
        return {"state": "none"}
    run = running(st)
    d = {"started": st.get("started"), "trigger": st.get("trigger"), "log": st.get("log"), "running": run}
    car, held = unfiled.about(home, st.get("log"))
    d.update(car)
    if st.get("stopped") and not any(run.values()):
        print(f"Last drive {st['started']}: stopped ({st['stopped']}). Nothing running.")
        _say_car(home, d, held)
        return {"state": "stopped", "stopped": st["stopped"], **d}
    trig = trigger_line(st)
    if trig:
        print(trig)
    print(
        f"Drive started {st['started']}: logger {'running' if run.get('log') else 'stopped'}"
        + (f", alerts {'on' if run['watch'] else 'off'}" if "watch" in run else "")
        + (f", mic {'recording' if run['mic'] else 'stopped'}" if "mic" in run else "")
    )
    _say_car(home, d, held)
    s = csv_stats(st["log"])
    d.update(state="running" if any(run.values()) else "not running", rows=(s or {}).get("rows", 0))
    if s and s["rows"]:
        last = s["last"]
        mph = f"{float(last['speed_kph']) * 0.621371:.0f} mph" if last.get("speed_kph") not in (None, "") else "? mph"

        def v(k):
            return last.get(k) or "?"

        print(
            f"  {s['rows']} rows {s['from']}-{s['to']}; latest: {mph}, rpm {v('rpm')}, "
            f"coolant {v('coolant_C')} °C, {v('module_V')} V"
        )
        d.update(rows_from=s["from"], rows_to=s["to"], latest=last)
        c, line = drive_clock_of(st, wrote)
        if line:
            print(f"  {_cap(line)}")
        d["clock"] = clock_data(c, line)
    if st.get("watch"):
        alerts = alerts_in(st["watch"])
        print("  Alerts: " + ("; ".join(alerts[-3:]) if alerts else "none"))
        d["alerts"] = alerts
        d["watch"], d["summary"] = st["watch"], st.get("summary")
    return d


def _say_car(home, d, held):
    """Which car the drive is of, or what the user is asked, and where its files are."""
    if d["log"] and Path(d["log"]).parent.exists():
        print(f"  Log: {d['log']}")
    if held is None:
        print(f"  Car: {d['car']}" if d["car"] else "  Car: not known")
    elif unfiled.unread(held) and any(d["running"].values()):
        print("  Car: its VIN hasn't been read yet")
    elif d["car"] and any(d["running"].values()):
        print(f"  Car: {d['car']}. The drive is filed there when it ends.")
    elif d["car"]:
        blocked = next((w for w in unfiled.waiting(home) if w.name == held.name), None)
        print(f"  Car: {d['car']}. " + (blocked.problem if blocked else "`autodiag car file` files the drive there."))
    elif not any(d["running"].values()) and unfiled.empty(held.folder):
        print("  Nothing was logged, so there is nothing to file.")
    else:
        for line in unfiled.question(home, held):
            print(f"  {line}")
    _say_others(home, held)


def _say_others(home, held):
    others = [w.name for w in unfiled.waiting(home) if not held or w.name != held.name]
    if others:
        print(f"  Also waiting for you: {', '.join(others)}. Run `autodiag car file` to see why.")


def _file(home, d, busy, wrote):
    """File the drive that was just stopped under its car, or say what the user is asked. Returns the details, with
    each path where the file is now. wrote: gets every file it moved or made."""
    held, name, got = unfiled.held_folder(home, d["log"]), Path(d["log"]).stem, None
    moving, to = unfiled.moving(home, d["log"])  # a 0.6 drive the user moved to another car while it ran
    if held and unfiled.empty(held):
        print("  Nothing was logged, so there is nothing to file.")
    elif held:
        try:
            got = unfiled.file_drive(home, held.name, busy)
        except (UserError, OSError) as ex:  # the drive is stopped and its files are whole: the next command files it
            got = unfiled.Outcome(name, "stuck", problem=f"The drive isn't filed yet: {getattr(ex, 'cause', ex)}")
        if got.state == "filed":
            d = unfiled.moved_paths(d, held, got.folder)
    try:
        left = unfiled.sweep(home)  # drives a power cut left behind
    except (UserError, OSError):
        left = []
    if got and got.state != "filed":  # said once
        left = [o for o in left if o.drive != name or o.state == "filed"]
    own = next((o for o in left if to and o.drive == name and o.state == "filed" and o.folder == to), None)
    if own:
        d = unfiled.moved_paths(d, Path(d["log"]).parent.parent, to)
    waits = got.state != "filed" if got else moving and not own
    d = {**d, **unfiled.about(home, d["log"])[0], "waiting": waits}
    for o in ([got] if got else []) + left:
        wrote += o.files
        for line in unfiled.outcome_lines(home, o):
            print(f"  {line}")
    for o in left:
        if o is not own and o.state == "filed" and (wrong := notes.finish(o.folder, o.drive, wrote)):
            print(f"  {wrong}")
    return d


def stop(home, wrote=None):
    """Stop the mic, the logger and the watcher; say "Drive stopped." (and that it isn't known which car it was, when
    it isn't); summarize. Prints; returns the details.
    A drive already stopped: says no drive is running, returns what `status` returns for it, and files it if the stop
    was cut short before that. wrote: a list the files it moved or made are added to."""
    wrote = [] if wrote is None else wrote
    path, st = find(home)
    if not st or st.get("stopped") and not any(st.get(k + "_pid") for k in KEYS):
        path, st = _unfinished(home, st) or (path, st)
    if not st:
        raise UsageError("no_drive", "No drive was started.", "Start one with `autodiag drive start`.")
    held = unfiled.held_folder(home, st.get("log"))
    with unfiled.using(held) as busy:  # the watcher mustn't file it halfway
        if held:  # another `drive stop` or the watcher may have had it just now
            path, st = _as_it_is_now(home, st)
        return _stopped_before(home, st, busy, wrote) if _has_stopped(st) else _end(home, path, st, busy, wrote)


def _has_stopped(st):
    return bool(st.get("stopped")) and not any(st.get(k + "_pid") for k in KEYS)


def _as_it_is_now(home, st):
    """(path, state) of the drive `st` read again: another command may have stopped and filed it since."""
    path, now = find(home)
    if now and Path(str(now.get("log"))).name == Path(st["log"]).name:
        return path, now
    return path, {**st, "stopped": "by another command", **{k + "_pid": None for k in KEYS}}  # a newer one runs


def _stopped_before(home, st, busy, wrote):
    """`stop`, for a drive that was stopped already: nothing to do, unless it still has to be filed."""
    print(f"No drive is running. The last one, started {st['started']}, stopped ({st['stopped']}).")
    d = {"started": st.get("started"), "trigger": st.get("trigger"), "log": st.get("log"), "running": {}}
    d.update(unfiled.about(home, st.get("log"))[0])
    held = unfiled.held_folder(home, st.get("log"))
    if held and held.is_dir() and not unfiled.empty(held) or unfiled.moving(home, st.get("log"))[0]:
        d = _file(home, d, busy, wrote)
        log = Path(d["log"])
        if not d["waiting"] and (wrong := notes.finish(log.parent.parent, log.stem, wrote)):
            print(f"  {wrong}")
    return {"state": "stopped", "stopped": st["stopped"], **d}  # the shape `status` gives a stopped drive


def _end(home, path, st, busy, wrote):
    """`stop`, for a drive that is there. busy: the drive's lock (unfiled.using)."""
    res = {}
    try:
        for k in ("mic", "log", "watch"):  # mic first so the recording doesn't outlast the log by much
            r = stop_one(st, k)
            if r:
                res[k] = r
    finally:  # always record the stop, so a stale state file can't block `drive start`
        if not busy.held and unfiled.held_folder(home, st.get("log")):  # a slow `drive stop` beside this one
            path, st = _as_it_is_now(home, st)
        done = _has_stopped(st)
        if not done:
            if not st.get("stopped"):
                st["stopped"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for k in KEYS:
                st.pop(k + "_pid", None)
            if path != state_path(home):  # so `status` knows the drive the 0.6 autodiag started as the last one
                save(home, st)  # first: cut short after this, the next `drive stop` carries on
            write_state(path, st)
            if path != state_path(home):
                save(home, st)  # and what the old file says now
    if done:
        return _stopped_before(home, st, busy, wrote)
    unknown = unfiled.nobody_knows(home, st["log"])
    say_cue("Drive stopped. I don't know which car it was." if unknown else "Drive stopped.")
    held = unfiled.held_folder(home, st["log"])

    def shown(path):  # its files are about to move: where they are comes last
        return Path(path).name if held else path

    s = csv_stats(st["log"]) or {"rows": 0}
    print(f"Drive {st['started']} stopped: " + (", ".join(f"{k} {v}" for k, v in res.items()) or "nothing running"))
    print(f"  Log {shown(st['log'])}: {s['rows']} rows" + (f", {s['from']}-{s['to']}" if s.get("rows") else ""))
    d = {
        "started": st["started"],
        "stopped_at": st["stopped"],
        "processes": res,
        "log": st["log"],
        "rows": s["rows"],
        "trigger": st.get("trigger"),
        "start_json": str(start_json(st) or "") or None,
        "out": st.get("out"),
        "mic_out": st.get("mic_out"),
    }
    if s.get("rows"):
        c, line = drive_clock_of(st)
        if line:
            print(f"  {_cap(line)}")
        d["clock"] = clock_data(c, line)
    if trigger_line(st):
        print("  " + trigger_line(st))
    if st.get("watch"):
        alerts = alerts_in(st["watch"])
        print(f"  Alerts during the drive: {len(alerts)}" + "".join(f"\n    {ln}" for ln in alerts[-10:]))
        d["alerts"] = alerts
        d["watch"], d["summary"], d["watch_err"] = st["watch"], st.get("summary"), st.get("watch_err")
    caps = capture.finish_open(st["log"])  # a logger that was killed leaves one "collecting": cut it short
    if caps:
        print(f"  Captures: {len(caps)}" + "".join(f"\n    {capture.describe(r)}: {shown(p)}" for p, r in caps))
    d["captures"] = [str(p) for p, _ in caps]
    off = capture.read_codes_off(st["log"])
    if off:
        print(
            f"  Captures stopped: {off.get('line')}. Codes that set after that weren't captured: run "
            "`autodiag scan` to see them."
        )
    d["codes_off"] = off
    memo = st.get("memo")
    if memo:
        kept = Path(memo).exists() and Path(memo).stat().st_size > 4096
        print(f"  Recording {shown(memo)}: {'kept' if kept else 'empty or missing'}")
        d["memo"] = memo if kept else None
        d["recording_started"] = st.get("start_hms")
    d = _file(home, d, busy, wrote)
    if held and Path(d["log"]).exists():
        print(f"  Its log is {d['log']}")
    return d


def files_of(st_or_details):
    """The drive's files that exist, for a result's `files` (stop lists them all, written by the drive's children
    or by stop itself; the caller adds .drive.json)."""
    keys = ("log", "watch", "watch_err", "summary", "memo", "start_json", "out", "mic_out")
    files = [str(st_or_details[k]) for k in keys if st_or_details.get(k) and Path(st_or_details[k]).exists()]
    return files + [str(p) for p in st_or_details.get("captures") or []]
