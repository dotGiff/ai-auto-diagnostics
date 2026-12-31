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
from autodiag.contract import DataError, ExitCode, GuardRefusal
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
def kestrel(data_home) -> Path:
    vdir = data_home / "vehicles" / "kestrel"
    shutil.copytree(FIXTURES / "kestrel", vdir)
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


@pytest.mark.parametrize(
    "cmd",
    [
        "clear --yes",
        "raw 0100",
        "module write x",
        "nhtsa decode " + VIN,
        "scorecard init x --vin " + VIN,
        "maintenance log oil --odometer 1 --log other.csv",
        "maintenance due --schedule s.json",
        "compare a b --out page.html",
        "scorecard render x --out r.html",
        "scorecard status x --apply",
        "report demo --odometer 1",
        "fix-check status --odometer 1",
        "car",
        # an option's value must not stand in for the action
        "fix-check --scan status cleared",
        "fix-check --fix status start --odometer 1",
        "charging --log check log",
        # write options on allowed commands
        "fix-check status --apply --odometer 1000",
        "fix-check status --apply=1",
        "report demo --out car-file.md",
        "trend --chart out.svg",
        "log idle 60 --out x.csv",
    ],
)
def test_allow_list_refuses_writes(cmd):
    with pytest.raises(GuardRefusal) as err:
        runbooks.parse(RUNBOOK.replace("{cmd}", cmd), "t")
    assert err.value.exit_code == ExitCode.GUARD
    assert err.value.error == "runbook_not_read_only"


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


