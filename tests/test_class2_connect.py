"""Ticket 44: a GM Class 2 truck (J1850 VPW, protocol 2) connects even when the adapter's automatic search misses it,
in every command that starts a session, and a car the search finds gets the same writes as before."""

from __future__ import annotations

import copy
import json
import sys
from types import SimpleNamespace

import pytest

import autodiag.drive.control as control
import golden_cars
from autodiag.adapter import session
from autodiag.capture import log as log_mod
from autodiag.cli import main
from autodiag.makes import gm
from class2_adapter import Adapter, install
from fake_adapter import FAKE_PORT

NAME = "demo-truck"
FALLBACK = ["ATSP0", "0100", "ATSP2", "0100"]  # the session's own ATSP0, the failed search, protocol 2


def truck():
    car = copy.deepcopy(golden_cars.GMT800)
    car["replies"]["04"] = {"10": "44"}
    car["replies"]["010C"] = {"10": "41 0C 00 00"}  # key on, engine off
    return car


@pytest.fixture
def folder(data_home):
    d = data_home / "vehicles" / NAME
    d.mkdir(parents=True)
    (d / "profile.md").write_text("# Demo truck\n- Make: Chevrolet\n", encoding="utf-8")
    return d


@pytest.fixture
def hw(monkeypatch, folder):
    monkeypatch.setattr(session, "LATE_WAIT", 0.01)
    return install(monkeypatch, Adapter(truck(), gm.PROFILE))


def saved(folder):
    p = folder.parents[1] / session.PROTOCOL_FILE
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def go(*argv):
    return main([*argv, "--vehicle", NAME])


CONNECTS = {
    "scan": ("scan",),
    "scan --modules": ("scan", "--modules"),
    "module discover": ("module", "discover"),
    "module read": ("module", "read", "1940"),
    "module probe": ("module", "probe"),
    "log": ("log", "warm_idle", "0.2"),
    "log --wait": ("log", "warm_idle", "0.2", "--wait", "5"),
    "charging log": ("charging", "log", "0.2"),
    "cat-temp": ("cat-temp", "--rounds", "1"),
    "live": ("live", "0.2"),
    "clear": ("clear", "--yes"),
}


@pytest.mark.parametrize("name", CONNECTS)
def test_connects_when_the_search_always_fails(name, hw, folder, capsys):
    code = go(*CONNECTS[name])
    assert code == 0, capsys.readouterr().err
    asked = hw.asked()
    # most ask for the VIN first, to know which car this is; a scan and a log connect first
    first = "0100" if name.split()[0] in ("scan", "log", "live") else "0902"
    assert asked[:4] == ["ATSP0", first, "ATSP2", "0100"]
    assert asked.count("ATSP2") == 1
    assert (hw.saved, hw.log[-1]) == ("0", "ATSP0")  # the next app or car finds automatic search
    assert saved(folder) == {"protocol": "2"}

    before = len(hw.log)  # next time: protocol 2 first, no failed search
    assert go(*CONNECTS[name]) == 0
    assert hw.asked(before)[:3] == ["ATSP0", "ATSP2", "0100"]
    assert "ATSP0" not in hw.asked(before)[1:-1] and hw.saved == "0"


@pytest.mark.parametrize("name", CONNECTS)
def test_a_class2_truck_the_search_finds_sends_nothing_extra(name, hw, folder):
    hw.finds = True
    assert go(*CONNECTS[name]) == 0
    assert "ATSP2" not in hw.log and hw.log.count("ATSP0") == 1
    assert saved(folder) is None


def test_leak_hunt_connects_too(hw, folder, capsys):
    go("leak-hunt", "0.001")  # this truck has no wideband sensors, so it stops there: after connecting
    assert hw.asked()[:4] == ["ATSP0", "0902", "ATSP2", "0100"] and hw.saved == "0"
    assert "leak hunt needs PIDs" in capsys.readouterr().err


