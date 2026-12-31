"""Ticket 53: which saved car is the adapter plugged into, on CAN and on a GM Class 2 truck (J1850 VPW). Every car and
VIN here is made up and on the allow-list."""

from __future__ import annotations

import json
import re
import time

import pytest

from autodiag import vin_check
from autodiag.adapter import session
from autodiag.capture import which_car as wc
from autodiag.cli import main
from autodiag.commands import car as car_command
from autodiag.contract import ExitCode
from autodiag.makes import gm
from class2_adapter import Adapter, install
from golden_cars import ascii_hex
from test_class2_scan_gaps import vin_truck
from test_golden_output import check, pinned

VIN = "1FTFW1EF2EF123456"
BAD_DIGIT = "1FTFW1EF3EF123456"
SAME_ENDING = "3FAFAKE01CR123456"  # another car whose VIN ends the same
OTHER_ENDING = "654321"
SECRET = VIN[:11]


def can_car(vin=VIN, reply=None):
    replies = {"0100": {"7E8": "41 00 BE 3F A8 13"}}
    if reply is not None:
        replies["0902"] = reply
    elif vin:
        replies["0902"] = {"7E8": "49 02 01 " + ascii_hex(vin)}
    return {"protocol": "6", "volts": "12.6V", "replies": replies}


def class2_car(vin=VIN):
    """Mode 09 refused, the VIN in the engine computer's blocks."""
    return vin_truck(vin)


CARS = {"CAN": can_car, "Class 2": class2_car}


def save(home, name, profile=None, card=None, scans=(), listing=False, card_source=None):
    d = home / ("listings" if listing else "vehicles") / name
    (d / "scans").mkdir(parents=True)
    if profile is not None:
        (d / "profile.md").write_text(f"# Demo\n- VIN ending: {profile}\n", encoding="utf-8")
    if card is not None:
        (d / "scorecard.json").write_text(
            json.dumps({"vehicle": {"vin": card, "vin_source": card_source}}), encoding="utf-8"
        )
    for i, vin in enumerate(scans):
        (d / "scans" / f"scan_2026-01-0{i + 1}_0900.json").write_text(json.dumps({"vin": vin}), encoding="utf-8")
    return d


@pytest.fixture
def plug(monkeypatch):
    monkeypatch.setattr(session, "LATE_WAIT", 0.01)
    monkeypatch.setattr(session, "DRAIN_WAIT", 0.05)
    monkeypatch.setattr(session, "QUIET_WAIT", 0.02)
    monkeypatch.setattr(session, "SYNC_WAIT", 0.1)

    def go(car, finds=None):
        finds = car["protocol"] != "2" if finds is None else finds
        return install(monkeypatch, Adapter(car, gm.PROFILE, finds=finds))

    return go


@pytest.fixture
def ask(plug, data_home):
    """Open an adapter in `car` and ask which car it is: (answer, what was written after the adapter opened)."""

    def go(car, **options):
        hw = plug(car)
        with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
            start = len(hw.log)
            got = wc.which_car(e, data_home, **options)
            return got, hw.log[start:]

    return go


def car_requests(log):
    return [c for c in log if not c.startswith(("AT", "ST"))]


# ----------------------------------------------------------------------------------------------- the answers


@pytest.mark.parametrize("bus", CARS)
def test_match(bus, ask, data_home):
    save(data_home, "other", profile=OTHER_ENDING)
    d = save(data_home, "mine", profile=VIN[-6:])
    got, log = ask(CARS[bus]())
    assert (got.answer, got.car.folder, got.car.owned, got.car.matched_by) == (wc.MATCH, d, True, ("profile.md",))
    assert got.vin_ending == VIN[-6:] and got.restored and not got.car.whole
    assert log[-1] == "ATH0"


@pytest.mark.parametrize("bus", CARS)
def test_unknown_vin(bus, ask, data_home):
    save(data_home, "other", profile=OTHER_ENDING)
    save(data_home, "nothing-on-file")
    got, _ = ask(CARS[bus]())
    assert (got.answer, got.car, got.cars, got.vin_ending) == (wc.UNKNOWN, None, (), VIN[-6:])


@pytest.mark.parametrize("bus", CARS)
def test_several(bus, ask, data_home):
    a, b = save(data_home, "a", profile=VIN[-6:]), save(data_home, "b", card=VIN)
    got, _ = ask(CARS[bus]())
    assert got.answer == wc.SEVERAL and got.car is None
    assert [c.folder for c in got.cars] == [a, b]