def test_no_terminal_exits_2_and_names_plan(kestrel, capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert main(["go", "continue", "--vehicle", "kestrel"]) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert "autodiag go continue --plan --json" in err


def test_json_exits_2_and_names_plan(kestrel, capsys, answers):
    answers("")
    assert main(["go", "continue", "--json"]) == ExitCode.USAGE
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "needs_terminal"
    assert "--plan --json" in out["fix"]


def test_plan_json_lists_steps_and_runs_nothing(kestrel, capsys, ran):
    assert main(["go", "continue", "--plan", "--json", "--vehicle", "kestrel"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert ran == []
    assert out["mode"] == "plan" and out["files"] == []
    kinds = [s["kind"] for s in out["steps"]]
    assert kinds[0] == "run" and kinds[-1] == "agent"
    assert {"pause", "show", "when", "choose"} <= set(kinds)
    for s in out["steps"]:
        assert set(s) >= {"kind", "text", "command"}
    assert out["steps"][0]["command"] == "autodiag report kestrel"
    assert not (kestrel / "runs").exists()


def test_plan_without_a_car_shows_a_blank(data_home, capsys):
    assert main(["go", "continue", "--plan"]) == 0
    assert "autodiag scan --vehicle <vehicle>" in capsys.readouterr().out


# ---- picking ----


def test_picker_lists_runbooks_and_picks_by_number(kestrel, capsys, answers, ran, monkeypatch):
    monkeypatch.setenv("AUTODIAG_VEHICLE", "kestrel")  # not used: a runbook has commands that read a car
    answers("11", "2", "1", "q")  # a bad number, then continue, the car, then quit at the first pause
    code, out = _go(capsys)
    assert code == 0
    picker = re.findall(r"^\s*(\d+)\. ([a-z-]+):", out, re.M)
    assert picker == [
        (str(i), name)
        for i, name in enumerate(
            ["buy", "continue", "friend", "new-car", "light", "after-repair", "compare", "sell", "shop", "drain"],
            start=1,
        )
    ]
    assert "Which car?" in out and "Car: kestrel." in out
    assert _commands(ran) == ["report kestrel"]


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


def test_skip_and_quit(kestrel, capsys, answers, ran, launched):
    answers("s", "q")  # skip the key-on pause, quit at the choice
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0
    assert "scan" in _commands(ran)[1]
    prompt = _prompt_file(kestrel).read_text()
    assert "Key ON, engine off. Do not start the engine. Press Enter when the key is on: skipped" in prompt
    assert "stopped early" in prompt
    assert "Open the agent now?" not in out  # quitting never opens the agent
    assert launched == []


def test_failing_step_retry_then_skip(kestrel, capsys, answers, monkeypatch, launched):
    results = iter([0, 3, 0, 4] + [0] * 20)  # report ok; scan fails, retried ok; fix-check fails, skipped
    calls = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: calls.append(argv) or next(results))
    answers("", "r", "s", "0", "", "n")
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0
    assert _commands(calls)[:4] == ["report kestrel", "scan --vehicle", "scan --vehicle", "fix-check status"]
    assert "That step failed (exit 3)" in out and "That step failed (exit 4)" in out
    prompt = _prompt_file(kestrel).read_text()
    assert "skipped after it failed (exit 4)" in prompt
    assert "The morning-after scan" in prompt and ": ran" in prompt


def test_when_step_runs_only_with_fixes_json(kestrel, capsys, answers, ran, launched):
    answers("", "0", "", "n")
    _go(capsys, "continue", "--vehicle", "kestrel")
    assert any(c[:2] == ["fix-check", "status"] for c in ran)

    ran.clear()
    (kestrel / "fixes.json").unlink()
    shutil.rmtree(kestrel / "runs")
    answers("", "0", "", "n")
    _go(capsys, "continue", "--vehicle", "kestrel")
    assert not any(c[0] == "fix-check" for c in ran)
    assert "not needed: no fixes.json" in _prompt_file(kestrel).read_text()


def test_choose_runs_the_option(kestrel, capsys, answers, ran, launched):
    answers("", "3", "", "n")
    _go(capsys, "continue", "--vehicle", "kestrel")
    assert ["brief", "idle-2500"] in ran
    assert ran[-1] == ["report", "kestrel"]


def test_go_continue_end_to_end_on_the_fake_adapter(kestrel, capsys, answers, monkeypatch, launched):
    """Every step runs the real command (in this process, so the fake adapter answers) and the scan is saved."""
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    codes = []

    def in_process(argv, h):
        monkeypatch.chdir(h)  # the child runs in the data home
        codes.append((argv[0], main(argv)))
        return codes[-1][1]

    monkeypatch.setattr(go, "run_command", in_process)
    scans_before = set((kestrel / "scans").glob("scan_*.json"))
    answers("", "4", "", "y")
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0, out
    assert [c for c in codes if c[1] != 0] == []
    assert [c[0] for c in codes] == ["report", "scan", "fix-check", "trend", "triage", "brief", "report"]
    new_scans = set((kestrel / "scans").glob("scan_*.json")) - scans_before
    assert len(new_scans) == 1
    new_scan = new_scans.pop()
    prompt = _prompt_file(kestrel).read_text()
    assert f"scans/{new_scan.name} (today)" in prompt
    assert "Pick up from here" in prompt and "kestrel" in prompt
    assert "2026-12-01_1" in prompt  # the fix-check verdict from fixes.json
    assert json.loads(new_scan.read_text())["vin_last6"] == VIN[-6:]  # the car gave a VIN this run
    assert VIN not in prompt and VIN[-6:] not in prompt
    assert re.findall(r"[A-HJ-NPR-Z0-9]{17}", prompt.upper()) == []  # no 17-character VIN run anywhere
    assert str(kestrel.parent) not in prompt  # file names relative to the data home, no home folder path
    assert "Runbook continue finished." in out
    assert len(launched) == 1


# ---- the hand-off ----


def test_launcher_gets_plugin_dir_prompt_and_home(kestrel, data_home, capsys, answers, ran, launched):
    answers("", "0", "", "")
    _go(capsys, "continue", "--vehicle", "kestrel")
    (argv, cwd), prompt = launched[0], _prompt_file(kestrel).read_text()
    assert cwd == data_home
    assert argv[1:] == ["--plugin-dir", str(skills_dir().parent), prompt]
    assert argv[0] == "claude"  # the config default


def test_launcher_command_from_config(kestrel, data_home, capsys, answers, ran, launched):
    (data_home / "config.toml").write_text('[agent]\ncommand = "other-agent --flag"\nargs = "--prompt={prompt}"\n')
    answers("", "0", "", "y")
    _go(capsys, "continue", "--vehicle", "kestrel")
    argv, _ = launched[0]
    assert argv == ["other-agent", "--flag", "--prompt=" + _prompt_file(kestrel).read_text()]


def test_agent_not_found_prints_the_fix_and_exits_0(kestrel, capsys, answers, ran, monkeypatch):
    monkeypatch.setattr(go.shutil, "which", lambda name: None)
    launched = []
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: launched.append(argv) or 0)
    answers("", "0", "", "y")
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0 and launched == []
    assert "was not found. It is the default: install it, or set `command` under [agent]" in out
    assert _prompt_file(kestrel).is_file()


def test_no_agent_skips_the_question(kestrel, capsys, answers, ran, launched):
    answers("", "0", "")
    code, out = _go(capsys, "continue", "--vehicle", "kestrel", "--no-agent")
    assert code == 0 and launched == []
    assert "Open the agent now?" not in out
    assert "---- prompt for the agent ----" in out


def test_prompt_never_overwrites(kestrel, capsys, answers, ran, launched):
    for _ in range(2):
        answers("", "0", "", "n")
        _go(capsys, "continue", "--vehicle", "kestrel")
    assert len(list((kestrel / "runs").glob("*-continue-prompt*.md"))) == 2


# ---- QA round 1 ----


def test_plan_validates_the_vehicle(data_home, capsys):
    assert main(["go", "continue", "--plan", "--vehicle", "zzz"]) == ExitCode.DATA
    assert main(["go", "continue", "--plan", "--vehicle", "a b;c"]) == ExitCode.USAGE
    assert "a b;c" not in capsys.readouterr().out


def test_plan_fills_the_car_into_pause_text(kestrel, capsys):
    assert main(["go", "continue", "--plan", "--json", "--vehicle", "kestrel"]) == 0
    text = capsys.readouterr().out
    assert "charging log 300 --vehicle kestrel" in text and "<car>" not in text


def test_charging_pause_names_the_car(kestrel, capsys, answers, ran, launched):
    answers("", "2", "s", "", "", "n")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "`autodiag charging log 300 --vehicle kestrel` in a second terminal" in out


def test_ctrl_c_in_a_step_stops_the_step_and_the_run_goes_on(kestrel, capsys, answers, monkeypatch, launched):
    calls = []

    def fake(argv, h):
        calls.append(argv)
        if argv[0] == "log":
            raise KeyboardInterrupt
        return 0

    monkeypatch.setattr(go, "run_command", fake)
    answers("", "1", "", "", "", "n")  # key on, cold start, ready, Enter after Ctrl-C, odometer, no agent
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0
    assert "Step stopped (Ctrl-C)" in out
    assert [c[0] for c in calls][-3:] == ["log", "cold", "report"]  # cold and the closing report still ran
    prompt = _prompt_file(kestrel).read_text()
    assert "stopped (Ctrl-C)" in prompt and "The run finished" in prompt


def test_ctrl_c_in_a_step_then_quit_saves_the_prompt(kestrel, capsys, answers, monkeypatch, launched):
    calls = []

    def fake(argv, h):
        calls.append(argv[0])
        if argv[0] == "scan":
            raise KeyboardInterrupt
        return 0

    monkeypatch.setattr(go, "run_command", fake)
    answers("", "x", "q")  # key on; at the stop prompt, a wrong answer is asked again, then q
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0 and launched == []
    stop = "Step stopped (Ctrl-C). Files it already wrote are kept.\n"
    again = "Enter to go on with the next step, q to quit: "
    wrong = "'x' isn't an answer here. Press Enter (nothing typed) to go on with the next step, q to quit.\n"
    assert stop + again + wrong + again in out  # asked right after the stop; a wrong answer names the valid ones
    assert calls == ["report", "scan"]  # nothing ran after the quit
    prompt = _prompt_file(kestrel).read_text()
    assert "(`autodiag scan --vehicle kestrel`): stopped (Ctrl-C), then quit" in prompt
    assert "stopped early" in prompt


def test_ctrl_c_at_a_prompt_quits_and_saves_the_prompt(kestrel, capsys, ran, launched, monkeypatch):
    class CtrlC(FakeTerminal):
        def readline(self, *a):
            raise KeyboardInterrupt

    monkeypatch.setattr("sys.stdin", CtrlC(""))
    code, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert code == 0 and launched == []
    assert "stopped early" in _prompt_file(kestrel).read_text()


def test_skipped_triage_shows_a_readable_command(data_home, capsys, answers, ran, launched):
    (data_home / "vehicles" / "bare-car").mkdir()
    answers("", "0", "", "n")
    _go(capsys, "continue", "--vehicle", "bare-car")
    prompt = _prompt_file(data_home / "vehicles" / "bare-car").read_text()
    assert "{newest_scan}" not in prompt
    assert "`autodiag triage <newest scan>`): skipped: no scan saved" in prompt


def test_failed_scan_says_older_scan_is_used(kestrel, capsys, answers, monkeypatch, launched):
    calls = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: calls.append(argv) or (3 if argv[0] == "scan" else 0))
    answers("", "s", "0", "", "n")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    note = "Today's scan did not run (skipped after it failed (exit 3)), so this uses the scan from 2026-12-01 17:14"
    assert out.count(note) == 2  # fix-check and triage
    prompt = _prompt_file(kestrel).read_text()
    assert "so the steps after it used the scan from 2026-12-01 17:14" in prompt


