"""`autodiag module`: manufacturer-enhanced module reads through the vehicle's make profile. See
autodiag.capture.module_read and autodiag.capture.discover."""

from __future__ import annotations

import argparse
import json
import time

from autodiag import makes
from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import discover, module_read
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, DataError, ExitCode, Result

ACTIONS = ("info", "discover", "probe", "read")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="info: the make profile, its modules and DIDs and what the last probe and discovery found (no "
        "adapter). discover: parked, key on, which modules answer (saves module_inventory.json and "
        "scans/modules_<stamp>.md + .json). probe: key on, ask every DID once (saves module_support.json). "
        "read: read the DIDs the probe found supported, or the ones named.",
    )
    parser.add_argument("dids", nargs="*", metavar="DID", help="read: these DIDs only (from `module info`)")
    parser.add_argument("--all", action="store_true", help="probe/read: also ask modules discovery found silent")
    add_vehicle_argument(parser)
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


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=ns.action != "info")
    profile, how = makes.for_vehicle(vdir)
    if profile is None:
        raise DataError(
            "no_make_profile",
            f"No make profile for this car ({how}): generic OBD-II only, no enhanced reads.",
            "Add `- Make: <make>` to the vehicle's profile.md if autodiag has a profile for it (only Ford so far).",
        )
    started = time.time() - 1
    files: list[str] = []
    details: dict = {}
    restored = None
    with live_output() as tee:
        if ns.action == "info":
            module_read.info(profile, how, vdir)
            details = _info_data(profile, how, vdir)
        else:
            if ns.action == "read" and ns.dids:  # refuse an unknown DID before opening the port
                with old_exits("unknown_did", "Pick DIDs from `autodiag module info`.", ExitCode.USAGE):
                    module_read.pick_dids(profile, vdir, "read", ns.dids)
            setting, lock_path = port_setting(ns)
            with open_adapter(setting, lock_path) as e, old_exits("module_" + ns.action + "_failed", ADAPTER_FIX):
                if ns.action == "discover":
                    md, js = discover.run(e, profile, vdir, chosen_by=how)
                else:
                    md, js = module_read.run(e, profile, vdir, ns.action, dids=ns.dids, chosen_by=how, all_=ns.all)
            files = [str(md), str(js)]
            state = vdir / (discover.INVENTORY_FILE if ns.action == "discover" else module_read.ml.SUPPORT_FILE)
            if state.is_file() and state.stat().st_mtime >= started:
                files.append(str(state))
            details = json.loads(js.read_text(encoding="utf-8"))
            restored = details.get("adapter_restored", details.get("restored"))
    return Result(
        data={
            "action": ns.action,
            "make": profile.make,
            "chosen_by": how,
            "adapter_restored": restored,
            "details": details,
        },
        text=text_of(tee),
        files=files,
    )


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
