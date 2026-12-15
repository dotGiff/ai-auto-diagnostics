"""`autodiag parts`: parts lookups for a repair, gated on the diagnosis. `gate --part TEXT` says whether the diagnosis
supports buying that part yet (a converter needs misfires and lean running ruled out first). `template --part TEXT`
prints a lookup to fill in (OEM and aftermarket numbers, prices, availability, each with a source and a date). `check
FILE` validates one (sources, dates, no full VIN, no store address or ZIP). `add FILE` gates and saves it to
parts.json. `show` lists the saved lookups. No adapter. See autodiag.analysis.parts."""

from __future__ import annotations

import argparse

from autodiag.analysis import parts
from autodiag.commands._analysis import add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError

RECORD = {"gate": "gate", "template": "template", "check": None, "add": None, "show": "load_parts"}


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=tuple(RECORD), help="gate, template, check, add or show")
    parser.add_argument("file", nargs="?", help="check/add: the lookup JSON")
    parser.add_argument("--part", help="gate/template/add: the part, e.g. 'bank 2 manifold catalytic converter'")
    parser.add_argument("--confirmed", action="append", default=[], help="a physical check that confirmed it")
    parser.add_argument("--supported-by", action="append", default=[], help="the diagnosis verdict in words")
    parser.add_argument("--evidence", action="append", default=[], help="file the verdict came from")
    parser.add_argument("--trims-log", help="test B log for the lean check (default: newest *2500* log)")
    parser.add_argument("--category", choices=parts.CATEGORIES, help="state the kind; can only make it stricter")
    parser.add_argument("--research", action="store_true", help="add: save even when blocked, as research only")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=ns.action == "add")
    if ns.action in ("gate", "template") and not ns.part:
        raise UsageError("no_part", f"{ns.action} needs --part.", "Pass the part, e.g. --part 'upper intake gasket'.")
    if ns.action in ("check", "add") and not ns.file:
        raise UsageError("no_lookup", f"{ns.action} needs the lookup file.", "Pass the lookup JSON's path.")
    argv = [ns.action]
    if ns.action in ("check", "add"):
        argv += [str(vdir), existing(ns.file, vdir, ".")]
    else:
        argv.append(str(vdir))
    if ns.action == "template":
        argv += ["--part", ns.part]
    if ns.action in ("gate", "add"):
        for name in ("part", "trims_log", "category"):
            if getattr(ns, name):
                argv += ["--" + name.replace("_", "-"), getattr(ns, name)]
        for name in ("confirmed", "supported_by", "evidence"):
            for value in getattr(ns, name):
                argv += ["--" + name.replace("_", "-"), value]
    if ns.action == "add" and ns.research:
        argv.append("--research")
    fix = "Fix what it lists, or for a blocked part finish the diagnosis it names first (or save with --research)."
    run = run_old(
        parts,
        argv,
        error=f"parts_{ns.action}_failed",
        fix=fix,
        record=RECORD[ns.action],
        vdir=vdir,
        ok=(0, None, 2) if ns.action == "gate" else (0, None),
    )
    return result(run, action=ns.action, details=run.data)


COMMAND = Command(
    name="parts",
    summary="Parts lookups gated on the diagnosis: may you buy this part yet, and save a sourced lookup.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("show", "--vehicle", "kestrel"),
    error_argv=("show", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
