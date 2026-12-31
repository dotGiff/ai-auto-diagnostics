"""`autodiag go`: a guided runbook for a person at a terminal. It asks for what it needs, runs each step's autodiag
command in order, pauses for the physical steps, and ends by saving a prompt for an agent and offering to open one.

Interactive only: it needs a terminal, and `--json` is refused. `--plan` prints the steps and runs nothing (with
`--json`, a list of steps; asks show as asks). Agents call the plain commands. Runbooks are data
(autodiag/runbooks/*.toml). A step may only call a command on the runbook allow-list: commands that read, and named
writes to the data home (never to the car). Answers to a runbook's questions are kept per car in
`runs/answers.toml` and offered next time, except the odometer and prices; a full VIN is never kept.

The car's saved next step (`runs/next.json`, `autodiag next`): a test picked from a menu that didn't finish is saved
as the plan, and the same test run to the end clears it. `go continue` offers the plan before its menu; a step that
writes asks first (y/N for the data home, a typed "yes" for the car), showing the exact command and the allow-list's
reason, and only then gets its approval flag. Every step ran: the plan is cleared. Otherwise it is kept whole."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import functools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from autodiag import config, home, menus, plans, report, runbooks, term
from autodiag.contract import Command, DataError, ExitCode, GuardRefusal, Result, StopSignal, UsageError, UserError
from autodiag.drive import unfiled
from autodiag.menus import Option
from autodiag.runbooks import Runbook, Step
from autodiag.skill_files import skills_dir

RESULT_KEYS = ("runbook", "vehicle", "mode", "steps", "prompt_file", "agent")
ANSWERS_FILE = "answers.toml"
PAUSE_KEYS = "Press Enter (nothing typed) when done, s to skip, q to quit"
QUIT = Option("q", "Quit")
YES = Option("y", "Yes", also=("yes",))
NO = Option("n", "No", also=("no",))
PLAN_RUNBOOK = "continue"  # the runbook whose menu offers the car's saved plan first


class _Quit(Exception):
    """The person typed q."""


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("runbook", nargs="?", help=f"which runbook (runbooks: {', '.join(runbooks.names())})")
    parser.add_argument("--vehicle", metavar="NAME", help="the car's folder name (default: it asks)")
    parser.add_argument("--plan", action="store_true", help="print the steps and run nothing")
    parser.add_argument("--no-agent", action="store_true", help="save the agent prompt but don't offer to open it")


# ---- seams the tests replace ----


def run_command(argv: list[str], data_home: Path) -> int:
    """Run `autodiag <argv>` as a child process in the data home, its output going straight to the terminal.
    Returns its exit code.

    Ctrl-C reaches the child too (same terminal); this waits for it to finish what it saves on Ctrl-C, then raises
    KeyboardInterrupt. SIGTERM (StopSignal) reaches only go, so it is passed on to the child first; a closed
    terminal's SIGHUP already reaches the child (same process group)."""
    env = {**os.environ, home.ENV_HOME: str(data_home)}
    if not term.active():  # go is plain (--plain, NO_COLOR or not a terminal): so are its steps
        env["NO_COLOR"] = "1"
    child = subprocess.Popen([sys.executable, "-m", "autodiag", *argv], env=env, cwd=data_home)
    try:
        return child.wait()
    except KeyboardInterrupt as ex:
        if isinstance(ex, StopSignal) and ex.signum == signal.SIGTERM:
            child.send_signal(ex.signum)
        while True:
            try:
                child.wait()
                break
            except KeyboardInterrupt:
                continue
        raise


def launch_agent(argv: list[str], cwd: Path) -> int:
    """Start the agent in the foreground, in the data home."""
    return subprocess.run(argv, cwd=cwd, check=False).returncode


def ask(prompt: str, menu: Callable[[], str] | None = None) -> str:
    """The person's answer, typed at `prompt` or picked from `menu`. End of input or Ctrl-C means quit (`q`)."""
    try:
        if menu is not None:
            return menu().strip()
        return (term.ask(prompt) if term.active() else input(prompt)).strip()
    except (EOFError, KeyboardInterrupt):
        say("")
        return "q"


def say(text: str = "") -> None:
    if term.active():
        term.say(text)
    else:
        print(text, flush=True)


def is_terminal() -> bool:
    return sys.stdin.isatty()


def _until(
    prompt: str,
    ok: Callable[[str], bool],
    valid: str,
    options: Sequence[Option] = (),
    question: str = "",
    start: int = 0,
    listed: bool = False,
) -> str:
    """Ask until `ok(answer)`. A wrong answer says what is allowed (`valid`) and asks again.

    On a terminal that can draw one, `options` show as an arrow-key menu under `question`, with option `start`
    highlighted; its answers go through the same `ok`. Otherwise the answer is typed at `prompt`, as always, after a
    list of the options when they are `listed` (a numbered list; q is named in the prompt)."""
    menu = None
    if options and menus.usable():
        if question:
            say(question)
        menu = functools.partial(menus.pick, options, start, early_enter=ok(""))
    elif listed:
        for opt in options:
            if opt is not QUIT:
                say(f"  {opt.line}")
    while True:
        answer = ask(prompt, menu)
        if ok(answer):
            return answer
        say(f"{answer!r} isn't an answer here. {valid}.")


# ---- plan ----

BLANKS = {"vehicle": "<vehicle>", "newest_scan": "<newest scan>"}


def _blank(key: str) -> str:
    return BLANKS.get(key, f"<{key}>")


def _shown(step: Step, values: dict[str, Any]) -> str | None:
    """The step's command line for the plan or the record. A value not known yet shows as `<key>`."""
    if step.command is None:
        return None
    out = []
    for token in shlex.split(step.command):
        whole = runbooks.PLACEHOLDER.fullmatch(token)
        if whole:
            value = values.get(whole.group(1))
            if value is None:
                out.append(_blank(whole.group(1)))
            else:
                out.extend(shlex.quote(v) for v in (value if isinstance(value, list) else [value]))
            continue
        quoted = shlex.quote(runbooks.fill(token, values))
        out.append(runbooks.PLACEHOLDER.sub(lambda m: _blank(m.group(1)), quoted))
    return "autodiag " + " ".join(out)


def _fill_text(text: str | None, values: dict[str, Any]) -> str:
    return runbooks.fill(text or "", values, blank="<{}>").replace("<newest_scan>", "<newest scan>")


