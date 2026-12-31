"""Ticket 54: the running drive's state, the key-on watcher's memory and the protocol hint belong to the adapter, so
they are in the data home, not in a car's folder. What autodiag 0.6 left in the cars' folders is carried over.

Made-up cars, a fake clock and the fake adapter; the "running" loggers are idle child processes.
"""

import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from autodiag.adapter import session
from autodiag.cli import main
from autodiag.contract import UserError
from autodiag.drive import auto, control
from fake_adapter import FAKE_PORT, REPLIES, install
from test_auto_drive import NOPACE, OFF, ON, RUN, Car, Rig, max_per_hour, seg
from test_class2_auto import TruckRig

A, B = "demo-car", "other-car"
MISSED = ["2099-01-01 08:00:00", "made-up: 13.4 V, the hour's checks are used"]


@pytest.fixture
def cars(data_home, monkeypatch):
    """A data home with two made-up cars, the first one the default."""
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    monkeypatch.setattr(auto, "port_busy", lambda **_: False)
    for name in (A, B):
        (data_home / "vehicles" / name / "logs").mkdir(parents=True)
    (data_home / "config.toml").write_text(f'[defaults]\nvehicle = "{A}"\n')
    return data_home


@pytest.fixture
def logger():
    """A live process whose command line is the logger's."""
    procs = []

    def start():
        argv = [sys.executable, "-c", "import sys; sys.stdin.read()", "autodiag", "log", "test_drive_0800", "9"]
        procs.append(subprocess.Popen(argv, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL))
        return procs[-1].pid

    yield start
    for p in procs:
        p.stdin.close()
        p.kill()
        p.wait(10)


def logs_of(home, name):
    return home / "vehicles" / name / "logs"


def drive_0_6(home, name, pid, reason="key_on"):
    """The state autodiag 0.6 kept for a drive: in the car's logs/."""
    log = logs_of(home, name) / "2099-01-01_test_drive_0800.csv"
    log.write_text("t_s,wall,rpm,module_V\n0.0,08:00:00,750,14.1\n0.5,08:00:00,760,14.2\n")
    st = {
        "started": "2099-01-01 08:00:00",
        "start_hms": "08:00:00",
        "log": str(log),
        "trigger": {"reason": reason, "at": "2099-01-01 08:00:00", "note": "made-up"},
        "boot_id": control.boot_id(),
        "log_pid": pid,
    }
    control.old_path(log.parent.parent).write_text(json.dumps(st))
    return log


def watcher_0_6(home, name, boot="B", **more):
    """The memory a 0.6 watcher kept for its car: waiting for engine off, on CAN, a charger's level known."""
    st = {
        "state": "parked",
        "armed": False,
        "can": True,
        "last_volts": 12.9,
        "missed": [MISSED],
        "boot_id": boot,
        "updated": "2099-01-01 08:10:00",
        **more,
    }
    path = control.old_path(home / "vehicles" / name, auto.STATE)
    path.write_text(json.dumps(st))
    return path


def snapshot(home):
    return {p: p.read_bytes() for p in (home / "vehicles").rglob("*") if p.is_file()}


def go(capsys, *argv):
    code = main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def ticks(monkeypatch, n):
    def run(self, state_path=None, boot=None):
        self._keep(state_path, boot)
        for _ in range(n):
            self.tick()
            self._keep(state_path, boot)
        raise KeyboardInterrupt

    monkeypatch.setattr(auto.Watcher, "run", run)


# --------------------------------------------------------------------------- a drive running during the update
@pytest.mark.parametrize("name", [A, B])
def test_a_drive_running_during_the_update_works_until_it_ends(cars, capsys, logger, name):
    log = drive_0_6(cars, name, logger())
    code, out = go(capsys, "drive", "status")
    assert code == 0 and out["details"]["state"] == "running" and out["details"]["log"] == str(log)

    code, out = go(capsys, "drive", "start", "--port", FAKE_PORT)  # never a second logger
    assert (code, out["error"]) in ((2, "drive_running"), (3, "no_adapter"))
    with pytest.raises(UserError) as ex:
        control.start(cars, cars / "vehicles" / A)
    assert ex.value.error == "drive_running"

    code, out = go(capsys, "drive", "stop")
    assert code == 0 and out["details"]["processes"]["log"] and str(log) in out["files"]
    code, out = go(capsys, "drive", "status")
    assert code == 0 and out["details"]["state"] == "stopped" and out["details"]["log"] == str(log)
    assert json.loads(control.state_path(cars).read_text())["log"] == str(log)
    code, out = go(capsys, "drive", "stop")
    assert code == 0 and out["details"]["state"] == "stopped"


