"""Ticket 32: `autodiag drive auto run|status|settings` through the CLI, and a watcher-started `drive start`.

A made-up car in a temp data home and the fake adapter (tests/fake_adapter.py); no real adapter, car or service.
"""

import functools
import json
import os
import sys
import tomllib
from pathlib import Path

import pytest

from autodiag.cli import main
from autodiag.drive import auto, control
from fake_adapter import FAKE_PORT, REPLIES, install

TESTS = Path(__file__).resolve().parent


@pytest.fixture
def car(data_home, monkeypatch, capsys):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    monkeypatch.setattr(control, "AUTODIAG", [sys.executable, str(TESTS / "fake_autodiag.py")])
    assert main(["car", "new", "demo-car", "--year", "2001", "--make", "Testmake", "--model", "Demo"]) == 0
    capsys.readouterr()
    vdir = data_home / "vehicles" / "demo-car"
    yield vdir
    st = control.load(vdir) or {}
    for k in control.KEYS:
        if control.ours(st, k):
            control.stop_pid(st[k + "_pid"], wait=3)


def run(capsys, *argv):
    code = main(["drive", *argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_settings_show_change_and_refuse(data_home, capsys):
    code, out = run(capsys, "auto", "settings")
    assert code == 0 and out["details"]["settings"]["stop_after_s"] == {"value": 60, "default": True}
    assert out["files"] == []
    code, out = run(capsys, "auto", "settings", "stop_after_s=600", "probe_every_s=300")
    assert code == 0 and out["details"]["settings"]["stop_after_s"] == {"value": 600, "default": False}
    cfg = data_home / "config.toml"
    assert out["files"] == [str(cfg)]
    assert tomllib.loads(cfg.read_text())["drive"]["auto"] == {"stop_after_s": 600, "probe_every_s": 300}
    before = cfg.read_text()
    code, out = run(capsys, "auto", "settings", "start_v=99")
    assert code == 2 and out["error"] == "bad_setting" and "start_v" in out["cause"]
    assert cfg.read_text() == before  # nothing saved


def test_bad_usage_names_the_fix(data_home, capsys):
    for argv, error in (
        (("auto",), "bad_usage"),
        (("auto", "go"), "bad_usage"),
        (("auto", "status", "x=1"), "bad_usage"),
        (("auto", "status", "--port", FAKE_PORT), "bad_flag"),
        (("status", "extra"), "bad_usage"),
        (("auto", "status", "--hours", "2"), "bad_flag"),
    ):
        code, out = run(capsys, *argv)
        assert (code, out["error"]) == (2, error), argv
        assert "autodiag drive" in out["fix"] or "without" in out["fix"]


def test_status_before_any_run(car, capsys):
    code, out = run(capsys, "auto", "status", "--vehicle", "demo-car")
    assert code == 0
    d = out["details"]
    assert d["state"] is None and d["missed"] == [] and d["log_lines"] == []


def test_run_polls_the_fake_adapter_then_status_reports_it(car, capsys, monkeypatch):
    """Two parked polls against the fake adapter (12.4 V, key off: ATRV only), then Ctrl-C."""
    opened = install(monkeypatch)
    monkeypatch.setattr(auto, "port_busy", lambda **_: False)  # the real check reads /proc on Linux; tested on its own
    auto._baud[0] = None

    def two_ticks(self, state_path=None, boot=None):
        for _ in range(2):
            self.tick()
            auto.write_state(Path(state_path), {**self.status(), "boot_id": boot})
        raise KeyboardInterrupt

    monkeypatch.setattr(auto.Watcher, "run", two_ticks)
    code, out = run(capsys, "auto", "run", "--vehicle", "demo-car")
    assert code == 0, out
    assert out["details"] == {"sub": "run", "state": "parked"}
    assert sorted(out["files"]) == sorted(
        [str(car / "logs" / ".auto_drive.json"), str(car / "logs" / "auto_drive.log")]
    )
    poll = ["ATI", "ATDPN", "ATD", "ATE0", "ATL0", "ATS1", "ATH0", "ATRV"]  # known state first (audit A-4)
    assert [s.written for s in opened] == [poll, poll]  # no OBD request with the key off
    assert all(s.closed for s in opened)
    code, out = run(capsys, "auto", "status", "--vehicle", "demo-car")
    d = out["details"]
    assert d["state"] == "parked" and d["last_volts"] == 12.4
    assert any("Watching for key on" in ln for ln in d["log_lines"])
    assert any("auto_drive stopped" in ln for ln in d["log_lines"])


def fake_proc(tmp_path, monkeypatch, held=False):
    """The watcher's real port check, on a made-up /proc: a process of this user whose fd folder can't be read, as
    systemd's (sd-pam) is, and one that can (with the port open: held)."""
    proc = tmp_path / "proc"
    for pid in ("100", "200"):
        (proc / pid / "fd").mkdir(parents=True)
    if held:
        (proc / "200" / "fd" / "3").symlink_to(FAKE_PORT)
    (proc / "100" / "fd").chmod(0)
    monkeypatch.setattr(auto, "port_busy", functools.partial(auto.port_busy, linux=True, windows=False, proc=proc))
    return proc


def ticks(monkeypatch, n):
    """`drive auto run` polls n times, saving its state after each, then stops as on Ctrl-C."""

    def run(self, state_path=None, boot=None):
        for _ in range(n):
            self.tick()
            auto.write_state(Path(state_path), {**self.status(), "boot_id": boot})
        raise KeyboardInterrupt

    monkeypatch.setattr(auto.Watcher, "run", run)


needs_modes = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="POSIX permissions, not root")


@needs_modes
def test_an_unreadable_process_does_not_keep_a_drive_from_starting(car, capsys, monkeypatch, tmp_path):
    """Ticket 49, as under systemd: the real port check, adapter open, `drive start` and logger (a fake car)."""
    install(monkeypatch, {**REPLIES, "ATRV": ["14.2V"]})
    proc = fake_proc(tmp_path, monkeypatch)
    auto._baud[0] = None

    def call(argv, cwd=None, **kw):
        code = main([*argv[argv.index("drive") :], "--json"])
        capsys.readouterr()
        return code

    monkeypatch.setattr(auto.subprocess, "call", call)
    ticks(monkeypatch, 1)
    try:
        code, out = run(capsys, "auto", "run", "--vehicle", "demo-car")
    finally:
        (proc / "100" / "fd").chmod(0o755)
    assert code == 0 and out["details"]["state"] == "driving", out
    st = control.load(car)
    assert control.ours(st, "log") and st["trigger"]["reason"] == "booted_running"
    assert Path(st["log"]).stat().st_size > 200


@needs_modes
def test_status_says_why_the_adapter_cannot_be_reached(car, capsys, monkeypatch, tmp_path):
    opened = install(monkeypatch)
    proc = fake_proc(tmp_path, monkeypatch, held=True)
    ticks(monkeypatch, 2)
    try:
        assert run(capsys, "auto", "run", "--vehicle", "demo-car")[0] == 0
    finally:
        (proc / "100" / "fd").chmod(0o755)
    assert opened == []
    code, out = run(capsys, "auto", "status", "--vehicle", "demo-car")
    problem = out["details"]["adapter_problem"]
    assert code == 0 and "in use by another program" in problem["why"] and problem["since"]
    main(["drive", "auto", "status", "--vehicle", "demo-car"])
    line = f"watcher: couldn't reach the adapter at its last check (since {problem['since']}): The adapter port is in"
    assert line in capsys.readouterr().out


@pytest.mark.parametrize("saved", ["{}", "[]", "junk", '{"adapter_problem": 3}', '{"adapter_problem": {"why": 1}}'])
def test_a_state_file_without_a_reason_reads_as_none(car, capsys, saved):
    (car / "logs").mkdir(exist_ok=True)
    (car / auto.STATE).write_text(saved)
    assert auto.adapter_problem(car) is None
    assert run(capsys, "auto", "status", "--vehicle", "demo-car")[1]["details"]["adapter_problem"] is None


def test_run_with_a_bad_setting_exits_4(car, capsys):
    (car.parent.parent / "config.toml").write_text("[drive.auto]\nstop_v = 14.0\n")
    code, out = run(capsys, "auto", "run", "--vehicle", "demo-car")
    assert (code, out["error"]) == (4, "bad_config")
    assert "stop_v" in (car / "logs" / "auto_drive.log").read_text()


def test_a_watcher_start_is_marked_with_its_trigger(car, capsys, monkeypatch):
    """DriveControl runs the real `drive start` with the trigger: <drive>_start.json and `drive status` say why."""
    monkeypatch.setenv("AUTODIAG_PORT", FAKE_PORT)
    calls = []

    def call(argv, cwd=None, **kw):
        calls.append(argv)
        return main([*argv[argv.index("drive") :], "--json"])

    monkeypatch.setattr(auto.subprocess, "call", call)
    dc = auto.DriveControl(car, ["--hours", "0.01", "--no-watch"])
    from datetime import datetime

    assert dc.start("key_on", datetime(2099, 1, 1, 10, 0, 5), "started at key on (made-up)")
    capsys.readouterr()
    assert dc.is_running() and dc.started_by_watcher()
    st = control.load(car)
    side = json.loads(Path(st["start_json"]).read_text())
    assert (side["reason"], side["at"], side["note"]) == (
        "key_on",
        "2099-01-01 10:00:05",
        "started at key on (made-up)",
    )
    code, out = run(capsys, "status", "--vehicle", "demo-car")
    assert out["details"]["trigger"]["reason"] == "key_on"
    assert dc.stop("engine off")
    capsys.readouterr()
    assert not dc.is_running()


def test_drive_start_output_stays_off_the_watchers_stdout(car, monkeypatch):
    seen = {}
    monkeypatch.setattr(auto.subprocess, "call", lambda argv, **k: seen.update(k) or 0)
    auto.DriveControl(car).stop("engine off")
    assert seen["stdout"] is sys.stderr


def test_drive_start_gets_an_absolute_data_home(car, monkeypatch, tmp_path):
    """The child runs in the car's folder: a relative AUTODIAG_HOME must not resolve there."""
    monkeypatch.chdir(car.parent.parent.parent)
    monkeypatch.setenv("AUTODIAG_HOME", car.parent.parent.name)
    seen = {}
    monkeypatch.setattr(auto.subprocess, "call", lambda argv, **k: seen.update(k) or 0)
    auto.DriveControl(car).stop("engine off")
    assert seen["env"]["AUTODIAG_HOME"] == str(car.parent.parent.resolve())
