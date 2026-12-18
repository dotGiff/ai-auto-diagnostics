"""`autodiag scan`: ignition ON, read codes, readiness, freeze frame, Mode 6 and every supported value; save
scans/scan_<stamp>.md + .json.
See autodiag.capture.scan."""

from __future__ import annotations

import argparse
import json
from functools import partial

from autodiag import views, vin_check
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import scan as scan_mod
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, text_of, vehicle_dir
from autodiag.contract import AdapterError, Command, ExitCode, Result, UserError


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
    vdir = vehicle_dir(ns, write=True, listings=True)
    setting, lock_path = port_setting(ns)
    stopped = None
    try:
        with live_output() as tee, open_adapter(setting, lock_path) as e:
            saved = scan_mod.scan(e, vdir, modules=ns.modules, all_=ns.all)
    except scan_mod.ScanStopped as st:  # saved with what it read (Ctrl-C is raised as it is: exit 130)
        stopped = st
    if stopped is not None:  # raised here, outside the except, so the cause and the stop don't chain to each other
        md, js = stopped.paths
        cause = stopped.cause
        unread = f" Not read: {', '.join(stopped.not_read)}." if stopped.not_read else ""
        saved_text = f"What was read is saved: {md} and {js}.{unread}"
        if isinstance(cause, UserError):  # the error as it is, saying where the partial scan is
            err = type(cause).__new__(type(cause))  # a copy: subclasses (guard.Refused) take other arguments
            sep = " " if cause.cause.endswith((".", "!", "?")) else ". "
            err.__dict__.update(vars(cause), cause=f"{cause.cause}{sep}{saved_text}")
            err.args = (err.cause,)
            raise err from cause
        if not isinstance(cause, OSError):  # not the adapter: a bug, reported as one with the partial scan named
            raise UserError(
                "internal",
                f"Unexpected {type(cause).__name__}: {scan_mod.error_text(cause)}. {saved_text}",
                "This is a bug. Rerun with AUTODIAG_DEBUG=1 for the full traceback and file an issue.",
                exit_code=ExitCode.INTERNAL,
            ) from cause
        raise AdapterError(
            "scan_stopped",
            f"The adapter stopped answering while the scan read {stopped.reading} "
            f"({scan_mod.error_text(cause)}). {saved_text}",
            ADAPTER_FIX,
        )
    if saved is None:
        raise AdapterError(
            "no_ecu",
            "The engine computer did not answer 0100; nothing was saved.",
            "Turn the ignition to ON (engine off is fine), then retry.",
        )
    md, js = saved
    rec = vin_check.masked_scan(json.loads(js.read_text(encoding="utf-8")))  # the saved .json keeps the whole VIN
    return Result(
        data={"scan": rec}, text=text_of(tee), files=[str(md), str(js)], view=partial(views.scan, rec, text_of(tee))
    )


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
