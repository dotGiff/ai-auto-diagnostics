"""The drive parts of the old repo's other tests (test_runtime.py, test_capture.py, test_cue.py), ported to
autodiag.drive: stale PIDs are never signalled, drive files are never overwritten, the watcher's capture alerts and
spoken lines, and `drive stop`'s capture summary. Made-up files in a temp folder; no adapter, no port, no speech."""

import contextlib
import datetime as dt
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

from autodiag.capture import triggers as capture
from autodiag.drive import control as drive
from autodiag.drive import watch as drive_watch
from test_capture import write_capture


def quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(*a)
    return out.getvalue()


@pytest.fixture
def vdir(tmp_path):
    d = tmp_path / "vehicles" / "demo-car"
    (d / "logs").mkdir(parents=True)
    return d


@pytest.fixture
def bg():
    procs = []

    def start(argv):
        p = subprocess.Popen(argv)
        procs.append(p)
        return p

    yield start
    for p in procs:
        if p.poll() is None:
            p.kill()
            p.wait()


def write_state(vdir, **pids):
    drive.save(
        vdir.parents[1],
        {"started": "2099-01-01 10:00:00", "log": str(vdir / "logs/none.csv"), "boot_id": drive.boot_id(), **pids},
    )


# ------------------------------------------------------------------- stale PIDs (logs/.drive.json after a power cut)
def test_stop_never_signals_a_reused_pid_and_always_rewrites_state(vdir, bg):
    stranger = bg(["sleep", "30"])
    write_state(vdir, log_pid=stranger.pid, watch_pid=1)  # 1 = init/launchd: PermissionError on kill
    quiet(drive.stop, vdir.parents[1])
    time.sleep(0.3)
    assert stranger.poll() is None, "drive stop signalled an unrelated process"
    st = drive.load(vdir.parents[1])
    assert "stopped" in st and not any(k in st for k in ("log_pid", "watch_pid", "mic_pid"))


def test_stale_state_does_not_block_start(vdir, bg):
    stranger = bg(["sleep", "30"])
    write_state(vdir, log_pid=stranger.pid, watch_pid=1)
    st = drive.load(vdir.parents[1])
    assert not any(drive.ours(st, k) for k in drive.KEYS)


def test_permission_error_is_not_ours():
    with mock.patch.object(drive.os, "kill", side_effect=PermissionError):
        assert not drive.alive(12345)


def test_pid_from_before_a_reboot_is_not_ours(bg):
    p = bg([sys.executable, "-c", "import time; time.sleep(30)", "autodiag.drive.watch"])
    st = {"watch_pid": p.pid, "boot_id": "boot-before-power-cut"}
    with mock.patch.object(drive, "boot_id", return_value="boot-now"):
        assert not drive.ours(st, "watch")
    with mock.patch.object(drive, "boot_id", return_value="boot-before-power-cut"):
        assert drive.ours(st, "watch")


def test_a_process_with_log_in_its_command_line_is_not_our_logger(bg):
    p = bg([sys.executable, "-c", "import time; time.sleep(30)", "autodiag", "log"])
    assert not drive.ours({"log_pid": p.pid}, "log")


def test_stop_still_stops_its_own_process(vdir, bg):
    p = bg([sys.executable, "-c", "import time; time.sleep(30)", "autodiag.drive.watch"])
    time.sleep(0.3)
    write_state(vdir, watch_pid=p.pid)
    quiet(drive.stop, vdir.parents[1])
    assert p.poll() is not None, "drive stop left its own watcher running"


def test_one_failing_stop_does_not_crash_or_skip_state(vdir):
    write_state(vdir, log_pid=999999, watch_pid=999998)
    with (
        mock.patch.object(drive, "ours", return_value=True),
        mock.patch.object(drive, "alive", return_value=True),
        mock.patch.object(drive.os, "kill", side_effect=PermissionError("not permitted")),
    ):
        quiet(drive.stop, vdir.parents[1])
    st = drive.load(vdir.parents[1])
    assert "stopped" in st and "log_pid" not in st


# ------------------------------------------------------------------- drive file names
def test_free_stem_skips_any_existing_drive_file(vdir):
    now = dt.datetime(2099, 1, 1, 10, 59)
    (vdir / "logs/2099-01-01_test_drive_1059.csv").write_text("x")
    (vdir / "logs/2099-01-01_test_drive_1059_2_watch.txt").write_text("x")
    (vdir / "logs/2099-01-01_test_drive_1059_3.summary.txt").write_text("x")
    assert drive.free_stem(vdir / "logs", now).name == "2099-01-01_test_drive_1059_4"


