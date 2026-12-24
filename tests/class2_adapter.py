"""A fake adapter in a made-up car, for the connect step (ticket 44): what `0100` answers depends on the protocol the
adapter is set to, on the key, and on whether its automatic search can find the car.

`Adapter(car, profile, finds=False)` is the hardware: it outlives a session, so the protocol ATSP saves is still there
when the next port is opened (ATZ, ATWS and ATD go back to the saved one; ATTP picks one without saving it).
`install(monkeypatch, adapter)` routes `session.open_serial` to it. Every write lands in `adapter.log`; `asked()` is
the OBD requests and protocol choices in it. No real adapter or car is ever attached."""

from __future__ import annotations

import re

from tests.fake_adapter import FAKE_PORT
from tests.fake_car import FakeCar

from autodiag.adapter import guard, session

SEARCH_FAILS = ["SEARCHING...", "UNABLE TO CONNECT"]


class Adapter:
    def __init__(self, car, profile=None, finds=False, key=True, saved="0"):
        self.car, self.profile = car, profile
        self.finds = finds  # the automatic search finds this car
        self.key = key
        self.saved = self.now = saved
        self.found = None  # what the search settled on, until the protocol is set again
        self.log: list[str] = []
        self.ports: list[Port] = []
        self.hook = None  # hook(command): called before each answer; may raise or return a reply of its own

    def open(self, port="", baud=0):
        self.ports.append(Port(self))
        return self.ports[-1]

    def asked(self, start=0):
        return [c for c in self.log[start:] if re.match(r"AT[ST]P|[0-9]", c)]


class Port(FakeCar):
    def __init__(self, adapter):
        super().__init__(adapter.car, adapter.profile)
        self.adapter = adapter

    def _refused(self, c):
        return None if c == "04" else super()._refused(c)  # `clear` has its own guard path; its tests are test_clear

    def answer(self, c):
        a, n = self.adapter, guard.normalize(c)
        a.log.append(n)
        own = a.hook(n) if a.hook else None
        if own is not None:
            return own
        if m := re.fullmatch(r"AT([ST])P(A?[0-9A-C])", n):
            a.now, a.found = m[2], None
            if m[1] == "S":
                a.saved = m[2]
            return ["OK"]
        if n in ("ATZ", "ATWS", "ATD"):
            a.now, a.found = a.saved, None
        if n == "ATDPN":
            return [f"A{a.found or 0}" if a.now == "0" else a.now]
        if n.startswith(("AT", "ST")):
            return super().answer(c)
        on = a.found or a.now
        if on == "0":
            if not (a.key and a.finds):
                return list(SEARCH_FAILS)
            a.found = a.car["protocol"]
            return ["SEARCHING...", *super().answer(c)]
        if not a.key or on.lstrip("A") != a.car["protocol"]:
            return ["NO DATA"]
        return super().answer(c)


def install(monkeypatch, adapter):
    monkeypatch.setattr(session, "open_serial", adapter.open)
    monkeypatch.setattr(session, "WAKE_S", 0)
    monkeypatch.setenv("AUTODIAG_PORT", FAKE_PORT)
    return adapter