def test_agent_not_found_names_the_env_var(kestrel, capsys, answers, ran, monkeypatch):
    monkeypatch.setenv("AUTODIAG_AGENT", "no-such-agent")
    monkeypatch.setattr(go.shutil, "which", lambda name: None)
    answers("", "0", "", "y")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "It comes from AUTODIAG_AGENT: install it, or change or unset AUTODIAG_AGENT." in out


def test_agent_not_found_names_config_toml(kestrel, data_home, capsys, answers, ran, monkeypatch):
    (data_home / "config.toml").write_text('[agent]\ncommand = "no-such-agent"\n')
    monkeypatch.setattr(go.shutil, "which", lambda name: None)
    answers("", "0", "", "y")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "It comes from `command` under [agent] in" in out


@pytest.mark.parametrize(
    "args, want",
    [
        ("--plugin-dir {plugin_dir} {prompt}", ["P"]),
        ("--keep --x={plugin_dir} {prompt}", ["--keep", "P"]),
    ],
)
def test_missing_skills_drop_only_the_plugin_dir_option(data_home, monkeypatch, args, want):
    monkeypatch.setenv("AUTODIAG_AGENT", "agent")
    monkeypatch.setenv("AUTODIAG_AGENT_ARGS", args)
    monkeypatch.setattr(go, "skills_dir", lambda: None)
    assert go.agent_argv("P", data_home) == ["agent", *want]


def test_run_command_waits_for_the_child_after_ctrl_c(data_home, monkeypatch):
    """The child gets the Ctrl-C too; the runner lets it finish saving before it reports the stop."""

    class Child:
        waits = 0

        def __init__(self, *a, **kw):
            self.cwd = kw["cwd"]

        def wait(self):
            Child.waits += 1
            if Child.waits == 1:
                raise KeyboardInterrupt
            return 130

    monkeypatch.setattr(go.subprocess, "Popen", Child)
    with pytest.raises(KeyboardInterrupt):
        go.run_command(["log", "idle"], data_home)
    assert Child.waits == 2


# ---- ticket 20: the schema (order, car, ask, car step, confirm, when key, task, the split allow-list) ----


@pytest.fixture
def book(monkeypatch):
    """Serve a runbook written in the test as `t` (`autodiag go t`)."""

    def serve(body: str, car: str = "pick", listings: bool = False) -> runbooks.Runbook:
        head = f'name = "t"\ntitle = "T"\nsummary = "S"\norder = 1\ncar = "{car}"\nlistings = {str(listings).lower()}\n'
        text = f'{head}{body}\n[[steps]]\nkind = "agent"\n'
        rb = runbooks.parse(text, "t")
        real = runbooks.load
        monkeypatch.setattr(runbooks, "load", lambda name: rb if name == "t" else real(name))
        return rb

    return serve


def _ask(key: str, check: str = "text", **extra) -> str:
    more = "".join(f"{k} = {json.dumps(v)}\n" for k, v in extra.items())
    return f'[[steps]]\nkind = "ask"\nkey = "{key}"\ntext = "Your {key}?"\ncheck = "{check}"\n{more}'


def _run_step(command: str, **extra) -> str:
    more = "".join(f"{k} = {json.dumps(v)}\n" for k, v in extra.items())
    return f'[[steps]]\nkind = "run"\ntext = "Run it."\ncommand = {json.dumps(command)}\n{more}'


def _t_prompt(folder: Path) -> str:
    files = sorted((folder / "runs").glob("*-t-prompt*.md"))
    assert len(files) == 1, files
    return files[0].read_text()


@pytest.mark.parametrize("cmd, action", sorted(runbooks.DATA_HOME_WRITES))
def test_allow_list_takes_each_data_home_write(cmd, action):
    extra = " --apply --odometer 1" if (cmd, action) == ("fix-check", "status") else ""
    confirm = 'confirm = "Save it?"\n' if extra else ""
    runbooks.parse(
        RUNBOOK.replace("{cmd}", f"{cmd} {action} x{extra}").replace(
            '[[steps]]\nkind = "agent"', confirm + '[[steps]]\nkind = "agent"'
        ),
        "t",
    )


@pytest.mark.parametrize(
    "cmd",
    [
        "nhtsa recalls Example Wagon 2015",
        "nhtsa complaints Example Wagon 2015",
        "clear-check --vehicle x",
        "compare a b --offer a=9000",
        "live 30",
        "probe",
        "ports",
        "evap scan",
        "evap monitor",
        "evap log",
        "maintenance due --odometer 84500",
        "maintenance show",
        "inspection next x",
        "inspection status x",
        "previsit suggest x",
        "scorecard status x",
        "scan --modules --vehicle x",
        "fix-check start P0420 --odometer 1000",
    ],
)
def test_allow_list_takes_new_read_commands(cmd):
    runbooks.parse(RUNBOOK.replace("{cmd}", cmd), "t")


