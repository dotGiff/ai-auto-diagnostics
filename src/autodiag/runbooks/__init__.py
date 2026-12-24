"""Guided runbooks for `autodiag go`: one TOML file per runbook in this folder, read with `tomllib`.

A runbook has a `name`, a `title`, a one-line `summary`, an `order` (its place in the picker), a `car` mode and an
ordered list of `steps`. `car` is `pick` (default: choose an existing car), `new` (a `car` step makes one) or
`none` (no car until a `car` step, or never). `listings = true` lets the picker and `--vehicle` take a listing
(a car you are looking at); the default is owned cars only.

Step kinds:

- `run`: an autodiag command line, without the leading `autodiag`. Optional `confirm`: a y/N question first.
- `ask`: asks the person for `key` (prompt `text`, optional `check`, `default`, `optional`, `remember`, and
  `example`, shown after a wrong answer in place of the check's own). The answer fills `{key}` in later steps.
  Never remembered: a key that is or starts with odometer, mileage or price, and any `money` answer.
- `car`: a command that makes or names a car (`car new`, `scorecard init`, or any allowed command such as
  `scorecard status {listing}`); when it succeeds, the answer to `name_key` is the run's car (one you own or a
  listing).
- `pause`: a physical step in plain words. Enter continues.
- `show`: prints something from the car's folder: `car-file` (status line and open items) or `newest` (the newest
  file in `logs/` and the newest scan in `scans/`).
- `when`: its `steps` run only if `file` exists in the car's folder, or (with `key`) if that ask was answered.
- `choose`: a menu of `options`, each a `label`, an optional `needs` (setup the option needs, like "engine cold
  since last night", shown in the menu and saved with the option as the car's next step) and a list of steps (any
  kind but `agent` and `choose`), plus "none".
- `agent`: the hand-off to an agent, with an optional `task` for it to do first. The last step.

Placeholders in a command, `text`, `confirm` or `task`: `{vehicle}` (the run's car), `{newest_scan}` (its newest
`scans/scan_*.json`) and any ask's `{key}`. They are filled after the command is split, so one answer is one
argument, except a `codes` answer standing alone as a token: one argument per code. A step that needs a value nobody
gave is skipped with the reason.

Nothing a runbook runs may write to the car. A command step may only call a command in `READ_ONLY` (reads the car or
saved files) or a command and action in `DATA_HOME_WRITES` (changes the car's records in the data home, each with
its reason). Anything else (`clear`, `raw`, `module`, any command that could write to the car) is refused when the
runbook loads, and again with the answers filled in, before the step runs.

A car's saved next step (`runs/next.json`, `autodiag next`) uses the same table with a third class, `CAR_WRITES`
(only `clear` in 0.1), and its own rule: `classify_plan_argv`. A saved step never holds `--yes`, `--apply` or
`--odometer`; `autodiag go continue` asks the person before a step that writes (y/N for the data home, a typed
"yes" for the car) and only then adds the approval flag.
"""

from __future__ import annotations

import re
import shlex
import tomllib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from importlib import resources
from typing import Any

from autodiag import home
from autodiag.contract import DataError, GuardRefusal, UsageError

KINDS = ("run", "ask", "car", "pause", "show", "when", "choose", "agent")
SHOWS = ("car-file", "newest")
CAR_MODES = ("pick", "new", "none")
CHECKS = ("int", "money", "vin-ending", "name", "code", "codes", "url", "year", "text")
BUILT_INS = ("vehicle", "newest_scan")
PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]*)\}")
KEY = re.compile(r"^[a-z][a-z0-9_]*$")
# Answers never remembered between runs: they change every time and must come from the car or the seller. A key
# that is or starts with one of these (`odometer_now`, `price_offer`), and any answer with one of these checks.
NEVER_REMEMBER_KEYS = ("odometer", "mileage", "price")
NEVER_REMEMBER_CHECKS = frozenset({"money"})


def never_remember(key: str, check: str) -> bool:
    """True for an answer that must be asked fresh every run."""
    return key.startswith(NEVER_REMEMBER_KEYS) or check in NEVER_REMEMBER_CHECKS


