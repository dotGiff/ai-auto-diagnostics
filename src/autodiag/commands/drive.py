"""`autodiag drive`: one command to start and stop a logged drive: the logger, spoken alerts and an optional cabin
recording, in the background.

  autodiag drive start [--mic [DEVICE]] [--hours 4] [--no-watch] [--evap] [--enhanced] [--drive-cue MIN]
                       [--no-ready-cue] [--trigger REASON --trigger-at "YYYY-MM-DD HH:MM:SS" --trigger-note TEXT]
  autodiag drive status
  autodiag drive stop [--no-notes] [--apply] [--model base.en|small.en]
  autodiag drive mics                      # list microphones for --mic
  autodiag drive auto run|status           # the key-on watcher: starts and stops drives by itself
  autodiag drive auto settings [KEY=VALUE ...]
  autodiag drive notes run AUDIO [--start HH:MM:SS] [--log CSV] [--apply]   # transcribe + analyze
  autodiag drive notes transcribe AUDIO --out CSV [--start HH:MM:SS]
  autodiag drive notes analyze --notes CSV [--log CSV] [--align auto|none] [--apply]
  autodiag drive notes pending             # undecided readings, each with a ready `decide` command
  autodiag drive notes decide --at HH:MM:SS --check ID --as warn|ok|neutral --quote "their words"
                              [--reason TEXT] [--supersede WHY]

start  Checks an adapter port exists, then starts in the background (so they keep running if the terminal or SSH
       session drops):
         - the logger (`autodiag log`): logs/<date>_test_drive_<HHMM>.csv, speed and throttle every row, new-code
           captures (_2, _3 ... on a same-minute restart, so no earlier drive is ever overwritten)
         - the drive watcher with spoken alerts ("Engine overheating, 110 degrees. Pull over safely."), plus
           "Logging" once data is flowing. ALERT, WATCH and CUE lines go to logs/<drive>_watch.txt (the stream an
           agent follows), with one WATCH line, never spoken, when it isn't sure which car it is; the 5-minute SUMMARY
           lines go only to logs/<drive>.summary.txt
         - with --mic: the cabin mic: logs/<drive>_memo.mka (Matroska audio: still readable if power is cut
           mid-drive). Narrate as you drive. Needs ffmpeg; macOS asks for microphone permission the first time.
           If the recording fails the drive still logs, and start exits 2 with error mic_failed.
       Which car it is: the logger reads the car's VIN before the first row, for at most 5 s, and logs either way. The
       drive's files are in unfiled/<drive>/ in the data home until it ends; then it is filed under the saved car with
       that VIN. When that isn't sure, it waits there and `autodiag car file` takes your answer. --vehicle NAME says
       which car it is, for one that gives no VIN or has none on file; the default vehicle setting is not used here.
       If the adapter goes into another car during the log, the log ends.
       --enhanced: the logger also reads the make profile's enhanced values (`autodiag log --enhanced`).
       --drive-cue MIN: the watcher says once "MIN minutes driven. Park when safe."
       --no-ready-cue: the watcher doesn't say "Drive when ready" (for a tool that gives its own prompts).
       Waits up to 40 s for the first rows, then returns; nobody needs to touch the computer until you park.
       Why and when it started goes in logs/<drive>_start.json: --trigger (key_on, engine_running, ...) for a
       drive started by a key-on watcher; without it the drive is "manual". Logging can start before the drive (at
       key on, or parked at idle) and run on after parking: drive time runs from the first sustained movement
       (speed above 0 for 20 s) to the last (traffic stops count; stops over 3 min and parked idle don't), and
       `status` and `stop` report it with moving time and logging time apart, and add those to <drive>_start.json.
stop   Stops all three cleanly (the logger saves its file), says "Drive stopped" (and, when it is so, that it isn't
       known which car it was), and summarizes: drive clock,
       alerts, and any captures (logs/<drive>_capture_*.json, saved when a new engine code appeared). Then it files
       the drive under its car, or says what to answer when the car isn't sure. A recording is
       kept as it is, then transcribed and lined up with the log (`notes run`, with the recording's own start
       time): --apply also saves the remarks into scorecard.json, --model picks the speech model, --no-notes skips
       it. Without the voice extra the drive still stops, and the result's notes say how to install it.
       `stop` with no drive started is error no_drive (exit 2, a usage error: start one first). `stop` again after
       a drive stopped says no drive is running (details state "stopped", exit 0) and changes nothing, except that
       it files a drive whose stop was cut short before that.
       With --json, `status` and `stop` give `car_question` in `details` while a drive's car isn't sure: the question,
       the saved cars that fit and the command that answers. Ask the user once the car is parked.
status What's running, drive (moving) time since the car first moved (logging time apart), the latest log row and
       the last alerts. One adapter means one drive at a time, so `status` and `stop` need no --vehicle: they are about
       the running drive, or the last one, whichever car it is on.
mics   The microphones this computer has, as the value to pass to --mic.
auto   The key-on watcher (what the Pi service runs). `run` polls the battery voltage at the OBD port while parked
       (the port opened, ATRV read, the port closed again, every 5 s, so a scan can take it between polls), starts
       `drive start --trigger REASON` when the car turns on (key_on, engine_running, booted_running, car_on), and
       `drive stop` after it is switched off; it logs to auto_drive.log and keeps its memory in .auto_drive.json,
       both in the data home. It takes no car: it follows the adapter, and each drive is filed under the car
       whose VIN it read. `status` shows what it is doing, the possible drives it held back and
       why, and advice. `settings` shows the thresholds, or changes them ([drive.auto] in config.toml; see
       docs/data-format.md).
       The only request it sends the car is 0100, through the read-only guard, at most a few times an hour with the
       key off (the caps in [drive.auto]).
notes  Voice notes from a recording (the cabin mic's, or a phone's voice memo): `transcribe` writes each remark with
       its wall-clock time; `analyze` lines them up with the drive log (by up to 120 s, from events the data can
       see), checks each spoken event against the data, and writes reports/<date>_drive-notes.md and
       <log>_annotated.csv. --apply saves the remarks into scorecard.json with a suggested reading per check; words
       never set a check by themselves. `pending` lists the undecided readings; `decide` records one (the remark
       at --at, quoting its own words) and settles the check. Transcribing needs the voice extra
       (pip install 'ai-auto-diagnostics[voice]') and ffmpeg; analyze, pending and decide don't.

Settings ([drive] in config.toml, each with an AUTODIAG_* env var): `mic` (the device --mic records when given no
DEVICE: a macOS AVFoundation audio index, default 0, or a Linux ALSA device, default "default"; a USB mic on a Pi is
usually plughw:<card>,0), `hours` (how long the logger runs at most, default 4), `cue_minutes` (the --drive-cue
default; unset: no cue).

Read-only with respect to the car: only the logger and the key-on watcher talk to the adapter, through the
read-only guard, and they only read. Nothing is sent anywhere; speech is transcribed on this computer.
"""

