"""`autodiag serve`: an old value never looks new, also when the server or the whole computer was stopped for a while.
Made-up cars only; `Clock` is moved by hand."""

import sys
import time

import pytest

from autodiag.drive import auto, gauges
from gauge_car import Clock, Drive, follower


@pytest.fixture
def clock():
    return Clock()


def drive_on(car, f, clock, t, n=3, step=0.5, **vals):
    """The logger writes n more rows and the server sees each at once. Returns the last t_s."""
    for _ in range(n):
        clock.tick(step)
        t += step
        car.row(t, **(vals or {"rpm": 900}))
        f.tick()
    return t


def joined(data_home, clock, **kw):
    """The server started on a running drive whose log has rows."""
    car = Drive(data_home, **kw)
    car.row(99, rpm=800, module_V=14)
    car.row(100, rpm=800, module_V=14)
    f = follower(data_home, clock)
    f.tick()
    return car, f


# ------------------------------------------------------------------------------------------- the server was stopped
def test_a_server_frozen_before_the_first_new_row_never_calls_it_fresh(data_home, clock):
    car, f = joined(data_home, clock)
    clock.tick(0.6)
    car.row(100.6, rpm=850)
    clock.tick(12)  # frozen, and the log stopped
    f.tick()
    a = f.live()
    assert a["state"] == "stalled"
    assert a["values"]["rpm"]["value"] == 850 and 12 <= a["values"]["rpm"]["age_s"] <= 12.6


def test_a_slow_drive_check_before_the_first_new_row_never_calls_it_fresh(data_home, clock):
    car, f = joined(data_home, clock)

    def slow(st):
        clock.tick(0.6)
        car.row(100.6, rpm=850)
        clock.tick(12)
        return True

    f.running = slow
    clock.tick(2)
    f.tick()
    a = f.live()
    assert a["state"] == "stalled" and a["values"]["rpm"]["age_s"] >= 12


def test_frozen_through_the_first_row_of_a_new_drive(data_home, clock):
    car = Drive(data_home)
    f = follower(data_home, clock)
    f.tick()  # no log yet
    clock.tick(1)
    car.row(1, rpm=850)
    clock.tick(12)
    f.tick()
    a = f.live()
    assert a["state"] == "stalled" and a["values"]["rpm"]["age_s"] >= 12


def test_rows_from_before_the_server_started_have_no_age(data_home, clock):
    """The computer may have slept since they were written. Each value comes back when the car gives it again."""
    car, f = joined(data_home, clock)
    clock.tick(0.5)
    car.row(100.5, rpm=850, module_V=14, read=("rpm",))
    f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["age_s"] == 0
    assert a["values"]["module_V"] == {"value": None, "age_s": None, "seen": True}
    drive_on(car, f, clock, 100.5, rpm=850, module_V=14)
    assert f.live()["values"]["module_V"] == {"value": 14, "age_s": 0, "seen": True}


def test_started_mid_drive_with_the_car_silent(data_home, clock):
    car, f = joined(data_home, clock)
    states = []
    for i in range(1, 16):
        clock.tick(0.5)
        car.row(100 + i / 2, module_V=14, read=())
        f.tick()
        states.append(f.live()["state"])
    assert states[0] == "starting" and states[-1] == "no_answer" and set(states) == {"starting", "no_answer"}


def test_after_a_freeze_the_next_prompt_row_sets_the_ages_right(data_home, clock):
    car, f = joined(data_home, clock)
    clock.tick(0.6)
    car.row(100.6, rpm=850)
    clock.tick(12)
    f.tick()
    t = drive_on(car, f, clock, 112.6)
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"] == {"value": 900, "age_s": 0, "seen": True}
    assert a["drive"]["elapsed_s"] == t


def test_a_freeze_while_the_logger_carries_on(data_home, clock):
    """Many rows at once: the first and the last of them show when they were written."""
    car, f = joined(data_home, clock)
    for i in range(1, 25):
        clock.tick(0.5)
        car.row(100 + i / 2, rpm=850)
    f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["age_s"] <= 0.5


def test_a_half_written_row_never_looks_new_when_it_is_done(data_home, clock):
    car, f = joined(data_home, clock)
    clock.tick(0.5)
    car.raw("100.50,08:00:00,85")
    f.tick()
    clock.tick(12)
    f.tick()
    car.raw("0,,,,,x1\r\n")
    f.tick()
    age = f.live()["values"]["rpm"]["age_s"]
    assert age is None or age >= 12


def test_a_log_that_stops_goes_straight_to_stalled(data_home, clock):
    """The server looks late each time: the row's own age counts, not when the server saw it."""
    car, f = joined(data_home, clock)
    t = drive_on(car, f, clock, 100)
    clock.tick(0.6)
    car.row(t + 0.6, rpm=900)
    clock.tick(4)
    states = []
    for _ in range(12):
        f.tick()
        states.append(f.live()["state"])
        clock.tick(0.5)
    assert states[0] == "live" and states[-1] == "stalled" and set(states) == {"live", "stalled"}


