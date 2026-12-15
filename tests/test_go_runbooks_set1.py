"""`autodiag go` runbooks buy, friend, new-car, light and sell (ticket 20). Each one loads and passes the allow-list,
has a `--plan --json` check, and one scripted run on the fake adapter with a fake terminal. Network lookups (nhtsa)
and the agent launcher are stubbed. Made-up cars only: a synthetic VIN, no names, no places."""

import io
import json
import re
import shutil
import tomllib
from pathlib import Path

import pytest

from autodiag import runbooks
from autodiag.cli import main
from autodiag.commands import go
from fake_adapter import REPLIES as FAKE_REPLIES
from fake_adapter import install as install_fake_adapter

SET1 = ("buy", "friend", "new-car", "light", "sell")
FOLDER = Path(runbooks.__file__).resolve().parent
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
NETWORK = {"nhtsa"}  # needs the internet: recorded, not run
FULL_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


class FakeTerminal(io.StringIO):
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
def real(monkeypatch) -> list[tuple[list[str], int]]:
    """Run every step's command in this process on the fake adapter; nhtsa is recorded and not run."""
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    calls: list[tuple[list[str], int]] = []

    def in_process(argv, home):
        monkeypatch.chdir(home)
        code = 0 if argv[0] in NETWORK else main(argv)
        calls.append((argv, code))
        return code

    monkeypatch.setattr(go, "run_command", in_process)
    return calls


def _raw(name: str) -> dict:
    return tomllib.loads((FOLDER / f"{name}.toml").read_text(encoding="utf-8"))


def _walk(steps: list[dict]):
    """Every step, nested ones (when, choose options) included."""
    for s in steps:
        yield s
        yield from _walk(s.get("steps", []))
        for opt in s.get("options", []):
            yield from _walk(opt.get("steps", []))


def _commands(name: str) -> list[str]:
    return [s["command"] for s in _walk(_raw(name)["steps"]) if "command" in s]


def _prompt(home: Path, name: str) -> str:
    files = sorted(home.rglob(f"runs/*-{name}-prompt*.md"))
    assert len(files) == 1, files
    return files[0].read_text()


def _ran(calls) -> list[str]:
    return [" ".join(argv[:2]) for argv, _ in calls]


def _no_failures(calls) -> None:
    assert [(argv, code) for argv, code in calls if code != 0] == []


def _no_full_vin(home: Path) -> None:
    """The run's own files (prompt, remembered answers, config, profile) never hold a full VIN. Scan files keep what
    the car reported; that is the scan's business, not the runbook's."""
    paths = [
        *home.rglob("runs/*.md"),
        *home.rglob("runs/answers.toml"),
        home / "config.toml",
        *home.rglob("profile.md"),
    ]
    assert any(p.parent.name == "runs" for p in paths)
    for path in paths:
        if path.is_file():
            assert FULL_VIN.findall(path.read_text(errors="replace").upper()) == [], path


# ---- shape and the allow-list ----


@pytest.mark.parametrize("name", SET1)
def test_loads_and_passes_the_allow_list(name):
    rb = runbooks.load(name)
    assert rb.name == name and rb.steps[-1].kind == "agent"
    assert _raw(name)["steps"][-1].get("task")  # the agent gets a job, not only the run


@pytest.mark.parametrize("name", SET1)
def test_never_clears_or_writes_to_the_car(name):
    for cmd in _commands(name):
        assert cmd.split()[0] not in {"clear", "raw", "module"}, cmd


def test_order_and_car_mode():
    want = {"buy": (1, "new"), "friend": (3, "new"), "new-car": (4, "new"), "light": (5, "pick"), "sell": (8, "pick")}
    assert {n: (_raw(n)["order"], _raw(n)["car"]) for n in SET1} == want


def test_buy_starts_with_home_or_car():
    first = _raw("buy")["steps"][0]
    assert first["kind"] == "choose"
    assert [o["label"] for o in first["options"]] == ["At home: is it worth a visit", "At the car: the test drive"]
    home_car = [s for s in _walk(first["options"][0]["steps"]) if s["kind"] == "car"]
    assert home_car and home_car[0]["command"].startswith("scorecard init ")
    assert not any("--modules" in c for c in _commands("buy"))  # never a module read on a seller's car


def test_friend_keeps_the_default_and_asks_only_a_vin_ending():
    steps = list(_walk(_raw("friend")["steps"]))
    car = [s for s in steps if s["kind"] == "car"]
    assert len(car) == 1 and car[0]["command"].startswith("car new ")
    assert "--set-default" not in car[0]["command"] and "--vin-ending {vin_ending}" in car[0]["command"]
    assert {s["check"] for s in steps if s.get("key") == "vin_ending"} == {"vin-ending"}
    assert not any(s.get("key") == "vin" or "--vin " in s.get("command", "") for s in steps)
    leave_out = " ".join(s.get("text", "") for s in steps)
    assert "full VIN, plate, name or address" in leave_out and "`autodiag clear`" in leave_out


