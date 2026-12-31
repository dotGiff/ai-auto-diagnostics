"""Ticket 57: while a drive's car isn't sure, the user is asked: `car_question` in `drive status`, `drive stop`, `brief`
and `next show`, one WATCH line in the drive's alert stream, one spoken sentence at its end, and the phone server's
message. Every car and VIN is made up and on the allow-list."""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autodiag.cli import main
from autodiag.drive import control, gauges, log_car, unfiled
from autodiag.drive import watch as drive_watch
from test_unfiled import A, learn, made_up_drive
from test_which_car import VIN, save

END = VIN[-6:]
NAME = "2099-01-02_test_drive_0730"
SECOND = "2099-01-02_test_drive_0815"
ENDED = {"started": "x", "stopped": "y"}


@pytest.fixture
def cars(data_home):
    save(data_home, "car-a")
    save(data_home, "car-b")
    return data_home


def out(capsys, *argv):
    capsys.readouterr()
    assert main([*argv]) == 0
    got = capsys.readouterr()
    return got.out


def log_of(folder):
    return folder / "logs" / f"{folder.name}.csv"


def held(home, name=NAME, **facts):
    folder = made_up_drive(home, name=name, **{"vin": "no_vin", **facts})
    control.save(home, {**ENDED, "log": str(log_of(folder))})
    return folder


def running(home, monkeypatch, **facts):
    folder = made_up_drive(home, **{"vin": "no_vin", **facts})
    control.save(home, {"started": "x", "log": str(log_of(folder)), "log_pid": 1})
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    return folder


ASKS = {
    "drive status": (["drive", "status"], lambda r: r["details"]["car_question"]),
    "drive stop": (["drive", "stop"], lambda r: r["details"]["car_question"]),
    "brief": (["brief", "cold-start"], lambda r: r["car_question"]),
    "next show": (["next", "show", "--vehicle", "car-b"], lambda r: r["car_question"]),
}


def asked(capsys, place):
    argv, of = ASKS[place]
    return of(json.loads(out(capsys, *argv, "--json")))


# ------------------------------------------------------------------------------------------------ car_question
@pytest.mark.parametrize("place", ASKS)
def test_each_place_asks_about_a_held_drive_until_it_is_answered(place, cars, capsys):
    held(cars)
    q = asked(capsys, place)
    assert (q["drive"], q["why"], q["running"], q["also_waiting"]) == (NAME, "no_vin", False, [])
    assert q["command"] == f"autodiag car file <name> {NAME}" and q["saved_cars"] == ["car-a", "car-b"]
    text = out(capsys, *ASKS[place][0])
    assert text.count(q["question"]) == 1 and text.count(q["command"]) == 1
    out(capsys, "car", "file", "car-a", NAME)
    assert asked(capsys, place) is None
    assert "Which car" not in out(capsys, *ASKS[place][0])


@pytest.mark.parametrize("place", ["drive status", "brief", "next show"])
def test_a_running_drive_is_asked_about_too(place, cars, monkeypatch, capsys):
    folder = running(cars, monkeypatch, vin="several", vin_ending=END, cars=[A, "vehicles/car-b"])
    q = asked(capsys, place)
    assert (q["running"], q["why"], q["vin_ending"], q["cars"]) == (True, "several", END, ["car-a", "car-b"])
    assert q["new_car_command"] is None
    out(capsys, "car", "file", "car-b", NAME)  # saved until it ends
    assert asked(capsys, place) is None and folder.exists()


def test_nothing_is_asked_before_the_vin_was_read(cars, monkeypatch, capsys):
    running(cars, monkeypatch, vin=None)
    assert [asked(capsys, p) for p in ("drive status", "brief", "next show")] == [None] * 3


def test_stopping_a_running_drive_asks(cars, monkeypatch, capsys):
    running(cars, monkeypatch, vin="unknown", vin_ending=END)
    monkeypatch.setattr(control, "stop_pid", lambda pid, wait=12: "stopped")
    q = asked(capsys, "drive stop")
    assert (q["why"], q["running"]) == ("which_or_new", False) and q["new_car_command"].endswith(f"--vin-ending {END}")


