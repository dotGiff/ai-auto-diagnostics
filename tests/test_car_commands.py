"""Ticket 56: every command that reads a car finds out which car it is from the VIN, a `--vehicle` typed on it or the
user's answer, never from a setting. On the fake adapter, a CAN car and a GM Class 2 truck. Every car and VIN is made
up and on the allow-list."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import signal
import sys

import pytest

from autodiag import vin_check
from autodiag.adapter import session
from autodiag.analysis import charging as charging_mod
from autodiag.analysis import lean_check
from autodiag.capture import active_test, charging_log, which_car
from autodiag.cli import main
from autodiag.commands import _which
from autodiag.commands._analysis import OldRun
from autodiag.contract import AdapterError, ExitCode
from autodiag.drive import control, for_car, hunts, unfiled
from autodiag.makes import gm
from class2_adapter import Adapter, install
from fake_car import render
from test_active_tests import PROFILE as TEST_PROFILE
from test_unfiled import BUS, END, OTHER_VIN, can, facts_of, made_up_drive, quick, snapshot  # noqa: F401 (quick: a fixture)
from test_which_car import OTHER_ENDING, VIN, save

SECRET = (VIN[:11], OTHER_VIN[:11])
# every PID leak-hunt and the loggers want, the engine idling
PIDS = {
    0x05: [130],
    0x06: [128],
    0x08: [128],
    0x0C: [0x0B, 0xB8],
    0x10: [1, 0],
    0x34: [0x80, 0, 0x80, 0],
    0x38: [0x80, 0, 0x80, 0],
    0x3C: [0x20, 0],
    0x3D: [0x21, 0],
    0x42: [0x37, 0x14],
}


def pids(c, headers):
    if not c.startswith("01") or len(c) < 4:
        return None
    body = [0x41]
    for p in bytes.fromhex(c[2:]):
        if p in (0x00, 0x20, 0x40):
            body += [p, *sum(1 << (32 - (x - p)) for x in PIDS if p < x <= p + 32).to_bytes(4, "big")]
        elif p in PIDS:
            body += [p, *PIDS[p]]
    return render("6", "7E8", body, headers) if len(body) > 1 else ["NO DATA"]


@pytest.fixture
def plug(monkeypatch):
    monkeypatch.setattr("autodiag.capture.clear.time.sleep", lambda s: None)

    def go(car, **kw):
        hw = install(monkeypatch, Adapter(car, gm.PROFILE, finds=True, **kw))
        if car["protocol"] == "6" and hw.key:
            hw.hook = lambda c: pids(c, hw.ports[-1].headers)
        return hw

    return go


def run(capsys, *argv, code=0):
    capsys.readouterr()
    got = main([*argv, "--json"])
    out, err = capsys.readouterr()
    assert not any(s in out + err for s in SECRET), "a whole VIN was shown"
    assert got == code, out + err
    return json.loads(out)


# command: its arguments, and the folder and name its result has
SAVES = {
    "scan": (("scan",), "scans", "_scan"),
    "log": (("log", "warm_idle", "0.2"), "logs", "_warm_idle"),
    "leak-hunt": (("leak-hunt", "0.003"), "logs", "_leak_hunt"),
    "charging": (("charging", "log", "0.2"), "logs", "_charging"),
    "cat-temp": (("cat-temp", "--rounds", "1"), "scans", "_cat_temp"),
}
ON = [(bus, name) for bus in BUS for name in SAVES if (bus, name) != ("J1850 VPW", "leak-hunt")]  # (no wideband)


def held(home):
    root = home / "unfiled"
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def new_files(home, before):
    now = snapshot(home)
    assert all(now.get(p) == b for p, b in before.items()), "a file that was there changed"
    return sorted(p for p in set(now) - set(before) if not p.rsplit("/", 1)[-1].startswith((".", "adapter")))


@pytest.fixture
def two_cars(data_home, monkeypatch):
    """Car A is the default car, in the setting and the environment. Car B is the one plugged in."""
    a = save(data_home, "car-a", profile=OTHER_ENDING)
    b = save(data_home, "car-b", profile=END)
    for d in (a, b):
        with open(d / "profile.md", "a", encoding="utf-8") as f:
            f.write("- Make: Chevrolet\n")
        (d / "maintenance.json").write_text('{"items": []}', encoding="utf-8")
    (data_home / "config.toml").write_text('[defaults]\nvehicle = "car-a"\n', encoding="utf-8")
    monkeypatch.setenv("AUTODIAG_VEHICLE", "car-a")
    return a, b


# ----------------------------------------------------------------- done when: the setting says A, the adapter is in B
@pytest.mark.parametrize(("bus", "name"), ON)
def test_the_setting_never_picks_the_car(bus, name, plug, two_cars, data_home, capsys):
    a, b = two_cars
    plug(BUS[bus]())
    argv, sub, _ = SAVES[name]
    before = snapshot(a)
    got = run(capsys, *argv)
    assert (got["car"], got["car_question"]) == ("car-b", None)
    assert got["files"] and all(f.startswith(str(b / sub)) for f in got["files"])
    assert snapshot(a) == before and held(data_home) == []


@pytest.mark.parametrize(("bus", "name"), ON)
def test_an_unknown_car_is_held_not_saved_under_the_setting(bus, name, plug, two_cars, data_home, capsys):
    a, b = two_cars
    (b / "profile.md").unlink()
    plug(BUS[bus]())
    argv, sub, what = SAVES[name]
    before = snapshot(data_home / "vehicles")
    got = run(capsys, *argv)
    assert snapshot(data_home / "vehicles") == before
    q = got["car_question"]
    (folder,) = held(data_home)
    assert got["car"] is None and folder.endswith(what)
    assert (q["drive"], q["why"], q["vin_ending"], q["cars"]) == (folder, "which_or_new", END, [])
    assert q["command"] == f"autodiag car file <name> {folder}" and f"--vin-ending {END}" in q["new_car_command"]
    root = data_home / "unfiled" / folder
    assert got["files"] and all(f.startswith(str(root / sub)) for f in got["files"])
    said = run(capsys, "car", "file")
    assert [w["drive"] for w in said["waiting"]] == [folder]
    # the answer files it, under the name it would have had there, and saves the VIN ending
    run(capsys, "car", "file", "car-b", folder)
    assert held(data_home) == [] and f"VIN ending: {END}" in (b / "profile.md").read_text(encoding="utf-8")
    for f in got["files"]:
        assert (b / f[len(str(root)) + 1 :]).is_file()
    assert snapshot(a) == {k.removeprefix("car-a/"): v for k, v in before.items() if k.startswith("car-a/")}


@pytest.mark.parametrize(
    "argv", [("clear", "--yes"), ("module", "read", "1940"), ("module", "discover"), ("module", "probe")]
)
def test_clear_and_module_go_to_the_car_plugged_in(argv, plug, two_cars, capsys):
    a, b = two_cars
    car = BUS["J1850 VPW"]()
    car["replies"].update({"0101": {"10": "41 01 00 07 E5 00"}, "010C": {"10": "41 0C 00 00"}})
    car["replies"]["04"] = {"10": "44"}
    plug(car).hook = lambda c: ["12.4V"] if c == "ATRV" else None
    before = snapshot(a)
    got = run(capsys, *argv)
    assert snapshot(a) == before
    assert got["files"] and all(f.startswith(str(b)) for f in got["files"])


@pytest.mark.parametrize("argv", [("clear", "--yes"), ("module", "read"), ("module", "discover"), ("module", "probe")])
def test_clear_and_module_stop_without_a_terminal_when_it_is_not_sure(argv, plug, two_cars, data_home, capsys):
    _, b = two_cars
    (b / "profile.md").unlink()
    hw = plug(BUS["J1850 VPW"]())
    before = snapshot(data_home / "vehicles")
    got = run(capsys, *argv, code=ExitCode.USAGE)
    assert got["error"] == "no_vehicle" and "--vehicle <name>" in got["fix"] and END in got["cause"]
    asked = {c for c in hw.log if not c.startswith(("AT", "ST"))}
    assert asked <= {"0100", "0902", "3C01", "3C02", "3C03"}, "only the VIN was asked for"
    assert snapshot(data_home / "vehicles") == before and held(data_home) == []


def test_active_test_goes_to_the_car_plugged_in(plug, two_cars, monkeypatch, capsys):
    """The profile comes from the VIN's car: the default car's has no such test."""
    a, b = two_cars
    seen = []
    made = {a: (None, "none"), b: (TEST_PROFILE, "made up")}
    monkeypatch.setattr("autodiag.commands.active_test.makes.for_vehicle", lambda d: made[d])
    result = {"test": "sweep", "seconds": 1, "times_sent": 1, "module": "X", "adapter_restored": True}
    result.update(restore_problems=[], confirmed=True, os_id="1")
    monkeypatch.setattr(active_test, "run", lambda e, profile, test, **k: seen.append((profile, test.name)) or result)
    plug(BUS["J1850 VPW"]())
    monkeypatch.setattr(sys, "stdin", Tty())
    monkeypatch.setattr(sys, "stderr", Tty())
    before = snapshot(a)
    assert main(["active-test", "run", "sweep"]) == 0
    assert seen == [(TEST_PROFILE, "sweep")] and snapshot(a) == before


def test_active_test_not_sure_which_car(plug, two_cars, monkeypatch):
    (two_cars[1] / "profile.md").unlink()
    ran = []
    monkeypatch.setattr(active_test, "run", lambda *a, **k: ran.append(1))
    hw = plug(BUS["J1850 VPW"]())
    err = Tty()
    monkeypatch.setattr(sys, "stdin", Tty("\n"))
    monkeypatch.setattr(sys, "stderr", err)
    assert main(["active-test", "run", "sweep"]) == ExitCode.USAGE
    assert "Which car is it" in err.getvalue() and "did nothing" in err.getvalue()
    monkeypatch.setattr(sys, "stdin", Tty("\n", tty=False))
    opened = len(hw.ports)
    assert main(["active-test", "run", "sweep"]) == ExitCode.GUARD and len(hw.ports) == opened
    assert ran == []


@pytest.mark.parametrize("argv", [("live", "0.2"), ("probe",), ("raw", "0100"), ("car", "which")])
def test_the_commands_that_save_nothing_touch_no_car(argv, plug, two_cars, data_home, capsys):
    plug(can())
    before = snapshot(data_home / "vehicles")
    run(capsys, *argv)
    assert snapshot(data_home / "vehicles") == before and held(data_home) == []


# --------------------------------------------------------------------------------------- the table in D3, per command
A, B, C = "car-a", "car-b", "car-c"
D3 = {
    # name: (A's profile, B's profile, does the car give a VIN, typed, the car or None, why it is held)
    "match, the same car typed": (END, OTHER_ENDING, True, A, A, None),
    "unknown, a car with no VIN typed": (None, OTHER_ENDING, True, A, A, None),
    "several, one of them typed": (END, END, True, B, B, None),
    "several, another typed": (END, END, True, C, None, "not_among"),
    "several, nothing typed": (END, END, True, None, None, "several"),
    "no VIN, a car typed": (END, OTHER_ENDING, False, A, A, None),
    "no VIN, nothing typed": (END, OTHER_ENDING, False, None, None, "no_vin"),
    "another car's VIN, a car with no VIN typed": (None, END, True, A, None, "other_car"),
}


@pytest.mark.parametrize("name", SAVES)
@pytest.mark.parametrize("row", D3)
def test_which_car_a_result_is_saved_under(row, name, plug, data_home, capsys):
    a, b, gives, typed, where, why = D3[row]
    save(data_home, A, profile=a)
    save(data_home, B, profile=b)
    save(data_home, C)
    plug(can(VIN if gives else None))
    before = snapshot(data_home / "vehicles")
    got = run(capsys, *SAVES[name][0], *(("--vehicle", typed) if typed else ()))
    assert got["car"] == where
    if where:
        assert got["car_question"] is None and held(data_home) == []
        assert all(f"/vehicles/{where}/" in f for f in got["files"])
        ending = (data_home / "vehicles" / where / "profile.md").read_text(encoding="utf-8")
        assert END in ending
    else:
        assert got["car_question"]["why"] == why and len(held(data_home)) == 1
        assert snapshot(data_home / "vehicles") == before


# "unknown, a car with another VIN typed" and "match, a car with another VIN typed"
@pytest.mark.parametrize("name", SAVES)
@pytest.mark.parametrize("other", ["222222", END])
def test_a_typed_car_with_another_vin(name, other, plug, data_home, capsys):
    save(data_home, A, profile=OTHER_ENDING)
    save(data_home, B, profile=other)
    plug(can())
    before = snapshot(data_home / "vehicles")
    refused = name == "scan"  # `scan` keeps the refusal it had
    got = run(capsys, *SAVES[name][0], "--vehicle", A, code=ExitCode.GUARD if refused else 0)
    assert snapshot(data_home / "vehicles") == before
    if refused:
        assert got["error"] == "vin_mismatch" and held(data_home) == []
    else:
        assert got["car"] is None and got["car_question"]["why"] == ("other_car" if other == END else "other_vin")


@pytest.mark.parametrize("name", SAVES)
def test_an_advertised_vin_never_holds_a_typed_cars_result(name, plug, data_home, capsys):
    save(data_home, "lot-car", card=OTHER_VIN, card_source="listing", listing=True)
    plug(can())
    got = run(capsys, *SAVES[name][0], "--vehicle", "lot-car")
    assert got["car"] == "lot-car" and all("/listings/lot-car/" in f for f in got["files"])


def test_two_in_one_minute_get_two_names_and_file_side_by_side(plug, data_home, capsys, monkeypatch):
    save(data_home, A, profile=OTHER_ENDING)
    plug(can())
    now = for_car.dt.datetime(2099, 1, 2, 7, 30)

    class Fixed(for_car.dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    monkeypatch.setattr(for_car.dt, "datetime", Fixed)
    for _ in range(2):
        run(capsys, "scan")
    assert held(data_home) == ["2099-01-02_0730_scan", "2099-01-02_0730_scan_2"]
    save(data_home, B)
    run(capsys, "car", "file", B, "2099-01-02_0730_scan")  # the second is of the same unknown car: it goes along
    scans = {p.name for p in (data_home / "vehicles" / B / "scans").iterdir()}
    assert scans == {f"scan_2099-01-02_0730{n}.{x}" for n in ("", "_2") for x in ("md", "json")}


def test_a_filed_scan_can_be_moved_to_another_car(plug, data_home, capsys):
    save(data_home, A)
    save(data_home, B)
    plug(can())
    got = run(capsys, "scan")
    drive = got["car_question"]["drive"]
    run(capsys, "car", "file", A, drive)
    moved = run(capsys, "car", "file", B, drive, "--from", A)
    names = {f.rsplit("/", 1)[1] for f in got["files"]}
    assert names <= {f.rsplit("/", 1)[1] for f in moved["files"]}
    assert {p.name for p in (data_home / "vehicles" / B / "scans").iterdir()} == names
    assert not list((data_home / "vehicles" / A / "scans").iterdir())
    assert facts_of(data_home / "vehicles" / B / "logs" / f"{drive}.csv")["car"] == B


# ------------------------------------------------------------------------------------------------ asking at a terminal
class Tty(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.mark.parametrize("name", SAVES)
def test_at_a_terminal_it_asks_at_the_end_and_files_the_answer(name, plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    save(data_home, B)
    plug(can())
    err = Tty()
    monkeypatch.setattr(sys, "stdin", Tty("9\n2\n"))  # a number that isn't there, then car-b
    monkeypatch.setattr(sys, "stderr", err)
    assert main([*SAVES[name][0]]) == 0
    out = capsys.readouterr().out
    assert "1. car-a" in err.getvalue() and "isn't an answer" in err.getvalue()
    assert "Filed " in out and "under car-b" in out
    assert all("for now" in ln for ln in out.splitlines() if "/unfiled/" in ln)
    assert held(data_home) == []


@pytest.mark.parametrize("typed", ["\n", ""])
def test_enter_means_later(typed, plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    plug(can())
    monkeypatch.setattr(sys, "stdin", Tty(typed))
    monkeypatch.setattr(sys, "stderr", Tty())
    assert main(["scan"]) == 0
    (folder,) = held(data_home)
    assert f"autodiag car file <name> {folder}" in capsys.readouterr().out


class NeverRead(Tty):
    def readline(self, *a):
        raise AssertionError("--json waited for an answer")

    read = readline


@pytest.mark.parametrize("argv", [*(a for a, _, _ in SAVES.values()), ("clear", "--yes"), ("module", "read")])
def test_json_never_waits_for_an_answer(argv, plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    plug(can())
    monkeypatch.setattr(sys, "stdin", NeverRead())
    monkeypatch.setattr(sys, "stderr", Tty())
    code = main([*argv, "--json"])
    assert code == (ExitCode.USAGE if argv[0] in ("clear", "module") else 0)
    json.loads(capsys.readouterr().out)


def test_module_asks_first_and_takes_the_make_from_the_answer(plug, data_home, capsys, monkeypatch):
    """Two saved cars have this VIN; the one picked has the profile the read needs."""
    save(data_home, A, profile=END)
    b = save(data_home, B, profile=END)
    with open(b / "profile.md", "a", encoding="utf-8") as f:
        f.write("- Make: Chevrolet\n")
    plug(BUS["J1850 VPW"]())
    err = Tty()
    monkeypatch.setattr(sys, "stdin", Tty("car-b\n"))
    monkeypatch.setattr(sys, "stderr", err)
    assert main(["module", "read", "1940"]) == 0
    assert "PCM 1940" in capsys.readouterr().out and list((b / "scans").iterdir())
    assert not list((data_home / "vehicles" / A / "scans").iterdir())


@pytest.mark.parametrize("argv", [("clear", "--yes"), ("module", "read")])
def test_clear_and_module_stay_off_listings(argv, plug, data_home, capsys):
    d = save(data_home, "lot-car", profile=END, listing=True)
    hw = plug(BUS["J1850 VPW"]())
    before = snapshot(d)
    got = run(capsys, *argv, code=ExitCode.DATA)
    assert "a listing" in got["cause"] and snapshot(d) == before and "04" not in hw.log


@pytest.mark.parametrize("argv", [("clear", "--yes"), ("module", "read")])
def test_a_car_that_does_not_answer_is_said_as_that(argv, plug, data_home, capsys):
    save(data_home, A)
    plug(can(), key=False)
    assert run(capsys, *argv, code=ExitCode.ADAPTER)["error"] == "no_ecu"


# ------------------------------------------------------------------------------------------------- stopped partway
@pytest.mark.parametrize("at", ["0902", "0904", "03"])
def test_a_scan_that_stops_is_kept_and_says_how_to_answer(at, plug, data_home, capsys):
    save(data_home, A)
    hw = plug(can())
    answer = hw.hook

    def gone(c):
        if c == at:
            raise OSError("gone")
        return answer(c)

    hw.hook = gone
    got = run(capsys, "scan", code=ExitCode.ADAPTER)
    (folder,) = held(data_home)
    assert f"autodiag car file <name> {folder}" in got["cause"]
    assert list((data_home / "unfiled" / folder / "scans").glob("scan_*.json"))
    hw.hook = answer
    run(capsys, "car", "file", A, folder)
    assert len(list((data_home / "vehicles" / A / "scans").iterdir())) == 2


def test_ctrl_c_keeps_what_was_read(plug, data_home, capsys):
    save(data_home, A)
    hw = plug(can())
    answer = hw.hook

    def stop(c):
        if c == "03":
            raise KeyboardInterrupt
        return answer(c)

    hw.hook = stop
    assert main(["scan"]) == 130
    (folder,) = held(data_home)
    assert f"autodiag car file <name> {folder}" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["scan", "log", "leak-hunt"])
def test_a_command_that_saved_nothing_leaves_nothing(name, plug, data_home, capsys):
    save(data_home, A)
    plug(can(), key=False)
    run(capsys, *SAVES[name][0], code=ExitCode.ADAPTER)
    assert held(data_home) == []


@pytest.mark.parametrize("name", ["log", "leak-hunt", "charging", "cat-temp"])
@pytest.mark.parametrize("typed", [(), ("--vehicle", A)])
def test_an_adapter_that_cannot_be_put_back_after_the_vin_stops_nothing(
    typed, name, plug, data_home, capsys, monkeypatch
):
    """These ran before they read the VIN, so a VIN read that goes wrong must not stop them."""
    save(data_home, A, profile=END)
    plug(can())

    def no(e):
        raise AdapterError("adapter_setup_failed", "It didn't confirm.", "Unplug it.")

    real = which_car.read_vin
    monkeypatch.setattr(which_car, "read_vin", lambda *a, **k: dataclasses.replace(real(*a, **k), restored=False))
    monkeypatch.setattr(session, "known_state", no)
    assert run(capsys, *SAVES[name][0], *typed)["car"] == A


def test_the_real_cause_is_said_when_the_folder_cannot_be_made(plug, data_home, capsys, monkeypatch):
    plug(can())

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(unfiled, "create", full)
    assert main(["scan"]) != 0
    err = capsys.readouterr().err
    assert "No space left on device" in err and "TypeError" not in err


def test_a_scan_cut_off_before_it_was_done_can_still_be_moved(plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    save(data_home, B)
    plug(can())
    with monkeypatch.context() as m:
        m.setattr(
            for_car.ForCar, "finish", lambda self: unfiled.Outcome("x", "held", held=unfiled.waiting(data_home)[0])
        )
        run(capsys, "scan")
    (folder,) = held(data_home)
    run(capsys, "car", "file", A, folder)
    run(capsys, "car", "file", B, folder, "--from", A)
    assert len(list((data_home / "vehicles" / B / "scans").iterdir())) == 2
    assert not list((data_home / "vehicles" / A / "scans").iterdir())


def test_car_file_says_when_a_held_log_still_runs(data_home, capsys):
    save(data_home, A)
    log = held_log(data_home, "charging")
    folder = log.parent.parent
    with unfiled.using(folder):
        assert main(["car", "file"]) == 0
        assert f"{folder.name} (1 rows), still running" in capsys.readouterr().out
        assert run(capsys, "car", "file", A, folder.name)["saved"] == [folder.name] and log.is_file()
    assert run(capsys, "car", "file")["filed"][0]["car"] == A
    assert main(["car", "file"]) == 0 and "still running" not in capsys.readouterr().out


def test_a_log_with_no_rows_asks_nothing(plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    plug(can())
    from autodiag.capture import leak_hunt

    def nothing(path):
        path.write_text("t_s,rpm\n", encoding="utf-8")
        return path, 0

    monkeypatch.setattr(leak_hunt, "run", lambda e, vdir, minutes, place, opened: (*nothing(place()[1]), []))
    got = run(capsys, "leak-hunt", "0.001")
    assert (got["car_question"], got["log"], got["files"]) == (None, None, []) and held(data_home) == []
    monkeypatch.setattr(charging_log, "run", lambda e, vdir, secs, out: nothing(out))
    got = run(capsys, "charging", "log", "0.1")
    assert (got["car_question"], got["details"]["log"], got["files"]) == (None, None, []) and held(data_home) == []


@pytest.mark.parametrize("name", ["log", "charging"])
def test_a_kill_ends_a_log_without_a_question(name, plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    hw = plug(can())
    answer, rows = hw.hook, []

    def kill(c):
        if held(data_home) and c.startswith("01"):
            rows.append(c)
            if len(rows) == 12:
                os.kill(os.getpid(), signal.SIGTERM)
        return answer(c)

    hw.hook = kill
    monkeypatch.setattr(sys, "stdin", NeverRead())
    monkeypatch.setattr(sys, "stderr", Tty())
    argv = [*SAVES[name][0]]
    argv[-1] = "20"  # seconds: it ends long before that
    assert main(argv) == 0
    (folder,) = held(data_home)
    assert f"autodiag car file <name> {folder}" in capsys.readouterr().out


@pytest.mark.parametrize("typed", ["\n", "car-a\n", "car-b\n"])
def test_another_command_files_it_while_the_question_is_open(typed, plug, data_home, capsys, monkeypatch):
    a, b = save(data_home, A), save(data_home, B)
    plug(can())

    class Slow(Tty):
        def readline(self, *args):
            (folder,) = held(data_home)
            unfiled.answer(data_home, folder, b)
            return super().readline(*args)

    monkeypatch.setattr(sys, "stdin", Slow(typed))
    monkeypatch.setattr(sys, "stderr", Tty())
    assert main(["scan"]) == 0
    out = capsys.readouterr().out
    assert "under car-b" in out and "waits in" not in out and "any more" not in out
    assert ("--from car-b" in out) == (typed == "car-a\n")
    assert len(list((b / "scans").iterdir())) == 2 and not list((a / "scans").glob("*"))


def test_a_drive_start_never_removes_the_folder_just_made(plug, data_home, capsys, monkeypatch):
    """`drive start` holds the filing lock while it removes empty folders, so the folder is made and taken under it."""
    save(data_home, A)
    plug(can())
    real, seen = unfiled.create, []

    def create(*a, **k):
        lock = unfiled.PortLock(data_home / "unfiled" / unfiled.LOCK)
        with pytest.raises(AdapterError):
            lock.acquire()
        seen.append(1)
        return real(*a, **k)

    monkeypatch.setattr(unfiled, "create", create)
    run(capsys, "scan")
    assert seen == [1]


def test_it_says_once_that_it_is_not_sure(plug, data_home, capsys):
    save(data_home, A)
    plug(can())
    assert main(["log", "warm_idle", "0.2"]) == 0
    assert capsys.readouterr().out.count("It isn't sure which car this is") == 1


def test_log_out_writes_exactly_there(plug, data_home, capsys, tmp_path):
    save(data_home, A)
    plug(can())
    path = tmp_path / "mine.csv"
    got = run(capsys, "log", "warm_idle", "0.2", "--out", str(path))
    assert got["log"] == str(path) and path.is_file() and held(data_home) == []
    assert (got["car"], got["car_question"]) == (None, None)


# ------------------------------------------------------------------------------------------- charging, guide and cue
@pytest.mark.parametrize("typed", [None, A])
def test_charging_with_the_key_off_reads_the_vin_again_at_the_end(typed, plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    save(data_home, B, profile=END)
    hw = plug(can(), key=False)

    def on(c):
        if c == "ATRV":  # the log runs: the key goes on
            hw.key = True
        return pids(c, hw.ports[-1].headers) if hw.key else None

    hw.hook = on
    got = run(capsys, "charging", "log", "0.2", *(("--vehicle", typed) if typed else ()))
    if typed:  # the car is B, not the one typed
        assert got["car"] is None and got["car_question"]["why"] == "other_car"
    else:
        assert got["car"] == B and held(data_home) == []
        assert f"/vehicles/{B}/logs/" in got["details"]["log"] and got["details"]["log"] == got["files"][0]


def test_charging_without_a_vin_at_all(plug, data_home, capsys):
    save(data_home, A)
    plug(can(), key=False)
    assert run(capsys, "charging", "log", "0.2", "--vehicle", A)["car"] == A
    assert run(capsys, "charging", "log", "0.2")["car_question"]["why"] == "no_vin"


def held_log(home, what, row="1,07:30:00,900"):
    folder = unfiled.create(home, for_car.dt.datetime(2099, 1, 2, 7, 30), None, what, for_car.log_file)
    log = folder / for_car.log_file(folder.name)
    log.write_text(f"t_s,wall,rpm\n{row}\n", encoding="utf-8")
    return log


@pytest.mark.parametrize("typed", [None, B])
def test_the_guide_follows_a_held_log_and_its_marks_go_with_it(typed, two_cars, data_home, capsys, monkeypatch):
    log = held_log(data_home, "charging")
    monkeypatch.setattr(charging_mod, "GUIDE", [("rest", "One.", {}), ("idle", "Two.", {}), ("end", "Three.", {})])
    moved = []

    def cue(text):
        if text == "Two.":  # the log ends and its car is known: it is filed while the guide still runs
            moved.append(unfiled.answer(data_home, log.stem, data_home / "vehicles" / B)[0].state)

    monkeypatch.setattr("autodiag.cue.cue", cue)
    before = snapshot(data_home / "vehicles" / A)
    got = run(capsys, "charging", "guide", *(("--vehicle", typed) if typed else ()))
    assert moved == ["filed"]
    marks = data_home / "vehicles" / B / "logs" / f"{log.stem}_marks.txt"
    assert [ln.split()[0] for ln in marks.read_text(encoding="utf-8").splitlines()] == ["rest", "idle", "end"]
    assert got["files"] == [str(marks)] and snapshot(data_home / "vehicles" / A) == before


@pytest.mark.parametrize("typed", [(), ("--vehicle", A)])
def test_cue_when_finds_a_held_log(typed, two_cars, data_home, capsys):
    held_log(data_home, "warm_idle")
    argv = ("cue", "Go", "--when", "logs/*warm_idle*.csv", "--until", "rpm>=400", "--timeout", "2", "--poll", "0.01")
    assert [c["text"] for c in run(capsys, *argv, *typed)["cues"]] == ["Go"]


def test_cue_when_does_not_look_only_in_the_default_car(two_cars, capsys):
    (two_cars[1] / "logs").mkdir()
    (two_cars[1] / "logs" / "x_warm_idle.csv").write_text("t_s,rpm\n1,900\n", encoding="utf-8")
    run(capsys, "cue", "Go", "--when", "logs/*warm_idle*.csv", "--timeout", "2", "--poll", "0.01")


# --------------------------------------------------------------------- saved files: the setting counts, and is named
@pytest.mark.parametrize("argv", [("report",), ("maintenance", "show"), ("module", "info"), ("active-test", "list")])
def test_a_command_on_saved_files_says_which_car_the_setting_gave(argv, two_cars, capsys):
    assert run(capsys, *argv)["default_vehicle"] == A
    assert "default_vehicle" not in run(capsys, *argv, "--vehicle", B)
    assert main([*argv]) == 0
    assert "Car: car-a (the default vehicle; --vehicle names another)." in capsys.readouterr().err
    assert main([*argv, "--vehicle", B]) == 0
    assert "default vehicle" not in capsys.readouterr().err


def test_go_plan_has_no_car_from_the_setting(two_cars, capsys):
    assert run(capsys, "go", "continue", "--plan")["vehicle"] is None
    assert run(capsys, "go", "continue", "--plan", "--vehicle", B)["vehicle"] == B


def test_no_car_command_reads_the_setting():
    """The one function that gives them their car takes only what was typed."""
    import inspect

    assert "config" not in inspect.getsource(_which) and "config" not in inspect.getsource(for_car)


# ------------------------------------------------------------------------------- a mark goes with its leak hunt's log
def car_log(car, name, row="1,07:30:00,900"):
    log = car / "logs" / f"{name}.csv"
    log.parent.mkdir(exist_ok=True)
    log.write_text(f"t_s,wall,rpm\n{row}\n", encoding="utf-8")
    return log


def mark(capsys, *argv, code=0):
    return run(capsys, "lean", "mark", "intake front", "--at", "12:00:01", *argv, code=code)


def lines_of(got):
    (path,) = got["files"]
    return open(path, encoding="utf-8").read().splitlines()


@pytest.mark.parametrize("name", ["leak-hunt", "spray"])
def test_a_mark_during_a_held_hunt_is_filed_with_its_log(name, plug, two_cars, data_home, capsys, monkeypatch):
    a, b = two_cars
    (b / "profile.md").unlink()
    plug(can())
    marked = []
    real = hunts.started

    def started(home, log):  # what the user types in another terminal while it runs
        real(home, log)
        (d,) = held(home)
        assert unfiled.in_use(unfiled.get(home.absolute(), d))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            assert main(["lean", "mark", "intake front", "--at", "12:00:01", "--json"]) == 0
        marked.append(json.loads(out.getvalue()))

    monkeypatch.setattr(hunts, "started", started)
    argv = ("leak-hunt", "0.003") if name == "leak-hunt" else ("log", "spray_hunt", "0.2")
    before = snapshot(a)
    got = run(capsys, *argv)
    (m,) = marked
    log = got["log"]
    assert m["details"] == {"label": "intake front", "log": log, "car": None}
    (folder,) = held(data_home)
    filed = run(capsys, "car", "file", "car-b", folder)
    marks = b / "logs" / f"{folder}_marks.txt"
    assert marks.read_text(encoding="utf-8") == "12:00:01 intake front\n" and str(marks) in filed["files"]
    assert held(data_home) == [] and snapshot(a) == before
    # the last hunt, now under its car; then moved to another one
    again = mark(capsys)
    assert again["details"]["car"] == "car-b" and again["files"] == [str(marks)] and len(lines_of(again)) == 2
    run(capsys, "car", "file", "car-a", folder, "--from", "car-b")
    assert not marks.exists()
    moved = mark(capsys)
    assert moved["details"]["car"] == "car-a" and len(lines_of(moved)) == 3


def test_a_mark_goes_to_the_running_hunt_under_its_car(plug, two_cars, capsys):
    a, b = two_cars
    plug(can())
    log = run(capsys, "leak-hunt", "0.003")["log"]
    before = snapshot(a)
    got = mark(capsys)
    assert got["details"]["log"] == log and got["files"] == [log.replace(".csv", "_marks.txt")]
    assert snapshot(a) == before
    assert main(["lean", "mark", "x"]) == 0
    out = capsys.readouterr()
    assert f"Log: {log}" in out.out + out.err and "Car: car-b" in out.out + out.err


def test_the_last_hunt_is_the_last_one_started_whatever_the_clock_said(two_cars, data_home, capsys):
    a, b = two_cars
    first, last = car_log(a, "2099-05-05_0800_leak_hunt"), car_log(b, "2001-01-01_0000_leak_hunt")
    os.utime(last, (1000, 1000))
    for log in (first, last):
        hunts.started(data_home, log)
    assert mark(capsys)["details"]["log"] == str(last)
    assert mark(capsys, "--vehicle", "car-a")["details"]["log"] == str(first)
    assert mark(capsys, "--log", first.name)["details"]["log"] == str(first)
    last.unlink()
    assert mark(capsys)["details"]["log"] == str(first)


def test_hunts_nobody_noted_are_asked_about(two_cars, data_home, capsys):
    a, b = two_cars
    before = snapshot(data_home / "vehicles")
    assert mark(capsys, code=4)["error"] == "no_leak_hunt"  # the default car is never the answer
    one = car_log(b, "2099-01-02_0730_leak_hunt")
    assert mark(capsys)["details"]["log"] == str(one)
    two = car_log(a, "2099-01-02_spray_hunt")
    got = mark(capsys, code=4)
    assert got["error"] == "which_leak_hunt" and str(one) in got["fix"] and str(two) in got["fix"]
    assert "--at 12:00:01 --log" in got["fix"]
    assert mark(capsys, "--log", str(two))["details"]["car"] == "car-a"
    assert before.items() <= snapshot(data_home / "vehicles").items()


def test_a_typed_car_wins_over_a_hunt_of_another(two_cars, data_home, capsys):
    a, b = two_cars
    hunts.started(data_home, car_log(b, "2099-01-02_0730_leak_hunt"))
    got = mark(capsys, "--vehicle", "car-a")
    assert (got["details"]["log"], got["details"]["car"]) == (None, "car-a")
    assert got["files"][0].startswith(str(a / "logs")) and got["files"][0].endswith("_marks.txt")


def test_a_held_hunt_that_may_be_the_typed_car_takes_the_mark(two_cars, data_home, capsys):
    log = held_log(data_home, "leak_hunt")
    hunts.started(data_home, log)
    got = mark(capsys, "--vehicle", "car-b")  # it gave no VIN
    assert (got["details"]["log"], got["details"]["car"]) == (str(log), None)


def test_a_log_reads_its_own_marks_and_the_days_but_not_another_logs(two_cars):
    logs = two_cars[1] / "logs"
    one, two = (car_log(two_cars[1], f"2099-01-02_{n}") for n in ("0730_leak_hunt", "0800_leak_hunt"))
    for n in ("0730_leak_hunt", "0800_leak_hunt", "spray", "press_test"):
        (logs / f"2099-01-02_{n}_marks.txt").write_text("07:30:01 x\n", encoding="utf-8")
    names = [p.name.removeprefix("2099-01-02_") for p in lean_check.default_marks(one)]
    assert names == ["0730_leak_hunt_marks.txt", "press_test_marks.txt", "spray_marks.txt"]
    assert two.stem + "_marks.txt" in [p.name for p in lean_check.default_marks(two)]


# ------------------------------------------------------------------------------------------------ the last review round
@pytest.mark.parametrize("typed", [(), ("--vehicle", A)])
@pytest.mark.parametrize("again", ["", "car-c\n"])
def test_the_adapter_moved_while_clear_asks(again, typed, plug, data_home, capsys, monkeypatch):
    """The answer was about the car that was plugged in then: it is asked again, and Enter stops."""
    a, c = save(data_home, A), save(data_home, "car-c")
    b = save(data_home, B, profile=END) if typed else save(data_home, B)
    car = BUS["J1850 VPW"]()
    car["replies"].update({"0101": {"10": "41 01 00 07 E5 00"}, "010C": {"10": "41 0C 00 00"}, "04": {"10": "44"}})
    hw = plug(car)
    hw.hook = lambda c: ["12.4V"] if c == "ATRV" else None
    real, asked = _which.ask_car, []

    def ask(*args, **kw):
        asked.append(args[1])
        got = real(*args, **kw)
        car["replies"]["0902"] = "NO DATA"
        for block in ("3C01", "3C02", "3C03"):
            car["modules"]["10"].pop(block, None)
        return got

    monkeypatch.setattr(_which, "ask_car", ask)
    monkeypatch.setattr(sys, "stdin", Tty(f"car-b\n{again}"))
    monkeypatch.setattr(sys, "stderr", Tty())
    code = main(["clear", "--yes", *typed])
    assert [q["why"] for q in asked] == ["other_car" if typed else "which_or_new", "no_vin"]
    assert not list((b / "scans").iterdir())
    assert not list((a / "scans").iterdir()) and END not in snapshot(a).get("profile.md", b"").decode()
    if not again:
        assert code == ExitCode.USAGE and "04" not in hw.log and not list((c / "scans").iterdir())
    else:
        assert code == 0 and list((c / "scans").iterdir())


def test_the_picked_cars_folder_goes_away_while_clear_asks(plug, data_home, capsys, monkeypatch):
    a = save(data_home, A)
    save(data_home, B)
    hw = plug(BUS["J1850 VPW"]())
    real = _which.ask_car

    def ask(*args, **kw):
        got = real(*args, **kw)
        if a.exists():
            a.rename(data_home / "gone")
        return got

    err = Tty()
    monkeypatch.setattr(_which, "ask_car", ask)
    monkeypatch.setattr(sys, "stdin", Tty("car-a\n\n"))
    monkeypatch.setattr(sys, "stderr", err)
    assert main(["clear", "--yes"]) == ExitCode.USAGE
    assert "isn't there any more" in err.getvalue() and "04" not in hw.log


def test_an_advertised_vin_never_outweighs_the_typed_cars_own_ending(data_home):
    advertised = VIN[:3] + ("A" if VIN[3] != "A" else "C") + VIN[4:]
    advertised = next(v for c in "0123456789X" if vin_check.whole_vin(v := advertised[:8] + c + advertised[9:]))
    mine = save(data_home, A, profile=END, card=advertised)
    facts = {**unfiled.facts_of(data_home, VIN), "typed": f"vehicles/{A}"}
    assert unfiled.decide(data_home, facts).folder == mine


def test_an_answer_that_files_a_waiting_drive_finishes_its_notes(plug, data_home, capsys, monkeypatch):
    save(data_home, A)
    drive = made_up_drive(data_home, vin="unknown", vin_ending=END)
    (drive / "logs" / f"{drive.name}_memo_notes.csv").write_text("made up", encoding="utf-8")
    done = []
    monkeypatch.setattr(_which.notes, "finish", lambda car, name, files: done.append((car.name, name)) or "Not made.")
    plug(can())
    monkeypatch.setattr(sys, "stdin", Tty("car-a\n"))
    monkeypatch.setattr(sys, "stderr", Tty())
    assert main(["scan"]) == 0
    assert done == [(A, drive.name)] and "Not made." in capsys.readouterr().out and held(data_home) == []


def test_a_mark_goes_to_a_running_hunt_whose_car_stopped_answering(two_cars, data_home, capsys):
    b = two_cars[1]
    hunts.started(data_home, car_log(b, "2099-01-01_0730_leak_hunt"))
    log = held_log(data_home, "leak_hunt")
    unfiled.car_json(log).write_text(
        json.dumps({"vin": "match", "vin_ending": END, "cars": [f"vehicles/{B}"], "unsure": "lost"}), encoding="utf-8"
    )
    hunts.started(data_home, log)
    assert mark(capsys, "--vehicle", B)["details"]["log"] == str(log)


def test_a_mark_stays_out_of_a_hunt_started_for_another_car(data_home, capsys):
    """That hunt's car stopped answering, and its VIN names no saved car."""
    save(data_home, A)
    own = car_log(save(data_home, B), "2099-01-01_0730_leak_hunt")
    hunts.started(data_home, own)
    log = held_log(data_home, "leak_hunt")
    facts = {"vin": "unknown", "vin_ending": END, "cars": [], "unsure": "lost", "typed": f"vehicles/{A}"}
    unfiled.car_json(log).write_text(json.dumps(facts), encoding="utf-8")
    hunts.started(data_home, log)
    assert mark(capsys, "--vehicle", B)["details"]["log"] == str(own)


