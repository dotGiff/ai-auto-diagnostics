"""Ticket 55: every drive runs in unfiled/ in the data home and is filed under the car whose VIN the logger read, or
waits until the user says which car it is. The real logger on the fake adapter, on CAN and on a GM Class 2 truck (J1850
VPW), with a fake clock. Every car and VIN is made up and on the allow-list."""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from autodiag import home, vin_check
from autodiag.adapter import session
from autodiag.capture import log as log_mod
from autodiag.cli import main
from autodiag.commands import pi as pi_cmd
from autodiag.contract import UserError
from autodiag.drive import auto, control, gauges, log_car, notes, unfiled
from autodiag.makes import gm
from class2_adapter import Adapter, install
from fake_car import render
from golden_cars import ascii_hex
from test_auto_drive import RUN, Rig, seg
from test_class2_log import pid_truck
from test_which_car import OTHER_ENDING, SAME_ENDING, VIN, can_car, save

END = VIN[-6:]
NOW = dt.datetime(2099, 1, 2, 7, 30)
PIDS = {0x05: [130], 0x0C: [0x1F, 0x40], 0x0D: [40], 0x11: [60]}


def with_check_digit(vin):
    return next(v for d in "0123456789X" if vin_check.vin_check_digit_ok(v := f"{vin[:8]}{d}{vin[9:]}"))


OTHER_VIN = with_check_digit(f"{VIN[:11]}{OTHER_ENDING}")


def can_pids(c, headers):
    """A CAN car's answer to any Mode 01 request, else None."""
    if not re.fullmatch(r"01([0-9A-F]{2})+", c):
        return None
    body = [0x41]
    for p in bytes.fromhex(c[2:]):
        if p in (0x00, 0x20, 0x40):
            body += [p, *sum(1 << (32 - (x - p)) for x in PIDS if p < x <= p + 32).to_bytes(4, "big")]
        elif p in PIDS:
            body += [p, *PIDS[p]]
    return render("6", "7E8", body, headers) if len(body) > 1 else ["NO DATA"]


def can(vin=VIN):
    return can_car(vin)


def class2(vin=VIN):
    car = pid_truck()
    if vin is None:
        car["replies"]["0902"] = "NO DATA"
        return car
    car["replies"]["0902"] = {"10": "7F 09 02 11"}
    for block, part in (("01", vin[:5]), ("02", vin[5:11]), ("03", vin[11:])):
        car["modules"]["10"][f"3C{block}"] = f"7C {block} " + ascii_hex(part)
    return car


BUS = {"CAN": can, "J1850 VPW": class2}


QUICK = {"LATE_WAIT": 0.01, "DRAIN_WAIT": 0.05, "QUIET_WAIT": 0.02, "SYNC_WAIT": 0.1}
WAITS = {name: getattr(session, name) for name in QUICK}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    for name, s in QUICK.items():
        monkeypatch.setattr(session, name, s)


@pytest.fixture
def drive(monkeypatch, data_home):
    """drive(car, typed=None, secs=20, moves=()) runs the logger for one drive in `car` and returns it.

    moves: (from second, car) steps: the adapter is in that car from then on; None: in no car.
    request_s: how long the car takes to answer one request.
    start: `drive start` arguments; the command starts the logger, which runs to its end before it returns."""

    def go(car, typed=None, secs=20, moves=(), enhanced=False, start=None, request_s=0.25):
        clock = Clock()
        monkeypatch.setattr(log_mod, "time", clock)
        hw = install(monkeypatch, Adapter(car, gm.PROFILE, finds=True))
        steps, here, sent = list(moves), [car], []

        def answer(c):
            clock.t += 0 if c.startswith(("AT", "ST")) else request_s
            sent.append((round(clock.t - 1000, 2), c))
            while steps and clock.t - 1000 >= steps[0][0]:
                here[0] = steps.pop(0)[1]
                if here[0]:
                    hw.ports[-1].car = here[0]
            if here[0] is None:
                return None if c.startswith(("AT", "ST")) else ["NO DATA"]
            return can_pids(c, hw.ports[-1].headers) if here[0]["protocol"] == "6" else None

        hw.hook = answer
        if start is None:
            folder = unfiled.create(data_home, NOW, typed)
            log = folder / "logs" / f"{folder.name}.csv"
            argv = ["log", "test_drive_0730", str(secs), "--out", str(log)] + (["--enhanced"] if enhanced else [])
            assert main(argv) == 0
        else:
            done = subprocess.Popen([sys.executable, "-c", ""])
            done.wait()

            def spawn(argv, out_path, cwd, err_path=None):
                if "--out" in argv:
                    assert main([*argv[argv.index("log") :][:2], str(secs), *argv[argv.index("--out") :]]) == 0
                return done.pid

            monkeypatch.setattr(control, "spawn", spawn)
            monkeypatch.setattr(control.time, "sleep", lambda s: None)
            monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
            assert main(["drive", "start", *start]) == 0
            log = Path(control.load(data_home)["log"])
            folder = log.parent.parent
        with open(log, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows
        return SimpleNamespace(name=folder.name, folder=folder, log=log, rows=rows, sent=sent, facts=facts_of(log))

    return go


def facts_of(log):
    return json.loads(unfiled.car_json(log).read_text())


def filed_in(home, name):
    """Where the drive's CSV is, relative to the data home; it must be in one place."""
    found = [p for p in home.rglob(f"{name}.csv")]
    assert len(found) == 1, found
    return found[0].parent.parent.relative_to(home).as_posix()


def snapshot(folder):
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and p.name != unfiled.BUSY_LOCK
    }


def out(capsys, *argv, code=0):
    capsys.readouterr()
    got = main([*argv, "--json"])
    data = json.loads(capsys.readouterr().out)
    assert got == code, data
    return data


# ------------------------------------------------------------------------------------ D3, row by row, on both buses
A, B = "vehicles/car-a", "vehicles/car-b"
D3 = {
    # name: (car A's folder, car B's folder, does the car give a VIN, typed, where the drive ends up, why it is held)
    "match, nothing typed": ({"profile": END}, {}, True, None, A, None),
    "match, the same car typed": ({"profile": END}, {}, True, A, A, None),
    "match, another typed": ({"profile": END}, {}, True, B, None, "other_car"),
    "unknown, a car with no VIN typed": ({}, {"profile": OTHER_ENDING}, True, A, A, None),
    "unknown, a car with another VIN typed": ({"profile": OTHER_ENDING}, {}, True, A, None, "other_vin"),
    "unknown, nothing typed": ({"profile": OTHER_ENDING}, {}, True, None, None, "which_or_new"),
    "several, one of them typed": ({"profile": END}, {"profile": END}, True, B, B, None),
    "several, another typed": ({"profile": END}, {"profile": END}, True, "vehicles/car-c", None, "not_among"),
    "several, nothing typed": ({"profile": END}, {"profile": END}, True, None, None, "several"),
    "no VIN, a car typed": ({"profile": END}, {}, False, A, A, None),
    "no VIN, nothing typed": ({"profile": END}, {}, False, None, None, "no_vin"),
    # a folder whose own files disagree is treated like several cars that fit
    "disagree, that one typed": ({"profile": END, "scans": [OTHER_VIN]}, {}, True, A, A, None),
    "disagree, nothing typed": ({"profile": END, "scans": [OTHER_VIN]}, {}, True, None, None, "several"),
}


@pytest.mark.parametrize("bus", BUS)
@pytest.mark.parametrize("row", D3)
def test_which_car_a_drive_is_filed_under(row, bus, drive, data_home, capsys):
    a, b, gives, typed, where, why = D3[row]
    save(data_home, "car-a", **a)
    save(data_home, "car-b", **b)
    save(data_home, "car-c", profile="222222")
    before = snapshot(data_home / "vehicles")
    d = drive(BUS[bus](VIN if gives else None), typed=data_home / typed if typed else None)
    assert snapshot(data_home / "vehicles") == before, "a running log never touches a car"
    got = unfiled.file_drive(data_home, d.name)
    if where:
        assert got.state == "filed" and filed_in(data_home, d.name) == where and not d.folder.exists()
        facts = facts_of(data_home / where / "logs" / f"{d.name}.csv")
        assert facts["car"] == where.split("/")[1]
        assert facts["known_by"] == ("vin" if row.startswith("match") else "typed")
        saved = vin_check.profile_ending(data_home / where)
        assert saved == (END if gives or a.get("profile") else None)
    else:
        assert got.state == "held" and got.held.verdict.why == why
        assert filed_in(data_home, d.name) == f"unfiled/{d.name}"
        assert snapshot(data_home / "vehicles") == before
        assert facts_of(d.log)["car"] is None
        data = out(capsys, "car", "file")
        assert [w["drive"] for w in data["waiting"]] == [d.name]
        question = data["waiting"][0]["question"]
        assert f"autodiag car file <name> {d.name}" in question
        if gives:
            assert END in question
        if typed:
            assert typed.split("/")[1] in question
        if why == "other_car":
            assert "car-a" in question and "car-b" in question
        if why == "which_or_new":
            assert f"--vin-ending {END}" in question
        # the user's word settles it, whatever the VIN says
        data = out(capsys, "car", "file", "car-b")
        assert data["filed"] == [{"drive": d.name, "car": "car-b", "path": str(data_home / B)}]
        assert filed_in(data_home, d.name) == B and data["waiting"] == []
        assert facts_of(data_home / B / "logs" / f"{d.name}.csv")["known_by"] == "answered"
    for p in data_home.rglob("*"):
        if p.is_file() and "scans" not in p.parts:
            assert VIN not in p.read_text(errors="replace"), f"a whole VIN in {p}"