def test_new_car_sets_the_default():
    car = [s for s in _walk(_raw("new-car")["steps"]) if s["kind"] == "car"]
    assert len(car) == 1 and car[0]["command"].endswith("--set-default")


def test_light_steady_or_flashing():
    choose = [s for s in _raw("light")["steps"] if s["kind"] == "choose"][0]
    assert [o["label"] for o in choose["options"]] == ["Steady", "Flashing"]
    assert "Drive gently or not at all" in choose["options"][1]["steps"][0]["text"]


def test_sell_warns_before_the_car_file_and_asks_before_saving():
    steps = _raw("sell")["steps"]
    report = next(i for i, s in enumerate(steps) if s.get("command", "").startswith("report "))
    assert "would not want shared" in steps[report - 1]["text"]
    apply = [s for s in _walk(steps) if "--apply" in s.get("command", "")]
    assert len(apply) == 1 and apply[0].get("confirm")


# ---- --plan --json ----


@pytest.mark.parametrize("name", SET1)
def test_plan_json_runs_nothing(name, kestrel, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(go, "run_command", lambda argv, home: calls.append(argv) or 0)
    argv = ["go", name, "--plan", "--json"] + (["--vehicle", "kestrel"] if _raw(name)["car"] == "pick" else [])
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert calls == [] and out["mode"] == "plan" and out["files"] == []
    assert out["steps"][-1]["kind"] == "agent"
    has_ask = any(s["kind"] == "ask" for s in _walk(_raw(name)["steps"]))
    assert ('"ask"' in json.dumps(out)) == has_ask
    assert not (kestrel / "runs").exists()
    assert sorted(p.name for p in (kestrel.parent).iterdir()) == ["kestrel"]  # no car made


# ---- scripted runs on the fake adapter ----


def test_buy_at_home(data_home, capsys, answers, real, launched):
    answers(
        "1",  # at home
        "test-wagon",
        "2015",
        "Example",
        "Wagon",
        "9500",
        "120000",
        "",  # message sent
        "Clean title, no accidents, never had the light on",  # the seller's reply
        "",  # go or no-go
        "",  # never clear
        "n",  # no agent
    )
    code = main(["go", "buy"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert _ran(real) == [
        "scorecard init",
        "nhtsa recalls",
        "nhtsa complaints",
        "previsit draft",
        "previsit suggest",
        "scorecard grade",
        "scorecard status",
    ]
    assert ["nhtsa", "recalls", "Example", "Wagon", "2015"] in [a for a, _ in real]
    suggest = next(a for a, _ in real if a[:2] == ["previsit", "suggest"])
    assert suggest == ["previsit", "suggest", "test-wagon", "Clean title, no accidents, never had the light on"]
    assert (data_home / "listings" / "test-wagon").is_dir()
    prompt = _prompt(data_home, "buy")
    assert "test-wagon" in prompt and "Runbook buy finished." in out
    answered = "\n".join(p.read_text() for p in data_home.rglob("runs/answers.toml"))
    assert "9500" not in answered and "120000" not in answered  # price and mileage never remembered


def test_buy_seller_reply_left_unknown_skips_suggest(data_home, capsys, answers, real, launched):
    answers("1", "test-wagon", "2015", "Example", "Wagon", "9500", "120000", "", "", "", "", "n")
    assert main(["go", "buy"]) == 0
    assert "previsit suggest" not in _ran(real)


def test_buy_at_the_car(data_home, capsys, answers, real, launched):
    assert main(["scorecard", "init", "test-wagon", "--year", "2015", "--make", "Example", "--model", "Wagon"]) == 0
    capsys.readouterr()
    answers(
        "2",  # at the car
        "test-wagon",
        "",
        "",  # started today, adapter in
        "",  # key on
        "n",
        "n",  # not cold: no cold log, no cold verdict
        "",  # the route
        "n",  # no drive log
        "",  # parked, key on
        "",  # photos
        "",  # never clear
        "n",
    )
    code = main(["go", "buy"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert _ran(real) == [
        "scorecard status",
        "brief test-drive",
        "ports",
        "probe",
        "scan --vehicle",
        "scorecard fill-obd",
        "clear-check --vehicle",
        "scan --vehicle",
        "scorecard fill-obd",
        "inspection plan",
        "inspection next",
        "scorecard grade",
        "scorecard sheet",
        "scorecard handoff",
    ]
    assert not any(a[0] in {"log", "cold"} for a, _ in real)
    _no_full_vin(data_home)
    assert "Runbook buy finished." in out


def test_friend(data_home, capsys, answers, real, launched):
    (data_home / "vehicles" / "my-car").mkdir()
    config = data_home / "config.toml"
    config.write_text(config.read_text() + '\n[defaults]\nvehicle = "my-car"\n')
    before = config.read_text()
    answers(
        "",  # his say-so
        "friend-wagon",
        "2015",
        "Example",
        "Wagon",
        VIN[-6:],
        "",  # key on
        "n",
        "n",
        "n",
        "n",
        "n",
        "n",  # no live data, charging, cold start or drive log
        "",  # leave out
        "n",
    )
    code = main(["go", "friend"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert [a[0] for a, _ in real] == [
        "car",
        "ports",
        "probe",
        "scan",
        "clear-check",
        "nhtsa",
        "trend",
        "triage",
        "report",
    ]
    assert "--set-default" not in next(a for a, _ in real if a[0] == "car")
    assert config.read_text() == before  # his car never becomes the default
    assert (data_home / "vehicles" / "friend-wagon").is_dir()
    prompt = _prompt(data_home, "friend")
    assert "friend-wagon" in prompt and VIN not in prompt
    _no_full_vin(data_home)


def test_new_car(data_home, capsys, answers, real, launched):
    answers(
        "",  # receipts at hand
        "my-wagon",
        "2015",
        "Example",
        "Wagon",
        VIN[-6:],
        "",  # key on
        "n",  # no module read
        "",  # receipts (no odometer ask: no maintenance.json on a new car)
        "n",
        "n",
        "n",
        "n",  # no baselines this time
        "n",
    )
    code = main(["go", "new-car"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert "isn't an answer here" not in out  # every scripted answer met the prompt it was meant for
    assert "Odometer from the dash" not in out
    assert _ran(real) == [
        "car new",
        "probe",
        "scan --vehicle",
        "clear-check --vehicle",
        "nhtsa recalls",
        "report my-wagon",
    ]  # no maintenance.json yet: maintenance due is left to the agent
    assert 'vehicle = "my-wagon"' in (data_home / "config.toml").read_text()
    _no_full_vin(data_home)
    assert "my-wagon" in _prompt(data_home, "new-car")


def test_light_flashing_evap(kestrel, data_home, capsys, answers, real, launched):
    answers("", "2", "", "3", "", "n")  # key on, flashing, ok, evap, ok, no agent
    code = main(["go", "light", "--vehicle", "kestrel"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert [a[0] for a, _ in real] == ["scan", "triage", "brief", "evap", "brief"]
    assert ["evap", "scan", "--vehicle", "kestrel"] in [a for a, _ in real]
    assert "Drive gently or not at all" in out
    assert "Runbook light finished." in out
    _prompt(data_home, "light")


def test_sell_skips_saving_on_no(kestrel, data_home, capsys, answers, real, launched):
    fixes = (kestrel / "fixes.json").read_text()
    answers(
        "",  # key on
        "",  # monitors
        "170000",  # odometer
        "n",  # don't save the verdict
        "",
        "",  # receipts, the sharing warning
        "",  # never clear
        "n",
    )
    code = main(["go", "sell", "--vehicle", "kestrel"])
    out = capsys.readouterr().out
    assert code == 0, out
    _no_failures(real)
    assert _ran(real) == [
        "scan --vehicle",
        "clear-check --vehicle",
        "maintenance show",
        "maintenance due",
        "report kestrel",
    ]
    assert ["maintenance", "due", "--odometer", "170000", "--vehicle", "kestrel"] in [a for a, _ in real]
    assert (kestrel / "fixes.json").read_text() == fixes  # nothing saved without a yes
    assert out.index("would not want shared") < out.index("status line")
    answered = "\n".join(p.read_text() for p in data_home.rglob("runs/answers.toml"))
    assert "170000" not in answered
    _prompt(data_home, "sell")


# ---- a listing's name works for the commands a test drive needs (scan, log, cold, clear-check) ----


def _listing(data_home: Path, capsys, name: str = "test-wagon") -> Path:
    assert main(["scorecard", "init", name, "--year", "2015", "--make", "Example", "--model", "Wagon"]) == 0
    capsys.readouterr()
    return data_home / "listings" / name


def test_scan_saves_into_the_listing(data_home, capsys, monkeypatch):
    listing = _listing(data_home, capsys)
    install_fake_adapter(monkeypatch, REPLIES, can_headers=True)
    assert main(["scan", "--vehicle", "test-wagon"]) == 0
    assert len(list((listing / "scans").glob("scan_*.json"))) == 1
    assert main(["clear-check", "--vehicle", "test-wagon"]) == 0


def test_an_owned_car_wins_over_a_listing_of_the_same_name(data_home, capsys):
    from autodiag import home

    _listing(data_home, capsys, "same-name")
    owned = data_home / "vehicles" / "same-name"
    owned.mkdir()
    assert home.resolve_vehicle(data_home, "same-name", listings=True) == owned
    assert home.resolve_vehicle(data_home, "same-name") == owned


def test_listings_only_when_asked(data_home, capsys):
    from autodiag import home
    from autodiag.contract import DataError

    _listing(data_home, capsys)
    with pytest.raises(DataError):
        home.resolve_vehicle(data_home, "test-wagon")  # other commands still see vehicles/ only
    capsys.readouterr()
    assert main(["clear", "--yes", "--vehicle", "test-wagon"]) != 0  # clear never finds a seller's car by name
    assert "no vehicle named" in capsys.readouterr().err