from __future__ import annotations

import argparse
import math

from autodiag import config, home, pi_update
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.ports import find_ports, no_port_help
from autodiag.commands import _drive_auto, _drive_notes
from autodiag.commands._common import add_vehicle_argument, live_output, text_of, vehicle_dir
from autodiag.contract import AdapterError, Command, ExitCode, Result, UsageError, UserError
from autodiag.drive import control, unfiled

ACTIONS = ("start", "stop", "status", "mics", "auto", "notes")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="start, stop, status, mics (list microphones), auto (the key-on watcher), or notes (voice notes)",
    )
    parser.add_argument(
        "args",
        nargs="*",
        metavar="ARG",
        help="auto: run, status, or settings [KEY=VALUE ...]; notes: run AUDIO, transcribe AUDIO, analyze, pending, "
        "or decide",
    )
    parser.add_argument(
        "--mic",
        nargs="?",
        const="",
        default=None,
        metavar="DEVICE",
        help="start: also record the cabin mic (default device: [drive] mic in config.toml; see `drive mics`)",
    )
    parser.add_argument("--hours", type=float, help="start: log at most this long (default: [drive] hours, 4)")
    parser.add_argument("--no-watch", action="store_true", help="start: no watcher and no spoken alerts")
    parser.add_argument("--evap", action="store_true", help="start: also warn when fuel leaves 25-75%%")
    parser.add_argument("--enhanced", action="store_true", help="start: also log the make profile's enhanced values")
    parser.add_argument(
        "--drive-cue",
        type=float,
        metavar="MIN",
        help='start: say once "MIN minutes driven. Park when safe." (default: [drive] cue_minutes)',
    )
    parser.add_argument("--no-ready-cue", action="store_true", help='start: don\'t say "Drive when ready"')
    parser.add_argument("--trigger", help="start: why it started (key_on, engine_running, booted_running, car_on)")
    parser.add_argument("--trigger-at", metavar="TIME", help="start: when the trigger happened, YYYY-MM-DD HH:MM:SS")
    parser.add_argument("--trigger-note", metavar="TEXT", help="start: the reason in words, for the report")
    add_vehicle_argument(parser)
    add_port_argument(parser)
    _drive_notes.add_arguments(parser)


