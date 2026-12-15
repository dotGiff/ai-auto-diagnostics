"""Ticket 17: hints name real commands, never the old repo's.

Two guards. Every string and comment in src/ (and every text file shipped with it), the skills, docs, runbooks and
README is free of the old command names (`obd_tool`, `./diag`, `lean_check`, `obd_log`). And every `autodiag ...`
command written in backticks there names a real command, subcommand and options, checked against the real
argparse parser (`autodiag.cli.build_parser`).
"""

import argparse
import ast
import io
import re
import tokenize
from pathlib import Path

import pytest

from autodiag.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "autodiag"
TEXT_SUFFIXES = {".md", ".toml", ".json", ".txt", ".html", ".tsv"}

# ... and the old tools named as a command in backticks (`fix_check status`, `evap_check monitor`)
OLD = re.compile(
    r"\./diag\b|\bobd_tool\b|\blean_check\b|\bobd_log\b|\bcat_temp_capture\b|\bleak_hunt \d"
    r"|`(evap|fix|cat|cold|cooling|clear|lean)_check\b"
)
# Not hints: the scan `source` value scans have always saved ("obd_tool"), the analysis module `lean_check` named as
# code (`lean_check.analyse_trims`, `lean_check_verdict`, `autodiag lean --json`'s "lean_check.trims" kind), and
# lines that say where ported code came from.
ALLOWED = re.compile(r"\"obd_tool\"|\blean_check(\.\w|_\w)|autodiag\.analysis\.lean_check\b")
PROVENANCE = re.compile(r"old repo|ported from|old obd_tool|old `obd_tool", re.I)


def _py_text(path: Path) -> list[tuple[int, str]]:
    """(line, text) of every string literal and comment in a Python file: what a person can read, not the code. A
    string on a source line that says where it came from ("old repo") is left out, e.g. a pattern for old text."""
    source = path.read_text(encoding="utf-8")
    physical = source.splitlines()
    out = []
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type in (tokenize.STRING, tokenize.COMMENT) or tok.type == getattr(tokenize, "FSTRING_MIDDLE", -1):
            if PROVENANCE.search(physical[tok.start[0] - 1]):
                continue
            for i, line in enumerate(tok.string.splitlines()):
                out.append((tok.start[0] + i, line))
    return out


def _files():
    yield from sorted(SRC.rglob("*.py"))
    yield from sorted(p for p in SRC.rglob("*") if p.suffix in TEXT_SUFFIXES)
    for top in ("skills", "docs"):
        yield from sorted(p for p in (ROOT / top).rglob("*") if p.suffix in TEXT_SUFFIXES)
    yield ROOT / "README.md"
    yield ROOT / "llms.txt"


def _lines(path: Path) -> list[tuple[int, str]]:
    if path.suffix == ".py":
        return _py_text(path)
    return list(enumerate(path.read_text(encoding="utf-8").splitlines(), 1))


def test_no_old_command_names():
    hits = []
    for path in _files():
        for n, line in _lines(path):
            if PROVENANCE.search(line):
                continue
            if OLD.search(ALLOWED.sub("", line)):
                hits.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()[:120]}")
    assert not hits, "old command names (use the `autodiag ...` command):\n" + "\n".join(hits)


def test_the_guard_catches_old_names():
    for bad in (
        "run `./diag <v> obd_tool scan`",
        "lean_check when it lands",
        "obd_log cold_start",
        "`fix_check status`",
    ):
        assert OLD.search(ALLOWED.sub("", bad)), bad
    for ok in (
        'source "obd_tool"',
        '"kind": "lean_check.trims"',
        "See autodiag.analysis.lean_check.",
        "leak_hunt logs",
    ):
        assert not OLD.search(ALLOWED.sub("", ok)), ok


# ----------------------------------------------------------------------------- every `autodiag ...` is real
COMMAND = re.compile(r"`autodiag ([^`]+)`")


def _subparsers() -> dict[str, argparse.ArgumentParser]:
    parser = build_parser()
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return dict(action.choices)


def _check(spec: str, parsers: dict[str, argparse.ArgumentParser]) -> str | None:
    """Why `autodiag <spec>` isn't a real command, or None. Placeholders (<x>, [x], ..., a|b) end the check."""
    words = spec.split()
    name = words[0]
    if name.startswith(("<", "-")) or name in ("<command>",):
        return None
    if name not in parsers:
        return f"no command {name!r}"
    sub = parsers[name]
    options = {o for a in sub._actions for o in a.option_strings}
    choices = next((a.choices for a in sub._actions if not a.option_strings and a.choices), None)
    for i, w in enumerate(words[1:]):
        if w.startswith("-"):
            flag = w.split("=", 1)[0].rstrip(",.;:)")
            if flag not in options:
                return f"{name} has no option {flag}"
        elif i == 0 and choices and re.fullmatch(r"[a-z][a-z-]*", w) and w not in choices:
            return f"{name} has no {w!r} (choices: {', '.join(choices)})"
    return None


def test_every_autodiag_command_in_hints_is_real():
    parsers = _subparsers()
    bad = []
    for path in _files():
        for n, line in _lines(path):
            for m in COMMAND.finditer(line):
                why = _check(m.group(1), parsers)
                if why:
                    bad.append(f"{path.relative_to(ROOT)}:{n}: `autodiag {m.group(1)}`: {why}")
    assert not bad, "\n".join(bad)


@pytest.mark.parametrize(
    "spec, ok",
    [
        ("scan --vehicle <v>", True),
        ("lean trims", True),
        ("fix-check status --fix <id>", True),
        ("obd_tool scan", False),
        ("lean check", False),
        ("scan --vehicel x", False),
    ],
)
def test_the_command_check_uses_the_real_parser(spec, ok):
    assert (_check(spec, _subparsers()) is None) is ok


def test_python_files_parse():  # the tokenizer above reads every file; a syntax error would hide hints
    for path in sorted(SRC.rglob("*.py")):
        ast.parse(path.read_text(encoding="utf-8"))