def test_the_new_watcher_adopts_a_0_6_drive_and_stops_it(cars, logger):
    drive_0_6(cars, B, logger())
    r = Rig([seg(10**6, RUN)])
    dc = auto.DriveControl(cars, log=r.lines.append)
    r.w.drive = dc
    assert dc.is_running() and dc.started_by_watcher() and dc.latest_row()["rpm"] == "760"
    r.w.tick()
    assert r.w.state == "driving" and r.adapters == []  # it never touches the port a drive holds
    control.stop(cars)
    assert not dc.is_running()


def test_a_0_6_drive_that_ended_is_not_the_last_drive(cars, capsys):
    drive_0_6(cars, A, None)
    code, out = go(capsys, "drive", "status")
    assert code == 0 and out["details"] == {"state": "none"}


def test_stop_finishes_a_0_6_drive_whose_logger_already_ended(cars, capsys):
    """It ended by itself after the update (its hours were up): `drive stop` still sums it up, once."""
    log = drive_0_6(cars, A, 2**22 + 12345)
    code, out = go(capsys, "drive", "stop")
    assert code == 0 and out["details"]["log"] == str(log) and out["details"]["rows"] == 2
    code, out = go(capsys, "drive", "stop")
    assert code == 0 and out["details"]["state"] == "stopped"


def test_a_0_6_watcher_running_again_after_going_back_is_the_one_read(cars):
    """Back to 0.6 and updated again: the data home's file is there, but the 0.6 watcher wrote last."""
    (cars / auto.STATE).write_text('{"state": "parked", "updated": "2099-01-01 07:00:00"}')
    os.utime(cars / auto.STATE, (time.time() - 5000,) * 2)
    old = watcher_0_6(cars, A)
    assert auto.state_file(cars) == old
    vdir = cars / "vehicles" / A
    assert control._new_state_path(cars, vdir, "key_on") == control.old_path(vdir)
    os.utime(cars / auto.STATE)
    os.utime(old, (time.time() - 60,) * 2)
    assert auto.state_file(cars) == cars / auto.STATE
    assert control._new_state_path(cars, vdir, "key_on") == control.state_path(cars)


@pytest.mark.parametrize("junk", ["{", "[1]", '{"log": "x", "log_pid": "12"}', '{"log": 5, "log_pid": 1}'])
def test_a_broken_0_6_file_blocks_nothing(cars, logger, junk):
    control.old_path(cars / "vehicles" / A).write_text(junk)
    assert control.load(cars) is None
    log = drive_0_6(cars, B, logger())
    assert control.load(cars)["log"] == str(log)


@pytest.mark.parametrize(
    "trigger,new_watcher,age,old",
    [("key_on", False, 5, True), ("key_on", True, 5, False), (None, False, 5, True), (None, False, 86400, False)],
)
def test_a_drive_a_0_6_watcher_asks_for_is_kept_where_it_looks(cars, monkeypatch, trigger, new_watcher, age, old):
    """`pi update` leaves the 0.6 watcher running until its restart: it finds and stops only what is in its car's
    logs/, and one typed by hand too (else it starts another after `drive stop`). It rewrites its file at every poll."""
    now = time.time()
    os.utime(watcher_0_6(cars, A), (now - age, now - age))
    if new_watcher:
        (cars / auto.STATE).write_text("{}")

    def spawn(argv, out_path, cwd, err_path=None):
        if "--out" in argv:
            Path(argv[argv.index("--out") + 1]).write_text("t_s,wall\n" + "1,10:59:00\n" * 40)
        return 4242

    monkeypatch.setattr(control, "spawn", spawn)
    monkeypatch.setattr(control, "alive", lambda pid: bool(pid))
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    vdir = cars / "vehicles" / A
    control.start(cars, vdir, hours=0.01, trigger=trigger, trigger_at="2099-01-01 08:00:00" if trigger else None)
    assert (control.old_path(vdir).exists(), control.state_path(cars).exists()) == (old, not old)
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    assert control.is_live(control.load(cars))


