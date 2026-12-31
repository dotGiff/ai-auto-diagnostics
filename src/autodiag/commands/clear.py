"""`autodiag clear --yes`: clear diagnostic codes (mode 04). It erases stored and pending codes,
freeze frame and readiness monitors; a buyer or inspector will see "monitors incomplete".

Refuses without `--yes` (the owner's explicit approval) before it opens the adapter. The car is the one whose VIN it
reads, or the one named with `--vehicle`; when it isn't sure, it asks at the terminal, and without one it stops. Then,
all in one session: it reads key on, RPM and battery voltage itself and goes on only when the engine is off (RPM 0,
voltage from 9 V to under 13 V); it saves a new scan of the car (stored, pending and permanent codes, freeze frame) as
<vehicle>/scans/scan_<stamp>.md + .json, marked taken by clear, never replacing a file; it checks engine off again and
sends 04 only if that scan was saved, an ECU answered the stored and pending code reads, and every code reply could be
read (otherwise it refuses with `clear_codes_unknown` and keeps the scan; Mode 0A may be unsupported, and readiness,
freeze frame and Mode 06 may be missing). An older car (J1850 or ISO 9141-2) with no codes may stay silent to the
stored code read: that counts as an answer when each computer's own count (01 01) is 0 codes with the check-engine
light off. A scan that stopped part-way (the adapter went away), before or after the codes, refuses with
`clear_scan_stopped` and keeps what it read; Ctrl-C stops it without clearing. Afterwards it reads stored, pending and
permanent codes and the check-engine light. No earlier scan is needed."""

from __future__ import annotations

import argparse

from autodiag import scan_data as sd
from autodiag.adapter import add_port_argument, guard, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import clear
from autodiag.commands import _which
from autodiag.commands._common import ADAPTER_FIX, live_output, old_exits, text_of
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--yes", action="store_true", help="the owner approved clearing this car's codes")
    _which.add_car_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    guard.clear_precheck(ns.yes)  # refuse before the port is even opened
    h, typed = _which.typed_car(ns, listings=False)
    setting, lock_path = port_setting(ns)
    with old_exits("clear_failed", ADAPTER_FIX), open_adapter(setting, lock_path) as e:
        vdir = _which.settle(e, h, typed, ns)
        with live_output() as tee:
            data = clear.run(e, ns.yes, vdir)
    md = data["saved_scan"]
    return Result(data=data, text=text_of(tee), files=[md, str(sd.json_path(md))])


COMMAND = Command(
    name="clear",
    summary="Clear diagnostic codes (owner's yes, engine off): save a scan first, clear, read back what is left.",
    run=_run,
    result_keys=("rpm", "volts", "saved_scan", "result", "left", "mil_on"),
    add_arguments=_add_arguments,
    example_argv=("--yes", "--vehicle", "scanned-car"),
    error_argv=("--vehicle", "demo-car"),
    error_exit=ExitCode.GUARD,
    description=__doc__,
)
