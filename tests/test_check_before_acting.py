"""Ticket 59: a VIN that `clear`, `module` and `active-test` read after the car was settled counts as much as the one
that settled it. Each command really runs, on the fake adapter, and the car changes at a given read of the VIN. Every
car and VIN is made up and on the allow-list."""

from __future__ import annotations

import json
import re
import sys

import pytest

from autodiag.cli import main
from autodiag.contract import ExitCode
from autodiag.drive import unfiled
from test_adapter_moved import PROFILE, truck
from test_car_commands import Tty, plug  # noqa: F401 (a fixture)
from test_unfiled import END, OTHER_VIN, quick, snapshot  # noqa: F401 (quick: a fixture)
from test_which_car import OTHER_ENDING, SAME_ENDING, VIN, save

COMMANDS = {  # what is typed, the request that shows it acted, and how often it reads the VIN when nobody is asked
    "clear": (("clear", "--yes"), "04$", 3),
    "read": (("module", "read", "1940"), "221940", 2),
    "probe": (("module", "probe"), "221940", 2),
    "discover": (("module", "discover"), "3F", 2),
    "active-test": (("active-test", "run", "sweep"), "AE01020304050607", 3),
}
EVERY = pytest.mark.parametrize("command", COMMANDS)
LATER = [(c, n) for c, (_, _, reads) in COMMANDS.items() for n in range(2, reads + 1)]
AT_EACH = pytest.mark.parametrize(("command", "nth"), LATER)


class Ran:
    def __init__(self, code, log, said, out, acted):
        self.code, self.log, self.said, self.out, self.acted = code, log, said, out, acted


@pytest.fixture
def go(plug, data_home, monkeypatch, capsys):  # noqa: F811
    """`go(command, vins, answers, *argv)`: the nth time the VIN is asked for, the car has vins[n] (the last one from
    then on). answers None: `--json`, nobody to ask; else what is typed, then yes to an active test."""
    monkeypatch.setattr("autodiag.commands.active_test.makes.for_vehicle", lambda d: (PROFILE, "made up"))

    def run(command, vins, answers, *argv):
        words, act, _ = COMMANDS[command]
        car, count = truck(vins[0]), [0]
        hw = plug(car)
        hw.profile = PROFILE

        def hook(c):
            if c == "0902":
                new = truck(vins[min(count[0], len(vins) - 1)])
                count[0] += 1
                car.clear()
                car.update(new)
            return ["12.4V"] if c == "ATRV" else None

        hw.hook = hook
        ask = answers is not None or command == "active-test"
        monkeypatch.setattr(sys, "stdin", Tty("".join(f"{a}\n" for a in answers or []), ask))
        monkeypatch.setattr(sys, "stderr", Tty("", ask))
        capsys.readouterr()
        code = main([*words, *argv, *([] if ask else ["--json"])])
        out = capsys.readouterr().out
        said = sys.stderr.getvalue()
        assert not any(v[:11] in said + out for v in (VIN, OTHER_VIN, SAME_ENDING)), "a whole VIN was shown"
        acted = any(re.match(act, c) for c in hw.log)
        return Ran(code, hw.log, said, out if ask else json.loads(out), acted)

    return run


def yes(command, *answers):
    return [*answers, *(["yes"] if command == "active-test" else [])]


def before(command, nth):
    """The yes an active test already got when it reads the VIN for the third time."""
    return ["yes"] if command == "active-test" and nth == 3 else []


def cars(home):
    """car-a and car-c have no VIN on file, car-b has END."""
    return save(home, "car-a"), save(home, "car-b", profile=END), save(home, "car-c")


# ------------------------------------------------------------------------------------------- without a terminal
WHOSE = {
    "another car's": lambda h: save(h, "car-b", profile=END),
    "a listing's": lambda h: save(h, "seen", profile=END, listing=True),
    "nobody's": lambda h: None,
    "an advert's": lambda h: save(h, "seen", card=VIN, listing=True),
    "one of two": lambda h: (save(h, "car-b", profile=END), save(h, "car-d", profile=END)),
    "its own": lambda h: (h / "vehicles/car-a/profile.md").write_text(f"- VIN ending: {END}\n"),
    "not its own": lambda h: (h / "vehicles/car-a/profile.md").write_text(f"- VIN ending: {OTHER_ENDING}\n"),
}


