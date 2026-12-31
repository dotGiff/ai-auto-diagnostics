"""Ticket 46: with the key off, the charging log asks the adapter's search and protocol 2 one per row, so battery volts
are read between them. Whichever is asked second comes one voltage reading later than when one connect() did both.
Made-up cars; the clock is fake and moves by what each command costs."""

from __future__ import annotations

import copy
import csv
import types

import pytest

import golden_cars
from autodiag.adapter import session
from autodiag.capture import charging_log
from autodiag.makes import gm
from class2_adapter import Adapter, install
from fake_adapter import FAKE_PORT

VOLTS, SETUP, SEARCH, CLASS2 = 0.1, 0.1, 6.0, 3.0  # seconds: ATRV, ATSP, a search that fails, NO DATA on protocol 2
ANSWER = 0.2  # a request the car answers
BOTH = SEARCH + CLASS2 + 2 * SETUP  # a key-off connect() that tries both, as every retry did before this ticket
PERIOD = BOTH + 5  # seconds between tries, as before


class Bench:
    """One charging log on a fake clock, with the key turned on at `key_at`."""

    def __init__(self, monkeypatch, tmp_path, car, finds, key_at=None):
        self.t, self.key_at, self.sent = 0.0, key_at, []
        self.hw = install(monkeypatch, Adapter(copy.deepcopy(car), gm.PROFILE, finds=finds, key=False))
        self.hw.hook = self.hook
        self.folder = tmp_path / "car"
        self.folder.mkdir(exist_ok=True)
        monkeypatch.setattr(charging_log, "time", types.SimpleNamespace(time=lambda: self.t))
        self.lock = tmp_path / "lock"

    def hook(self, n):
        hw = self.hw
        hw.key = self.key_at is not None and self.t >= self.key_at
        self.sent.append((self.t, n))
        if n[:2] in ("AT", "ST"):
            self.t += SETUP if n.startswith("ATSP") else VOLTS if n == "ATRV" else 0
        elif hw.key and (hw.found or hw.now == hw.car["protocol"] or (hw.now == "0" and hw.finds)):
            self.t += ANSWER
        else:
            self.t += SEARCH if hw.now == "0" else CLASS2

    def run(self, secs):
        with session.open_adapter(FAKE_PORT, self.lock) as e:
            self.t, self.sent = 0.0, []
            path, _n = charging_log.run(e, self.folder, secs)
            self.end = self.t
        with open(path, newline="") as f:
            self.rows = list(csv.DictReader(f))
        path.unlink()
        return self

    def longest_gap(self):
        reads = [t for t, n in self.sent if n == "ATRV" and t <= self.end]
        return max(b - a for a, b in zip(reads, reads[1:], strict=False))

    def noticed(self):
        """Seconds from key on to the first row with the engine computer's data; None if it never came."""
        on = [float(r["t_s"]) for r in self.rows if r["module_V"] or r["rpm"]]
        return on[0] - self.key_at if on else None

    def requests(self):
        return [n for _t, n in self.sent if n[:4] == "ATSP" or n[:2] == "01"]


def truck():
    car = copy.deepcopy(golden_cars.GMT800)
    car["replies"]["010C"] = {"10": "41 0C 00 00"}
    return car


def found_car():
    car = copy.deepcopy(golden_cars.CAN11_SPARK)
    car["replies"]["010C42"] = {"7E8": "41 0C 00 00 42 30 D4"}
    return car


CARS = {"missed by the search": (truck, False), "found by the search": (found_car, True)}
KEY_ON_TIMES = [i / 4 for i in range(1, int(2.5 * PERIOD * 4))]  # every phase of the retry cycle, and the start