# ------------------------------------------------------------------------------------------------ the logger (D1)
@pytest.mark.parametrize("bus", BUS)
def test_the_vin_is_read_before_the_first_row(bus, drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(BUS[bus](), secs=90)
    reads = [t for t, c in d.sent if c == "0902"]
    assert len(reads) == 1 and d.facts["car"] == "car-a" and d.facts["vin"] == "match"
    first = next(i for i, (_, c) in enumerate(d.sent) if c == "0902")
    assert not any(re.match(r"010[CD]", c) for _, c in d.sent[:first])


@pytest.mark.parametrize("bus", BUS)
def test_no_vin_at_the_start_is_asked_once_more_after_a_minute(bus, drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(BUS[bus](None), secs=200)
    reads = [t for t, c in d.sent if c == "0902"]
    assert len(reads) == 2 and 58 <= reads[1] - reads[0] <= 75, reads
    assert not any(c.startswith("22") or c.startswith("3C") for t, c in d.sent if t > 5)  # the plain request only


def test_a_car_that_refused_is_not_asked_again(drive):
    car = can(None)
    car["replies"]["0902"] = {"7E8": "7F 09 11"}
    d = drive(car, secs=200)
    assert [c for _, c in d.sent].count("0902") == 1


def test_a_vin_that_comes_on_the_second_try_files_the_drive(drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(can(None), secs=120, moves=[(30, can())])
    assert d.facts["vin"] == "match" and "unsure" not in d.facts
    assert unfiled.file_drive(data_home, d.name).folder.name == "car-a"


@pytest.mark.parametrize("bus", BUS)
def test_the_same_car_after_a_pause_keeps_its_drive(bus, drive, data_home):
    save(data_home, "car-a", profile=END)
    car = BUS[bus]()
    d = drive(car, secs=80, moves=[(30, None), (50, car)])
    assert [c for _, c in d.sent].count("0902") == 2
    assert float(d.rows[-1]["t_s"]) > 70 and d.facts["car"] == "car-a" and "ended" not in d.facts


@pytest.mark.parametrize("bus", BUS)
def test_the_adapter_moved_during_a_log_ends_it_before_the_other_cars_first_row(bus, drive, data_home):
    save(data_home, "car-a", profile=END)
    save(data_home, "car-b", profile=OTHER_VIN[-6:])
    d = drive(BUS[bus](), secs=300, moves=[(30, None), (50, BUS[bus](OTHER_VIN))])
    assert d.facts["ended"] == "other_car" and d.facts["vin_ending"] == END
    assert not any(row["rpm"] for row in d.rows if float(row["t_s"]) > 31)
    second = drive(BUS[bus](OTHER_VIN))
    done = {o.drive: o.folder.name for o in unfiled.sweep(data_home)}
    assert done == {d.name: "car-a", second.name: "car-b"} and d.name != second.name


def test_a_vin_with_the_same_ending_is_still_another_car(drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(can(), secs=300, moves=[(30, None), (50, can(SAME_ENDING))])
    assert d.facts["ended"] == "other_car"


def test_a_vin_that_cannot_be_read_again_leaves_the_drive_to_the_user(drive, data_home, capsys):
    a = save(data_home, "car-a", profile=END)
    d = drive(can(), typed=a, secs=200, moves=[(30, None), (50, can(None))])
    reads = [t for t, c in d.sent if c == "0902"]
    assert len(reads) == 3 and 58 <= reads[2] - reads[1] <= 75  # at the start, after the pause, a minute later
    got = unfiled.file_drive(data_home, d.name)
    assert got.state == "held" and got.held.verdict.why == "lost"
    assert out(capsys, "car", "file", "car-a")["filed"][0]["car"] == "car-a"


def test_a_vin_read_again_a_minute_later_settles_it(drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(can(), secs=200, moves=[(30, None), (50, can(None)), (80, can())])
    assert d.facts["car"] == "car-a" and "unsure" not in d.facts


def test_a_first_vin_after_a_pause_is_not_taken_for_the_whole_drive(drive, data_home):
    a = save(data_home, "car-a", profile=END)
    d = drive(can(None), secs=100, moves=[(20, None), (40, can())])
    assert unfiled.file_drive(data_home, d.name).held.verdict.why == "after_gap"
    d = drive(can(None), typed=a, secs=100, moves=[(20, None), (40, can())])  # the user and the VIN agree
    assert unfiled.file_drive(data_home, d.name).folder == a


def test_a_first_vin_after_a_pause_stays_doubtful_after_a_second_pause(drive, data_home):
    save(data_home, "car-a", profile=END)
    d = drive(can(None), secs=250, moves=[(20, None), (40, can()), (60, None), (80, can(None)), (100, can())])
    assert unfiled.file_drive(data_home, d.name).held.verdict.why == "after_gap"


@pytest.mark.parametrize("request_s", [0.6, 1.5])
def test_a_slow_car_that_answers_every_request_is_not_taken_for_a_pause(drive, data_home, request_s):
    """One PID a request: the first row, with every PID, takes longer than the pause that means a move."""
    save(data_home, "car-a", profile=END)
    d = drive(class2(), secs=120, request_s=request_s)
    assert len(d.rows) >= 10 and [c for _, c in d.sent].count("0902") == 1 and d.facts["car"] == "car-a"


@pytest.mark.parametrize("bus", BUS)
def test_an_adapter_that_never_answers_the_vin_costs_at_most_five_seconds(bus, monkeypatch, drive, data_home):
    """The adapter takes the request and gives no prompt back, ever."""
    for name, s in WAITS.items():  # as shipped
        monkeypatch.setattr(session, name, s)
    car, took, began = BUS[bus](), [], []
    real = log_car.which_car.read_vin

    def timed(e, **kw):
        e.s.silent |= {"0902", "3C01", "3C02", "3C03"}
        t = time.monotonic()
        began.append(t)
        try:
            return real(e, **kw)
        finally:
            took.append(time.monotonic() - t)

    monkeypatch.setattr(log_car.which_car, "read_vin", timed)
    row = log_mod.query
    first_row = []

    def query(e, pids):  # the first one after the VIN read is the first row's
        got = row(e, pids)
        if took and got and not first_row:
            first_row.append(time.monotonic() - began[0])
        return got

    monkeypatch.setattr(log_mod, "query", query)
    d = drive(car, secs=10)
    assert len(d.rows) > 1 and took[0] <= 5.2 and first_row[0] <= 5.5, (took, first_row)
    assert unfiled.file_drive(data_home, d.name).held.verdict.why == "no_vin"


def test_enhanced_needs_to_know_the_car(drive, data_home, capsys):
    drive(can(), enhanced=True)
    assert "it isn't sure which car this is; logging generic OBD-II only" in capsys.readouterr().err
    save(data_home, "car-a", profile=END)
    drive(can(), enhanced=True)
    assert "no make profile for this car" in capsys.readouterr().err  # asked about car-a, not about unfiled/


# ------------------------------------------------------------------------------------------------ the key-on watcher
AT_KEY_ON = ("--trigger", "key_on", "--trigger-at", "2099-01-02 07:30:00")


@pytest.mark.parametrize("bus", BUS)
def test_two_cars_in_one_evening(bus, drive, data_home, monkeypatch, capsys):
    """The adapter goes from car A to car B, which is running already. The settings and an old service's --vehicle name
    car A for both; each drive is under its own car, and B's changes nothing of A's."""
    a = save(data_home, "car-a", profile=END)
    save(data_home, "car-b", profile=OTHER_VIN[-6:])
    (data_home / "config.toml").write_text('[defaults]\nvehicle = "car-a"\n')
    monkeypatch.setenv("AUTODIAG_VEHICLE", "car-a")
    cut = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])  # a power cut left it behind
    first = drive(BUS[bus](), start=(*AT_KEY_ON, "--vehicle", "car-a"))
    assert out(capsys, "drive", "stop")["details"]["car"] == "car-a"
    assert filed_in(data_home, cut.name) == A
    before = snapshot(a)
    second = drive(BUS[bus](OTHER_VIN), start=(*AT_KEY_ON, "--vehicle", "car-a"))
    status = out(capsys, "drive", "status")["details"]
    assert status["log"] == str(second.log) and status["car"] == "car-b" and status["known_by"] == "vin"
    stopped = out(capsys, "drive", "stop")
    assert (stopped["details"]["car"], stopped["details"]["waiting"]) == ("car-b", False)
    assert stopped["details"]["vin_ending"] == OTHER_VIN[-6:]
    assert filed_in(data_home, first.name) == A and filed_in(data_home, second.name) == B
    assert snapshot(a) == before
    assert all(Path(f).exists() for f in stopped["files"])


def test_a_setting_never_answers_for_a_car_that_gives_no_vin(drive, data_home, monkeypatch, capsys):
    a = save(data_home, "car-a", profile=END)
    (data_home / "config.toml").write_text('[defaults]\nvehicle = "car-a"\n')
    monkeypatch.setenv("AUTODIAG_VEHICLE", "car-a")
    before = snapshot(a)
    d = drive(can(None), start=AT_KEY_ON)
    capsys.readouterr()
    assert main(["drive", "stop"]) == 0
    said = capsys.readouterr().out
    assert "The car gave no VIN. Which car is it?" in said and f"autodiag car file <name> {d.name}" in said
    assert snapshot(a) == before and filed_in(data_home, d.name) == f"unfiled/{d.name}"


def test_the_watcher_starts_a_new_drive_when_the_log_ended_in_another_car(drive, data_home, monkeypatch, capsys):
    """The log ended by the VIN isn't a hand stop: the first drive is filed, and the car it is in now, already running,
    gets its own drive without waiting for its engine to go off."""
    save(data_home, "car-a", profile=END)
    d = drive(can(), secs=300, moves=[(30, None), (50, can(OTHER_VIN))], start=AT_KEY_ON)
    dc = auto.DriveControl(data_home)
    monkeypatch.setattr(dc, "_drive", lambda *a: main(["drive", *a]))
    assert dc.other_car() is True
    rig = Rig([seg(10**6, RUN)], drive_running=True)
    rig.manual = False
    rig.other_car = lambda: rig.running and dc.other_car()
    real = rig.stop
    rig.stop = lambda why="": (dc.stop(why), real(why))
    rig.w.state = "driving"
    rig.run_until(120)
    assert len(rig.stops()) == 1 and "another car" in rig.stops()[0][2]
    assert len(rig.starts()) == 1 and rig.starts()[0][1] - rig.stops()[0][1] < 90
    assert dc.other_car() is False and filed_in(data_home, d.name) == A


def test_the_watcher_files_what_a_power_cut_left(data_home):
    save(data_home, "car-a", profile=END)
    done = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    kept = made_up_drive(data_home, "2099-01-02_test_drive_0815", vin="no_vin")
    said = []
    dc = auto.DriveControl(data_home, log=said.append)
    dc.file_ready()
    dc.file_ready()
    assert filed_in(data_home, done.name) == A and kept.exists()
    assert len(said) == 1 and said[0].startswith(f"Filed {done.name} under car-a")


# ------------------------------------------------------------------------------------------------ filing (D2)
def made_up_drive(home, name="2099-01-02_test_drive_0730", typed=None, **facts):
    folder = home / "unfiled" / name
    logs = folder / "logs"
    logs.mkdir(parents=True)
    (logs / f"{name}.csv").write_text("t_s,wall,rpm,speed_kph\n0.0,07:30:00,750,0\n0.5,07:30:00,760,0\n")
    for end, text in {
        "_obd.out": "made up",
        "_watch.txt": "ALERT made up",
        "_watch.err": "",
        ".summary.txt": "MOVING",
        "_start.json": '{"reason": "manual"}',
        "_capture_073001_code.json": '{"done": true}',
    }.items():
        (logs / f"{name}{end}").write_text(text)
    base = {"car": None, "known_by": None, "vin": None, "vin_ending": None, "cars": [], "typed": typed}
    (logs / f"{name}_car.json").write_text(json.dumps({**base, **facts}))
    return folder


class PowerCut(BaseException):
    pass


@pytest.mark.parametrize("how", ["link", "copy"])
@pytest.mark.parametrize("source", ["unfiled", "another car"])
def test_a_power_cut_at_every_step_of_filing(data_home, monkeypatch, how, source):
    """Cut the power before every change to the disk in turn, restart, and look: each file is there once, whole, and
    nothing was replaced."""
    steps = ["link", "unlink", "replace", "rename", "rmdir"]
    real = {n: getattr(os, n) for n in steps}
    count, cut_at = [0], [None]

    def step(name):
        def do(*a, **k):
            if name == "link" and how == "copy":
                raise OSError(1, "Operation not permitted")
            if count[0] == cut_at[0]:
                raise PowerCut
            count[0] += 1
            return real[name](*a, **k)

        return do

    n, cuts = 0, 0
    while True:
        n += 1
        name = f"2099-01-02_test_drive_{n:04d}"
        car = save(data_home, f"car-{n}")
        (car / "logs").mkdir()
        (car / "logs" / f"{name}_2.csv").write_text("another drive's")
        facts = {"vin": "unknown", "vin_ending": END, "typed": f"vehicles/car-{n}"}
        folder = made_up_drive(data_home, name, **facts)
        if source != "unfiled":
            old = save(data_home, f"old-{n}", profile=OTHER_ENDING)
            os.rename(folder / "logs", old / "logs")
            folder.rmdir()
        files = {k: v for k, v in snapshot(old if source != "unfiled" else folder).items() if k.startswith("logs/")}
        count[0], cut_at[0] = 0, cuts
        for s in steps:
            monkeypatch.setattr(os, s, step(s))
        try:
            if source == "unfiled":
                unfiled.file_drive(data_home, name)
            else:
                unfiled.move(data_home, name, old, car)
            finished = True
        except PowerCut:
            finished = False
        for s in steps:
            monkeypatch.setattr(os, s, real[s])
        planned = (folder / "filing.json").exists() or finished or not list(data_home.glob(f"vehicles/old-{n}/logs/*"))
        first = unfiled.sweep(data_home)  # the restart
        assert [o.state for o in first] in ([], ["filed"])
        assert unfiled.sweep(data_home) == []
        if source != "unfiled" and not planned:  # cut before it was written down: nothing was moved
            assert snapshot(old)[f"logs/{name}.csv"] == files[f"logs/{name}.csv"]
        else:
            now = {k: v for k, v in snapshot(car).items() if k.startswith("logs/")}
            assert now.pop(f"logs/{name}_2.csv") == b"another drive's"
            same = {k for k in files if not k.endswith(("_car.json", "_start.json"))}
            assert set(now) == set(files) and {k: now[k] for k in same} == {k: files[k] for k in same}
            moved = facts_of(car / "logs" / f"{name}.csv")
            assert moved["car"] == car.name and moved["vin_ending"] == END
            assert vin_check.profile_ending(car) == END
            assert not folder.exists() and filed_in(data_home, name) == f"vehicles/car-{n}"
        if finished:
            break
        cuts += 1
    assert cuts > 20


def test_a_name_that_is_taken_stops_the_filing_and_says_so(data_home, capsys):
    car = save(data_home, "car-a", profile=END)
    (car / "logs").mkdir()
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=["vehicles/car-a"])
    mine = car / "logs" / f"{folder.name}_watch.txt"
    mine.write_text("mine")
    before = snapshot(folder)
    got = unfiled.file_drive(data_home, folder.name)
    assert got.state == "stuck" and str(mine) in got.problem
    assert snapshot(folder) == before and mine.read_text() == "mine"
    data = out(capsys, "car", "file")
    assert str(mine) in data["waiting"][0]["question"]
    assert out(capsys, "car", "file", "car-a", code=4)["error"] == "not_filed"
    mine.rename(car / "logs" / "kept.txt")
    assert out(capsys, "car", "file")["filed"][0]["car"] == "car-a"


def test_a_new_drive_never_takes_a_name_any_car_or_drive_has(data_home):
    for i, where in enumerate(("vehicles/car-a/logs", "listings/car-b/logs")):
        (data_home / where).mkdir(parents=True)
        (data_home / where / f"2099-01-02_test_drive_0730{'_2' if i else ''}.csv").write_text("x")
    names = [unfiled.create(data_home, NOW, None).name for _ in range(2)]
    assert names == ["2099-01-02_test_drive_0730_3", "2099-01-02_test_drive_0730_4"]


def test_a_start_that_logged_nothing_is_not_asked_about_and_the_next_start_removes_it(data_home, capsys):
    empty = unfiled.create(data_home, NOW, None)
    (empty / "logs" / f"{empty.name}_obd.out").write_text("no adapter")
    spoken = unfiled.create(data_home, NOW, None)
    (spoken / "logs" / f"{spoken.name}_memo.mka").write_bytes(b"x" * 5000)
    assert [w["drive"] for w in out(capsys, "car", "file")["waiting"]] == [spoken.name]
    unfiled.drop_failed(data_home)
    assert not empty.exists() and spoken.exists()


def test_a_power_cut_while_the_first_files_are_written_leaves_nothing_to_ask(data_home, capsys):
    cut = unfiled.create(data_home, NOW, None)
    (cut / "logs" / f".{cut.name}_car.json.tmp").write_text('{"car"')
    assert out(capsys, "car", "file")["waiting"] == []
    unfiled.drop_failed(data_home)
    assert not cut.exists()


def test_a_start_never_removes_the_folder_another_start_is_using(data_home):
    folder = unfiled.create(data_home, NOW, None)
    with unfiled.using(folder):
        unfiled.drop_failed(data_home)
        assert folder.exists()
    unfiled.drop_failed(data_home)
    assert not folder.exists()


def test_the_watcher_never_files_a_drive_while_it_is_being_stopped(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "stop_one", lambda st, k, wait=12: "stopped" if k == "log" else None)
    seen = []
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: seen.append(unfiled.sweep(data_home)))
    details = out(capsys, "drive", "stop")["details"]
    assert [o for s in seen for o in s if o.state == "filed"] == [] and len(seen) == 1
    assert (details["rows"], details["car"], details["waiting"]) == (2, "car-a", False)
    assert filed_in(data_home, folder.name) == A


def test_a_stop_during_filing_waits_and_finds_the_files_where_they_are(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    real, halfway = unfiled._move, threading.Event()

    def slow(old, new):
        real(old, new)
        if not halfway.is_set():
            halfway.set()
            time.sleep(0.5)

    monkeypatch.setattr(unfiled, "_move", slow)
    watcher = threading.Thread(target=unfiled.sweep, args=(data_home,))
    watcher.start()
    assert halfway.wait(5)
    details = out(capsys, "drive", "stop")["details"]
    watcher.join()
    assert (details["rows"], details["car"], details["waiting"]) == (2, "car-a", False)
    assert Path(details["log"]).exists() and control.load(data_home)["log"] == details["log"]


@pytest.mark.parametrize("typed", [(), ("--vehicle", "car-a")])
def test_a_data_home_reached_by_a_symlink(drive, data_home, monkeypatch, capsys, typed):
    link = data_home.parent / "link"
    link.symlink_to(data_home, target_is_directory=True)
    monkeypatch.setenv("AUTODIAG_HOME", str(link))
    save(data_home, "car-a", profile=END)
    d = drive(can(), start=typed)
    assert d.facts["vin"] == "match" and control.child_env()["AUTODIAG_HOME"] == str(link)
    monkeypatch.setenv("AUTODIAG_HOME", str(data_home))  # started by one name of the folder, stopped by the other
    details = out(capsys, "drive", "stop")["details"]
    assert details["car"] == "car-a" and filed_in(data_home, d.name) == A
    assert Path(details["log"]).exists() and Path(control.load(data_home)["log"]).exists()


def test_a_running_drive_is_never_filed_and_an_answer_waits_for_its_end(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=OTHER_ENDING)
    folder = made_up_drive(data_home, vin="unknown", vin_ending=END)
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    live = [True]
    monkeypatch.setattr(control, "ours", lambda st, key: live[0] and key == "log")
    data = out(capsys, "car", "file", "car-a")
    assert data["saved"] == [folder.name] and data["filed"] == [] and log.exists()
    assert out(capsys, "car", "file")["waiting"] == []
    live[0] = False
    assert [o.folder.name for o in unfiled.sweep(data_home)] == ["car-a"]
    st = control.load(data_home)
    assert st["log"] == str(data_home / "vehicles/car-a/logs" / log.name) and Path(st["log"]).exists()
    start = json.loads(Path(st["log"]).with_name(f"{folder.name}_start.json").read_text())
    assert END in start["car_disagreement"] and "another VIN on file" in start["car_disagreement"]
    assert vin_check.profile_ending(data_home / "vehicles/car-a") == OTHER_ENDING


def test_an_unreadable_state_file_files_nothing(data_home, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=["vehicles/car-a"])
    control.state_path(data_home).write_text("{")
    assert unfiled.sweep(data_home) == [] and folder.exists()


# ------------------------------------------------------------------------------------------------ car file (D4)
def test_naming_the_car_files_every_drive_with_that_unknown_vin(data_home, capsys):
    save(data_home, "car-a")
    names = [f"2099-01-02_test_drive_07{i}0" for i in range(4)]
    for name in names[:2]:
        made_up_drive(data_home, name, vin="unknown", vin_ending=END)
    data = out(capsys, "car", "file", "car-a")
    assert sorted(f["drive"] for f in data["filed"]) == names[:2]
    assert vin_check.profile_ending(data_home / "vehicles/car-a") == END
    made_up_drive(data_home, names[2], vin="unknown", vin_ending=OTHER_ENDING)
    made_up_drive(data_home, names[3], vin="no_vin")
    err = out(capsys, "car", "file", "car-a", code=2)
    assert err["error"] == "which_drive" and names[2] in err["cause"] and names[3] in err["cause"]
    data = out(capsys, "car", "file", "car-a", names[3])
    assert [f["drive"] for f in data["filed"]] == [names[3]]
    assert [w["drive"] for w in data["waiting"]] == [names[2]]


def test_a_car_autodiag_does_not_have_gets_the_command_that_adds_it(data_home, capsys):
    made_up_drive(data_home, vin="unknown", vin_ending=END)
    err = out(capsys, "car", "file", "new-car", code=4)
    assert f"autodiag car new new-car --year <year> --make <make> --model <model> --vin-ending {END}" in err["fix"]
    out(capsys, "car", "new", "new-car", "--year", "2015", "--make", "Example", "--model", "Demo", "--vin-ending", END)
    assert out(capsys, "car", "file", "new-car")["filed"][0]["car"] == "new-car"


def test_from_moves_one_drive_and_nothing_else(data_home, capsys):
    old, new = save(data_home, "car-a", profile=END), save(data_home, "car-b", profile=OTHER_ENDING)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=["vehicles/car-a"])
    name = folder.name
    unfiled.file_drive(data_home, name)
    (old / "logs" / f"{name}_2.csv").write_text("another drive")
    (old / "logs" / f"{name}_2_start.json").write_text("{}")
    (old / "scans" / "scan_x.json").write_text("{}")
    keep = {k: v for k, v in snapshot(old).items() if not k.startswith(f"logs/{name}") or f"{name}_2" in k}
    data = out(capsys, "car", "file", "car-b", name, "--from", "car-a")
    assert data["filed"][0]["car"] == "car-b" and filed_in(data_home, name) == "vehicles/car-b"
    assert snapshot(old) == keep
    assert facts_of(new / "logs" / f"{name}.csv")["known_by"] == "answered"
    assert "car-a" in json.loads((new / "logs" / f"{name}_start.json").read_text())["car_disagreement"]
    assert out(capsys, "car", "file", "car-b", name, "--from", "car-b", code=2)["error"] == "same_car"
    assert out(capsys, "car", "file", "car-b", "../x", "--from", "car-a", code=4)["error"] == "no_drive"
    assert out(capsys, "car", "file", "car-a", name, code=2)["fix"].endswith("--from car-b`.")


def test_from_leaves_a_log_whose_name_only_starts_the_same(data_home, capsys):
    old, new = save(data_home, "car-a"), save(data_home, "car-b")
    (old / "logs").mkdir()
    mine = ["2099-01-01_idle.csv", "2099-01-01_idle_annotated.csv", "2099-01-01_idle_start.json"]
    others = ["2099-01-01_idle_rev.csv", "2099-01-01_idle_rev_car.json"]
    for name in (*mine, *others):
        (old / "logs" / name).write_text(name)
    out(capsys, "car", "file", "car-b", "2099-01-01_idle", "--from", "car-a")
    assert sorted(p.name for p in (new / "logs").iterdir()) == mine
    assert sorted(p.name for p in (old / "logs").iterdir()) == others


def test_a_drive_from_0_6_with_no_car_record_can_be_moved(data_home, capsys):
    old, new = save(data_home, "car-a"), save(data_home, "car-b")
    (old / "logs").mkdir()
    (old / "logs" / "2099-01-01_test_drive_0800.csv").write_text("t_s\n0\n")
    out(capsys, "car", "file", "car-b", "2099-01-01_test_drive_0800", "--from", "car-a")
    assert [p.name for p in (new / "logs").iterdir()] == ["2099-01-01_test_drive_0800.csv"]
    assert list((old / "logs").iterdir()) == []


def cut_move(home, monkeypatch, moved, frm="car-a", to="car-b"):
    """A `--from` move with the power cut after `moved` files. Returns the drive's name and its files' contents."""
    folder = made_up_drive(home, vin="match", vin_ending=END, cars=[f"vehicles/{frm}"])
    unfiled.file_drive(home, folder.name)
    files = set(snapshot(home / "vehicles" / frm))
    real, n = unfiled._move, [0]

    def step(old, new):
        if n[0] == moved:
            raise PowerCut
        n[0] += 1
        real(old, new)

    with monkeypatch.context() as m:
        m.setattr(unfiled, "_move", step)
        with pytest.raises(PowerCut):
            unfiled.move(home, folder.name, home / "vehicles" / frm, home / "vehicles" / to)
    return folder.name, {f for f in files if f.startswith("logs/")}


@pytest.mark.parametrize("moved", [1, 4, 6])
def test_a_cut_move_sent_to_a_third_car_takes_every_file_there(data_home, monkeypatch, capsys, moved):
    for name in ("car-a", "car-b", "car-c"):
        save(data_home, name, profile=END if name == "car-a" else None)
    name, files = cut_move(data_home, monkeypatch, moved)
    out(capsys, "car", "file", "car-c", name, "--from", "car-a")
    at = {c: {f for f in snapshot(data_home / "vehicles" / c) if f.startswith("logs/")} for c in ("car-a", "car-b")}
    assert at == {"car-a": set(), "car-b": set()}
    assert {f for f in snapshot(data_home / "vehicles/car-c") if f.startswith("logs/")} == files
    assert not list((data_home / "unfiled").glob("20*"))


def test_a_cut_move_that_cannot_go_on_is_shown(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=END)
    b = save(data_home, "car-b")
    name, _ = cut_move(data_home, monkeypatch, 2)
    b.rename(b.with_name("car-x"))
    data = out(capsys, "car", "file")
    assert [w["drive"] for w in data["waiting"]] == [name] and "folder of car-b" in data["waiting"][0]["question"]
    assert main(["car", "file"]) == 0
    assert "No drive is waiting" not in (said := capsys.readouterr().out) and "folder of car-b" in said
    b.with_name("car-x").rename(b)
    assert out(capsys, "car", "file")["filed"][0]["car"] == "car-b" and filed_in(data_home, name) == B


@pytest.mark.parametrize(
    "argv", [["which", "x", "y"], ["new", "a", "b"], ["which", "--from", "a"], ["file", "a", "--from", "b"]]
)
def test_arguments_that_do_not_go_together(argv, data_home, capsys):
    assert out(capsys, "car", *argv, code=2)["error"] == "bad_usage"


def test_nothing_waiting(data_home, capsys):
    save(data_home, "car-a")
    assert out(capsys, "car", "file")["waiting"] == []
    assert out(capsys, "car", "file", "car-a", code=2)["error"] == "nothing_waiting"


# ------------------------------------------------------------------------------------------------ the profile
@pytest.mark.parametrize(
    ("text", "after"),
    [
        ("# Demo\n- VIN ending: not set\n\nMine.\n", f"# Demo\n- VIN ending: {END}\n\nMine.\n"),
        ("# Demo\r\n- VIN ending: not set\r\nMine.\r\n", f"# Demo\r\n- VIN ending: {END}\r\nMine.\r\n"),
        ("# Demo\n- VIN ending:\nMine.", f"# Demo\n- VIN ending: {END}\nMine."),
        ("# Demo\nMine.", f"# Demo\nMine.\n\n- VIN ending: {END}\n"),
        (None, f"# car-a\n\n- VIN ending: {END}\n"),
        (f"# Demo\n- VIN ending: {OTHER_ENDING}\n", f"# Demo\n- VIN ending: {OTHER_ENDING}\n"),
    ],
)
def test_the_vin_ending_is_saved_and_nothing_else_in_the_profile_changes(data_home, text, after):
    car = save(data_home, "car-a")
    if text is not None:
        (car / "profile.md").write_bytes(text.encode())
    vin_check.save_ending(car, END)
    assert (car / "profile.md").read_bytes().decode() == after


# ------------------------------------------------------------------------------------------------ voice notes
def test_a_held_drives_recording_is_turned_into_text_and_finished_when_it_is_filed(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=OTHER_ENDING)
    folder = made_up_drive(data_home, vin="no_vin")
    log = folder / "logs" / f"{folder.name}.csv"
    memo = log.with_name(f"{folder.name}_memo.mka")
    memo.write_bytes(b"x" * 5000)
    st = {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1, "memo": str(memo), "start_hms": "07:30:00"}
    control.save(data_home, st)
    monkeypatch.setattr(control, "stop_one", lambda st, k, wait=12: "stopped" if k == "log" else None)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    monkeypatch.setattr(notes, "load_voice", lambda: object())
    monkeypatch.setattr(notes, "speech", lambda *a: ([(0.0, 0.4, "idle now")], 1.0))
    details = out(capsys, "drive", "stop")["details"]
    assert details["waiting"] is True and details["car"] is None and details["notes"]["status"] == "held"
    assert not list(folder.glob("reports/*"))
    filed = out(capsys, "car", "file", "car-a")
    logs = data_home / "vehicles/car-a/logs"
    assert (logs / f"{folder.name}_annotated.csv").exists() and str(logs / f"{folder.name}_annotated.csv") in filed[
        "files"
    ]
    assert (data_home / "vehicles/car-a/reports/2099-01-02_drive-notes.md").exists()


def test_the_watcher_makes_the_notes_of_a_drive_it_files_after_an_answer(data_home):
    car = save(data_home, "car-a")
    folder = made_up_drive(data_home, vin="no_vin")
    with unfiled.using(folder):
        unfiled.answer(data_home, folder.name, car)
    text = "wall,audio_s,end_s,text,label,checks,polarity,kind\n07:30:00,0.0,0.4,idle now,,,,\n"
    (folder / "logs" / f"{folder.name}_memo_notes.csv").write_text(text)
    said = []
    auto.DriveControl(data_home, log=said.append).file_ready()
    assert (car / "logs" / f"{folder.name}_annotated.csv").exists(), said
    assert (car / "reports" / "2099-01-02_drive-notes.md").exists()


def test_an_answer_while_the_recording_is_transcribed_waits_for_it(data_home):
    car = save(data_home, "car-a")
    folder = made_up_drive(data_home, vin="no_vin")
    with unfiled.using(folder):
        assert unfiled.answer(data_home, folder.name, car)[0].state == "saved"
        assert folder.exists()
    assert unfiled.sweep(data_home)[0].folder == car


# ------------------------------------------------------------------------------------------------ the phone server
def test_the_app_gets_a_cars_name_only_when_it_is_sure(data_home, monkeypatch):
    save(data_home, "car-a", profile=END)
    save(data_home, "car-b")
    folder = made_up_drive(data_home, typed="vehicles/car-b")
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "x", "log": str(log), "log_pid": 1})
    t = [0.0]
    f = gauges.Follower(data_home, clock=lambda: t[0], running=lambda st: True)
    salt = f.salt
    monkeypatch.setattr(control, "ours", lambda st, k: True)

    def look(**facts):
        if facts:
            unfiled.car_json(log).write_text(json.dumps({**unfiled.read_facts(log), **facts}))
        t[0] += 3
        f.tick()
        live = f.live()
        assert live["car"] == f.gauge_list()["car"] and live["gauges_id"] == f.gauge_list()["gauges_id"]
        return live["car"] and live["car"]["name"], live["drive"]["id"], live["gauges_id"]

    none = look()
    assert none[0] is None  # car-b was typed, and the VIN isn't read yet
    named = look(vin="match", vin_ending=END, cars=["vehicles/car-a"], typed=None)
    assert named[0] == "car-a" and named[1] == none[1] and named[2] != none[2]
    lost = look(unsure="lost")
    assert lost[0] is None and lost[1] == named[1] and lost[2] == none[2]
    unfiled.answer(data_home, folder.name, data_home / B)
    other = look()
    assert other[0] == "car-b" and other[1] != named[1]  # never another name within one drive
    f = gauges.Follower(data_home, clock=lambda: t[0], running=lambda st: True)  # the server restarts
    f.salt = salt
    assert look() == other


