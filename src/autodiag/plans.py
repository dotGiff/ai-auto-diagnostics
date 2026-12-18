"""A car's saved next step: `runs/next.json` in the car's folder, one plan per car.

An agent saves it (`autodiag next set`) when a session decided the next test, and a runbook saves it when a test
picked from a `choose` menu didn't finish. `autodiag go continue` offers it first; an agent runs it from
`autodiag next show --json`. Steps use the runbook step format, kinds `run` and `pause` only, parsed by
`runbooks.parse_steps`, and every `run` command is in one of the allow-list's three classes
(`runbooks.classify_plan_argv`). Only `{vehicle}` and `{newest_scan}` stay in the file; they are filled when the
step runs. No VIN or other personal data: free text holding a full VIN is refused.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autodiag import home, runbooks
from autodiag.contract import DataError, GuardRefusal, UsageError, UserError
from autodiag.runbooks import Step

PLAN_FILE = "next.json"
VERSION = 1
MAX_STEPS = 20
STALE_DAYS = 30
TOP_KEYS = ("version", "reason", "needs", "steps", "saved", "saved_by", "source")
STEP_KEYS = {"run": ("kind", "text", "command"), "pause": ("kind", "text")}
# How each command names its car, so a saved step can only ever touch the plan's own car (`{vehicle}`). Read from the
# command's own parser, never from token positions (an option's value could pose as the car):
# `option` takes --vehicle (added when missing); `report` its `vehicle` argument and `triage` its scan (added when
# missing); `action-car` the `car` argument after its action word (added when missing); `cars` (compare) must list
# `{vehicle}`. A command not listed names no car (brief, nhtsa, ports, probe). `car` is refused: a plan never makes
# another car.
CAR_ARGS = {
    **dict.fromkeys(("charging", "clear", "clear-check", "cold", "evap", "fix-check", "live", "log"), "option"),
    **dict.fromkeys(("maintenance", "scan", "trend"), "option"),
    "report": "car",  # the bare word (dest car) or --vehicle
    "triage": "scan",
    **dict.fromkeys(("scorecard", "inspection", "previsit"), "action-car"),
    "compare": "cars",
    "car": "refused",
}
# Arguments that name a file. In a saved step a file is `{newest_scan}` or a bare file name (no folder), so a step
# never reaches another car's folder.
PATH_ARGS = {
    "charging": ("arg", "marks", "log"),
    "clear-check": ("file",),
    "cold": ("file", "warm"),
    "evap": ("file",),
    "fix-check": ("baseline", "scan"),
    "inspection": ("photo",),
    "maintenance": ("schedule", "log"),
    "scorecard": ("scan", "log"),
    "triage": ("scan",),
}
SOURCE_KEYS = ("runbook", "option")
SAVED_BY = re.compile(r"^(agent|runbook:[a-z][a-z0-9-]*)$")
FIX = "Fix the plan and save it with `autodiag next set`, or delete the saved one with `autodiag next drop`."


def plan_path(vdir: Path) -> Path:
    return vdir / "runs" / PLAN_FILE


def now_stamp() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _bad(what: str) -> DataError:
    return DataError("bad_plan", runbooks.mask_vins(f"The next-step plan is refused: {what}."), FIX)


def masked(value: Any) -> Any:
    """`value` (a plan's JSON, as saved) with every run of VIN characters in its text cut to the last 6."""
    if isinstance(value, str):
        return runbooks.mask_vins(value)
    if isinstance(value, list):
        return [masked(v) for v in value]
    if isinstance(value, dict):
        return {masked(k): masked(v) for k, v in value.items()}
    return value


@dataclass(frozen=True)
class Plan:
    reason: str
    needs: tuple[str, ...]
    steps: tuple[Step, ...]
    saved: str
    saved_by: str
    source: dict[str, str] | None

    def to_json(self) -> dict[str, Any]:
        return {
            "version": VERSION,
            "reason": self.reason,
            "needs": list(self.needs),
            "steps": [_step_json(s) for s in self.steps],
            "saved": self.saved,
            "saved_by": self.saved_by,
            "source": self.source,
        }

    def age_days(self, today: dt.date | None = None) -> int | None:
        saved = _saved_date(self.saved)
        return None if saved is None else ((today or dt.date.today()) - saved).days

    def stale(self, today: dt.date | None = None) -> bool:
        """Over 30 days old, or dated in the future (its age is unknown): offered with the default no."""
        age = self.age_days(today)
        return age is not None and (age > STALE_DAYS or age < 0)

    def stale_note(self) -> str | None:
        age = self.age_days()
        if age is not None and age < 0:
            return f"Its saved date {self.saved[:10]} is in the future: its age is unknown and it may be out of date."
        if self.stale():
            return f"Over {STALE_DAYS} days old: it may be out of date."
        return None

    def car_writes(self) -> bool:
        return any(step_class(s)[0] == "CAR_WRITES" for s in self.steps if s.kind == "run")


def _step_json(s: Step) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": s.kind, "text": s.text}
    if s.command is not None:
        out["command"] = s.command
    return out


def _saved_date(saved: str) -> dt.date | None:
    try:
        return dt.datetime.fromisoformat(saved).date()
    except ValueError:
        return None


def step_class(step: Step) -> tuple[str, str]:
    """The class and reason of a `run` step's command as saved (placeholders not filled)."""
    return runbooks.classify_plan_argv(shlex.split(step.command or ""))


def _free_text(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise _bad(f"its {what} is not text")
    if runbooks.has_full_vin(value):
        raise GuardRefusal(
            "plan_has_vin",
            f"The plan's {what} holds what looks like a full VIN, which autodiag never keeps.",
            "Leave the VIN out, or give only its last 6 characters.",
        )
    return value


def check(data: Any) -> Plan:
    """A plan from its JSON, with every check: shape, version, at most 20 steps, kinds `run` and `pause`, only the
    `{vehicle}` and `{newest_scan}` placeholders, each command in one of the three classes and without `--yes`,
    `--apply` or `--odometer`, no full VIN in any text. Raises `UserError` naming why."""
    if not isinstance(data, dict):
        raise _bad("it is not a JSON object")
    unknown = sorted(set(data) - set(TOP_KEYS))
    if unknown:
        raise _bad(f"unknown keys {', '.join(unknown)} (known: {', '.join(TOP_KEYS)})")
    version = data.get("version")
    if type(version) is not int or version != VERSION:
        raise _bad(f"version {data.get('version')!r}, and this autodiag reads version {VERSION}")
    reason = _free_text(data.get("reason"), "reason")
    if not reason.strip():
        raise _bad("it has no reason")
    needs = data.get("needs", [])
    if not isinstance(needs, list):
        raise _bad("`needs` is not a list")
    needs = [_free_text(n, "needs line") for n in needs]
    raw_steps = data.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise _bad("it has no steps")
    if len(raw_steps) > MAX_STEPS:
        raise _bad(f"{len(raw_steps)} steps, and a plan holds at most {MAX_STEPS}")
    steps = _check_steps(raw_steps)
    saved = data.get("saved")
    if not isinstance(saved, str) or _saved_date(saved) is None:
        raise _bad("no `saved` date (YYYY-MM-DDTHH:MM:SS)")
    saved_by = data.get("saved_by")
    if not isinstance(saved_by, str) or not SAVED_BY.match(saved_by):
        raise _bad("`saved_by` is neither `agent` nor `runbook:<name>`")
    source = data.get("source")
    if source is not None and (
        not isinstance(source, dict)
        or set(source) != set(SOURCE_KEYS)
        or not all(isinstance(v, str) and v for v in source.values())
    ):
        raise _bad('`source` is not null or {"runbook": ..., "option": ...}')
    return Plan(reason, tuple(needs), steps, saved, saved_by, source)


def _check_steps(raw_steps: list[Any]) -> tuple[Step, ...]:
    """Every step checked. Refused steps: one `UserError` (the first one's kind) whose cause names each refused step,
    with `refusals`, one `{"step", "why", "fix"}` per refused step."""
    steps, refusals, first = [], [], None
    for i, raw in enumerate(raw_steps, 1):
        try:
            steps.append(_check_step(i, raw))
        except UserError as err:
            first = first or err
            refusals.append({"step": i, "why": runbooks.mask_vins(err.cause), "fix": err.fix})
    if first is None:
        return tuple(steps)
    cause = " ".join(f"Step {r['step']}: {r['why']}" for r in refusals)
    combined = type(first)(first.error, cause, first.fix)
    combined.refusals = refusals  # type: ignore[attr-defined]
    raise combined


def _check_step(i: int, raw: Any) -> Step:
    if not isinstance(raw, dict):
        raise _bad("it is not a JSON object")
    known = STEP_KEYS.get(raw.get("kind"), STEP_KEYS["run"])
    unknown = sorted(set(raw) - set(known))
    if unknown:
        raise _bad(f"unknown keys {', '.join(unknown)} for a `{raw.get('kind')}` step (known: {', '.join(known)})")
    for key in ("text", "command"):
        if key in raw:
            _free_text(raw[key], key)
    for key in ("text", "command"):
        others = set(runbooks.PLACEHOLDER.findall(raw.get(key) or "")) - set(runbooks.BUILT_INS)
        if others:
            names = ", ".join("{" + p + "}" for p in sorted(others))
            raise _bad(f"it uses {names}; a saved step may only use {{vehicle}} and {{newest_scan}}")
    if raw.get("kind") == "run" and isinstance(raw.get("command"), str):
        raw = {**raw, "command": tie_to_car(raw["command"])}
    try:
        (step,) = runbooks.parse_steps([raw], runbooks.PLAN, check=runbooks.check_plan_command)
    except runbooks.BadSteps as err:
        raise _bad(err.what) from None
    return step


def _not_its_car(cmd: str, what: str, fix: str) -> GuardRefusal:
    return GuardRefusal(
        "plan_other_car",
        runbooks.mask_vins(f"The saved step `autodiag {cmd}` {what}, and a plan only works on its own car."),
        fix,
    )


def _parse(argv: list[str]) -> Any:
    """`argv` parsed by the command's own parser (nothing runs). A step that doesn't parse is refused."""
    from autodiag.cli import build_parser  # here, not at the top: the CLI imports every command, `next` among them

    if any(_asks_help(a) for a in argv):
        raise _bad("a step can't ask for help (-h or --help); run `autodiag <command> --help` by hand")
    try:
        # Quiet while checking: a parser that still prints (help, version) must never reach the caller's output.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return build_parser().parse_args(argv)
    except UsageError as err:
        raise _bad(f"`autodiag {shlex.join(argv)}` doesn't parse ({err.cause})") from None
    except SystemExit:
        raise _bad(f"`autodiag {shlex.join(argv)}` asks the parser to print and stop, not to run") from None


def _asks_help(token: str) -> bool:
    """`--help` (any `=` form), or a short-option cluster holding h (`-h`, `-hx`, `-xh`)."""
    if token.startswith("--"):
        return token.split("=", 1)[0] == "--help"
    return token.startswith("-") and "h" in token[1:]


def _join(argv: list[str]) -> str:
    return " ".join(t if runbooks.PLACEHOLDER.fullmatch(t) else shlex.quote(t) for t in argv)


def tie_to_car(command: str) -> str:
    """`command` tied to the plan's car, read from the command's own parser: the car (`--vehicle`, or the argument
    that names it) must be `{vehicle}` and is added when missing; a file argument must be `{newest_scan}` or a bare
    file name. Anything else is refused."""
    try:
        argv = shlex.split(command)
    except ValueError:
        return command  # the step parser names the split error
    cmd = argv[0] if argv else ""
    how = CAR_ARGS.get(cmd)
    if how is None:
        return command
    if how == "refused":
        raise _not_its_car(cmd, "makes or names another car", "Make a car by hand with `autodiag car new`.")
    if how == "action-car":
        try:
            ns = _parse(argv)
        except UserError:
            # retry with the plan's car only when no car was given (nothing, or an option, after the action); a step
            # that names its car and fails for another reason keeps its own refusal (audit C-13)
            if len(argv) < 2 or argv[1].startswith("-") or (len(argv) > 2 and not argv[2].startswith("-")):
                raise
            argv = [*argv[:2], "{vehicle}", *argv[2:]]  # no car given: the plan's car, right after the action
            ns = _parse(argv)
        if ns.car != "{vehicle}":
            raise _not_its_car(
                cmd, f"names {ns.car}", f"Write `{cmd} {ns.action} {{vehicle}}`, filled in when it runs."
            )
    elif how == "cars":
        ns = _parse(argv)
        if "{vehicle}" not in ns.cars:
            raise _not_its_car(cmd, "doesn't include the plan's car", "Add {vehicle} to the cars it compares.")
    else:
        ns = _parse(argv)
        dest = "vehicle" if how == "option" else how
        want = "{newest_scan}" if how == "scan" else "{vehicle}"
        if how == "car" and ns.vehicle is not None:  # report --vehicle: the option names the car
            if ns.vehicle != want:
                raise _not_its_car(
                    cmd,
                    f"names --vehicle {ns.vehicle}",
                    "Write --vehicle {vehicle} (filled with the plan's car when it runs), or leave --vehicle out.",
                )
        elif getattr(ns, dest) is None and not (cmd == "triage" and ns.codes):
            argv = [*argv, "--vehicle", want] if how == "option" else [*argv, want]
            ns = _parse(argv)
        value = getattr(ns, dest)
        if value is not None and value != want:
            if how == "option":
                raise _not_its_car(
                    cmd,
                    f"names --vehicle {value}",
                    "Write --vehicle {vehicle} (filled with the plan's car when it runs), or leave --vehicle out.",
                )
            raise _not_its_car(cmd, f"names {value}", f"Write `{cmd} {want}`, filled in when it runs.")
    _check_paths(cmd, ns, argv)
    return _join(argv) if argv != shlex.split(command) else command


def _check_paths(cmd: str, ns: Any, argv: list[str]) -> None:
    given = {*argv, *(a.split("=", 1)[1] for a in argv if a.startswith("--") and "=" in a)}
    for dest in PATH_ARGS.get(cmd, ()):
        value = getattr(ns, dest, None)
        if not isinstance(value, str) or value == "{newest_scan}" or value not in given:  # not given: the default
            continue
        if "/" in value or "\\" in value or value.startswith((".", "~")):
            raise _not_its_car(
                cmd,
                f"names the file {value}, which could be outside this car's folder",
                "Use {newest_scan}, or the file's bare name in this car's folder, or leave it out for the newest.",
            )


def read(vdir: Path) -> Plan | None:
    """The car's saved plan, checked. None when there is none; `UserError` when it fails a check."""
    path = plan_path(vdir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _bad(f"{path.name} can't be read as JSON ({type(exc).__name__})") from None
    return check(data)


def read_raw(vdir: Path) -> Any:
    """The saved plan's JSON as it is, unchecked (to show or report a refused plan). None when there is none."""
    path = plan_path(vdir)
    try:
        return masked(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else None
    except (OSError, ValueError):
        return {"unreadable": PLAN_FILE}


def save(vdir: Path, plan: Plan) -> None:
    path = plan_path(vdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    home.replace_text(path, json.dumps(plan.to_json(), indent=2, ensure_ascii=False) + "\n")


def remove(vdir: Path) -> None:
    plan_path(vdir).unlink(missing_ok=True)


def make(
    reason: str,
    needs: list[str],
    steps: list[dict[str, Any]],
    saved_by: str = "agent",
    source: dict[str, str] | None = None,
) -> Plan:
    """A new plan stamped now, through every check."""
    data = {
        "version": VERSION,
        "reason": reason,
        "needs": needs,
        "steps": steps,
        "saved": now_stamp(),
        "saved_by": saved_by,
        "source": source,
    }
    return check(data)


def from_option(
    runbook: str, label: str, needs: tuple[str, ...], steps: tuple[Step, ...], answers: Mapping[str, Any]
) -> Plan:
    """The plan for a runbook's `choose` option: its `run` and `pause` steps with the answers filled in (its asks
    are already answered). Any other kind of step can't be saved."""
    out: list[dict[str, Any]] = []
    for s in steps:
        if s.kind == "ask":
            continue
        if s.kind not in ("run", "pause"):
            raise _bad(f"it can't hold a `{s.kind}` step (only run and pause)")
        values = {k: v for k, v in answers.items() if v is not None}
        item: dict[str, Any] = {"kind": s.kind, "text": runbooks.fill(s.text, values)}
        if s.kind == "run":
            argv = s.argv(None, None, values)
            item["command"] = " ".join(t if runbooks.PLACEHOLDER.fullmatch(t) else shlex.quote(t) for t in argv)
        out.append(item)
    if not any(s["kind"] == "run" for s in out):
        raise _bad("it would have no `run` step")
    return make(label, list(needs), out, f"runbook:{runbook}", {"runbook": runbook, "option": label})


# ---- what a step will do, for this car ----


def describe(plan: Plan, vehicle: str, newest_scan: str | None) -> list[dict[str, Any]]:
    """Per step: kind, text, and for `run` its class, reason, confirm (`none`, `yes-in-chat`, `go-only`), the
    command filled in for this car (None if a value is missing, with `missing` saying which) and the exact command
    to run after a yes (the approval flag added where it applies)."""
    out = []
    for i, s in enumerate(plan.steps, 1):
        text = runbooks.fill(s.text, runbooks.values_of(vehicle, newest_scan, None))
        item: dict[str, Any] = {"step": i, "kind": s.kind, "text": text}
        if s.kind == "run":
            item.update(fill(s, vehicle, newest_scan))
        out.append(item)
    return out


def fill(step: Step, vehicle: str, newest_scan: str | None) -> dict[str, Any]:
    """A `run` step's class, reason, confirm and filled command. A filled command outside the classes raises."""
    cls, reason = step_class(step)
    item: dict[str, Any] = {
        "saved_command": step.command,
        "class": cls,
        "reason": reason,
        "confirm": runbooks.CLASS_CONFIRM[cls],
        "command": None,
        "command_after_yes": None,
        "missing": None,
    }
    if newest_scan is None and "{newest_scan}" in (step.command or ""):
        item["missing"] = "no scan saved"
        return item
    argv = step.argv(vehicle, newest_scan)
    if runbooks.classify_plan_argv(argv)[0] != cls:  # a filled value must never change what the step is
        raise GuardRefusal(
            "plan_not_allowed", f"The step `autodiag {shlex.join(argv)}` changes class once filled in.", FIX
        )
    item["command"] = "autodiag " + shlex.join(argv)
    flag = runbooks.CONFIRM_FLAGS.get(argv[0])
    item["command_after_yes"] = item["command"] + (f" {flag}" if flag else "")
    return item


def asks_line(plan: Plan) -> str:
    """Which steps will ask before they run, in plain words."""
    asks = []
    for i, s in enumerate(plan.steps, 1):
        if s.kind != "run":
            continue
        cls, cmd = step_class(s)[0], (s.command or "").split()[0]
        if cls == "DATA_HOME_WRITES":
            asks.append(f"step {i} ({cmd}) asks y/N")
        elif cls == "CAR_WRITES":
            asks.append(f"step {i} ({cmd}) needs a typed yes, only in `autodiag go`")
    return "; ".join(asks) if asks else "no step asks first"


def age_text(plan: Plan) -> str:
    age = plan.age_days()
    day = plan.saved[:10]
    if age is None:
        return f"saved {day}"
    if age < 0:
        return f"saved {day}, a date in the future"
    when = "today" if age == 0 else ("1 day ago" if age == 1 else f"{age} days ago")
    return f"saved {day}, {when}"


def summary_lines(vdir: Path, age: bool = True) -> list[str]:
    """Short lines on the saved plan for the car file (`age` False: the saved date only, no clock-dependent words)
    and the agent prompt. Empty when there is none."""
    try:
        plan = read(vdir)
    except UserError as err:
        return [f"Refused saved plan: {err.cause} {err.fix}"]
    if plan is None:
        return []
    lines = [f"{plan.reason} ({age_text(plan) if age else 'saved ' + plan.saved[:10]})."]
    note = plan.stale_note() if age else None
    if note:
        lines.append(note)
    if plan.needs:
        lines.append(f"Needs: {'; '.join(plan.needs)}.")
    lines.append(f"Asks first: {asks_line(plan)}.")
    return lines
