"""Terminal views and `go` on a terminal (ticket 30). Made-up data only: the demo car and code lists typed here."""

import io
import json
import re
import shutil
from pathlib import Path

import pytest

from autodiag import runbooks, term, views
from autodiag.cli import main
from autodiag.commands import go

ROOT = Path(__file__).resolve().parent.parent
DEMO_SCAN = ROOT / "examples" / "demo-car" / "scans" / "scan_2026-10-12_1740.json"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class FakeTerminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def tty():
    out, err = io.StringIO(), io.StringIO()
    term.use(
        term.make_console(file=out, force_terminal=True, width=100, color_system="standard"),
        term.make_console(stderr=True, file=err, force_terminal=True, width=100, color_system="standard"),
    )
    return out, err


@pytest.fixture
def demo(data_home) -> Path:
    vdir = data_home / "vehicles" / "demo-car"
    shutil.copytree(ROOT / "examples" / "demo-car", vdir)
    return vdir


def _draw(renderable) -> str:
    buf = io.StringIO()
    term.make_console(file=buf, force_terminal=True, width=100, color_system="standard").print(renderable)
    return buf.getvalue()


def test_scan_view_shows_codes_with_titles_readiness_and_the_saved_file():
    drawn = _draw(views.scan(json.loads(DEMO_SCAN.read_text(encoding="utf-8")), "Calibration ID: PCM DEMO-CAL-1\n"))
    plain = ANSI.sub("", drawn)
    assert "Check engine light on" in plain and "VIN ending 100023" in plain
    for row in ("Stored      P0171   System Too Lean Bank 1", "Pending     P0174", "Permanent   P0171"):
        assert row in plain
    assert re.search(r"Evaporative system\s+incomplete", plain)
    assert "Freeze frame P0171" in plain
    assert "Calibration ID: PCM DEMO-CAL-1" in plain and "Since codes cleared:" in plain
    assert "add --plain to print it all here" in plain
    assert "\x1b[1;31m" in drawn  # the light on, the stored code kinds: bold red


def test_scan_view_with_no_codes_says_so():
    rec = {"ecus": {"PCM": {"stored": [], "pending": [], "permanent": []}}, "codes": {}, "mil": False}
    rec["codes"] = {"stored": [], "pending": [], "permanent": []}
    assert "No trouble codes." in ANSI.sub("", _draw(views.scan(rec, "")))


def test_triage_view_puts_a_safety_code_first_in_a_red_panel(data_home, capsys, tty):
    assert main(["triage", "--codes", "P0171,P0300"]) == 0
    plain = ANSI.sub("", tty[0].getvalue())
    assert plain.index("SAFETY P0300") < plain.index(" Code ") < plain.index(" P0171 ")
    assert "Before any test, stop if" in plain
    assert main(["--plain", "triage", "--codes", "P0171,P0300"]) == 0
    assert "SAFETY P0300. Check:" in capsys.readouterr().out  # the plain text is the old text


def test_scorecard_status_is_framed_in_the_grade_colour(data_home, capsys, tty):
    shutil.copytree(ROOT / "examples" / "demo-car", data_home / "listings" / "blue-wagon")
    assert main(["scorecard", "status", "blue-wagon"]) == 0
    drawn = tty[0].getvalue()
    assert "Grade now: D" in ANSI.sub("", drawn)
    assert "\x1b[1;31m╭" in drawn  # grade D: a bold red frame


def test_report_view(demo, tty):
    assert main(["report", "demo-car"]) == 0
    plain = ANSI.sub("", tty[0].getvalue())
    assert "─ demo-car ─" in plain and "Status: 1 stored (P0171)" in plain
    assert "wrote " in plain and "car-file.md" in plain


def test_next_view_lists_the_steps_as_a_table(demo, capsys, tty):
    argv = ["next", "set", "--vehicle", "demo-car", "--reason", "Check the trims warm"]
    argv += ["--step", "pause: Warm the engine", "--step", "run: scorecard grade {vehicle}"]
    assert main(argv) == 0
    plain = ANSI.sub("", tty[0].getvalue())
    assert "Saved." in plain and "Next: Check the trims warm" in plain
    assert re.search(r"2\s+autodiag scorecard grade demo-car\s+\S", plain)
    assert "pause: Warm the engine" in plain


# ---- go on a terminal: the same words and answers, in colour ----


def test_go_say_and_ask_are_styled_with_the_same_words(tty, monkeypatch):
    term.start(True)
    go.say("Step 3: Scan the car")
    monkeypatch.setattr("sys.stdin", FakeTerminal("yes\n"))
    assert go.ask("Save this verdict? [y/N] ") == "yes"
    drawn = tty[0].getvalue()
    assert ANSI.sub("", drawn) == "Step 3: Scan the car\nSave this verdict? [y/N] "
    assert "\x1b[1;35mStep 3" in drawn


def test_go_ask_end_of_input_still_means_quit(tty, monkeypatch):
    term.start(True)
    monkeypatch.setattr("sys.stdin", FakeTerminal(""))
    assert go.ask("Pick one [1-3, q to quit]: ") == "q"


