"""Waiting for the adapter and the car, and log file names (ported from the old repo's WaitForAdapter and LogNames)."""

import contextlib
import io
from pathlib import Path
from unittest import mock

import pytest
import serial

from autodiag.adapter import session
from autodiag.adapter.session import AdapterError
from autodiag.capture import log as obd_log


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def time(self):
        return self.t

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeElm:
    def __init__(self, replies=None):
        self.sent = []
        self.replies = replies or {}
        self.closed = False

    def cmd(self, c, wait=5.0):
        self.sent.append(c)
        return self.replies.get(c, ["41 00 BE 3E B8 11"] if c == "0100" else ["OK"])

    def close(self):
        self.closed = True


def wait(opener, limit=60):
    clock = FakeClock()
    out = io.StringIO()
    with mock.patch.object(session, "time", clock), contextlib.redirect_stdout(out):
        try:
            got = session.wait_for_adapter("auto", Path("x.lock"), limit, opener=opener)
        except AdapterError as ex:
            got = ex
    return clock, out.getvalue(), got


def test_keeps_waiting_while_port_is_up_but_adapter_unpowered():
    elm = FakeElm()
    answers = iter(["no_answer", "no_answer", "no_port", elm])

    def opener():
        a = next(answers)
        if isinstance(a, str):
            raise AdapterError(a, "cause", "fix")
        return a

    clock, out, got = wait(opener)
    assert got is elm
    assert out.count("doesn't answer") == 1 and out.count("plugged in") == 1


def test_still_gives_up_at_the_deadline():
    def opener():
        raise AdapterError("no_port", "No adapter port found.", "Plug it in.")

    clock, out, got = wait(opener, limit=60)
    assert isinstance(got, AdapterError) and got.error == "adapter_wait_timeout"
    assert clock.t >= 1060
    assert out.count("Waiting for the OBD adapter") == 1


def test_permission_denied_stops_now():
    calls = []

    def opener():
        calls.append(1)
        ex = AdapterError("port_unavailable", "Permission denied on the port.", "Add yourself to dialout.")
        ex.can_wait = False
        raise ex

    clock, out, got = wait(opener)
    assert isinstance(got, AdapterError) and got.error == "port_unavailable"
    assert "dialout" in got.fix
    assert len(calls) == 1 and clock.t == 1000.0


def test_busy_port_is_said_once():
    def opener():
        raise AdapterError("port_busy", "The port is busy.", "Another program may hold the port.")

    clock, out, got = wait(opener, limit=20)
    assert out.count("The port is busy.") == 1
    assert "plugged in" not in out
    assert got.error == "adapter_wait_timeout" and "busy" in got.cause


def test_unplugged_mid_probe_keeps_waiting():
    elm = FakeElm()
    answers = iter([serial.SerialException("device reports readiness to read but returned no data"), OSError(6), elm])

    def opener():
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a

    clock, out, got = wait(opener)
    assert got is elm


def test_unrelated_adapter_errors_are_not_waited_out():
    def opener():
        raise AdapterError("not_elm", "That port is not an ELM327.", "Pick another --port.")

    clock, out, got = wait(opener)
    assert got.error == "not_elm" and clock.t == 1000.0


def test_wait_for_car_waits_for_key_on():
    clock = FakeClock()
    replies = iter([["NO DATA"], ["UNABLE TO CONNECT"], ["41 00 BE 3E B8 11"]])

    class Car(FakeElm):
        def cmd(self, c, wait=5.0):
            self.sent.append(c)
            return next(replies) if c == "0100" else ["OK"]

    car = Car()
    with mock.patch.object(obd_log, "time", clock), contextlib.redirect_stdout(io.StringIO()) as out:
        got = obd_log.wait_for_car(300, lambda left: car)
    assert got is car
    assert car.sent.count("0100") == 3
    assert out.getvalue().count("waiting for key ON") == 1


def test_wait_for_car_gives_up_and_closes():
    clock = FakeClock()
    car = FakeElm({"0100": ["NO DATA"]})
    with mock.patch.object(obd_log, "time", clock), contextlib.redirect_stdout(io.StringIO()):
        with pytest.raises(SystemExit, match="Turn the key fully to ON"):
            obd_log.wait_for_car(30, lambda left: car)
    assert car.closed


def test_log_restarts_never_overwrite(tmp_path):
    paths = []
    for i in range(3):
        f, p = obd_log.log_path(tmp_path, "warm_idle")
        with f:
            f.write(f"run {i}\n")
        paths.append(p)
    assert len(set(paths)) == 3
    assert [p.read_text() for p in paths] == ["run 0\n", "run 1\n", "run 2\n"]
    assert all(p.parent == tmp_path / "logs" for p in paths)


def test_log_out_is_exact_and_refuses_to_overwrite(tmp_path):
    out = tmp_path / "elsewhere" / "x_test_drive.csv"
    f, p = obd_log.log_path(tmp_path, "test_drive", str(out))
    f.write("keep\n")
    f.close()
    assert p == out
    with pytest.raises(SystemExit, match="not overwriting"):
        obd_log.log_path(tmp_path, "test_drive", str(out))
    assert out.read_text() == "keep\n"


def test_wait_for_car_ctrl_c_closes_the_port():
    clock = FakeClock()

    class Car(FakeElm):
        def cmd(self, c, wait=5.0):
            if c == "0100":
                raise KeyboardInterrupt
            return ["OK"]

    car = Car()
    with mock.patch.object(obd_log, "time", clock), contextlib.redirect_stdout(io.StringIO()):
        with pytest.raises(KeyboardInterrupt):
            obd_log.wait_for_car(300, lambda left: car)
    assert car.closed