@pytest.mark.parametrize("remembered", [False, True])
@pytest.mark.parametrize("name", CARS)
def test_key_off_holds_up_the_volts_for_one_search_at_most(name, remembered, monkeypatch, tmp_path):
    car, finds = CARS[name]
    b = Bench(monkeypatch, tmp_path, car(), finds)
    if remembered:
        session.remember_protocol(b.lock.parent)
    b.run(120)
    assert b.longest_gap() <= SEARCH + VOLTS + 0.01  # 9.3 s before ticket 46
    assert b.requests().count("ATSP2") >= 120 // PERIOD  # protocol 2 still gets its turn


@pytest.mark.parametrize("remembered", [False, True])
@pytest.mark.parametrize("name", CARS)
def test_key_on_is_noticed_within_one_retry_cycle(name, remembered, monkeypatch, tmp_path):
    car, finds = CARS[name]
    delays = []
    for key_at in KEY_ON_TIMES:
        with monkeypatch.context() as m:
            b = Bench(m, tmp_path, car(), finds, key_at)
            session.forget_protocol(b.lock.parent)
            if remembered:
                session.remember_protocol(b.lock.parent)
            delays.append(b.run(key_at + 40).noticed())
    assert None not in delays
    # close to the worst case before ticket 46: a whole cycle, a voltage reading, and the requests the car answers
    assert max(delays) <= PERIOD + VOLTS + 4 * ANSWER
    assert session.remembered_protocol(b.lock.parent) == (None if finds else "2")


def test_a_car_the_search_finds_is_sent_what_it_always_was(monkeypatch, tmp_path):
    key_off = ["0100", "ATSP2", "0100", "ATSP0"]  # a whole key-off try, as before
    for key_at in (0, *KEY_ON_TIMES):
        with monkeypatch.context() as m:
            sent = Bench(m, tmp_path, found_car(), True, key_at).run(key_at + 30).requests()
        tries = sent.index("010C42") - 1
        assert tries % 4 == 0 and sent[:tries] == key_off * (tries // 4)
        assert sent[tries] == "0100" and set(sent[tries + 1 : -1]) <= {"010C42"}
        assert key_at or tries == 0


def test_a_search_that_ends_any_other_way_is_not_followed_by_protocol_2(monkeypatch, tmp_path):
    b = Bench(monkeypatch, tmp_path, found_car(), True)
    real = b.hook

    def hook(n):
        real(n)
        return ["BUS INIT: ...ERROR"] if n == "0100" else None

    b.hw.hook = hook
    assert set(b.run(60).requests()[:-1]) == {"0100"}


@pytest.mark.parametrize("remembered", [False, True])  # False: the protocol file couldn't be kept
def test_a_truck_that_was_connected_is_asked_on_protocol_2_first_after_key_off(remembered, monkeypatch, tmp_path):
    b = Bench(monkeypatch, tmp_path, truck(), False, key_at=0)
    real = b.hook

    def hook(n):  # key off from 30 s to 60 s
        real(n)
        b.hw.key = not 30 <= b.sent[-1][0] < 60
        if not remembered:
            session.forget_protocol(b.lock.parent)

    b.hw.hook = hook
    b.run(90)
    off = [(t, n) for t, n in b.sent if 30 <= t < 60 and (n == "0100" or n[:4] == "ATSP")]
    assert [n for _t, n in off[:3]] == ["0100", "ATSP0", "0100"]  # still on protocol 2: asked there, then the search
    assert off[2][0] - off[1][0] < 1  # which doesn't wait for the next try
    got = [float(r["t_s"]) for r in b.rows if r["rpm"]]
    assert any(t < 30 for t in got) and any(60 <= t <= 60 + PERIOD + 1 for t in got)


@pytest.mark.parametrize("remembered", [False, True])
def test_protocol_2_goes_first_only_when_the_car_is_remembered_on_it(remembered, monkeypatch, tmp_path):
    b = Bench(monkeypatch, tmp_path, truck(), False)
    if remembered:
        session.remember_protocol(b.lock.parent)
    first = ["ATSP2", "0100", "ATSP0", "0100"] if remembered else ["0100", "ATSP2", "0100", "ATSP0"]
    assert b.run(40).requests()[:8] == first * 2
