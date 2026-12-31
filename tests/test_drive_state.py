"""Ticket 31's QA findings, fixed in ticket 32: the watcher's stderr stays off the agent stream, and logs/.drive.json
is written atomically and a corrupt one is never read as "no drive". A made-up car; no adapter."""

import json
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from autodiag.cli import main
from autodiag.drive import auto, control
from fake_adapter import FAKE_PORT

TESTS = Path(__file__).resolve().parent


@pytest.fixture
def car(data_home, monkeypatch, capsys):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    assert main(["car", "new", "demo-car", "--year", "2001", "--make", "Testmake", "--model", "Demo"]) == 0
    capsys.readouterr()
    vdir = data_home / "vehicles" / "demo-car"
    (vdir / "logs").mkdir(exist_ok=True)
    return vdir


def run(capsys, *argv):
    code = main(["drive", *argv, "--vehicle", "demo-car", "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_spawn_keeps_stderr_out_of_the_stream(tmp_path):
    out, err = tmp_path / "x_watch.txt", tmp_path / "x_watch.err"
    code = "import sys; print('ALERT 10:00:00 made-up'); print('(not spoken: no voice)', file=sys.stderr)"
    pid = control.spawn([sys.executable, "-c", code], out, tmp_path, err_path=err)
    deadline = time.monotonic() + 10
    while control.alive(pid):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert out.read_text() == "ALERT 10:00:00 made-up\n"
    assert err.read_text() == "(not spoken: no voice)\n"


def test_spawn_without_err_path_still_merges(tmp_path):
    out = tmp_path / "x_obd.out"
    pid = control.spawn([sys.executable, "-c", "import sys; print('a'); print('b', file=sys.stderr)"], out, tmp_path)
    deadline = time.monotonic() + 10
    while control.alive(pid):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert sorted(out.read_text().split()) == ["a", "b"]


def test_start_sends_the_watchers_stderr_to_its_own_file(car, monkeypatch, capsys):
    calls = []

    def fake_spawn(argv, out_path, cwd, err_path=None):
        calls.append((argv, out_path, err_path))
        if "--out" in argv:
            Path(argv[argv.index("--out") + 1]).write_text("t_s,wall,rpm\n" + "1,10:00:00,750\n" * 40)
        return 4242

    monkeypatch.setattr(control, "spawn", fake_spawn)
    monkeypatch.setattr(control, "alive", lambda pid: True)
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    from autodiag.commands import drive as drive_cmd

    monkeypatch.setattr(drive_cmd, "find_ports", lambda s: ["/dev/x"])
    code, out = run(capsys, "start", "--hours", "0.01")
    assert code == 0, out
    (watch,) = [c for c in calls if any("autodiag.drive.watch" in a for a in c[0])]
    assert watch[1].endswith("_watch.txt") and watch[2].endswith("_watch.err")
    (log,) = [c for c in calls if "--out" in c[0]]
    assert log[2] is None  # the logger's own output file still has both
    assert control.load(car.parents[1])["watch_err"] == watch[2]


@pytest.mark.parametrize("body", ["{", "", "[1]", "null"])
def test_a_corrupt_state_file_is_refused_not_read_as_no_drive(car, capsys, body, monkeypatch):
    monkeypatch.setenv("AUTODIAG_PORT", FAKE_PORT)  # a port exists: start gets past its adapter check
    path = control.state_path(car.parents[1])
    path.write_text(body)
    for action in ("start", "stop", "status"):
        code, out = run(capsys, action)
        assert (code, out["error"]) == (4, "bad_drive_state"), (action, out)
        assert str(path) in out["fix"] and "delete" in out["fix"]
    assert path.read_text() == body  # left as it is for the owner to look at
    assert not list((car / "logs").glob("*_test_drive_*.csv"))  # no second logger


def test_the_watcher_leaves_a_corrupt_drive_state_alone(car):
    control.state_path(car.parents[1]).write_text("{")
    dc = auto.DriveControl(car.parents[1])
    assert dc.is_running() and not dc.started_by_watcher() and dc.latest_row() is None


def test_save_is_atomic(car):
    control.save(car.parents[1], {"started": "2099-01-01 10:00:00"})
    with mock.patch.object(control.os, "replace", side_effect=OSError("power cut")), pytest.raises(OSError):
        control.save(car.parents[1], {"started": "2099-01-01 11:00:00"})
    assert control.load(car.parents[1]) == {"started": "2099-01-01 10:00:00"}
    assert control.load(car) is None  # nothing there


def test_the_watcher_logs_an_unreadable_drive_state_once(car):
    control.state_path(car.parents[1]).write_text("{")
    lines = []
    dc = auto.DriveControl(car.parents[1], log=lines.append)
    assert dc.is_running() and dc.is_running()
    assert len(lines) == 1 and "delete" in lines[0]
    control.state_path(car.parents[1]).write_text("{}")
    assert not dc.is_running()
    control.state_path(car.parents[1]).write_text("{")
    dc.is_running()
    assert len(lines) == 2  # said again after it read once


def test_stop_lists_the_watch_err_file(car, monkeypatch):
    log = car / "logs" / "2099-01-01_test_drive_1000.csv"
    log.write_text("t_s,wall\n")
    err = car / "logs" / "2099-01-01_test_drive_1000_watch.err"
    err.write_text("(not spoken: made-up)\n")
    watch = car / "logs" / "2099-01-01_test_drive_1000_watch.txt"
    watch.write_text("")
    control.save(
        car.parents[1], {"started": "2099-01-01 10:00:00", "log": str(log), "watch": str(watch), "watch_err": str(err)}
    )
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    d = control.stop(car.parents[1])
    assert str(err) in control.files_of(d)


def test_an_unreadable_drive_state_is_the_only_line_the_watcher_logs(car):
    control.state_path(car.parents[1]).write_text("{")
    lines = []
    w = auto.Watcher(
        dict(auto.DEFAULTS),
        open_adapter=lambda: None,
        drive=auto.DriveControl(car.parents[1], log=lines.append),
        log=lines.append,
        port_busy=lambda: False,
    )
    w.tick()
    assert w.state == "manual"
    assert len(lines) == 1 and "can't be read" in lines[0], lines
    assert not any("started by hand" in ln for ln in lines), lines