@pytest.mark.parametrize("bus", CARS)
def test_an_owned_car_wins_over_its_own_listing(bus, ask, data_home):
    listing = save(data_home, "a-listing", card=VIN, listing=True)
    owned = save(data_home, "mine", profile=VIN[-6:])
    got, _ = ask(CARS[bus]())
    assert got.answer == wc.MATCH and got.car.folder == owned
    assert [c.folder for c in got.cars] == [owned, listing]


def test_a_listing_alone_matches_and_two_listings_do_not(ask, data_home):
    a = save(data_home, "a", card=VIN, listing=True)
    got, _ = ask(can_car())
    assert got.answer == wc.MATCH and got.car.folder == a and not got.car.owned and got.car.whole
    save(data_home, "b", card=VIN, listing=True)
    save(data_home, "mine", profile=VIN[-6:])
    assert ask(can_car())[0].answer == wc.SEVERAL


@pytest.mark.parametrize("bus", CARS)
def test_a_folder_whose_files_disagree_is_not_matched(bus, ask, data_home):
    d = save(data_home, "mixed", profile=VIN[-6:], card="*" * 11 + OTHER_ENDING)
    got, _ = ask(CARS[bus]())
    assert got.answer == wc.DISAGREE and got.car is None and got.cars == ()
    assert got.disagree[0].folder == d
    assert dict(got.disagree[0].sources) == {"profile.md": VIN[-6:], "scorecard.json": OTHER_ENDING}


def test_a_disagreeing_folder_and_a_clean_match(ask, data_home):
    """An owned clean match stands; a listing doesn't win over an owned car that may be this one."""
    listing = save(data_home, "listing", card=VIN, listing=True)
    mixed = save(data_home, "mixed", profile=OTHER_ENDING, scans=[VIN])
    got, _ = ask(can_car())
    assert got.answer == wc.DISAGREE and got.car is None and [c.folder for c in got.cars] == [listing]
    owned = save(data_home, "owned", profile=VIN[-6:])
    got, _ = ask(can_car())
    assert got.answer == wc.MATCH and got.car.folder == owned and got.disagree[0].folder == mixed


# --------------------------------------------------------------------------------------- what a car is known by


def test_whole_vins_are_compared_when_both_are_whole(data_home):
    save(data_home, "same-ending", card=SAME_ENDING)
    assert wc.find(data_home, VIN).answer == wc.UNKNOWN
    save(data_home, "ending-only", profile=VIN[-6:])
    assert wc.find(data_home, VIN).car.folder.name == "ending-only"


def test_a_whole_vin_rules_a_car_out_though_the_last_6_fit(data_home):
    """The folder's own files agree, so it is another car, not a folder whose files disagree."""
    save(data_home, "same-ending", profile=VIN[-6:], card=SAME_ENDING)
    got = wc.find(data_home, VIN)
    assert (got.answer, got.disagree) == (wc.UNKNOWN, ())


def test_the_newest_scan_with_a_vin_counts(data_home):
    d = save(data_home, "mine", scans=[SAME_ENDING, VIN, None])
    got = wc.find(data_home, VIN)
    assert got.car.folder == d and got.car.matched_by == ("scans/scan_2026-01-02_0900.json",)


@pytest.mark.parametrize("bad", ["{", "[]", '{"vehicle": null}', '{"vehicle": {"vin": 5}}', ""])
def test_a_damaged_file_is_passed_over(bad, data_home):
    d = save(data_home, "mine", scans=[VIN])
    (d / "scorecard.json").write_text(bad, encoding="utf-8")
    (d / "scans" / "scan_2026-02-01_0900.json").write_text(bad, encoding="utf-8")
    assert wc.find(data_home, VIN).car.folder == d


def test_a_garbled_saved_vin_is_no_vin(data_home):
    d = save(data_home, "mine", profile=VIN[-6:], card=BAD_DIGIT, scans=[BAD_DIGIT])
    assert [s.source for s in vin_check.saved_vins(d)] == ["profile.md"]


# ------------------------------------------------------------------------------------------------------ no VIN