def test_of_several_drives_the_commands_own_comes_first_then_the_newest(cars, capsys):
    made_up_drive(cars, name=SECOND, vin="no_vin")
    held(cars)
    assert [asked(capsys, p)["drive"] for p in ASKS] == [NAME, NAME, SECOND, SECOND]
    assert asked(capsys, "brief")["also_waiting"] == [NAME]
    assert "1 more waits" in out(capsys, "brief", "cold-start")


def test_a_drive_that_is_filed_does_not_hide_another_that_waits(cars, capsys):
    made_up_drive(cars, name=SECOND, vin="no_vin")
    held(cars)
    out(capsys, "car", "file", "car-a", NAME)
    assert asked(capsys, "drive status")["drive"] == SECOND
    assert SECOND in out(capsys, "drive", "status") and SECOND in out(capsys, "drive", "stop")


def test_a_car_saved_since_is_asked_about(cars, capsys):
    held(cars, vin="unknown", vin_ending=END)
    save(cars, "my car", profile=END)
    q = asked(capsys, "drive status")
    assert (q["why"], q["cars"], q["new_car_command"]) == ("on_file_now", ["my car"], None)
    assert f"`autodiag car file 'my car' {NAME}`" in out(capsys, "brief", "cold-start")


def test_a_car_whose_name_another_folder_takes_is_not_suggested(cars, capsys):
    """`car file twin` would take vehicles/twin, which isn't the one with the VIN."""
    held(cars, vin="unknown", vin_ending=END)
    save(cars, "twin")
    (cars / "listings" / "twin").mkdir(parents=True)
    (cars / "listings" / "twin" / "profile.md").write_text((save(cars, "x", profile=END) / "profile.md").read_text())
    shutil.rmtree(cars / "vehicles" / "x")
    assert unfiled._on_file(cars / "listings" / "twin")
    q = asked(capsys, "drive status")
    assert (q["why"], q["cars"]) == ("which_or_new", [])
    assert "listings/twin has that VIN on file, but another folder has the same name" in q["question"]
    assert "no saved car" not in q["question"] and "file twin" not in out(capsys, "drive", "status")
    save(cars, "zed", profile=END)
    q = asked(capsys, "drive status")
    assert (q["why"], q["cars"]) == ("on_file_now", ["zed"])
    assert "listings/twin has that VIN on file too, but" in q["question"]


def test_a_drive_that_ended_before_its_vin_was_read_is_asked_about(cars, capsys):
    held(cars, vin=None)
    q = asked(capsys, "drive status")
    text = out(capsys, "drive", "status")
    assert q["question"] in text and q["command"] in text and "hasn't been read yet" not in text


@pytest.mark.parametrize("action", ["status", "stop"])
@pytest.mark.parametrize("known", [True, False])
def test_each_waiting_drive_is_said_once(action, known, data_home, capsys):
    cars = data_home
    save(cars, "car-a", profile=END)
    made_up_drive(cars, name=SECOND, vin="no_vin")
    held(cars, **({"vin": "match", "vin_ending": END, "cars": [A]} if known else {}))
    out(capsys, "drive", "stop")  # files the first when its car is known
    text = out(capsys, "drive", action)
    said = [ln for ln in text.splitlines() if SECOND in ln]
    if action == "status":
        assert len(said) == 1 and "Also waiting for you" in said[0]
    else:
        assert text.count("Which car is it?") == 1 and (SECOND in text) == known
    assert text.count("The car gave no VIN") == (0 if known and action == "status" else 1)


def test_a_known_car_whose_drive_cannot_be_filed_is_no_question(cars, capsys):
    folder = held(cars, vin="match", vin_ending=END, cars=[A])
    (cars / A / "logs").mkdir()
    (cars / A / "logs" / f"{NAME}.csv").write_text("another drive")
    assert asked(capsys, "drive status") is None and folder.exists()


def test_a_start_that_logged_nothing_is_no_question(cars, capsys):
    folder = held(cars)
    log_of(folder).unlink()
    for f in (folder / "logs").glob("*_capture_*"):
        f.unlink()
    assert asked(capsys, "drive status") is None
    text = out(capsys, "drive", "status")
    assert "Nothing was logged" in text and "Which car" not in text