def test_the_record_of_hunts_waits_for_a_command_that_files(two_cars, data_home, monkeypatch, capsys):
    monkeypatch.setattr(unfiled, "LOCK_WAIT_S", 0.2)
    log = car_log(two_cars[1], "2099-01-01_0730_leak_hunt")
    hunts.started(data_home, log)
    with unfiled.filing_lock(data_home):
        got = mark(capsys, code=ExitCode.DATA)
    assert got["error"] == "busy" and "--at 12:00:01" in got["fix"]


def test_moving_a_log_named_spray_leaves_the_days_marks(two_cars, data_home, capsys):
    a, b = two_cars
    day = mark(capsys, "--vehicle", B)["files"][0]
    name = f"{os.path.basename(day)[:10]}_spray"
    car_log(b, name)
    run(capsys, "car", "file", A, name, "--from", B)
    assert os.path.isfile(day) and (a / "logs" / f"{name}.csv").is_file()


def test_lean_spray_on_a_named_log_does_not_use_the_default_car(two_cars, data_home, capsys, monkeypatch):
    log = car_log(two_cars[1], "2099-01-01_0730_leak_hunt")
    seen = []
    monkeypatch.setattr("autodiag.commands.lean.run_old", lambda m, argv, **kw: seen.append(argv) or OldRun(0, "x", {}))
    got = run(capsys, "lean", "spray", str(log))
    assert seen == [["spray", str(two_cars[1]), str(log)]] and not got.get("default_vehicle")


def test_a_drive_whose_recording_becomes_text_has_ended(data_home, capsys):
    folder = made_up_drive(data_home, vin="no_vin")
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "x", "stopped": "y", "log": str(log)})
    with unfiled.using(folder):
        assert run(capsys, "brief", "cold-start")["car_question"]["running"] is False
