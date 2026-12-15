"""Ticket 17: hints name real commands, never the old repo's.

Two guards. Every string and comment in src/ (and every text file shipped with it), the skills, docs, runbooks and
README is free of the old command names (`obd_tool`, `./diag`, `lean_check`, `obd_log`). And every `autodiag ...`
command written there (in backticks, even wrapped across two markdown lines, in single quotes, or bare when a real
command word follows "autodiag ") names a real command, subcommand and options, checked against the real argparse
parser (`autodiag.cli.build_parser`). In Python the strings are read from the syntax tree, so an f-string
(each `{...}` read as `<v>`) and literals joined by the parser or by `+` are checked as the one text they make.
Each runbook step's `command =` line is filled in and parsed by the real parser.
"""

import argparse
import ast
import contextlib
import io
import re
import tokenize
from pathlib import Path

import pytest

from autodiag import runbooks
from autodiag.cli import build_parser
from autodiag.contract import UsageError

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


HOLE = "<v>"  # what an f-string's {...} (or a non-string joined with +) reads as


def _joined(node: ast.AST) -> str | None:
    """The text a string expression makes, each value filled in as HOLE; None when it isn't a string."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else HOLE for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _joined(node.left), _joined(node.right)
        if left is None and right is None:
            return None
        return (HOLE if left is None else left) + (HOLE if right is None else right)
    return None


def _py_strings(source: str) -> list[tuple[int, str]]:
    """(line, text) of every whole string in Python source: adjacent literals, f-strings and `+` joins read as one
    text, each line of it on its own. Strings inside an f-string's values or a `+` operand are read too."""
    out: list[tuple[int, str]] = []

    def visit(node: ast.AST) -> None:
        text = _joined(node)
        if text is None:
            for child in ast.iter_child_nodes(node):
                visit(child)
            return
        out.extend((node.lineno + i, line) for i, line in enumerate(text.splitlines()))
        if isinstance(node, ast.JoinedStr):
            for v in node.values:
                if isinstance(v, ast.FormattedValue):
                    visit(v.value)
        elif isinstance(node, ast.BinOp):
            for side in (node.left, node.right):
                if _joined(side) is None:
                    visit(side)
                elif isinstance(side, ast.BinOp | ast.JoinedStr):  # a value inside a nested join
                    for child in ast.walk(side):
                        if isinstance(child, ast.FormattedValue):
                            visit(child.value)

    visit(ast.parse(source))
    comments = [
        (t.start[0], t.string)
        for t in tokenize.generate_tokens(io.StringIO(source).readline)
        if t.type == tokenize.COMMENT
    ]
    return out + comments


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
# A command in backticks or single quotes, or bare ("run autodiag scan --vehicle x") when the word after "autodiag "
# is a real command and the word after that an option or one of its subcommands: a bare one runs to the end of its
# clause (a word ending in . , ; : ! or ?), see _bare_spec. Prose ("the autodiag car file") is skipped.
COMMAND = re.compile(r"`autodiag ([^`]+)`|'autodiag ([^'\n]+)'")
BARE = re.compile(r"(?<![`'\w/.<-])autodiag ([a-z][a-z-]*(?: [^\s`'\"]+)*)")


def _subparsers() -> dict[str, argparse.ArgumentParser]:
    parser = build_parser()
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return dict(action.choices)


def _check(spec: str, parsers: dict[str, argparse.ArgumentParser]) -> str | None:
    """Why `autodiag <spec>` isn't a real command, or None. Placeholders (<x>, [x], ..., a|b) end the check."""
    words = spec.split()
    name = words[0]
    if name == HOLE:  # an f-string fills the command name in: some command must take every option (ticket 29)
        flags = {w.split("=", 1)[0].rstrip(",.;:)") for w in words[1:] if w.startswith("-")}
        takes = [n for n, p in parsers.items() if flags <= {o for a in p._actions for o in a.option_strings}]
        return None if takes else f"no command takes {', '.join(sorted(flags))}"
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


def _bare_spec(spec: str) -> str:
    """A bare command up to the end of its clause: "scan --vehicle x, then triage" -> "scan --vehicle x"."""
    out = []
    for w in spec.split():
        out.append(w.rstrip(".,;:!?"))
        if w[-1] in ".,;:!?":
            break
    return " ".join(out)


def _specs(line: str, parsers) -> list[str]:
    """Every `autodiag ...` command written in a line: backticked, single-quoted, or bare with a real command word."""
    specs = [m.group(1) or m.group(2) for m in COMMAND.finditer(line)]
    specs += [s for m in BARE.finditer(line) if _is_bare_command(s := _bare_spec(m.group(1)), parsers)]
    return specs


def _is_bare_command(spec: str, parsers) -> bool:
    """A bare `autodiag <word> <next>` is a command only when <word> is a real command and <next> an option or one of
    its subcommands; anything else is prose."""
    words = spec.split()
    if len(words) < 2 or words[0] not in parsers:
        return False
    sub = parsers[words[0]]
    choices = next((a.choices for a in sub._actions if not a.option_strings and a.choices), None) or ()
    return words[1].startswith("-") or words[1] in choices


def _bad_commands(lines, parsers) -> list[str]:
    return [
        f"{n}: `autodiag {spec}`: {why}"
        for n, line in lines
        for spec in _specs(line, parsers)
        if (why := _check(spec, parsers))
    ]


