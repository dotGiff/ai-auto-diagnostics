"""`autodiag serve`, safety first: it never reaches the car or takes the adapter lock, writes nothing in the data
home, listens on this computer only, and never sends a VIN, a folder path, a user name or a time of day."""

import json
import os
import re
import socket
import sys

import pytest
import serial

from autodiag import home
from autodiag.adapter import lock, session
from autodiag.cli import main
from autodiag.drive import control, gauge_demo, gauge_server, gauges
from gauge_car import Clock, Drive, follower, serving, snapshot

VIN = "1ZZZZ" + "ZZZZ0" + "0100023"  # made up (the demo car's), split as in test_golden_output
USER = "pat-example"

_opened: list | None = None


def _hook(event, args):
    if _opened is not None and event == "open":
        _opened.append((str(args[0]), args[1], args[2]))


@pytest.fixture
def opened():
    """Every file this process opens, by any means (an audit hook can't be removed, only told to stop noting)."""
    global _opened
    if not getattr(_hook, "on", False):
        sys.addaudithook(_hook)
        _hook.on = True
    _opened = []
    yield _opened
    _opened = None


@pytest.fixture
def no_car(monkeypatch):
    """Any way to the car fails the test, also when the code under test swallows the exception."""
    touched = []

    def trap(what):
        def hit(*a, **k):
            touched.append(what)
            raise AssertionError(f"serve reached the car: {what}")

        return hit

    monkeypatch.setattr(serial, "Serial", trap("serial.Serial"))
    monkeypatch.setattr(serial, "serial_for_url", trap("serial_for_url"))
    monkeypatch.setattr(session, "open_serial", trap("open_serial"))
    monkeypatch.setattr(session, "open_adapter", trap("open_adapter"))
    monkeypatch.setattr(lock.PortLock, "acquire", trap("the adapter lock"))
    yield touched
    assert touched == []


def test_serve_never_opens_a_port_or_takes_the_adapter_lock(data_home, no_car, opened, capsys, monkeypatch):
    clock = Clock()
    car = Drive(data_home)
    car.row(1, rpm=800, module_V=14.1)
    monkeypatch.setattr(control, "ours", lambda st, key: False)
    f = follower(data_home, clock)
    before = snapshot(data_home)
    opened.clear()  # what follows is serve's own; writing the made-up log above was the test's
    with serving(f) as ask:
        for _ in range(40):
            f.tick()
            ask("/v1/live"), ask("/v1/gauges")
            clock.tick(0.5)
    assert main(["serve", "--once", "--json"]) == 0
    assert main(["serve", "--once", "gauges"]) == 0
    capsys.readouterr()
    assert snapshot(data_home) == before, "serve wrote in the data home"
    assert not home.adapter_lock_path(data_home).exists()
    assert opened, "the audit hook saw nothing: this test proves nothing"
    assert not [p for p, _, _ in opened if p.startswith("/dev/") and p not in ("/dev/null", "/dev/urandom")]
    assert not [p for p, _, _ in opened if p.endswith(home.ADAPTER_LOCK_FILE)]
    ours = [(p, flags) for p, _, flags in opened if p.startswith(str(data_home))]
    assert ours and not [p for p, flags in ours if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)]


def test_the_lock_can_be_held_by_the_logger_while_serve_runs(data_home):
    """The logger holds the adapter lock all drive: serve must work beside it and leave it held."""
    clock, car = Clock(), Drive(data_home)
    car.header()
    with lock.PortLock(home.adapter_lock_path(data_home)) as held:
        f = follower(data_home, clock)
        f.tick()
        car.row(1, rpm=800)
        f.tick()
        assert f.live()["values"]["rpm"]["value"] == 800
        assert held.held


def test_the_demo_never_reaches_a_car_and_stays_out_of_the_data_home(data_home, no_car, tmp_path):
    before = snapshot(data_home)
    clock = Clock()
    for scene in gauge_demo.SCENES:
        demo = gauge_demo.Demo(tmp_path / scene, clock=clock, scene=scene)
        f = gauges.Follower(demo.home, clock=clock, running=demo.running)
        for _ in range(20):
            demo.step(), f.tick(), f.live()
            clock.tick(1)
    assert snapshot(data_home) == before


