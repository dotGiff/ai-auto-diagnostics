"""Guided runbooks for `autodiag go`: one TOML file per runbook in this folder, read with `tomllib`.

A runbook has a `name`, a `title`, a one-line `summary` and an ordered list of `steps`. Step kinds:

- `run`: an autodiag command line, without the leading `autodiag`. `{vehicle}` is the chosen car and
  `{newest_scan}` the newest `scans/scan_*.json` in its folder.
- `pause`: a physical step in plain words. Enter continues.
- `show`: prints something from the vehicle folder: `car-file` (status line and open items) or `newest` (the newest
  file in `logs/` and `scans/`).
- `when`: its `steps` run only if `file` exists in the vehicle folder.
- `choose`: a menu of `options`, each a `label` and a list of `run` and `pause` steps, plus "none".
- `agent`: the hand-off to an agent. The last step.

Read-only: a `run` step may only call a command in `READ_ONLY`. Anything else (`clear`, `raw`, any command that
could write to the car) is refused when the runbook loads.
"""

from __future__ import annotations

import shlex
import tomllib
from dataclasses import dataclass
from importlib import resources
from typing import Any

from autodiag.contract import DataError, GuardRefusal, UsageError

KINDS = ("run", "pause", "show", "when", "choose", "agent")
SHOWS = ("car-file", "newest")
PLACEHOLDERS = ("{vehicle}", "{newest_scan}")

# Commands a runbook step may call, and for those with an action word, the actions allowed (None: any).
# Every one of them only reads from the car, or reads saved files. Add to this list with care.
READ_ONLY: dict[str, frozenset[str] | None] = {
    "report": None,
    "scan": None,
    "trend": None,
    "triage": None,
    "brief": None,
    "cold": None,
    "log": None,
    "charging": frozenset({"log", "guide", "check"}),
    "fix-check": frozenset({"status", "recipe"}),
}
# Options that make an allowed command write somewhere a runbook shouldn't: fix-check's saved verdict (and the
# odometer that goes with it), and output paths of the caller's choosing.
WRITE_OPTIONS = frozenset({"--apply", "--odometer", "--out", "--chart"})


@dataclass(frozen=True)
class Step:
    kind: str
    text: str = ""
    command: str | None = None
    file: str | None = None
    show: str | None = None
    steps: tuple[Step, ...] = ()
    options: tuple[tuple[str, tuple[Step, ...]], ...] = ()

    def argv(self, vehicle: str, newest_scan: str | None = None) -> list[str]:
        """The command's arguments with the placeholders filled in (`newest_scan` None leaves it as written)."""
        out = []
        for token in shlex.split(self.command or ""):
            token = token.replace("{vehicle}", vehicle)
            if newest_scan is not None:
                token = token.replace("{newest_scan}", newest_scan)
            out.append(token)
        return out


@dataclass(frozen=True)
class Runbook:
    name: str
    title: str
    summary: str
    steps: tuple[Step, ...]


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
    return [load(n) for n in names()]


def _bad(name: str, what: str) -> DataError:
    return DataError(
        "bad_runbook", f"Runbook {name!r}: {what}.", f"Fix src/autodiag/runbooks/{name}.toml; this is a bug."
    )


