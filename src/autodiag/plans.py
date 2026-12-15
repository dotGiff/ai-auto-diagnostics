"""A car's saved next step: `runs/next.json` in the car's folder, one plan per car.

An agent saves it (`autodiag next set`) when a session decided the next test, and a runbook saves it when a test
picked from a `choose` menu didn't finish. `autodiag go continue` offers it first; an agent runs it from
`autodiag next show --json`. Steps use the runbook step format, kinds `run` and `pause` only, parsed by
`runbooks.parse_steps`, and every `run` command is in one of the allow-list's three classes
(`runbooks.classify_plan_argv`). Only `{vehicle}` and `{newest_scan}` stay in the file; they are filled when the
step runs. No VIN or other personal data: free text holding a full VIN is refused.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autodiag import home, runbooks
from autodiag.contract import DataError, GuardRefusal, UserError
from autodiag.runbooks import Step

PLAN_FILE = "next.json"
VERSION = 1
MAX_STEPS = 20
STALE_DAYS = 30
TOP_KEYS = ("version", "reason", "needs", "steps", "saved", "saved_by", "source")
STEP_KEYS = ("kind", "text", "command")
SOURCE_KEYS = ("runbook", "option")
SAVED_BY = re.compile(r"^(agent|runbook:[a-z][a-z0-9-]*)$")
FIX = "Fix the plan and save it with `autodiag next set`, or delete the saved one with `autodiag next drop`."


def plan_path(vdir: Path) -> Path:
    return vdir / "runs" / PLAN_FILE


def now_stamp() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _bad(what: str) -> DataError:
    return DataError("bad_plan", f"The next-step plan is refused: {what}.", FIX)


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
        age = self.age_days(today)
        return age is not None and age > STALE_DAYS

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
    if data.get("version") != VERSION:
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
    steps = tuple(_check_step(i, raw) for i, raw in enumerate(raw_steps, 1))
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


def _check_step(i: int, raw: Any) -> Step:
    if not isinstance(raw, dict):
        raise _bad(f"step {i} is not a JSON object")
    unknown = sorted(set(raw) - set(STEP_KEYS))
    if unknown:
        raise _bad(f"step {i} has unknown keys {', '.join(unknown)} (known: {', '.join(STEP_KEYS)})")
    for key in ("text", "command"):
        if key in raw:
            _free_text(raw[key], f"step {i} {key}")
    for key in ("text", "command"):
        others = set(runbooks.PLACEHOLDER.findall(raw.get(key) or "")) - set(runbooks.BUILT_INS)
        if others:
            names = ", ".join("{" + p + "}" for p in sorted(others))
            raise _bad(f"step {i} uses {names}; a saved step may only use {{vehicle}} and {{newest_scan}}")
    try:
        (step,) = runbooks.parse_steps([raw], runbooks.PLAN, check=runbooks.check_plan_command)
    except runbooks.BadSteps as err:
        raise _bad(f"step {i}: {err.what}") from None
    return step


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
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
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
    when = "today" if age <= 0 else ("1 day ago" if age == 1 else f"{age} days ago")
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
    if age and plan.stale():
        lines.append(f"Over {STALE_DAYS} days old: it may be out of date.")
    if plan.needs:
        lines.append(f"Needs: {'; '.join(plan.needs)}.")
    lines.append(f"Asks first: {asks_line(plan)}.")
    return lines