def test_go_confirm_on_a_terminal_still_takes_a_typed_answer(demo, capsys, tty, monkeypatch):
    """A step with `confirm`: the same question and the same accepted answers as plain; `n` skips the step."""
    body = '[[steps]]\nkind = "run"\ntext = "Run it."\ncommand = "report {vehicle}"\nconfirm = "Write the car file?"\n'
    head = 'name = "t"\ntitle = "T"\nsummary = "S"\norder = 1\ncar = "pick"\nlistings = false\n'
    rb = runbooks.parse(f'{head}{body}\n[[steps]]\nkind = "agent"\n', "t")
    real = runbooks.load
    monkeypatch.setattr(runbooks, "load", lambda name: rb if name == "t" else real(name))
    ran: list[list[str]] = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: ran.append(argv) or 0)
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: 0)
    monkeypatch.setattr("sys.stdin", FakeTerminal("maybe\nn\n"))
    assert main(["go", "t", "--vehicle", "demo-car", "--no-agent"]) == 0
    plain = ANSI.sub("", tty[0].getvalue())
    assert "Write the car file? [y/N] " in plain
    assert "'maybe' isn't an answer here. Type y to go ahead; n or Enter to skip; q to quit." in plain
    assert "  Skipped." in plain and ran == []
    monkeypatch.setattr("sys.stdin", FakeTerminal("y\n"))
    assert main(["go", "t", "--vehicle", "demo-car", "--no-agent"]) == 0
    assert ran == [["report", "demo-car"]]


def test_scan_view_never_says_no_codes_when_a_list_was_not_read():
    rec = {
        "ecus": {},
        "codes": {"stored": [], "pending": [], "permanent": []},
        "dtc_undecoded": ["03", "07"],
        "not_read": ["codes", "readiness"],
    }
    plain = ANSI.sub("", _draw(views.scan(rec, "")))
    assert "No trouble codes." not in plain
    assert re.search(r"Stored\s+unknown\s+not read:", plain) and re.search(r"Permanent\s+unknown", plain)
    assert "Not read: readiness" in plain


def test_scan_view_points_to_module_codes_and_escapes_its_title():
    rec = {"file": "scan_[bold]x[/]", "ecus": {}, "codes": {"stored": [], "pending": [], "permanent": []}}
    rec["module_codes"] = {"ABS": {"codes": ["C1234"]}}
    plain = ANSI.sub("", _draw(views.scan(rec, "")))
    assert "Scan scan_[bold]x[/]" in plain and "Other modules' codes (--modules): in the saved scan." in plain


def test_triage_view_keeps_the_first_test(data_home, tty):
    assert main(["triage", "--codes", "P0171"]) == 0
    assert "First test: B, then the" in ANSI.sub("", tty[0].getvalue())


def test_go_steps_are_plain_when_go_is(monkeypatch, tmp_path):
    seen: list[dict] = []

    class Child:
        def __init__(self, argv, env, cwd):
            seen.append(env)

        def wait(self):
            return 0

    monkeypatch.setattr(go.subprocess, "Popen", Child)
    monkeypatch.delenv("NO_COLOR", raising=False)
    assert go.run_command(["ports"], tmp_path) == 0
    assert seen[-1]["NO_COLOR"] == "1"
    term.start(True)
    assert go.run_command(["ports"], tmp_path) == 0
    assert "NO_COLOR" not in seen[-1]


def _m6(value, lo, hi, status):
    return {
        "mid": 0x3A,
        "mid_name": "EVAP 0.090 Leak",
        "tid": 1,
        "tid_name": None,
        "index": 0,
        "value": value,
        "min": lo,
        "max": hi,
        "units": "Pa",
        "status": status,
    }


def test_scan_view_merges_an_evap_split_pair_before_calling_it_failed():
    rec = {"ecus": {}, "codes": {"stored": [], "pending": [], "permanent": []}}
    rec["mode06"] = [_m6(-2400.0, -1992.5, 8191.75, "FAIL"), _m6(-2400.0, -8192.0, -1992.5, "PASS")]
    assert "outside their limits" not in ANSI.sub("", _draw(views.scan(rec, "")))
    rec["mode06"] = [_m6(-519.0, -1992.5, 8191.75, "PASS"), _m6(-519.0, -8192.0, -1992.5, "FAIL")]
    assert "outside their limits" in ANSI.sub("", _draw(views.scan(rec, "")))


def test_scan_view_shows_the_car_shopping_lines():
    text = "## Car shopping\n  Odometer (01 A6): PCM: 64,000 mi\nFlags: none\n\n## Raw replies\n  0100: x"
    rec = {"ecus": {}, "codes": {"stored": [], "pending": [], "permanent": []}}
    plain = ANSI.sub("", _draw(views.scan(rec, text)))
    assert "Odometer (01 A6): PCM: 64,000 mi" in plain and "Flags: none" in plain and "0100: x" not in plain


@pytest.mark.parametrize(
    ("codes", "frame"),
    [
        ({"stored": ["P0171"], "pending": [], "permanent": []}, "\x1b[31m"),
        ({"stored": None, "pending": None, "permanent": None}, "\x1b[33m"),
        ({"stored": [], "pending": [], "permanent": []}, "\x1b[32m"),
    ],
)
def test_report_frame_is_yellow_when_codes_are_unknown(codes, frame):
    drawn = _draw(views.report({"vehicle": "demo-car", "codes": codes}, "Status: x"))
    assert drawn.startswith(frame)


def test_none_after_not_is_not_green():
    drawn = _draw(term.styled("Stored codes not read from TCM: unknown, not none. Pending: none"))
    assert drawn.count("32mnone") == 1 and drawn.index("32mnone") > drawn.index("Pending")