def test_start_logger_writes_the_file_the_watcher_watches(vdir):
    calls = []

    def fake_spawn(argv, out_path, cwd, err_path=None):
        calls.append(argv)
        if "--out" in argv:  # the logger: write where it's told
            Path(argv[argv.index("--out") + 1]).write_text("t_s,wall\n" + "1,10:59:00\n" * 40)
        return 4242 + len(calls)

    now = dt.datetime.now()
    (vdir / "logs" / f"{now:%Y-%m-%d}_test_drive_{now:%H%M}.csv").write_text("earlier")
    with (
        mock.patch.object(drive, "spawn", fake_spawn),
        mock.patch.object(drive, "alive", return_value=True),
        mock.patch.object(drive.time, "sleep"),
    ):
        quiet(lambda: drive.start(vdir.parents[1], vdir, hours=0.01))
    st = drive.load(vdir.parents[1])
    log_argv, watch_argv = calls
    assert Path(log_argv[log_argv.index("--out") + 1]) == Path(st["log"])
    assert Path(watch_argv[len(drive.WATCHER)]) == Path(st["log"])
    assert st["log"].endswith("_2.csv") or dt.datetime.now().minute != now.minute
    assert any("test_drive_" in x for x in log_argv)  # the test name keeps "drive": fast speed PIDs


# ------------------------------------------------------------------- captures (old test_capture.py)
def test_watch_alerts_once_with_the_spoken_line(vdir, monkeypatch):
    log = vdir / "logs" / "d_test_drive.csv"
    log.write_text("t_s,wall,rpm\n", encoding="utf-8")
    seen = capture.CaptureWatch(log)
    assert seen.new() == []
    _, p = write_capture(vdir, name="d_test_drive")
    w = drive_watch.Watch(dict(drive_watch.DEFAULTS), speak=True)
    spoken = []
    monkeypatch.setattr("autodiag.voice.voice_enabled", lambda: True)
    monkeypatch.setattr("autodiag.voice.speak", lambda m, wait=False: spoken.append(m) or True)
    with contextlib.redirect_stdout(io.StringIO()) as out:
        for c in seen.new():
            w.capture(c)
        for c in seen.new():  # second poll: nothing again
            w.capture(c)
    lines = out.getvalue().splitlines()
    assert len(lines) == 2  # the alert, then the spoken words as a CUE line
    assert lines[0].startswith("ALERT ") and "P0301" in lines[0] and p.name in lines[0]
    assert lines[1].endswith(" New engine code. Saved.") and lines[1].startswith("CUE ")
    assert spoken == ["New engine code. Saved."]


def test_watch_does_not_speak_without_speak(vdir, monkeypatch):
    log, _ = write_capture(vdir)
    w = drive_watch.Watch(dict(drive_watch.DEFAULTS), speak=False)
    spoken = []
    monkeypatch.setattr("autodiag.voice.speak", lambda m, wait=False: spoken.append(m))
    with contextlib.redirect_stdout(io.StringIO()) as out:
        for c in capture.CaptureWatch(log, from_end=False).new():
            w.capture(c)
    assert spoken == [] and "CUE" not in out.getvalue()


def test_stop_lists_captures_and_finishes_open_ones(vdir):
    log, p = write_capture(vdir)
    drive.save(vdir.parents[1], {"started": "2099-01-01 12:00:00", "log": str(log)})
    text = quiet(drive.stop, vdir.parents[1])
    assert "Captures: 1" in text and p.name in text and "P0301" in text and "cut short" in text
    assert json.loads(p.read_text(encoding="utf-8"))["status"] == "cut_short"


def test_stop_says_when_the_code_watch_stopped(vdir):
    log, _ = write_capture(vdir)
    capture.write_codes_off(log, "12:03:10", "couldn't read the codes after the adapter came back")
    drive.save(vdir.parents[1], {"started": "2099-01-01 12:00:00", "log": str(log)})
    assert (
        "Captures stopped: code watch off from 12:03:10: couldn't read the codes after the adapter came back. "
        "Codes that set after that weren't captured" in quiet(drive.stop, vdir.parents[1])
    )


