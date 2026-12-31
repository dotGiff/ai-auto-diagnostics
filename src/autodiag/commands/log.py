"""`autodiag log`: the Mode 01 logger (optionally with the make profile's enhanced columns). See
autodiag.capture.log."""

from __future__ import annotations

import argparse
import re
from functools import partial

from autodiag import home
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter, wait_for_adapter
from autodiag.capture import log as log_mod
from autodiag.capture import triggers
from autodiag.commands import _which
from autodiag.commands._common import ADAPTER_FIX, live_output, old_exits, text_of
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.drive import hunts, log_car, unfiled
from autodiag.drive.for_car import LOGGER_READ_S, ForCar

TEST_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("test", help="test name, used in the file name (e.g. warm_idle_2500, test_drive)")
    parser.add_argument("seconds", nargs="?", type=float, default=300.0, help="how long to log (default 300)")
    parser.add_argument(
        "--wait",
        nargs="?",
        type=float,
        const=600.0,
        default=0.0,
        metavar="S",
        help="wait up to S seconds (default 600) for the adapter and key on before logging",
    )
    parser.add_argument("--cue", metavar="TEXT", help="say TEXT once the first row is saved")
    parser.add_argument("--out", metavar="PATH", help="write exactly this CSV (refuses to overwrite)")
    parser.add_argument("--enhanced", action="store_true", help="also log the make profile's Mode 22 columns")
    _which.add_car_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    if not TEST_NAME.fullmatch(ns.test):
        raise UsageError(
            "bad_test_name",
            f"Test name {ns.test!r} can't be used in a file name.",
            "Use lowercase letters, digits, _ and - (e.g. warm_idle_2500).",
        )
    if ns.seconds <= 0:
        raise UsageError("bad_seconds", f"Seconds must be above 0, got {ns.seconds:g}.", "Pass e.g. 300.")
    h = home.require_home(write=True)
    held = unfiled.held_folder(h, ns.out)  # `drive start`'s logger: which car it is, is read from the car
    if held:
        path, data, text = _log(ns, h, held, lambda e: (held, ns.out, log_car.LogCar(e, h, held)))
        about, d = unfiled.about(h, path)
        question = unfiled.car_question(h, d) if d and about["car"] is None else None
        data = {**data, "car": about["car"], "car_question": question}
        return Result(data=data, text=text, files=[data["log"], *data["captures"]])
    _, typed = _which.typed_car(ns)
    with ForCar(h, typed, ns.test) as car:

        def settle(e):
            car.read(e, LOGGER_READ_S, running=True)
            if ns.out:  # exactly that file, whichever car it is
                return car.verdict.folder, ns.out, None
            folder, out = car.place()
            return folder, out, log_car.LogCar(e, h, folder, read=car.vin_read) if out else None

        path, data, text = _log(ns, h, typed, settle)
        return _which.result(ns, car, data, text, [data["log"], *data["captures"]])


def _log(ns: argparse.Namespace, h, vdir, settle):
    """(the CSV, the result's data, what was printed). settle(e): log_mod.run's, on the open adapter."""
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("log_failed", ADAPTER_FIX):
        if ns.wait:
            e = log_mod.wait_for_car(ns.wait, lambda left: wait_for_adapter(setting, lock_path, left))
        else:
            e = open_adapter(setting, lock_path)
        with e:
            path, rows, secs = log_mod.run(
                e,
                vdir,
                ns.test,
                ns.seconds,
                cue=ns.cue,
                enhanced=ns.enhanced,
                primed=bool(ns.wait),
                settle=lambda: settle(e),
                opened=partial(hunts.started, h) if hunts.is_hunt(ns.test) else None,
            )
    caps = [str(p) for p in triggers.captures_for(path)]
    data = {"log": str(path), "rows": rows, "seconds": round(secs, 1), "captures": caps}
    return path, data, text_of(tee)


COMMAND = Command(
    name="log",
    summary="Log Mode 01 live data to logs/<date>_<test>.csv (optionally the make profile's enhanced columns).",
    run=_run,
    result_keys=("log", "rows", "seconds", "captures", *_which.CAR_KEYS),
    add_arguments=_add_arguments,
    example_argv=("warm_idle", "1", "--vehicle", "demo-car"),
    error_argv=("warm_idle", "1", "--vehicle", "demo-car", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=log_mod.__doc__,
)