@pytest.mark.parametrize(
    "reply, reason, refused",
    [
        ({"7E8": "7F 09 11"}, wc.REFUSED, True),
        ({"7E8": "7F 09 21"}, wc.NO_ANSWER, False),  # busy: asking again may work
        ("NO DATA", wc.NO_ANSWER, False),
        ({"7E8": "49 02 01 " + ascii_hex(BAD_DIGIT)}, wc.GARBLED, False),
        ({"7E8": "49 02 01 " + ascii_hex(VIN[:12])}, wc.GARBLED, False),
        ({"7E8": "49 02 01 " + ascii_hex("IOQ" + VIN[3:])}, wc.GARBLED, False),
    ],
)
def test_no_vin_on_can(reply, reason, refused, ask, data_home):
    save(data_home, "mine", profile=VIN[-6:])
    got, log = ask(can_car(reply=reply))
    assert (got.answer, got.reason, got.refused, got.vin_ending) == (wc.NO_VIN, reason, refused, None)
    assert got.restored and car_requests(log) == ["0902"]


@pytest.mark.parametrize(
    "lines, reason, refused",
    [
        (["7E8 03 7F 09 78", "7E8 03 7F 09 31"], wc.REFUSED, True),  # "wait", then no
        (["7E9 03 7F 09 11", "7E8 21 46 57 31 45 46 32 45"], wc.GARBLED, False),  # the VIN's first frame lost
        (["7E8 10 14 49 02 01 31 46 54 <RX ERROR", "7E9 03 7F 09 11"], wc.GARBLED, False),
        (["7E9 03 7F 09 11", "CAN ERROR"], wc.NO_ANSWER, False),
        (["48 6B 10 7F 09 02 78 5A", "48 6B 10 7F 09 02 11 5A"], wc.REFUSED, True),  # J1850: a checksum at the end
        (["48 6B 10 7F 09 02 22 5A"], wc.NO_ANSWER, False),  # not now
    ],
)
def test_what_a_mixed_plain_reply_means(lines, reason, refused, plug, data_home):
    def reply(hw, e):
        hw.hook = lambda c: list(lines) if c == "0902" else None

    got, _, _ = in_a_log(plug, data_home, can_car(), before=reply, plain_only=True)
    assert (got.answer, got.reason, got.refused) == (wc.NO_VIN, reason, refused)


@pytest.mark.parametrize("vin, answer", [(VIN, wc.MATCH), (BAD_DIGIT, wc.NO_VIN)])
def test_another_computers_refusal_is_not_the_cars(vin, answer, ask, data_home):
    save(data_home, "mine", profile=VIN[-6:])
    got, _ = ask(can_car(reply={"7E8": "49 02 01 " + ascii_hex(vin), "7E9": "7F 09 11"}))
    assert (got.answer, got.refused) == (answer, False)


@pytest.mark.parametrize("block", ["01", "02", "03"])
def test_no_vin_on_class2_when_a_block_is_garbled(block, ask, data_home):
    save(data_home, "mine", profile=VIN[-6:])
    car = class2_car()
    car["modules"]["10"][f"3C{block}"] = f"7C {block} " + ascii_hex("ZZZZ")
    got, _ = ask(car)
    assert (got.answer, got.reason, got.refused, got.restored) == (wc.NO_VIN, wc.REFUSED, True, True)


def test_a_class2_car_that_only_ignores_mode_09_still_has_its_blocks_read(ask, data_home):
    d = save(data_home, "mine", profile=VIN[-6:])
    car = class2_car()
    car["replies"]["0902"] = "NO DATA"
    got, _ = ask(car)
    assert got.car.folder == d and not got.refused


def test_key_off_is_no_answer_and_leaves_automatic_search_on(plug, data_home):
    hw = plug(can_car())
    hw.key = False
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        got = wc.which_car(e, data_home)
        assert not e.class2 and hw.now == "0"
    assert (got.answer, got.reason, got.refused) == (wc.NO_VIN, wc.NO_ANSWER, False)


@pytest.mark.parametrize("bus, gone_at", [("CAN", "0902"), ("Class 2", "3C02")])
def test_an_adapter_that_goes_away_mid_read_raises(bus, gone_at, plug, data_home):
    save(data_home, "mine", profile=VIN[-6:])
    hw = plug(CARS[bus]())
    gone = []

    def hook(c):
        if c == gone_at or gone:
            gone.append(c)
            raise OSError("device not configured")

    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        hw.hook = hook
        with pytest.raises(OSError, match="not configured"):
            wc.which_car(e, data_home, seconds=5)
        assert e.deadline is None


