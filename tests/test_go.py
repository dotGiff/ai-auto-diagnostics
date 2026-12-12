"""`autodiag go`: guided runbooks. Answers are scripted on a fake terminal; adapter steps use the fake adapter; the
agent launcher is stubbed. No real port, no real agent."""

import io
import json
import re
import shutil
from pathlib import Path

import pytest

from autodiag import runbooks
from autodiag.cli import main
from autodiag.commands import go
from autodiag.contract import ExitCode, GuardRefusal
from autodiag.skill_files import skills_dir
from fake_adapter import REPLIES as FAKE_REPLIES
from fake_adapter import install as install_fake_adapter

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# A made-up VIN, split so the personal-data check doesn't read it as one.
VIN = "1ZZZZ" + "ZZZZ0" + "0012345"
REPLIES = {
    **FAKE_REPLIES,
    "0100": ["41 00 BF 3F A8 13"],
    "0120": ["41 20 00 00 11 00"],
    "0902": ["49 02 01 " + " ".join(f"{b:02X}" for b in VIN.encode())],
    "010C": ["41 0C 00 00"],
    "03": ["43 00"],
    "07": ["47 00"],
    "0A": ["4A 00"],
    "0101": ["41 01 00 07 65 00"],
}


class FakeTerminal(io.StringIO):
    """stdin that says it is a terminal and holds the scripted answers, one per line."""

    def isatty(self) -> bool:
        return True


@pytest.fixture
def answers(monkeypatch):
    def script(*lines: str) -> None:
        monkeypatch.setattr("sys.stdin", FakeTerminal("".join(f"{line}\n" for line in lines)))

    return script


@pytest.fixture
def fusion(data_home) -> Path:
    vdir = data_home / "vehicles" / "fusion"
    shutil.copytree(FIXTURES / "fusion", vdir)
    return vdir


@pytest.fixture
def ran(monkeypatch) -> list[list[str]]:
    """Stub the child process: record each command, succeed."""
    calls: list[list[str]] = []

    def fake(argv, data_home):
        calls.append(argv)
        return 0

    monkeypatch.setattr(go, "run_command", fake)
    return calls


@pytest.fixture
def launched(monkeypatch) -> list[tuple[list[str], Path]]:
    calls: list[tuple[list[str], Path]] = []
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: calls.append((argv, cwd)) or 0)
    monkeypatch.setattr(go.shutil, "which", lambda name: f"/usr/bin/{name}")
    return calls


def _go(capsys, *argv: str) -> tuple[int, dict]:
    code = main(["go", *argv])
    out = capsys.readouterr().out
    return code, out


def _prompt_file(vdir: Path) -> Path:
    files = sorted((vdir / "runs").glob("*-continue-prompt*.md"))
    assert len(files) == 1, files
    return files[0]


def _commands(calls: list[list[str]]) -> list[str]:
    return [" ".join(c[:2]) for c in calls]


# ---- the allow-list ----


@pytest.mark.parametrize("name", runbooks.names())
def test_every_packaged_runbook_loads_and_is_read_only(name):
    rb = runbooks.load(name)
    assert rb.steps[-1].kind == "agent"


RUNBOOK = """
name = "t"
title = "T"
summary = "S"
[[steps]]
kind = "run"
command = "{cmd}"
[[steps]]
kind = "agent"
"""


@pytest.mark.parametrize("cmd", ["clear --yes", "raw 0100", "clear-check", "fix-check start P0420", "car new x"])
def test_allow_list_refuses_writes(cmd):
    with pytest.raises(GuardRefusal) as err:
        runbooks.parse(RUNBOOK.replace("{cmd}", cmd), "t")
    assert err.value.exit_code == ExitCode.GUARD
    assert "read-only" in err.value.cause or "only" in err.value.cause


def test_allow_list_refuses_clear_inside_a_choice():
    text = RUNBOOK.replace(
        '[[steps]]\nkind = "agent"',
        '[[steps]]\nkind = "choose"\n[[steps.options]]\nlabel = "x"\n'
        '[[steps.options.steps]]\nkind = "run"\ncommand = "clear --yes"\n[[steps]]\nkind = "agent"',
    ).replace("{cmd}", "scan")
    with pytest.raises(GuardRefusal):
        runbooks.parse(text, "t")


