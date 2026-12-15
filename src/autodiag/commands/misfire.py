"""`autodiag misfire`: which cylinder misfires, and is it the coil, plug, wire or injector? `check` reads the newest
scan's misfire codes and Mode 06 per-cylinder counts. `swap` plans a swap test (move the suspect parts to a healthy
cylinder, saved to misfire_swap.json with spoken steps). `verdict` reads the first scan after the swap drive: did
the misfire follow the part? `say N` speaks step N of the plan. No adapter. See autodiag.analysis.misfire."""

from __future__ import annotations

import argparse

from autodiag.analysis import misfire
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

RECORD = {"check": "analyse", "swap": "make_plan", "verdict": "swap_verdict", "say": None}
FIX = "Run `autodiag scan` first (key on); for verdict, run `misfire swap` before the swap and scan after the drive."


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=tuple(RECORD), help="check, swap (plan it), verdict (after it), say N")
    parser.add_argument("arg", nargs="?", help="check/swap/verdict: a scan file (default: the newest); say: step N")
    parser.add_argument("--cyl", type=int, help="swap: the misfiring cylinder (default: the worst one)")
    parser.add_argument("--parts", help="swap: parts to move, from coil, plug, wire, injector (default by coil type)")
    parser.add_argument("--coil-type", choices=misfire.COIL_TYPES, help="swap: cop, waste, distributor or unknown")
    for p in misfire.PARTS:
        parser.add_argument(f"--{p}-to", type=int, dest=f"{p}_to", help=f"swap: move the {p} to this cylinder")
    parser.add_argument("--banks", help="swap: cylinders per bank, e.g. '1-3/4-6' or '1,3,5/2,4,6'")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=ns.action in ("swap", "verdict"))
    argv = [ns.action, str(vdir)]
    if ns.action == "say":
        if not (ns.arg or "").isdigit():
            raise UsageError("no_step", "say needs a step number.", "Pass the step, e.g. `misfire say 2`.")
        argv.append(ns.arg)
    elif ns.arg:
        argv.append(existing(ns.arg, vdir, "scans"))
    if ns.action == "swap":
        for flag, value in (
            ("--cyl", ns.cyl),
            ("--parts", ns.parts),
            ("--coil-type", ns.coil_type),
            ("--banks", ns.banks),
            *((f"--{p}-to", getattr(ns, f"{p}_to")) for p in misfire.PARTS),
        ):
            if value is not None:
                argv += [flag, str(value)]
    run = run_old(misfire, argv, error="misfire_failed", fix=FIX, record=RECORD[ns.action], vdir=vdir)
    return result(run, action=ns.action, details=run.data)


COMMAND = Command(
    name="misfire",
    summary="Misfire check from the newest scan, and a coil/plug swap test: plan it, then judge it.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("check", "--vehicle", "kestrel"),
    error_argv=("check", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