def test_an_adapter_that_does_not_confirm_is_not_restored(plug, data_home):
    d = save(data_home, "mine", profile=VIN[-6:])
    hw = plug(class2_car())
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        hw.hook = lambda c: ["?"] if c == "ATSH686AF1" else None
        got = wc.which_car(e, data_home)
    assert got.car.folder == d and got.restored is False


# ------------------------------------------------------------------------------------- what it costs the car


def test_requests_on_can(ask, data_home):
    _, log = ask(can_car())
    assert log == ["ATH1", "0902", "ATH0"]


def test_requests_on_class2(ask, data_home):
    """The first three go out while the session finds the car; a connected session sends the last four."""
    _, log = ask(class2_car())
    assert car_requests(log) == ["0902", "0100", "0902", "3C01", "3C02", "3C03"]


# ---------------------------------------------------------------------- a logger's session, and the time limit


def in_a_log(plug, data_home, car, before=None, **options):
    """which_car in a session a logger has running: connected, headers on. (answer, log, still on the same protocol,
    can the next request be read with headers)."""
    hw = plug(car)
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        e.cmd("ATH1")
        session.connect(e)
        if before:
            before(hw, e)
        start, protocol = len(hw.log), (hw.now, hw.saved, e.class2)
        t = time.monotonic()
        got = wc.which_car(e, data_home, running=True, **options)
        took = time.monotonic() - t
        log = hw.log[start:]
        assert (hw.now, hw.saved, e.class2) == protocol and e.deadline is None
        assert not any(c.startswith(("ATSP", "ATTP", "ATCRA", "ATCF", "ATCM", "ATH0")) for c in log[-1:])
        assert not any(c.startswith(("ATSP", "ATTP")) for c in log)
        head = "7E8" if car["protocol"] == "6" else "48 6B 10"
        if got.restored:
            assert any(ln.startswith(head) for ln in e.cmd("0100"))
        return got, log, took


@pytest.mark.parametrize("bus", CARS)
def test_in_a_running_log_headers_stay_on_and_the_protocol_is_untouched(bus, plug, data_home):
    d = save(data_home, "mine", profile=VIN[-6:])
    got, log, _ = in_a_log(plug, data_home, CARS[bus](), seconds=5)
    assert got.car.folder == d and got.restored and log[-1] == "ATH1"
    assert car_requests(log) == {"CAN": ["0902"], "Class 2": ["0902", "3C01", "3C02", "3C03"]}[bus]
    assert got.refused is (bus == "Class 2")


def test_a_running_log_whose_car_stopped_answering_never_searches(plug, data_home):
    def key_off(hw, e):
        hw.hook = lambda c: ["UNABLE TO CONNECT"] if c == "0902" else None

    got, log, _ = in_a_log(plug, data_home, can_car(), before=key_off)
    assert got.reason == wc.NO_ANSWER and log == ["0902", "ATH1"]


@pytest.mark.parametrize("reply, refused", [({"10": "7F 09 02 11"}, True), ("NO DATA", False)])
def test_plain_only_never_reads_the_blocks_and_says_if_it_was_refused(reply, refused, plug, data_home):
    save(data_home, "mine", profile=VIN[-6:])
    car = class2_car()
    car["replies"]["0902"] = reply
    got, log, _ = in_a_log(plug, data_home, car, plain_only=True)
    assert car_requests(log) == ["0902"]
    assert (got.answer, got.refused) == (wc.NO_VIN, refused)
    assert got.reason == (wc.REFUSED if refused else wc.NO_ANSWER)


@pytest.mark.parametrize("bus, cut_at", [("CAN", "0902"), ("Class 2", "0902"), ("Class 2", "3C 02")])
def test_time_limit_when_a_reply_never_comes(bus, cut_at, plug, data_home):
    """The adapter takes the request and never finishes its reply: the time runs out, and it is put back."""
    save(data_home, "mine", profile=VIN[-6:])
    got, log, took = in_a_log(
        plug, data_home, CARS[bus](), before=lambda hw, e: hw.ports[-1].silent.add(cut_at), seconds=1
    )
    assert (got.answer, got.reason, got.vin_ending) == (wc.NO_VIN, wc.OUT_OF_TIME, None)
    assert got.refused is (cut_at == "3C 02")
    assert got.restored and log[-1] == "ATH1" and took < 1.2


