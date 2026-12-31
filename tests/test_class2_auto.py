"""`drive auto` on a GM Class 2 truck the adapter's search misses (ticket 44): the extra 0100 counts under the hourly
caps, and a car known to be CAN is never asked twice. Made-up cars, fake clock."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import golden_cars
from autodiag.adapter import session
from autodiag.drive import auto as ad
from autodiag.makes import gm
from class2_adapter import SEARCH_FAILS, Adapter, install
from fake_adapter import FAKE_PORT
from test_auto_drive import OFF, ON, RUN, FakeAdapter, Rig, VoltsCar, max_per_hour, seg


class Truck(FakeAdapter):
    """Answers 0100 only on protocol 2 (`can`: on the search), and only with the key on. `sent` holds the 0100s."""

    protocol, can, found = "0", False, "A0"

    def cmd(self, c, wait=5.0):
        if c in ("ATSP0", "ATSP2"):
            assert self.open
            self.protocol = c[-1]
            return ["OK"]
        r = super().cmd(c, wait)
        if c != "0100":
            return r
        if self.protocol == "2":
            return ["41 00 BE 3E B8 13"] if self.car.key_on and not self.can else ["NO DATA"]
        return r if self.car.key_on and self.can else list(SEARCH_FAILS)


class TruckRig(Rig):
    can, found = False, "A0"

    def open_adapter(self):
        a = Truck(self.car, self.sent)
        a.can, a.found = self.can, self.found
        if self.w.home:  # the hint is kept where the adapter's lock is
            a.lock = SimpleNamespace(path=self.w.home / ".adapter.lock")
        self.adapters.append(a)
        return a


def remembered(rig, folder):
    folder.mkdir(exist_ok=True)
    session.remember_protocol(folder)
    rig.w.home = folder
    return rig


def test_key_on_starts_a_drive_when_the_search_misses_the_truck():
    r = TruckRig([seg(60, OFF), seg(75, ON), seg(300, RUN), seg(10**6, OFF)])
    r.run_until(200)
    (start,) = r.starts()
    assert start[2] == "key_on" and 60 <= start[1] < 75
    assert r.w.can is False


def sawtooth(t):
    return 12.6 if int(t // 120) % 2 else 12.2  # a drop every four minutes, key off


def charger(t):
    return 12.4 + 0.3 * (int(t // 300) % 8)  # climbs level after level, key off


@pytest.mark.parametrize("know", [False, True])
@pytest.mark.parametrize("volts", [sawtooth, charger])
@pytest.mark.parametrize("caps", [{}, {"probe_cap_per_h": 1, "confirm_cap_per_h": 1}, {"probe_cap_per_h": 3}])
def test_the_extra_0100_never_passes_the_hourly_caps(caps, volts, know, tmp_path):
    r = TruckRig([], settings=caps)
    r.car = VoltsCar(r.clock, volts)
    if know:
        remembered(r, tmp_path / "car")
    r.run_until(6 * 3600)
    sent = [t for t, _c in r.obd_requests_with_key_off()]
    assert sent, "the test must reach the car"
    assert max_per_hour(sent) <= r.w.s["probe_cap_per_h"] + r.w.s["confirm_cap_per_h"]
    assert len(r.w.probes) <= r.w.s["probe_cap_per_h"] and len(r.w.confirms) <= r.w.s["confirm_cap_per_h"]


def test_every_0100_sent_is_counted():
    r = TruckRig([])
    r.car = VoltsCar(r.clock, sawtooth)
    r.run_until(3000)
    assert len(r.obd_requests_with_key_off()) == len(r.w.probes) + len(r.w.confirms) > 0


def key_off_guard():
    r = TruckRig([seg(10**6, OFF)])
    return r, ad.Guarded(r.open_adapter())


def test_one_try_left_asks_once():
    r, g = key_off_guard()
    assert g.key_on(tries=1) is False
    assert g.asked == 1 and [c for _t, c, _k in r.sent] == ["0100"]
    assert g.key_on() is False and g.asked == 2


def test_one_try_left_goes_to_the_remembered_protocol(tmp_path):
    session.remember_protocol(tmp_path)
    r = TruckRig([seg(10**6, ON)])
    r.w.home = tmp_path
    e = r.open_adapter()
    g = ad.Guarded(e)
    assert g.key_on(tries=1) is True and g.asked == 1 and e.protocol == "2"


def test_a_can_car_is_asked_once_after_it_answered_and_that_outlives_a_restart():
    r = TruckRig([seg(60, OFF), seg(75, ON), seg(300, RUN), seg(10**6, OFF)])
    r.can, r.found = True, "A6"
    r.run_until(2000)
    assert r.w.can is True and r.w.status()["can"] is True
    before = len(r.sent)
    r.w._ask(ad.Guarded(r.open_adapter()), count=False)
    assert [c for _t, c, _k in r.sent[before:]] == ["0100"]
    again = TruckRig([seg(10**6, OFF)])
    again.w = ad.Watcher(
        ad.load_settings({}),
        open_adapter=again.open_adapter,
        drive=again,
        now=again.clock.now,
        wall=r.clock.wall,
        sleep=again.clock.sleep,
        log=again.lines.append,
        port_busy=lambda: False,
        saved=r.w.status(),
    )
    assert again.w.can is True


@pytest.mark.parametrize("found", ["", "0", "A0"])
def test_an_adapter_that_names_no_protocol_does_not_undo_a_known_can_car(found):
    r = TruckRig([seg(10**6, OFF)])
    r.w.can = r.w.heard = True
    r.found = found
    r.run_until(60)
    assert r.w.can is True and r.w.heard is False


def test_unplugged_during_the_second_0100_still_counts_both():
    r = TruckRig([seg(10**6, OFF)])
    e = r.open_adapter()
    real = e.cmd

    def cmd(c, wait=5.0):
        if c == "0100" and e.protocol == "2":
            raise OSError("unplugged")
        return real(c, wait)

    e.cmd = cmd
    with pytest.raises(OSError):
        r.w._confirm(ad.Guarded(e), 13.3)
    assert len(r.w.confirms) == 2  # the second was sent too


def test_a_poll_on_the_real_session_layer_finds_the_truck_and_leaves_automatic_search(monkeypatch, tmp_path):
    hw = install(monkeypatch, Adapter(golden_cars.GMT800, gm.PROFILE))
    e = ad.open_port(FAKE_PORT, tmp_path / "lock")
    g = ad.Guarded(e)
    assert g.key_on() is True and g.asked == 2
    e.close()
    assert hw.saved == "0" and session.remembered_protocol(tmp_path) == "2"


def stale(rig, folder):
    """A CAN car, and an adapter that wrongly remembers protocol 2."""
    rig.can, rig.found = True, "A6"
    return remembered(rig, folder)


@pytest.mark.parametrize("start", [3000, 4500, 6500, 8000])
@pytest.mark.parametrize("know", [False, True])
def test_a_start_under_a_charger_is_caught_at_once(know, start, tmp_path):
    r = TruckRig([seg(300, (12.5, False, 0)), seg(start, (13.4, False, 0)), seg(10**6, (14.6, True, 760))])
    if know:
        remembered(r, tmp_path / "car")
    r.run_until(start + 60)
    assert len(r.starts()) == 1, r.lines


def test_a_wrong_remembered_value_does_not_hide_a_key_on_when_one_0100_is_left(tmp_path):
    r = stale(TruckRig([seg(10**6, ON)]), tmp_path / "car")
    assert r.w._key_on(ad.Guarded(r.open_adapter()), 1) is False  # protocol 2's turn
    assert r.w._key_on(ad.Guarded(r.open_adapter()), 1) is True  # the search's turn
    assert session.remembered_protocol(r.w.home) is None
    assert len(r.sent) - sum(c.startswith("AT") for _t, c, _k in r.sent) == 2


def test_timed_probes_send_one_0100_each(tmp_path):
    r = TruckRig([seg(10**6, OFF)], settings={"probe_every_s": 300})
    r.run_until(3 * 3600)
    sent = [t for t, _c in r.obd_requests_with_key_off()]
    can = TruckRig([seg(10**6, OFF)], settings={"probe_every_s": 300})
    can.w.can = True
    can.run_until(3 * 3600)
    assert sent and sent == [t for t, _c in can.obd_requests_with_key_off()]