# ------------------------------------------------------------------- spoken lines (old test_cue.py)
def test_watch_voice_off_prints_once(monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    w = drive_watch.Watch(dict(drive_watch.DEFAULTS), speak=True)
    out = quiet(w.alert, "12:00:00 coolant 112 °C", "Engine overheating.")
    assert out.count("Engine overheating.") == 1 and ">>" not in out
    assert any(ln.startswith("CUE ") and ln.endswith(" Engine overheating.") for ln in out.splitlines())


def test_watch_speak_prints_the_spoken_words_and_a_failure_never_stops_it(monkeypatch):
    monkeypatch.setattr("autodiag.voice.voice_enabled", lambda: True)
    spoken = []
    monkeypatch.setattr("autodiag.voice.speak", lambda m, wait=False: spoken.append(m) or True)
    w = drive_watch.Watch(dict(drive_watch.DEFAULTS), speak=True)
    assert "Data back." in quiet(w.say, "Data back.") and spoken == ["Data back."]

    def broken(m, wait=False):
        raise OSError("x")

    monkeypatch.setattr("autodiag.voice.speak", broken)
    assert "Logging. Drive when ready." in quiet(w.say, "Logging. Drive when ready.")


def test_watch_without_speak_prints_no_cue(monkeypatch):
    spoken = []
    monkeypatch.setattr("autodiag.voice.speak", lambda m, wait=False: spoken.append(m))
    w = drive_watch.Watch(dict(drive_watch.DEFAULTS), speak=False)
    assert quiet(w.say, "Data back.") == "" and spoken == []


def test_drive_code_speaks_only_through_say_cue():
    src = Path(drive.__file__).parent
    for name in ("control.py", "watch.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert "speak(" not in text.replace("say_cue(", ""), name


def test_watch_stays_on_while_the_logger_is_paused(tmp_path):
    """An adapter outage: the logger is alive and retrying (its heartbeat file), so no rows for longer than end=2 is
    not the end of the drive; the watcher ends only once the heartbeat goes stale."""
    import os
    import threading

    log = tmp_path / "2099-01-01_test_drive.csv"
    log.write_text("t_s,wall,rpm,coolant_C\n", encoding="utf-8")
    p = subprocess.Popen(
        [*drive.WATCHER, str(log), "--watch", "stall=1", "end=2", "poll=0.2"],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "AUTODIAG_VOICE": "0"},
    )
    try:
        side, deadline = drive_watch.summary_path(log), time.monotonic() + 20
        while "WATCHING" not in (side.read_text(encoding="utf-8") if side.exists() else ""):
            assert time.monotonic() < deadline, "the watcher never started"
            time.sleep(0.05)
        for i in range(3):
            with log.open("a") as f:
                f.write(f"{i},12:00:0{i},800,90\n")
            time.sleep(0.4)
        stop = threading.Event()

        def beat():  # the logger's lost branch: one heartbeat per retry
            while not stop.is_set():
                capture.mark_paused(log, "12:00:03")
                stop.wait(0.5)

        th = threading.Thread(target=beat)
        th.start()
        time.sleep(5)  # the outage: no rows for well over end=2
        capture.write_codes_off(log, "12:00:03", "couldn't read the codes after the adapter came back")
        time.sleep(1)
        alive = p.poll() is None
        stop.set()
        th.join()
        old = time.time() - capture.PAUSED_FRESH_S - 1  # the logger died: its heartbeat goes stale
        os.utime(capture.paused_path(log), (old, old))
        out = p.communicate(timeout=15)[0]
    finally:
        if p.poll() is None:
            p.kill()
            p.communicate()
    assert alive, out
    assert "the adapter isn't answering and the logger keeps retrying" in out
    assert "ALERT code watch off from 12:00:03" in out
    assert out.index("code watch off") < out.index("\nENDED ")


def test_a_bad_voice_setting_never_stops_a_cue(monkeypatch, capsys):
    from autodiag.voice import say_cue

    monkeypatch.setenv("AUTODIAG_VOICE", "maybe")
    assert say_cue("Data back.") is False
    assert capsys.readouterr().out.rstrip().endswith(" Data back.")


def test_children_get_an_absolute_data_home_and_no_imports_from_the_car_folder(vdir, monkeypatch):
    seen = {}

    class FakePopen:
        def __init__(self, argv, **kw):
            seen.update(kw, argv=argv)
            self.pid = 1234

    monkeypatch.setenv("AUTODIAG_HOME", "rel-home")
    monkeypatch.setattr(drive.subprocess, "Popen", FakePopen)
    drive.spawn([*drive.WATCHER, "x.csv"], vdir / "logs" / "w.txt", vdir)
    assert Path(seen["env"]["AUTODIAG_HOME"]).is_absolute()
    assert seen["argv"][1] == "-P" and drive.AUTODIAG[1] == "-P"