def test_allow_list_takes_read_only_commands():
    rb = runbooks.parse(RUNBOOK.replace("{cmd}", "fix-check status --vehicle {vehicle}"), "t")
    assert rb.steps[0].argv("demo") == ["fix-check", "status", "--vehicle", "demo"]


# ---- no terminal, --json, --plan ----


def test_no_terminal_exits_2_and_names_plan(fusion, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["go", "continue", "--vehicle", "fusion"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "autodiag go continue --plan --json" in err


def test_json_exits_2_and_names_plan(fusion, capsys, answers):
    answers("")
    assert main(["go", "continue", "--json"]) == ExitCode.USAGE
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "needs_terminal"
    assert "--plan --json" in out["fix"]


def test_plan_json_lists_steps_and_runs_nothing(fusion, capsys, ran):
    assert main(["go", "continue", "--plan", "--json", "--vehicle", "fusion"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert ran == []
    assert out["mode"] == "plan" and out["files"] == []
    kinds = [s["kind"] for s in out["steps"]]
    assert kinds[0] == "run" and kinds[-1] == "agent"
    assert {"pause", "show", "when", "choose"} <= set(kinds)
    for s in out["steps"]:
        assert set(s) >= {"kind", "text", "command"}
    assert out["steps"][0]["command"] == "autodiag report fusion"
    assert not (fusion / "runs").exists()


def test_plan_without_a_car_shows_a_blank(data_home, capsys):
    assert main(["go", "continue", "--plan"]) == 0
    assert "autodiag scan --vehicle <vehicle>" in capsys.readouterr().out


# ---- picking ----


def test_picker_lists_runbooks_and_picks_by_number(fusion, capsys, answers, ran, monkeypatch):
    monkeypatch.setenv("AUTODIAG_VEHICLE", "fusion")
    answers("7", "1", "q")  # a bad number, then continue, then quit at the first pause
    code, out = _go(capsys)
    assert code == 0
    assert "1. continue:" in out
    assert "Car: fusion (from the default vehicle)." in out
    assert _commands(ran) == ["report fusion"]


def test_no_car_lists_cars_and_asks(data_home, capsys, answers, ran):
    for name in ("alpha-car", "beta-car"):
        (data_home / "vehicles" / name).mkdir()
    answers("2", "q")
    code, out = _go(capsys, "continue")
    assert code == 0
    assert "1. alpha-car" in out and "Car: beta-car." in out
    assert ran == [["report", "beta-car"]]


def test_no_cars_names_car_new(data_home, capsys, answers):
    answers("")
    assert main(["go", "continue"]) == ExitCode.USAGE
    assert "autodiag car new" in capsys.readouterr().err


# ---- the run ----


def test_skip_and_quit(fusion, capsys, answers, ran, launched):
    answers("s", "q")  # skip the key-on pause, quit at the choice
    code, out = _go(capsys, "continue", "--vehicle", "fusion")
    assert code == 0
    assert "scan" in _commands(ran)[1]
    prompt = _prompt_file(fusion).read_text()
    assert "Key ON, engine off. Do not start the engine. Press Enter when the key is on.: skipped" in prompt
    assert "stopped early" in prompt
    assert "Open the agent now?" not in out  # quitting never opens the agent
    assert launched == []


def test_failing_step_retry_then_skip(fusion, capsys, answers, monkeypatch, launched):
    results = iter([0, 3, 0, 4] + [0] * 20)  # report ok; scan fails, retried ok; fix-check fails, skipped
    calls = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: calls.append(argv) or next(results))
    answers("", "r", "s", "0", "", "n")
    code, out = _go(capsys, "continue", "--vehicle", "fusion")
    assert code == 0
    assert _commands(calls)[:4] == ["report fusion", "scan --vehicle", "scan --vehicle", "fix-check status"]
    assert "That step failed (exit 3)" in out and "That step failed (exit 4)" in out
    prompt = _prompt_file(fusion).read_text()
    assert "skipped after it failed (exit 4)" in prompt
    assert "The morning-after scan" in prompt and ": ran" in prompt


def test_when_step_runs_only_with_fixes_json(fusion, capsys, answers, ran, launched):
    answers("", "0", "", "n")
    _go(capsys, "continue", "--vehicle", "fusion")
    assert any(c[:2] == ["fix-check", "status"] for c in ran)

    ran.clear()
    (fusion / "fixes.json").unlink()
    shutil.rmtree(fusion / "runs")
    answers("", "0", "", "n")
    _go(capsys, "continue", "--vehicle", "fusion")
    assert not any(c[0] == "fix-check" for c in ran)
    assert "not needed: no fixes.json" in _prompt_file(fusion).read_text()


def test_choose_runs_the_option(fusion, capsys, answers, ran, launched):
    answers("", "3", "", "n")
    _go(capsys, "continue", "--vehicle", "fusion")
    assert ["brief", "idle-2500"] in ran
    assert ran[-1] == ["report", "fusion"]


def test_go_continue_end_to_end_on_the_fake_adapter(fusion, capsys, answers, monkeypatch, launched):
    """Every step runs the real command (in this process, so the fake adapter answers) and the scan is saved."""
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    codes = []

    def in_process(argv, h):
        monkeypatch.chdir(h)  # the child runs in the data home
        codes.append((argv[0], main(argv)))
        return codes[-1][1]

    monkeypatch.setattr(go, "run_command", in_process)
    scans_before = set((fusion / "scans").glob("scan_*.json"))
    answers("", "4", "", "y")
    code, out = _go(capsys, "continue", "--vehicle", "fusion")
    assert code == 0, out
    assert [c for c in codes if c[1] != 0] == []
    assert [c[0] for c in codes] == ["report", "scan", "fix-check", "trend", "triage", "brief", "report"]
    new_scans = set((fusion / "scans").glob("scan_*.json")) - scans_before
    assert len(new_scans) == 1
    new_scan = new_scans.pop()
    prompt = _prompt_file(fusion).read_text()
    assert f"scans/{new_scan.name} (today)" in prompt
    assert "Pick up from here" in prompt and "fusion" in prompt
    assert "2026-12-01_1" in prompt  # the fix-check verdict from fixes.json
    assert json.loads(new_scan.read_text())["vin_last6"] == VIN[-6:]  # the car gave a VIN this run
    assert VIN not in prompt and VIN[-6:] not in prompt
    assert re.findall(r"[A-HJ-NPR-Z0-9]{17}", prompt.upper()) == []  # no 17-character VIN run anywhere
    assert str(fusion.parent) not in prompt  # file names relative to the data home, no home folder path
    assert "Runbook continue finished." in out
    assert len(launched) == 1


# ---- the hand-off ----


def test_launcher_gets_plugin_dir_prompt_and_home(fusion, data_home, capsys, answers, ran, launched):
    answers("", "0", "", "")
    _go(capsys, "continue", "--vehicle", "fusion")
    (argv, cwd), prompt = launched[0], _prompt_file(fusion).read_text()
    assert cwd == data_home
    assert argv[1:] == ["--plugin-dir", str(skills_dir().parent), prompt]
    assert argv[0] == "claude"  # the config default


def test_launcher_command_from_config(fusion, data_home, capsys, answers, ran, launched):
    (data_home / "config.toml").write_text('[agent]\ncommand = "other-agent --flag"\nargs = "--prompt={prompt}"\n')
    answers("", "0", "", "y")
    _go(capsys, "continue", "--vehicle", "fusion")
    argv, _ = launched[0]
    assert argv == ["other-agent", "--flag", "--prompt=" + _prompt_file(fusion).read_text()]


def test_agent_not_found_prints_the_fix_and_exits_0(fusion, capsys, answers, ran, monkeypatch):
    monkeypatch.setattr(go.shutil, "which", lambda name: None)
    launched = []
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: launched.append(argv) or 0)
    answers("", "0", "", "y")
    code, out = _go(capsys, "continue", "--vehicle", "fusion")
    assert code == 0 and launched == []
    assert "was not found. Install it, or set `command` under [agent]" in out
    assert _prompt_file(fusion).is_file()


def test_no_agent_skips_the_question(fusion, capsys, answers, ran, launched):
    answers("", "0", "")
    code, out = _go(capsys, "continue", "--vehicle", "fusion", "--no-agent")
    assert code == 0 and launched == []
    assert "Open the agent now?" not in out
    assert "---- prompt for the agent ----" in out


def test_prompt_never_overwrites(fusion, capsys, answers, ran, launched):
    for _ in range(2):
        answers("", "0", "", "n")
        _go(capsys, "continue", "--vehicle", "fusion")
    assert len(list((fusion / "runs").glob("*-continue-prompt*.md"))) == 2
