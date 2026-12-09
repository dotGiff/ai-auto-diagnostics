"""`autodiag scan`: ignition ON, read codes, readiness, freeze frame, Mode 6 and every supported value; save
scans/scan_<stamp>.md + .json.
See autodiag.capture.scan."""

from __future__ import annotations

import argparse
import json

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import scan as scan_mod
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, text_of, vehicle_dir
from autodiag.contract import AdapterError, Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--modules",
        action="store_true",
        help="also read trouble codes from every module the make profile lists (UDS 19 02, read-only)",
    )
    parser.add_argument("--all", action="store_true", help="with --modules: also ask modules discovery found silent")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=True)
    setting, lock_path = port_setting(ns)
    stopped = None
    try:
        with live_output() as tee, open_adapter(setting, lock_path) as e:
            saved = scan_mod.scan(e, vdir, modules=ns.modules, all_=ns.all)
    except scan_mod.ScanStopped as st:  # saved with what it read (Ctrl-C is raised as it is: exit 130)
        stopped = st
    if stopped is not None:  # raised here, outside the except, so the cause and the stop don't chain to each other
        md, js = stopped.paths
        if not isinstance(stopped.cause, OSError):  # not the adapter: a UserError as it is, else a bug reported as one
            stopped.cause.add_note(f"What was read is saved: {md} and {js}.")
            raise stopped.cause
        raise AdapterError(
            "scan_stopped",
            f"The adapter stopped answering while the scan read {stopped.reading} "
            f"({scan_mod.error_text(stopped.cause)}). What was read is saved: {md} and {js}.",
            ADAPTER_FIX,
        )
    if saved is None:
        raise AdapterError(
            "no_ecu",
            "The engine computer did not answer 0100; nothing was saved.",
            "Turn the ignition to ON (engine off is fine), then retry.",
        )
    md, js = saved
    rec = json.loads(js.read_text(encoding="utf-8"))
    return Result(data={"scan": rec}, text=text_of(tee), files=[str(md), str(js)])


COMMAND = Command(
    name="scan",
    summary="Ignition ON: read codes, readiness, freeze frame, Mode 6 and every supported value; save a scan.",
    run=_run,
    result_keys=("scan",),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "demo-car"),
    error_argv=("--vehicle", "demo-car", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=scan_mod.__doc__,
)