def plain(e, request="0100", wait=10, vehicle_dir=None, send=None, tries=2, class2_first=None):
    """How every caller asked before ticket 44."""
    return send(request, wait) if send else e.cmd(request, wait=wait)


CAN_COMMANDS = {
    "scan": ("scan",),
    "log": ("log", "warm_idle", "0.2"),
    "charging log": ("charging", "log", "0.2"),
    "cat-temp": ("cat-temp", "--rounds", "1"),
    "live": ("live", "0.2"),
}


def one_of_each(writes):
    """The write log with a timed command's repeated live reads left out (how many fit depends on the clock)."""
    return list(dict.fromkeys(writes)), writes[: writes.index("0100") + 2], writes.count("0100")


@pytest.mark.parametrize("name", CAN_COMMANDS)
def test_a_can_car_gets_exactly_the_writes_it_always_did(name, monkeypatch, folder):
    logs = []
    for old in (False, True):
        with monkeypatch.context() as m:
            hw = install(m, Adapter(copy.deepcopy(golden_cars.CAN11_SPARK), finds=True))
            if old:
                for mod in [x for n, x in sys.modules.items() if n.startswith("autodiag.")]:
                    if getattr(mod, "connect", None) is session.connect and mod is not session:
                        m.setattr(mod, "connect", plain)
            go(*CAN_COMMANDS[name])
        logs.append(hw.log)
    new, before = logs
    if name in ("scan", "cat-temp"):
        assert new == before
    assert one_of_each(new) == one_of_each(before)
    assert "ATSP2" not in new and new.count("ATSP0") == 1
    assert saved(folder) is None


# --------------------------------------------------------------------------------------------- drive and the logger
def test_drive_starts_logger_child_connects(hw, folder, monkeypatch):
    started = []
    monkeypatch.setattr(control, "spawn", lambda argv, *a, **k: started.append(argv) or 1)
    monkeypatch.setattr(control.time, "sleep", lambda s: None)
    go("drive", "start", "--hours", "0.0003", "--no-watch")
    argv = started[0]
    child = [str(a) for a in argv[argv.index("log") :]]
    assert main(child) == 0
    assert hw.asked()[:4] == FALLBACK and saved(folder) == {"protocol": "2"}


def test_log_wait_connects_again_after_an_unplug(hw, folder, monkeypatch):
    """`log --wait` opens the adapter again itself when it goes away: the new session gets the fallback too."""
    monkeypatch.setattr(log_mod.time, "sleep", lambda s: None)

    def hook(n):  # the adapter is pulled out as it is asked on protocol 2, and the first port stays dead
        if len(hw.ports) == 1 and hw.log.count("0100") >= 2:
            raise OSError("gone")

    hw.hook = hook
    assert go("log", "warm_idle", "0.2", "--wait", "5") == 0
    assert len(hw.ports) == 2
    assert hw.asked()[:8] == FALLBACK + FALLBACK
    assert hw.saved == "0"


# ------------------------------------------------------------------------------------------------------------- raw
def raw(capsys, *cmds):
    code = main(["raw", *cmds, "--json"])
    return code, json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("first", ["0100", "010C"])
def test_raw_connects_and_asks_what_was_asked(first, hw, capsys):
    code, out = raw(capsys, "ATRV", first)
    assert code == 0, out
    reply = "41 00" if first == "0100" else "41 0C 00 00"
    assert out["replies"][1]["reply"][0].startswith(reply)
    assert hw.asked() == ["ATSP0", first, "ATSP2", "0100", *([first] if first != "0100" else []), "ATSP0"]


def test_raw_leaves_a_protocol_the_batch_picked_alone(hw, capsys):
    raw(capsys, "ATSP6", "0100")
    assert hw.asked() == ["ATSP0", "ATSP6", "0100"] and hw.saved == "6"


