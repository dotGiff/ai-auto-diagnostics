"""`autodiag go`: a guided runbook for a person at a terminal. It asks for what it needs, runs each step's autodiag
command in order, pauses for the physical steps, and ends by saving a prompt for an agent and offering to open one.

Interactive only: it needs a terminal, and `--json` is refused. `--plan` prints the steps and runs nothing (with
`--json`, a list of steps). Agents call the plain commands. Runbooks are data (autodiag/runbooks/*.toml), and every
step may only call a read-only command."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from autodiag import config, home, report, runbooks
from autodiag.contract import Command, ExitCode, Result, UsageError, UserError
from autodiag.runbooks import Runbook, Step
from autodiag.skill_files import skills_dir

RESULT_KEYS = ("runbook", "vehicle", "mode", "steps", "prompt_file", "agent")


class _Quit(Exception):
    """The person typed q."""


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("runbook", nargs="?", help=f"which runbook (runbooks: {', '.join(runbooks.names())})")
    parser.add_argument("--vehicle", metavar="NAME", help="vehicle folder name (default: [defaults] vehicle)")
    parser.add_argument("--plan", action="store_true", help="print the steps and run nothing")
    parser.add_argument("--no-agent", action="store_true", help="save the agent prompt but don't offer to open it")


# ---- seams the tests replace ----


def run_command(argv: list[str], data_home: Path) -> int:
    """Run `autodiag <argv>` as a child process in the data home, its output going straight to the terminal.
    Returns its exit code.

    Ctrl-C reaches the child too (same terminal); this waits for it to finish what it saves on Ctrl-C, then raises
    KeyboardInterrupt."""
    env = {**os.environ, home.ENV_HOME: str(data_home)}
    child = subprocess.Popen([sys.executable, "-m", "autodiag", *argv], env=env, cwd=data_home)
    try:
        return child.wait()
    except KeyboardInterrupt:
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


def ask(prompt: str) -> str:
    """The person's answer. End of input or Ctrl-C at a prompt means quit (`q`)."""
    try:
        return input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        say("")
        return "q"


def say(text: str = "") -> None:
    print(text, flush=True)


def is_terminal() -> bool:
    return sys.stdin.isatty()


# ---- plan ----


def _shown(step: Step, vehicle: str | None) -> str | None:
    """The step's command line for the plan. A value not known yet shows as `<vehicle>` or `<newest scan>`."""
    if step.command is None:
        return None
    blanks = ("<vehicle>", "<newest scan>")
    argv = step.argv(vehicle or blanks[0], blanks[1])
    return "autodiag " + " ".join(a if a in blanks else shlex.quote(a) for a in argv)


def _plan_steps(steps: tuple[Step, ...], vehicle: str | None) -> list[dict[str, Any]]:
    out = []
    for s in steps:
        text = s.text.replace("{vehicle}", vehicle or "<vehicle>")
        item: dict[str, Any] = {"kind": s.kind, "text": text, "command": _shown(s, vehicle)}
        if s.kind == "when":
            item["file"] = s.file
            item["steps"] = _plan_steps(s.steps, vehicle)
        if s.kind == "choose":
            item["options"] = [{"label": label, "steps": _plan_steps(sub, vehicle)} for label, sub in s.options]
        if s.kind == "show":
            item["show"] = s.show
        out.append(item)
    return out


def _plan_text(rb: Runbook, steps: list[dict[str, Any]], vehicle: str | None) -> str:
    lines = [f"{rb.name}: {rb.title}", rb.summary, f"Car: {vehicle or 'asked when it runs'}", ""]

    def add(items: list[dict[str, Any]], indent: str, numbered: bool) -> None:
        for i, item in enumerate(items, 1):
            head = f"{indent}{i}. " if numbered else f"{indent}- "
            body = item["command"] or item["text"]
            lines.append(f"{head}[{item['kind']}] {body}")
            if item["command"] and item["text"]:
                lines.append(f"{indent}   {item['text']}")
            if item["kind"] == "when":
                lines.append(f"{indent}   only if {item['file']} exists:")
                add(item["steps"], indent + "   ", False)
            for opt in item.get("options", []):
                lines.append(f"{indent}   option: {opt['label']}")
                add(opt["steps"], indent + "     ", False)
            if item["kind"] == "choose":
                lines.append(f"{indent}   option: none, hand off to the agent")

    add(steps, "", True)
    lines += ["", f"Run it: autodiag go {rb.name}"]
    return "\n".join(lines)