def test_a_damaged_car_file_stops_no_command(cars, capsys):
    folder = held(cars)
    unfiled.car_json(log_of(folder)).write_text('{"vin": "no_vin", "unsure": ["x"], "cars": 3}')
    assert [asked(capsys, p)["why"] for p in ASKS] == ["no_vin"] * 4


def test_a_drive_whose_cars_folder_is_gone_can_get_a_new_car(cars, capsys):
    held(cars, vin="match", vin_ending=END, cars=["vehicles/car-z"])
    q = asked(capsys, "drive status")
    assert q["why"] == "gone" and q["new_car_command"].startswith("autodiag car new <name>")


def test_a_broken_state_file_stops_no_brief(cars, capsys):
    held(cars)
    control.state_path(cars).write_text("{")
    q = asked(capsys, "brief")
    assert q["drive"] == NAME and q["running"] is None
    assert "may still run" in out(capsys, "brief", "cold-start")


def test_a_drive_filed_while_it_is_looked_at_is_no_question(cars, monkeypatch):
    folder, real = held(cars), unfiled._all

    def late(home):
        got = real(home)
        shutil.rmtree(folder)
        return got

    monkeypatch.setattr(unfiled, "_all", late)
    assert unfiled.open_question(cars) is None


def test_next_show_asks_whatever_the_plan_is(cars, capsys):
    held(cars)
    out(capsys, "next", "set", "--reason", "r", "--step", "pause: Key off", "--vehicle", "car-b")
    assert asked(capsys, "next show")["drive"] == NAME
    (cars / "vehicles" / "car-b" / "runs" / "next.json").write_text('{"version": 9}')
    assert asked(capsys, "next show")["drive"] == NAME


# ------------------------------------------------------------------------------------------- the alert stream
def ask_lines(capsys):
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("WATCH ")]


def test_one_watch_line_a_drive(cars, capsys):
    folder = made_up_drive(cars)
    ask = drive_watch.CarAsk(log_of(folder))
    ask.check(0)
    assert ask_lines(capsys) == []  # the VIN isn't read yet
    learn(folder, vin="unknown", vin_ending=END)
    ask.check(5)
    (line,) = ask_lines(capsys)
    assert re.match(r"WATCH \d\d:\d\d:\d\d car not known: The car's VIN ends ", line)
    assert f"`autodiag car file <name> {NAME}`" in line and "parked" in line and str(cars) not in line
    learn(folder, vin="no_vin")
    ask.check(500)
    ask.check(600, ending=True)
    assert ask_lines(capsys) == []
    (folder / "logs" / f"{NAME}_watch.txt").write_text(line + "\n")
    again = drive_watch.CarAsk(log_of(folder))  # a watcher armed again
    again.check(700, ending=True)
    assert ask_lines(capsys) == []


def test_the_second_try_for_the_vin_is_waited_for(cars, capsys):
    assert drive_watch.SECOND_TRY_S > log_car.RETRY_S + log_car.READ_S + drive_watch.CAR_LOOK_S
    folder = made_up_drive(cars, vin="no_vin")
    ask = drive_watch.CarAsk(log_of(folder))
    ask.check(0)
    ask.check(drive_watch.SECOND_TRY_S - 1)
    learn(folder, vin="match", vin_ending=END, cars=[A])
    ask.check(drive_watch.SECOND_TRY_S)
    assert ask_lines(capsys) == []
    learn(folder, unsure="lost")
    ask.check(1000)
    assert ask_lines(capsys) == []
    ask.check(1001, ending=True)  # the drive ended first
    assert len(ask_lines(capsys)) == 1


def test_a_drive_in_a_cars_folder_has_no_line(cars, capsys):
    (cars / A / "logs").mkdir()
    drive_watch.CarAsk(cars / A / "logs" / "x.csv").check(0, ending=True)
    assert ask_lines(capsys) == []