# Commands that only read: from the car (through the read-only guard) or from saved files. Some save their own new
# file (a scan, a log, the car file), never changing one. For a command with an action word, the actions allowed
# (None: any). Add to this list with care.
READ_ONLY: dict[str, frozenset[str] | None] = {
    "report": None,
    "scan": None,
    "trend": None,
    "triage": None,
    "brief": None,
    "cold": None,
    "log": None,
    "clear-check": None,  # reads the newest scan; never clears (that is `clear`, refused)
    "compare": None,  # without --out (refused below)
    "live": None,
    "probe": None,
    "ports": None,
    "charging": frozenset({"log", "guide", "check"}),
    "fix-check": frozenset({"status", "recipe"}),
    "nhtsa": frozenset({"recalls", "complaints"}),  # not `decode`: it takes a full VIN, which a runbook never holds
    "evap": frozenset({"scan", "log", "monitor"}),  # `log` reads a drive log
    "maintenance": frozenset({"due", "show"}),
    "inspection": frozenset({"next", "status"}),
    "previsit": frozenset({"suggest"}),
    "scorecard": frozenset({"status"}),
}

# Why each READ_ONLY command is safe to run without asking, in plain words. Shown when a saved plan's step runs.
READ_REASONS: dict[str, str] = {
    "report": "rewrites the car file from saved files",
    "scan": "reads the car (read-only) and saves a new scan file",
    "trend": "reads saved scans and logs",
    "triage": "reads a saved scan",
    "brief": "prints what to bring and how to run a test",
    "cold": "judges a saved cold-start log",
    "log": "reads the car (read-only) and saves a new log file",
    "clear-check": "reads the newest saved scan",
    "compare": "reads saved scorecards",
    "live": "reads the car (read-only) and shows live values",
    "probe": "reads the adapter and the battery voltage",
    "ports": "lists the serial ports",
    "charging": "reads the car (read-only) or a saved charging log",
    "fix-check": "reads saved scans and fixes.json",
    "nhtsa": "looks up public recalls and complaints",
    "evap": "reads the car (read-only) or a saved log",
    "maintenance": "reads the repair log and the schedule",
    "inspection": "reads the walkthrough checklist",
    "previsit": "suggests lines from the seller's reply",
    "scorecard": "reads the listing's scorecard",
}

# Commands and actions that change the car's records in the data home (never the car), each with why a runbook
# needs it.
DATA_HOME_WRITES: dict[tuple[str, str], str] = {
    ("car", "new"): "makes the folder and profile.md for a car you own (new car, friend's car)",
    ("scorecard", "init"): "makes a listing's scorecard for a car you are looking at",
    ("scorecard", "set"): "records one check by hand",
    ("scorecard", "fill-obd"): "fills the OBD checks from the scan just taken",
    ("scorecard", "grade"): "computes and saves the grade",
    ("scorecard", "render"): "writes the HTML report as a new file in the car's reports/",
    ("scorecard", "sheet"): "writes the phone offer sheet as a new file in the car's reports/",
    ("scorecard", "handoff"): "writes the mechanic handoff as new files in the car's reports/",
    ("previsit", "draft"): "writes the seller message and history checklist into the scorecard",
    ("previsit", "answer"): "records the seller's facts in their own words and re-grades",
    ("inspection", "plan"): "builds the photo walkthrough checklist from the scorecard, keeping answers",
    ("inspection", "record"): "saves one walkthrough step's result",
    ("maintenance", "log"): "adds a done service to the car's repair log",
    ("fix-check", "start"): "records a repair in fixes.json and the repair log",
    ("fix-check", "status"): "with --apply, saves the verdict; only in a step that asks first (`confirm`)",
}

# Commands that write to the car. Never in a runbook; a saved plan may hold one, and only `autodiag go` runs it,
# after the person types "yes" at the terminal. `active-test` is in no table here, so neither a runbook nor a saved
# plan may hold it: the person runs it by hand.
CAR_WRITES: dict[str, str] = {
    "clear": "clears the car's stored and pending codes, freeze frame and readiness monitors (a buyer will see "
    "monitors incomplete); it saves a scan first and clears only with the engine off",
}
# The flag `autodiag go` adds to a saved step after the person confirms it. Never written in the step itself.
CONFIRM_FLAGS: dict[str, str] = {"clear": "--yes"}
# What each class asks before it runs: an agent runs `none` steps, asks in chat for `yes-in-chat`, and never runs
# `go-only` (that is `autodiag go continue`, with the person at the terminal).
CLASS_CONFIRM = {"READ_ONLY": "none", "DATA_HOME_WRITES": "yes-in-chat", "CAR_WRITES": "go-only"}
# Options a saved plan never holds: the approval flags (only a person's confirm adds them) and a reading saved days
# before it is used.
PLAN_REFUSED_OPTIONS = {
    "--yes": "only the person's confirm at `autodiag go` adds it",
    "--apply": "it saves a verdict, which needs an odometer reading taken when it runs, so run it by hand",
    "--odometer": "a reading saved days earlier is wrong when the step runs",
    "--port": "the adapter's port comes from config.toml (adapter.port) when the step runs",
}