# ------------------------------------------------------------------------------ what a second command may meet
def learn(folder, **facts):
    """What the logger found out after the answer."""
    path = folder / "logs" / f"{folder.name}_car.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **facts}))


@pytest.mark.parametrize("vin", [None, "no_vin"])
def test_an_answer_before_another_cars_vin_is_read_is_asked_again(data_home, capsys, vin):
    save(data_home, "car-a", profile=END)
    b = save(data_home, "car-b")
    folder = made_up_drive(data_home, vin=vin)
    with unfiled.using(folder):
        assert out(capsys, "car", "file", "car-b", folder.name)["saved"] == [folder.name]
    learn(folder, vin="match", vin_ending=END, cars=[A])
    (waits,) = out(capsys, "car", "file")["waiting"]
    assert "You said car-b" in waits["question"] and "that is car-a" in waits["question"]
    assert out(capsys, "car", "file", "car-b", folder.name)["filed"][0]["car"] == "car-b"  # told, and still sure
    assert "car_disagreement" in json.loads((b / "logs" / f"{folder.name}_start.json").read_text())


@pytest.mark.parametrize(
    "facts, how",
    [
        ({"vin": "no_vin"}, "answered"),
        ({"vin": "unknown", "vin_ending": OTHER_ENDING}, "answered"),
        ({"vin": "match", "vin_ending": END, "cars": [B]}, "vin"),
    ],
)
def test_an_answer_the_vin_agrees_with_later_stands(data_home, capsys, facts, how):
    b = save(data_home, "car-b", profile=END if how == "vin" else None)
    folder = made_up_drive(data_home)
    with unfiled.using(folder):
        out(capsys, "car", "file", "car-b", folder.name)
    learn(folder, **facts)
    assert out(capsys, "car", "file")["filed"][0]["car"] == "car-b"
    assert json.loads((b / "logs" / f"{folder.name}_car.json").read_text())["known_by"] == how


