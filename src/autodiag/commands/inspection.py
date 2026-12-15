"""`autodiag inspection`: the photo walkthrough at the car. `plan` builds the ordered checklist from the scorecard
(keeping answers), `next` names the next photo to take and what to look for, `record` saves one step's result (the
photo is copied with its location and camera data removed), `status` lists every step. `plan` adds any standard
photo check the scorecard lacks, as pending, and names each one. A step not checked never
reads as a pass. See autodiag.purchase.inspection."""

from __future__ import annotations

import argparse

from autodiag.commands import _purchase as P
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.purchase import inspection

ACTIONS = ("plan", "next", "record", "status")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="plan: build or refresh the checklist, adding any standard photo check the scorecard lacks (pending). "
        "next: the next "
        "unanswered step. record <step>: save one step's result. status: every step",
    )
    parser.add_argument("car", help="the car: a name in the listings or vehicles folder, or its folder")
    parser.add_argument("step", nargs="?", help="record: the step id (from `next` or `status`)")
    g = parser.add_argument_group("record")
    g.add_argument("--result", choices=inspection.RESULTS)
    g.add_argument("--reason", help="one line: what the photo shows, or why it couldn't be checked")
    g.add_argument("--photo", help="the JPEG you looked at (convert HEIC/PNG first with `autodiag photo`)")
    g.add_argument("--by-eye", action="store_true", help="no photo: the buyer looked and said so")
    g.add_argument("--supersede", metavar="WHY", help="replace a worse earlier answer for this step")


def _run(ns: argparse.Namespace) -> Result:
    if (ns.step is not None) != (ns.action == "record"):
        raise UsageError(
            "bad_usage", "record takes one step id; the other actions take none.", "See `autodiag inspection --help`."
        )
    d = P.car_dir(ns.car, write=ns.action in ("plan", "record"))
    argv = [ns.action, str(d)]
    before = inspection.scorecard.load(d)
    had = {c.get("id") for c in before.get("checks") or []}
    steps = [x["id"] for x in (before.get("inspection") or {}).get("steps") or []]
    if ns.action == "record" and steps and ns.step not in steps:
        raise UsageError(
            "unknown_step",
            f"Unknown step {ns.step!r}. Steps: {', '.join(steps)}.",
            "Pick a step id from `autodiag inspection status <car>`.",
        )
    if ns.action == "record":
        argv.append(ns.step)
        for f in ("result", "reason", "photo", "by_eye", "supersede"):
            P.opt(argv, "--" + f.replace("_", "-"), getattr(ns, f))
    run = P.run(
        inspection,
        argv,
        "inspection",
        vdir=d,
        error="inspection_" + ns.action,
        fix="Run `autodiag inspection plan <car>` first, then follow `autodiag inspection next <car>`.",
    )
    sc = inspection.scorecard.load(d)
    steps = (sc.get("inspection") or {}).get("steps") or []
    data = {
        "action": ns.action,
        "car": str(d),
        "summary": inspection.scorecard.inspection_summary(sc),
        "steps": steps,
        "next": next((s for s in steps if not s.get("recorded_at")), None),
        "added_checks": [c["id"] for c in sc.get("checks") or [] if c.get("id") not in had],  # plan only (ticket 29)
    }
    return Result(data=P.jsonable(data), text=run.text, files=run.files)


COMMAND = Command(
    name="inspection",
    summary="Photo walkthrough at the car: the next photo to take, record each result, see what is still unchecked.",
    run=_run,
    result_keys=("action", "car", "summary", "steps", "next", "added_checks"),
    add_arguments=_add_arguments,
    example_argv=("plan", "kestrel"),
    error_argv=("status", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