@pytest.mark.parametrize("slow, answer", [(0.2, wc.MATCH), (0.7, wc.NO_VIN)])
def test_time_limit_with_a_car_that_answers_slowly(slow, answer, monkeypatch, data_home):
    from fake_adapter import FakeSerial

    monkeypatch.setattr(session, "DRAIN_WAIT", 0.05)
    monkeypatch.setattr(session, "QUIET_WAIT", 0.02)
    save(data_home, "mine", profile=VIN[-6:])
    s = FakeSerial({"0902": ["49 02 01 " + ascii_hex(VIN)], "ATI": ["ELM327 v1.4b"]}, True, late={"0902": slow})
    e = session.Elm(s, "fake", 38400)
    e.cmd("ATH1")
    t = time.monotonic()
    got = wc.which_car(e, data_home, seconds=1, running=True)
    assert time.monotonic() - t < 1.2
    assert got.answer == answer and got.restored and s.headers
    assert got.reason == (None if answer == wc.MATCH else wc.OUT_OF_TIME)


def test_time_limit_of_5_seconds_with_the_real_waits(monkeypatch, data_home):
    """No wait shortened: an adapter still busy with the VIN request is stopped and put back inside the 5 s."""
    from fake_adapter import FakeSerial

    s = FakeSerial({"ATI": ["ELM327 v1.4b"]}, True, late={"0902": 60})
    e = session.Elm(s, "fake", 38400)
    e.cmd("ATH1")
    t = time.monotonic()
    got = wc.which_car(e, data_home, seconds=5, running=True)
    assert time.monotonic() - t < 5.3
    assert got.reason == wc.OUT_OF_TIME and got.restored and s.headers


def test_time_limit_with_an_adapter_that_stops_answering(plug, data_home):
    """Nothing at all comes back any more: it still returns in time and says the adapter isn't confirmed."""

    def dead(hw, e):
        monkey = hw.ports[-1]
        monkey.read = lambda n=1: b""

    got, _, took = in_a_log(plug, data_home, class2_car(), before=dead, seconds=1)
    assert (got.reason, got.restored) == (wc.OUT_OF_TIME, False) and took < 1.2


def test_time_limit_in_a_new_session_puts_automatic_search_back(plug, data_home):
    """The time runs out in the try on protocol 2: the adapter is not left on it."""
    hw = plug(class2_car())
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        hw.ports[-1].silent.add("0100")
        got = wc.which_car(e, data_home, seconds=1)
        assert got.reason == wc.OUT_OF_TIME and got.restored
        assert not e.class2 and hw.saved == "0" and hw.log[-1] == "ATH0"


@pytest.mark.parametrize(
    "silent, reason",
    [(None, None), ("0902", wc.OUT_OF_TIME), ("3C 01", wc.REFUSED), ("3C 03", wc.REFUSED)],  # a block gets 2 s
)
def test_time_limit_of_5_seconds_on_class2_with_a_real_serial_ports_reads(silent, reason, monkeypatch, data_home):
    """No wait shortened, and read(n) takes its whole 0.2 s unless n bytes are there, as pyserial's does."""
    save(data_home, "mine", profile=VIN[-6:])
    hw = install(monkeypatch, Adapter(class2_car(), gm.PROFILE, finds=True))
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        e.cmd("ATH1")
        session.connect(e)
        port, held = hw.ports[-1], bytearray()
        fake_read = port.read

        def read(n=1):
            end = time.monotonic() + 0.2
            while True:
                held.extend(fake_read(4096))
                if len(held) >= n or time.monotonic() >= end:
                    break
                time.sleep(0.005)
            out = bytes(held[:n])
            del held[:n]
            return out

        monkeypatch.setattr(port, "read", read)
        port.silent.update({silent} - {None})
        start, t = len(hw.log), time.monotonic()
        got = wc.which_car(e, data_home, seconds=5, running=True)
        assert time.monotonic() - t < 5.1
        monkeypatch.setattr(port, "read", fake_read)
    log = hw.log[start:]
    assert got.restored and "ATH1" in log and "ATH0" not in log[: log.index("ATH1") + 1]
    assert (got.answer, got.reason) == (wc.MATCH if silent is None else wc.NO_VIN, reason)