def parse(text: str, name: str) -> Runbook:
    """A runbook from its TOML text. Checks its shape and refuses any step that is not read-only."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise _bad(name, f"not valid TOML ({exc})") from None
    for key in ("name", "title", "summary"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise _bad(name, f"`{key}` must be a non-empty string")
    if data["name"] != name:
        raise _bad(name, f"`name` is {data['name']!r}, not the file's name")
    steps = _steps(data.get("steps"), name, top=True)
    agents = [i for i, s in enumerate(steps) if s.kind == "agent"]
    if agents != [len(steps) - 1]:
        raise _bad(name, "it needs exactly one `agent` step, and it must be the last")
    return Runbook(name=name, title=data["title"], summary=data["summary"], steps=steps)


def _steps(raw: Any, name: str, top: bool, inner: tuple[str, ...] = KINDS) -> tuple[Step, ...]:
    if not isinstance(raw, list) or not raw:
        raise _bad(name, "`steps` must be a non-empty list of steps")
    return tuple(_step(s, name, top, inner) for s in raw)


def _step(raw: Any, name: str, top: bool, allowed: tuple[str, ...]) -> Step:
    if not isinstance(raw, dict):
        raise _bad(name, "each step must be a table")
    kind = raw.get("kind")
    if kind not in allowed:
        raise _bad(name, f"step kind {kind!r} is not one of {', '.join(allowed)}")
    text = raw.get("text", "")
    if not isinstance(text, str):
        raise _bad(name, "a step's `text` must be a string")
    if kind == "run":
        command = raw.get("command")
        if not isinstance(command, str) or not command.strip():
            raise _bad(name, "a `run` step needs a `command`")
        check_read_only(command, name)
        return Step(kind, text, command=command)
    if kind == "pause":
        if not text.strip():
            raise _bad(name, "a `pause` step needs `text` saying what to do")
        return Step(kind, text)
    if kind == "show":
        if raw.get("show") not in SHOWS:
            raise _bad(name, f"a `show` step's `show` must be one of {', '.join(SHOWS)}")
        return Step(kind, text, show=raw["show"])
    if kind == "when":
        file = raw.get("file")
        if not isinstance(file, str) or not file or "/" in file or "\\" in file or file.startswith("."):
            raise _bad(name, "a `when` step needs `file`, a plain file name in the vehicle folder")
        return Step(kind, text, file=file, steps=_steps(raw.get("steps"), name, False, ("run", "pause", "show")))
    if kind == "choose":
        options = raw.get("options")
        if not isinstance(options, list) or not options:
            raise _bad(name, "a `choose` step needs `options`")
        parsed = []
        for opt in options:
            label = opt.get("label") if isinstance(opt, dict) else None
            if not isinstance(label, str) or not label.strip():
                raise _bad(name, "each option needs a `label`")
            parsed.append((label, _steps(opt.get("steps"), name, False, ("run", "pause"))))
        return Step(kind, text, options=tuple(parsed))
    if not top:
        raise _bad(name, "the `agent` step belongs at the top level")
    return Step(kind, text)


def check_read_only(command: str, name: str) -> None:
    """Refuse a step command that is not on the read-only allow-list."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise _bad(name, f"can't split the command {command!r} ({exc})") from None
    if argv and argv[0] == "autodiag":
        raise _bad(name, f"write the command {command!r} without the leading `autodiag`")
    cmd = argv[0] if argv else ""
    if cmd not in READ_ONLY:
        raise GuardRefusal(
            "runbook_not_read_only",
            f"Runbook {name!r} has a step that runs `autodiag {cmd}`, which is not on the read-only list.",
            f"Runbook steps may only run: {', '.join(sorted(READ_ONLY))}. Run anything else by hand.",
        )
    writes = sorted({a.split("=", 1)[0] for a in argv[1:]} & WRITE_OPTIONS)
    if writes:
        raise GuardRefusal(
            "runbook_not_read_only",
            f"Runbook {name!r} has a step that runs `autodiag {cmd}` with {', '.join(writes)}, which writes files.",
            "Take that option out of the step, or run it by hand.",
        )
    actions = READ_ONLY[cmd]
    if actions is not None:
        # The action is the word right after the command, never a later word (an option's value could pose as one).
        action = argv[1] if len(argv) > 1 else None
        if action not in actions:
            raise GuardRefusal(
                "runbook_not_read_only",
                f"Runbook {name!r} has a step that runs `autodiag {cmd} {action or ''}`, and only "
                f"{', '.join(sorted(actions))} are allowed for {cmd}.",
                "Change the step to an allowed action, or run that one by hand.",
            )