def _positive(value, flag):
    if value is not None and not (value > 0 and math.isfinite(value)):
        raise UsageError("bad_number", f"{flag} must be a number above 0, got {value:g}.", f"Pass e.g. {flag} 4.")
    return value


START_ONLY = {
    "mic": "--mic",
    "hours": "--hours",
    "no_watch": "--no-watch",
    "evap": "--evap",
    "enhanced": "--enhanced",
    "drive_cue": "--drive-cue",
    "no_ready_cue": "--no-ready-cue",
    "trigger": "--trigger",
    "trigger_at": "--trigger-at",
    "trigger_note": "--trigger-note",
    "port": "--port",
}
WATCH_ONLY = ("evap", "drive_cue", "no_ready_cue")


ALSO = {"port": ("auto",)}  # START_ONLY flags another action takes too


def _check_flags(ns: argparse.Namespace) -> None:
    """A flag the action doesn't use is an error, never silently ignored."""
    _drive_notes.check_flags(ns)
    if ns.args and ns.action not in ("auto", "notes"):
        raise UsageError(
            "bad_usage", f"`drive {ns.action}` takes no extra arguments: {' '.join(ns.args)}.", "Run it without them."
        )
    given = [
        k
        for k in START_ONLY
        if getattr(ns, k) is not None and getattr(ns, k) is not False and ns.action not in ALSO.get(k, ())
    ]
    if ns.action != "start" and given:
        flag = START_ONLY[given[0]]
        raise UsageError(
            "bad_flag", f"{flag} is for `drive start`, not `drive {ns.action}`.", f"Run it without {flag}."
        )
    if ns.action == "start" and ns.no_watch and any(k in given for k in WATCH_ONLY):
        flag = START_ONLY[next(k for k in WATCH_ONLY if k in given)]
        raise UsageError(
            "bad_flag", f"{flag} is the watcher's, and --no-watch turns the watcher off.", "Drop one of the two."
        )