@pytest.mark.parametrize("seconds", [1, None])
def test_a_refusal_in_a_reply_cut_short_is_not_the_cars(seconds, monkeypatch, plug, data_home):
    """Another computer said no and the reply never ended: the engine computer may still have been answering."""

    def cut(hw, e):
        port, write = hw.ports[-1], hw.ports[-1].write
        real_cmd = e.cmd
        monkeypatch.setattr(e, "cmd", lambda c, wait=5.0: real_cmd(c, min(wait, 0.3)))

        def half(data):
            if data != b"0902\r":
                return write(data)
            port._out += b"7E9 03 7F 09 11\r"
            return len(data)

        monkeypatch.setattr(port, "write", half)

    got, _, _ = in_a_log(plug, data_home, can_car(), before=cut, seconds=seconds)
    assert (got.answer, got.refused) == (wc.NO_VIN, False) and got.reason != wc.REFUSED


def test_an_adapter_unplugged_after_the_vin_keeps_the_answer(plug, data_home):
    """pyserial's input flush raises termios.error, not an OSError, on a port that is gone."""
    termios = pytest.importorskip("termios")
    d = save(data_home, "mine", profile=VIN[-6:])
    hw = plug(can_car())
    with session.open_adapter("/dev/autodiag-fake-obd", data_home / ".adapter.lock") as e:
        port = hw.ports[-1]
        flush = port.reset_input_buffer

        def gone():
            if "0902" in hw.log:
                raise termios.error(6, "Device not configured")
            flush()

        port.reset_input_buffer = gone
        got = wc.which_car(e, data_home)
    assert got.car.folder == d and got.restored is False


def test_the_time_limit_holds_when_the_clock_is_set_back(monkeypatch, plug, data_home):
    """A Pi corrects its clock at key on."""
    now = time.time
    monkeypatch.setattr(time, "time", lambda: now() - 10 * (time.monotonic() - started > 0.3))
    started = time.monotonic()
    got, _, took = in_a_log(plug, data_home, can_car(), before=lambda hw, e: hw.ports[-1].silent.add("0902"), seconds=1)
    assert got.reason == wc.OUT_OF_TIME and took < 1.2


def test_busy_car_does_not_outlast_the_time_limit(plug, data_home):
    """7F 09 78 (the answer is coming), and it never comes."""
    got, _, took = in_a_log(plug, data_home, can_car(reply={"7E8": "7F 09 78"}), seconds=1)
    assert (got.reason, got.refused) == (wc.OUT_OF_TIME, False) and took < 1.2


# --------------------------------------------------------------------------------------------- autodiag car which


def _home(data_home, case):
    if case in ("match", "several"):
        save(data_home, "demo-car", profile=VIN[-6:])
    if case == "match":
        save(data_home, "demo-listing", card=VIN, listing=True)
    if case == "several":
        save(data_home, "blue-wagon", scans=[VIN])
    if case == "disagree":
        save(data_home, "demo-car", profile=VIN[-6:], card="*" * 11 + OTHER_ENDING)
    if case == "no-match":
        save(data_home, "demo-car", profile=OTHER_ENDING)


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
@pytest.mark.parametrize("case", ["match", "no-match", "no-vin", "several", "disagree"])
def test_car_which_golden(case, as_json, plug, data_home, capsys):
    from test_golden_output import GOLDEN

    _home(data_home, case)
    before = sorted(data_home.rglob("*"))
    plug(can_car(reply={"7E8": "7F 09 11"} if case == "no-vin" else None))
    code = main(["car", "which", *(["--json"] if as_json else [])])
    out, err = capsys.readouterr()
    assert SECRET not in out + err and re.search("|".join((VIN[:5], VIN[5:11])), out + err) is None
    assert [p for p in sorted(data_home.rglob("*")) if p.name != ".adapter.lock"] == [
        p for p in before if p.name != ".adapter.lock"
    ]
    text = pinned(code, out.replace(str(data_home), "<HOME>"), err)
    check(GOLDEN / f"car-which-{case}.{'json' if as_json else 'text'}.txt", text)


def test_car_which_on_class2_shows_only_the_last_6(plug, data_home, capsys):
    save(data_home, "demo-truck", card=VIN)
    plug(class2_car())
    assert main(["car", "which", "--json"]) == 0
    out, err = capsys.readouterr()
    assert json.loads(out)["name"] == "demo-truck"
    for piece in (VIN[:5], VIN[5:11], ascii_hex(VIN[:5]), ascii_hex(VIN[5:11])):
        assert piece not in out + err


def test_no_result_holds_the_vin(ask, data_home):
    save(data_home, "mine", card=VIN, scans=[VIN])
    got, _ = ask(can_car())
    assert SECRET not in repr(got)
    assert SECRET not in repr(vin_check.saved_vins(data_home / "vehicles" / "mine"))
    assert SECRET not in repr(wc.VinRead(VIN, None, False, True))


