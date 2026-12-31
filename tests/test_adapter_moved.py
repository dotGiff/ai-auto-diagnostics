"""Ticket 58: `clear`, `module` and `active-test` ask which car it is, and the adapter goes to another car while the
question is open. Once a person was asked, a VIN alone never settles it. Each command really runs, on the fake adapter.
Every car and VIN is made up and on the allow-list."""

from __future__ import annotations

import dataclasses
import sys

import pytest

import test_active_tests as active
from autodiag.cli import main
from autodiag.commands import _which
from autodiag.contract import ExitCode
from test_car_commands import Tty, plug  # noqa: F401 (a fixture)
from test_unfiled import END, OTHER_VIN, class2, quick, snapshot  # noqa: F401 (quick: a fixture)
from test_which_car import OTHER_ENDING, SAME_ENDING, VIN, save

COMMANDS = {  # what is typed, and the request that shows it acted
    "clear": (("clear", "--yes"), "04"),
    "module": (("module", "read", "1940"), "1940"),
    "active-test": (("active-test", "run", "sweep"), "AE01020304050607"),
}
PROFILE = dataclasses.replace(active.PROFILE, active_tests=(dataclasses.replace(active.SWEEP, seconds=1.0),))


def truck(vin):
    car = class2(vin)
    car["volts"] = "12.4V"
    car["replies"].update({k: {"10": v} for k, v in (("0101", "41 01 00 07 E5 00"), ("010C", "41 0C 00 00"))})
    car["replies"].update({"010D": {"10": "41 0D 00"}, "04": {"10": "44"}})
    for module, replies in active.CAR["modules"].items():
        car["modules"].setdefault(module, {}).update(replies)
    return car


@pytest.fixture
def ask(plug, data_home, monkeypatch, capsys):  # noqa: F811
    """`ask(command, vins, answers, *argv)`: the car plugged in gives vins[0], then vins[1] once the first question is
    answered, and so on. -> (exit code, the questions, whether the command acted)."""
    monkeypatch.setattr("autodiag.commands.active_test.makes.for_vehicle", lambda d: (PROFILE, "made up"))

    def go(command, vins, answers, *argv):
        car, left, asked = truck(vins[0]), list(vins[1:]), []
        hw = plug(car)
        hw.profile = PROFILE
        hw.hook = lambda c: ["12.4V"] if c == "ATRV" else None
        real = _which.ask_car

        def ask_car(h, q, *a, **kw):
            asked.append(q)
            got = real(h, q, *a, **kw)
            if left:
                new = truck(left.pop(0))
                car.clear()
                car.update(new)
            return got

        monkeypatch.setattr(_which, "ask_car", ask_car)
        monkeypatch.setattr(sys, "stdin", Tty("".join(f"{a}\n" for a in answers) + "yes\n" * (command != "clear")))
        monkeypatch.setattr(sys, "stderr", Tty())
        words, acted = COMMANDS[command]
        code = main([*words, *argv])
        said = sys.stderr.getvalue() + capsys.readouterr().out
        assert not any(v[:11] in said for v in (VIN, OTHER_VIN, SAME_ENDING)), "a whole VIN was shown"
        return code, asked, any(acted in c for c in hw.log), said

    return go


EVERY = pytest.mark.parametrize("command", COMMANDS)


def cars(home):
    """car-a and car-c have no VIN on file, car-b has END."""
    return save(home, "car-a"), save(home, "car-b", profile=END), save(home, "car-c")


@EVERY
@pytest.mark.parametrize("first", [None, OTHER_VIN])
def test_a_car_with_a_known_vin_is_plugged_in_while_it_asks(command, first, ask, data_home):
    """The answer was about the car before: it is asked again, about the car that is there now. Enter stops."""
    cars(data_home)
    before = snapshot(data_home / "vehicles")
    code, asked, acted, said = ask(command, [first, VIN], ["car-a", ""])
    assert code == ExitCode.USAGE and not acted and snapshot(data_home / "vehicles") == before
    assert [q["why"] for q in asked] == ["no_vin" if first is None else "which_or_new", "other_car_now"]
    assert asked[1]["cars"] == ["car-b"] and END in asked[1]["question"] and "car-b" in asked[1]["question"]
    assert "your answer isn't used" in said


@EVERY
@pytest.mark.parametrize("first", [None, OTHER_VIN])
def test_the_second_answer_counts(command, first, ask, data_home):
    a, b, c = cars(data_home)
    before = snapshot(a) | snapshot(c)
    code, asked, acted, _ = ask(command, [first, VIN], ["car-a", "car-b"])
    assert code == 0 and acted and len(asked) == 2 and snapshot(a) | snapshot(c) == before


