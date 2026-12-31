"""`autodiag next set | show | done | drop`: the car's saved next step (`runs/next.json` in the car's folder, one
plan per car, a car you own or a listing).

- `set --reason TEXT [--needs TEXT ...] --step "run: cold --vehicle {vehicle}" --step "pause: Key off, wait"`, or
  `set --from FILE` (`-` for stdin) with the plan's JSON (`version` 1, `reason`, `needs`, `steps`). Replaces any
  saved plan and shows the one it replaced.
- `show`: the plan, its age (`stale` over 30 days) and per step its class, reason and confirm: `none` (reads; an
  agent runs it), `yes-in-chat` (writes the car's records in the data home; an agent asks the person first, showing
  the reason and the exact command) or `go-only` (writes to the car, `clear`; only `autodiag go continue` runs it,
  after the person types yes). A plan that fails the checks is shown refused, with why.
  `car_question` (only `show` fills it in): a drive waits until you say which car it was, any car's. Null when
  none does.
- `done --saved STAMP`: for an agent that ran every step itself. Clears the plan only if its `saved` stamp is
  STAMP (from `next show --json`), and never a plan with a step that writes to the car.
- `drop`: deletes the saved plan.

Steps are `run` (an autodiag command without the leading `autodiag`) and `pause` (a physical step in plain words).
Only `{vehicle}` and `{newest_scan}` may appear, filled when the step runs. Each `run` step works on the plan's car:
`--vehicle {vehicle}` is added when missing, and another car is refused. A step never holds `--yes`, `--apply` or
`--odometer`, or a command outside the allow-list (`raw`, `module`). No full VIN anywhere."""

from __future__ import annotations

import argparse
import json
import sys
from functools import partial
from pathlib import Path
from typing import Any

from autodiag import config, home, plans, runbooks, views
from autodiag.commands.go import _newest_scan, car_dir, step_name
from autodiag.contract import Command, ExitCode, GuardRefusal, Result, UsageError, UserError
from autodiag.drive import unfiled

ACTIONS = ("set", "show", "done", "drop")
RESULT_KEYS = (
    "action",
    "vehicle",
    "plan",
    "saved",
    "age_days",
    "stale",
    "steps",
    "refused",
    "replaced",
    "cleared",
    "run_from",
    "car_question",
)


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=ACTIONS, help="set, show, done or drop")
    parser.add_argument("--vehicle", metavar="NAME", help="car or listing folder name (default: [defaults] vehicle)")
    parser.add_argument("--reason", help="set: one line, why this is the next step")
    parser.add_argument("--needs", action="append", default=[], metavar="TEXT", help="set: setup it needs (repeat)")
    parser.add_argument(
        "--step",
        action="append",
        default=[],
        metavar="STEP",
        help='set: "run: <autodiag command>" or "pause: <what to do>" (repeat, in order)',
    )
    parser.add_argument("--from", dest="from_file", metavar="FILE", help="set: the plan's JSON from FILE, - for stdin")
    parser.add_argument("--saved", metavar="STAMP", help="done: the plan's `saved` stamp from `next show --json`")


def _vdir(ns: argparse.Namespace, write: bool) -> tuple[str, Path]:
    h = home.require_home(write=write)
    name = config.get("defaults.vehicle", ns.vehicle, h)
    if not name:
        raise UsageError(
            "no_vehicle", "No car given.", "Pass --vehicle <name>, or set [defaults] vehicle in config.toml."
        )
    vdir = car_dir(h, name, listings=True)
    return home.car_name(vdir), vdir


def _newest(vdir: Path) -> str | None:
    scan = _newest_scan(vdir)
    return str(scan.relative_to(home.require_home())) if scan else None


def _parse_step_flag(text: str) -> dict[str, Any]:
    kind, sep, rest = text.partition(":")
    kind, rest = kind.strip(), rest.strip()
    if not sep or kind not in ("run", "pause") or not rest:
        raise UsageError(
            "bad_step",
            runbooks.mask_vins(f"--step {text!r} is not `run: <command>` or `pause: <what to do>`."),
            'Write each step as --step "run: cold --vehicle {vehicle}" or --step "pause: Key off, wait".',
        )
    return {"kind": "run", "text": "", "command": rest} if kind == "run" else {"kind": "pause", "text": rest}


