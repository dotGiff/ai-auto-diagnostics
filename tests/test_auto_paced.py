"""Ticket 46: paced PCM checks under a charger stay out of the budget for a charger's new levels, on a clock that moves
between any two readings of it, and after a restart. Made-up car, fake clock."""

from __future__ import annotations

import json

import pytest

from autodiag.drive import auto as ad
from test_auto_drive import OFF, Rig, seg

CHARGER = (13.6, False, 0)


class RealClockRig(Rig):
    """The watcher's clock moves on every reading of it, as a real one does."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.w.now = self.now

    def now(self):
        self.clock.t += 0.013
        return self.clock.t

    def restart(self, state):
        self.w = ad.Watcher(
            self.w.s,
            open_adapter=self.open_adapter,
            drive=self,
            now=self.now,
            wall=self.clock.wall,
            sleep=self.clock.sleep,
            log=self.lines.append,
            port_busy=lambda: False,
            saved=json.loads(json.dumps(state)),
        )


def after_paced_checks(*later):
    """A charger found with one check, then two paced ones, all in the same hour."""
    r = RealClockRig([seg(300, OFF), seg(3000, CHARGER), *later, seg(10**7, CHARGER)])
    r.run_until(2950)
    assert (len(r.w.confirms), len(r.w.paced)) == (3, 2)
    return r


def test_paced_checks_are_left_out_of_the_charger_budget():
    assert after_paced_checks().w._charger_checks() == 1


def test_new_charger_levels_are_still_asked_about_after_the_paced_checks():
    r = after_paced_checks(seg(3100, (13.9, False, 0)), seg(3300, (14.2, False, 0)))
    r.run_until(3290)
    asked = [t for t, _c in r.obd_requests_with_key_off() if t >= 3000]
    assert any(t < 3100 for t in asked) and any(t >= 3100 for t in asked)  # each new level, not only the first


def test_the_log_says_how_many_checks_are_really_left_for_the_next_start():
    levels = [seg(3000 + 100 * i, (13.6 + 0.25 * i, False, 0)) for i in range(1, 5)]
    r = after_paced_checks(*levels)
    r.run_until(3390)
    assert len(r.w.confirms) == ad.DEFAULTS["confirm_cap_per_h"]  # one at first, two paced, three new levels
    assert any("6 PCM checks this hour are used: taken as the charger, leaving 0 for" in m[1] for m in r.w.missed)
    r.w.s = {**r.w.s, "confirm_cap_per_h": 4}  # lowered since: none left, not fewer than none
    assert r.w._checks_left() == 0


def test_the_hourly_cap_still_counts_paced_checks():
    r = RealClockRig([seg(300, OFF)] + [seg(300 + 400 * i, (13.4 + 0.3 * (i % 8), False, 0)) for i in range(1, 60)])
    most = 0
    for t in range(100, 6 * 3600, 100):
        r.run_until(t)
        if r.w.paced:
            most = max(most, len(r.w.confirms))
    assert most == ad.DEFAULTS["confirm_cap_per_h"]


@pytest.mark.parametrize("unplugged", [False, True])
def test_every_silent_0100_of_a_paced_check_is_paced(unplugged, monkeypatch):
    r = RealClockRig([seg(10**6, CHARGER)])

    def key_on(g, room):
        g.asked = 3
        if unplugged:  # during the last of them: the ones before it were silent
            raise OSError("unplugged")
        return False

    monkeypatch.setattr(r.w, "_key_on", key_on)
    g = ad.Guarded(r.open_adapter())
    for paced in (True, False):
        try:
            assert r.w._confirm(g, 13.6, paced=paced) is False
        except OSError:
            assert unplugged
    n = 2 if unplugged else 3
    assert (len(r.w.confirms), len(r.w.paced), r.w._charger_checks()) == (2 * n, n, n)


def test_an_answered_paced_check_is_not_recorded():
    r = RealClockRig([seg(300, OFF), seg(1000, CHARGER), seg(10**6, (13.6, True, 760))])
    r.run_until(1600)
    assert "paced PCM check" in r.starts()[0][4]
    assert r.w.paced == [] and r.w._charger_checks() == len(r.w.confirms) == 1


@pytest.mark.parametrize("reboot", [False, True])
def test_paced_checks_stay_paced_after_restarts(reboot):
    r = after_paced_checks()
    for _ in range(5):  # each save and load rounds and moves the times again
        r.clock.sleep(0.037)
        r.restart({"reboot": True, "ages": r.w.status()["ages"]} if reboot else r.w.status())
        assert (len(r.w.confirms), len(r.w.paced), r.w._charger_checks()) == (3, 2, 1)


@pytest.mark.parametrize("reboot", [False, True])
@pytest.mark.parametrize("paced", ["older version", "missing", "junk", None])
def test_an_older_or_damaged_state_still_loads(paced, reboot):
    r = after_paced_checks()
    state = r.w.status()
    where = state["ages"] if reboot else state
    if paced == "older version":  # its own time per paced check, a little before the confirm's; answered ones too
        where["paced"] = [t + (0.4 if reboot else -0.4) for t in where["paced"]] + [where["confirms"][-1] + 7]
    elif paced == "missing":
        del where["paced"]
    else:
        where["paced"] = [None, "x", True, [1], float("inf"), -1e12] if paced == "junk" else None
    r.restart({"reboot": True, "ages": where} if reboot else state)
    assert len(r.w.confirms) == 3
    assert r.w._charger_checks() == 3  # nothing says which were paced: all count, as before, for at most an hour
