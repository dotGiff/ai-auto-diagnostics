"""`autodiag go` runbooks set 2: after-repair, compare, shop, drain. Each loads and passes the allow-list, plans
with `--plan --json`, and runs end to end on the fake adapter with scripted answers on a fake terminal. Made-up cars
only: the VIN is synthetic, the cars are test fixtures."""

import io
import json
import re
import shutil
from pathlib import Path

import pytest

from autodiag import runbooks
from autodiag.cli import main
from autodiag.commands import go
from fake_adapter import REPLIES as FAKE_REPLIES
from fake_adapter import install as install_fake_adapter

FIXTURES = Path(__file__).resolve().parent / "fixtures"
# A made-up VIN, split so the personal-data check doesn't read it as one.
VIN = "1ZZZZ" + "ZZZZ0" + "0054321"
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
SET2 = ("after-repair", "compare", "shop", "drain")
ORDER = {"after-repair": 6, "compare": 7, "shop": 9, "drain": 10}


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
def launched(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(go, "launch_agent", lambda argv, cwd: calls.append((argv, cwd)) or 0)
    monkeypatch.setattr(go.shutil, "which", lambda name: f"/usr/bin/{name}")
    return calls


@pytest.fixture
def in_process(monkeypatch) -> list[tuple[list[str], int]]:
    """Run each step's real command in this process (so the fake adapter answers) and record (argv, exit code).
    `charging guide` follows a live log and speaks; it is recorded and passes without running."""
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    calls: list[tuple[list[str], int]] = []

    def run(argv, home):
        monkeypatch.chdir(home)  # the child runs in the data home
        code = 0 if argv[:2] == ["charging", "guide"] else main(argv)
        calls.append((argv, code))
        return code

    monkeypatch.setattr(go, "run_command", run)
    return calls


def _prompt(folder: Path, name: str) -> str:
    files = sorted((folder / "runs").glob(f"*-{name}-prompt*.md"))
    assert len(files) == 1, files
    return files[0].read_text()


def _no_vin(text: str) -> None:
    assert VIN not in text
    assert re.findall(r"[A-HJ-NPR-Z0-9]{17}", text.upper()) == []


def _flat(steps: list[dict]) -> list[dict]:
    """Every step in a plan, nested ones included, in order."""
    out = []
    for s in steps:
        out.append(s)
        out += _flat(s.get("steps") or [])
        for opt in s.get("options") or []:
            out += _flat(opt.get("steps") or [])
    return out


def _all_steps(steps) -> list:
    out = []
    for s in steps:
        out.append(s)
        out += _all_steps(s.steps)
        for _, inner in s.options:
            out += _all_steps(inner)
    return out


# ---- load, allow-list, plan ----


@pytest.mark.parametrize("name", SET2)
def test_runbook_loads_passes_the_allow_list_and_ends_with_an_agent(name):
    rb = runbooks.load(name)  # load runs the allow-list on every command
    assert rb.steps[-1].kind == "agent"
    assert rb.order == ORDER[name]
    commands = [s.command for s in _all_steps(rb.steps) if s.command]
    assert commands
    assert not any(c.split()[0] in ("clear", "raw", "module") for c in commands)
    assert not any("--out" in c.split() for c in commands)


@pytest.mark.parametrize("name", SET2)
def test_plan_json_runs_nothing(name, kestrel, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(go, "run_command", lambda argv, h: calls.append(argv) or 0)
    argv = ["go", name, "--plan", "--json"] + ([] if name == "compare" else ["--vehicle", "kestrel"])
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert calls == []
    assert out["mode"] == "plan"
    steps = _flat(out["steps"])
    assert out["steps"][-1]["kind"] == "agent"
    assert "ask" in {s["kind"] for s in steps}
    for s in steps:
        if s.get("command"):
            assert s["command"].startswith("autodiag ")
    assert not (kestrel / "runs").exists()


def test_after_repair_never_clears_and_saves_only_after_a_yes():
    steps = _all_steps(runbooks.load("after-repair").steps)
    assert not any(s.command and s.command.split()[0] == "clear" for s in steps)
    apply = [s for s in steps if s.command and "--apply" in s.command]
    assert len(apply) == 1 and apply[0].confirm
    assert any("owner" in s.text.lower() or "your call" in s.text.lower() for s in steps if s.kind == "pause")


def test_compare_needs_no_car():
    assert runbooks.load("compare").car == "none"


def test_shop_reminds_before_showing_the_car_file():
    steps = list(runbooks.load("shop").steps)
    show = next(i for i, s in enumerate(steps) if s.kind == "show" and s.show == "car-file")
    assert any("remove" in s.text for s in steps[:show] if s.kind == "pause")


def test_drain_shows_the_brief_first_and_runs_nothing_while_the_meter_is_in_series():
    steps = list(runbooks.load("drain").steps)
    assert steps[0].kind == "run" and steps[0].command == "brief charging-drain"
    safety = next(i for i, s in enumerate(steps) if s.kind == "pause" and "10 A" in s.text and "never" in s.text)
    assert "never open a door, turn the key or crank while the meter is on 10 A" in steps[safety].text
    charging = [i for i, s in enumerate(steps) if s.command and s.command.startswith("charging ")]
    assert charging and max(charging) < safety
    meter_off = next(i for i, s in enumerate(steps) if s.kind == "pause" and s.text.startswith("Meter off"))
    assert all(s.kind in ("pause", "ask") for s in steps[safety : meter_off + 1])
    verdict = " ".join(s.text for s in steps if s.kind == "pause")
    assert "Under 50 mA is normal" in verdict and "Over 100 mA is a drain" in verdict


# ---- end to end on the fake adapter ----


def test_after_repair_end_to_end(kestrel, capsys, answers, in_process, launched):
    answers(
        "1",  # record the repair
        "P0455 P0442",  # codes: two, one argument each
        "123456",  # odometer
        "replaced the gas cap",  # what was done
        "25",  # parts cost
        "",  # clearing is the owner's call
        "",  # driven
        "",  # key on
        "123500",  # odometer now
        "y",  # save the verdict
        "",  # permanent codes
        "n",  # no agent
    )
    assert main(["go", "after-repair", "--vehicle", "kestrel"]) == 0, capsys.readouterr().out
    ran = [(a[:2], c) for a, c in in_process]
    assert [c for _, c in ran if c != 0] == []
    assert [a for a, _ in ran] == [
        ["fix-check", "start"],
        ["fix-check", "recipe"],
        ["scan", "--vehicle"],
        ["fix-check", "status"],
        ["fix-check", "status"],
        ["report", "kestrel"],
    ]
    start = in_process[0][0]
    assert start[start.index("--work") + 1] == "replaced the gas cap"  # one answer stays one argument
    assert start[2:4] == ["P0455", "P0442"]  # a {codes} answer is one argument per code
    assert in_process[1][0] == ["fix-check", "recipe", "P0455", "P0442"]
    assert "--apply" in in_process[4][0]
    prompt = _prompt(kestrel, "after-repair")
    _no_vin(prompt)
    assert "Explain the fix-check verdict" in prompt
    # every ask here is fresh each run (codes, work), an odometer or money: nothing is remembered
    assert not (kestrel / "runs" / "answers.toml").exists()


def test_after_repair_no_to_saving_skips_the_apply(kestrel, capsys, answers, in_process, launched):
    answers("0", "", "", "123500", "n", "", "n")  # none, driven, key on, odometer, don't save, permanent, no agent
    assert main(["go", "after-repair", "--vehicle", "kestrel"]) == 0
    assert not any("--apply" in a for a, _ in in_process)


def test_compare_end_to_end(data_home, capsys, answers, in_process, launched):
    listings = data_home / "listings"
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", listings / "corolla-a")
    shutil.copytree(FIXTURES / "kestrel", listings / "kestrel-b")
    answers(
        "",  # each car has a scorecard
        "1",  # two cars
        "corolla-a",
        "kestrel-b",
        "kestrel-b",  # offer on
        "2500",  # offer
        "",  # drive the best one or two
        "n",  # no agent
    )
    code = main(["go", "compare"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert [c for _, c in in_process if c != 0] == []
    assert [a for a, _ in in_process] == [
        ["scorecard", "grade", "corolla-a"],
        ["scorecard", "grade", "kestrel-b"],
        ["compare", "corolla-a", "kestrel-b"],
        ["compare", "corolla-a", "kestrel-b", "--offer", "kestrel-b=2500"],
    ]
    assert "True cost" in out
    prompt = _prompt(data_home, "compare")  # no car: the prompt goes to the data home's runs/
    assert "- offer_price: 2500" in prompt
    assert "Start with this: Read the ranking" in prompt


def test_compare_offer_skipped_when_left_blank(data_home, capsys, answers, in_process, launched):
    listings = data_home / "listings"
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", listings / "corolla-a")
    shutil.copytree(FIXTURES / "kestrel", listings / "kestrel-b")
    answers("", "1", "corolla-a", "kestrel-b", "", "", "", "n")
    assert main(["go", "compare"]) == 0
    assert [a[0] for a, _ in in_process] == ["scorecard", "scorecard", "compare"]


def test_shop_end_to_end(kestrel, capsys, answers, in_process, launched):
    # key on, reminder, a symptom with a VIN in it (refused), the symptom, tell the shop, a wrong answer, no agent
    answers("", "", "it is " + VIN, "rough idle when cold", "", "x", "n")
    code = main(["go", "shop", "--vehicle", "kestrel"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "That looks like a full VIN, which autodiag never keeps. Leave the VIN out." in out
    assert "'x' isn't an answer here. Press Enter or type y to open it, n not to." in out
    assert launched == []
    assert [c for _, c in in_process if c != 0] == []
    assert [a[0] for a, _ in in_process] == ["scan", "triage", "report"]
    assert out.index("details to remove") < out.index("Edit what you send")
    prompt = _prompt(kestrel, "shop")
    _no_vin(prompt)
    assert "rough idle when cold" in prompt
    assert "one-page note for the shop" in prompt


def test_drain_end_to_end(kestrel, capsys, answers, in_process, launched):
    shutil.copy(FIXTURES / "charging" / "synthetic_healthy.csv", kestrel / "logs" / "2026-12-10_charging_0800.csv")
    shutil.copy(
        FIXTURES / "charging" / "synthetic_healthy_marks.txt", kestrel / "logs" / "2026-12-10_charging_0800_marks.txt"
    )
    answers(
        "",  # charging log started, guide
        "",  # battery passed
        "",  # charged, everything off
        "",  # meter on 10 A
        "",  # safety
        "",  # in series
        "",  # modules asleep
        "lots",  # a wrong answer: the example is in milliamps
        "140",  # reading in mA
        "",  # pull fuses
        "interior lights",  # the circuit
        "",  # meter off
        "n",  # no agent
    )
    code = main(["go", "drain", "--vehicle", "kestrel"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert [a[:2] for a, _ in in_process] == [
        ["brief", "charging-drain"],
        ["charging", "guide"],
        ["charging", "check"],
        ["report", "kestrel"],
    ]
    assert [c for _, c in in_process if c != 0] == []
    assert "never open a door, turn the key or crank while the meter is on 10 A" in out
    assert "Type a whole number, like 35;" in out and "84500" not in out
    prompt = _prompt(kestrel, "drain")
    assert "140" in prompt and "interior lights" in prompt
    _no_vin(prompt)


# ---- listings reach only the reading commands ----


@pytest.mark.parametrize("argv", [["clear", "--yes"], ["module", "info"], ["module", "read"]])
def test_clear_and_module_never_resolve_a_listing(data_home, capsys, monkeypatch, argv):
    """scan, log, cold and clear-check take a listing's name; clear and module stay on owned cars only."""
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "lot-car")
    opened = []
    monkeypatch.setattr("autodiag.commands._common.home.resolve_vehicle", _spy(opened))
    code = main([*argv, "--vehicle", "lot-car"])
    capsys.readouterr()
    assert code != 0
    assert opened == [False]  # asked once, never with listings on


def _spy(calls):
    from autodiag import home

    real = home.resolve_vehicle

    def resolve(h, name, *, listings=False):
        calls.append(listings)
        return real(h, name, listings=listings)

    return resolve


def test_buy_part_b_refuses_a_listing_named_like_an_owned_car(
    kestrel, data_home, capsys, answers, in_process, launched
):
    """vehicles/kestrel and listings/kestrel both exist: scorecard commands would use the listing and scan the owned
    car, so the run stops before any step could split between the two folders."""
    shutil.copytree(FIXTURES / "compare" / "2011-toyota-corolla", data_home / "listings" / "kestrel")
    scans_before = sorted((kestrel / "scans").iterdir())
    answers("2", "kestrel")  # part B, the listing's name
    code = main(["go", "buy"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "is both a car you own" in out and "kestrel-listing" in out
    assert [a[:2] for a, _ in in_process] == [["scorecard", "status"]]
    assert sorted((kestrel / "scans").iterdir()) == scans_before


def test_buy_part_a_with_an_owned_cars_name_stops_after_the_refused_init(
    kestrel, data_home, capsys, answers, in_process, launched
):
    """vehicles/kestrel exists. Part A's scorecard init refuses the name; skipping it must not carry part A on in the
    owned car's folder."""
    files_before = sorted(p.name for p in kestrel.rglob("*"))
    answers("1", "kestrel", "2015", "Example", "Wagon", "9000", "120000", "s")
    code = main(["go", "buy"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert [a[:2] for a, _ in in_process] == [["scorecard", "init"]]
    assert in_process[0][1] != 0  # refused: name_taken
    assert "'kestrel' is a car you own, and this step needs a listing." in out
    assert "like kestrel-listing" in out
    assert sorted(p.name for p in kestrel.rglob("*")) == files_before  # nothing written in the owned car
    assert "stopped early" in _prompt(data_home, "buy")