@EVERY
def test_an_answer_that_is_the_new_vins_car_goes_on(command, ask, data_home):
    a, b, _ = cars(data_home)
    before = snapshot(a)
    code, asked, acted, said = ask(command, [None, VIN], ["car-b"])
    assert code == 0 and acted and len(asked) == 1 and snapshot(a) == before
    assert "isn't used" not in said


@EVERY
def test_moved_again_while_it_asks_again(command, ask, data_home):
    """Each answer is about the VIN it was given for, however often the adapter moves."""
    cars(data_home)
    code, asked, acted, _ = ask(command, [None, VIN, OTHER_VIN], ["car-a", "car-b", ""])
    assert code == ExitCode.USAGE and not acted
    assert [q["why"] for q in asked] == ["no_vin", "other_car_now", "which_or_new"]


@EVERY
def test_the_vin_reads_only_the_second_time(command, ask, data_home):
    """Nothing was moved: the first read gave no VIN. car-c has none on file, so the VIN is of no saved car."""
    _, _, c = cars(data_home)
    code, asked, acted, _ = ask(command, [None, OTHER_VIN], ["car-c", "car-c"])
    assert [q["why"] for q in asked] == ["no_vin", "which_or_new"] and code == 0 and acted
    assert f"VIN ending: {OTHER_ENDING}" in (c / "profile.md").read_text(encoding="utf-8")


@EVERY
@pytest.mark.parametrize("vins", [(VIN, SAME_ENDING), (SAME_ENDING, VIN)])
def test_two_cars_that_share_an_ending(command, vins, ask, data_home):
    """The whole VINs differ, so it moved, though the last 6 are the same."""
    save(data_home, "car-a", scans=[VIN])
    save(data_home, "car-b", scans=[SAME_ENDING])
    save(data_home, "car-c")
    here, there = ("car-a", "car-b") if vins[0] == VIN else ("car-b", "car-a")
    code, asked, acted, _ = ask(command, vins, [here, ""], "--vehicle", "car-c")
    assert code == ExitCode.USAGE and not acted
    assert [q["why"] for q in asked] == ["other_car", "other_car_now"]
    assert [q["cars"] for q in asked] == [[here], [there]]


@EVERY
def test_the_ending_alone_on_file_fits_both(command, ask, data_home):
    save(data_home, "car-a", profile=END)
    save(data_home, "car-b", profile=END)
    code, asked, acted, _ = ask(command, [VIN, SAME_ENDING], ["car-a", ""])
    assert code == ExitCode.USAGE and not acted and [q["why"] for q in asked] == ["several"] * 2
    code, asked, acted, _ = ask(command, [VIN], ["car-a"])
    assert code == 0 and acted and len(asked) == 1


@EVERY
def test_a_listings_car_is_plugged_in_while_it_asks(command, ask, data_home):
    save(data_home, "car-a")
    save(data_home, "seen", profile=END, listing=True)
    code, asked, acted, _ = ask(command, [None, VIN], ["car-a", ""])
    assert code == ExitCode.DATA and not acted and [q["cars"] for q in asked] == [[], ["seen"]]


@EVERY
def test_an_advertised_vin_after_an_answer_only_asks_again(command, ask, data_home):
    a = save(data_home, "car-a")
    save(data_home, "seen", card=VIN, listing=True)
    code, asked, acted, said = ask(command, [None, VIN], ["car-a", "car-a"])
    assert code == 0 and acted and len(asked) == 2 and "Car: car-a" in said and a.is_dir()


@EVERY
def test_the_named_car_is_never_the_answer_after_a_move(command, ask, data_home):
    """--vehicle was about the car before."""
    cars(data_home)
    code, asked, acted, _ = ask(command, [VIN, OTHER_VIN], ["car-a", ""], "--vehicle", "car-c")
    assert code == ExitCode.USAGE and not acted
    assert [q["why"] for q in asked] == ["other_car", "which_or_new"]
    code, asked, acted, _ = ask(command, [VIN, None], ["car-a", ""], "--vehicle", "car-c")
    assert code == ExitCode.USAGE and not acted and [q["why"] for q in asked] == ["other_car", "no_vin"]


def test_the_picked_folder_goes_away_and_the_vin_is_another_cars(ask, data_home, monkeypatch):
    """Not even with the same VIN: the person said another car than the VIN's."""
    a, _, _ = cars(data_home)
    real = _which.ForCar.answer

    def answer(self, car):
        if a.exists():
            a.rename(data_home / "gone")
        real(self, car)

    monkeypatch.setattr(_which.ForCar, "answer", answer)
    code, asked, acted, said = ask("clear", [VIN], ["car-a", ""], "--vehicle", "car-c")
    assert code == ExitCode.USAGE and not acted and [q["why"] for q in asked] == ["other_car", "other_car_now"]
    assert "isn't there any more" in said