def _from_file(arg: str) -> Any:
    try:
        text = sys.stdin.read() if arg == "-" else Path(arg).read_text(encoding="utf-8")
    except OSError as exc:
        raise UsageError(
            "bad_plan_file", runbooks.mask_vins(f"Can't read {arg} ({exc.strerror})."), "Check the path."
        ) from None
    try:
        return json.loads(text)
    except ValueError as exc:
        raise UsageError(
            "bad_plan_file",
            runbooks.mask_vins(f"{arg} is not valid JSON ({exc})."),
            "See `autodiag next --help` for the shape.",
        ) from None


def _empty(action: str, vehicle: str) -> dict[str, Any]:
    return {
        "action": action,
        "vehicle": vehicle,
        **dict.fromkeys(RESULT_KEYS[2:]),
        "steps": [],
        "refused": [],
        "run_from": run_from(),
    }


def run_from() -> str:
    """The folder to run plan steps from: the data home (a bare file name is looked up there first), written as
    `~/...` when it is under the home folder, so no user name shows."""
    h = home.require_home().resolve()
    try:
        return "~/" + h.relative_to(Path.home().resolve()).as_posix()
    except ValueError:
        return str(h)


def _shown(data: dict[str, Any], plan: plans.Plan, vdir: Path) -> None:
    data.update(
        plan=plan.to_json(),
        saved=plan.saved,
        age_days=plan.age_days(),
        stale=plan.stale(),
        steps=plans.describe(plan, step_name(home.require_home(), vdir), _newest(vdir)),
    )


def _plan_text(plan: plans.Plan, steps: list[dict[str, Any]]) -> list[str]:
    lines = [f"Next: {plan.reason} ({plans.age_text(plan)}, by {plan.saved_by})."]
    note = plan.stale_note()
    if note:
        lines.append(note)
    if plan.needs:
        lines.append(f"Needs: {'; '.join(plan.needs)}.")
    for s in steps:
        if s["kind"] == "pause":
            lines.append(f"  {s['step']}. [pause] {s['text']}")
            continue
        command = s["command"] or f"autodiag {s['saved_command']} ({s['missing']})"
        ask = {"none": "runs without asking", "yes-in-chat": "asks y/N", "go-only": "needs a typed yes in go"}
        lines.append(f"  {s['step']}. [run] {command}")
        lines.append(f"     {ask[s['confirm']]}: {s['reason']}")
    lines.append(f"Saved stamp: {plan.saved}")
    return lines


def _replaced_line(old: Any) -> str:
    if isinstance(old, dict) and isinstance(old.get("reason"), str):
        return f"It replaced: {old['reason']} (saved {old.get('saved')})."
    return "It replaced a plan that couldn't be read." if old is not None else "There was no plan before."