def test_apply_needs_a_confirm():
    with pytest.raises(GuardRefusal) as err:
        runbooks.parse(RUNBOOK.replace("{cmd}", "fix-check status --apply --odometer 1"), "t")
    assert "confirm" in err.value.fix
    with pytest.raises(GuardRefusal):  # a confirm never opens --apply on another command
        runbooks.check_argv(["maintenance", "log", "oil", "--apply"], "t", confirmed=True)


@pytest.mark.parametrize("cmd", ["clear --yes", "raw 0100", "module read", "clear"])
@pytest.mark.parametrize("where", ["top", "when", "choose", "car"])
def test_clear_raw_module_stay_refused_everywhere(cmd, where):
    step = _run_step(cmd)
    if where == "when":
        step = _ask("k") + '[[steps]]\nkind = "when"\nkey = "k"\n' + step.replace("[[steps]]", "[[steps.steps]]")
    elif where == "choose":
        step = '[[steps]]\nkind = "choose"\n[[steps.options]]\nlabel = "x"\n' + step.replace(
            "[[steps]]", "[[steps.options.steps]]"
        )
    elif where == "car":
        step = _ask("n", "name") + step.replace('"run"', '"car"') + 'name_key = "n"\n'
    text = f'name = "t"\ntitle = "T"\nsummary = "S"\n{step}\n[[steps]]\nkind = "agent"\n'
    with pytest.raises(GuardRefusal) as err:
        runbooks.parse(text, "t")
    assert err.value.exit_code == ExitCode.GUARD


@pytest.mark.parametrize(
    "body, why",
    [
        (_run_step("report {who}"), "used before any `ask`"),
        (_ask("n", "name") + '[[steps]]\nkind = "car"\ncommand = "car new {n}"\nname_key = "m"\n', "name_key"),
        (_ask("n") + '[[steps]]\nkind = "car"\ncommand = "car new {n}"\nname_key = "n"\n', "must be `name`"),
        (_ask("k") + _ask("k"), "asked twice"),
        (_ask("k", "nope"), "not one of"),
        (_ask("k", "int", default="many"), "doesn't pass"),
        (
            '[[steps]]\nkind = "when"\nkey = "k"\n' + _run_step("report x").replace("[[steps]]", "[[steps.steps]]"),
            "no `ask`",
        ),
    ],
)
def test_bad_schema_names_the_problem(body, why):
    text = f'name = "t"\ntitle = "T"\nsummary = "S"\n{body}\n[[steps]]\nkind = "agent"\n'
    with pytest.raises(runbooks.DataError) as err:
        runbooks.parse(text, "t")
    assert why in err.value.cause


def test_new_car_runbook_needs_a_car_step():
    with pytest.raises(runbooks.DataError):
        runbooks.parse('name = "t"\ntitle = "T"\nsummary = "S"\ncar = "new"\n[[steps]]\nkind = "agent"\n', "t")


def test_packaged_runbooks_have_distinct_orders_and_continue_is_second():
    books = runbooks.all_runbooks()
    orders = [rb.order for rb in books]
    assert len(set(orders)) == len(orders) and all(o > 0 for o in orders)
    assert runbooks.load("continue").order == 2


@pytest.mark.parametrize(
    "check, good, want, bad",
    [
        ("int", "84,500", "84500", "84.5k"),
        ("money", "$12,500", "12500", "twelve"),
        ("vin-ending", "a1b2c3", "A1B2C3", "A1B2CO"),
        ("name", "2015-demo-wagon", "2015-demo-wagon", "Demo Wagon"),
        ("code", "p0455", "P0455", "P04555"),
        ("codes", "P0455, p0442", ["P0455", "P0442"], "P0455 nope"),
        ("url", "https://example.com/car/1", "https://example.com/car/1", "example.com"),
        ("year", "2015", "2015", "15"),
        ("text", "blue", "blue", "--out=x"),
    ],
)
def test_each_check(check, good, want, bad):
    assert runbooks.validate(check, good) == want
    assert runbooks.validate(check, bad) is None
    assert runbooks.validate(check, "-x") is None  # never an option
    assert runbooks.validate(check, VIN) is None  # never a full VIN