# ---- picking ----


def _pick_runbook() -> Runbook:
    books = runbooks.all_runbooks()
    say("Runbooks:")
    for i, rb in enumerate(books, 1):
        say(f"  {i}. {rb.name}: {rb.title}")
    while True:
        answer = ask(f"Pick one [1-{len(books)}, q to quit]: ")
        if answer.lower() == "q":
            raise _Quit
        if answer.isdigit() and 1 <= int(answer) <= len(books):
            return books[int(answer) - 1]


def _pick_vehicle(h: Path, flag: str | None) -> str:
    chosen = config.get("defaults.vehicle", flag, h)
    if chosen:
        home.resolve_vehicle(h, chosen)  # an unknown name is an error that lists the cars
        source = "--vehicle" if flag else "the default vehicle"
        say(f"Car: {chosen} (from {source}).")
        return chosen
    cars = home.list_vehicles(h)
    if not cars:
        raise UsageError(
            "no_vehicles",
            f"There are no cars in {home.vehicles_dir(h)} yet.",
            "Make one with `autodiag car new <name> --year ... --make ... --model ...`, then run this again.",
        )
    say("Which car?")
    for i, name in enumerate(cars, 1):
        say(f"  {i}. {name}")
    while True:
        answer = ask(f"Pick one [1-{len(cars)}, q to quit]: ")
        if answer.lower() == "q":
            raise _Quit
        if answer.isdigit() and 1 <= int(answer) <= len(cars):
            say(f"Car: {cars[int(answer) - 1]}.")
            return cars[int(answer) - 1]


# ---- the run ----


def _newest(folder: Path, pattern: str = "*") -> Path | None:
    files = sorted((p for p in folder.glob(pattern) if p.is_file()), key=lambda p: (p.stat().st_mtime, p.name))
    return files[-1] if files else None


def _when(path: Path) -> str:
    return dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


def _scan_date(scan: Path) -> str:
    """`scan_2026-12-12_0930.json` -> `2026-12-12 09:30`."""
    stamp = scan.stem.removeprefix("scan_")
    try:
        return dt.datetime.strptime(stamp[:15], "%Y-%m-%d_%H%M").strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return stamp


def _newest_scan(vdir: Path) -> Path | None:
    scans = sorted((vdir / "scans").glob("scan_*.json"))
    return scans[-1] if scans else None