# --------------------------------------------------------------------------- the watcher's memory
def test_only_missed_drives_and_the_hours_requests_are_copied(cars, capsys, monkeypatch):
    """A 0.6 home with no drive running: the first run copies the record, keeps nothing about the car, and leaves
    every old file as it was."""
    install(monkeypatch)
    auto._baud[0] = None
    other = ["2099-01-02 09:00:00", "made-up: another car's"]
    os.utime(watcher_0_6(cars, B, missed=[other], can=False), (500, 500))
    old = watcher_0_6(cars, A, boot=control.boot_id())  # the last one that ran
    (logs_of(cars, A) / auto.LOG).write_text("2099-01-01 08:00:00 an old line\n")
    (cars / "vehicles" / A / "protocol.json").write_text('{"protocol": "2"}')
    before = snapshot(cars)
    ticks(monkeypatch, 1)
    code, out = go(capsys, "drive", "auto", "run")
    assert code == 0, out
    st = json.loads((cars / auto.STATE).read_text())
    assert [m[:2] for m in st["missed"]] == [MISSED, other]
    assert (st["armed"], st["can"], st["last_volts"]) == (True, False, 12.4)
    assert snapshot(cars) == before
    assert not (cars / session.PROTOCOL_FILE).exists() and session.remembered_protocol(cars) is None
    assert "Carried over from autodiag 0.6: 2 missed drives" in (cars / auto.LOG).read_text()

    control.write_state(old, {"missed": [["2099-01-03 10:00:00", "late"]]})  # never read again
    assert [m[:2] for m in auto.saved_state(cars, control.boot_id())["missed"]] == [MISSED, other]


@pytest.mark.parametrize("same_boot", [True, False])
def test_the_hours_requests_survive_the_update(cars, same_boot):
    r = Rig([seg(600, OFF), seg(10**6, (13.4, False, 0))], settings=NOPACE)
    r.run_until(1200)
    spent = len(r.w.confirms)
    assert spent
    control.write_state(control.old_path(cars / "vehicles" / A, auto.STATE), {**r.w.status(), "boot_id": "B"})
    again = after(r, auto.saved_state(cars, "B" if same_boot else "C"))
    assert len(again.w.confirms) == spent


def after(r, saved):
    """The same fake car, watched by a watcher that starts from `saved`."""
    r.w = auto.Watcher(
        r.w.s,
        open_adapter=r.open_adapter,
        drive=r,
        now=r.clock.now,
        wall=r.clock.wall,
        sleep=r.clock.sleep,
        log=r.lines.append,
        port_busy=lambda: r.busy(),
        saved=saved,
    )
    return r


def test_the_state_is_written_before_the_first_poll(tmp_path):
    r = Rig([seg(10**6, OFF)])
    r.w.tick = lambda: (_ for _ in ()).throw(KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        r.w.run(state_path=tmp_path / auto.STATE, boot="B")
    assert json.loads((tmp_path / auto.STATE).read_text())["boot_id"] == "B"


# --------------------------------------------------------------------------- the adapter moves to another car
class Mover(Rig):
    """The adapter leaves car A at `gone`, and is in car B from `back`. between: what a poll meets on the way."""

    def __init__(self, a, b, gone, back, between="none", settings=None):
        super().__init__(a, settings=settings)
        self.gone, self.back, self.between, self.b = gone, back, between, Car(self.clock, b)

    def open_adapter(self):
        if self.clock.t >= self.back:
            self.car = self.b
        elif self.clock.t >= self.gone:
            if self.between == "none":
                return None
            if self.between == "unplugged":
                raise FileNotFoundError(2, "No such file or directory")
            if self.between == "volts":  # powered by its USB cable: it answers, with no car under it
                self.car = Car(self.clock, [seg(10**9, (0.1, False, 0))])
        return super().open_adapter()


HOW = pytest.mark.parametrize("between", ["none", "unplugged", "volts"])


@HOW
def test_a_running_car_b_gets_its_drive_after_a_hand_stop_on_car_a(between):
    """The watcher waits for car A's engine to go off (the owner stopped its drive by hand). In car B, already
    running, the drive starts all the same."""
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=400, back=700, between=between)
    r.run_until(200)
    assert len(r.starts()) == 1
    r.running = False  # `drive stop` by hand on car A, engine running
    r.run_until(400)
    assert len(r.starts()) == 1 and r.w.armed is False
    r.w.can = True
    r.run_until(690)
    assert r.w.armed is True and r.w.can is False and r.w.last_volts is None
    assert any("forgetting the car it was on" in ln for ln in r.lines)
    r.run_until(760)
    assert len(r.starts()) == 2 and r.starts()[1][1] >= 700, r.lines