@pytest.mark.parametrize("extra", [("a-name",), ("--year", "2015"), ("--vin-ending", "100023"), ("--set-default",)])
def test_car_which_takes_no_car(extra, data_home, capsys):
    assert main(["car", "which", *extra, "--json"]) == ExitCode.USAGE
    assert json.loads(capsys.readouterr().out)["error"] == "bad_usage"


# ------------------------------------------------------------------------------ scan and module find more VINs


@pytest.mark.parametrize("source", ["card", "scans"])
def test_check_uses_the_scorecard_and_the_scans(source, tmp_path):
    def on_file(vin):
        return {"scans": [vin]} if source == "scans" else {"card": vin, "card_source": "scan"}

    right = save(tmp_path / source, "right", **on_file(VIN))
    assert "ends 123456, as sc" in vin_check.check(right, VIN)
    assert "did not give its VIN" in vin_check.check(right, None)
    assert "did not give its VIN" in vin_check.check(right, BAD_DIGIT)  # garbled: never another car
    wrong = save(tmp_path / source, "wrong", **on_file(SAME_ENDING))
    with pytest.raises(vin_check.VinMismatch) as cm:
        vin_check.check(wrong, VIN)
    assert "before the last 6" in cm.value.cause and "- VIN ending: 123456" in cm.value.fix
    assert SECRET not in cm.value.cause + cm.value.fix and SAME_ENDING[:11] not in cm.value.cause + cm.value.fix


def test_check_goes_by_the_last_6_of_a_whole_vin_in_profile_md(tmp_path):
    """As before: only which_car compares that VIN whole."""
    d = save(tmp_path, "a", card=None)
    (d / "profile.md").write_text(f"# Demo\n- VIN: {SAME_ENDING}\n", encoding="utf-8")
    note = vin_check.check(d, VIN)
    assert "ends 123456, as profile.md says" in note and "whole VIN in profile.md differs" in note
    assert SAME_ENDING[:11] not in note


def test_check_adds_no_refusal_for_files_that_disagree(tmp_path):
    """profile.md decides as before; without it, one file that fits is enough. The note names the difference."""
    a = save(tmp_path, "a", profile=VIN[-6:], card="*" * 11 + OTHER_ENDING)
    note = vin_check.check(a, VIN)
    assert "as profile.md says" in note and "not the advertised VIN" in note and OTHER_ENDING in note
    copy = save(tmp_path, "copy", profile=VIN[-6:], card="*" * 11 + OTHER_ENDING, card_source="scan")
    assert "files disagree" in vin_check.check(copy, VIN)
    b = save(tmp_path, "b", card="*" * 11 + OTHER_ENDING, scans=[VIN], card_source="scan")
    assert "files disagree" in vin_check.check(b, VIN)
    c = save(tmp_path, "c", profile=OTHER_ENDING, card=VIN)
    with pytest.raises(vin_check.VinMismatch):
        vin_check.check(c, VIN)


@pytest.mark.parametrize("argv", [("scan",), ("module", "read")])
def test_scan_and_module_refuse_a_car_known_only_by_the_scorecards_copy_of_a_scan(argv, plug, data_home, capsys):
    d = save(data_home, "demo-truck", card="*" * 11 + OTHER_ENDING, card_source="scan")
    (d / "profile.md").write_text("# Demo\n- Make: Chevrolet\n", encoding="utf-8")
    hw = plug(class2_car())
    assert main([*argv, "--vehicle", "demo-truck", "--json"]) == ExitCode.GUARD
    out = capsys.readouterr()
    assert json.loads(out.out)["error"] == "vin_mismatch" and SECRET not in out.out + out.err
    assert not list((d / "scans").iterdir()) and not any(c.startswith("22") for c in hw.log)


ADVERTISED = "9ZZFAKE0XGA100023"
NOT_AS_LISTED = "not the advertised VIN (scorecard.json: it ends 100023): this may not be the car they listed"