def planted(data_home, tmp_path):
    """A car whose files are full of what must never be sent."""
    where = tmp_path / "Users" / USER
    where.mkdir(parents=True)
    car = Drive(data_home)
    (car.vdir / "profile.md").write_text(f"# Car\n\n- Make: Ford\n- VIN: {VIN}\n- Owner: {USER}\n", encoding="utf-8")
    (car.vdir / "scans").mkdir()
    (car.vdir / "scans" / "scan_2026-01-01_0900.json").write_text(json.dumps({"vin": VIN}), encoding="utf-8")
    car.log = where / f"{VIN}.csv"
    car.state({"log": str(car.log), "log_pid": 1, "test_running": True, "started": "2026-01-02 08:00:00", "who": USER})
    return car


def assert_clean(text, *folders):
    for bad in (VIN, VIN.lower(), VIN[-6:], VIN[:11], USER, "/Users", "/home/", "Traceback", *map(str, folders)):
        assert bad not in text, f"{bad!r} was sent in {text[:300]}"
    assert not re.search(r"\d\d:\d\d:\d\d|20\d\d-\d\d-\d\d", text), f"a time of day was sent in {text[:300]}"


def test_nothing_personal_in_any_answer_or_error(data_home, tmp_path):
    clock = Clock()
    car = planted(data_home, tmp_path)
    f = follower(data_home, clock)
    sent = []

    def collect(ask):
        f.tick()
        for path in ("/v1/live", "/v1/gauges", "/", "/v1/speed", "/v1/live/", "/v1/../config.toml"):
            for method in ("GET", "POST", "HEAD", "DELETE"):
                status, headers, body = ask.raw(path, method)
                sent.append((status, f"{headers}\n{body.decode()}"))
        return ask("/v1/live")["state"]

    states = []
    with serving(f) as ask:
        states.append(collect(ask))
        car.header()
        f.tick()
        car.row(1, rpm=800)
        states.append(collect(ask))
        car.raw(f"2.0,08:00:01,{VIN},{USER},/Users/{USER},,,x1f\r\n")
        states.append(collect(ask))
        clock.tick(6)
        states.append(collect(ask))
        car.state("{ not json " + VIN)
        clock.tick(3)
        states.append(collect(ask))
        car.state({"log": None, "test_running": True})
        clock.tick(3)
        states.append(collect(ask))
        car.stop()
        clock.tick(3)
        states.append(collect(ask))
    assert states == ["starting", "live", "live", "stalled", "error", "error", "off"]
    assert {s for s, _ in sent} >= {200, 404, 405}
    for _, text in sent:
        assert_clean(text, data_home, tmp_path)


def test_a_server_fault_says_nothing_about_the_inside(data_home, monkeypatch, capsys):
    f = follower(data_home, Clock())
    f.tick()

    def broken():
        raise RuntimeError(f"/Users/{USER}/{VIN}")

    monkeypatch.setattr(f, "live", broken)
    with serving(f) as ask:
        status, headers, body = ask.raw("/v1/live")
    assert status == 500
    answer = json.loads(body)
    assert answer["agreement"] == 1 and answer["error"] == "server_fault" and answer["cause"] and answer["fix"]
    assert_clean(f"{headers}{body.decode()}")


def test_an_unexpected_problem_in_the_reader_is_a_state_not_a_crash(data_home, monkeypatch, capsys):
    clock = Clock()
    f = follower(data_home, clock)
    monkeypatch.setattr(control, "find", lambda home, live=None: 1 / 0)
    Drive(data_home)
    f.tick()
    assert f.live()["state"] == "error"
    monkeypatch.undo()
    clock.tick(3)
    f.tick()
    assert f.live()["state"] == "starting"  # it looks again and finds the drive


def test_a_broken_request_gets_the_same_error_shape(data_home):
    f = follower(data_home, Clock())
    f.tick()
    for sent in (b"GARBAGE\r\n\r\n", b"GET /v1/live HTTP/9.9\r\n\r\n", b"GET /" + b"a" * 70000 + b" HTTP/1.1\r\n\r\n"):
        with serving(f) as ask, socket.create_connection(ask.server.server_address, timeout=10) as s:
            s.sendall(sent)
            got = b""
            try:
                while chunk := s.recv(65536):
                    got += chunk
            except ConnectionError:
                pass  # the server hung up with part of an over-long line unread
        head, _, body = got.partition(b"\r\n\r\n")
        assert b" 400 " in head.splitlines()[0], got[:200]
        assert set(json.loads(body)) == {"agreement", "error", "cause", "fix"}
        assert json.loads(body)["error"] == "bad_request"


def test_it_listens_on_this_computer_only(data_home):
    server = gauge_server.GaugeServer(0, follower(data_home, Clock()))
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert server.address == f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.server_close()