def test_a_drive_in_use_is_named(data_home, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    with unfiled.using(folder):
        data = out(capsys, "car", "file")
        assert (data["saved"], data["waiting"], data["filed"]) == ([folder.name], [], [])
        assert main(["car", "file"]) == 0
        said = capsys.readouterr().out
        assert f"{folder.name} is of car-a" in said and "No drive is waiting" not in said


def test_two_starts_at_once_leave_one_drive(data_home, monkeypatch):
    both, first, live = threading.Barrier(2), threading.local(), []
    load = control.load

    def together(home):
        st = load(home)
        if not getattr(first, "done", False):
            first.done = True
            both.wait(5)  # neither has seen the other
        return st

    def spawn(argv, out_path, cwd, err_path=None):
        Path(argv[argv.index("--out") + 1]).write_text("t_s,wall\n" + "1,10:59:00\n" * 40)
        live.append(argv)
        return 4242

    monkeypatch.setattr(control, "load", together)
    monkeypatch.setattr(control, "spawn", spawn)
    monkeypatch.setattr(control, "alive", lambda pid: bool(pid))
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    said = []

    def begin():
        try:
            control.start(data_home, hours=0.01, watch=False)
            said.append("started")
        except UserError as ex:
            said.append(ex.error)

    threads = [threading.Thread(target=begin) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(said) == ["drive_running", "started"] and len(live) == 1
    assert len(list((data_home / "unfiled").glob("20*"))) == 1


def test_a_second_stop_that_waited_stops_nothing_again(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    cues, got, saying = [], [], threading.Event()

    def cue(text, *a, **k):
        cues.append(text)
        saying.set()
        time.sleep(0.3)

    monkeypatch.setattr(control, "say_cue", cue)
    find = control.find
    monkeypatch.setattr(control, "stop_one", lambda st, k, **kw: None)
    one = threading.Thread(target=lambda: got.append(control.stop(data_home)))
    stale = find(data_home)
    one.start()
    assert saying.wait(5)
    finds = iter([stale])  # the second one looked before the first had saved anything
    monkeypatch.setattr(control, "find", lambda home, live=None: next(finds, None) or find(home, live))
    second = control.stop(data_home)
    one.join()
    assert cues == ["Drive stopped."] and second["state"] == "stopped" and second["car"] == "car-a"
    assert got[0]["car"] == "car-a" and Path(second["log"]).exists()


def test_the_car_of_a_half_moved_drive_can_go_and_the_note_follows(data_home):
    save(data_home, "car-a", profile=END)
    b, c = save(data_home, "car-b"), save(data_home, "car-c")
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    plan = {"drive": folder.name, "to": "vehicles/gone", "known_by": "answered", "note": "of gone", "ending": None}
    (folder / "filing.json").write_text(json.dumps(plan))
    assert unfiled.answer(data_home, folder.name, c)[0].state == "filed" and b.exists()
    note = json.loads((c / "logs" / f"{folder.name}_start.json").read_text())["car_disagreement"]
    assert "car-c" in note and "gone" not in note


@pytest.mark.parametrize("taken", [True, False])
def test_pi_off_says_how_to_file_a_drive_that_stays(data_home, monkeypatch, capsys, taken):
    car = save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, **({"vin": "match", "vin_ending": END, "cars": [A]} if taken else {}))
    if taken:
        (car / "logs").mkdir(exist_ok=True)
        (car / "logs" / f"{folder.name}_obd.out").write_text("mine")
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "is_live", lambda st: bool(st.get("log_pid")))
    monkeypatch.setattr(control, "stop_one", lambda st, k, **kw: None)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    assert pi_cmd._stop_drive() == [folder.name]
    said = capsys.readouterr().out
    assert ("`autodiag car file` after the restart to file" in said) is taken
    assert ("to say which car it was" in said) is not taken


# ------------------------------------------------------------------------------ recordings nobody turned into text
def test_a_failed_transcription_of_a_held_drive_never_points_at_the_default_car(data_home, monkeypatch, capsys):
    a, b = save(data_home, "car-a"), save(data_home, "car-b")
    (data_home / "config.toml").write_text('[defaults]\nvehicle = "car-a"\n')
    folder = made_up_drive(data_home, vin="no_vin")
    log = folder / "logs" / f"{folder.name}.csv"
    memo = log.with_name(f"{log.stem}_memo.mka")
    memo.write_bytes(b"x" * 5000)
    log.with_name(f"{log.stem}_start.json").write_text('{"reason": "manual", "recording_started": "07:30:01"}')
    st = {"started": "2099-01-02 07:30:00", "start_hms": "07:30:01", "log": str(log), "log_pid": 1, "memo": str(memo)}
    control.save(data_home, st)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)

    def no_speech(*a, **k):
        raise UserError("no_voice", "The voice extra isn't installed.", "Install it, then retry.")

    monkeypatch.setattr(notes, "transcribe", no_speech)
    made = out(capsys, "drive", "stop")["details"]["notes"]
    assert "drive notes run" not in made["fix"] and f"`autodiag car file <name> {folder.name}`" in made["fix"]
    assert main(["car", "file", "car-b", folder.name]) == 0
    said = capsys.readouterr().out
    there = b / "logs" / memo.name
    assert f"drive notes run {there} --log {b / 'logs' / log.name} --start 07:30:01 --vehicle car-b" in said
    assert there.exists() and not list((a / "logs").glob("*memo*"))