@pytest.mark.parametrize("whose", WHOSE)
@pytest.mark.parametrize(("command", "nth"), [x for x in LATER if x[0] != "active-test"])
def test_without_a_terminal_a_later_vin_ends_as_a_first_one(command, nth, whose, go, data_home):
    a = save(data_home, "car-a")
    WHOSE[whose](data_home)
    start = snapshot(data_home)

    def run(vins):
        for p in sorted(data_home.rglob("*"), reverse=True):
            if p.is_file() and p.relative_to(data_home).as_posix() not in start:
                p.unlink()
        for name, was in start.items():
            (data_home / name).write_bytes(was)
        got = go(command, vins, None, "--vehicle", "car-a")
        cause = (got.out.get("cause") or "").replace("Nothing was saved or changed.", "Nothing was cleared.")
        cause = cause.split(" The scan it took first is in ")[0]
        return got, (got.code, got.acted, got.out.get("error"), cause, got.out.get("fix"))

    first, want = run([VIN])
    later, got = run([None] * (nth - 1) + [VIN])
    assert got == want
    assert first.acted == (whose in ("nobody's", "an advert's", "its own"))
    if not later.acted:
        assert not list((a / "scans").iterdir())
    elif whose == "nobody's":
        assert f"VIN ending: {END}" in (a / "profile.md").read_text(encoding="utf-8")


@EVERY
def test_later_reads_without_a_vin_change_nothing(command, go, data_home):
    a = save(data_home, "car-a", profile=END)
    for argv, vins in ((("--vehicle", "car-a"), [None]), ((), [VIN, None])):
        got = go(command, vins, yes(command), *argv)
        assert got.code == 0 and got.acted and got.log.count("0902") == COMMANDS[command][2]
    assert (a / "profile.md").is_file() and not list(data_home.glob("unfiled/*/scans/*"))


@AT_EACH
def test_settled_by_its_vin_and_then_another_one(command, nth, go, data_home):
    """As before this ticket: refused, naming both."""
    a = save(data_home, "car-a", profile=OTHER_ENDING)
    save(data_home, "car-b", profile=END)
    got = go(command, [OTHER_VIN] * (nth - 1) + [VIN], before(command, nth))
    assert got.code == ExitCode.GUARD and not got.acted and "car-a's profile.md says it ends" in got.said
    assert len(list((a / "scans").iterdir())) == (2 if (command, nth) == ("clear", 3) else 0)  # that scan was car-a's


# ------------------------------------------------------------------------------------------- at a terminal
@AT_EACH
@pytest.mark.parametrize("how", ["typed", "answered"])
def test_it_asks_and_enter_stops(command, nth, how, go, data_home):
    a, b, _ = cars(data_home)
    argv, first = (("--vehicle", "car-a"), []) if how == "typed" else ((), ["car-a"])
    extra = 1 if how == "answered" else 0  # the VIN is read again after an answer
    vins = [None] * (nth - 1 + extra) + [VIN]
    got = go(command, vins, [*first, *before(command, nth), ""], *argv)
    assert got.code == ExitCode.USAGE and not got.acted and END in got.said and "car-b" in got.said
    assert not list((a / "scans").iterdir()) and not list((b / "scans").iterdir())
    held = [d for d in unfiled.waiting(data_home)]
    assert len(held) == (1 if (command, nth) == ("clear", 3) else 0)
    for d in held:  # the scan got no VIN itself
        assert d.verdict.why == "no_vin" and f"{d.name} waits in" in got.said
        assert {p.suffix for p in (d.folder / "scans").iterdir()} == {".md", ".json"}
        assert main(["car", "file", "car-b", d.name]) == 0 and len(list((b / "scans").iterdir())) == 2