def test_a_log_that_stops_after_a_row_with_nothing_read(data_home, clock):
    car, f = joined(data_home, clock)
    t = drive_on(car, f, clock, 100)
    clock.tick(0.6)
    car.row(t + 0.6, read=())
    states = []
    for _ in range(40):
        f.tick()
        states.append(f.live()["state"])
        clock.tick(0.25)
    assert states[0] == "live" and states[-1] == "stalled" and set(states) == {"live", "stalled"}


# ------------------------------------------------------------------------------------------- the computer slept
def test_the_default_clock_counts_sleep():
    steady = gauges.steady()
    if sys.platform == "darwin":
        assert abs(steady - time.clock_gettime(time.CLOCK_MONOTONIC_RAW)) < 1
    elif sys.platform.startswith("linux"):
        assert abs(steady - time.clock_gettime(time.CLOCK_BOOTTIME)) < 1
    assert gauges.steady() >= steady


@pytest.mark.parametrize("asleep", [20, 45, 3600])
def test_a_value_from_before_sleep_is_old_after_it(data_home, clock, asleep):
    """The logger's own clock (t_s) stops while the computer sleeps; the server's goes on."""
    car, f = joined(data_home, clock)
    t = drive_on(car, f, clock, 100, rpm=900, coolant_C=90)
    clock.tick(asleep)
    a = f.live()  # asked before the server looked again
    assert a["state"] == "stalled" and a["values"]["rpm"]["age_s"] in (asleep, None)
    f.tick()
    assert f.live()["state"] == "stalled"
    for n in range(1, 7):  # awake: t_s goes on as if nothing happened, and coolant isn't read again
        t = drive_on(car, f, clock, t, n=1)
        a = f.live()
        if n > 1:  # the first row after waking can't be told from one written before
            assert a["state"] == "live" and a["values"]["rpm"] == {"value": 900, "age_s": 0, "seen": True}
        old = asleep + n * 0.5
        coolant = a["values"]["coolant_C"]
        assert coolant["seen"] and coolant["age_s"] == (old if old <= 60 else None)
    assert a["drive"]["elapsed_s"] == t + asleep


@pytest.mark.parametrize("rows_before", [0, 3])
@pytest.mark.parametrize("asleep", [20, 3600])
def test_asleep_in_the_middle_of_a_row(data_home, clock, rows_before, asleep):
    """The logger had read the values and slept before it wrote the row, and the server looked once in between."""
    car, f = joined(data_home, clock)
    t = drive_on(car, f, clock, 100, n=rows_before, rpm=900, module_V=14)
    clock.tick(asleep)
    f.tick()
    clock.tick(0.3)
    t += 0.6
    car.row(t, rpm=3000, module_V=14.2)
    f.tick()
    for key in ("rpm", "module_V"):
        age = f.live()["values"][key]["age_s"]
        assert age is None or age >= asleep, key
    assert f.live()["state"] in ("live", "starting")
    drive_on(car, f, clock, t, n=1)
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["age_s"] == 0
    age = a["values"]["module_V"]["age_s"]
    assert age is None or age >= asleep


def test_asleep_in_the_middle_of_a_drives_first_row(data_home, clock):
    car = Drive(data_home)
    car.header()
    f = follower(data_home, clock)
    f.tick()
    clock.tick(3600)
    f.tick()
    clock.tick(0.3)
    car.row(0.6, rpm=3000, module_V=14)
    f.tick()
    assert f.live()["values"]["rpm"] == {"value": None, "age_s": None, "seen": True}
    drive_on(car, f, clock, 0.6, n=1)
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["age_s"] == 0 and a["values"]["module_V"]["value"] is None


def test_a_sleep_does_not_turn_a_live_watcher_off(data_home, clock):
    car = Drive(data_home)
    car.stop()
    state = data_home / auto.STATE
    state.write_text("{}")
    f = follower(data_home, clock, wall=lambda: state.stat().st_mtime + 1)
    f.tick()
    clock.tick(3600)
    f.tick()
    assert f.live()["state"] == "waiting"
    for _ in range(20):  # it never comes back
        clock.tick(2)
        f.tick()
    assert f.live()["state"] == "off"


def test_asleep_between_rows_the_server_reads_together(data_home, clock):
    """One look finds a row from before the sleep and one from after it: neither may look newer than it is."""
    car, f = joined(data_home, clock)
    clock.tick(0.2)
    car.row(100.2, rpm=850, coolant_C=88)
    clock.tick(30)
    car.row(100.8, rpm=900)
    f.tick()
    assert f.live()["values"]["coolant_C"]["age_s"] >= 30
    drive_on(car, f, clock, 100.8)
    v = f.live()["values"]
    assert v["rpm"]["age_s"] == 0 and v["coolant_C"]["age_s"] >= 31.5


def test_asleep_after_joining_a_log_that_was_quiet(data_home, clock):
    """How long the log had been quiet before the server started must not hide the sleep."""
    car, f = joined(data_home, clock)
    clock.tick(2)
    f.tick()
    clock.tick(40)
    f.tick()
    clock.tick(0.3)
    car.row(150.5, rpm=3000, module_V=14.2)  # the row before was written 50 s before the server started
    f.tick()
    for key in ("rpm", "module_V"):
        assert f.live()["values"][key] == {"value": None, "age_s": None, "seen": True}
    drive_on(car, f, clock, 150.5, n=1)
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["age_s"] == 0