def test_the_watcher_says_a_filed_drives_recording_is_no_text_yet(data_home):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    (folder / "logs" / f"{folder.name}_memo.mka").write_bytes(b"x" * 5000)
    said = []
    auto.DriveControl(data_home, log=said.append).file_ready()
    assert "drive notes run" in said[0] and "--vehicle car-a" in said[0]


def test_a_failed_start_keeps_no_recording(data_home, monkeypatch):
    def spawn(argv, out_path, cwd, err_path=None):
        if "--out" not in argv:
            Path(argv[-1]).write_bytes(b"x" * 400_000)
        return 4242

    monkeypatch.setattr(control, "spawn", spawn)
    monkeypatch.setattr(control, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(control, "alive", lambda pid: False)
    monkeypatch.setattr(control, "stop_one", lambda st, k, **kw: None)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    for _ in range(3):
        with pytest.raises(UserError) as ex:
            control.start(data_home, mic="", watch=False)
        assert ex.value.error == "logger_failed"
    assert len(list((data_home / "unfiled").glob("20*"))) == 1 and unfiled.waiting(data_home) == []


def test_a_correction_drops_the_note_about_the_wrong_car(data_home):
    a, b = save(data_home, "car-a", profile=END), save(data_home, "car-b")
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    unfiled.answer(data_home, folder.name, b)
    assert "car_disagreement" in json.loads((b / "logs" / f"{folder.name}_start.json").read_text())
    unfiled.move(data_home, folder.name, b, a)
    assert json.loads((a / "logs" / f"{folder.name}_start.json").read_text()) == {"reason": "manual"}


def test_status_of_a_stopped_drive_says_which_file_is_in_the_way(data_home, capsys):
    car = save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "stopped": "2099-01-02 08:00:00"})
    control.status(data_home)
    assert "`autodiag car file` files the drive there" in capsys.readouterr().out
    (car / "logs").mkdir(exist_ok=True)
    (car / "logs" / log.name).write_text("mine")
    control.status(data_home)
    said = capsys.readouterr().out
    assert "already exists" in said and "when it ends" not in said


