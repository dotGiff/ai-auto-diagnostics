"""Ticket 31: `autodiag drive start|status|stop|mics` end to end, and the watcher's two outputs.

The logger runs as a real child process (`autodiag log`) against the fake car in tests/fake_autodiag.py, so every
command it sends passes the read-only guard. The watcher replays a made-up drive (tests/fixtures/drive). No real
adapter, car or microphone, and voice is off.
"""

import csv
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autodiag import config
from autodiag.cli import main
from autodiag.drive import control
from autodiag.drive import watch as drive_watch
from fake_adapter import FAKE_PORT

TESTS = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("drive_fixtures", TESTS / "fixtures" / "drive" / "make_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)


@pytest.fixture
def car(data_home, monkeypatch, capsys):
    """A made-up owned car in a temp data home, the fake adapter's port, voice off, and the logger pointed at the
    fake car."""
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    monkeypatch.setenv("AUTODIAG_PORT", FAKE_PORT)
    monkeypatch.setattr(control, "AUTODIAG", [sys.executable, str(TESTS / "fake_autodiag.py")])
    assert main(["car", "new", "demo-car", "--year", "2001", "--make", "Testmake", "--model", "Demo"]) == 0
    capsys.readouterr()
    vdir = data_home / "vehicles" / "demo-car"
    yield vdir
    st = control.load(vdir.parents[1]) or {}  # a failed test never leaves a logger or watcher running
    for k in control.KEYS:
        if control.ours(st, k):
            control.stop_pid(st[k + "_pid"], wait=3)


def run(capsys, *argv):
    code = main(["drive", *argv, "--vehicle", "demo-car", "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def test_replay_puts_no_summary_line_on_the_agent_stream(tmp_path):
    """A made-up drive replayed through the watcher: the overheating ALERT is on the agent stream (stdout), every
    SUMMARY line is in logs/<drive>.summary.txt and none is on the stream."""
    log = tmp_path / "2099-01-01_test_drive_1100.csv"  # made after the watcher starts: it reads from row 1
    proc = subprocess.Popen(
        [
            *control.WATCHER,
            str(log),
            "--speak",
            "--every",
            "0.3",
            "--watch",
            "poll=0.05",
            "end=1",
            "stall=0.8",
            "first=10",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=dict(os.environ, AUTODIAG_VOICE="0"),
    )
    try:
        side_file = drive_watch.summary_path(log)
        deadline = time.monotonic() + 20
        while "waiting for file" not in (side_file.read_text(encoding="utf-8") if side_file.exists() else ""):
            assert time.monotonic() < deadline, "the watcher never started"
            time.sleep(0.05)
        rows = fx.replay_rows(secs=120)
        with open(log, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(fx.REPLAY_COLUMNS)
        for i in range(0, len(rows), 60):  # in a few batches, so several summaries fall due
            time.sleep(0.4)
            with open(log, "a", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows[i : i + 60])
        stream = proc.communicate(timeout=30)[0]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    side = drive_watch.summary_path(log).read_text(encoding="utf-8")
    assert proc.returncode == 0
    assert "SUMMARY" not in stream
    assert "ALERT 10:01:02 coolant 115" in stream
    assert "CUE " in stream and "Engine overheating, 115 degrees. Pull over safely." in stream
    assert "ENDED " in stream
    assert side.count("SUMMARY ") >= 1  # how many depends on how the watcher's polls fall
    assert all(ln.startswith(("WATCHING ", "MOVING ", "SUMMARY ")) for ln in side.splitlines())


def test_watcher_stopped_like_drive_stop_writes_one_ended_line(tmp_path):
    """`drive stop` ends the watcher with SIGINT: it writes ENDED with the totals, once, and exits 0."""
    log = tmp_path / "2099-01-01_test_drive_1200.csv"
    proc = subprocess.Popen(
        [*control.WATCHER, str(log), "--watch", "poll=0.05", "first=60"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=dict(os.environ, AUTODIAG_VOICE="0"),
    )
    try:
        side_file = drive_watch.summary_path(log)
        deadline = time.monotonic() + 20
        while "waiting for file" not in (side_file.read_text(encoding="utf-8") if side_file.exists() else ""):
            assert time.monotonic() < deadline, "the watcher never started"
            time.sleep(0.05)
        with open(log, "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(fx.REPLAY_COLUMNS)
            csv.writer(f).writerows(fx.replay_rows(secs=30))
        deadline = time.monotonic() + 20
        while "MOVING" not in side_file.read_text(encoding="utf-8"):
            assert time.monotonic() < deadline, "the watcher never read the rows"
            time.sleep(0.05)
        proc.send_signal(signal.SIGINT)  # what control.stop_pid sends first
        stream = proc.communicate(timeout=10)[0]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == 0
    assert stream.count("ENDED ") == 1, stream
    ended = next(ln for ln in stream.splitlines() if ln.startswith("ENDED "))
    assert ended.startswith("ENDED drive stopped; watched ") and " rows, max " in ended
    assert "Traceback" not in stream


def test_start_status_stop_end_to_end(car, capsys):
    code, out = run(capsys, "start", "--hours", "0.01")
    assert code == 0, out
    d = out["details"]
    assert d["running"] == {"log": True, "watch": True}
    log = Path(d["log"])
    assert log.parents[2] == car.parents[1] / "unfiled" and log.name.endswith(".csv") and "_test_drive_" in log.name
    assert str(log) in out["files"]
    assert json.loads(Path(d["start_json"]).read_text())["reason"] == "manual"

    code, out = run(capsys, "start")
    assert code == 2 and out["error"] == "drive_running"

    time.sleep(1.5)
    code, out = run(capsys, "status")
    assert code == 0
    st = out["details"]
    assert st["state"] == "running" and st["running"]["log"] and st["rows"] > 0
    assert st["latest"]["speed_kph"] == "40"

    code, out = run(capsys, "stop")
    assert code == 0, out
    d = out["details"]
    assert d["processes"]["log"] in ("stopped", "already stopped")
    assert not log.exists()  # filed under the car named for it: this one gives no VIN
    log = car / "logs" / log.name
    assert (d["log"], d["car"], d["known_by"], d["waiting"]) == (str(log), "demo-car", "typed", False)
    assert d["rows"] > 0 and str(log) in out["files"]
    state = control.load(car.parents[1])
    assert state["stopped"] and not any(k.endswith("_pid") for k in state)
    with open(log, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    assert header[:2] == ["t_s", "wall"] and "speed_kph" in header

    code, out = run(capsys, "status")
    assert code == 0 and out["details"]["state"] == "stopped"
    # a normal stop ends the watcher: its ENDED line is on the agent stream, once
    assert Path(d["watch"]).read_text(encoding="utf-8").count("ENDED ") == 1


def test_a_second_stop_says_no_drive_is_running(car, capsys, monkeypatch):
    code, out = run(capsys, "start", "--hours", "0.01")
    assert code == 0, out
    code, out = run(capsys, "stop")
    assert code == 0
    watch = Path(out["details"]["watch"])
    state = control.load(car.parents[1])
    spoken = []
    monkeypatch.setattr(control, "say_cue", lambda words, **k: spoken.append(words))
    code, out = run(capsys, "stop")
    assert code == 0, out
    assert spoken == []  # no second "Drive stopped."
    d = out["details"]
    assert d["state"] == "stopped" and d["running"] == {} and d["stopped"] == state["stopped"]
    assert d == run(capsys, "status")[1]["details"]  # one shape for a stopped drive: stop again and status
    assert d["trigger"] == state["trigger"]
    assert control.load(car.parents[1]) == state  # nothing rewritten
    assert watch.read_text(encoding="utf-8").count("ENDED ") == 1
    assert main(["drive", "stop", "--vehicle", "demo-car"]) == 0
    text = "".join(capsys.readouterr())
    assert "No drive is running" in text and "stopped:" not in text


def test_logger_that_cannot_open_the_adapter_leaves_nothing_running(car, capsys):
    code, out = run(capsys, "start", "--port", "/dev/autodiag-no-such-port")
    assert code == 3 and out["error"] == "logger_failed"
    assert "autodiag probe" in out["fix"]
    state = control.load(car.parents[1])
    assert state["stopped"] == "start failed" and not any(k.endswith("_pid") for k in state)


def test_stop_with_no_drive_names_the_fix(car, capsys):
    code, out = run(capsys, "stop")
    assert code == 2 and out["error"] == "no_drive" and "drive start" in out["fix"]
    code, out = run(capsys, "status")
    assert code == 0 and out["details"] == {"state": "none", "car_question": None}


def test_mic_without_ffmpeg_starts_nothing(car, capsys, monkeypatch):
    monkeypatch.setattr(control.shutil, "which", lambda exe: None)
    code, out = run(capsys, "start", "--mic")
    assert code == 2 and out["error"] == "no_ffmpeg" and "ffmpeg" in out["fix"]
    assert control.load(car.parents[1]) is None
    assert not list((car / "logs").glob("*_start.json")) if (car / "logs").exists() else True


def spawned(monkeypatch):
    calls = []

    def fake_spawn(argv, out_path, cwd, err_path=None):
        calls.append(argv)
        if "--out" in argv:
            Path(argv[argv.index("--out") + 1]).write_text("t_s,wall\n" + "1,10:59:00\n" * 40)
        return 4242 + len(calls)

    monkeypatch.setattr(control, "spawn", fake_spawn)
    monkeypatch.setattr(control, "alive", lambda pid: True)
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    return calls


def test_drive_settings_come_from_config_toml(car, capsys, monkeypatch):
    cfg = config.load_file(car.parents[1])
    assert cfg["drive"] == {}  # init writes the keys commented out
    (car.parents[1] / "config.toml").write_text('[drive]\nhours = 2\ncue_minutes = 15\nmic = "3"\n')
    monkeypatch.setattr(control.shutil, "which", lambda exe: "/usr/bin/" + exe)
    calls = spawned(monkeypatch)
    code, out = run(capsys, "start", "--mic")
    assert code == 0, out
    logger = next(c for c in calls if "log" in c)
    assert logger[logger.index("log") + 2] == "7200"
    watcher = next(c for c in calls if "autodiag.drive.watch" in c)
    assert watcher[watcher.index("--drive-cue") + 1] == "15"
    mic = next(c for c in calls if c[0].endswith("ffmpeg"))
    assert any(a.endswith("3") for a in mic[mic.index("-i") + 1 : mic.index("-i") + 2])


def test_drive_env_vars_beat_config_and_flags_beat_both(car, capsys, monkeypatch):
    (car.parents[1] / "config.toml").write_text("[drive]\nhours = 2\n")
    monkeypatch.setenv("AUTODIAG_DRIVE_HOURS", "1")
    calls = spawned(monkeypatch)
    assert run(capsys, "start")[0] == 0
    logger = next(c for c in calls if "log" in c)
    assert logger[logger.index("log") + 2] == "3600"
    control.save(car.parents[1], {**control.load(car.parents[1]), "stopped": "x"})
    calls.clear()
    assert run(capsys, "start", "--hours", "0.5")[0] == 0
    logger = next(c for c in calls if "log" in c)
    assert logger[logger.index("log") + 2] == "1800"


@pytest.mark.parametrize("argv", [("--hours", "0"), ("--drive-cue", "-1")])
def test_bad_numbers_are_usage_errors(car, capsys, argv):
    code, out = run(capsys, "start", *argv)
    assert code == 2 and out["error"] == "bad_number"


def test_mics_lists_devices(car, capsys, monkeypatch):
    monkeypatch.setattr(control, "list_mics", lambda: [("0", "Made-up USB mic")])
    code, out = run(capsys, "mics")
    assert code == 0 and out["details"] == [{"mic": "0", "name": "Made-up USB mic"}]


def test_mic_that_fails_is_an_error_while_the_drive_keeps_logging(car, capsys, monkeypatch):
    monkeypatch.setattr(control.shutil, "which", lambda exe: "/usr/bin/" + exe)
    calls = spawned(monkeypatch)
    monkeypatch.setattr(control, "alive", lambda pid: pid != 4242 + 3)  # the third start, the mic, died
    code, out = run(capsys, "start", "--mic", "9")
    assert code == 2 and out["error"] == "mic_failed" and "drive mics" in out["fix"]
    assert len(calls) == 3
    state = control.load(car.parents[1])
    assert state["log_pid"] and "stopped" not in state  # the drive itself runs on
    assert json.loads(Path(state["start_json"]).read_text())["recording_started"] == state["start_hms"]


@pytest.mark.parametrize(
    "argv,flag",
    [
        (("status", "--hours", "1"), "--hours"),
        (("stop", "--mic"), "--mic"),
        (("start", "--no-watch", "--evap"), "--evap"),
    ],
)
def test_flags_the_action_does_not_use_are_refused(car, capsys, argv, flag):
    code, out = run(capsys, *argv)
    assert code == 2 and out["error"] == "bad_flag" and flag in out["cause"]


def test_hours_under_a_second_is_a_usage_error(car, capsys):
    code, out = run(capsys, "start", "--hours", "0.0001")
    assert code == 2 and out["error"] == "bad_number"


@pytest.mark.parametrize("argv", [("start", "--hours", "inf"), ("start", "--drive-cue", "nan")])
def test_numbers_that_are_not_finite_are_refused(car, capsys, argv):
    code, out = run(capsys, *argv)
    assert code == 2 and out["error"] == "bad_number"


def test_a_zero_flag_on_the_wrong_action_is_still_refused(car, capsys):
    code, out = run(capsys, "status", "--hours", "0")
    assert code == 2 and out["error"] == "bad_flag"