@pytest.mark.parametrize(("row_s", "look_s"), [(0.6, 0.25), (3, 0.25), (3, 1.5), (4, 2)])
def test_a_slow_car_and_a_busy_computer_still_get_the_right_ages(data_home, row_s, look_s):
    import random

    for seed in range(10):
        rnd, clock = random.Random(seed), Clock()
        car = Drive(data_home, log=f"2026-01-02_s{seed}.csv")
        f = follower(data_home, clock)
        f.tick()
        start, row_at, look_at, last = clock.now, clock.now + row_s, clock.now + look_s, None
        while clock.now < start + 400:
            clock.now = min(row_at, look_at)
            if clock.now == row_at:
                last = clock.now
                car.row(round(last - start, 2), rpm=900)
                row_at += row_s * rnd.uniform(0.8, 1.2)
            else:
                f.tick()
                look_at += look_s * rnd.uniform(0.8, 1.2)
                if clock.now > start + 100:
                    a = f.live()
                    age = a["values"]["rpm"]["age_s"]
                    assert a["state"] == "live" and abs(age - (clock.now - last)) <= 1.1, (seed, age, clock.now - last)
        car.stop()
        clock.tick(3)


def test_a_row_written_while_the_server_reads(data_home, clock, monkeypatch):
    """It is in the log just after the server read it, and the server is frozen right there."""
    car, f = joined(data_home, clock)
    real = gauges.Tail.rows

    def rows(self):
        got = real(self)
        car.row(100.6, rpm=850)
        clock.tick(12)
        monkeypatch.setattr(gauges.Tail, "rows", real)
        return got

    monkeypatch.setattr(gauges.Tail, "rows", rows)
    f.tick()
    f.tick()
    age = f.live()["values"]["rpm"]["age_s"]
    assert age is None or age >= 12


def test_every_age_is_at_least_the_true_one(data_home):
    """Random freezes, slow looks, sleeps and silent stretches: no answer ever makes a value look newer than it is."""
    import random

    for seed in range(60):
        rnd, clock = random.Random(seed), Clock()
        car = Drive(data_home, log=f"2026-01-02_r{seed}.csv")
        f = follower(data_home, clock)
        f.tick()  # the server runs before anything sleeps: one started right after waking can't know it slept
        true, t = {}, 0.0  # column -> when it was really read
        for _ in range(120):
            begun = clock.now  # the row's values were read some time after the row before it
            gap = rnd.choice((0.3, 0.3, 0.3, 0.6, 0.6, 1.5, 8, 25))
            clock.tick(gap)
            slept = gap > 5 and rnd.random() < 0.5
            t += 0.3 if slept else gap
            if slept and rnd.random() < 0.5:  # the server looks after waking, before the row is written
                f.tick()
                clock.tick(0.2)
                t += 0.2
            if rnd.random() < 0.8:
                read = {c: 1 for c in car.cols if rnd.random() < 0.4}
                car.row(round(t, 2), read=read, **{c: 1 for c in car.cols})
                true.update({c: begun if slept else clock.now for c in read})
            if rnd.random() < 0.7:
                f.tick()
            for key, v in f.live()["values"].items():
                if v["age_s"] is not None:
                    # 1.1: a row is at most that much older than it says (a look's own time, and rounding)
                    assert v["age_s"] >= clock.now - true[key] - 1.1, (seed, key)
        car.stop()
        clock.tick(3)


# ------------------------------------------------------------------------------------------- damaged files
@pytest.mark.parametrize("vin", ["12345", '["a"]', "{}", "true"])
def test_a_damaged_scan_costs_only_the_columns_names(data_home, clock, vin):
    car = Drive(data_home, cols=("rpm", "tft_C"))
    (car.vdir / "scans").mkdir()
    (car.vdir / "scans" / "scan_2026-01-01_0900.json").write_text(f'{{"vin": {vin}}}')
    f = follower(data_home, clock)
    f.tick()
    car.row(1, rpm=800, tft_C=80)
    f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["tft_C"]["value"] == 80
    assert [g["label"] for g in f.gauge_list()["gauges"]] == ["Engine speed", "tft_C"]


@pytest.mark.parametrize(
    "cell", ["9" * 5000, "-" + "9" * 5000, "9" * 400, "9" * 5000 + ".5", "0" * 5000, "9" * 200_000]
)
def test_a_cell_with_far_too_many_digits_is_no_reading(data_home, clock, cell):
    car = Drive(data_home)
    f = follower(data_home, clock)
    f.tick()
    car.row(1, rpm=800, coolant_C=cell)
    f.tick()
    assert f.live()["state"] != "error"
    clock.tick(0.5)
    car.row(1.5, rpm=800)
    f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["coolant_C"] == {"value": None, "age_s": None, "seen": False}