def test_a_stop_that_gave_up_waiting_keeps_where_the_drive_was_filed(data_home, monkeypatch, capsys):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    monkeypatch.setattr(unfiled, "LOCK_WAIT_S", 0.05)
    begun, inner = [], []

    def stop_one(st, k, **kw):
        if k == "log" and not begun:  # while the first one stops the logger, a second one runs from start to end
            begun.append(1)
            inner.append(control.stop(data_home))

    monkeypatch.setattr(control, "stop_one", stop_one)
    monkeypatch.setattr(unfiled, "using", lambda held: contextlib.nullcontext(unfiled.PortLock(folder / "x")))
    late = control.stop(data_home)
    assert inner[0]["car"] == late["car"] == "car-a" and late["state"] == "stopped"
    assert Path(control.load(data_home)["log"]).exists()


def test_a_drive_that_is_stuck_does_not_hide_the_others_that_were_filed(data_home, capsys):
    car = save(data_home, "car-a")
    one = made_up_drive(data_home, vin="unknown", vin_ending=END)
    two = made_up_drive(data_home, "2099-01-03_test_drive_0900", vin="unknown", vin_ending=END)
    (car / "logs").mkdir(exist_ok=True)
    (car / "logs" / f"{one.name}.csv").write_text("mine")
    assert main(["car", "file", "car-a", one.name, "--json"]) != 0
    assert f"{two.name} was filed under car-a" in json.loads(capsys.readouterr().out)["cause"]