def _plan_steps(steps: tuple[Step, ...], values: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for s in steps:
        item: dict[str, Any] = {"kind": s.kind, "text": _fill_text(s.text, values), "command": _shown(s, values)}
        if s.kind == "ask":
            item.update(key=s.key, check=s.check, default=s.default, optional=s.optional, remember=s.remember)
        if s.kind == "car":
            item["name_key"] = s.name_key
        if s.confirm:
            item["confirm"] = _fill_text(s.confirm, values)
        if s.kind == "when":
            item["file"] = s.file
            item["key"] = s.key
            item["steps"] = _plan_steps(s.steps, values)
        if s.kind == "choose":
            needs = s.option_needs or ((),) * len(s.options)
            item["options"] = [
                {"label": label, "needs": list(need), "steps": _plan_steps(sub, values)}
                for (label, sub), need in zip(s.options, needs, strict=True)
            ]
        if s.kind == "show":
            item["show"] = s.show
        if s.kind == "agent":
            item["task"] = _fill_text(s.task, values) if s.task else None
        out.append(item)
    return out


def _plan_text(rb: Runbook, steps: list[dict[str, Any]], vehicle: str | None) -> str:
    car = {"new": "made by the run", "none": "none needed until a step names one"}.get(rb.car, "asked when it runs")
    lines = [f"{rb.name}: {rb.title}", rb.summary, f"Car: {vehicle or car}", ""]

    def add(items: list[dict[str, Any]], indent: str, numbered: bool) -> None:
        for i, item in enumerate(items, 1):
            head = f"{indent}{i}. " if numbered else f"{indent}- "
            if item["kind"] == "ask":
                bits = [item["check"]]
                if item["optional"]:
                    bits.append("optional")
                if item["default"] is not None:
                    bits.append(f"default {item['default']}")
                lines.append(f"{head}[ask] {{{item['key']}}}: {item['text']} ({', '.join(bits)})")
                continue
            body = item["command"] or item["text"]
            lines.append(f"{head}[{item['kind']}] {body}")
            if item["command"] and item["text"]:
                lines.append(f"{indent}   {item['text']}")
            if item.get("confirm"):
                lines.append(f"{indent}   asks first: {item['confirm']} [y/N]")
            if item["kind"] == "when":
                cond = f"{item['file']} exists" if item["file"] else f"{{{item['key']}}} was answered"
                lines.append(f"{indent}   only if {cond}:")
                add(item["steps"], indent + "   ", False)
            for opt in item.get("options", []):
                need = f" (needs: {'; '.join(opt['needs'])})" if opt["needs"] else ""
                lines.append(f"{indent}   option: {opt['label']}{need}")
                add(opt["steps"], indent + "     ", False)
            if item["kind"] == "choose":
                lines.append(f"{indent}   option: none, hand off to the agent")
            if item.get("task"):
                lines.append(f"{indent}   the agent starts with: {item['task']}")

    add(steps, "", True)
    lines += ["", f"Run it: autodiag go {rb.name}"]
    return "\n".join(lines)


# ---- cars ----


def _is_long(name: str) -> bool:
    """A name with the folder in front, which says which of two cars of one name it is."""
    kind, slash, _ = name.partition("/")
    return bool(slash) and kind in (home.VEHICLES_DIR, home.LISTINGS_DIR)


def _twins(h: Path, folder: Path) -> list[Path]:
    """The other saved cars whose folder has the same name, in any case."""
    return [p for p, _ in home.car_folders(h) if p != folder and p.name.casefold() == folder.name.casefold()]


def car_dir(h: Path, name: str, listings: bool = False) -> Path:
    """A saved car's folder, by any name `home.resolve_vehicle` takes. Owned cars only, unless `listings`: then a
    listing too. Unknown: an error naming the cars."""
    try:
        found = home.resolve_vehicle(h, name, listings=True)
    except DataError:
        found = None
    if found and (listings or found.parent == home.vehicles_dir(h)):
        return found
    if found:
        raise DataError(
            "listing_not_used",
            f"{name!r} is a listing (a car you are looking at), and this runbook works on cars you own.",
            "Pick a car you own, or for a listing run `autodiag go buy` (part B at the car) or `autodiag go compare`.",
        )
    known = _cars(h, listings)
    where = f"{home.vehicles_dir(h)} or {home.listings_dir(h)}" if listings else str(home.vehicles_dir(h))
    raise DataError(
        "no_vehicle",
        f"There is no car named {name!r} in {where} (cars: {', '.join(known) if known else 'none yet'}).",
        "Check the name, or make the car first (a listing: `autodiag go buy`, part A).",
    )


def step_name(h: Path, folder: Path) -> str:
    """The car's name for a step's command: with its folder when another car has the name too, as the purchase
    commands look among listings first and the car commands among owned cars."""
    return f"{folder.parent.name}/{folder.name}" if _twins(h, folder) else folder.name


def _car(h: Path, name: str, listings: bool = False) -> str:
    """The name the run goes by for the car named with --vehicle: its folder's own. With `listings`, a name used by
    both an owned car and a listing is refused: the steps of one run would land in two folders."""
    folder = car_dir(h, name, listings)
    if _is_long(name):
        return f"{folder.parent.name}/{folder.name}"
    if listings and (twins := _twins(h, folder)):
        owned, listing = (folder, twins[0]) if folder.parent == home.vehicles_dir(h) else (twins[0], folder)
        raise DataError(
            "car_name_clash",
            f"{name!r} is both a car you own ({owned}) and a listing ({listing}), so the steps would use two folders.",
            f"Say which one you mean: {step_name(h, owned)} or {step_name(h, listing)}.",
        )
    return folder.name


def _cars(h: Path, listings: bool = False) -> list[str]:
    """Every car name: owned cars, then (with `listings`) listings. A name both have is given with its folder."""
    return [
        step_name(h, folder) if listings else folder.name for folder, owned in home.car_folders(h) if owned or listings
    ]


def _pick_runbook() -> Runbook:
    books = runbooks.all_runbooks()
    say("Runbooks:")
    options = [*(Option(str(i), f"{rb.name}: {rb.title}") for i, rb in enumerate(books, 1)), QUIT]
    numbers = f"Type a number from 1 to {len(books)}, or q to quit"
    prompt = f"Pick one [1-{len(books)}, q to quit]: "
    answer = _until(prompt, lambda a: _in_range(a, 1, len(books)), numbers, options, listed=True)
    if answer.lower() == "q":
        raise _Quit
    return books[int(answer) - 1]


def _in_range(answer: str, low: int, high: int) -> bool:
    return answer.lower() == "q" or (answer.isdigit() and low <= int(answer) <= high)


def _pick_vehicle(h: Path, flag: str | None, listings: bool = False) -> str:
    if flag:  # never the default vehicle: a runbook passes this name on to commands that read the car
        car = _car(h, flag, listings)  # an unknown name is an error that lists the cars
        say(f"Car: {car} (from --vehicle).")
        return car
    cars = _cars(h, listings)
    if not cars:
        raise UsageError(
            "no_vehicles",
            f"There are no cars in {home.vehicles_dir(h)} yet.",
            "Make one with `autodiag car new <name> --year ... --make ... --model ...`, then run this again.",
        )
    say("Which car?")
    options = []
    for i, name in enumerate(cars, 1):
        mark = "" if car_dir(h, name, True).parent == home.vehicles_dir(h) else " (listing)"
        options.append(Option(str(i), f"{name}{mark}"))
    numbers = f"Type a number from 1 to {len(cars)}, or q to quit"
    prompt = f"Pick one [1-{len(cars)}, q to quit]: "
    answer = _until(prompt, lambda a: _in_range(a, 1, len(cars)), numbers, [*options, QUIT], listed=True)
    if answer.lower() == "q":
        raise _Quit
    say(f"Car: {cars[int(answer) - 1]}.")
    return cars[int(answer) - 1]


# ---- file times ----

# A file name's date, then its time as a `_HHMM` token (exactly 4 digits, a valid time) in one of two places:
# - right after the date: what autodiag writes when the plain name is taken (`scan_2026-12-05_0930.json`,
#   `enhanced_2026-12-05_0930.md`, `2026-12-05_0930_idle.csv`, `2026-12-05_0930_charging.csv`);
# - the last 4-digit token of the test part, with only lowercase words after it: the old tool's names, kept by
#   `migrate` (`2026-12-05_test_drive_1344.csv`, `2026-12-05_test_drive_1344_obd.out`).
# Never a 6-digit run (`..._111833_...`) or a token with letters (`82on`). A test whose own name ends in 4 digits
# (`idle_2000`) reads as a time (20:00): an accepted risk, since no autodiag test is named that way.
_NAME_DATE = re.compile(r"^(?:[a-z]+_)?(\d{4}-\d{2}-\d{2})(?=_|\.|$)")
_HHMM = re.compile(r"^([01]\d|2[0-3])([0-5]\d)$")
_WORD = re.compile(r"^[a-z]+$")


def _name_hhmm(rest: list[str]) -> str | None:
    """The time token among the `_`-separated parts after the date, by the rule above."""
    if rest and _HHMM.match(rest[0]):
        return rest[0]
    i = len(rest)
    while i > 0 and _WORD.match(rest[i - 1]):
        i -= 1
    if i >= 2 and _HHMM.match(rest[i - 1]):  # a test name before it, only words after it
        return rest[i - 1]
    return None


def _name_time(path: Path) -> tuple[dt.datetime, bool] | None:
    """The date (and time, when the name has one) in a file name. The bool says whether the name had a time.
    None when the name has no date."""
    base = path.name.split(".", 1)[0]
    m = _NAME_DATE.match(base)
    if not m:
        return None
    try:
        day = dt.datetime.strptime(m.group(1), "%Y-%m-%d")
    except ValueError:
        return None
    rest = [x for x in base[m.end() :].split("_") if x]
    hhmm = _name_hhmm(rest)
    if hhmm is not None:
        return day.replace(hour=int(hhmm[:2]), minute=int(hhmm[2:])), True
    return day, False


def _file_time(path: Path) -> tuple[dt.datetime, str]:
    """When the file was made, for ordering and showing: the name's date and time, else the file time, marked
    ", file time". A copied file's file time is the copy's, so the name wins."""
    named = _name_time(path)
    if named is not None:
        when, has_time = named
        return when, when.strftime("%Y-%m-%d %H:%M") if has_time else when.strftime("%Y-%m-%d")
    when = dt.datetime.fromtimestamp(path.stat().st_mtime)
    return when, when.strftime("%Y-%m-%d %H:%M") + ", file time"


def _newest(folder: Path, pattern: str = "*") -> Path | None:
    """The newest file: by the name's date and time; names with the same date and no time, by file time."""
    files = [p for p in folder.glob(pattern) if p.is_file()]
    return max(files, key=lambda p: (_file_time(p)[0], p.stat().st_mtime, p.name)) if files else None


def _scan_date(scan: Path) -> str:
    """`scan_2026-12-12_0930.json` -> `2026-12-12 09:30`."""
    return _file_time(scan)[1]


def _newest_scan(vdir: Path | None) -> Path | None:
    return _newest(vdir / "scans", "scan_*.json") if vdir else None


# ---- answers ----


def _read_answers(path: Path) -> dict[str, str]:
    try:
        table = tomllib.loads(path.read_text(encoding="utf-8")).get("answers")
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in table.items() if isinstance(v, str)} if isinstance(table, dict) else {}