@HOW
def test_a_chargers_level_on_car_a_does_not_hide_car_b(between):
    """Car A sat on a charger at 14.2 V, silent; car B runs at the same 14.2 V."""
    a = [seg(300, OFF), seg(10**6, (14.2, False, 0))]
    r = Mover(a, [seg(10**6, RUN)], gone=2000, back=2300, between=between, settings=NOPACE)
    r.run_until(2000)
    assert not r.starts() and r.w.silent
    r.run_until(2360)
    assert len(r.starts()) == 1 and r.starts()[0][1] >= 2300, r.lines


def test_no_car_under_the_adapter_asks_nothing():
    r = Mover([seg(100, OFF)], [seg(10**6, OFF)], gone=100, back=3000, between="volts")
    r.run_until(2900)
    assert [c for t, c, _ in r.sent if t >= 100 and c == "0100"] == []
    assert "isn't in a car" in r.w.status()["adapter_problem"]["why"]


def test_a_short_glitch_forgets_nothing():
    """One or two lost polls are a USB glitch on the same car: a drive stopped by hand stays stopped."""
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=400, back=412)
    r.run_until(200)
    r.running = False
    r.run_until(600)
    assert len(r.starts()) == 1 and r.w.armed is False


def test_a_port_another_command_holds_forgets_nothing():
    r = Rig([seg(100, OFF), seg(10**6, RUN)])
    r.run_until(200)
    r.running = False
    r.run_until(220)
    r.busy = lambda: True  # `autodiag scan` on the same car, for a while
    r.run_until(400)
    r.busy = lambda: False
    real, r.w.open_adapter = r.w.open_adapter, lambda: (_ for _ in ()).throw(OSError(None, "Another autodiag process"))
    r.run_until(600)
    r.w.open_adapter = real
    r.run_until(700)
    assert r.w.armed is False and len(r.starts()) == 1


def test_moves_and_restarts_never_reset_the_hours_limits():
    """The adapter in and out of a car whose voltage always asks for a check, and a restart after each move."""
    r = Rig([seg(10**6, OFF)], settings={"probe_cap_per_h": 2, "confirm_cap_per_h": 3})
    away = [False]
    real = r.w.open_adapter
    r.w.open_adapter = lambda: None if away[0] else real()
    for n in range(1, 60):
        away[0] = n % 2 == 0
        volts = 13.3 + 0.3 * (n % 5)
        r.car = Car(r.clock, [seg(10**6, (volts, False, 0))])
        r.run_until(n * 120)
        opener = r.w.open_adapter
        after(r, json.loads(json.dumps(r.w.status())))
        r.w.open_adapter = opener
    sent = [t for t, _c in r.obd_requests_with_key_off()]
    assert sent and max_per_hour(sent) <= 5


def test_a_running_car_under_start_v_is_asked_once_after_the_move():
    """Car B's smart alternator holds 12.9 V: nothing in its voltage says the engine runs."""
    r = Mover([seg(100, OFF)], [seg(10**6, (12.9, True, 760))], gone=300, back=600)
    r.run_until(660)
    (start,) = r.starts()
    assert start[2] == "car_on" and start[1] >= 600
    parked = Mover([seg(100, OFF)], [seg(10**6, OFF)], gone=300, back=600)
    parked.run_until(3000)
    assert len(parked.obd_requests_with_key_off()) <= 2 and not parked.starts()