@AT_EACH
def test_the_answer_is_the_car_it_goes_on_with(command, nth, go, data_home):
    a, b, c = cars(data_home)
    start = snapshot(a) | snapshot(c)
    got = go(command, [None] * (nth - 1) + [VIN], [*before(command, nth), *yes(command, "car-b")], "--vehicle", "car-a")
    assert got.code == 0 and got.acted and snapshot(a) | snapshot(c) == start
    if command == "clear":  # and what it cleared was scanned after the answer
        assert len(list((b / "scans").glob("*.json"))) == nth - 1
    assert not unfiled.waiting(data_home)


@AT_EACH
def test_the_same_car_answered_again(command, nth, go, data_home):
    """Nothing was moved: the first reads gave no VIN, and it is of no saved car."""
    a, _, _ = cars(data_home)
    vins = [None] * nth + [OTHER_VIN]
    got = go(command, vins, ["car-a", *before(command, nth), *yes(command, "car-a")])
    assert got.code == 0 and got.acted
    assert f"VIN ending: {OTHER_ENDING}" in (a / "profile.md").read_text(encoding="utf-8")


@AT_EACH
def test_an_answer_saved_as_an_ending_is_not_the_cars_own_vin(command, nth, go, data_home):
    """car-a got its ending from the answer; the next VIN ends the same, but is another one."""
    save(data_home, "car-a")
    got = go(command, [VIN] * nth + [SAME_ENDING], ["car-a", *before(command, nth), ""])
    assert got.code == ExitCode.USAGE and not got.acted


@AT_EACH
def test_moved_while_that_question_is_open(command, nth, go, data_home):
    cars(data_home)
    vins = [None] * (nth - 1) + [VIN, OTHER_VIN]
    got = go(command, vins, [*before(command, nth), "car-b", ""], "--vehicle", "car-a")
    assert got.code == ExitCode.USAGE and not got.acted and "your answer isn't used" in got.said


@AT_EACH
def test_another_vin_with_the_ending_this_command_saved(command, nth, go, data_home):
    """The first VIN's ending was saved to car-a; the next one ends the same, and is car-b's own."""
    save(data_home, "car-a")
    save(data_home, "car-b", scans=[SAME_ENDING])
    vins = [VIN] * (nth - 1) + [SAME_ENDING]
    got = go(command, vins, [*before(command, nth), ""], "--vehicle", "car-a")
    assert got.code == ExitCode.USAGE and not got.acted and f"ends {END}, and that is car-b" in got.said


@AT_EACH
def test_an_adverts_vin_with_that_ending_never_stops_it(command, nth, go, data_home):
    save(data_home, "car-a")
    save(data_home, "seen", card=SAME_ENDING, listing=True)
    got = go(command, [VIN] * (nth - 1) + [SAME_ENDING], yes(command), "--vehicle", "car-a")
    assert got.code == 0 and got.acted


def test_a_held_scan_is_not_filed_by_an_answer_about_another_vin(go, data_home):
    a, b, c = cars(data_home)
    (c / "profile.md").write_text(f"- VIN ending: {OTHER_ENDING}\n")
    got = go("clear", [None, None, VIN, OTHER_VIN], ["car-b", "car-c"], "--vehicle", "car-a")
    assert got.code == 0 and got.acted and len(list((c / "scans").glob("*.json"))) == 1
    (held,) = unfiled.waiting(data_home)
    assert held.verdict.why == "no_vin" and not list((a / "scans").iterdir()) + list((b / "scans").iterdir())