def _write_answers(path: Path, answers: dict[str, str]) -> None:
    lines = [
        "# Answers `autodiag go` remembers for this car and offers next time. Never the odometer, a price or a full",
        "# VIN. Edit or delete freely.",
        "[answers]",
        *(f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(answers.items())),
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    home.replace_text(path, "\n".join(lines) + "\n")


# ---- the run ----


class _Run:
    def __init__(self, rb: Runbook, h: Path, vehicle: str | None) -> None:
        self.rb = rb
        self.home = h
        self.vehicle = vehicle
        self.vdir = car_dir(h, vehicle, rb.listings) if vehicle else None
        self.done: list[dict[str, Any]] = []
        self.count = 0
        self.scan_status: str | None = None  # this run's scan step: None if it hasn't come up
        self.answers: dict[str, str | list[str] | None] = {}
        self.asks: dict[str, Step] = {}  # the asks reached, in order
        self.task: str | None = None
        self.run_status: dict[int, str] = {}  # id of each `run` step reached -> how it ended

    # where things go: the car's folder, or (no car in a `car = "none"` runbook) the data home
    def runs_dir(self) -> Path:
        return (self.vdir or self.home) / "runs"

    def answers_path(self) -> Path | None:
        if self.vdir is None and self.rb.car != "none":
            return None  # a car not made yet: last time's answers were another car's
        return self.runs_dir() / ANSWERS_FILE

    def values(self) -> dict[str, Any]:
        scan = _newest_scan(self.vdir)
        newest = str(scan.relative_to(self.home)) if scan else None
        return runbooks.values_of(self.vehicle, newest, self.answers)

    def text(self, step: Step) -> str:
        return _fill_text(step.text, self.values())

    def missing(self, step: Step) -> str | None:
        """Why the step can't run: a value it needs that nobody gave. None if it can run."""
        values = self.values()
        for p in sorted(step.placeholders()):
            if values.get(p) is not None:
                continue
            if p == "vehicle":
                return "no car chosen yet"
            if p == "newest_scan":
                return "no scan saved"
            return f"{p} was left unknown"
        return None

    def record(self, step: Step, status: str, command: str | None = None) -> None:
        self.done.append({"text": self.text(step), "command": command, "status": status})
        if step.kind == "run":
            self.run_status[id(step)] = status
        if command is not None and step.command and step.command.split()[0] == "scan":
            self.scan_status = status

    def header(self, step: Step, extra: str = "") -> None:
        say("")
        say(f"Step {self.count}: {self.text(step)}{extra}")

    def steps(self, steps: tuple[Step, ...]) -> None:
        for step in steps:
            if step.kind == "agent":
                self.task = _fill_text(step.task, self.values()) if step.task else None
                return
            self.step(step)

    def step(self, step: Step) -> None:
        self.count += 1
        why = self.missing(step) if step.kind not in ("when", "choose") else None
        if why is not None:
            self.header(step)
            if why == "no scan saved":
                say("  No saved scan in scans/ yet, so this step is skipped.")
            else:
                say(f"  Skipped: {why}.")
            self.record(step, f"skipped: {why}", _shown(step, self.values()))
            return
        if step.kind in ("run", "car"):
            self.run(step)
        elif step.kind == "ask":
            self.ask(step)
        elif step.kind == "pause":
            say("")
            say(f"---- Step {self.count}: DO THIS ----")
            say(self.text(step))
            options = [Option("", "Done"), Option("s", "Skip this step"), QUIT]
            answer = _until(f"{PAUSE_KEYS}: ", lambda a: a.lower() in ("", "s", "q"), PAUSE_KEYS, options).lower()
            if answer == "q":
                self.record(step, "quit")
                raise _Quit
            self.record(step, "skipped" if answer == "s" else "done")
        elif step.kind == "show":
            self.header(step)
            if self.vdir is None:
                say("  No car chosen yet, so there is nothing to show.")
                self.record(step, "skipped: no car chosen yet")
                return
            self.show(step.show or "")
            self.record(step, "shown")
        elif step.kind == "when":
            self.when(step)
        elif step.kind == "choose":
            self.choose(step)

    def when(self, step: Step) -> None:
        if step.key is not None:
            ok, why = self.answers.get(step.key) is not None, f"{step.key} was not answered"
        elif self.vdir is None:
            ok, why = False, "no car chosen yet"
        else:
            ok, why = (self.vdir / (step.file or "")).is_file(), f"no {step.file}"
        if ok:
            self.header(step)
            self.steps(step.steps)
            return
        label = f"no {step.file} in the vehicle folder" if why == f"no {step.file}" else why
        self.header(step, f" Not needed: {label}.")
        self.record(step, f"not needed: {why}")

    def ask(self, step: Step) -> None:
        key = step.key or ""
        self.asks[key] = step
        self.header(step)
        path = self.answers_path()
        last = _read_answers(path).get(key) if path and step.remember else None
        default = last if last is not None and runbooks.validate(step.check, last) is not None else step.default
        keys = []
        if default is not None:
            keys.append(f"Enter for {default}")
            if step.optional:
                keys.append("- to leave it unknown")
        elif step.optional:
            keys.append("Enter to leave it unknown")
        keys.append("q to quit")
        what = runbooks.CHECK_HELP[step.check]
        if step.example is not None:
            what = what.split(", like ")[0] + f", like {step.example}"
        valid = f"Type {what}; {', '.join(keys)}"
        menu = None
        if (default is not None or step.optional) and menus.usable():  # else there is only text to type
            options = [Option("", default)] if default is not None else []
            if step.optional:
                options.append(Option("" if default is None else "-", "Leave it unknown"))
            hint = "Arrows and Enter, or type an answer: "
            menu = functools.partial(menus.pick, [*options, QUIT], hint=hint, free_text=True)
        while True:
            raw = ask(f"Answer ({', '.join(keys)}): ", menu)
            if raw.lower() == "q":
                self.record(step, "quit")
                raise _Quit
            if raw == "" and default is not None:
                raw = default
            if (raw == "" and default is None and step.optional) or (raw == "-" and step.optional):
                self.answers[key] = None
                self.record(step, "left unknown")
                return
            got = runbooks.validate(step.check, raw)
            if got is not None:
                self.answers[key] = got
                self.record(step, "answered")
                return
            if raw == "":
                say(f"This one needs an answer. {valid}.")
            elif step.check != "url" and runbooks.has_full_vin(raw):
                fix = "Type only the last 6 characters." if step.check == "vin-ending" else "Leave the VIN out."
                say(f"That looks like a full VIN, which autodiag never keeps. {fix}")
            else:
                say(f"{raw!r} isn't an answer here. {valid}.")

    def run(self, step: Step) -> None:
        values = self.values()
        argv = step.argv(self.vehicle, values["newest_scan"], self.answers)
        shown = "autodiag " + shlex.join(argv)
        self.header(step)
        try:  # again with the answers filled in: an answer must never widen what the step may run
            runbooks.check_argv(argv, self.rb.name, confirmed=step.confirm is not None)
        except GuardRefusal as err:
            say(f"  Refused: {err.cause} {err.fix}")
            self.record(step, "refused by the allow-list", _shown(step, values))
            return
        uses_scan = "{newest_scan}" in (step.command or "") or argv[0] == "fix-check"
        if uses_scan and self.scan_status not in (None, "ran"):
            say(f"  {self.old_scan_note()}")
        if step.confirm:
            yes = "Type y to go ahead; n or Enter to skip; q to quit"
            ok = ("", "y", "yes", "n", "no", "q")
            question = _fill_text(step.confirm, values)
            options = [YES, NO, QUIT]
            answer = _until(f"{question} [y/N] ", lambda a: a.lower() in ok, yes, options, question, start=1).lower()
            if answer == "q":
                self.record(step, "quit", shown)
                raise _Quit
            if answer not in ("y", "yes"):
                say("  Skipped.")
                self.record(step, "skipped: not confirmed", shown)
                return
        self.execute(step, argv, shown)

    def execute(self, step: Step, argv: list[str], shown: str, car_writes: bool = False) -> None:
        """Run the command, retrying or skipping on failure as the person says, and record how it ended. A command
        that writes to the car (`car_writes`) is retried only on a typed r: no menu, so a stray Enter can't."""
        while True:
            say(f"$ {shown}")
            before = self.elsewhere()
            try:
                code = run_command(argv, self.home)
            except StopSignal as ex:
                self.record(step, f"stopped ({ex})", shown)
                raise
            except KeyboardInterrupt:
                say("")
                say("Step stopped (Ctrl-C). Files it already wrote are kept.")
                keys = "Press Enter (nothing typed) to go on with the next step, q to quit"
                options = [Option("", "Go on with the next step"), QUIT]
                prompt = "Enter to go on with the next step, q to quit: "
                answer = _until(prompt, lambda a: a.lower() in ("", "q"), keys, options)
                if answer.lower() == "q":
                    self.record(step, "stopped (Ctrl-C), then quit", shown)
                    raise _Quit from None
                self.record(step, "stopped (Ctrl-C)", shown)
                return
            if code == 0:
                self.record(step, self.ran(before), shown)
                if step.kind == "car":
                    self.take_car(step)
                return
            say(f"That step failed (exit {code}). The error above says what to fix.")
            keys = "Type r to retry, s to skip, q to quit"
            options = () if car_writes else (Option("r", "Retry"), Option("s", "Skip this step"), QUIT)
            prompt = "r to retry, s to skip, q to quit: "
            answer = _until(prompt, lambda a: a.lower() in ("r", "s", "q"), keys, options).lower()
            if answer == "s":
                self.record(step, f"skipped after it failed (exit {code})", shown)
                if step.kind == "car":
                    self.take_car(step, failed=True)
                return
            if answer == "q":
                self.record(step, f"failed (exit {code}), then quit", shown)
                raise _Quit

    def elsewhere(self) -> set[str]:
        """What waits for its car, or was filed under a car that isn't this run's."""
        if self.vdir is None:
            return set()
        held = [p for p in home.unfiled_dir(self.home).glob("*") if p.is_dir() and not p.name.startswith(".")]
        others = [p for p, _ in home.car_folders(self.home) if p != self.vdir]
        return {f.name for d in [*held, *others] for f in (d / "logs").glob(f"*{unfiled.CAR}")}

    def ran(self, before: set[str]) -> str:
        """How a command that worked ended. What it saved can be of another car than this run's, or not be settled: the
        steps after it don't use it, so say so."""
        if not (self.elsewhere() - before):
            return "ran"
        say(f"  What that step saved is not under {self.vehicle}, so the steps after it don't use it: they go by what")
        say(f"  {self.vehicle} already had. To file it under another car: `autodiag car file --help`.")
        return f"ran, but what it saved is not under {self.vehicle}"

    def take_car(self, step: Step, failed: bool = False) -> None:
        """After a `car` step (run, or failed and skipped): its car is the run's car from here on. Only a folder of
        the kind the step deals in: an owned car for `car ...`, a listing for anything else (`scorecard init`,
        `scorecard status`). A folder of the other kind, both kinds under one name, or no folder at all stops the
        run: every step after this would use the wrong folder, or have none."""
        name = self.answers.get(step.name_key or "")
        if not isinstance(name, str):
            return
        owned_kind = shlex.split(step.command or "")[:1] == ["car"]
        owned, listing = home.vehicles_dir(self.home) / name, home.listings_dir(self.home) / name
        mine, other = (owned, listing) if owned_kind else (listing, owned)
        if mine.is_dir() and not other.is_dir():
            self.vehicle, self.vdir = name, mine
            say(f"  Car for the rest of this run: {name}" + (" (its folder already exists)." if failed else "."))
            return
        if mine.is_dir():
            say(f"  {name!r} is both a car you own and a listing, so the steps would use two folders.")
        elif other.is_dir():
            what, want = ("a listing", "a car you own") if owned_kind else ("a car you own", "a listing")
            say(f"  {name!r} is {what}, and this step needs {want}.")
        else:
            say(f"  There is no folder for {name!r}, so the steps after this would have no car.")
        suffix = "car" if owned_kind else "listing"
        say(f"  The run stops here. Run it again and pick another name, like {name}-{suffix}.")
        raise _Quit

    def old_scan_note(self) -> str:
        scan = _newest_scan(self.vdir)
        which = f"the scan from {_scan_date(scan)} ({scan.name})" if scan else "no scan at all"
        if self.scan_status.startswith("ran"):
            return f"Today's scan is not under {self.vehicle}, so this uses {which}."
        return f"Today's scan did not run ({self.scan_status}), so this uses {which}."

    def choose(self, step: Step) -> None:
        if self.rb.name == PLAN_RUNBOOK and self.vdir is not None and self.offer_plan():
            return
        self.header(step)
        needs = step.option_needs or ((),) * len(step.options)
        options = [
            Option(str(i), label + (f" (needs: {'; '.join(need)})" if need else ""))
            for i, ((label, _), need) in enumerate(zip(step.options, needs, strict=True), 1)
        ]
        options += [Option("0", "None, hand off to the agent"), QUIT]
        n = len(step.options)
        valid = f"Type a number from 0 to {n}, or q to quit"
        prompt = f"Pick one [0-{n}, q to quit]: "
        answer = _until(prompt, lambda a: _in_range(a, 0, n), valid, options, listed=True).lower()
        if answer == "q":
            self.record(step, "quit")
            raise _Quit
        if answer == "0":
            self.record(step, "chose none")
            return
        label, sub = step.options[int(answer) - 1]
        self.record(step, f"chose {label}")
        try:
            self.steps(sub)
        finally:
            self.after_option(label, needs[int(answer) - 1], sub)

    def after_option(self, label: str, needs: tuple[str, ...], sub: tuple[Step, ...]) -> None:
        """After a menu option: every `run` step ran, so a plan saved from this same option is done and cleared;
        otherwise (quit, skip, Ctrl-C, failed then skipped) the whole option is saved as the car's next step."""
        runs = [s for s in runbooks.walk(sub) if s.kind == "run"]
        if self.vdir is None or not runs:
            return
        source = {"runbook": self.rb.name, "option": label}
        if all(self.run_status.get(id(s)) == "ran" for s in runs):
            try:
                saved = plans.read(self.vdir)
            except UserError:
                return
            if saved is not None and saved.source == source:
                plans.remove(self.vdir)
                say(f"  The saved next step ({label}) is done, so it is cleared.")
            return
        try:
            plan = plans.from_option(self.rb.name, label, needs, sub, self.answers)
        except UserError as err:
            say(f"  Not saved as the next step: {err.cause}")
            return
        plans.save(self.vdir, plan)
        say(f"  Saved as the next step for {self.vehicle}: {label}. `autodiag go continue` offers it next time.")

    # ---- the car's saved plan ----

    @property
    def plan_car(self) -> str:
        """The car's name in a saved plan's commands, the same as `next show` gives."""
        return step_name(self.home, self.vdir) if self.vdir else self.vehicle or ""

    def offer_plan(self) -> bool:
        """Offer the car's saved plan before the menu. True if it ran (the menu is skipped)."""
        assert self.vdir is not None
        try:
            plan = plans.read(self.vdir)
            if plan is not None:
                plans.describe(plan, self.plan_car, self.values()["newest_scan"])  # each step filled, checked
        except UserError as err:
            say("")
            say(runbooks.mask_vins(f"Refused: the saved next step can't run. {err.cause} {err.fix}"))
            return False
        if plan is None:
            return False
        say("")
        say(f"Last time you planned: {plan.reason} ({plans.age_text(plan)}).")
        if plan.needs:
            say(f"Needs: {'; '.join(plan.needs)}.")
        say(f"Asks first: {plans.asks_line(plan)}.")
        ok = ("", "y", "yes", "n", "no", "q")
        if plan.stale():
            say(plan.stale_note() or "")
            prompt, yes, start = "Run it now? [y/N] ", ("y", "yes"), 1
        else:
            prompt, yes, start = "Run it now? [Y/n] ", ("", "y", "yes"), 0
        valid, options = "Type y or n, or q to quit", [YES, NO, QUIT]
        answer = _until(prompt, lambda a: a.lower() in ok, valid, options, "Run it now?", start).lower()
        if answer == "q":
            raise _Quit
        if answer not in yes:
            return False
        self.run_plan(plan)
        return True

    def run_plan(self, plan: plans.Plan) -> None:
        assert self.vdir is not None
        runs = [s for s in plan.steps if s.kind == "run"]
        for s in plan.steps:
            if s.kind == "pause":
                self.step(s)
            else:
                self.plan_step(s)
        if all(self.run_status.get(id(s)) == "ran" for s in runs):
            try:
                still = plans.read(self.vdir)
            except UserError:
                still = None
            say("")
            if still is not None and still.saved == plan.saved:
                plans.remove(self.vdir)
                say("Every step of the saved plan ran, so it is cleared.")
            else:
                say("Every step of the saved plan ran. A newer plan was saved meanwhile, so that one is kept.")
        else:
            say("")
            say("Not every step of the saved plan ran, so the whole plan is kept for next time.")

    def plan_step(self, step: Step) -> None:
        """A saved plan's `run` step. One that writes is recorded (and so shown in the agent prompt) under the
        allow-list's reason, never its own text."""
        shown = step
        try:
            cls, reason = plans.step_class(step)
            if cls != "READ_ONLY":
                shown = dataclasses.replace(step, text=reason)
        except UserError:
            pass  # _plan_step refuses it
        try:
            self._plan_step(shown)
        finally:
            if id(shown) in self.run_status:
                self.run_status[id(step)] = self.run_status[id(shown)]

    def _plan_step(self, step: Step) -> None:
        """A saved plan's `run` step: checked again filled in; a write asks first, showing the exact command and the
        allow-list's reason (never the step's own text); the approval flag is added only after a yes."""
        self.count += 1
        values = {**self.values(), "vehicle": self.plan_car}
        try:
            info = plans.fill(step, self.plan_car, values["newest_scan"])
        except UserError as err:
            self.header(step)
            say(f"  Refused: {err.cause} {err.fix}")
            self.record(step, "refused by the allow-list", _shown(step, values))
            return
        if info["class"] == "READ_ONLY":
            if step.text.strip():
                self.header(step)
            else:
                say("")
                say(f"Step {self.count}: {info['command'] or step.command}")
        else:  # a step that writes shows only the command and the allow-list's reason, never its own text
            say("")
            say(f"Step {self.count}: a saved step that asks first.")
        if info["command"] is None:
            say(f"  Skipped: {info['missing']}.")
            self.record(step, f"skipped: {info['missing']}", _shown(step, values))
            return
        argv = step.argv(self.plan_car, values["newest_scan"])
        if info["class"] != "READ_ONLY":
            what = "writes to the car" if info["class"] == "CAR_WRITES" else "changes the car's records"
            say(f"  This step {what}: {info['reason']}.")
            say(f"  $ {info['command_after_yes']}")
            if info["class"] == "CAR_WRITES":  # always typed, never a menu
                answer = ask("  Type yes to run it; anything else skips it, q quits: ").lower()
                ok = answer == "yes"
            else:
                keys = "Type y to go ahead; n or Enter to skip; q to quit"
                choices = ("", "y", "yes", "n", "no", "q")
                options = [YES, NO, QUIT]
                prompt, question = "  Run it? [y/N] ", "  Run it?"
                answer = _until(prompt, lambda a: a.lower() in choices, keys, options, question, start=1).lower()
                ok = answer in ("y", "yes")
            if answer == "q":
                self.record(step, "quit", info["command"])
                raise _Quit
            if not ok:
                say("  Skipped: not confirmed.")
                self.record(step, "skipped: not confirmed", info["command"])
                return
            flag = runbooks.CONFIRM_FLAGS.get(argv[0])
            argv = argv + ([flag] if flag else [])
        self.execute(step, argv, "autodiag " + shlex.join(argv), car_writes=info["class"] == "CAR_WRITES")

    def show(self, what: str) -> None:
        assert self.vdir is not None
        if what == "car-file":
            try:
                car = report.build(self.vdir)
            except UserError as err:
                say(f"  The car file can't be built: {err.cause}")
                return
            say("  " + car["status"].replace("**", ""))
            for line in _code_lines(car["codes"]):
                say(f"  {line}")
            for line in _repair_lines(self.vdir):
                say(f"  {line}")
            return
        newest = _newest(self.vdir / "logs")
        say(f"  Newest in logs/: {newest.name} ({_file_time(newest)[1]})" if newest else "  logs/: nothing saved yet.")
        scan = _newest_scan(self.vdir)
        if scan is None:
            say("  scans/: no scan saved yet.")
        else:
            say(f"  Newest scan in scans/: {scan.name} ({_file_time(scan)[1]})")
        enhanced = _newest(self.vdir / "scans", "enhanced_*.md")
        if enhanced and (scan is None or _file_time(enhanced)[0] > _file_time(scan)[0]):
            say(f"  Newer module report in scans/: {enhanced.name} ({_file_time(enhanced)[1]})")


def _code_lines(codes: dict[str, list[str] | None]) -> list[str]:
    lines = []
    for kind, found in codes.items():
        if found is None:
            lines.append(f"{kind.capitalize()} codes: not read")
        else:
            lines.append(f"{kind.capitalize()} codes: {', '.join(found) if found else 'none'}")
    return lines


def _repair_lines(vdir: Path) -> list[str]:
    path = vdir / "fixes.json"
    if not path.is_file():
        return ["Repairs tracked with fix-check: none tracked (no fixes.json)."]
    try:
        fixes = json.loads(path.read_text(encoding="utf-8")).get("fixes") or []
    except (OSError, ValueError, AttributeError):
        return ["Repairs tracked with fix-check: fixes.json can't be read, so unknown."]
    if not fixes:
        return ["Repairs tracked with fix-check: fixes.json lists none."]
    out = ["Repairs tracked with fix-check:"]
    for f in fixes:
        codes = ", ".join(f.get("codes") or []) or "no codes"
        out.append(f"- {f.get('id')}: {f.get('status') or 'open'} ({codes})")
    return out


# ---- the hand-off ----


def _car_lines(run: _Run, today: str) -> list[str]:
    if run.vdir is None:
        return ["No car folder in this run.", ""]
    scan = _newest_scan(run.vdir)
    if run.scan_status not in (None, "ran"):
        scan_line = run.old_scan_note().rstrip(".").replace(" so this uses ", " so the steps after it used ")
        scan_line = scan_line[0].lower() + scan_line[1:]
    elif scan is None:
        scan_line = "no scan saved yet"
    elif scan.name.startswith(f"scan_{today}"):
        scan_line = f"scans/{scan.name} (today)"
    else:
        scan_line = f"no scan today; the newest is scans/{scan.name}"
    try:
        car = report.build(run.vdir)
        status = car["status"].replace("**", "")
        codes = _code_lines(car["codes"])
    except UserError as err:
        status = f"the car file can't be built: {err.cause}"
        codes = ["Codes: unknown, the car file can't be built"]
    return [
        "## What the car file says",
        "",
        status,
        "",
        *(f"- {c}" for c in codes),
        "",
        f"Today's scan: {scan_line}.",
        "",
        *_repair_lines(run.vdir),
        "",
    ]


def build_prompt(run: _Run, ended: str) -> str:
    """The agent prompt: what this run saw. Car name, file names, answers, codes and verdicts only; any VIN is cut to
    its last 6 characters."""
    today = dt.date.today().isoformat()
    if run.vdir is not None:
        folder = run.vdir.relative_to(run.home).as_posix()
        where = f"Car: {run.vehicle} ({folder}/ in this data home)"
        first = _read_first(run)
    else:
        where, first = "Car: none chosen", ""
    answers = [
        f"- {key}: " + ("unknown (left blank)" if run.answers.get(key) is None else _answer_text(run.answers[key]))
        for key in run.asks
    ]
    lines = [
        f"# autodiag go {run.rb.name}: {run.rb.title}",
        "",
        f"{where}. Date: {today}. The run {ended}.",
        "",
        *_car_lines(run, today),
        "## Steps",
        "",
        *(_step_line(d) for d in run.done),
        "",
        *(["## Answers", "", *answers, ""] if answers else []),
        *_plan_prompt_lines(run),
        "## Pick up from here",
        "",
        *([f"Start with this: {run.task}", ""] if run.task else []),
        f"{first}Use the autodiag commands with `--json` and the "
        "skills; ask before every physical step. Read only: never clear codes unless the owner asks in so many words. "
        "Something not read is unknown, never none. Quote at most the last 6 characters of a VIN.",
    ]
    return runbooks.mask_vins("\n".join(lines) + "\n")


def _plan_prompt_lines(run: _Run) -> list[str]:
    """The car's saved next step for the agent: reason, age, needs and each step with what it asks."""
    if run.vdir is None:
        return []
    lines = plans.summary_lines(run.vdir)
    if not lines:
        return []
    out = ["## Saved next step", "", *lines]
    try:
        plan = plans.read(run.vdir)
        steps = plans.describe(plan, run.plan_car, run.values()["newest_scan"]) if plan else []
    except UserError:
        steps = []
    for s in steps:
        if s["kind"] == "pause":
            out.append(f"- pause: {s['text']}")
        else:
            out.append(f"- run `{s['command'] or 'autodiag ' + str(s['saved_command'])}` (confirm: {s['confirm']})")
    out += ["", "`autodiag next show --json` has it in full; run it as the skills say.", ""]
    return out


def _read_first(run: _Run) -> str:
    """The file the agent should read first: the car file if there is one, else a listing's scorecard."""
    assert run.vdir is not None
    for path in (report.car_file_path(run.vdir), run.vdir / "scorecard.json"):
        if path.is_file():
            return f"Read {path.relative_to(run.home).as_posix()} first. "
    return ""


def _answer_text(value: str | list[str] | None) -> str:
    return " ".join(value) if isinstance(value, list) else str(value)


def _step_line(done: dict[str, Any]) -> str:
    command = f" (`{done['command']}`)" if done["command"] else ""
    return f"- {done['text'].rstrip('.')}{command}: {done['status']}"


def _remember(run: _Run) -> None:
    """Save this run's answers worth offering next time, per car: never the odometer, a price or a full VIN."""
    path = run.answers_path()
    if path is None:
        return
    keep = {
        key: _answer_text(run.answers[key])
        for key, step in run.asks.items()
        if step.remember
        and run.answers.get(key) is not None
        and not runbooks.has_full_vin(_answer_text(run.answers[key]))
    }
    if keep:
        _write_answers(path, {**_read_answers(path), **keep})


def agent_argv(prompt: str, h: Path) -> list[str]:
    """The agent command line from config.toml `[agent]`: `command`, then `args` with {plugin_dir} and {prompt}
    filled in. Without the skills folder, a `{plugin_dir}` argument (and the option just before it) is left out."""
    command = shlex.split(config.get("agent.command", None, h))
    args = shlex.split(config.get("agent.args", None, h))
    skills = skills_dir()
    plugin = str(skills.parent) if skills else None
    out: list[str] = []
    for token in args:
        if "{plugin_dir}" in token:
            if plugin is None:
                if token == "{plugin_dir}" and out and out[-1].startswith("-"):
                    out.pop()  # the option that takes it, like `--plugin-dir`
                continue
            token = token.replace("{plugin_dir}", plugin)
        out.append(prompt if token == "{prompt}" else token.replace("{prompt}", prompt))
    return command + out


def _agent_fix(h: Path) -> str:
    """Where the agent command came from, and how to change it there."""
    setting = config.SETTINGS["agent.command"]
    if os.environ.get(setting.env, "").strip():
        return f"It comes from {setting.env}: install it, or change or unset {setting.env}."
    section = config.load_file(h).get("agent")
    if isinstance(section, dict) and section.get("command"):
        return f"It comes from `command` under [agent] in {home.config_path(h)}: install it, or change that line."
    return f"It is the default: install it, or set `command` under [agent] in {home.config_path(h)}."


def _hand_off(run: _Run, ended: str, offer: bool) -> tuple[Path, str]:
    _remember(run)
    prompt = build_prompt(run, ended)
    runs = run.runs_dir()
    runs.mkdir(parents=True, exist_ok=True)
    f, path = home.open_new(runs / f"{dt.date.today().isoformat()}-{run.rb.name}-prompt.md")
    with f:
        f.write(prompt)
    say("")
    say("---- prompt for the agent ----")
    say(prompt.rstrip("\n"))
    say("---- end of prompt ----")
    say(f"Saved: {path} (paste it into any agent).")
    if not offer:
        return path, "not offered"
    ok = ("", "y", "yes", "n", "no", "q")
    keys = "Press Enter or type y to open it, n not to"
    question = "Open the agent now?"
    answer = _until(f"{question} [Y/n] ", lambda a: a.lower() in ok, keys, [YES, NO], question).lower()
    if answer not in ("", "y", "yes"):
        return path, "declined"
    argv = agent_argv(prompt, run.home)
    if not argv or shutil.which(argv[0]) is None:
        name = argv[0] if argv else "(empty)"
        say(
            f"The agent command `{name}` was not found. {_agent_fix(run.home)} "
            "The saved prompt still works in any agent."
        )
        return path, "not found"
    say(f"Starting {argv[0]} in {run.home}.")
    launch_agent(argv, run.home)
    return path, "opened"


# ---- the command ----


def _flag_vehicle(rb: Runbook, h: Path, flag: str | None) -> str | None:
    """The car a `new` or `none` runbook starts with: none for `new` (it makes one), --vehicle for `none`."""
    if flag and rb.car == "new":
        raise UsageError(
            "vehicle_not_used",
            f"`autodiag go {rb.name}` makes its own car, so --vehicle isn't used.",
            f"Run `autodiag go {rb.name}` without --vehicle.",
        )
    return _car(h, flag, rb.listings) if flag else flag


def _run(ns: argparse.Namespace) -> Result:
    h = home.require_home()
    rb = runbooks.load(ns.runbook) if ns.runbook else None
    if ns.plan:
        if rb is None:
            raise UsageError(
                "no_runbook",
                "--plan needs a runbook.",
                f"Run `autodiag go <runbook> --plan`. Runbooks: {', '.join(runbooks.names())}.",
            )
        if rb.car == "pick":
            vehicle = _car(h, ns.vehicle, rb.listings) if ns.vehicle else ns.vehicle  # the same check as a run
        else:
            vehicle = _flag_vehicle(rb, h, ns.vehicle)
        steps = _plan_steps(rb.steps, runbooks.values_of(vehicle, None, None))
        data = {"runbook": rb.name, "vehicle": vehicle, "mode": "plan", "steps": steps}
        return Result(data={**data, "prompt_file": None, "agent": None}, text=_plan_text(rb, steps, vehicle))
    if ns.json or not is_terminal():
        name = rb.name if rb else "<runbook>"
        why = "--json was given" if ns.json else "stdin is not a terminal"
        raise UsageError(
            "needs_terminal",
            f"`autodiag go` is for a person at a terminal, and {why}.",
            f"Run it in a terminal, or list its steps with `autodiag go {name} --plan --json` and run those "
            "commands directly.",
        )
    try:
        if rb is None:
            rb = _pick_runbook()
        say(f"{rb.title}. q quits at any prompt.")
        vehicle = _pick_vehicle(h, ns.vehicle, rb.listings) if rb.car == "pick" else _flag_vehicle(rb, h, ns.vehicle)
    except _Quit:
        return Result(data=dict.fromkeys(RESULT_KEYS) | {"mode": "quit", "steps": []}, text="Stopped.")
    home.require_home(write=True)
    run = _Run(rb, h, vehicle)
    try:
        run.steps(rb.steps)
        ended, mode = "finished", "done"
    except (_Quit, KeyboardInterrupt):
        ended, mode = f"stopped early (quit at step {run.count})", "quit"
    path, agent = _hand_off(run, ended, offer=mode == "done" and not ns.no_agent)
    return Result(
        data={
            "runbook": rb.name,
            "vehicle": run.vehicle,
            "mode": mode,
            "steps": run.done,
            "prompt_file": str(path),
            "agent": agent,
        },
        text=f"Runbook {rb.name} {ended}.",
        files=[str(path)],
    )


COMMAND = Command(
    name="go",
    summary="Guided runbook for a person at a terminal: asks, runs the steps, pauses, then hands off to an agent.",
    run=_run,
    result_keys=RESULT_KEYS,
    add_arguments=_add_arguments,
    example_argv=("continue", "--plan"),
    error_argv=("no-such-runbook",),
    error_exit=ExitCode.USAGE,
    description=__doc__,
)