def test_that_one_check_leaves_the_reserve_and_waits_for_a_free_one():
    r = Mover([seg(100, OFF)], [seg(10**6, (12.9, True, 760))], gone=300, back=600)
    r.run_until(590)
    cap = r.w.s["confirm_cap_per_h"]
    r.w.confirms = [r.clock.t] * (cap - auto.START_RESERVE)
    r.run_until(3600)
    assert not r.starts() and any("asking whether the car is on" in why for _t, why, *_ in r.w.missed)
    r.run_until(4300)
    assert len(r.starts()) == 1


@pytest.mark.parametrize("found", ["A0", "A6"])
@pytest.mark.parametrize("rows", ["blank", "stopped"])
def test_a_move_while_a_log_runs_reaches_a_class_2_truck(rows, found):
    """Car A is on CAN; during its log the adapter goes to a running truck that the search misses."""
    r = TruckRig([seg(100, OFF), seg(10**6, RUN)])
    r.can, r.found = True, "A6"
    r.run_until(200)
    assert len(r.starts()) == 1
    real = r.latest_row
    r.latest_row = (lambda: {**real(), "rpm": "", "module_V": ""}) if rows == "blank" else (lambda: {"t_s": "9"})
    r.can, r.found = False, found
    t = 200
    while r.running and t < 400:
        t += 1
        r.run_until(t)
    r.latest_row = real
    r.run_until(t + 120)
    assert len(r.starts()) == 2, r.lines


@pytest.mark.parametrize("rows", ["blank", "stopped"])
def test_a_move_during_a_drive_started_by_hand(rows):
    """Car A's hand-started log outlives the move; `drive stop` comes when the adapter is in car B, running."""
    r = Rig([seg(10**6, RUN)], drive_running=True)
    r.run_until(100)
    assert r.w.state == "manual"
    real = r.latest_row
    r.latest_row = (lambda: {**real(), "rpm": "", "module_V": ""}) if rows == "blank" else (lambda: {"t_s": "9"})
    r.run_until(400)
    r.running, r.latest_row = False, real
    r.run_until(500)
    assert len(r.starts()) == 1, r.lines


def test_a_drive_stopped_by_hand_while_the_car_answers_stays_stopped():
    r = Rig([seg(10**6, RUN)], drive_running=True)
    r.run_until(400)
    r.running = False
    r.run_until(2000)
    assert not r.starts() and r.w.armed is False


def test_a_busy_port_between_two_lost_polls_is_no_absence():
    r = Rig([seg(100, OFF), seg(10**6, RUN)])
    r.run_until(200)
    r.running = False  # by hand
    r.run_until(220)
    real, lost = r.w.open_adapter, lambda: None
    r.w.open_adapter = lost
    r.w.tick()
    r.busy = lambda: True
    r.run_until(300)
    r.busy = lambda: False
    r.w.tick()
    r.w.open_adapter = real
    r.run_until(500)
    assert len(r.starts()) == 1 and r.w.armed is False


def test_a_stalled_log_on_car_a_is_not_told_of_car_b():
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=250, back=500)
    r.run_until(200)
    real, r.latest_row = r.latest_row, lambda: {"t_s": "9"}
    r.run_until(490)
    assert not r.running
    r.latest_row = real
    r.run_until(560)
    assert len(r.starts()) == 2 and "stopped updating" not in r.starts()[1][4]
    assert r.w.restarts == 0


def test_a_failed_start_on_a_low_alternator_is_tried_again():
    """Car B runs at 12.9 V and the first `drive start` fails: its voltage never asks again by itself."""
    r = Mover([seg(100, OFF)], [seg(10**6, (12.9, True, 760))], gone=300, back=600)
    real, tries = r.start, []
    r.start = lambda *a: tries.append(r.clock.t) or (real(*a) if len(tries) > 1 else False)
    r.run_until(900)
    assert len(tries) == 2 and len(r.starts()) == 1 and tries[1] - tries[0] >= r.w.s["start_retry_s"]