def test_a_damaged_car_file_never_ends_the_watch(cars, monkeypatch, capsys):
    folder = made_up_drive(cars)
    unfiled.car_json(log_of(folder)).write_text('{"vin": "match", "cars": 3, "typed": []}')
    drive_watch.CarAsk(log_of(folder)).check(0)
    assert len(ask_lines(capsys)) == 1  # it names no car, so it is asked

    def broken(*a):
        raise RuntimeError("made up")

    monkeypatch.setattr(unfiled, "get", broken)
    drive_watch.CarAsk(log_of(folder)).check(0, ending=True)
    assert ask_lines(capsys) == []


def test_the_question_is_no_alert_of_the_drive(cars, monkeypatch, capsys):
    folder = running(cars, monkeypatch)
    stream = folder / "logs" / f"{NAME}_watch.txt"
    drive_watch.CarAsk(log_of(folder)).check(0, ending=True)
    stream.write_text("WATCH 07:31:00 fuel level 9%\n" + "\n".join(ask_lines(capsys)) + "\n")
    assert "car not known" in stream.read_text()
    control.save(cars, {**control.load(cars), "watch": str(stream)})
    monkeypatch.setattr(control, "stop_pid", lambda pid, wait=12: "stopped")
    for argv in (["status"], ["stop"]):
        got = json.loads(out(capsys, "drive", *argv, "--json"))["details"]
        assert got["alerts"] == ["WATCH 07:31:00 fuel level 9%"] and got["car_question"]


def test_the_real_watcher_says_it_before_its_end_and_speaks_nothing(cars):
    folder = made_up_drive(cars, vin="no_vin")
    log = log_of(folder)
    argv = [sys.executable, "-m", "autodiag.drive.watch", str(log), "--speak", "--no-ready-cue", "--watch", "poll=0.05"]
    env = {**os.environ, "AUTODIAG_HOME": str(cars), "AUTODIAG_VOICE": "0", "PYTHONUNBUFFERED": "1"}
    side = drive_watch.summary_path(log)
    side.unlink()
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        until = time.monotonic() + 20
        while not side.exists() and time.monotonic() < until:
            time.sleep(0.05)
        with open(log, "a") as f:
            f.write("1.0,07:30:01,760,0\n")
        time.sleep(1)
        p.send_signal(signal.SIGINT)
        said, err = p.communicate(timeout=20)
    finally:
        p.kill()
    lines = said.splitlines()
    assert [ln.split()[0] for ln in lines] == ["WATCH", "ENDED"], (said, err)


# ------------------------------------------------------------------------------------------------- spoken
@pytest.mark.parametrize(
    ("facts", "words"),
    [
        ({"vin": "no_vin"}, "Drive stopped. I don't know which car it was."),
        ({"vin": "match", "vin_ending": END, "cars": [A]}, "Drive stopped."),
    ],
)
def test_one_sentence_is_spoken_when_the_drive_ends(facts, words, cars, monkeypatch, capsys):
    running(cars, monkeypatch, **facts)
    spoken = []
    monkeypatch.setattr(control, "stop_pid", lambda pid, wait=12: "stopped")
    monkeypatch.setattr(control, "say_cue", lambda w, **k: spoken.append(w))
    out(capsys, "drive", "stop")
    out(capsys, "drive", "stop")
    assert spoken == [words]


# --------------------------------------------------------------------------------------------- the phone server
def test_the_app_hears_that_the_car_is_unknown_and_nothing_of_its_vin(cars, monkeypatch, capsys):
    folder = running(cars, monkeypatch, vin="unknown", vin_ending=END)
    log, t = log_of(folder), [0.0]
    f = gauges.Follower(cars, clock=lambda: t[0], running=lambda st: True)

    def look(row):
        with open(log, "a") as fh:
            fh.write(f"{row},07:30:05,800,30\n")
        t[0] += 3
        f.tick()
        return f.live()

    f.tick()
    was = look(3)
    assert (was["state"], was["car"]) == ("live", None)
    assert was["message"] == "Live. I don't know this car yet. Answer after the drive."
    assert END not in json.dumps([was, f.gauge_list()])
    out(capsys, "car", "file", "car-a", NAME)
    now = look(6)
    assert (now["message"], now["car"], now["drive"]["id"]) == ("Live", {"name": "car-a"}, was["drive"]["id"])
    assert now["gauges_id"] != was["gauges_id"]


