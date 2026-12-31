"""`autodiag module`: manufacturer-enhanced module reads through the vehicle's make profile. See
autodiag.capture.module_read and autodiag.capture.discover."""

from __future__ import annotations

import argparse
import json
import re
import time

from autodiag import makes, vin_check
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import connect, known_state, open_adapter
from autodiag.capture import class2_probe, discover, module_read, vin_read
from autodiag.capture.scan import vin_text as scan_vin_text
from autodiag.commands import _which
from autodiag.commands._common import ADAPTER_FIX, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError

RANGE_FIX = "Give --range as two 4-digit hex parameter IDs, first to last, e.g. --range 1100-11FF."


def parse_range(text):
    """`1100-11FF` -> ("1100", "11FF"). UsageError naming the fix for anything else."""
    parts = str(text or "").strip().upper().split("-")
    if len(parts) != 2 or not all(re.fullmatch(r"[0-9A-F]{4}", x) for x in parts) or parts[0] > parts[1]:
        raise UsageError("bad_range", f"--range {text!r} is not a parameter range.", RANGE_FIX)
    return parts[0], parts[1]


ACTIONS = ("info", "discover", "probe", "read")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="info: the make profile, its modules and DIDs and what the last probe and discovery found (no "
        "adapter). discover: parked, key on, which modules answer (saves module_inventory.json and "
        "scans/modules_<stamp>.md + .json; on a GM Class 2 truck: who answers 3F to every node and each module's "
        "ID blocks, saved as scans/class2_probe_<stamp>.md + .json). probe: key on, ask every DID once (saves "
        "module_support.json). "
        "read: read the DIDs the probe found supported, or the ones named.",
    )
    parser.add_argument("dids", nargs="*", metavar="DID", help="read: these DIDs only (from `module info`)")
    parser.add_argument("--all", action="store_true", help="probe/read: also ask modules discovery found silent")
    parser.add_argument(
        "--sweep",
        action="store_true",
        help="discover on Class 2 only: also sweep the profile's sweep module with 22 reads (named parameters, then "
        f"a range; read only, at most {class2_probe.MAX_PIDS} parameters, {class2_probe.MAX_SECONDS:g} s, "
        f"{1 / class2_probe.MIN_INTERVAL:g} a second; stops on {class2_probe.STORM} refusals or errors in a row, "
        f"or {class2_probe.SILENT_STOP} silent answers in a row)",
    )
    parser.add_argument("--range", metavar="FIRST-LAST", help="with --sweep: the parameter range, e.g. 1100-11FF")
    parser.add_argument(
        "--vehicle",
        metavar="NAME",
        help="the car's folder name (default: the saved car whose VIN the car gives; info: [defaults] vehicle in "
        "config.toml)",
    )
    add_port_argument(parser)


def _info_data(profile, how, vdir) -> dict:
    sup = module_read.ml.load_support(vdir)
    inv = discover.load_inventory(vdir)
    return {
        "services": list(profile.services),
        "modules": [
            {"name": m.name, "request_id": m.request_id, "response_id": m.response_id, "bus": m.bus}
            for m in profile.modules
        ],
        "dids": [{"did": d.did, "name": d.name, "module": d.module, "unit": d.unit} for d in profile.dids],
        "last_probe": sup.get("checked") if sup.get("make") == profile.make else None,
        "last_discovery": inv.get("checked") if inv.get("make") == profile.make else None,
    }


def check_car(e, vdir, check=None) -> str:
    """Read the car's VIN (Mode 09, headers on; a GM Class 2 truck that gives none there: its engine computer's VIN
    blocks) and check it against the VIN the folder has on file: the note for the output, or VinMismatch
    before any module is asked for anything else. check(vin): who judges it (_which.Settled.seen) instead."""
    e.cmd("ATH1")
    try:
        vin = scan_vin_text(connect(e, "0902"))
    finally:
        e.cmd("ATH0")
    back = None
    if not vin:
        vin, back = vin_read.from_engine_computer(e, vdir)
    try:
        if back is False:
            known_state(e)  # AdapterError when even a reset isn't confirmed: nothing more can be asked
    finally:  # the wrong car is named whatever the adapter answers
        note = check(vin) if check else vin_check.check(vdir, vin)
    return note


