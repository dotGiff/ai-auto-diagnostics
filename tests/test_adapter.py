"""The adapter session, port lock and port discovery. A fake ELM327 stands in for the adapter (fake_adapter.py)."""

import json
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

from autodiag import home
from autodiag.adapter import ports, session
from autodiag.adapter.lock import PortLock
from autodiag.cli import main
from autodiag.contract import AdapterError, ExitCode
from fake_adapter import FAKE_PORT, install

HOLD_LOCK = textwrap.dedent(
    """
    import sys
    from pathlib import Path
    from autodiag.adapter.lock import PortLock
    lock = PortLock(Path(sys.argv[1])).acquire()
    print("locked", flush=True)
    sys.stdin.read()
    lock.release()
    """
)


@pytest.fixture
def other_process(data_home):
    """Another process holding the adapter lock until the test ends."""
    path = home.adapter_lock_path(data_home)
    p = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    try:
        assert p.stdout.readline().strip() == "locked"
        yield p
    finally:
        p.stdin.close()
        p.wait(timeout=10)


# ------------------------------------------------------------------------------------------- port lock
def test_port_lock_stops_a_second_process(other_process, data_home):
    with pytest.raises(AdapterError) as cm:
        PortLock(home.adapter_lock_path(data_home)).acquire()
    assert cm.value.error == "port_busy"
    assert str(other_process.pid) in cm.value.cause
    assert cm.value.exit_code == ExitCode.ADAPTER


def test_second_process_gets_a_clear_message_and_the_port_stays_shut(other_process, monkeypatch, capsys):
    opened = install(monkeypatch)
    assert main(["probe", "--json"]) == ExitCode.ADAPTER
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "port_busy"
    assert "One process owns the port" in payload["fix"]
    assert opened == []  # the port was never opened


def test_lock_is_free_again_when_the_other_process_ends(data_home):
    path = home.adapter_lock_path(data_home)
    p = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    assert p.stdout.readline().strip() == "locked"
    p.kill()  # no release: the OS drops the lock with the process
    p.wait(timeout=10)
    with PortLock(path):
        pass


def test_lock_released_on_close_and_on_failed_open(data_home, monkeypatch):
    install(monkeypatch)
    path = home.adapter_lock_path(data_home)
    with session.open_adapter(FAKE_PORT, path) as e:
        assert e.lock.held
        with pytest.raises(AdapterError):
            PortLock(path).acquire()
    with PortLock(path):
        pass
    with pytest.raises(AdapterError) as cm:
        session.open_adapter("/dev/autodiag-no-such-port", path)
    assert cm.value.error == "port_unavailable"
    with PortLock(path):
        pass


# ------------------------------------------------------------------------------------------- session
def test_open_initialises_the_adapter(data_home, monkeypatch):
    opened = install(monkeypatch)
    with session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home)) as e:
        assert (e.port, e.baud) == (FAKE_PORT, session.BAUDS[0])
    assert opened[-1].written == ["ATI", *session.INIT_CMDS]
    assert opened[-1].closed


def test_session_start_sends_0100_with_the_long_wait(data_home, monkeypatch):
    install(monkeypatch)
    waits = []
    real = session.Elm._write

    def spy(self, c, wait):
        waits.append((c, wait))
        return real(self, c, wait)

    monkeypatch.setattr(session.Elm, "_write", spy)
    with session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home), start_ecu=True):
        pass
    assert waits[-1] == ("0100", session.SESSION_START_WAIT)
    assert session.SESSION_START_WAIT >= 10


def test_no_port_found(data_home, monkeypatch):
    monkeypatch.setattr(ports, "comports", lambda: [])
    with pytest.raises(AdapterError) as cm:
        session.open_adapter("auto", home.adapter_lock_path(data_home))
    assert cm.value.error == "no_port"
    assert "--port" in cm.value.fix


def test_nothing_answers_ati(data_home, monkeypatch):
    install(monkeypatch, replies={"ATI": ["?"]})
    with pytest.raises(AdapterError) as cm:
        session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home))
    assert cm.value.error == "no_answer"


def test_probe_reports_the_adapter(data_home, monkeypatch, capsys):
    install(monkeypatch)
    assert main(["probe", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["port"] == FAKE_PORT
    assert payload["elm_id"] == "ELM327 v1.4b"
    assert payload["battery"] == "12.4V"


def test_raw_through_the_fake_adapter(data_home, monkeypatch, capsys):
    opened = install(monkeypatch)
    assert main(["raw", "ATRV", "01 00", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["replies"] == [
        {"command": "ATRV", "reply": ["12.4V"]},
        {"command": "01 00", "reply": ["41 00 BE 3F A8 13"]},
    ]
    assert payload["stopped"] is None
    assert opened[-1].written[-2:] == ["ATRV", "0100"]


def test_port_flag_beats_config(data_home, monkeypatch, capsys):
    install(monkeypatch)
    home.config_path(data_home).write_text('[adapter]\nport = "/dev/not-this-one"\n', encoding="utf-8")
    monkeypatch.delenv("AUTODIAG_PORT")
    assert main(["probe", "--json"]) == ExitCode.ADAPTER
    capsys.readouterr()
    assert main(["probe", "--port", FAKE_PORT, "--json"]) == 0


# ------------------------------------------------------------------------------------------- port discovery
def port(device, vid=None, pid=None, description="", product="", manufacturer=""):
    return SimpleNamespace(
        device=device, vid=vid, pid=pid, description=description, product=product, manufacturer=manufacturer
    )


def test_find_ports_ranks_obd_adapters_first(monkeypatch):
    monkeypatch.setattr(ports, "IS_MAC", False)
    monkeypatch.setattr(
        ports,
        "comports",
        lambda: [
            port("/dev/ttyS0"),  # no USB id, no hint: not a candidate
            port("/dev/ttyUSB1", 0x1A86, 0x7523),
            port("/dev/ttyUSB2", 0x0403, 0x6001),
            port("/dev/ttyUSB0", 0x0403, 0x6015, description="OBDLink EX"),
            port("/dev/ttyACM0", 0x2341, 0x0043),
        ],
    )
    assert ports.find_ports() == ["/dev/ttyUSB0", "/dev/ttyUSB2", "/dev/ttyUSB1", "/dev/ttyACM0"]


def test_find_ports_mac_uses_cu_not_tty(monkeypatch):
    monkeypatch.setattr(ports, "IS_MAC", True)
    monkeypatch.setattr(
        ports,
        "comports",
        lambda: [port("/dev/tty.usbserial-X", 0x0403, 0x6015), port("/dev/cu.usbserial-X", 0x0403, 0x6015)],
    )
    assert ports.find_ports("auto") == ["/dev/cu.usbserial-X"]


def test_port_setting_wins_outright(monkeypatch):
    monkeypatch.setattr(ports, "comports", lambda: [port("/dev/ttyUSB0", 0x0403, 0x6015)])
    assert ports.find_ports("/dev/ttyUSB9") == ["/dev/ttyUSB9"]
    assert ports.find_ports("") == ["/dev/ttyUSB0"]


def test_ports_command_never_opens_a_port(data_home, monkeypatch, capsys):
    def no_open(*a, **k):
        raise AssertionError("port opened")

    monkeypatch.setattr(session, "open_serial", no_open)
    monkeypatch.setattr(ports, "comports", lambda: [port("/dev/ttyUSB0", 0x0403, 0x6015, description="FT231X")])
    assert main(["ports", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["candidates"] == ["/dev/ttyUSB0"]
    assert payload["ports"][0]["vid_pid"] == "0403:6015"
    assert payload["ports"][0]["chip"] == "FTDI"