def test_the_question_as_every_json_result_gives_it(data_home):
    """Ticket 57: one shape, for `drive`, `brief`, `next show` and the commands that read a car."""
    save(data_home, "car-a", None)
    save(data_home, "car-b", None)
    made_up_drive(data_home, vin="unknown", vin_ending=END)
    d = unfiled.get(data_home, "2099-01-02_test_drive_0730")
    assert unfiled.car_question(data_home, d) == {
        "drive": d.name,
        "running": False,
        "why": "which_or_new",
        "question": f"The car's VIN ends {END}, and no saved car is known to have that VIN. Which car is it, or is it "
        "a new one?",
        "vin_ending": END,
        "cars": [],
        "saved_cars": ["car-a", "car-b"],
        "command": f"autodiag car file <name> {d.name}",
        "new_car_command": f"{unfiled.NEW_CAR} --vin-ending {END}",
        "also_waiting": [],
    }


# ------------------------------------------------------------------------------ what an independent check found
@pytest.mark.parametrize("folder, typed", [("Kestrel", "kestrel"), ("Kestrel", "Kestrel"), ("My Car", "my car")])
def test_any_saved_car_can_be_named_and_its_real_name_is_kept(data_home, capsys, folder, typed):
    save(data_home, "car-a")
    car = save(data_home, folder)
    d = made_up_drive(data_home, vin="no_vin")
    got = out(capsys, "car", "file", typed, d.name)
    assert got["filed"][0]["car"] == folder and got["name"] == folder
    out(capsys, "car", "file", "car-a", d.name, "--from", typed)
    assert out(capsys, "car", "file", typed, d.name, "--from", "car-a")["filed"][0]["car"] == folder
    assert (car / "logs" / f"{d.name}.csv").exists() and not list((data_home / "unfiled").glob("20*"))
    began = unfiled.create(data_home, NOW, home.resolve_vehicle(data_home, typed, listings=True))
    assert unfiled.read_facts(began / "logs" / f"{began.name}.csv")["typed"] == f"vehicles/{folder}"


def test_a_name_two_folders_could_mean_is_not_guessed(data_home, monkeypatch):
    a, b = data_home / "vehicles" / "Kestrel", data_home / "vehicles" / "KESTREL"
    monkeypatch.setattr(home, "car_folders", lambda h: [(a, True), (b, True)])
    assert home.resolve_vehicle(data_home, "KESTREL") == b
    with pytest.raises(UserError):
        home.resolve_vehicle(data_home, "kestrel")


def test_the_notes_of_a_drive_filed_beside_a_stuck_one_are_not_skipped(data_home, capsys):
    car = save(data_home, "car-a")
    one = made_up_drive(data_home, vin="unknown", vin_ending=END)
    two = made_up_drive(data_home, "2099-01-03_test_drive_0900", vin="unknown", vin_ending=END)
    (two / "logs" / f"{two.name}_memo.mka").write_bytes(b"x" * 5000)
    (car / "logs").mkdir(exist_ok=True)
    (car / "logs" / f"{one.name}.csv").write_text("mine")
    assert main(["car", "file", "car-a", one.name, "--json"]) != 0
    assert "drive notes run" in json.loads(capsys.readouterr().out)["cause"]


def stopped_drive(home, folder):
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(home, {"started": "2099-01-02 07:30:00", "log": str(log), "stopped": "2099-01-02 08:00:00"})
    return log


def test_drive_stop_files_a_drive_whose_stop_was_killed(data_home, capsys):
    car = save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = stopped_drive(data_home, folder)
    details = out(capsys, "drive", "stop")["details"]
    assert (details["state"], details["car"], details["log"]) == ("stopped", "car-a", str(car / "logs" / log.name))
    assert "waiting" not in out(capsys, "drive", "stop")["details"]  # and once more: nothing left to do


def test_drive_stop_says_a_stopped_drive_waits(data_home, capsys):
    save(data_home, "car-a")
    stopped_drive(data_home, made_up_drive(data_home, vin="no_vin"))
    assert main(["drive", "stop"]) == 0
    assert "Which car is it?" in capsys.readouterr().out


def test_a_logger_whose_start_was_killed_before_its_pid_was_saved_is_found(data_home, monkeypatch):
    def killed(argv, out_path, cwd, err_path=None):
        (data_home / ".adapter.lock").write_text("4242")
        cmd.append(" ".join(argv))
        raise PowerCut

    cmd = []
    monkeypatch.setattr(control, "spawn", killed)
    with pytest.raises(PowerCut):
        control.start(data_home, watch=False)
    assert not control.is_live(control.load(data_home))
    monkeypatch.setattr(control, "alive", lambda pid: pid == 4242)
    monkeypatch.setattr(control, "proc_cmdline", lambda pid: "another program")
    assert not control.is_live(control.load(data_home))
    monkeypatch.setattr(control, "proc_cmdline", lambda pid: cmd[0])
    st = control.load(data_home)
    assert st["log_pid"] == 4242 and control.is_live(st)


