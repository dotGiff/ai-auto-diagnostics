"""`autodiag clear --yes`: clear diagnostic codes (mode 04), the only write this tool sends to a car. It erases stored
and pending codes, freeze frame and readiness monitors; a buyer or inspector will see "monitors incomplete".

Refuses, before it opens the adapter, without `--yes` (the owner's explicit approval) or without a saved scan of this
car (the newest under <vehicle>/scans, or `--scan FILE` inside that folder). Then, in the same session, it reads key
on, RPM and battery voltage itself and sends 04 only when the engine is off (RPM 0, voltage under 13 V, a sane
voltage reading). Afterwards it reads stored, pending and permanent codes and the check-engine light."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag import scan_data as sd
from autodiag.adapter import add_port_argument, guard, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import clear
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--yes", action="store_true", help="the owner approved clearing this car's codes")
    parser.add_argument("--scan", metavar="FILE", help="the saved scan to keep on record (default: the newest)")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=False)
    scan_dir = vdir / "scans"
    if ns.scan:
        saved = Path(ns.scan).expanduser()
    else:
        scans = sd.scan_files(vdir)
        saved = scans[-1] if scans else None
    guard.clear_precheck(ns.yes, saved, scan_dir)  # refuse before the port is even opened
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("clear_failed", ADAPTER_FIX), open_adapter(setting, lock_path) as e:
        data = clear.run(e, ns.yes, saved, scan_dir)
    return Result(data=data, text=text_of(tee))


COMMAND = Command(
    name="clear",
    summary="Clear diagnostic codes (owner's yes, a saved scan, engine off), then read back what is left.",
    run=_run,
    result_keys=("rpm", "volts", "saved_scan", "result", "left", "mil_on"),
    add_arguments=_add_arguments,
    example_argv=("--yes", "--vehicle", "scanned-car"),
    error_argv=("--vehicle", "demo-car"),
    error_exit=ExitCode.GUARD,
    description=__doc__,
)
