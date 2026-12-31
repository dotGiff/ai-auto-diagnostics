"""`autodiag serve`: what the phone app is promised, against real answers from the real server. Made-up cars only."""

import json
import os
import subprocess
import sys

import pytest

from autodiag import config, home
from autodiag.capture import log as capture_log
from autodiag.capture import triggers
from autodiag.cli import main
from autodiag.commands import serve as serve_command
from autodiag.contract import DataError, ExitCode, UsageError
from autodiag.drive import auto, control, gauge_demo, gauge_server, gauges
from autodiag.j1979 import GAUGES, PIDS
from gauge_car import Clock, Drive, follower, serving

STATES = {"live", "starting", "no_answer", "stalled", "waiting", "off", "error"}
UNITS = {"rpm", "km/h", "°C", "%", "V", "kPa", "Pa", "g/s", "°", "s", "mA", "λ", None}


@pytest.fixture
def clock():
    return Clock()


def started(h, clock, **kw):
    """A drive the server saw from its first row: (drive, follower)."""
    car = Drive(h, **kw)
    f = follower(h, clock)
    f.tick()
    return car, f


# ------------------------------------------------------------------------------------------- the label table
def test_every_log_column_has_a_gauge_entry():
    cols = set(capture_log.columns(PIDS))
    assert cols - set(GAUGES) == set(), "add these PIDS columns to j1979.GAUGES"
    assert set(GAUGES) - cols == set(), "no such PIDS column"


@pytest.mark.parametrize("key", GAUGES)
def test_gauge_entries_are_whole(key):
    g = GAUGES[key]
    assert g.label and g.short and len(g.short) <= 10
    assert g.unit in UNITS
    assert g.old_after_s in (5, 15, 45)
    if g.codes:
        assert g.unit is None and all(k.isdigit() and v for k, v in g.codes.items())
    else:
        assert isinstance(g.decimals, int)
        assert g.scale is None or g.scale[0] < g.scale[1]


def test_age_limits():
    assert {k for k, g in GAUGES.items() if g.old_after_s == 5} == {"rpm", "speed_kph", "throttle_pct"}
    assert {k for k, g in GAUGES.items() if g.old_after_s == 45} == {"dtc_mil", "dtc_count"}


# ------------------------------------------------------------------------------------------- live
def test_live_answer_has_the_agreed_shape(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1.2, rpm=1840.5, speed_kph=72, coolant_C=91, module_V=14.1)
    f.tick()
    clock.tick(0.4)
    with serving(f) as ask:
        status, headers, body = ask.raw("/v1/live")
        assert ask("/v1/live?x=1") == json.loads(body)
    a = json.loads(body)
    assert status == 200
    assert headers["Content-Type"] == "application/json; charset=utf-8" and headers["Cache-Control"] == "no-store"
    assert "Date" not in headers
    assert list(a) == ["agreement", "state", "message", "poll_s", "car", "drive", "gauges_id", "values"]
    assert (a["agreement"], a["state"], a["message"], a["poll_s"]) == (1, "live", "Live", 1)
    assert a["car"] == {"name": "2015-example-wagon"}
    assert set(a["drive"]) == {"id", "elapsed_s"} and a["drive"]["elapsed_s"] == 1.6
    assert a["values"] == {
        "rpm": {"value": 1840.5, "age_s": 0.4, "seen": True},
        "speed_kph": {"value": 72, "age_s": 0.4, "seen": True},
        "coolant_C": {"value": 91, "age_s": 0.4, "seen": True},
        "module_V": {"value": 14.1, "age_s": 0.4, "seen": True},
        "iat_C": {"value": None, "age_s": None, "seen": False},
    }


def test_values_are_the_logs_numbers_never_rounded(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm="1840.25", module_V="14.123456", speed_kph="0", iat_C="-7")
    f.tick()
    v = f.live()["values"]
    assert (v["rpm"]["value"], v["module_V"]["value"], v["iat_C"]["value"]) == (1840.25, 14.123456, -7)
    assert v["speed_kph"] == {"value": 0, "age_s": 0, "seen": True}  # a real zero is a reading
    assert '"value": 72,' in json.dumps({"value": gauges.number("72"), "a": 1})


@pytest.mark.parametrize("cell", ["", "nan", "inf", "-inf", "1e999", "ok", "0A 1B", "1_000"])
def test_a_cell_that_is_no_number_is_no_reading(data_home, clock, cell):
    car, f = started(data_home, clock)
    car.row(1, rpm=800, coolant_C=cell)
    f.tick()
    assert f.live()["values"]["coolant_C"] == {"value": None, "age_s": None, "seen": False}


def test_a_carried_copy_keeps_getting_older(data_home, clock):
    """The logger copies slow values into the rows between reads, also after the car stops giving them."""
    car, f = started(data_home, clock)
    car.row(1, rpm=800, coolant_C=90)
    f.tick()
    for t in range(2, 80):
        clock.tick(1)
        car.row(t, rpm=800, coolant_C=90, read=("rpm",))
        f.tick()
        a = f.live()
        assert a["state"] == "live" and a["values"]["rpm"]["age_s"] == 0
        age = t - 1
        want = {"value": 90, "age_s": age, "seen": True} if age <= 60 else {"value": None, "age_s": None, "seen": True}
        assert a["values"]["coolant_C"] == want