class _Run:
    def __init__(self, rb: Runbook, h: Path, vehicle: str) -> None:
        self.rb = rb
        self.home = h
        self.vehicle = vehicle
        self.vdir = home.vehicle_dir(h, vehicle)
        self.done: list[dict[str, Any]] = []
        self.count = 0
        self.scan_status: str | None = None  # this run's scan step: None if it hasn't come up

    def text(self, step: Step) -> str:
        return step.text.replace("{vehicle}", self.vehicle)

    def record(self, step: Step, status: str, command: str | None = None) -> None:
        self.done.append({"text": self.text(step), "command": command, "status": status})
        if command is not None and step.command and step.command.split()[0] == "scan":
            self.scan_status = status

    def steps(self, steps: tuple[Step, ...]) -> None:
        for step in steps:
            if step.kind == "agent":
                return
            self.step(step)

    def step(self, step: Step) -> None:
        self.count += 1
        if step.kind == "run":
            self.run(step)
        elif step.kind == "pause":
            say("")
            say(f"[{self.count}] {self.text(step)}")
            while True:
                answer = ask("Enter to continue, s to skip, q to quit: ").lower()
                if answer in ("", "s", "q"):
                    break
            if answer == "q":
                self.record(step, "quit")
                raise _Quit
            self.record(step, "skipped" if answer == "s" else "done")
        elif step.kind == "show":
            say("")
            say(f"[{self.count}] {self.text(step)}")
            self.show(step.show or "")
            self.record(step, "shown")
        elif step.kind == "when":
            if (self.vdir / (step.file or "")).is_file():
                say("")
                say(f"[{self.count}] {self.text(step)}")
                self.steps(step.steps)
            else:
                say("")
                say(f"[{self.count}] {self.text(step)} Not needed: no {step.file} in the vehicle folder.")
                self.record(step, f"not needed: no {step.file}")
        elif step.kind == "choose":
            self.choose(step)

    def run(self, step: Step) -> None:
        scan = _newest_scan(self.vdir)
        argv = step.argv(self.vehicle, str(scan.relative_to(self.home)) if scan else None)
        shown = "autodiag " + shlex.join(argv)
        say("")
        say(f"[{self.count}] {self.text(step)}")
        uses_scan = "{newest_scan}" in (step.command or "") or argv[0] == "fix-check"
        if "{newest_scan}" in (step.command or "") and scan is None:
            say("  No saved scan in scans/ yet, so this step is skipped.")
            self.record(step, "skipped: no scan saved", _shown(step, self.vehicle))
            return
        if uses_scan and self.scan_status not in (None, "ran"):
            say(f"  {self.old_scan_note()}")
        while True:
            say(f"$ {shown}")
            try:
                code = run_command(argv, self.home)
            except KeyboardInterrupt:
                say("")
                say("Step stopped (Ctrl-C). Files it already wrote are kept.")
                while True:
                    answer = ask("Enter to go on with the next step, q to quit: ").lower()
                    if answer in ("", "q"):
                        break
                if answer == "q":
                    self.record(step, "stopped (Ctrl-C), then quit", shown)
                    raise _Quit from None
                self.record(step, "stopped (Ctrl-C)", shown)
                return
            if code == 0:
                self.record(step, "ran", shown)
                return
            say(f"That step failed (exit {code}). The error above says what to fix.")
            answer = ""
            while answer not in ("r", "s", "q"):
                answer = ask("r to retry, s to skip, q to quit: ").lower()
            if answer == "s":
                self.record(step, f"skipped after it failed (exit {code})", shown)
                return
            if answer == "q":
                self.record(step, f"failed (exit {code}), then quit", shown)
                raise _Quit

    def old_scan_note(self) -> str:
        scan = _newest_scan(self.vdir)
        which = f"the scan from {_scan_date(scan)} ({scan.name})" if scan else "no scan at all"
        return f"Today's scan did not run ({self.scan_status}), so this uses {which}."

    def choose(self, step: Step) -> None:
        say("")
        say(f"[{self.count}] {self.text(step)}")
        for i, (label, _) in enumerate(step.options, 1):
            say(f"  {i}. {label}")
        say("  0. None, hand off to the agent")
        while True:
            answer = ask(f"Pick one [0-{len(step.options)}, q to quit]: ").lower()
            if answer == "q":
                self.record(step, "quit")
                raise _Quit
            if answer.isdigit() and 0 <= int(answer) <= len(step.options):
                break
        if answer == "0":
            self.record(step, "chose none")
            return
        label, sub = step.options[int(answer) - 1]
        self.record(step, f"chose {label}")
        self.steps(sub)

    def show(self, what: str) -> None:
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
        for folder in ("logs", "scans"):
            newest = _newest(self.vdir / folder)
            if newest is None:
                say(f"  {folder}/: nothing saved yet.")
            else:
                say(f"  Newest in {folder}/: {newest.name} ({_when(newest)})")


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


def build_prompt(run: _Run, ended: str) -> str:
    """The agent prompt: what this run saw. Car name, file names, codes and verdicts only; never a VIN."""
    today = dt.date.today().isoformat()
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
    folder = run.vdir.relative_to(run.home).as_posix()
    car_file = report.car_file_path(run.vdir).relative_to(run.home).as_posix()
    lines = [
        f"# autodiag go {run.rb.name}: {run.rb.title}",
        "",
        f"Car: {run.vehicle} ({folder}/ in this data home). Date: {today}. The run {ended}.",
        "",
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
        "## Steps",
        "",
        *(_step_line(d) for d in run.done),
        "",
        "## Pick up from here",
        "",
        f"Read {car_file} first. Use the autodiag commands with `--json` and the "
        "skills; ask before every physical step. Read only: never clear codes unless the owner asks in so many words. "
        "Something not read is unknown, never none. Quote at most the last 6 characters of a VIN.",
    ]
    return "\n".join(lines) + "\n"


def _step_line(done: dict[str, Any]) -> str:
    command = f" (`{done['command']}`)" if done["command"] else ""
    return f"- {done['text'].rstrip('.')}{command}: {done['status']}"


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
    prompt = build_prompt(run, ended)
    runs = run.vdir / "runs"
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
    answer = ask("Open the agent now? [Y/n] ").lower()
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
        vehicle = config.get("defaults.vehicle", ns.vehicle, h)
        if vehicle:
            home.resolve_vehicle(h, vehicle)  # the same check as a run: a known, well-formed car name
        steps = _plan_steps(rb.steps, vehicle)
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
        vehicle = _pick_vehicle(h, ns.vehicle)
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
            "vehicle": vehicle,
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