def _unwrapped(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Text lines with a backtick span that wraps onto the next line joined to it (markdown wraps long spans)."""
    out, i = [], 0
    while i < len(lines):
        n, line = lines[i]
        if line.replace("```", "").count("`") % 2 and i + 1 < len(lines):
            line, i = line + " " + lines[i + 1][1].lstrip(), i + 1
        out.append((n, line))
        i += 1
    return out


def _hint_lines(path: Path) -> list[tuple[int, str]]:
    if path.suffix == ".py":
        return _py_strings(path.read_text(encoding="utf-8"))
    return _unwrapped(_lines(path))


def test_every_autodiag_command_in_hints_is_real():
    parsers = _subparsers()
    bad = [f"{path.relative_to(ROOT)}:{b}" for path in _files() for b in _bad_commands(_hint_lines(path), parsers)]
    assert not bad, "\n".join(bad)


def test_the_guard_reads_the_f_string_hints_in_src():
    n = sum(
        HOLE in (m.group(1) or m.group(2) or "")
        for p in SRC.rglob("*.py")
        for _, ln in _hint_lines(p)
        for m in COMMAND.finditer(ln)
    )
    assert n >= 20, n  # e.g. misfire's re-scan step, go's next steps, nhtsa's hint


@pytest.mark.parametrize(
    "source",
    [
        'f"run `autodiag misfire verdikt --vehicle {veh}`"',  # an f-string: {veh} read as <v>
        'f"run `autodiag scan --vehicel {veh}`"',
        '("run `autodiag lean "\n "check --vehicle x`")',  # a span split across joined literals
        '"run `autodiag scan " + "--vehicel x`"',  # joined with +
        '"run `autodiag scan --vehicle " + name + " --nope`"',  # a variable in the middle
        "f\"{'`autodiag lean check`' if x else ''}\"",  # a string inside an f-string's value
    ],
    ids=["f-string-sub", "f-string-option", "joined", "plus", "plus-variable", "inside-value"],
)
def test_the_guard_reads_whole_python_strings(source):
    assert _bad_commands(_py_strings(source), _subparsers()), source


@pytest.mark.parametrize(
    "source",
    [
        "\"run 'autodiag scan --vehicel x' first\"",  # a single-quoted span
        '"run autodiag scan --vehicel x, then triage"',  # no quotes: a real command word, then an option
        '"then autodiag lean trims --nope."',  # a real command and subcommand, then a bad option
    ],
    ids=["single-quoted", "bare-option", "bare-subcommand-option"],
)
def test_the_guard_reads_single_quoted_and_bare_commands(source):  # ticket 29
    assert _bad_commands(_py_strings(source), _subparsers()), source


def test_the_guard_reads_a_backtick_span_wrapped_across_markdown_lines():  # ticket 29
    lines = list(enumerate(["Run `autodiag scan", "--vehicel x` before the drive.", "Then `autodiag triage`."], 1))
    assert _bad_commands(_unwrapped(lines), _subparsers()) == [
        "1: `autodiag scan --vehicel x`: scan has no option --vehicel"
    ]
    assert not _bad_commands(_unwrapped(list(enumerate(["Run `autodiag scan", "--vehicle x` now."], 1))), _subparsers())


def test_the_bare_check_skips_prose_and_unknown_words():  # ticket 29
    for ok in (
        '"autodiag scan --vehicle x, then the car file"',  # the clause ends at the comma
        '"the autodiag project reads cars"',  # not a command word
        '"the autodiag car file lives in reports"',  # a command word, but prose after it
        '"python -m autodiag.docs_gen --check"',  # a module path, not the command
        "\"don't run 'autodiag' alone\"",
    ):
        assert not _bad_commands(_py_strings(ok), _subparsers()), ok


def test_the_guard_checks_options_when_the_command_name_is_a_hole():  # ticket 29
    assert _bad_commands(_py_strings('f"`autodiag {name} --vehicel x`"'), _subparsers())
    assert not _bad_commands(_py_strings('f"`autodiag {name} --vehicle x --json`"'), _subparsers())


def test_the_guard_passes_a_good_f_string():
    assert not _bad_commands(_py_strings('f"`autodiag misfire verdict --vehicle {veh}`"'), _subparsers())
    assert not _bad_commands(_py_strings('f"`autodiag {name} --help`"'), _subparsers())


# ----------------------------------------------------------------------------- runbook `command =` lines
SAMPLE = {"vehicle": "fixture-car", "newest_scan": "scan_2026-01-01_0900.json", "year": "2014", "odometer": "90000"}


def _argv_error(argv: list[str]) -> str | None:
    """The parser's complaint about argv, or None when it parses."""
    err = io.StringIO()
    try:
        with contextlib.redirect_stderr(err):
            build_parser().parse_args(argv)
    except UsageError as e:
        return str(e)
    except SystemExit as e:  # argparse's own exit (--help)
        return err.getvalue().strip() or None if e.code else None
    return None


def _runbook_argv(step: runbooks.Step) -> list[str]:
    names = set(runbooks.PLACEHOLDER.findall(step.command or ""))
    answers = {n: SAMPLE.get(n, "123456" if "vin" in n else "1") for n in names}  # "1" parses as a name or number
    return step.argv(SAMPLE["vehicle"], SAMPLE["newest_scan"], answers)


def test_every_runbook_command_parses():
    bad, checked = [], 0
    for rb in runbooks.all_runbooks():
        for step in runbooks.walk(rb.steps):
            if step.command:
                checked += 1
                if why := _argv_error(_runbook_argv(step)):
                    bad.append(f"{rb.name}: {step.command}: {why}")
    assert checked > 20, checked  # the walk reached the steps (nested ones too)
    assert not bad, "\n".join(bad)


def test_the_runbook_check_catches_a_bad_command():
    assert _argv_error(["scan", "--vehicel", "fixture-car"])
    assert _argv_error(["triage", "--nope", "scan_x.json"])
    assert _argv_error(["lean", "check"])
    assert _argv_error(["scan", "--vehicle", "fixture-car"]) is None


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