@pytest.mark.parametrize("source", ["listing", "seller", "title", None])
def test_an_advertised_vin_never_refuses(source, tmp_path):
    d = save(tmp_path, "a", card=ADVERTISED, card_source=source)
    note = vin_check.check(d, VIN)
    assert "the VIN ends 123456." in note and NOT_AS_LISTED in note
    assert SECRET not in note and ADVERTISED[:11] not in note
    assert "as scorecard.json says" in vin_check.check(d, ADVERTISED)
    assert "did not give its VIN" in vin_check.check(d, None)
    same = save(tmp_path, "same", card=SAME_ENDING, card_source=source)
    assert "differs before the last 6 characters): this may not be the car" in vin_check.check(same, VIN)


def test_an_earlier_scans_vin_decides_over_the_advertised_one(tmp_path):
    d = save(tmp_path, "a", card=ADVERTISED, card_source="listing", scans=[VIN])
    note = vin_check.check(d, VIN)
    assert "ends 123456, as scans/" in note and NOT_AS_LISTED in note
    with pytest.raises(vin_check.VinMismatch, match="It is the VIN advertised for a"):  # not the car scanned here
        vin_check.check(d, ADVERTISED)


@pytest.mark.parametrize("source", ["listing", "seller", "title"])
def test_which_car_goes_by_the_scan_over_the_advertised_vin(source, data_home):
    d = save(data_home, "a", card=ADVERTISED, card_source=source, listing=True)
    assert wc.find(data_home, ADVERTISED).car.folder == d  # the only VIN on file
    assert wc.find(data_home, VIN).answer == wc.UNKNOWN
    (d / "scans" / "scan_2026-01-01_0900.json").write_text(json.dumps({"vin": VIN}), encoding="utf-8")
    got = wc.find(data_home, VIN)
    assert (got.answer, got.car.folder, got.disagree) == (wc.MATCH, d, ())
    got = wc.find(data_home, ADVERTISED)
    assert (got.answer, got.cars, got.disagree) == (wc.UNKNOWN, (), ())
    assert [c.folder for c in got.advertised] == [d]
    text = car_command._which_text(got)
    assert "No saved car has that VIN" not in text and "It is the VIN advertised for a (a listing" in text


def test_the_disagree_text_leaves_out_an_advertised_vin_that_does_not_count(data_home):
    d = save(data_home, "a", card=ADVERTISED, card_source="listing", scans=[VIN])
    (d / "profile.md").write_text(f"# Demo\n- VIN: {SAME_ENDING}\n", encoding="utf-8")
    got = wc.find(data_home, VIN)
    text = car_command._which_text(got)
    assert got.answer == wc.DISAGREE and "differ before the last 6" in text and "scorecard.json" not in text


def test_a_listing_whose_advertised_vin_is_another_cars(plug, data_home, capsys):
    """The scan is saved and says so, and the scorecard's own check then fails."""
    new = ("scorecard", "init", "demo-listing", "--year", "2015", "--make", "Example", "--model", "Demo Wagon")
    assert main([*new]) == 0
    assert main(["scorecard", "vin", "demo-listing", ADVERTISED, "--source", "seller"]) == 0
    plug(can_car())
    capsys.readouterr()
    assert main(["scan", "--vehicle", "demo-listing"]) == 0
    out, err = capsys.readouterr()
    assert NOT_AS_LISTED in out + err and SECRET not in out + err and ADVERTISED not in out + err
    assert main(["scan", "--vehicle", "demo-listing", "--json"]) == 0
    out, err = capsys.readouterr()
    assert NOT_AS_LISTED in out + err and SECRET not in out + err
    assert main(["scorecard", "fill-obd", "demo-listing"]) == 0
    card = json.loads((data_home / "listings" / "demo-listing" / "scorecard.json").read_text(encoding="utf-8"))
    assert {c["id"]: c["status"] for c in card["checks"]}["vin_match"] == "fail"


@pytest.mark.parametrize("argv", [("module", "read", "1940"), ("clear", "--yes")])
def test_module_and_clear_run_and_say_so_on_an_advertised_vin(argv, plug, data_home, capsys):
    d = save(data_home, "demo-truck", card=ADVERTISED, card_source="title")
    (d / "profile.md").write_text("# Demo\n- Make: Chevrolet\n", encoding="utf-8")
    car = class2_car()
    car["replies"].update({"0101": {"10": "41 01 00 07 E5 00"}, "010C": {"10": "41 0C 00 00"}})
    hw = plug(car)
    code = main([*argv, "--vehicle", "demo-truck"])
    out, err = capsys.readouterr()
    assert (code, NOT_AS_LISTED in out + err) == (0, True), out + err
    assert any(c.startswith("221940" if argv[0] == "module" else "04") for c in hw.log)