def test_with_nowhere_to_save_a_drive_the_car_is_not_asked():
    r = Rig([seg(100, OFF), seg(10**6, (12.9, True, 760))])
    why = ["no car is set"]
    r.no_start_why = lambda: why[0]
    r.run_until(3600)
    assert not r.starts() and [c for _t, c, _k in r.sent if c == "0100"] == []
    assert sum("no car is set" in ln for ln in r.lines) == 1
    why[0] = None  # set now, no restart: the running car is found
    r.run_until(3700)
    assert len(r.starts()) == 1


def test_one_bad_voltage_reading_forgets_nothing():
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=400, back=405, between="volts")
    r.run_until(200)
    r.running = False
    r.run_until(700)
    assert len(r.starts()) == 1 and r.w.armed is False


@pytest.mark.parametrize("cap", [1, 2])
def test_a_small_cap_still_asks_about_the_next_car(cap):
    r = Mover([seg(100, OFF)], [seg(10**6, (12.9, True, 760))], gone=300, back=600, settings={"confirm_cap_per_h": cap})
    r.run_until(700)
    assert len(r.starts()) == 1 and not r.w.missed


def test_a_watcher_restart_during_the_move_keeps_the_time_the_adapter_was_gone():
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=400, back=430)
    r.run_until(200)
    r.running = False
    r.run_until(415)
    saved = json.loads(json.dumps(r.w.status()))
    r.w = auto.Watcher(
        r.w.s,
        open_adapter=r.open_adapter,
        drive=r,
        now=r.clock.now,
        wall=r.clock.wall,
        sleep=r.clock.sleep,
        log=r.lines.append,
        port_busy=lambda: False,
        saved=saved,
    )
    r.run_until(600)
    assert len(r.starts()) == 2, r.lines


@pytest.mark.parametrize("away", [22, 26, 30])
def test_a_drive_that_ended_at_the_unplug_counts_from_its_end(away):
    """The watcher's drive on car A ends as the adapter is pulled; B, running, has it back some 25 s later."""
    r = Mover([seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)], gone=400, back=400 + away)
    r.run_until(400)
    r.running = False
    r.run_until(600)
    assert len(r.starts()) == 2, r.lines


@pytest.mark.parametrize("poll,away", [(30, 50), (60, 105)])
def test_a_move_is_seen_with_slow_polls_too(poll, away):
    """Only one poll finds no adapter."""
    cars = [seg(100, OFF), seg(10**6, RUN)], [seg(10**6, RUN)]
    r = Mover(*cars, gone=425 - away / 2, back=425 + away / 2 - 1, settings={"poll_s": poll})
    r.run_until(200)
    r.running = False
    r.run_until(900)
    assert len(r.starts()) == 2, r.lines


def test_a_start_answers_the_question_whether_the_next_car_is_on():
    r = Mover([seg(100, OFF)], [seg(1000, OFF), seg(1060, ON), seg(2000, RUN), seg(10**6, OFF)], gone=300, back=600)
    r.run_until(590)
    r.w.confirms = [r.clock.t] * (r.w.s["confirm_cap_per_h"] - auto.START_RESERVE)
    r.run_until(1500)
    assert [e[2] for e in r.starts()] == ["key_on"] and r.w.new_car is False


def test_a_failed_start_at_key_on_is_tried_again_on_a_low_alternator():
    r = Rig([seg(100, OFF), seg(130, ON), seg(10**6, (12.9, True, 760))])
    real, tries = r.start, []
    r.start = lambda *a: tries.append(a[0]) or (real(*a) if len(tries) > 1 else False)
    r.run_until(600)
    assert tries[0] == "key_on" and len(r.starts()) == 1