def test_drive_stop_does_a_move_asked_for_while_a_0_6_drive_ran(data_home, monkeypatch, capsys):
    a, b = save(data_home, "car-a"), save(data_home, "car-b")
    log = a / "logs" / "2099-01-02_test_drive_0730.csv"
    log.parent.mkdir(exist_ok=True)
    log.write_text("t_s,wall\n0.0,07:30:00\n0.5,07:30:00\n")
    control.old_path(a).write_text(
        json.dumps({"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1, "boot_id": control.boot_id()})
    )
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    monkeypatch.setattr(control, "stop_one", lambda st, k, **kw: None)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    assert out(capsys, "car", "file", "car-b", log.stem, "--from", "car-a")["saved"] == [log.stem]
    details = out(capsys, "drive", "stop")["details"]
    assert (details["car"], details["log"]) == ("car-b", str(b / "logs" / log.name))
    assert Path(details["log"]).exists() and not log.exists()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs file permissions")
@pytest.mark.parametrize("facts", [{"vin": "no_vin"}, {"vin": "match", "vin_ending": END, "cars": [A]}])
def test_a_held_folder_that_cannot_be_written_is_said(data_home, capsys, facts):
    save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, **facts)
    folder.chmod(0o500)
    try:
        code = main(["car", "file", "car-a", folder.name, "--json"])
        got = json.loads(capsys.readouterr().out)
        listed = main(["car", "file"])
        said = capsys.readouterr().out
    finally:
        folder.chmod(0o700)
    assert (code, got["error"]) == (4, "not_filed") and str(folder) in got["cause"], got
    assert listed == 0 and folder.name in said
    assert out(capsys, "car", "file", "car-a", folder.name)["filed"]


def test_a_car_added_since_is_named_and_not_suggested_again(data_home, capsys):
    made_up_drive(data_home, vin="unknown", vin_ending=END)
    save(data_home, "car-new", profile=END)
    (w,) = out(capsys, "car", "file")["waiting"]
    assert "car-new has that VIN on file now" in w["question"] and "car new" not in w["question"]
    assert "no saved car" not in w["question"]


def test_drive_stop_gives_the_path_the_log_has_in_the_end(data_home, monkeypatch, capsys):
    car = save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    assert main(["drive", "stop"]) == 0
    said = capsys.readouterr().out
    assert str(car / "logs" / log.name) in said and "unfiled" not in said


@pytest.mark.parametrize("state", ["failed", "none"])
def test_status_mentions_another_drive_that_waits(data_home, capsys, state):
    old = made_up_drive(data_home, vin="no_vin")
    if state == "failed":
        stopped_drive(data_home, unfiled.create(data_home, NOW, None))
    assert main(["drive", "status"]) == 0
    said = capsys.readouterr().out
    assert old.name in said and "`autodiag car file`" in said


def running_0_6(home, monkeypatch, name="car-a", drive="2099-01-02_test_drive_0730", typed=None):
    """A drive autodiag 0.6 started for the car `name`: its log and state are in the car's logs/."""
    car = save(home, name)
    log = car / "logs" / f"{drive}.csv"
    log.parent.mkdir(exist_ok=True)
    log.write_text("t_s,wall\n0.0,07:30:00\n0.5,07:30:00\n")
    said = log.parents[2] / (typed or name) / "logs" / log.name  # 0.6 kept the name as it was typed
    st = {"started": "2099-01-02 07:30:00", "log": str(said), "log_pid": 1, "boot_id": control.boot_id()}
    control.old_path(car).write_text(json.dumps(st))
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    monkeypatch.setattr(control, "stop_one", lambda st, k, **kw: None)
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    return log


def test_a_running_0_6_drive_in_a_capitalised_folder_is_not_moved(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch, "Kestrel")
    save(data_home, "car-b")
    assert out(capsys, "car", "file", "car-b", log.stem, "--from", "kestrel")["saved"] == [log.stem]
    assert log.exists()
    assert out(capsys, "drive", "stop")["details"]["car"] == "car-b" and not log.exists()


def test_the_exact_name_wins_then_an_owned_car_and_two_that_fit_are_not_guessed(data_home, monkeypatch):
    own, other = data_home / "vehicles" / "Kestrel", data_home / "vehicles" / "KESTREL"
    listing = data_home / "listings" / "kestrel"
    monkeypatch.setattr(home, "car_folders", lambda h: [(own, True), (other, True), (listing, False)])
    assert home.resolve_vehicle(data_home, "kestrel", listings=True) == listing
    assert home.resolve_vehicle(data_home, "Kestrel", listings=True) == own
    with pytest.raises(UserError) as ex:
        home.resolve_vehicle(data_home, "kesTREL", listings=True)
    assert "Kestrel" in ex.value.cause and "KESTREL" in ex.value.cause
    monkeypatch.setattr(home, "car_folders", lambda h: [(own, True), (listing, False)])
    assert home.resolve_vehicle(data_home, "KESTREL", listings=True) == own


def test_a_move_of_a_0_6_drive_is_done_after_a_killed_stop(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch)
    b = save(data_home, "car-b")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "car-a")

    def killed(*a):
        raise PowerCut

    with monkeypatch.context() as m, pytest.raises(PowerCut):
        m.setattr(control, "_file", killed)
        control.stop(data_home)
    details = out(capsys, "drive", "stop")["details"]
    assert (details["state"], details["car"]) == ("stopped", "car-b")
    assert (b / "logs" / log.name).exists() and not log.exists()


def test_drive_stop_never_takes_another_drive_of_the_same_name_for_its_own(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch)
    b, c = save(data_home, "car-b"), save(data_home, "car-c")
    (c / "logs").mkdir(exist_ok=True)
    (c / "logs" / log.name).write_text("t_s,wall\n0.0,older\n")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "car-c")
    details = out(capsys, "drive", "stop")["details"]
    assert (details["car"], details["log"]) == ("car-a", str(log)) and log.exists()
    assert "older" in (b / "logs" / log.name).read_text()


def test_a_stuck_move_of_a_0_6_drive_waits(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch)
    b = save(data_home, "car-b")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "car-a")
    (b / "logs").mkdir(exist_ok=True)
    (b / "logs" / log.name).write_text("mine")
    details = out(capsys, "drive", "stop")["details"]
    assert (details["waiting"], details["log"]) == (True, str(log))


def test_a_stop_with_nothing_logged_names_no_log(data_home, monkeypatch, capsys):
    folder = unfiled.create(data_home, NOW, None)
    log = folder / "logs" / f"{folder.name}.csv"
    control.save(data_home, {"started": "2099-01-02 07:30:00", "log": str(log), "log_pid": 1})
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    assert main(["drive", "stop"]) == 0
    assert "Its log is" not in capsys.readouterr().out


def test_drive_stop_lists_every_file_of_a_leftover_it_files(data_home, capsys):
    car = save(data_home, "car-a", profile=END)
    folder = made_up_drive(data_home, vin="match", vin_ending=END, cars=[A])
    stopped_drive(data_home, folder)
    files = out(capsys, "drive", "stop")["files"]
    assert set(files) == {str(p) for p in (car / "logs").iterdir()}


def test_a_full_disk_is_not_called_a_permission_problem():
    full, denied = OSError(28, "No space left on device"), PermissionError(13, "Permission denied")
    assert "permissions" not in unfiled._unwritable(Path("x"), full)
    assert "permissions" in unfiled._unwritable(Path("x"), denied)


def test_a_0_6_drive_whose_state_has_the_name_as_typed(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch, "Kestrel", typed="kestrel")
    if not (data_home / "vehicles" / "kestrel").exists():
        pytest.skip("this disk tells upper and lower case apart, so 0.6 never logged there")
    b = save(data_home, "car-b")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "kestrel")
    details = out(capsys, "drive", "stop")["details"]
    assert (details["car"], details["log"]) == ("car-b", str(b / "logs" / log.name))
    assert control.load(data_home)["log"] == details["log"]


@pytest.mark.parametrize("why", ["taken", "gone"])
def test_the_notes_of_a_stuck_move_never_go_to_the_old_car(data_home, monkeypatch, capsys, why):
    log = running_0_6(data_home, monkeypatch)
    memo = log.with_name(f"{log.stem}_memo.mka")
    memo.write_bytes(b"x" * 5000)
    old = control.old_path(log.parent.parent)
    old.write_text(json.dumps({**json.loads(old.read_text()), "memo": str(memo)}))
    b = save(data_home, "car-b")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "car-a")
    if why == "taken":
        (b / "logs").mkdir(exist_ok=True)
        (b / "logs" / log.name).write_text("mine")
    else:
        b.rename(b.with_name("car-x"))
    ran = []
    monkeypatch.setattr(notes, "run", lambda *a, **k: ran.append(a))
    details = out(capsys, "drive", "stop", "--apply")["details"]
    assert (details["waiting"], details["notes"]["status"], ran) == (True, "held", [])
    assert out(capsys, "drive", "stop")["details"]["waiting"] is True


def test_a_stop_killed_between_its_two_states_is_carried_on(data_home, monkeypatch, capsys):
    log = running_0_6(data_home, monkeypatch)
    save(data_home, "car-b")
    out(capsys, "car", "file", "car-b", log.stem, "--from", "car-a")
    write, n = control.write_state, []

    def one_write(path, st):
        if n:
            raise PowerCut
        n.append(1)
        write(path, st)

    with monkeypatch.context() as m, pytest.raises(PowerCut):
        m.setattr(control, "write_state", one_write)
        control.stop(data_home)
    monkeypatch.setattr(control, "ours", lambda st, k: False)
    assert out(capsys, "drive", "stop")["details"]["car"] == "car-b"


def test_a_filed_drive_with_the_name_of_a_held_one_is_reported(data_home, monkeypatch, capsys):
    save(data_home, "car-b")
    c = save(data_home, "car-c")
    held = made_up_drive(data_home, vin="no_vin")
    (c / "logs").mkdir(exist_ok=True)
    (c / "logs" / f"{held.name}.csv").write_text("t_s,wall\n0.0,older\n")
    with monkeypatch.context() as m:
        m.setattr(unfiled, "_carry_on_move", lambda *a: None)
        unfiled.move(data_home, held.name, c, data_home / "vehicles" / "car-b")
    stopped_drive(data_home, held)
    assert main(["drive", "stop"]) == 0
    said = capsys.readouterr().out
    assert f"Filed {held.name} under car-b" in said and "Which car is it?" in said