# Options refused on every command: output paths of the caller's choosing.
WRITE_OPTIONS = frozenset({"--out", "--chart"})
# Options refused on one command: a full VIN, and maintenance's file paths of the caller's choosing.
REFUSED_OPTIONS: dict[str, frozenset[str]] = {
    "scorecard": frozenset({"--vin"}),
    "maintenance": frozenset({"--log", "--schedule"}),
}
# --odometer saves a reading: allowed only on these actions, and on fix-check status with --apply.
ODOMETER_OK = frozenset({("maintenance", "due"), ("maintenance", "log"), ("fix-check", "start")})
CONFIRM_APPLY = ("fix-check", "status")  # --apply (and its --odometer) here, only in a step with `confirm`


@dataclass(frozen=True)
class Step:
    kind: str
    text: str = ""
    command: str | None = None
    file: str | None = None
    show: str | None = None
    steps: tuple[Step, ...] = ()
    options: tuple[tuple[str, tuple[Step, ...]], ...] = ()
    option_needs: tuple[tuple[str, ...], ...] = ()  # choose: each option's `needs`, in the order of `options`
    key: str | None = None  # ask: the answer's key; when: the ask it waits on
    check: str = "text"
    default: str | None = None
    optional: bool = False
    remember: bool = True
    example: str | None = None
    name_key: str | None = None
    confirm: str | None = None
    task: str | None = None

    def placeholders(self) -> set[str]:
        """Every `{name}` this step's own command and texts use (not its inner steps')."""
        found: set[str] = set()
        for field in (self.command, self.text, self.confirm, self.task):
            found |= set(PLACEHOLDER.findall(field or ""))
        return found

    def argv(
        self,
        vehicle: str | None,
        newest_scan: str | None = None,
        answers: Mapping[str, str | list[str] | None] | None = None,
    ) -> list[str]:
        """The command's arguments with the placeholders filled in. A value not known (None) is left as written.

        One value is one argument; a list (a `codes` answer) standing alone as a token is one argument each."""
        values = values_of(vehicle, newest_scan, answers)
        out: list[str] = []
        for token in shlex.split(self.command or ""):
            whole = PLACEHOLDER.fullmatch(token)
            value = values.get(whole.group(1)) if whole else None
            if isinstance(value, list):
                out.extend(value)
                continue
            out.append(fill(token, values))
        return out


def values_of(
    vehicle: str | None, newest_scan: str | None, answers: Mapping[str, str | list[str] | None] | None
) -> dict[str, str | list[str] | None]:
    return {**(answers or {}), "vehicle": vehicle, "newest_scan": newest_scan}


def fill(text: str, values: Mapping[str, str | list[str] | None], blank: str | None = None) -> str:
    """`text` with each known `{name}` filled in. Unknown ones stay as written, or become `blank` (`{}` for the
    name) when given."""

    def one(m: re.Match[str]) -> str:
        v = values.get(m.group(1))
        if v is None:
            return blank.format(m.group(1)) if blank is not None else m.group(0)
        return " ".join(v) if isinstance(v, list) else v

    return PLACEHOLDER.sub(one, text)


@dataclass(frozen=True)
class Runbook:
    name: str
    title: str
    summary: str
    steps: tuple[Step, ...]
    order: int = 0
    car: str = "pick"
    listings: bool = False


def names() -> list[str]:
    """Every packaged runbook's name, sorted."""
    folder = resources.files(__name__)
    return sorted(p.name[: -len(".toml")] for p in folder.iterdir() if p.name.endswith(".toml"))


def load(name: str) -> Runbook:
    """The packaged runbook `name`. Unknown name: a usage error that lists the known ones."""
    if name not in names():
        raise UsageError(
            "unknown_runbook",
            f"There is no runbook named {name!r}.",
            f"Pick one of: {', '.join(names())}. `autodiag go` lists them.",
        )
    text = resources.files(__name__).joinpath(f"{name}.toml").read_text(encoding="utf-8")
    return parse(text, name)


