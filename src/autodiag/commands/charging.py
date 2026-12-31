"""`autodiag charging`: battery and alternator. `log [secs]` logs battery volts at the OBD port (ATRV) plus RPM and
module volts several times a second (read-only, at the car; run it in the background) to logs/<date>_charging.csv; it
reads the VIN first, and again at the end when the key was off, and the log waits in unfiled/ until it is sure which
car this is. `guide` speaks the steps (key on, start, rev, loads on) while that log runs and writes the step marks
next to it. `check` judges a saved log: resting voltage, the cranking dip, charging at idle and under load, and
overcharging. See autodiag.analysis.charging and autodiag.capture.charging_log."""

from __future__ import annotations

import argparse
import contextlib
from pathlib import Path

from autodiag import home
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter, wait_for_adapter
from autodiag.analysis import charging
from autodiag.capture import charging_log
from autodiag.commands import _which
from autodiag.commands._analysis import existing, result, run_old, vehicle_dir
from autodiag.commands._common import ADAPTER_FIX, live_output, old_exits, text_of
from autodiag.contract import AdapterError, Command, ExitCode, Result, UsageError
from autodiag.drive.for_car import LOGGER_READ_S, ForCar, running_logs


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("log", "guide", "check"), help="log (at the car), guide, check (offline)")
    parser.add_argument("arg", nargs="?", help="log: seconds (default 600); check: a log.csv (default: the newest)")
    parser.add_argument("--wait", type=float, default=0, metavar="S", help="log: wait up to S s for the adapter")
    parser.add_argument("--marks", metavar="FILE", help="check: step marks (default <log>_marks.txt beside the log)")
    parser.add_argument("--log", default="logs/*charging*.csv", metavar="GLOB", help="guide: the log to follow")
    parser.add_argument(
        "--vehicle",
        metavar="NAME",
        help="the car's folder name (log: default the saved car whose VIN the car gives; guide: default whichever car "
        "is being logged; check: default [defaults] vehicle in config.toml)",
    )
    add_port_argument(parser)


def _log(ns: argparse.Namespace) -> Result:
    try:
        secs = float(ns.arg) if ns.arg else 600.0
    except ValueError:
        raise UsageError("bad_seconds", f"Seconds must be a number, got {ns.arg!r}.", "Pass e.g. 600.") from None
    if secs <= 0:
        raise UsageError("bad_seconds", f"Seconds must be above 0, got {secs:g}.", "Pass e.g. 600.")
    h, typed = _which.typed_car(ns)
    setting, lock_path = port_setting(ns)
    with ForCar(h, typed, "charging") as car:
        with live_output() as tee, old_exits("charging_log_failed", ADAPTER_FIX):
            e = wait_for_adapter(setting, lock_path, ns.wait) if ns.wait else open_adapter(setting, lock_path)
            with e:
                car.read(e, LOGGER_READ_S)
                no_vin = car.vin is None  # this log starts with the key off: asked again when it ends
                folder, out = car.place(hold=no_vin)
                path, rows = charging_log.run(e, folder, secs, out)
                if no_vin:
                    with contextlib.suppress(OSError, AdapterError):  # the log is saved whatever it answers
                        car.read(e, LOGGER_READ_S)
        data = {"action": "log", "details": {"log": str(path), "rows": rows}}
        return _which.result(ns, car, data, text_of(tee), [str(path)])


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "log":
        return _log(ns)
    if ns.action == "guide":
        folders = [x for root in running_logs(*_which.typed_car(ns)) for x in ("--in", root)]
        fix = "Start `autodiag charging log` first (in the background), then the guide."
        argv = ["guide", "--log", ns.log, *folders]
        run = run_old(charging, argv, error="no_charging_log", fix=fix, record="marks_path", live=True)
        marks = [run.data] if run.data and Path(run.data).is_file() else []
        data = {"action": "guide", "details": None, "car": None, "car_question": None}
        return Result(data=data, text=run.text, files=marks)
    vdir = vehicle_dir(ns)
    argv = ["check", str(vdir), *([existing(ns.arg, vdir, "logs")] if ns.arg else [])]
    if ns.marks:
        argv += ["--marks", existing(ns.marks, vdir, "logs")]
    fix = "Log one first (`autodiag charging log`, with `charging guide`), or pass a log's path."
    run = run_old(charging, argv, error="no_log", fix=fix, record="analyse")
    return result(run, action="check", details=run.data, car=home.car_name(vdir), car_question=None)


COMMAND = Command(
    name="charging",
    summary="Battery and alternator: a fast volts logger, a spoken guide, and the verdict from a saved log.",
    run=_run,
    result_keys=("action", "details", *_which.CAR_KEYS),
    add_arguments=_add_arguments,
    example_argv=("check", "2026-12-01_test_drive.csv", "--vehicle", "kestrel"),
    error_argv=("check", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