def _checked(ns: argparse.Namespace, vdir):
    """(the car's make profile, how it was chosen, the sweep's range), once the arguments fit that profile."""
    profile, how = makes.for_vehicle(vdir)
    if profile is None:
        raise DataError(
            "no_make_profile",
            f"No make profile for this car ({how}): generic OBD-II only, no enhanced reads.",
            "Add `- Make: <make>` to the vehicle's profile.md if autodiag has a profile for it (only Ford so far).",
        )
    pid_range = None
    if (ns.sweep or ns.range) and (ns.action != "discover" or not profile.class2):
        raise UsageError(
            "sweep_not_here",
            "--sweep and --range are for `module discover` on a GM Class 2 (J1850 VPW) car.",
            "Drop --sweep / --range, or run `autodiag module discover --sweep` on a Class 2 truck.",
        )
    if ns.range:
        if not ns.sweep:
            raise UsageError("range_needs_sweep", "--range only shapes the sweep.", "Add --sweep, or drop --range.")
        pid_range = parse_range(ns.range)
    if ns.sweep:
        class2_probe.sweep_pids(profile, pid_range)  # refuse a too-big sweep before the port opens
    if ns.action == "read" and ns.dids:  # refuse an unknown DID before opening the port
        with old_exits("unknown_did", "Pick DIDs from `autodiag module info`.", ExitCode.USAGE):
            module_read.pick_dids(profile, vdir, "read", ns.dids)
    return profile, how, pid_range


def _result(ns: argparse.Namespace, profile, how, details, restored, text: str, files: list[str]) -> Result:
    data = {
        "action": ns.action,
        "make": profile.make,
        "chosen_by": how,
        "adapter_restored": restored,
        "details": details,
    }
    return Result(data=data, text=text, files=files)


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "info":
        vdir = vehicle_dir(ns)
        profile, how, _ = _checked(ns, vdir)
        with live_output() as tee:
            module_read.info(profile, how, vdir)
        return _result(ns, profile, how, _info_data(profile, how, vdir), None, text_of(tee), [])
    h, typed = _which.typed_car(ns, listings=False)
    if typed:  # the car is named: refuse what its profile can't do before the port opens
        _checked(ns, typed)
    setting, lock_path = port_setting(ns)
    started = time.time() - 1
    with open_adapter(setting, lock_path) as e, old_exits("module_" + ns.action + "_failed", ADAPTER_FIX):
        car = _which.settle(e, h, typed, ns)

        def ask_modules(vdir):
            profile, how, pid_range = _checked(ns, vdir)
            with live_output() as tee:
                print(check_car(e, vdir, car.seen))  # the wrong car stops here, before anything reaches a module (C-3)
                if ns.action == "discover" and profile.class2:
                    saved = class2_probe.run(e, profile, vdir, chosen_by=how, sweep=ns.sweep, pid_range=pid_range)
                elif ns.action == "discover":
                    saved = discover.run(e, profile, vdir, chosen_by=how)
                else:
                    more = {"dids": ns.dids, "all_": ns.all, "check": car.seen}
                    saved = module_read.run(e, profile, vdir, ns.action, chosen_by=how, **more)
            return vdir, profile, how, tee, *saved

        vdir, profile, how, tee, md, js = car.act(e, ask_modules)
    files = [str(md), str(js)]
    state = vdir / (discover.INVENTORY_FILE if ns.action == "discover" else module_read.ml.SUPPORT_FILE)
    if state.is_file() and state.stat().st_mtime >= started:
        files.append(str(state))
    details = vin_check.masked_modules(json.loads(js.read_text(encoding="utf-8")))
    restored = details.get("adapter_restored", details.get("restored"))
    return _result(ns, profile, how, details, restored, text_of(tee), files)


COMMAND = Command(
    name="module",
    summary="Read-only manufacturer module reads (info, discover, probe, read) through the car's make profile.",
    run=_run,
    result_keys=("action", "make", "chosen_by", "adapter_restored", "details"),
    add_arguments=_add_arguments,
    example_argv=("info", "--vehicle", "demo-car"),
    error_argv=("info", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=module_read.__doc__,
)