@pytest.mark.parametrize(
    "facts",
    [
        {"vin": "no_vin"},
        {"vin": "several", "vin_ending": END, "cars": [A, "vehicles/car-b"]},
        {"typed": A, "vin": "match", "vin_ending": END, "cars": ["vehicles/car-b"]},
        {"unsure": "after_gap", "vin": "match", "vin_ending": END, "cars": ["vehicles/car-b"]},
    ],
)
def test_the_first_name_a_drive_gets_keeps_its_id(facts, cars, monkeypatch, capsys):
    running(cars, monkeypatch, **facts)
    t = [0.0]
    f = gauges.Follower(cars, clock=lambda: t[0], running=lambda st: True)
    f.tick()
    was = f.live()
    out(capsys, "car", "file", "car-a", NAME)
    t[0] += 3
    f.tick()
    now = f.live()
    assert (was["car"], now["car"]) == (None, {"name": "car-a"})
    assert now["drive"]["id"] == was["drive"]["id"] and now["gauges_id"] != was["gauges_id"]


def test_a_name_shown_while_an_answer_was_saved_is_not_forgotten(cars, monkeypatch, capsys):
    folder = running(cars, monkeypatch)
    out(capsys, "car", "file", "car-b", NAME)
    learn(folder, vin="match", vin_ending=END, cars=[A])  # the second try, which the app can have seen
    out(capsys, "car", "file", "car-b", NAME)
    assert unfiled.corrected(cars, log_of(folder)) == "car-b"


def test_a_name_that_was_shown_before_the_car_was_lost_gets_another_id(cars, monkeypatch, capsys):
    folder = running(cars, monkeypatch, vin="match", vin_ending=END, cars=[A])
    t = [0.0]
    f = gauges.Follower(cars, clock=lambda: t[0], running=lambda st: True)
    f.tick()
    was = f.live()
    learn(folder, unsure="lost")
    out(capsys, "car", "file", "car-b", NAME)
    t[0] += 3
    f.tick()
    now = f.live()
    assert (was["car"]["name"], now["car"]["name"]) == ("car-a", "car-b") and now["drive"]["id"] != was["drive"]["id"]


def test_an_answer_given_during_a_look_never_puts_the_old_name_on_the_new_drive(cars, monkeypatch):
    folder = running(cars, monkeypatch, vin="match", vin_ending=END, cars=[A])
    t = [0.0]
    f = gauges.Follower(cars, clock=lambda: t[0], running=lambda st: True)
    f.tick()
    real, todo = unfiled.sure, [cars / "vehicles" / "car-b"]

    def slow(home, log):
        car = real(home, log)
        if todo:  # the user corrects it just after the car was read
            unfiled.answer(cars, folder.name, todo.pop())
        return car

    monkeypatch.setattr(unfiled, "sure", slow)
    seen = []
    for _ in range(3):
        a = f.live()
        seen.append((a["drive"]["id"], a["car"]["name"]))
        t[0] += 3
        f.tick()
    assert [name for _, name in seen] == ["car-a", "car-a", "car-b"]
    assert seen[0] == seen[1] and seen[2][0] != seen[0][0]


def test_a_known_car_is_never_called_unknown_at_the_first_row(cars, monkeypatch):
    folder = running(cars, monkeypatch, vin=None)
    log, t = log_of(folder), [0.0]
    rows = log.read_text()
    log.unlink()
    f = gauges.Follower(cars, clock=lambda: t[0], running=lambda st: True)
    f.tick()
    learn(folder, vin="match", vin_ending=END, cars=[A])  # just before the first row, between two looks
    t[0] += 0.3
    f.tick()
    log.write_text(rows)
    t[0] += 0.3
    f.tick()
    a = f.live()
    assert (a["state"], a["message"], a["car"]) == ("live", "Live", {"name": "car-a"})


def test_the_agent_instructions_name_the_question():
    root = Path(__file__).resolve().parents[1]
    for name in ("src/autodiag/templates/AGENTS.md", "skills/next-step.md"):
        text = (root / name).read_text()
        assert "car_question" in text and "parked" in text, name