def all_runbooks() -> list[Runbook]:
    """Every packaged runbook, in picker order."""
    return sorted((load(n) for n in names()), key=lambda rb: (rb.order, rb.name))


class BadSteps(DataError):
    """A runbook (or saved plan) whose steps are malformed. `what` says what, without naming the runbook."""

    def __init__(self, name: str, what: str) -> None:
        super().__init__(
            "bad_runbook", f"Runbook {name!r}: {what}.", f"Fix src/autodiag/runbooks/{name}.toml; this is a bug."
        )
        self.what = what


def _bad(name: str, what: str) -> DataError:
    return BadSteps(name, what)


def parse(text: str, name: str) -> Runbook:
    """A runbook from its TOML text. Checks its shape and refuses any step that could write to the car."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise _bad(name, f"not valid TOML ({exc})") from None
    for key in ("name", "title", "summary"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise _bad(name, f"`{key}` must be a non-empty string")
    if data["name"] != name:
        raise _bad(name, f"`name` is {data['name']!r}, not the file's name")
    order = data.get("order", 0)
    if not isinstance(order, int) or isinstance(order, bool) or order < 0:
        raise _bad(name, "`order` must be a whole number, its place in the picker")
    car = data.get("car", "pick")
    if car not in CAR_MODES:
        raise _bad(name, f"`car` must be one of {', '.join(CAR_MODES)}")
    listings = data.get(home.LISTINGS_DIR, False)  # the `listings` key, named after the folder it opens
    if not isinstance(listings, bool):
        raise _bad(name, "`listings` must be true or false")
    steps = _steps(data.get("steps"), name, top=True)
    agents = [i for i, s in enumerate(steps) if s.kind == "agent"]
    if agents != [len(steps) - 1]:
        raise _bad(name, "it needs exactly one `agent` step, and it must be the last")
    _check_keys(steps, name, car)
    return Runbook(
        name=name, title=data["title"], summary=data["summary"], steps=steps, order=order, car=car, listings=listings
    )


def walk(steps: tuple[Step, ...]) -> Iterator[Step]:
    """Every step in document order, inner steps (of `when` and `choose` options) right after their parent."""
    for s in steps:
        yield s
        yield from walk(s.steps)
        for _, sub in s.options:
            yield from walk(sub)


def _check_keys(steps: tuple[Step, ...], name: str, car: str) -> None:
    """Every placeholder names a built-in or an ask that comes before it; every key is asked once."""
    seen: dict[str, Step] = {}
    for s in walk(steps):
        for p in sorted(s.placeholders()):
            if p not in BUILT_INS and p not in seen:
                raise _bad(name, f"`{{{p}}}` is used before any `ask` step with key {p!r}")
        if s.kind == "when" and s.key is not None and s.key not in seen:
            raise _bad(name, f"a `when` step waits on key {s.key!r}, but no `ask` before it has that key")
        if s.kind == "car":
            asked = seen.get(s.name_key or "")
            if asked is None:
                raise _bad(name, f"a `car` step's `name_key` {s.name_key!r} must be an `ask` before it")
            if asked.check != "name":
                raise _bad(name, f"the ask {s.name_key!r} names a car, so its `check` must be `name`")
        if s.kind == "ask":
            if s.key in seen or s.key in BUILT_INS:
                raise _bad(name, f"the key {s.key!r} is asked twice or is a built-in")
            seen[s.key or ""] = s
    if car == "new" and not any(s.kind == "car" for s in walk(steps)):
        raise _bad(name, '`car = "new"` needs a `car` step that makes the car')


CommandCheck = Callable[[str, str, bool], None]


def parse_steps(
    raw: Any, name: str, allowed: tuple[str, ...] = ("run", "pause"), check: CommandCheck | None = None
) -> tuple[Step, ...]:
    """Steps outside a runbook (a car's saved plan), through the runbook parser: only the `allowed` kinds, each
    `run` command through `check` (default: the runbook allow-list). Malformed: `BadSteps`."""
    return _steps(raw, name, False, allowed, check or check_read_only)


def _steps(
    raw: Any, name: str, top: bool, inner: tuple[str, ...] = KINDS, check: CommandCheck | None = None
) -> tuple[Step, ...]:
    if not isinstance(raw, list) or not raw:
        raise _bad(name, "`steps` must be a non-empty list of steps")
    return tuple(_step(s, name, top, inner, check or check_read_only) for s in raw)


def _opt_str(raw: dict[str, Any], key: str, name: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _bad(name, f"a step's `{key}` must be a non-empty string")
    return value


def _step(raw: Any, name: str, top: bool, allowed: tuple[str, ...], check: CommandCheck) -> Step:
    if not isinstance(raw, dict):
        raise _bad(name, "each step must be a table")
    kind = raw.get("kind")
    if kind not in allowed:
        raise _bad(name, f"step kind {kind!r} is not one of {', '.join(allowed)}")
    text = raw.get("text", "")
    if not isinstance(text, str):
        raise _bad(name, "a step's `text` must be a string")
    if kind in ("run", "car"):
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip():
            raise _bad(name, f"a `{kind}` step needs a `command`")
        confirm = _opt_str(raw, "confirm", name)
        check(command, name, confirm is not None)
        if kind == "run":
            return Step(kind, text, command=command, confirm=confirm)
        name_key = raw.get("name_key")
        if not isinstance(name_key, str) or not KEY.match(name_key):
            raise _bad(name, "a `car` step needs `name_key`, the ask that names the car")
        return Step(kind, text, command=command, name_key=name_key, confirm=confirm)
    if kind == "ask":
        return _ask(raw, name, text)
    if kind == "pause":
        if not text.strip():
            raise _bad(name, "a `pause` step needs `text` saying what to do")
        return Step(kind, text)
    if kind == "show":
        if raw.get("show") not in SHOWS:
            raise _bad(name, f"a `show` step's `show` must be one of {', '.join(SHOWS)}")
        return Step(kind, text, show=raw["show"])
    if kind == "when":
        file, key = raw.get("file"), raw.get("key")
        if (file is None) == (key is None):
            raise _bad(name, "a `when` step needs `file` or `key`, not both")
        if file is not None and (
            not isinstance(file, str) or not file or "/" in file or "\\" in file or file.startswith(".")
        ):
            raise _bad(name, "a `when` step's `file` must be a plain file name in the car's folder")
        if key is not None and (not isinstance(key, str) or not KEY.match(key)):
            raise _bad(name, "a `when` step's `key` must be an ask's key")
        inner = ("run", "ask", "car", "pause", "show")
        return Step(kind, text, file=file, key=key, steps=_steps(raw.get("steps"), name, False, inner, check))
    if kind == "choose":
        options = raw.get("options")
        if not isinstance(options, list) or not options:
            raise _bad(name, "a `choose` step needs `options`")
        parsed, needs = [], []
        inner = tuple(k for k in KINDS if k not in ("agent", "choose"))
        for opt in options:
            label = opt.get("label") if isinstance(opt, dict) else None
            if not isinstance(label, str) or not label.strip():
                raise _bad(name, "each option needs a `label`")
            need = opt.get("needs", [])
            if not isinstance(need, list) or not all(isinstance(n, str) and n.strip() for n in need):
                raise _bad(name, f"the option {label!r}: `needs` must be a list of non-empty strings")
            parsed.append((label, _steps(opt.get("steps"), name, False, inner, check)))
            needs.append(tuple(need))
        return Step(kind, text, options=tuple(parsed), option_needs=tuple(needs))
    if not top:
        raise _bad(name, "the `agent` step belongs at the top level")
    return Step(kind, text, task=_opt_str(raw, "task", name))


def _ask(raw: dict[str, Any], name: str, text: str) -> Step:
    key = raw.get("key")
    if not isinstance(key, str) or not KEY.match(key):
        raise _bad(name, "an `ask` step needs `key`: lowercase letters, digits and _, starting with a letter")
    if not text.strip():
        raise _bad(name, f"the ask {key!r} needs `text`, the question")
    check = raw.get("check", "text")
    if check not in CHECKS:
        raise _bad(name, f"the ask {key!r} has `check` {check!r}, not one of {', '.join(CHECKS)}")
    for field in ("optional", "remember"):
        if field in raw and not isinstance(raw[field], bool):
            raise _bad(name, f"the ask {key!r}: `{field}` must be true or false")
    default = raw.get("default")
    if default is not None:
        if not isinstance(default, str):
            raise _bad(name, f"the ask {key!r}: `default` must be a string")
        if validate(check, default) is None:
            raise _bad(name, f"the ask {key!r}: `default` {default!r} doesn't pass its own check")
    example = raw.get("example")
    if example is not None and (not isinstance(example, str) or validate(check, example) is None):
        raise _bad(name, f"the ask {key!r}: `example` must be a string that passes its own check")
    remember = raw.get("remember", True) and not never_remember(key, check)
    return Step(
        "ask",
        text,
        key=key,
        check=check,
        default=default,
        optional=raw.get("optional", False),
        remember=remember,
        example=example,
    )


# ---- answer checks ----

# 17 or more VIN characters in a row, anywhere (inside a URL, after a letter): a VIN may hide in a longer run.
_VIN_RUN = re.compile(r"[A-HJ-NPR-Za-hj-npr-z0-9]{17,}")
_DTC = re.compile(r"^[PCBU][0-3][0-9A-F]{3}$")
_VIN_ENDING = re.compile(r"^[A-HJ-NPR-Z0-9]{6}$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")

# What each check takes, for the message after a wrong answer.
CHECK_HELP = {
    "int": "a whole number, like 84500",
    "money": "an amount in dollars, like 12500 or $12,500",
    "vin-ending": "the last 6 characters of the VIN (letters and digits, no I, O or Q), never the full VIN",
    "name": "a car name: lowercase letters, digits and hyphens, like 2015-demo-wagon",
    "code": "one trouble code, like P0455",
    "codes": "one or more trouble codes separated by spaces, like P0455 P0442",
    "url": "a web address starting with http:// or https://",
    "year": "a 4-digit model year, like 2015",
    "text": "any text on one line",
}


def has_full_vin(text: str) -> bool:
    """True if `text` holds 17 or more characters in a row that could hold a VIN, check digit right or not."""
    return bool(_VIN_RUN.search(text))


def mask_vins(text: str) -> str:
    """`text` with every run of 17 or more VIN characters cut to its last 6."""
    return _VIN_RUN.sub(lambda m: "VIN ending " + m.group(0)[-6:].upper(), text)


def validate(check: str, answer: str) -> str | list[str] | None:
    """The answer in its normal form (a list for `codes`), or None for a wrong answer: callers name
    `CHECK_HELP[check]`. Never takes an answer starting with `-` (it could pose as an option) or, except a `url`,
    one holding a full VIN."""
    a = answer.strip()
    if not a or a.startswith("-") or (check != "url" and has_full_vin(a)):
        return None
    if check == "int":
        digits = a.replace(",", "")
        return digits if digits.isdigit() else None
    if check == "money":
        amount = a.removeprefix("$").replace(",", "")
        return amount if re.fullmatch(r"\d+(\.\d{1,2})?", amount) else None
    if check == "vin-ending":
        return a.upper() if _VIN_ENDING.match(a.upper()) else None
    if check == "name":
        return a if _NAME.match(a) and not a.endswith("-") else None
    if check == "code":
        return a.upper() if _DTC.match(a.upper()) else None
    if check == "codes":
        codes = [c.upper() for c in a.replace(",", " ").split()]
        return codes if codes and all(_DTC.match(c) for c in codes) else None
    if check == "url":
        return a if re.fullmatch(r"https?://\S+", a) else None
    if check == "year":
        return a if re.fullmatch(r"(19|20)\d\d", a) else None
    return a


# ---- the allow-list ----


def check_read_only(command: str, name: str, confirmed: bool = False) -> None:
    """Refuse a step command that is not on the allow-list (`confirmed`: the step asks y/N first)."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise _bad(name, f"can't split the command {command!r} ({exc})") from None
    if argv and argv[0] == "autodiag":
        raise _bad(name, f"write the command {command!r} without the leading `autodiag`")
    check_argv(argv, name, confirmed)


PLAN = "next"  # the `name` a saved plan's checks use: their refusals talk about the plan, not a runbook


def _refuse(name: str, cause: str, fix: str) -> GuardRefusal:
    if name == PLAN:
        return GuardRefusal("plan_not_allowed", f"The saved next-step plan has a step that runs {cause}.", fix)
    return GuardRefusal("runbook_not_read_only", f"Runbook {name!r} has a step that runs {cause}.", fix)


def allowed_commands(plan: bool = False) -> list[str]:
    return sorted({*READ_ONLY, *(c for c, _ in DATA_HOME_WRITES), *(CAR_WRITES if plan else ())})


def check_argv(argv: list[str], name: str, confirmed: bool = False) -> None:
    """Refuse an argument list (placeholders filled or not) that is not on the allow-list."""
    cmd = argv[0] if argv else ""
    # The action is the word right after the command, never a later word (an option's value could pose as one).
    action = argv[1] if len(argv) > 1 else None
    writes = {a for (c, a) in DATA_HOME_WRITES if c == cmd}
    if cmd not in READ_ONLY and not writes:
        steps = "Saved steps" if name == PLAN else "Runbook steps"
        raise _refuse(
            name,
            f"`autodiag {cmd}`, which is not on the {'allow-list' if name == PLAN else 'runbook allow-list'}",
            f"{steps} may only run: {', '.join(allowed_commands(name == PLAN))}. Run anything else by hand.",
        )
    reads = READ_ONLY.get(cmd, frozenset())
    if action not in writes and reads is not None and action not in reads:
        ok = sorted(writes | set(reads))
        raise _refuse(
            name,
            f"`autodiag {cmd} {action or ''}`, and only {', '.join(ok)} are allowed for {cmd}",
            "Change the step to an allowed action, or run that one by hand.",
        )
    options = {a.split("=", 1)[0] for a in argv[1:] if a.startswith("--")}
    bad = sorted(options & (WRITE_OPTIONS | REFUSED_OPTIONS.get(cmd, frozenset())))
    if bad:
        raise _refuse(
            name,
            f"`autodiag {cmd}` with {', '.join(bad)}, which writes outside the car's folder or takes a full VIN",
            "Take that option out of the step, or run it by hand.",
        )
    applying = "--apply" in options
    if applying and (cmd, action) != CONFIRM_APPLY:
        raise _refuse(
            name,
            f"`autodiag {cmd}` with --apply, which saves a verdict",
            "Only `fix-check status --apply` is allowed, in a step that asks first (`confirm`).",
        )
    if applying and not confirmed:
        raise _refuse(
            name,
            f"`autodiag {cmd} {action}` with --apply without asking first",
            'Add `confirm = "Save this verdict to the repair log?"` to the step, or take --apply out.',
        )
    if "--odometer" in options and not applying and (cmd, action) not in ODOMETER_OK:
        raise _refuse(
            name,
            f"`autodiag {cmd} {action or ''}` with --odometer, which saves a reading",
            "Only maintenance due/log, fix-check start and fix-check status --apply take --odometer in a runbook.",
        )


def check_plan_command(command: str, name: str = PLAN, confirmed: bool = False) -> None:
    """`parse_steps`'s check for a saved plan's `run` step: the command is in one of the three classes."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise _bad(name, f"can't split the command {command!r} ({exc})") from None
    if argv and argv[0] == "autodiag":
        raise _bad(name, f"write the command {command!r} without the leading `autodiag`")
    classify_plan_argv(argv)


def classify_plan_argv(argv: list[str]) -> tuple[str, str]:
    """A saved plan step's class (`READ_ONLY`, `DATA_HOME_WRITES` or `CAR_WRITES`) and its plain-words reason.
    Refuses (`GuardRefusal`) anything outside the three classes, and every `PLAN_REFUSED_OPTIONS` flag anywhere.
    Runs at save, at load, and again with the placeholders filled in."""
    cmd = argv[0] if argv else ""
    options = {a.split("=", 1)[0] for a in argv[1:] if a.startswith("--")}
    for flag, why in PLAN_REFUSED_OPTIONS.items():
        if flag in options:
            raise _refuse(
                PLAN,
                f"`autodiag {cmd}` with {flag}, which a saved step never holds: {why}",
                f"Take {flag} out of the step and save it again with `autodiag next set`.",
            )
    if cmd in CAR_WRITES:
        bad = sorted(options & WRITE_OPTIONS)
        if bad:
            raise _refuse(PLAN, f"`autodiag {cmd}` with {', '.join(bad)}", "Take that option out of the step.")
        return "CAR_WRITES", CAR_WRITES[cmd]
    check_argv(argv, PLAN)
    action = argv[1] if len(argv) > 1 else None
    reads = READ_ONLY.get(cmd, frozenset())
    if cmd in READ_ONLY and (reads is None or action in reads):
        return "READ_ONLY", READ_REASONS[cmd]
    return "DATA_HOME_WRITES", DATA_HOME_WRITES[(cmd, action or "")]