def test_ages_count_from_the_moment_of_the_answer(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    with serving(f) as ask:
        clock.tick(3.3)  # no tick: the answer still ages
        a = ask("/v1/live")
    assert a["values"]["rpm"]["age_s"] == 3.3 and a["drive"]["elapsed_s"] == 4.3


def test_a_late_look_at_the_log_never_makes_a_value_look_newer(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    car.row(2, rpm=900)  # written 1 s later, noticed 9 s later: the row is 8 s old
    clock.tick(9)
    f.tick()
    assert f.live()["values"]["rpm"] == {"value": 900, "age_s": 8, "seen": True}


def test_a_half_written_row_waits_for_its_end(data_home, clock):
    car, f = started(data_home, clock)
    car.header()
    car.raw("1.00,08:00:00,800,3")
    f.tick()
    assert f.live()["state"] == "starting"
    car.raw("5,,,,x3\r\n")
    f.tick()
    assert f.live()["values"]["speed_kph"]["value"] == 35


def test_a_row_with_a_broken_mark_counts_as_not_read(data_home, clock):
    car, f = started(data_home, clock)
    car.header()
    car.raw("1.00,08:00:00,800,35,,,,\r\n2.00,08:00:01,800,35,,,,1f\r\n3.00,08:00:01,800\r\n,,1,1,1,1,1,x1f\r\n")
    f.tick()
    assert not any(v["seen"] for v in f.live()["values"].values())


# ------------------------------------------------------------------------------------------- states
def test_starting_then_live(data_home, clock):
    car, f = started(data_home, clock)
    a = f.live()
    assert (a["state"], a["poll_s"], a["gauges_id"], a["values"]) == ("starting", 1, None, {})
    assert a["drive"]["elapsed_s"] == 0
    car.header()
    f.tick()
    a = f.live()
    assert a["state"] == "starting" and a["gauges_id"] and set(a["values"]) == set(car.cols)
    for _ in range(15):
        clock.tick(2)
        f.tick()
    assert f.live()["state"] == "starting"
    car.row(1, rpm=800)
    f.tick()
    assert f.live()["state"] == "live"


def test_stalled_after_5_s_with_no_row_and_back(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    clock.tick(4.9)
    assert f.live()["state"] == "live"
    clock.tick(0.1)
    a = f.live()
    assert a["state"] == "stalled" and a["values"]["rpm"] == {"value": 800, "age_s": 5, "seen": True}
    clock.tick(56)
    f.tick()
    a = f.live()
    assert a["state"] == "stalled" and a["values"]["rpm"] == {"value": None, "age_s": None, "seen": True}
    car.row(62, rpm=810)
    f.tick()
    assert f.live()["state"] == "live"


def test_stalled_message_says_when_the_adapter_is_not_answering(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    clock.tick(6)
    f.tick()
    plain = f.live()["message"]
    triggers.mark_paused(car.log, "08:00:00")
    clock.now = max(clock.now, 1006)
    f.wall = lambda: triggers.paused_path(car.log).stat().st_mtime + 1
    f.tick()
    a = f.live()
    assert a["state"] == "stalled" and a["message"] != plain and "adapter isn't answering" in a["message"]


def test_no_answer_when_rows_come_with_nothing_read(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800, coolant_C=90)
    f.tick()
    for t in range(2, 9):
        clock.tick(1)
        car.row(t, coolant_C=90, read=())
        f.tick()
        a = f.live()
        assert a["state"] == ("no_answer" if t - 1 > 5 else "live")
        assert a["values"]["rpm"] == {"value": 800, "age_s": t - 1, "seen": True}


def test_no_answer_when_nothing_was_ever_read(data_home, clock):
    car, f = started(data_home, clock)
    for t in range(1, 9):
        car.row(t, read=())
        f.tick()
        clock.tick(1)
    assert f.live()["state"] == "no_answer"


def test_waiting_while_the_watchers_file_keeps_changing(data_home, clock):
    car = Drive(data_home)
    car.stop()
    state = data_home / auto.STATE
    state.write_text("{}")
    f = follower(data_home, clock, wall=lambda: state.stat().st_mtime + 1)
    f.tick()
    a = f.live()
    assert (a["state"], a["poll_s"], a["drive"], a["gauges_id"], a["values"]) == ("waiting", 5, None, None, {})
    assert a["message"] == "Waiting for the key. The drive log starts by itself."
    assert a["car"] is None  # which car the adapter is in isn't known before a drive
    for i in range(20):
        clock.tick(5)
        control.write_state(state, {"n": i})
        f.tick()
        assert f.live()["state"] == "waiting"
    for _ in range(14):
        clock.tick(2)
        f.tick()
    assert f.live()["state"] == "waiting"
    clock.tick(4)
    f.tick()
    assert f.live()["state"] == "off"


def test_an_old_watcher_file_is_off_whatever_the_clock_does(data_home, clock):
    car = Drive(data_home)
    car.stop()
    state = data_home / auto.STATE
    state.write_text("{}")
    f = follower(data_home, clock, wall=lambda: state.stat().st_mtime + 3600)
    f.tick()
    assert f.live()["state"] == "off"
    f.wall = lambda: state.stat().st_mtime + 1  # the computer's clock jumps: the file didn't change
    clock.tick(3)
    f.tick()
    a = f.live()
    assert a["state"] == "off" and a["car"] is None and a["poll_s"] == 5


def test_a_slow_watcher_setting_is_still_waiting(data_home, clock):
    home.config_path(data_home).write_text("[drive.auto]\npoll_s = 60\n")
    car = Drive(data_home)
    car.stop()
    state = data_home / auto.STATE
    state.write_text("{}")
    f = follower(data_home, clock, wall=lambda: state.stat().st_mtime)
    f.tick()
    clock.tick(100)
    f.tick()
    assert f.live()["state"] == "waiting"


def test_off_with_no_car_known(data_home, clock):
    f = follower(data_home, clock)
    f.tick()
    a = f.live()
    assert a["state"] == "off" and a["car"] is None
    assert f.gauge_list() == {"agreement": 1, "gauges_id": None, "car": None, "gauges": []}


def test_error_when_the_state_file_or_the_data_home_cannot_be_read(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    car.state("{ half")
    clock.tick(2)
    f.tick()
    a = f.live()
    assert (a["state"], a["poll_s"], a["drive"], a["gauges_id"], a["values"]) == ("error", 5, None, None, {})
    car.state({"log": str(car.log), "test_running": True})
    clock.tick(2)
    f.tick()
    assert f.live()["state"] != "error"
    data_home.rename(data_home.with_name("gone"))
    clock.tick(2)
    f.tick()
    assert f.live()["state"] == "error"


@pytest.mark.parametrize("junk", ["junk", '{"log": "x", "log_pid": "12"}', '{"log": "x", "log_pid": 1e400}'])
def test_another_cars_broken_file_does_not_hide_a_running_drive(data_home, clock, junk):
    Drive(data_home, name="2012-sample-hatch", old=True).state(junk)
    car, f = started(data_home, clock)
    f.running = lambda st: bool(st.get("test_running")) or os.kill(st["log_pid"], 0) is None  # as control.alive does
    clock.tick(2)
    car.row(1, rpm=800)
    f.tick()
    assert f.live()["state"] == "live"


# ------------------------------------------------------------------------------------------- finding the drive
def test_a_listings_drive_is_found_and_a_new_drive_replaces_the_old(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    first = f.live()
    car.stop()
    other = Drive(data_home, name="2012-sample-hatch", cols=("rpm", "map_kPa"), listing=True)
    clock.tick(2)
    f.tick()
    other.row(1, rpm=700)
    f.tick()
    a = f.live()
    assert a["car"] == {"name": "2012-sample-hatch"} and set(a["values"]) == {"rpm", "map_kPa"}
    assert a["drive"]["id"] != first["drive"]["id"] and a["gauges_id"] != first["gauges_id"]


def test_a_new_drive_on_the_same_car_starts_unseen(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800, module_V=14)
    f.tick()
    first = f.live()
    car = Drive(data_home, log="2026-01-02_b.csv")
    clock.tick(2)
    f.tick()
    car.row(1, rpm=800)
    f.tick()
    a = f.live()
    assert a["drive"]["id"] != first["drive"]["id"] and a["gauges_id"] == first["gauges_id"]
    assert a["values"]["module_V"] == {"value": None, "age_s": None, "seen": False}


def test_a_drive_that_0_6_started_is_shown_until_it_ends(data_home, clock):
    """Its state is in its car's logs/, where autodiag 0.6 kept it; the last 0.6 watcher's file is there too."""
    Drive(data_home, name="2012-sample-hatch", old=True).stop()  # another car's last drive: over
    car = Drive(data_home, old=True)
    (car.logs / auto.STATE).write_text("{}")
    before = car.state_file.read_bytes()
    car.row(1, rpm=800)
    f = follower(data_home, clock, wall=lambda: (car.logs / auto.STATE).stat().st_mtime + 1)
    f.tick()
    clock.tick(1)
    car.row(2, rpm=900)
    f.tick()
    a = f.live()
    assert (a["state"], a["car"], a["values"]["rpm"]["value"]) == ("live", {"name": "2015-example-wagon"}, 900)
    assert car.state_file.read_bytes() == before and not control.state_path(data_home).exists()
    car.stop()
    clock.tick(2)
    f.tick()
    assert (f.live()["state"], f.live()["car"]) == ("waiting", None)  # the 0.6 watcher still runs


def test_the_new_watchers_file_counts_over_a_0_6_one(data_home, clock):
    old = home.vehicles_dir(data_home) / "2015-example-wagon" / "logs" / auto.STATE
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    new = data_home / auto.STATE
    new.write_text("{}")
    os.utime(new, (500, 500))
    os.utime(old, (100, 100))  # the 0.6 one stopped writing at the restart
    f = follower(data_home, clock, wall=lambda: 501)
    f.tick()
    assert f.live()["state"] == "waiting"


def test_the_drive_id_is_steady_and_gives_away_no_file_name(data_home, clock, monkeypatch):
    car, f = started(data_home, clock)
    ident = f.live()["drive"]["id"]
    again = follower(data_home, clock)
    again.tick()
    assert ident.startswith("d-") and again.live()["drive"]["id"] == ident
    monkeypatch.setattr(control, "boot_id", lambda: "another-boot")  # salted: the name can't be guessed back
    other = follower(data_home, clock)
    other.tick()
    assert other.live()["drive"]["id"] != ident


def test_a_real_logger_process_is_recognised(data_home):
    """The default check is drive.control's own: a live process whose command line is the logger's."""
    car = Drive(data_home)
    argv = [sys.executable, "-c", "import sys; sys.stdin.read()", "autodiag", "log", "test_drive_0800", "9"]
    with subprocess.Popen(argv, stdin=subprocess.PIPE) as p:
        try:
            car.state({"log": str(car.log), "log_pid": p.pid, "boot_id": control.boot_id()})
            f = gauges.Follower(data_home)
            f.tick()
            assert f.live()["state"] == "starting"
        finally:
            p.stdin.close()
            p.wait(10)
    f = gauges.Follower(data_home)
    f.tick()
    assert f.live()["state"] == "off"


# ------------------------------------------------------------------------------------------- started mid-drive
def test_started_mid_drive_no_values_until_a_new_row(data_home, clock):
    car = Drive(data_home)
    car.row(1, rpm=800, module_V=14)
    car.row(300, rpm=900)
    f = follower(data_home, clock)
    f.tick()
    a = f.live()
    assert a["state"] == "starting"
    assert a["values"]["module_V"] == {"value": None, "age_s": None, "seen": True}  # it worked this drive
    assert a["values"]["rpm"] == {"value": None, "age_s": None, "seen": True}
    assert a["values"]["iat_C"]["seen"] is False
    clock.tick(1)
    car.row(301, rpm=950)
    f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"]["value"] == 950 and a["drive"]["elapsed_s"] == 301
    assert a["values"]["module_V"]["value"] is None  # read 300 s ago


def test_started_mid_drive_on_a_stalled_log(data_home, clock):
    car = Drive(data_home)
    car.row(300, rpm=900)
    f = follower(data_home, clock)
    f.tick()
    clock.tick(5)
    f.tick()
    a = f.live()
    assert a["state"] == "stalled" and a["values"]["rpm"] == {"value": None, "age_s": None, "seen": True}


# ------------------------------------------------------------------------------------------- a log without `read`
def test_a_log_without_the_read_column_has_unknown_ages(data_home, clock):
    car, f = started(data_home, clock, marks=False)
    car.row(1, rpm=800, coolant_C=90)
    f.tick()
    clock.tick(1)
    car.row(2, rpm=810)
    f.tick()
    a = f.live()
    assert a["state"] == "live" and "read" not in a["values"]
    assert a["values"]["rpm"] == {"value": 810, "age_s": None, "seen": True}
    assert a["values"]["coolant_C"] == {"value": 90, "age_s": None, "seen": True}
    assert a["values"]["iat_C"] == {"value": None, "age_s": None, "seen": False}
    for t in range(3, 10):
        clock.tick(1)
        car.row(t, coolant_C=90)  # the car stopped answering: only copies are left
        f.tick()
    assert f.live()["state"] == "no_answer"


def test_a_log_without_the_read_column_drops_a_value_blank_for_60_s(data_home, clock):
    car, f = started(data_home, clock, marks=False)
    car.row(1, rpm=800, coolant_C=90)
    f.tick()
    clock.tick(61)
    car.row(62, rpm=800)
    f.tick()
    assert f.live()["values"]["coolant_C"] == {"value": None, "age_s": None, "seen": True}


# ------------------------------------------------------------------------------------------- the gauge list
EXAMPLE = [
    ("rpm", "Engine speed", "RPM", "rpm", 0, [0, 8000], 5),
    ("speed_kph", "Vehicle speed", "Speed", "km/h", 0, [0, 200], 5),
    ("coolant_C", "Coolant temperature", "Coolant", "°C", 0, [-40, 130], 15),
    ("fuel_level_pct", "Fuel level", "Fuel", "%", 0, [0, 100], 15),
    ("module_V", "System voltage", "Volts", "V", 1, [10, 16], 15),
    ("fuel_sys", "Fuel system", "Fuel sys", None, {"1": "Open loop, cold", "2": "Closed loop"}, None, 15),
    ("dtc_mil", "Check engine light", "Light", None, {"0": "Off", "1": "On"}, None, 45),
    ("iat_C", "Intake air temperature", "Intake", "°C", 0, [-40, 60], 15),
]


def test_the_gauge_list_matches_the_agreed_example(data_home, clock):
    car, f = started(data_home, clock, cols=tuple(reversed([e[0] for e in EXAMPLE])))
    car.header()
    f.tick()
    with serving(f) as ask:
        a, live = ask("/v1/gauges"), ask("/v1/live")
    assert list(a) == ["agreement", "gauges_id", "car", "gauges"]
    assert a["agreement"] == 1 and a["car"] == {"name": "2015-example-wagon"}
    assert a["gauges_id"].startswith("g-") and a["gauges_id"] == live["gauges_id"]
    assert [g["key"] for g in a["gauges"]] == list(live["values"])
    for got, (key, label, short, unit, how, scale, old) in zip(a["gauges"], EXAMPLE, strict=True):
        want = {"key": key, "label": label, "short": short, "unit": unit}
        if isinstance(how, dict):
            assert how.items() <= got.pop("codes").items()
            want["kind"] = "code"
        else:
            want |= {"kind": "number", "decimals": how, "scale": scale}
        assert got == want | {"old_after_s": old}


def test_enhanced_columns_use_the_make_profile(data_home, clock):
    car, f = started(data_home, clock, cols=("rpm", "tft_C", "misf_events", "misf_c1", "mystery"))
    (car.vdir / "profile.md").write_text("# Car\n\n- Make: Ford\n")
    car.row(1, rpm=800, tft_C=80.5, mystery=3)
    f.tick()
    g = {x["key"]: x for x in f.gauge_list()["gauges"]}
    assert list(g) == ["rpm", "tft_C", "misf_events", "misf_c1", "mystery"]
    assert (g["tft_C"]["label"], g["tft_C"]["unit"], g["tft_C"]["decimals"]) == ("Transmission fluid temp", "°C", 0)
    assert (g["misf_events"]["unit"], g["misf_events"]["decimals"]) == (None, 0)
    assert (g["misf_c1"]["unit"], g["misf_c1"]["decimals"]) == (None, 2)
    assert (g["mystery"]["label"], g["mystery"]["unit"], g["mystery"]["kind"]) == ("mystery", None, "number")
    assert all(g[k]["old_after_s"] == 30 and g[k]["scale"] is None for k in list(g)[1:])
    assert f.live()["values"]["mystery"]["value"] == 3


def test_a_mystery_column_shows_two_decimals(data_home, clock):
    car, f = started(data_home, clock, cols=("mystery",))
    car.header()
    f.tick()
    assert f.gauge_list()["gauges"][0]["decimals"] == 2


def test_the_last_list_stays_after_the_drive(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    before = f.gauge_list()
    car.stop()
    clock.tick(2)
    f.tick()
    assert f.live()["gauges_id"] is None and f.live()["car"] is None
    assert f.gauge_list() == before


# ------------------------------------------------------------------------------------------- requests
def test_errors_have_the_agreed_shape(data_home, clock):
    f = follower(data_home, clock)
    f.tick()
    with serving(f) as ask:
        status, headers, body = ask.raw("/v1/speed")
        assert status == 404 and headers["Cache-Control"] == "no-store"
        assert json.loads(body) == {
            "agreement": 1,
            "error": "not_found",
            "cause": "There is nothing at /v1/speed.",
            "fix": "Ask for /v1/live or /v1/gauges.",
        }
        for method in ("POST", "PUT", "DELETE", "OPTIONS", "PATCH"):
            status, headers, body = ask.raw("/v1/live", method)
            assert status == 405 and headers["Allow"] == "GET", method
            assert json.loads(body)["error"] == "not_a_get"
        assert ask.raw("/v1/live", "HEAD")[0] == 405


def test_many_phones_at_once(data_home, clock):
    from concurrent.futures import ThreadPoolExecutor

    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    with serving(f) as ask, ThreadPoolExecutor(8) as pool:
        assert {a["state"] for a in pool.map(lambda _: ask("/v1/live"), range(40))} == {"live"}


# ------------------------------------------------------------------------------------------- the demo
def play(tmp_path, scene, seconds, every=0.5):
    """(second, live answer or None when the server doesn't answer) all through a scene, over real requests."""
    clock = Clock()
    demo = gauge_demo.Demo(tmp_path / "demo", clock=clock, scene=scene)
    f = gauges.Follower(demo.home, clock=clock, running=demo.running)
    out, t = [], 0.0
    with serving(f, muted=demo.muted) as ask:
        while t <= seconds:
            demo.step()
            f.tick()
            try:
                a = ask("/v1/live")
                g = ask("/v1/gauges")
                assert a["state"] in STATES
                if a["gauges_id"]:
                    assert a["gauges_id"] == g["gauges_id"] and [x["key"] for x in g["gauges"]] == list(a["values"])
            except (ConnectionError, OSError):
                a = None
            out.append((t, a))
            clock.tick(every)
            t += every
    return out


def limits():
    return {k: g.old_after_s for k, g in GAUGES.items()}


def test_demo_drive(tmp_path):
    seen = play(tmp_path, "drive", 90)
    live = [a for t, a in seen if t > 4]
    assert {a["state"] for a in live} == {"live"}
    speeds = {a["values"]["speed_kph"]["value"] for a in live}
    assert 0 in speeds and max(speeds) > 50
    for a in live:
        assert a["values"]["iat_C"] == {"value": None, "age_s": None, "seen": False}  # never reports
        assert "cat_b1_C" not in a["values"]  # the car doesn't list it
        for key, v in a["values"].items():
            if key != "iat_C":
                assert v["age_s"] is not None and v["age_s"] <= limits()[key], (key, v)


def test_demo_stopped_is_a_real_zero(tmp_path):
    last = play(tmp_path, "stopped", 10)[-1][1]
    assert last["values"]["speed_kph"]["value"] == 0 and last["values"]["rpm"]["value"] > 0


def test_demo_gauge_stops(tmp_path):
    seen = play(tmp_path, "gauge-stops", 85)
    volts = [a["values"]["module_V"] for t, a in seen if t > 12]
    ages = [v["age_s"] for v in volts if v["age_s"] is not None]
    assert max(ages) > 50 and volts[-1] == {"value": None, "age_s": None, "seen": True}
    assert all(v["seen"] for v in volts)
    assert {a["state"] for t, a in seen if t > 4} == {"live"} and seen[-1][1]["values"]["rpm"]["age_s"] < 5


def test_demo_last_drive(tmp_path):
    seen = play(tmp_path, "last-drive", 30)
    assert any(a["values"].get("module_V", {}).get("value") for _, a in seen)
    last = seen[-1][1]
    assert last["state"] == "live" and last["values"]["module_V"] == {"value": None, "age_s": None, "seen": False}
    assert len({a["drive"]["id"] for _, a in seen if a["drive"]}) == 2 and len({a["car"]["name"] for _, a in seen}) == 1


def test_demo_other_car(tmp_path):
    seen = play(tmp_path, "other-car", 30)
    first, last = next(a for _, a in seen if a["state"] == "live"), seen[-1][1]
    assert first["car"] != last["car"] and first["drive"]["id"] != last["drive"]["id"]
    assert first["gauges_id"] != last["gauges_id"] and "speed_kph" not in last["values"] and last["state"] == "live"


@pytest.mark.parametrize(("scene", "state"), [("starting", "starting"), ("waiting", "waiting"), ("off", "off")])
def test_demo_quiet_states(tmp_path, scene, state):
    assert {a["state"] for _, a in play(tmp_path, scene, 40)} == {state}


def test_demo_error(tmp_path):
    assert {a["state"] for _, a in play(tmp_path, "error", 6)} == {"error"}


@pytest.mark.parametrize(("scene", "state"), [("no-answer", "no_answer"), ("stalled", "stalled")])
def test_demo_log_trouble(tmp_path, scene, state):
    seen = play(tmp_path, scene, 80)
    states = [a["state"] for t, a in seen if t > 2]
    assert states[0] == "live" and states[-1] == state
    last = seen[-1][1]["values"]
    assert all(v["value"] is None for v in last.values()) and last["rpm"]["seen"]


def test_demo_old_log(tmp_path):
    last = play(tmp_path, "old-log", 6)[-1][1]
    assert last["state"] == "live" and last["values"]["rpm"]["value"] and last["values"]["rpm"]["age_s"] is None


def test_demo_unknown_car(tmp_path):
    seen = [a for _, a in play(tmp_path, "unknown-car", 38)]
    names = [a["car"] and a["car"]["name"] for a in seen]
    first = names.index(gauge_demo.WAGON)
    assert set(names[:first]) == {None} and set(names[first:]) == {gauge_demo.WAGON}  # never another way
    assert len({a["drive"]["id"] for a in seen}) == 1
    live = [a for a in seen if a["state"] == "live"]
    assert {(a["car"] is None, a["message"]) for a in live} == {
        (True, "Live. I don't know this car yet. Answer after the drive."),
        (False, "Live"),
    }
    lists = {(a["car"] is None, a["gauges_id"]) for a in live}
    assert len(lists) == len({i for _, i in lists}) == 2  # another list with the name


def test_demo_no_reply(tmp_path):
    seen = play(tmp_path, "no-reply", 14)
    assert seen[8][1] and seen[-1][1] is None


def test_the_demo_walks_through_every_scene_and_starts_again(tmp_path):
    total = int(sum(s.seconds for s in gauge_demo.SCENES.values()))
    seen = play(tmp_path, None, total + 30, every=1)
    assert {a["state"] for _, a in seen if a} == STATES
    assert any(a is None for _, a in seen) and seen[-1][1]["state"] in STATES


# ------------------------------------------------------------------------------------------- the command
@pytest.fixture
def running_car(data_home, monkeypatch):
    monkeypatch.setattr(control, "ours", lambda st, key: key == "log" and bool(st.get("test_running")))
    return Drive(data_home)


def test_once_waits_for_a_new_row(running_car, capsys, monkeypatch):
    running_car.row(1, rpm=800)
    clock = Clock()
    naps = []

    def nap(s):
        naps.append(s)
        clock.tick(s)
        if len(naps) == 3:
            running_car.row(2, rpm=900)

    monkeypatch.setattr(serve_command, "CLOCK", clock)
    monkeypatch.setattr(serve_command, "SLEEP", nap)
    assert main(["serve", "--once", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["path"] == "/v1/live" and got["files"] == [] and got["address"] is None
    assert got["answer"]["state"] == "live" and got["answer"]["values"]["rpm"]["value"] == 900
    assert len(naps) == 3


def test_once_waits_until_each_value_was_read_again(running_car, capsys, monkeypatch):
    """The rows already in the log have no known age, and slow values come only on every 4th row or so."""
    running_car.row(1, rpm=800, coolant_C=90, iat_C=20)
    clock, n = Clock(), 0

    def nap(s):
        nonlocal n
        n += 1
        clock.tick(s)
        if n % 2 == 0:  # iat never comes back
            running_car.row(1 + n * s, rpm=900, coolant_C=91, iat_C=20, read=("rpm", *["coolant_C"] * (n == 8)))

    monkeypatch.setattr(serve_command, "CLOCK", clock)
    monkeypatch.setattr(serve_command, "SLEEP", nap)
    assert main(["serve", "--once", "--json"]) == 0
    a = json.loads(capsys.readouterr().out)["answer"]
    assert a["values"]["coolant_C"]["value"] == 91 and a["values"]["rpm"]["value"] == 900
    assert a["values"]["iat_C"] == {"value": None, "age_s": None, "seen": True} and clock.now <= 1010.5


def test_once_gives_up_on_a_stalled_log(running_car, capsys, monkeypatch):
    running_car.row(1, rpm=800)
    clock = Clock()
    monkeypatch.setattr(serve_command, "CLOCK", clock)
    monkeypatch.setattr(serve_command, "SLEEP", clock.tick)
    assert main(["serve", "--once", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["answer"]["state"] == "stalled"


def test_once_gauges(running_car, capsys):
    running_car.header()
    assert main(["serve", "--once", "gauges", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["path"] == "/v1/gauges" and got["answer"]["gauges"][0]["key"] == "rpm"
    assert main(["serve", "--once", "gauges"]) == 0
    text = capsys.readouterr().out
    assert text.startswith("/v1/gauges") and json.loads(text.partition("\n")[2]) == got["answer"]


def test_serve_runs_until_ctrl_c(data_home, capsys, monkeypatch):
    """The real command: its loop reads while it answers, and Ctrl-C ends it with exit 0 and the port free."""
    import threading
    import urllib.request

    got = {}
    real = gauge_server.GaugeServer.serve_forever

    def serve_forever(self, *a, **k):
        def ask():
            with urllib.request.urlopen(self.address + "/v1/live", timeout=10) as r:
                got["answer"] = json.load(r)
            got["port"] = self.server_address[1]
            self.shutdown()

        t = threading.Thread(target=ask)
        t.start()
        real(self, 0.01)
        t.join(10)
        raise KeyboardInterrupt

    monkeypatch.setattr(gauge_server.GaugeServer, "serve_forever", serve_forever)
    assert main(["serve", "--port", "0", "--json"]) == 0
    out = capsys.readouterr()
    assert got["answer"]["state"] == "off"
    assert json.loads(out.out)["address"] == f"http://127.0.0.1:{got['port']}"
    assert f"http://127.0.0.1:{got['port']}/v1/live" in out.err
    assert not [t for t in threading.enumerate() if t.name == gauge_server.READER]
    gauge_server.GaugeServer(got["port"], None).server_close()  # free again


def test_a_taken_port_names_the_fix(data_home, capsys):
    server = gauge_server.GaugeServer(0, None)
    try:
        port = server.server_address[1]
        assert main(["serve", "--port", str(port), "--json"]) == ExitCode.USAGE
        err = json.loads(capsys.readouterr().out)
        assert err["error"] == "port_taken" and str(port) in err["cause"] and "--port" in err["fix"]
    finally:
        server.server_close()


@pytest.mark.parametrize("argv", [["--port", "99999"], ["--port", "-1"], ["--scene", "drive"], ["--once", "speed"]])
def test_bad_arguments(data_home, argv, capsys):
    assert main(["serve", *argv, "--json"]) == ExitCode.USAGE
    assert json.loads(capsys.readouterr().out)["fix"]


@pytest.mark.parametrize("argv", [["--once"], []])
def test_no_data_home_is_exit_4(temp_home, argv, capsys):
    assert main(["serve", *argv, "--json"]) == ExitCode.DATA
    assert json.loads(capsys.readouterr().out)["error"] == "no_data_home"


def test_the_demo_needs_no_data_home_and_cleans_up(temp_home, capsys, monkeypatch):
    homes = []

    def stop(self, *a, **k):
        homes.append(self.follower.home)
        raise KeyboardInterrupt

    monkeypatch.setattr(gauge_server.GaugeServer, "serve_forever", stop)
    assert main(["serve", "--demo", "--scene", "stalled", "--port", "0"]) == 0
    assert "stalled" in capsys.readouterr().err
    assert homes and not homes[0].exists() and not temp_home.exists()


def test_port_setting(data_home, monkeypatch):
    assert config.get("serve.port", home=data_home) == 8787
    home.config_path(data_home).write_text("[serve]\nport = 9001\n")
    assert config.get("serve.port", home=data_home) == 9001
    monkeypatch.setenv("AUTODIAG_SERVE_PORT", "9002")
    assert config.get("serve.port", home=data_home) == 9002
    monkeypatch.setenv("AUTODIAG_SERVE_PORT", "70000")
    with pytest.raises(UsageError):
        config.get("serve.port", home=data_home)


@pytest.mark.parametrize("value", ["true", "70000", "-1", '"8787"', "87.5"])
def test_bad_port_in_config(data_home, value):
    home.config_path(data_home).write_text(f"[serve]\nport = {value}\n")
    with pytest.raises(DataError) as exc:
        config.get("serve.port", home=data_home)
    assert exc.value.error == "bad_config" and "port" in exc.value.cause


def test_the_docs_list_every_scene():
    from pathlib import Path

    page = (Path(__file__).parent.parent / "docs" / "phone-server.md").read_text(encoding="utf-8")
    for name, scene in gauge_demo.SCENES.items():
        assert f"| `{name}` | {scene.what[0].upper()}{scene.what[1:]} |" in page


# ------------------------------------------------------------------------------------------- staying up
def test_the_demo_plays_on_when_nobody_reads_its_output(tmp_path, clock, monkeypatch):
    class Closed:
        def write(self, _):
            raise BrokenPipeError

        flush = write

    monkeypatch.setattr(sys, "stdout", Closed())
    monkeypatch.setattr(sys, "stderr", Closed())
    demo = gauge_demo.Demo(tmp_path / "demo", clock=clock, say=serve_command._say)
    demo.step()
    clock.tick(gauge_demo.SCENES["waiting"].seconds)
    demo.step()
    assert demo.playing[1] == "starting"


def test_one_bad_step_never_ends_the_reader(monkeypatch, capsys):
    import threading

    monkeypatch.setattr(gauge_server, "READ_EVERY_S", 0.001)
    steps, later = [], threading.Event()

    def step():
        steps.append(1)
        if len(steps) == 2:
            raise ValueError("I/O operation on closed file")
        if len(steps) > 3:
            later.set()

    with gauge_server.reading(step):
        assert later.wait(10)


def test_a_closed_stderr_does_not_stop_the_answers(data_home, clock, monkeypatch):
    class Closed:
        def write(self, _):
            raise BrokenPipeError

        flush = write

    car, f = started(data_home, clock)
    car.state("{ half")
    clock.tick(2)
    monkeypatch.setattr(sys, "stderr", Closed())
    f.tick()
    assert f.live()["state"] == "error"
    car.state({"log": str(car.log), "test_running": True})
    clock.tick(2)
    f.tick()
    assert f.live()["state"] == "starting"


@pytest.mark.parametrize("trouble", ["bad state", "no log", "no data home", "log"])
def test_the_reason_for_an_error_is_printed_once(data_home, clock, capsys, trouble):
    car, f = started(data_home, clock)
    capsys.readouterr()
    if trouble == "bad state":
        car.state("{ half")
    elif trouble == "no log":
        car.state({"log": None, "test_running": True})
    elif trouble == "log":
        car.log.mkdir()  # can't be read as a file
    else:
        data_home.rename(data_home.with_name("gone"))
    for _ in range(40):
        clock.tick(0.25)
        f.tick()
    assert f.live()["state"] == "error"
    err = capsys.readouterr().err
    assert len(err.splitlines()) == 1 and str(data_home) in err


@pytest.mark.parametrize("name", ["2012-sample-hatch", "2020-sample-van"])
def test_another_cars_unreadable_logs_folder_does_not_hide_a_drive(data_home, clock, name):
    other = home.vehicles_dir(data_home) / name
    other.mkdir(parents=True)
    (other / "logs").write_text("a file where the folder should be")
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    assert f.live()["state"] == "live"


def test_a_live_watcher_wins_over_a_broken_file_0_6_left(data_home, clock):
    Drive(data_home, name="2012-sample-hatch", listing=True, old=True).state("")
    car = Drive(data_home)
    car.stop()
    state = data_home / auto.STATE
    state.write_text("{}")
    f = follower(data_home, clock, wall=lambda: state.stat().st_mtime + 1)
    f.tick()
    assert f.live()["state"] == "waiting" and f.live()["car"] is None
    car.state("junk")  # the data home's own is broken: the watcher can't be trusted to start anything
    clock.tick(2)
    f.tick()
    assert f.live()["state"] == "error" and f.live()["car"] is None


def test_a_post_with_a_body_still_gets_its_405(data_home, clock):
    import http.client

    f = follower(data_home, clock)
    f.tick()
    with serving(f) as ask:
        for _ in range(5):
            c = http.client.HTTPConnection(*ask.server.server_address, timeout=10)
            c.request("POST", "/v1/live", body=b"x" * 3_000_000)
            r = c.getresponse()
            assert r.status == 405 and json.loads(r.read())["error"] == "not_a_get"
            c.close()


def test_a_first_row_with_nothing_read_is_still_starting(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, read=())
    f.tick()
    assert f.live()["state"] == "starting"
    clock.tick(1)
    car.row(2, rpm=800)
    f.tick()
    assert f.live()["state"] == "live"


def test_a_log_replaced_by_a_longer_one_is_read_from_its_start(data_home, clock):
    car, f = started(data_home, clock)
    car.row(1, rpm=800, coolant_C=90)
    f.tick()
    new = car.log.with_suffix(".new")
    new.write_text("t_s,wall,rpm,map_kPa,read\r\n" + "".join(f"{t}.00,08:00:00,700,35,x3\r\n" for t in range(1, 30)))
    os.replace(new, car.log)
    clock.tick(1)
    f.tick()
    a = f.live()
    assert a["state"] == "starting" and set(a["values"]) == {"rpm", "map_kPa"}
    clock.tick(1)
    car.raw("30.00,08:00:01,710,36,x3\r\n")
    f.tick()
    assert f.live()["values"]["map_kPa"] == {"value": 36, "age_s": 0, "seen": True}


def test_a_restarted_demo_is_a_new_drive(tmp_path, clock):
    ids = set()
    for name in ("one", "two"):
        demo = gauge_demo.Demo(tmp_path / name, clock=clock, scene="drive")
        demo.step()
        f = gauges.Follower(demo.home, clock=clock, running=demo.running)
        f.tick()
        ids.add(f.live()["drive"]["id"])
    assert len(ids) == 2


def test_every_demo_scene_line_names_the_address(temp_home, capsys, monkeypatch):
    got = []

    def stop(self, *a, **k):
        got.append(self.address)
        raise KeyboardInterrupt

    monkeypatch.setattr(gauge_server.GaugeServer, "serve_forever", stop)
    assert main(["serve", "--demo", "--port", "0"]) == 0
    line = next(x for x in capsys.readouterr().err.splitlines() if "Scene waiting" in x)
    assert got[0] in line


def test_a_slow_look_for_the_drive_never_ages_the_values(data_home, clock):
    """Finding the drive runs `ps`, which can take seconds while the logger goes on writing."""
    car, f = started(data_home, clock)
    car.row(1, rpm=800)
    f.tick()
    t, slow = 1, True

    def running(st):
        nonlocal t
        for _ in range(6 if slow else 0):
            t += 1
            clock.tick(1)
            car.row(t, rpm=850)
        return True

    f.running = running
    clock.tick(1)
    t += 1
    car.row(t, rpm=840)
    clock.tick(1)
    t += 1
    car.row(t, rpm=840)
    f.tick()  # the slow one
    assert t == 9
    slow = False
    for _ in range(5):
        clock.tick(1)
        t += 1
        car.row(t, rpm=900)
        f.tick()
    a = f.live()
    assert a["state"] == "live" and a["values"]["rpm"] == {"value": 900, "age_s": 0, "seen": True}


def once(capsys, *argv):
    assert main(["serve", "--demo", "--once", *argv, "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["address"] is None and got["files"] == []
    return got


SHOWS = {
    "waiting": lambda a: a["state"] == "waiting",
    "starting": lambda a: a["state"] == "starting",
    "drive": lambda a: a["state"] == "live" and a["values"]["speed_kph"]["value"] > 50,
    "stopped": lambda a: a["values"]["speed_kph"] | {"age_s": 0} == {"value": 0, "age_s": 0, "seen": True},
    "gauge-stops": lambda a: a["state"] == "live" and a["values"]["module_V"]["age_s"] > 15,
    "last-drive": lambda a: a["state"] == "live" and not a["values"]["module_V"]["seen"],
    "no-answer": lambda a: a["state"] == "no_answer",
    "stalled": lambda a: a["state"] == "stalled",
    "off": lambda a: a["state"] == "off",
    "other-car": lambda a: a["state"] == "live" and a["car"]["name"] == gauge_demo.HATCH,
    "unknown-car": lambda a: a["state"] == "live" and a["car"] is None and a["values"]["rpm"]["value"] > 0,
    "old-log": lambda a: a["values"]["rpm"]["value"] and a["values"]["rpm"]["age_s"] is None,
    "no-reply": lambda a: a is None,
    "error": lambda a: a["state"] == "error",
}


@pytest.mark.parametrize("scene", gauge_demo.SCENES)
def test_once_prints_what_a_demo_scene_is_for(temp_home, capsys, scene):
    got = once(capsys, "--scene", scene)
    assert got["path"] == "/v1/live" and SHOWS[scene](got["answer"]), got
    assert not temp_home.exists()


def test_once_demo_gauges_and_no_scene(temp_home, capsys):
    got = once(capsys)
    assert SHOWS["drive"](got["answer"])
    assert main(["serve", "--demo", "--once", "gauges", "--scene", "other-car", "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["path"] == "/v1/gauges" and got["answer"]["car"] == {"name": gauge_demo.HATCH}
    assert main(["serve", "--demo", "--once", "--scene", "no-reply"]) == 0
    assert "no answer" in capsys.readouterr().out.lower()