@pytest.mark.parametrize("how", ["another disk", "one file fails", "full disk", "no folder"])
def test_a_scan_that_cant_be_held(how, go, data_home, monkeypatch, capsys):
    a, _, _ = cars(data_home)
    if how == "another disk":
        monkeypatch.setattr("os.link", lambda *x: (_ for _ in ()).throw(OSError(18, "Cross-device link")))
        monkeypatch.setattr(type(a), "rename", lambda *x: (_ for _ in ()).throw(OSError(18, "Cross-device link")))
    elif how == "full disk":

        def part(old, new):
            new.write_text("half")
            raise OSError(28, "No space left on device")

        monkeypatch.setattr("os.link", lambda *x: (_ for _ in ()).throw(OSError(18, "Cross-device link")))
        monkeypatch.setattr("shutil.copy2", part)
    elif how == "one file fails":
        real = unfiled._move

        def move(old, new):
            if old.suffix == ".json" and "unfiled" in new.parts:
                raise OSError(28, "No space left on device")
            real(old, new)

        monkeypatch.setattr(unfiled, "_move", move)
    else:
        (data_home / "unfiled").mkdir(exist_ok=True)
        (data_home / "unfiled").chmod(0o500)
    try:
        got = go("clear", [None, None, VIN], None, "--vehicle", "car-a")
    finally:
        (data_home / "unfiled").chmod(0o700)
    left = {p.suffix for p in (a / "scans").iterdir()}
    assert got.code == ExitCode.USAGE and not got.acted and got.out["error"] == "no_vehicle"
    assert left == (set() if how == "another disk" else {".md", ".json"})
    held = unfiled.waiting(data_home)
    assert len(held) == (how == "another disk")
    assert str(held[0].folder if held else a / "scans") in got.out["cause"]


def test_what_was_saved_is_said(go, data_home):
    a = save(data_home, "car-a")
    for vins in ([VIN, OTHER_VIN], [VIN, VIN, OTHER_VIN]):
        (a / "profile.md").unlink(missing_ok=True)
        cause = go("clear", vins, None, "--vehicle", "car-a").out["cause"]
        assert "Nothing was saved" not in cause and str(a / "profile.md") in cause
        assert (str(a / "scans") in cause) == (len(vins) == 3)
    (a / "profile.md").unlink()
    for scan in (a / "scans").iterdir():
        scan.unlink()
    save(data_home, "car-b", scans=[SAME_ENDING])
    error = go("clear", [VIN, SAME_ENDING], None, "--vehicle", "car-a").out
    assert "`clear` did nothing else. Saved the VIN ending" in error["cause"] and "put the line" not in error["fix"]


def test_module_read_judges_the_vin_blocks_it_reads_itself(plug, data_home, monkeypatch, capsys):  # noqa: F811
    """The adapter was moved after the last check: what is read is another car's, and isn't saved under this one."""
    monkeypatch.setattr("autodiag.commands.module.makes.for_vehicle", lambda d: (PROFILE, "made up"))
    a, _, _ = cars(data_home)
    car = truck(None)
    hw = plug(car)
    hw.profile = PROFILE

    def hook(c):
        if c == "3C01" and hw.log.count("3C01") == 3:  # two checks, then the command's own read
            new = truck(VIN)
            car.clear()
            car.update(new)

    hw.hook = hook
    start = snapshot(a)
    assert main(["module", "read", "01", "02", "03", "--vehicle", "car-a", "--json"]) == ExitCode.USAGE
    got = json.loads(capsys.readouterr().out)
    assert got["error"] == "no_vehicle" and "car-b" in got["cause"] and snapshot(a) == start


# ------------------------------------------------------------------------------------------- the order
def test_clear_checks_the_engine_last(go, data_home):
    save(data_home, "car-a", profile=END)
    log = go("clear", [VIN], None).log
    end = log[: log.index("04")]
    last = len(end) - 1 - end[::-1].index("0902")
    assert "010C" in end[last:] and "ATRV" in end[last:] and "03" in end[:last] and "03" not in end[last:]


def test_active_test_reads_the_vin_after_the_yes_and_the_state_last(go, data_home):
    save(data_home, "car-a", profile=END)
    got = go("active-test", [VIN], ["yes"])
    end = got.log[: got.log.index("AE01020304050607")]
    last = len(end) - 1 - end[::-1].index("0902")
    assert end[:last].count("010C") == 1 and [c for c in end[last:] if c in ("3C0A", "010C")] == ["3C0A", "010C"]


def test_a_stop_at_the_later_question_leaves_the_adapter_as_it_was(go, data_home):
    cars(data_home)
    got = go("active-test", [None, None, VIN], ["yes", ""], "--vehicle", "car-a")
    assert not any(re.match("AE|20$", c) for c in got.log) and got.code == ExitCode.USAGE