# --------------------------------------------------------------------------- which car
def test_an_old_service_files_vehicle_is_ignored_and_said_once(cars, capsys, monkeypatch):
    """`drive auto run --vehicle demo-car`, as a 0.6 service file has it: the watcher isn't about demo-car, and the
    drive goes where the settings say."""
    (cars / "config.toml").write_text(f'[defaults]\nvehicle = "{B}"\n')
    install(monkeypatch, {**REPLIES, "ATRV": ["14.2V"]})
    auto._baud[0] = None
    calls = []
    monkeypatch.setattr(auto.subprocess, "call", lambda argv, **kw: calls.append(argv) or 0)
    ticks(monkeypatch, 4)
    code, out = go(capsys, "drive", "auto", "run", "--vehicle", A)
    assert code == 0, out
    said = (cars / auto.LOG).read_text()
    assert said.count(A) == 1 and f"--vehicle {A} is ignored" in said
    assert calls and all(c[c.index("--vehicle") + 1] == B for c in calls)
    assert not (logs_of(cars, A) / auto.STATE).exists() and not (logs_of(cars, A) / auto.LOG).exists()


def test_an_old_service_files_vehicle_need_not_exist(cars, capsys, monkeypatch):
    install(monkeypatch)
    ticks(monkeypatch, 1)
    assert go(capsys, "drive", "auto", "run", "--vehicle", "sold-car")[0] == 0


def test_with_no_car_set_the_log_says_why_no_drive_started(cars, monkeypatch):
    (cars / "config.toml").write_text("")
    calls, lines = [], []
    monkeypatch.setattr(auto.subprocess, "call", lambda argv, **kw: calls.append(argv) or 0)
    dc = auto.DriveControl(cars, log=lines.append)
    at = datetime(2099, 1, 2, 7, 31, 5)
    assert dc.start("key_on", at, "key on") is False and calls == []
    assert len(lines) == 1 and "No drive started: no car is set" in lines[0] and "[defaults]" in lines[0]
    (cars / "config.toml").write_text(f'[defaults]\nvehicle = "{B}"\n')  # picked up with no restart
    assert dc.start("key_on", at, "key on") is True
    assert calls[0][calls[0].index("--vehicle") + 1] == B


def test_auto_status_says_no_car_is_set_and_shows_a_0_6_watchers_log(cars, capsys):
    watcher_0_6(cars, A)
    (logs_of(cars, A) / auto.LOG).write_text("2099-01-01 08:00:00 an old line\n")
    code, out = go(capsys, "drive", "auto", "status")
    assert code == 0 and out["details"]["no_drive_why"] is None
    assert out["details"]["log_lines"] == ["2099-01-01 08:00:00 an old line"]
    (cars / "config.toml").write_text("")
    assert main(["drive", "auto", "status"]) == 0
    assert "no drive can start yet: no car is set" in capsys.readouterr().out


def test_status_and_stop_need_no_car_and_say_which_one(cars, capsys, logger):
    log = drive_0_6(cars, B, logger())
    st = json.loads(control.old_path(cars / "vehicles" / B).read_text())
    control.old_path(cars / "vehicles" / B).unlink()
    control.save(cars, st)
    assert main(["drive", "status", "--vehicle", A]) == 0
    assert f"This drive is on {B}, not {A}" in capsys.readouterr().out
    code, out = go(capsys, "drive", "stop", "--vehicle", A)
    assert code == 0 and out["details"]["log"] == str(log)


# --------------------------------------------------------------------------- the protocol hint
def test_the_hint_is_one_file_beside_the_adapter_lock(cars, monkeypatch):
    install(monkeypatch)
    with session.open_adapter(FAKE_PORT, cars / ".adapter.lock") as e:
        assert session.hint_folder(e) == cars
    (cars / "vehicles" / A / "protocol.json").write_text('{"protocol": "2"}')
    assert session.remembered_protocol(cars) is None
    session.remember_protocol(cars)
    assert (cars / ".protocol.json").is_file() and session.remembered_protocol(cars) == "2"
    session.forget_protocol(cars)
    assert not (cars / ".protocol.json").exists()
    assert (cars / "vehicles" / A / "protocol.json").exists()


def test_key_on_after_the_move_is_labelled_as_one():
    """Car B parked, then its key turned: an ordinary start, judged on car B's own voltages."""
    r = Mover([seg(10**6, (13.0, False, 0))], [seg(1000, OFF), seg(1010, ON), seg(10**6, RUN)], gone=300, back=600)
    r.run_until(1100)
    (start,) = r.starts()
    assert start[2] == "key_on" and start[1] >= 1000