def _start(ns: argparse.Namespace) -> Result:
    h = home.require_home(write=True)
    typed = None  # only a car named on this command: a setting never says which car the adapter is in
    if ns.vehicle:
        try:
            typed = home.resolve_vehicle(h, ns.vehicle, listings=True)
        except UserError:
            if not ns.trigger:  # a watcher's start is never refused for the car its old service file names
                raise
    hours = _positive(config.get("drive.hours", ns.hours, h), "--hours")
    if hours * 3600 < 1:
        raise UsageError("bad_number", f"--hours {hours:g} is under a second.", "Pass e.g. --hours 4.")
    cue = _positive(config.get("drive.cue_minutes", ns.drive_cue, h), "--drive-cue")
    mic = None if ns.mic is None else (ns.mic or config.get("drive.mic", None, h) or "")
    setting, _ = port_setting(ns)
    if not find_ports(setting):
        raise AdapterError("no_adapter", "No OBD adapter port was found.", no_port_help())
    with live_output() as tee, pi_update.no_switch("The drive starts"):
        st = control.start(
            h,
            typed,
            port=ns.port,
            mic=mic,
            hours=hours,
            watch=not ns.no_watch,
            evap=ns.evap,
            enhanced=ns.enhanced,
            drive_cue=cue,
            ready_cue=not ns.no_ready_cue,
            trigger=ns.trigger,
            trigger_at=ns.trigger_at,
            trigger_note=ns.trigger_note,
        )
    keys = ("started", "log", "watch", "summary", "memo", "mic_ok", "trigger", "start_json")
    details = {k: st.get(k) for k in keys}
    details["running"] = control.running(st)
    return Result(
        data={"action": "start", "details": details},
        text=text_of(tee),
        files=[*control.files_of(st), str(control.find(h)[0])],
    )


def _run(ns: argparse.Namespace) -> Result:
    _check_flags(ns)
    if ns.action == "start":
        return _start(ns)
    if ns.action == "auto":
        return _drive_auto.run(ns)
    if ns.action == "notes":
        return _drive_notes.run(ns)
    if ns.action == "mics":
        with live_output() as tee:
            mics = control.list_mics()
            for value, name in mics:
                print(f"  --mic {value}   {name}")
            if not mics:
                print("No microphones found.")
        return Result(data={"action": "mics", "details": [{"mic": v, "name": n} for v, n in mics]}, text=text_of(tee))
    h = home.require_home(write=True)  # status too: it adds the drive clock to <drive>_start.json
    asked = vehicle_dir(ns, write=True, listings=True) if ns.vehicle else None
    path, st = control.find(h)
    vdir = unfiled.known(h, st["log"]) if control.car_folder(st or {}) else None
    wrote: list[str] = []
    with live_output() as tee:
        if asked and vdir and asked != vdir:
            print(
                f"This drive is on {home.car_name(vdir)}, not {home.car_name(asked)}: there is one adapter, so one "
                "drive at a time."
            )
        if asked and not vdir and unfiled.held_folder(h, (st or {}).get("log")):
            drive = unfiled.held_folder(h, st["log"]).name
            name = home.car_name(asked)
            print(f"To say this drive is of {name}: `{home.command('car', 'file', name, drive)}`.")
        if ns.action == "status":
            details = control.status(h, wrote)
            files = wrote
        else:
            details = control.stop(h, wrote)
            if details.get("state") == "stopped":  # stopped before: no notes run again
                files = wrote  # a drive filed only now
            else:
                files = [*control.files_of(details), *sorted({str(path), str(control.state_path(h))})]
                files += [f for f in wrote if f not in files]
                made = _drive_notes.after_stop(h, details, ns, files)
                if made:
                    details["notes"] = made
        details["car_question"] = asked_for = unfiled.open_question(h, details.get("log"))
        if ns.action == "stop" and asked_for:  # `status` names the other drives that wait itself
            said, lines = text_of(tee), unfiled.question_lines(asked_for)
            if not any(asked_for["drive"] in ln and ln in said for ln in lines):  # it's about another drive
                print("\n".join(unfiled.open_question_lines(asked_for)))
    return Result(data={"action": ns.action, "details": details}, text=text_of(tee), files=files)


COMMAND = Command(
    name="drive",
    summary="Start, stop and check a logged drive: logger, spoken alerts and an optional cabin recording.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("status", "--vehicle", "kestrel"),
    error_argv=("status", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