def test_url_may_hold_a_vin_but_it_is_never_kept_or_shown(kestrel, capsys, answers, ran, launched, book):
    book(_ask("url", "url") + _run_step("report {vehicle}"))
    answers("https://example.com/" + VIN, "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    prompt = _t_prompt(kestrel)
    assert VIN not in prompt and "VIN ending " + VIN[-6:] in prompt
    assert not (kestrel / "runs" / "answers.toml").exists()


def test_ask_fills_one_argument_and_a_wrong_answer_names_the_valid_ones(kestrel, capsys, answers, ran, launched, book):
    book(_ask("note") + _ask("year", "year") + _run_step("scorecard set {vehicle} c --value {note} --detail {year}"))
    answers("two words", "nineteen", "2015", "n")
    code, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert code == 0
    assert "'nineteen' isn't an answer here. Type a 4-digit model year, like 2015; q to quit." in out
    assert ran == [["scorecard", "set", "kestrel", "c", "--value", "two words", "--detail", "2015"]]


def test_codes_answer_is_one_argument_per_code(kestrel, capsys, answers, ran, launched, book):
    book(_ask("codes", "codes") + _ask("odometer", "int") + _run_step("fix-check start {codes} --odometer {odometer}"))
    answers("p0455 P0442", "84500", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    assert ran == [["fix-check", "start", "P0455", "P0442", "--odometer", "84500"]]


def test_full_vin_answer_is_refused_with_the_fix(kestrel, capsys, answers, ran, launched, book):
    book(_ask("vin_ending", "vin-ending") + _run_step("report {vehicle}"))
    answers(VIN, VIN[-6:], "n")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert "That looks like a full VIN, which autodiag never keeps. Type only the last 6 characters." in out
    saved = (kestrel / "runs" / "answers.toml").read_text()
    assert VIN not in saved and f'vin_ending = "{VIN[-6:]}"' in saved
    assert VIN not in _t_prompt(kestrel)


def test_optional_left_unknown_skips_the_steps_that_need_it(kestrel, capsys, answers, ran, launched, book):
    when = '[[steps]]\nkind = "when"\nkey = "code"\ntext = "Got a code."\n' + _run_step(
        "fix-check recipe {code}"
    ).replace("[[steps]]", "[[steps.steps]]")
    book(
        _ask("code", "code", optional=True)
        + _run_step("fix-check recipe {code}")
        + when
        + _run_step("report {vehicle}")
    )
    answers("", "n")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert ran == [["report", "kestrel"]]
    assert "Skipped: code was left unknown." in out
    prompt = _t_prompt(kestrel)
    assert "(`autodiag fix-check recipe <code>`): skipped: code was left unknown" in prompt
    assert "not needed: code was not answered" in prompt
    assert "- code: unknown (left blank)" in prompt
    assert "none" not in prompt.split("## Answers")[1].split("##")[0]


def test_two_placeholders_in_one_token_skip_when_either_is_unknown(kestrel, capsys, answers, ran, launched, book):
    book(
        _ask("car", "name")
        + _ask("offer", "money", optional=True)
        + _run_step("compare kestrel {car} --offer {car}={offer}")
    )
    answers("other-car", "", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    assert ran == []
    assert "skipped: offer was left unknown" in _t_prompt(kestrel)


def test_answers_are_remembered_per_car_except_odometer_and_price(kestrel, capsys, answers, ran, launched, book):
    body = _ask("make") + _ask("odometer", "int") + _ask("price", "money") + _ask("cost", "money")
    body += _ask("trim", remember=False) + _run_step("report {vehicle}")
    book(body)
    answers("Example", "84500", "9000", "100", "Base", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    saved = (kestrel / "runs" / "answers.toml").read_text()
    assert 'make = "Example"' in saved
    for gone in ("odometer", "price", "cost", "trim", "84500", "9000"):
        assert gone not in saved.split("[answers]")[1]
    # next run: Enter takes the remembered make; the odometer has no default
    ran.clear()
    answers("", "", "84600", "9000", "100", "Base", "n")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert "Answer (Enter for Example, q to quit): " in out
    assert "This one needs an answer. Type a whole number, like 84500; q to quit." in out


def test_car_step_makes_the_car_and_the_rest_of_the_run_uses_it(
    data_home, capsys, answers, monkeypatch, launched, book
):
    car = '[[steps]]\nkind = "car"\ntext = "Make it."\nname_key = "name"\n'
    car += 'command = "car new {name} --year {year} --make Example --model Wagon"\n'
    book(_ask("name", "name") + _ask("year", "year") + car + _run_step("report {vehicle}"), car="new")
    calls = []

    def in_process(argv, h):
        monkeypatch.chdir(h)
        calls.append(argv)
        return main(argv) if argv[0] == "car" else 0

    monkeypatch.setattr(go, "run_command", in_process)
    answers("demo-wagon", "2015", "n")
    code, out = _go(capsys, "t")
    assert code == 0, out
    assert calls[-1] == ["report", "demo-wagon"]
    vdir = data_home / "vehicles" / "demo-wagon"
    assert "Car for the rest of this run: demo-wagon." in out
    assert _t_prompt(vdir).count("demo-wagon") >= 1
    assert 'year = "2015"' in (vdir / "runs" / "answers.toml").read_text()


def test_car_step_adopts_an_existing_listing(data_home, capsys, answers, ran, launched, book):
    (data_home / "listings" / "lot-car").mkdir(parents=True)
    car = '[[steps]]\nkind = "car"\ncommand = "scorecard status {listing}"\nname_key = "listing"\n'
    book(_ask("listing", "name") + car + _run_step("inspection plan {vehicle}"), car="none")
    answers("lot-car", "n")
    code, out = _go(capsys, "t")
    assert code == 0
    assert ran[-1] == ["inspection", "plan", "lot-car"]
    assert (data_home / "listings" / "lot-car" / "runs").is_dir()


def test_new_car_runbook_refuses_vehicle(kestrel, capsys, book):
    book(_ask("name", "name") + '[[steps]]\nkind = "car"\ncommand = "car new {name}"\nname_key = "name"\n', car="new")
    assert main(["go", "t", "--vehicle", "kestrel", "--plan"]) == ExitCode.USAGE


def test_no_car_runbook_saves_the_prompt_in_the_data_home(data_home, capsys, answers, ran, launched, book):
    book(_ask("a", "name") + _ask("b", "name") + _run_step("compare {a} {b}"), car="none")
    answers("car-one", "car-two", "n")
    code, _ = _go(capsys, "t")
    assert code == 0 and ran == [["compare", "car-one", "car-two"]]
    assert "Car: none chosen" in _t_prompt(data_home)
    assert 'a = "car-one"' in (data_home / "runs" / "answers.toml").read_text()


@pytest.mark.parametrize("reply, runs", [("y", True), ("", False), ("n", False)])
def test_confirm_asks_first(kestrel, capsys, answers, ran, launched, book, reply, runs):
    book(
        _ask("odometer", "int")
        + _run_step("fix-check status --vehicle {vehicle} --apply --odometer {odometer}", confirm="Save this verdict?")
    )
    answers("84500", "maybe", reply, "n")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert "Save this verdict? [y/N] " in out
    assert "'maybe' isn't an answer here. Type y to go ahead; n or Enter to skip; q to quit." in out
    assert (ran == [["fix-check", "status", "--vehicle", "kestrel", "--apply", "--odometer", "84500"]]) == runs
    if not runs:
        assert "skipped: not confirmed" in _t_prompt(kestrel)


def test_choose_option_may_hold_asks_and_when_key(kestrel, capsys, answers, ran, launched, book):
    when_run = _run_step("fix-check recipe {code}").replace("[[steps]]", "[[steps.options.steps.steps]]")
    inner = (_ask("code", "code") + '[[steps]]\nkind = "when"\nkey = "code"\n').replace(
        "[[steps]]", "[[steps.options.steps]]"
    )
    inner += when_run
    book('[[steps]]\nkind = "choose"\n[[steps.options]]\nlabel = "A code"\n' + inner)
    answers("1", "P0455", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    assert ran == [["fix-check", "recipe", "P0455"]]


def test_agent_task_and_answers_go_in_the_prompt(kestrel, capsys, answers, ran, launched, monkeypatch):
    text = 'name = "t"\ntitle = "T"\nsummary = "S"\n' + _ask("url", "url")
    text += '[[steps]]\nkind = "agent"\ntask = "Draft the seller message for {url}."\n'
    rb = runbooks.parse(text, "t")
    monkeypatch.setattr(runbooks, "load", lambda name: rb)
    answers("https://example.com/a", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    prompt = _t_prompt(kestrel)
    assert "Start with this: Draft the seller message for https://example.com/a." in prompt
    assert "- url: https://example.com/a" in prompt


def test_plan_shows_asks_and_runs_nothing(kestrel, capsys, ran, book):
    book(_ask("odometer", "int", optional=True) + _run_step("fix-check start --odometer {odometer}"))
    assert main(["go", "t", "--plan", "--json", "--vehicle", "kestrel"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert ran == [] and not (kestrel / "runs").exists()
    ask_item = out["steps"][0]
    assert ask_item["kind"] == "ask" and ask_item["key"] == "odometer" and ask_item["check"] == "int"
    assert ask_item["optional"] is True and ask_item["remember"] is False
    assert out["steps"][1]["command"] == "autodiag fix-check start --odometer <odometer>"
    assert main(["go", "t", "--plan", "--vehicle", "kestrel"]) == 0
    assert "[ask] {odometer}: Your odometer? (int, optional)" in capsys.readouterr().out


# ---- ticket 20: fixes from the first real run ----


def test_pause_says_do_this_and_a_wrong_answer_names_the_valid_ones(kestrel, capsys, answers, ran, launched):
    answers("3", "q")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "---- Step 4: DO THIS ----\nKey ON, engine off." in out
    assert "'3' isn't an answer here. Press Enter (nothing typed) when done, s to skip, q to quit." in out
    assert "[4]" not in out


def test_choose_wrong_answer_names_the_numbers(kestrel, capsys, answers, ran, launched):
    answers("", "9", "0", "", "n")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "'9' isn't an answer here. Type a number from 0 to 4, or q to quit." in out


def test_file_name_times_beat_file_times(tmp_path):
    import os as _os

    logs = tmp_path / "logs"
    logs.mkdir()
    old = logs / "2026-12-05_1430_idle.csv"
    trailing = logs / "2026-12-04_cruise_0915.csv"
    nameless = logs / "notes.txt"
    for p in (old, trailing, nameless):
        p.write_text("x")
    _os.utime(nameless, (1_700_000_000, 1_700_000_000))  # 2023: older than the named files
    _os.utime(trailing, (2_000_000_000, 2_000_000_000))  # copied later: the file time is newest
    assert go._file_time(old)[1] == "2026-12-05 14:30"
    assert go._file_time(trailing)[1] == "2026-12-04 09:15"
    when = go._file_time(logs / "notes.txt")[1]
    assert when.endswith(", file time") and "(" not in when
    assert go._newest(logs) == old  # by the name's time, not the copy's file time


@pytest.mark.parametrize(
    "name, shown",
    [
        # what autodiag writes today (log, charging log, leak hunt, scan, module report)
        ("2026-01-02_cold_start.csv", "2026-01-02"),
        ("2026-01-02_0705_cold_start.csv", "2026-01-02 07:05"),
        ("2026-01-02_charging.csv", "2026-01-02"),
        ("2026-01-02_0705_charging.csv", "2026-01-02 07:05"),
        ("2026-01-02_0705_leak_hunt.csv", "2026-01-02 07:05"),
        ("scan_2026-01-02_0705.json", "2026-01-02 07:05"),
        ("enhanced_2026-01-02_0705.md", "2026-01-02 07:05"),
        # the old tool's names, kept by migrate
        ("2026-01-02_test_drive_1344.csv", "2026-01-02 13:44"),
        ("2026-01-02_test_drive_1344_obd.out", "2026-01-02 13:44"),
        ("2026-01-02_test_drive_1344_watch.txt", "2026-01-02 13:44"),
        ("2026-01-02_test_drive_1344_start.json", "2026-01-02 13:44"),
        ("2026-01-02_warm_idle_0915.csv", "2026-01-02 09:15"),
        ("2026-01-02_warm_idle_82on.csv", "2026-01-02"),  # letters in the token: not a time
        ("2026-01-02_slow_drive_capture_111833_new_engine_code.json", "2026-01-02"),  # 6 digits: not a time
        ("2026-01-02_test_drive_2460.csv", "2026-01-02"),  # not a valid time
        ("2026-01-02_test_drive_1344_2.csv", "2026-01-02"),  # a digit after it: not the rule's place
    ],
)
def test_time_from_the_name_by_position(tmp_path, name, shown):
    p = tmp_path / name
    p.write_text("x")
    assert go._file_time(p)[1] == shown


def test_date_only_names_sort_by_file_time_and_lose_to_a_time_that_day(tmp_path):
    import os as _os

    logs = tmp_path / "logs"
    logs.mkdir()
    warm = logs / "2026-12-05_warm_idle_82on.csv"
    cruise = logs / "2026-12-05_cruise.csv"
    for p in (warm, cruise):
        p.write_text("x")
    _os.utime(warm, (1_700_000_000, 1_700_000_000))
    _os.utime(cruise, (1_700_000_100, 1_700_000_100))
    assert go._newest(logs) == cruise  # same date, no time in either name: the file time decides
    _os.utime(warm, (1_700_000_200, 1_700_000_200))
    assert go._newest(logs) == warm
    timed = logs / "2026-12-05_test_drive_0700_obd.out"
    timed.write_text("x")
    _os.utime(timed, (1_600_000_000, 1_600_000_000))
    assert go._newest(logs) == timed  # a time in the name beats a date alone on the same day


def test_newest_scan_by_name_and_enhanced_listed_separately(kestrel, capsys, answers, ran, launched):
    import os as _os

    scans = kestrel / "scans"
    newer = scans / "enhanced_2026-12-05_0800.md"
    newer.write_text("x")
    for p in scans.iterdir():  # a copy: every file time is the same moment
        _os.utime(p, (2_000_000_000, 2_000_000_000))
    _os.utime(scans / "scan_2026-11-28_1127.json", (2_000_000_100, 2_000_000_100))
    assert go._newest_scan(kestrel).name == "scan_2026-12-01_1714.json"
    answers("q")
    _, out = _go(capsys, "continue", "--vehicle", "kestrel")
    assert "Newest scan in scans/: scan_2026-12-01_1714.json (2026-12-01 17:14)" in out
    assert "Newer module report in scans/: enhanced_2026-12-05_0800.md (2026-12-05 08:00)" in out
    assert "Newest in logs/: 2026-12-01_test_drive.csv (2026-12-01)" in out


# ---- QA round on slice-20 ----


@pytest.mark.parametrize(
    "key, check, kept",
    [
        ("odometer_now", "int", False),
        ("mileage_at_sale", "int", False),
        ("price_offer", "text", False),
        ("parts", "money", False),
        ("odometers", "int", False),  # starts with odometer
        ("trim", "text", True),
        ("last_odometer", "int", True),  # only a key that starts with one of them
    ],
)
def test_never_remember_keys_by_prefix_and_money(key, check, kept):
    step = runbooks._ask({"key": key, "check": check}, "t", "Q?")
    assert step.remember is kept
    assert runbooks._ask({"key": key, "check": check, "remember": False}, "t", "Q?").remember is False


def test_odometer_now_is_not_remembered(kestrel, capsys, answers, ran, launched, book):
    book(_ask("odometer_now", "int") + _ask("trim") + _run_step("report {vehicle}"))
    answers("84500", "Base", "n")
    _go(capsys, "t", "--vehicle", "kestrel")
    saved = (kestrel / "runs" / "answers.toml").read_text().split("[answers]")[1]
    assert "odometer_now" not in saved and "84500" not in saved
    assert 'trim = "Base"' in saved


@pytest.mark.parametrize(
    "text",
    [
        "https://example.test/car?vin=x" + VIN,
        "seen at lot " + VIN + "z",
        "a" + VIN,
        VIN.lower(),
    ],
)
def test_a_vin_inside_a_longer_run_is_found_and_masked(text):
    assert runbooks.has_full_vin(text)
    masked = runbooks.mask_vins(text)
    assert VIN not in masked.upper()


def test_a_url_with_a_vin_is_masked_in_the_prompt_and_never_remembered(data_home, capsys, answers, ran, launched, book):
    book(_ask("url", "url") + _run_step("brief list"), car="none")
    url = "https://example.test/listing?vin=x" + VIN
    answers(url, "n")
    code, _ = _go(capsys, "t")
    assert code == 0
    prompt = _t_prompt(data_home)
    assert VIN not in prompt and "VIN ending" in prompt
    saved = data_home / "runs" / "answers.toml"
    assert not saved.exists() or VIN not in saved.read_text()


def test_agent_offer_wrong_answer_names_y_n_and_enter(kestrel, capsys, answers, ran, launched, book):
    book(_run_step("report {vehicle}"))
    answers("x", "n")
    code, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert code == 0 and launched == []
    assert "'x' isn't an answer here. Press Enter or type y to open it, n not to." in out


@pytest.mark.parametrize(
    "check, fix",
    [("text", "Leave the VIN out."), ("vin-ending", "Type only the last 6 characters.")],
)
def test_full_vin_refusal_says_what_to_do_for_the_check(kestrel, capsys, answers, ran, launched, book, check, fix):
    book(_ask("thing", check) + _run_step("report {vehicle}"))
    answers(VIN, "q")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert f"That looks like a full VIN, which autodiag never keeps. {fix}" in out


def test_ask_example_replaces_the_checks_own(kestrel, capsys, answers, ran, launched, book):
    book(_ask("draw_ma", "int", example="35") + _run_step("report {vehicle}"))
    answers("lots", "q")
    _, out = _go(capsys, "t", "--vehicle", "kestrel")
    assert "Type a whole number, like 35;" in out and "84500" not in out


def test_ask_example_must_pass_its_check():
    with pytest.raises(DataError):
        runbooks._ask({"key": "n", "check": "int", "example": "abc"}, "t", "Q?")


@pytest.fixture
def lot_car(data_home) -> Path:
    d = data_home / "listings" / "lot-car"
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", d)
    return d


def test_owned_car_runbooks_never_list_or_take_a_listing(kestrel, lot_car, capsys, answers, ran, launched, book):
    book(_run_step("report {vehicle}"))
    answers("q")
    _, out = _go(capsys, "t")
    assert "1. kestrel" in out and "lot-car" not in out
    assert main(["go", "t", "--vehicle", "lot-car"]) == ExitCode.DATA
    err = capsys.readouterr().err
    assert "is a listing" in err and "autodiag go buy" in err
    assert main(["go", "t", "--vehicle", "lot-car", "--plan"]) == ExitCode.DATA


def test_listings_runbook_lists_and_takes_a_listing(kestrel, lot_car, capsys, answers, ran, launched, book):
    book(_run_step("scorecard status {vehicle}"), listings=True)
    answers("2", "n")
    code, out = _go(capsys, "t")
    assert code == 0
    assert "2. lot-car (listing)" in out
    assert ran == [["scorecard", "status", "lot-car"]]


def test_packaged_runbooks_take_owned_cars_only():
    assert [rb.name for rb in runbooks.all_runbooks() if rb.listings] == []


def test_car_step_refuses_a_listing_named_like_an_owned_car(kestrel, data_home, capsys, answers, ran, launched, book):
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "kestrel")
    car = '[[steps]]\nkind = "car"\ncommand = "scorecard status {listing}"\nname_key = "listing"\n'
    book(_ask("listing", "name") + car + _run_step("scan --vehicle {vehicle}"), car="none")
    answers("kestrel", "n")
    code, out = _go(capsys, "t")
    assert code == 0
    assert "is both a car you own" in out and "kestrel-listing" in out
    assert ran == [["scorecard", "status", "kestrel"]]  # nothing after: the scan would land in the owned car's folder
    assert "stopped early" in _t_prompt(data_home)


def test_scorecard_init_refuses_an_owned_cars_name(kestrel, capsys):
    code = main(["scorecard", "init", "kestrel", "--year", "2015", "--make", "Ford", "--model", "Kestrel", "--json"])
    assert code == ExitCode.USAGE
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "name_taken" and "kestrel-listing" in out["fix"]
    assert not (kestrel.parent.parent / "listings" / "kestrel").exists()


def test_prompt_points_at_the_scorecard_when_there_is_no_car_file(lot_car, data_home):
    run = go._Run(runbooks.load("buy"), data_home, None)
    run.vehicle, run.vdir = "lot-car", lot_car
    prompt = go.build_prompt(run, "finished")
    assert "Read listings/lot-car/scorecard.json first." in prompt
    assert "car-file.md" not in prompt


def test_prompt_points_at_the_car_file_when_there_is_one(kestrel, data_home, capsys):
    assert main(["report", "kestrel"]) == 0
    run = go._Run(runbooks.load("continue"), data_home, "kestrel")
    assert "Read vehicles/kestrel/reports/car-file.md first." in go.build_prompt(run, "finished")


def _car_new_step() -> str:
    car = '[[steps]]\nkind = "car"\ntext = "Make it."\nname_key = "name"\n'
    return car + 'command = "car new {name} --year 2015 --make Example --model Wagon"\n'


@pytest.fixture
def car_in_process(monkeypatch) -> list[list[str]]:
    """`car` commands really run (in this process); every other step is recorded and passes."""
    calls: list[list[str]] = []

    def run(argv, h):
        monkeypatch.chdir(h)
        calls.append(argv)
        return main(argv) if argv[0] in ("car", "scorecard") else 0

    monkeypatch.setattr(go, "run_command", run)
    return calls


def test_failed_car_new_adopts_an_existing_owned_car(kestrel, capsys, answers, car_in_process, launched, book):
    book(_ask("name", "name") + _car_new_step() + _run_step("report {vehicle}"), car="new")
    answers("kestrel", "s", "n")  # car new refuses (it exists); skip it
    code, out = _go(capsys, "t")
    assert code == 0
    assert "Car for the rest of this run: kestrel (its folder already exists)." in out
    assert car_in_process[-1] == ["report", "kestrel"]


def test_failed_car_new_never_adopts_a_listing(data_home, capsys, answers, car_in_process, launched, book):
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "lot-car")
    book(_ask("name", "name") + _car_new_step() + _run_step("report {vehicle}"), car="new")
    answers("lot-car", "s")  # car new refuses a listing's name; skip it
    code, out = _go(capsys, "t")
    assert code == 0
    assert "'lot-car' is a listing, and this step needs a car you own." in out
    assert "The run stops here. Run it again and pick another name, like lot-car-car." in out
    assert [c[0] for c in car_in_process] == ["car"]  # nothing after the car step
    assert "stopped early" in _t_prompt(data_home)
    assert not (data_home / "listings" / "lot-car" / "runs").exists()


def test_car_step_with_no_folder_stops_the_run(data_home, capsys, answers, ran, launched, monkeypatch, book):
    monkeypatch.setattr(go, "run_command", lambda argv, h: ran.append(argv) or 3)
    book(_ask("name", "name") + _car_new_step() + _run_step("report {vehicle}"), car="new")
    answers("demo-wagon", "s")
    code, out = _go(capsys, "t")
    assert code == 0
    assert "There is no folder for 'demo-wagon', so the steps after this would have no car." in out
    assert [c[0] for c in ran] == ["car"]


def test_car_step_naming_an_owned_car_where_a_listing_is_needed_stops(
    kestrel, data_home, capsys, answers, ran, launched, book
):
    car = '[[steps]]\nkind = "car"\ncommand = "scorecard status {listing}"\nname_key = "listing"\n'
    book(_ask("listing", "name") + car + _run_step("scan --vehicle {vehicle}"), car="none")
    answers("kestrel")
    code, out = _go(capsys, "t")
    assert code == 0
    assert "'kestrel' is a car you own, and this step needs a listing." in out and "kestrel-listing" in out
    assert ran == [["scorecard", "status", "kestrel"]]


def test_car_new_refuses_a_listings_name(data_home, capsys):
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "lot-car")
    code = main(["car", "new", "lot-car", "--year", "2015", "--make", "Ford", "--model", "Kestrel", "--json"])
    assert code == ExitCode.USAGE
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "name_taken" and "lot-car-car" in out["fix"]
    assert not (data_home / "vehicles" / "lot-car").exists()


def test_scorecard_init_by_path_checks_the_folder_name(kestrel, tmp_path, capsys):
    target = tmp_path / "elsewhere" / "kestrel"
    argv = ["scorecard", "init", str(target), "--year", "2015", "--make", "Ford", "--model", "Kestrel", "--json"]
    assert main(argv) == ExitCode.USAGE
    assert json.loads(capsys.readouterr().out)["error"] == "name_taken"
    assert not target.exists()


@pytest.mark.parametrize("where", ["unfiled", "vehicles/other-car"])
def test_a_result_that_is_not_under_this_car_is_said_before_the_next_step(
    where, kestrel, data_home, capsys, answers, launched, monkeypatch
):
    """The scan was of another car, or its car isn't settled: the steps after it would quietly use an older scan."""

    def fake(argv, home):
        if argv[0] == "scan":
            name = "2099-01-02_0730_scan"
            logs = data_home / where / (name if where == "unfiled" else "") / "logs"
            logs.mkdir(parents=True)
            (logs / f"{name}_car.json").write_text("{}", encoding="utf-8")
        return 0

    monkeypatch.setattr(go, "run_command", fake)
    answers("0", *[""] * 30)
    _, out = _go(capsys, "after-repair", "--vehicle", "kestrel")
    assert "What that step saved is not under kestrel" in out and "scan is not under kestrel, so this uses" in out