# --------------------------------------------------------------------------------------------------------- key off
@pytest.mark.parametrize("name", ["scan", "scan --modules", "module discover", "module read", "log", "clear"])
@pytest.mark.parametrize("remembered", [False, True])
def test_key_off_is_a_clear_exit_3(name, remembered, hw, folder, capsys):
    hw.key = False
    if remembered:
        session.remember_protocol(folder.parents[1])
    assert go(*CONNECTS[name]) == (5 if name == "clear" else 3)  # clear refuses, as it did
    err = capsys.readouterr().err
    order = [session.SEARCH_NAME, session.CLASS2_NAME]
    assert ", then ".join(order[::-1] if remembered else order) in err
    for word in ("key", "adapter", "search"):
        assert word in err
    if name.startswith("scan"):
        assert hw.asked().count("0100") == 2  # the search and protocol 2, once each
    # clear: which car, then itself; module: which car, its VIN check, then itself
    assert hw.asked().count("ATSP2") == {"module": 3, "clear": 2}.get(name.split()[0], 1)
    assert hw.saved == "0"
    assert saved(folder) == ({"protocol": "2"} if remembered else None)  # a key-off truck is not forgotten


class Scripted:
    """An adapter session by its replies; records each command with the wait it was given."""

    def __init__(self, replies):
        self.replies, self.sent = {k: list(v) for k, v in replies.items()}, []

    def cmd(self, c, wait=5.0):
        self.sent.append((c, wait))
        q = self.replies.get(c) or [["OK"]]
        return q.pop(0) if len(q) > 1 else q[0]

    def more(self, wait=1.0):
        self.sent.append(("<more>", wait))
        return []


FAILED = ["SEARCHING...", "UNABLE TO CONNECT"]


def test_key_off_adds_at_most_seven_seconds():
    e = Scripted({"0100": [FAILED, ["NO DATA"]]})
    assert session.connect(e) == FAILED  # the search's own words, so callers still see key off
    assert e.sent == [("0100", 10), ("ATSP2", 2.0), ("0100", 3.0), ("ATSP0", 2.0)]
    assert sum(w for _, w in e.sent[1:]) == 7


@pytest.mark.parametrize("reply", [["41 00 BE 1F A8 13"], ["NO DATA"], ["CAN ERROR"], ["BUS INIT: ...ERROR"], []])
def test_only_a_failed_search_tries_protocol_2(reply):
    e = Scripted({"0100": [reply]})
    assert session.connect(e) == reply
    assert e.sent == [("0100", 10)]


def test_a_late_unable_to_connect_still_falls_back(monkeypatch):
    e = Scripted({"0100": [["SEARCHING..."], ["41 00 80 00 00 00"]]})
    monkeypatch.setattr(e, "more", lambda wait: ["UNABLE TO CONNECT"], raising=False)
    assert session.connect(e) == ["41 00 80 00 00 00"]


def test_no_ok_to_protocol_2_asks_nothing_and_still_puts_the_search_back():
    e = Scripted({"0100": [FAILED], "ATSP2": [["?"]]})
    assert session.connect(e) == FAILED
    assert [c for c, _ in e.sent] == ["0100", "ATSP2", "ATSP0"]


# ---------------------------------------------------------------------------------------------- remembered protocol
@pytest.mark.parametrize(
    "text",
    ["", "{", "[]", "null", '"2"', "{}", '{"protocol": null}', '{"protocol": 2}', '{"protocol": "6"}', "[" * 100_000],
)
def test_a_damaged_value_is_ignored(text, hw, folder):
    (folder.parents[1] / session.PROTOCOL_FILE).write_text(text, encoding="utf-8")
    assert go("scan") == 0
    assert hw.asked()[:4] == FALLBACK
    assert saved(folder) == {"protocol": "2"}