def _run(ns: argparse.Namespace) -> Result:
    if ns.action != "set" and (ns.reason or ns.needs or ns.step or ns.from_file):
        raise UsageError(
            "set_only", "--reason, --needs, --step and --from go with `next set`.", "Take them out, or use `set`."
        )
    if ns.action != "done" and ns.saved:
        raise UsageError("done_only", "--saved goes with `next done`.", "Take it out, or use `next done`.")
    vehicle, vdir = _vdir(ns, write=ns.action != "show")
    data = _empty(ns.action, vehicle)
    path = plans.plan_path(vdir)
    if ns.action == "show":
        data["car_question"] = unfiled.open_question(home.require_home())
        ask = unfiled.open_question_lines(data["car_question"])
        try:
            plan = plans.read(vdir)
            if plan is not None:
                _shown(data, plan, vdir)  # each step filled in for this car and checked again
        except UserError as err:
            data.update({k: None for k in ("saved", "age_days", "stale")}, steps=[])
            refused = getattr(err, "refusals", None) or [
                {"step": None, "why": runbooks.mask_vins(err.cause), "fix": err.fix}
            ]
            data.update(plan=plans.read_raw(vdir), refused=refused)
            lines = [f"Refused: the saved plan for {vehicle} can't run."]
            lines += [f"  {'step ' + str(r['step']) if r['step'] else 'plan'}: {r['why']}" for r in refused]
            lines += [f"fix: {err.fix}", *ask]
            return Result(data=data, text="\n".join(lines))
        if plan is None:
            none = f"No saved plan for {vehicle}. Save one with `autodiag next set`."
            return Result(data=data, text="\n".join([none, *ask]))
        lines = [*_plan_text(plan, data["steps"]), *ask]
        return Result(data=data, text="\n".join(lines), view=partial(views.next_plan, lines, data["steps"]))
    if ns.action == "set":
        plan = _set_plan(ns)
        old = plans.read_raw(vdir)
        plans.save(vdir, plan)
        _shown(data, plan, vdir)
        data["replaced"] = old
        text = ["Saved.", *_plan_text(plan, data["steps"]), _replaced_line(old)]
        view = partial(views.next_plan, text, data["steps"])
        return Result(data=data, text="\n".join(text), files=[str(path)], view=view)
    old = plans.read_raw(vdir)
    if ns.action == "drop":
        plans.remove(vdir)
        data["cleared"] = old
        text = f"Dropped the plan for {vehicle}." if old is not None else f"No saved plan for {vehicle}."
        return Result(data=data, text=text)
    return _done(ns, vdir, vehicle, data)


def _set_plan(ns: argparse.Namespace) -> plans.Plan:
    if ns.from_file:
        if ns.reason or ns.needs or ns.step:
            raise UsageError(
                "from_or_flags", "--from takes the whole plan, so --reason, --needs and --step aren't used.", "Use one."
            )
        data = _from_file(ns.from_file)
        if isinstance(data, dict):
            # `set` stamps the plan; a file can't set who saved it, when, or from which runbook.
            data = {**data, "saved": plans.now_stamp(), "saved_by": "agent", "source": None}
        return plans.check(data)
    if not ns.reason or not ns.step:
        raise UsageError(
            "plan_incomplete",
            "`next set` needs --reason and at least one --step (or --from FILE).",
            'Example: autodiag next set --reason "cold start" --step "run: cold --vehicle {vehicle}" --vehicle <car>',
        )
    return plans.make(ns.reason, ns.needs, [_parse_step_flag(s) for s in ns.step])


def _done(ns: argparse.Namespace, vdir: Path, vehicle: str, data: dict[str, Any]) -> Result:
    if not ns.saved:
        raise UsageError(
            "needs_saved", "`next done` needs --saved STAMP.", "Take `saved` from `autodiag next show --json`."
        )
    plan = plans.read(vdir)  # a plan failing the checks: refused with why
    if plan is None:
        raise UsageError(
            "no_plan", f"There is no saved plan for {vehicle} to mark done.", "Run `autodiag next show` to check."
        )
    if plan.saved != ns.saved:
        raise UsageError(
            "plan_changed",
            f"The saved plan is from {plan.saved}, not {ns.saved}: it was replaced after you read it.",
            "Run `autodiag next show --json` again and tell the person about the new plan; it stays saved.",
        )
    if plan.car_writes():
        raise GuardRefusal(
            "plan_writes_car",
            "The plan has a step that writes to the car (clear), and those finish only through `autodiag go`.",
            "Have the person run `autodiag go continue`, or delete the plan with `autodiag next drop`.",
        )
    plans.remove(vdir)
    data["cleared"] = plan.to_json()
    return Result(data=data, text=f"Done: cleared the plan for {vehicle} ({plan.reason}).")


COMMAND = Command(
    name="next",
    summary="The car's saved next step: set, show, done (an agent ran it) or drop; `go continue` offers it first.",
    run=_run,
    result_keys=RESULT_KEYS,
    add_arguments=_add_arguments,
    example_argv=("show", "--vehicle", "demo-car"),
    error_argv=("done", "--saved", "2026-01-01T09:00:00", "--vehicle", "demo-car"),
    error_exit=ExitCode.USAGE,
    description=__doc__,
)