def test_a_value_that_is_not_text_is_ignored(folder):
    (folder.parents[1] / session.PROTOCOL_FILE).write_bytes(b"\xff\xfe\x00")
    assert session.remembered_protocol(folder.parents[1]) is None
    (folder.parents[1] / session.PROTOCOL_FILE).unlink()
    (folder.parents[1] / session.PROTOCOL_FILE).mkdir()
    assert session.remembered_protocol(folder.parents[1]) is None
    session.remember_protocol(folder.parents[1])  # can't be written: no error
    session.forget_protocol(folder.parents[1])


def test_a_wrong_value_falls_back_to_the_search_and_is_dropped(monkeypatch, folder):
    hw = install(monkeypatch, Adapter(copy.deepcopy(golden_cars.CAN11_SPARK), finds=True))
    session.remember_protocol(folder.parents[1])
    assert go("scan") == 0
    assert hw.asked()[:5] == ["ATSP0", "ATSP2", "0100", "ATSP0", "0100"]
    assert saved(folder) is None
    before = len(hw.log)
    assert go("scan") == 0
    assert hw.asked(before)[:2] == ["ATSP0", "0100"] and "ATSP2" not in hw.log[before:]


def test_an_unwritable_folder_never_stops_a_session(hw, folder, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(session, "replace_text", full)
    e = Scripted({"0100": [FAILED, ["41 00 80 00 00 00"]]})
    e.lock = SimpleNamespace(path=folder.parents[1] / "adapter.lock")
    assert session.connect(e) == ["41 00 80 00 00 00"]


# ------------------------------------------------------------------------------------- how the adapter is left
def test_active_test_session_start_uses_the_same_step(hw, folder, tmp_path):
    with session.open_adapter(FAKE_PORT, folder.parents[1] / "adapter.lock") as e:
        e.start_session()
        assert e.class2 and hw.saved == "2"
    assert hw.saved == "0" and saved(folder) == {"protocol": "2"}


@pytest.mark.parametrize("ex", [KeyboardInterrupt, RuntimeError, OSError])
def test_an_interrupted_session_puts_the_search_back(ex, hw, tmp_path):
    with pytest.raises(ex), session.open_adapter(FAKE_PORT, tmp_path / "adapter.lock") as e:
        session.connect(e)
        assert hw.saved == "2"
        raise ex
    assert hw.saved == "0" and hw.ports[-1].closed


def test_a_second_ctrl_c_while_closing_still_puts_the_search_back(hw, tmp_path):
    lock = tmp_path / "adapter.lock"
    e = session.open_adapter(FAKE_PORT, lock)
    session.connect(e)
    assert hw.saved == "2"

    def again(n):
        hw.hook = None
        raise KeyboardInterrupt

    hw.hook = again
    with pytest.raises(KeyboardInterrupt):
        e.close()
    assert hw.saved == "0" and hw.ports[-1].closed
    session.open_adapter(FAKE_PORT, lock).close()  # the lock is free


def test_an_unplugged_adapter_still_frees_the_lock(hw, tmp_path):
    lock = tmp_path / "adapter.lock"
    e = session.open_adapter(FAKE_PORT, lock)
    session.connect(e)

    def gone(n):
        raise OSError("gone")

    hw.hook = gone
    e.close()
    hw.hook = None
    session.open_adapter(FAKE_PORT, lock).close()  # not AdapterError port_busy
    assert hw.saved == "0"  # opening always sends ATSP0


def test_a_poll_heals_an_adapter_a_killed_session_left_on_protocol_2(hw, tmp_path):
    hw.saved = hw.now = "2"
    e = session.open_for_poll(FAKE_PORT, tmp_path / "adapter.lock")
    assert e.class2
    assert session.connect(e)[0].startswith("41 00")
    e.close()
    assert hw.saved == "0"


def test_the_error_names_only_what_was_tried(hw, folder):
    session.remember_protocol(folder.parents[1])
    with session.open_adapter(FAKE_PORT, folder.parents[1] / "adapter.lock") as e:
        assert session.connect(e)
        assert session.tried_text(e) == session.CLASS2_NAME
