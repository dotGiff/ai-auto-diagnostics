"""Ticket 41: GM Class 2 active tests ($AE device control) on a made-up truck. The guard's own path, each safety step
in code, every exit's $20 hand-back, and $AE still refused everywhere else. The tests, bytes and OS IDs here are made
up: none is a real module's."""

import contextlib
import copy
import dataclasses
import io
import json
import os
import signal
import subprocess
import sys
import termios
import time
import types

import pytest

from autodiag import makes
from autodiag.adapter import guard, session
from autodiag.adapter import link as link_mod
from autodiag.adapter.link import ModuleLink
from autodiag.adapter.session import Elm
from autodiag.capture import active_test as at
from autodiag.commands import active_test as cmd
from autodiag.contract import AdapterError, DataError, GuardRefusal, StopSignal, UsageError
from autodiag.makes import gm
from fake_car import FakeCar
from golden_cars import ascii_hex

OS_HEX = "11223344"
SWEEP_REQ = "AE 01020304050607"  # as the link writes it
PUMP_REQ = "AE 0A0B"


def variant(**kw):
    base = {"os_id": OS_HEX, "request": "AE01020304050607", "confirmed": True, "source": "made up"}
    return guard.ActiveBytes(**(base | kw))


def make_test(**kw):
    base = {
        "name": "sweep",
        "module": "IPC",
        "what": "sweeps the gauges",
        "engine": "off",
        "seconds": 5.0,
        "variants": (variant(),),
    }
    return guard.ActiveTest(**(base | kw))


SWEEP = make_test()
PUMP = make_test(
    name="pump",
    module="PCM",
    what="runs the fuel pump",
    seconds=3.0,
    variants=(variant(request="AE0A0B", confirmed=False),),
)
RUNNING = make_test(name="fan", what="runs the fan", engine="running", variants=(variant(request="AE0C"),))
PROFILE = dataclasses.replace(gm.PROFILE, active_tests=(SWEEP, PUMP, RUNNING))

CAR = {
    "protocol": "2",
    "volts": "12.3V",
    "replies": {
        "0100": {"10": "41 00 BE 1F B8 10"},
        "010D": {"10": "41 0D 00"},
        "010C": {"10": "41 0C 00 00"},
    },
    "modules": {
        "60": {"3C0A": "7C 0A 11 22 33 44", "AE01020304050607": "EE 01", "AE0C": "EE 0C", "20": "60"},
        "10": {"3C0A": "7C 0A 11 22 33 44", "AE0A0B": "EE 0A", "20": "60"},
    },
}


class Clock:
    def __init__(self):
        self.t = 100.0

    def now(self):
        return self.t

    def sleep(self, s):
        assert s > 0
        self.t += s


class TimedCar(FakeCar):
    """A fake car whose every command takes `cost` seconds of the fake clock. `log`: [(when, command)]. `hooks`:
    {command: function(car)} run when that command is written, before it is answered."""

    def __init__(self, car=CAR, cost=0.05):
        super().__init__(copy.deepcopy(car), PROFILE)
        self.clock, self.cost, self.log, self.hooks = Clock(), cost, [], {}
        self.costs, self.refuse = {}, set()  # {command: seconds it takes}; adapter commands answered with "?"

    def answer(self, c):
        return ["?"] if c in self.refuse else super().answer(c)

    def write(self, data):
        c = data.decode().strip()
        self.log.append((self.clock.t, c))
        self.clock.t += self.costs.get(c, self.cost)
        n = super().write(data)
        if c in self.hooks:
            self.hooks[c](self)
        return n

    def times(self, c):
        return [t for t, x in self.log if x == c]


def drive(car, test=SWEEP, typed="yes", try_unconfirmed=False, said=None):
    said = [] if said is None else said
    asked = []

    def ask(prompt):
        asked.append(prompt)
        return typed(car) if callable(typed) else typed

    car.asked, car.said = asked, said
    elm = Elm(car, car.port, 38400)
    return at.run(
        elm, PROFILE, test, ask=ask, say=said.append, try_unconfirmed=try_unconfirmed,
        now=car.clock.now, sleep=car.clock.sleep,
    )  # fmt: skip


def ae(car):
    return [c for c in car.written if c.startswith("AE")]


def assert_handed_back(car, request=SWEEP_REQ):
    """$20 went to the module after the last $AE, with the header on that module, and the adapter was put back."""
    w = car.written
    assert "20" in w
    last = max(i for i, c in enumerate(w) if c == request)
    twenty = max(i for i, c in enumerate(w) if c == "20")
    assert twenty > last
    headers = [c for c in w[:twenty] if c.startswith("ATSH")]
    assert headers[-1].replace(" ", "").startswith("ATSH6C")
    assert w[-1] == "ATH0" and any(c.replace(" ", "") == "ATSH686AF1" for c in w[twenty:])


# ------------------------------------------------------------------------------------------------- the guard


class TestGuard:
    def test_only_the_named_bytes_for_that_module_and_os(self):
        ok = guard.active_blocked
        assert ok(PROFILE, "60", OS_HEX, "AE 01020304050607") is None
        assert ok(PROFILE, "60", OS_HEX, "20") is None
        assert ok(PROFILE, "10", OS_HEX, "AE0A0B") is None
        for target, os_id, req in (
            ("60", OS_HEX, "AE01020304050608"),  # one byte different
            ("60", OS_HEX, "AE010203040506"),  # cut short
            ("60", OS_HEX, "AE0102030405060700"),  # longer
            ("60", OS_HEX, "AE"),
            ("60", OS_HEX, "AE0A0B"),  # another module's test
            ("10", OS_HEX, "AE01020304050607"),
            ("60", "55667788", "AE01020304050607"),  # another OS ID
            ("60", "", "AE01020304050607"),
            ("60", "55667788", "20"),
            ("40", OS_HEX, "AE01020304050607"),  # a module with no test
            ("40", OS_HEX, "20"),
            ("FE", OS_HEX, "AE01020304050607"),
            ("60", OS_HEX, "2000"),
            ("60", OS_HEX, "2701"),
            ("60", OS_HEX, "04"),
            ("60", OS_HEX, "14"),
            ("60", OS_HEX, "3B01"),
            ("60", OS_HEX, "AE01020304050607\r04"),
        ):
            assert ok(PROFILE, target, os_id, req) is not None, (target, os_id, req)

    def test_every_other_path_still_refuses_ae(self):
        for req in ("AE 01020304050607", "AE01020304050607", "AE0A0B"):
            assert guard.blocked(req) is not None
            for target in ("60", "10", "FE"):
                assert guard.class2_probe_blocked(PROFILE, target, req) is not None
                assert guard.module_blocked(PROFILE, "CLASS2", target, req) is not None
            assert guard.link_blocked(req, PROFILE) is not None
            assert guard.probe_link_blocked(req, PROFILE) is not None
        assert guard.module_blocked(PROFILE, "CLASS2", "60", "20") is not None

    def test_session_and_link_reads_refuse_ae_unsent(self):
        car = TimedCar()
        elm = Elm(car, car.port, 38400)
        with ModuleLink(elm, PROFILE) as link:
            for call in (
                lambda: elm.cmd(SWEEP_REQ),
                lambda: elm.link_request(PROFILE, "CLASS2", "60", SWEEP_REQ),
                lambda: elm.probe_request(PROFILE, "60", SWEEP_REQ),
                lambda: link.request(PROFILE.module("IPC"), SWEEP_REQ),
                lambda: link.probe("60", SWEEP_REQ),
            ):
                with pytest.raises((guard.Refused, GuardRefusal)):
                    call()
        assert ae(car) == []

    def test_session_needs_a_permit_and_the_modules_header(self):
        car = TimedCar()
        elm = Elm(car, car.port, 38400)
        good = guard.active_permit(PROFILE, SWEEP, OS_HEX, "yes", guard.CarState(0, 0, 12.3), False)
        with pytest.raises(guard.Refused, match="permit"):
            elm.active_request(PROFILE, None, SWEEP_REQ)
        with pytest.raises(guard.Refused, match="header"):
            elm.active_request(PROFILE, good, SWEEP_REQ)
        assert car.written == []
        elm.link_cmd("ATSH 6C 60 F1", PROFILE)
        with pytest.raises(guard.Refused, match="not the bytes the person confirmed"):
            elm.active_request(PROFILE, good, "AE 0C")  # listed for the module, but not this permit's test
        with pytest.raises(guard.Refused, match="no active test is listed"):
            elm.active_request(gm.PROFILE, good, SWEEP_REQ)  # a profile without the test
        elm.maybe_every_node = True
        for req in (SWEEP_REQ, "20"):
            with pytest.raises(guard.Refused, match="every Class 2 node"):
                elm.active_request(PROFILE, good, req)
        assert car.written == ["ATSH 6C 60 F1"]

    @pytest.mark.parametrize("every_node", [False, True])
    def test_car_state_needs_the_default_header(self, every_node):
        car = TimedCar()
        elm = Elm(car, car.port, 38400)
        elm.header, elm.maybe_every_node = (None, True) if every_node else ("6C60F1", False)
        with pytest.raises(guard.Refused, match="module header is still set"):
            elm.car_state()
        assert car.written == []

    def test_a_header_whose_ok_was_lost(self):
        """$AE needs the module's header confirmed. 20 may also go when the last header written was the module's."""
        car = TimedCar()
        elm = Elm(car, car.port, 38400)
        good = guard.active_permit(PROFILE, SWEEP, OS_HEX, "yes", guard.CarState(0, 0, 12.3), False)
        elm.link_cmd("ATSH 6C 60 F1", PROFILE)
        car.silent = {"ATSH 68 6A F1"}
        elm.link_cmd("ATSH 68 6A F1", PROFILE, wait=0.1)  # taken by the adapter, its OK lost
        car.refuse = {"ATSH 6C 60 F1"}
        elm.link_cmd("ATSH 6C 60 F1", PROFILE)  # refused: still 68 6A F1
        for req in (SWEEP_REQ, "20"):
            with pytest.raises(guard.Refused, match="header"):
                elm.active_request(PROFILE, good, req)
        car.refuse, car.silent = set(), {"ATSH 6C 60 F1"}
        elm.link_cmd("ATSH 6C 60 F1", PROFILE, wait=0.1)
        with pytest.raises(guard.Refused, match="header"):
            elm.active_request(PROFILE, good, SWEEP_REQ)
        assert elm.active_request(PROFILE, good, "20")

    @pytest.mark.parametrize(
        ("kw", "error"),
        [
            ({"os_id": "55667788"}, "active_os_not_listed"),
            ({"typed": ""}, "active_not_confirmed"),
            ({"typed": "y"}, "active_not_confirmed"),
            ({"typed": None}, "active_not_confirmed"),
            ({"typed": True}, "active_not_confirmed"),
            ({"state": guard.CarState(None, 0, 12.3)}, "active_state"),
            ({"state": guard.CarState(1, 0, 12.3)}, "active_state"),
            ({"state": guard.CarState(float("nan"), 0, 12.3)}, "active_state"),
            ({"state": guard.CarState(0, None, 12.3)}, "active_state"),
            ({"state": guard.CarState(0, 0, None)}, "active_state"),
            ({"state": guard.CarState(0, 0, float("nan"))}, "active_state"),
            ({"state": guard.CarState(0, 650, 12.3)}, "active_state"),
            ({"state": guard.CarState(0, 0, 14.1)}, "active_state"),
            ({"state": guard.CarState(0, 0, 5.0)}, "active_state"),
            ({"test": PUMP}, "active_unconfirmed"),
            ({"test": RUNNING}, "active_state"),  # engine off
            ({"test": make_test(name="other")}, "active_not_in_profile"),
        ],
    )
    def test_permit_refuses(self, kw, error):
        base = {"test": SWEEP, "os_id": OS_HEX, "typed": "yes", "state": guard.CarState(0, 0, 12.3)}
        with pytest.raises(GuardRefusal) as ex:
            guard.active_permit(PROFILE, try_unconfirmed=False, **(base | kw))
        assert ex.value.error == error and ex.value.fix

    def test_permit_ok(self):
        off, on = guard.CarState(0, 0, 12.3), guard.CarState(0, 650, 14.1)
        assert guard.active_permit(PROFILE, SWEEP, "11 22 33 44", " YES\n", off, False).request == "AE01020304050607"
        assert guard.active_permit(PROFILE, RUNNING, OS_HEX, "yes", on, False).target == "60"
        assert guard.active_permit(PROFILE, PUMP, OS_HEX, "yes", off, True).request == "AE0A0B"

    def test_unlisted_os_id_is_named_with_how_to_add_it(self):
        with pytest.raises(GuardRefusal) as ex:
            guard.active_variant(SWEEP, "55 66 77 88")
        assert "55667788" in ex.value.cause and "IPC" in ex.value.cause and "variants" in ex.value.fix

    @pytest.mark.parametrize(
        "tests",
        [
            (make_test(module="NOPE"),),
            (make_test(name=""),),
            (make_test(name="Bad Name"),),
            (make_test(what=""),),
            (make_test(engine="any"),),
            (make_test(seconds=0),),
            (make_test(seconds=0.5),),  # shorter than the wait for one reply
            (make_test(seconds=-1),),
            (make_test(seconds=float("inf")),),
            (make_test(seconds=float("nan")),),
            (make_test(seconds="5"),),
            (make_test(seconds=True),),
            (make_test(variants=()),),
            (make_test(variants=(variant(request="2701"),)),),
            (make_test(variants=(variant(request="20"),)),),
            (make_test(variants=(variant(request="AE"),)),),
            (make_test(variants=(variant(request="AE0"),)),),
            (make_test(variants=(variant(request="AE01...."),)),),
            (make_test(variants=(variant(request="AE" + "00" * 8),)),),
            (make_test(variants=(variant(os_id=""),)),),
            (make_test(variants=(variant(os_id="xx"),)),),
            (make_test(variants=(variant(source=""),)),),
            (make_test(variants=(variant(confirmed="no"),)),),
            (make_test(variants=(variant(), variant(request="AE0C"))),),  # one OS ID, two sets of bytes
            (SWEEP, SWEEP),
            ("sweep",),
        ],
    )
    def test_a_bad_test_is_refused_at_load(self, tests):
        with pytest.raises(guard.ProfileError):
            guard.validate(dataclasses.replace(gm.PROFILE, active_tests=tests))

    def test_class2_only(self):
        ford = makes.select(make="Ford")
        with pytest.raises(guard.ProfileError, match="Class 2"):
            guard.validate(dataclasses.replace(ford, active_tests=(SWEEP,)))

    def test_shipped_gm_profile_has_no_test_without_a_source(self):
        """No OS ID is sourced for the gauge sweep and no bytes for the fuel pump: neither ships."""
        assert gm.PROFILE.active_tests == ()


# --------------------------------------------------------------------------------------------- a whole run


class TestRun:
    def test_normal_run(self):
        car = TimedCar()
        out = drive(car)
        assert out["test"] == "sweep" and out["module"] == "IPC" and out["os_id"] == OS_HEX
        assert out["times_sent"] == len(ae(car)) >= 3 and out["handed_back"] is True and out["adapter_restored"] is True
        assert out["park"] == at.PARK_NOT_READ
        assert_handed_back(car)

    def test_resent_at_least_every_2_s_and_a_hard_end(self):
        for cost in (0.01, 0.05, 0.12):
            car = TimedCar(cost=cost)
            drive(car)
            sent, back = car.times(SWEEP_REQ), car.times("20")
            assert max(b - a for a, b in zip(sent, sent[1:], strict=False)) <= guard.ACTIVE_RESEND_S
            assert back[0] - sent[-1] <= guard.ACTIVE_RESEND_S + 0.1
            assert back[0] - sent[0] <= SWEEP.seconds + 0.2, cost
            assert back[0] - sent[0] >= SWEEP.seconds - 0.5

    @pytest.mark.parametrize("seconds", [1.0, 2.0, 2.1, 3.0, 3.1, 4.55, 4.6, 5.0, 6.2])
    def test_every_send_has_time_to_be_answered(self, seconds, monkeypatch):
        """Whatever the test's length, no reply wait is cut short, no gap passes 2 s and the end is kept."""
        waits, real = [], Elm.active_request

        def spy(self, profile, permit, request, wait=1.0):
            waits.append(wait)
            return real(self, profile, permit, request, wait)

        monkeypatch.setattr(Elm, "active_request", spy)
        test = make_test(seconds=seconds)
        monkeypatch.setattr(sys.modules[__name__], "PROFILE", dataclasses.replace(PROFILE, active_tests=(test,)))
        car = TimedCar()
        drive(car, test)
        assert min(waits) >= at.REPLY_WAIT
        sent, back = car.times(SWEEP_REQ), car.times("20")[0]
        points = [*sent, back]
        assert max(b - a for a, b in zip(points, points[1:], strict=False)) <= guard.ACTIVE_RESEND_S + 0.01
        assert seconds - 0.01 <= back - sent[0] <= seconds + 0.2

    @pytest.mark.parametrize("other", ["55 66 77 88", "99 AA BB CC"])
    def test_os_id_changed_after_the_yes(self, other, monkeypatch):
        """Another listed OS ID has other bytes: the yes was not for those."""
        test = make_test(variants=(variant(), variant(os_id="55667788", request="AE0C", source="other")))
        monkeypatch.setattr(sys.modules[__name__], "PROFILE", dataclasses.replace(PROFILE, active_tests=(test,)))
        car = TimedCar()

        def typed(c):
            c.car["modules"]["60"]["3C0A"] = "7C 0A " + other
            return "yes"

        with pytest.raises(GuardRefusal) as ex:
            drive(car, test, typed=typed)
        assert ex.value.error == "active_os_changed" and OS_HEX in ex.value.cause and ae(car) == []

    def test_too_slow_to_resend_stops(self):
        car = TimedCar(cost=0.4)
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_too_slow" and len(ae(car)) == 1
        assert_handed_back(car)

    def test_state_is_read_again_between_resends(self):
        car = TimedCar()
        drive(car)
        w = car.written
        first, second = [i for i, c in enumerate(w) if c == SWEEP_REQ][:2]
        assert {"010D", "010C", "ATRV"} <= set(w[first:second])

    def test_what_the_person_sees_before_yes(self):
        car = TimedCar()
        drive(car)
        text = "\n".join(car.said[:-1] + car.asked)
        assert "your responsibility" in text and "Park" in text and "not read" in text.lower()
        assert OS_HEX in text and "sweeps the gauges" in text and len(car.asked) == 1

    @pytest.mark.parametrize("typed", ["", "no", "y", "yes please", None])
    def test_no_yes_nothing_sent(self, typed):
        car = TimedCar()
        with pytest.raises(GuardRefusal) as ex:
            drive(car, typed=typed)
        assert ex.value.error == "active_not_confirmed" and ae(car) == [] and "20" not in car.written
        assert car.written[-1] == "ATH0"

    def test_a_no_is_not_followed_by_more_reads(self):
        car = TimedCar()

        def no(c):
            del c.car["modules"]["60"]["3C0A"]
            return "no"

        with pytest.raises(GuardRefusal) as ex:
            drive(car, typed=no)
        assert ex.value.error == "active_not_confirmed" and car.written.count("3C 0A") == 1

    def test_each_run_asks_again(self):
        car = TimedCar()
        drive(car)
        assert len(car.asked) == 1
        drive(car)
        assert len(car.asked) == 1  # drive() starts a new list: the second run asked too

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("010D", {"10": "41 0D 05"}),
            ("010D", "NO DATA"),
            ("010C", {"10": "41 0C 0A 28"}),
            ("010C", "NO DATA"),
        ],
    )
    def test_bad_state_refuses_before_asking(self, key, value):
        car = TimedCar()
        car.car["replies"][key] = value
        with pytest.raises(GuardRefusal) as ex:
            drive(car)
        assert ex.value.error == "active_state" and car.asked == [] and ae(car) == []

    @pytest.mark.parametrize("speeds", [("00", "05"), ("05", "00")])
    def test_one_ecu_reporting_movement_is_enough_to_refuse(self, speeds):
        car = TimedCar()
        car.car["replies"]["010D"] = {"10": f"41 0D {speeds[0]}", "18": f"41 0D {speeds[1]}"}
        with pytest.raises(GuardRefusal) as ex:
            drive(car)
        assert ex.value.error == "active_state" and "moving" in ex.value.cause and ae(car) == []

    def test_state_changed_while_the_person_was_reading(self):
        car = TimedCar()

        def typed(c):
            c.car["replies"]["010C"] = {"10": "41 0C 0A 28"}
            return "yes"

        with pytest.raises(GuardRefusal, match="running"):
            drive(car, typed=typed)
        assert ae(car) == []

    def test_unlisted_os_id_refused_before_asking(self):
        car = TimedCar()
        car.car["modules"]["60"]["3C0A"] = "7C 0A 55 66 77 88"
        with pytest.raises(GuardRefusal, match="55667788"):
            drive(car)
        assert ae(car) == [] and car.asked == []

    @pytest.mark.parametrize("reply", [None, "7F 3C 0A 00 31"])
    def test_os_id_not_read_refused(self, reply):
        car = TimedCar()
        if reply is None:
            del car.car["modules"]["60"]["3C0A"]
        else:
            car.car["modules"]["60"]["3C0A"] = reply
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_os_not_read" and ae(car) == []

    def test_unconfirmed_needs_the_option_and_skips_nothing(self):
        car = TimedCar()
        with pytest.raises(GuardRefusal) as ex:
            drive(car, PUMP)
        assert ex.value.error == "active_unconfirmed" and "--try-unconfirmed" in ex.value.fix and ae(car) == []
        car = TimedCar()
        out = drive(car, PUMP, try_unconfirmed=True)
        assert out["confirmed"] is False and "NOT CONFIRMED" in "\n".join(car.said)
        assert_handed_back(car, PUMP_REQ)
        car = TimedCar()
        with pytest.raises(GuardRefusal):
            drive(car, PUMP, typed="no", try_unconfirmed=True)
        assert ae(car) == []
        car = TimedCar()
        car.car["replies"]["010D"] = {"10": "41 0D 05"}
        with pytest.raises(GuardRefusal):
            drive(car, PUMP, try_unconfirmed=True)
        assert ae(car) == []

    def test_engine_running_test(self):
        car = TimedCar()
        car.car["replies"]["010C"], car.car["volts"] = {"10": "41 0C 0A 28"}, "14.1V"
        drive(car, RUNNING)
        assert_handed_back(car, "AE 0C")

    def test_not_a_class2_car(self):
        car = TimedCar()
        car.car["protocol"] = "6"
        car.car["replies"] = {
            "0100": {"7E8": "41 00 BE 1F B8 10"},
            "010D": {"7E8": "41 0D 00"},
            "010C": {"7E8": "41 0C 00 00"},
        }
        with pytest.raises(AdapterError):
            drive(car)
        assert ae(car) == [] and not any("6C" in c for c in car.written)


# ------------------------------------------------------------------------------------- every exit hands back


class TestHandBack:
    @pytest.mark.parametrize("reply", ["7F AE 01 02 03 04 22", "7F AE 01 02 03 04 78", "EE 01|EE 01"])
    def test_refusal_or_odd_reply(self, reply):
        car = TimedCar()
        car.car["modules"]["60"]["AE01020304050607"] = reply.split("|")
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_refused" and len(ae(car)) == 1
        assert_handed_back(car)

    def test_no_answer(self):
        car = TimedCar()
        del car.car["modules"]["60"]["AE01020304050607"]
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_refused" and len(ae(car)) == 1
        assert_handed_back(car)

    def test_lost_reply(self, monkeypatch):
        car = TimedCar()
        car.silent.add(SWEEP_REQ)
        with pytest.raises(AdapterError):
            drive(car)
        assert len(ae(car)) == 1
        assert_handed_back(car)

    @pytest.mark.parametrize(
        ("key", "value"),
        [("010D", {"10": "41 0D 03"}), ("010C", {"10": "41 0C 0A 28"}), ("010D", "NO DATA"), ("volts", "14.2V")],
    )
    def test_state_change_stops_it(self, key, value):
        car = TimedCar()

        def change(c):
            (c.car if key == "volts" else c.car["replies"])[key] = value

        car.hooks[SWEEP_REQ] = change
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_state_changed" and len(ae(car)) == 1
        assert_handed_back(car)

    @pytest.mark.parametrize("boom", [KeyboardInterrupt, RuntimeError, OSError, SystemExit])
    @pytest.mark.parametrize("where", [SWEEP_REQ, "010D", "ATAR", "ATSR F1"])
    def test_exception_anywhere(self, boom, where):
        car = TimedCar()
        seen = []

        def raise_once(c):
            if ae(c) and not seen:
                seen.append(1)
                raise boom("made up")

        car.hooks[where] = raise_once
        with pytest.raises(AdapterError if boom is OSError else boom) as ex:
            drive(car)
        assert seen
        if boom is OSError:  # the port failed: an adapter problem, not a bug in the tool
            assert ex.value.error == "active_adapter" and "made up" in ex.value.cause
        assert_handed_back(car)

    def test_ctrl_c_during_the_hand_back(self):
        car = TimedCar()
        seen = []

        def twice(c):
            if len(seen) < 2:
                seen.append(1)
                raise KeyboardInterrupt

        car.hooks["20"] = twice
        with pytest.raises(KeyboardInterrupt):
            drive(car)
        assert car.written.count("20") == 3
        assert_handed_back(car)
        assert "KEY OFF" in car.said[-2] and "confirmed it is back to normal" in car.said[-1]

    @pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP])
    @pytest.mark.parametrize("where", [SWEEP_REQ, "010D"])
    def test_real_signals(self, sig, where):
        car = TimedCar()
        old = signal.getsignal(sig)

        def hit(c):
            if ae(c):
                os.kill(os.getpid(), sig)
                os.kill(os.getpid(), sig)

        car.hooks[where] = hit
        with pytest.raises(KeyboardInterrupt) as ex:
            drive(car)
        assert isinstance(ex.value, StopSignal) == (sig != signal.SIGINT)
        assert len(ae(car)) == 1
        assert_handed_back(car)
        assert signal.getsignal(sig) is old

    def test_signal_during_the_hand_back(self):
        car = TimedCar()
        car.hooks["20"] = lambda c: os.kill(os.getpid(), signal.SIGINT)
        with pytest.raises(KeyboardInterrupt):
            drive(car)
        assert_handed_back(car)

    @pytest.mark.parametrize("reply", [None, "7F 20 11"])
    def test_hand_back_not_confirmed_is_loud(self, reply):
        car = TimedCar()
        if reply is None:
            del car.car["modules"]["60"]["20"]
        else:
            car.car["modules"]["60"]["20"] = reply
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_not_handed_back" and "key" in ex.value.fix.lower()
        assert car.written.count("20") == at.HAND_BACK_TRIES
        assert any("TURN THE KEY OFF" in s for s in car.said)

    @pytest.mark.parametrize("where", ["ATNL", "say"])
    @pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
    def test_a_stop_signal_never_hides_a_failed_hand_back(self, where, sig):
        car = TimedCar()
        old = signal.getsignal(sig)
        del car.car["modules"]["60"]["20"]

        class Said(list):
            def append(self, text):
                super().append(text)
                if where == "say" and "KEY OFF" in text:
                    os.kill(os.getpid(), sig)

        said = Said()
        if where != "say":
            car.hooks[where] = lambda c: os.kill(os.getpid(), sig)
        with pytest.raises(AdapterError) as ex:
            drive(car, said=said)
        assert ex.value.error == "active_not_handed_back" and "KEY OFF" in "".join(said)
        assert car.written[-1] == "ATH0" and signal.getsignal(sig) is old

    def test_a_stop_signal_during_the_restore_still_stops(self):
        car = TimedCar()
        car.hooks["ATNL"] = lambda c: os.kill(os.getpid(), signal.SIGINT)
        with pytest.raises(KeyboardInterrupt):
            drive(car)
        assert_handed_back(car)

    @pytest.mark.parametrize("when", [SWEEP_REQ, "ATAR"])
    def test_a_silent_adapter_says_key_off_soon(self, when, monkeypatch):
        """The adapter stops answering for good: 20 can't go out, so the person must hear it within seconds."""
        car = TimedCar()
        warned = []

        class Said(list):
            def append(self, text):
                super().append(text)
                if "TURN THE KEY OFF" in text:
                    warned.append(car.clock.t)

        dead = []

        def read(n=1):
            if dead:
                car._out = b""
            out = FakeCar.read(car, n)
            if not out:
                car.clock.t += 0.05
            return out

        car.read = read
        car.hooks[when] = lambda c: dead.append(1) if ae(c) else None
        monkeypatch.setattr(session, "time", types.SimpleNamespace(time=car.clock.now, monotonic=car.clock.now))
        with pytest.raises(AdapterError) as ex:
            drive(car, said=Said())
        assert ex.value.error == "active_not_handed_back"
        assert len(warned) == 1 and warned[0] - car.times(SWEEP_REQ)[-1] <= 9

    def test_key_off_shown_then_a_later_try_confirms(self):
        car = TimedCar()
        car.silent.add("20")
        car.hooks["20"] = lambda c: c.silent.discard("20") if c.written.count("20") > 1 else None
        drive(car)
        loud = [i for i, t in enumerate(car.said) if "TURN THE KEY OFF" in t]
        assert len(loud) == 1 and "confirmed it is back to normal" in car.said[-1] and loud[0] < len(car.said) - 1

    def test_a_60_without_the_adapters_prompt_is_not_a_hand_back(self):
        car = TimedCar()
        real = FakeCar.read

        def read(n=1):
            out = real(car, n)
            return out.replace(b">", b"") if car.written[-1] == "20" else out

        car.read = read
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_not_handed_back" and car.written.count("20") == 3
        assert any("TURN THE KEY OFF" in t for t in car.said)

    def test_an_answer_without_the_adapters_prompt_is_not_trusted(self):
        """The whole answer arrives but not the prompt: something may still be on its way, so the test stops."""
        car = TimedCar()
        real, cut = FakeCar.read, []

        def read(n=1):
            out = real(car, n)
            if out and car.written[-1] == SWEEP_REQ and not cut:
                cut.append(1)
                return out.replace(b">", b"")
            return out

        car.read = read
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert cut and ex.value.error == "active_refused" and len(ae(car)) == 1
        assert_handed_back(car)

    def test_loud_even_when_something_else_stopped_it(self):
        car = TimedCar()
        del car.car["modules"]["60"]["20"]
        car.car["modules"]["60"]["AE01020304050607"] = "7F AE 01 02 03 04 22"
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_not_handed_back" and "refused" in ex.value.cause

    def test_lost_20_reply_is_sent_again(self):
        car = TimedCar()
        car.silent.add("20")
        car.hooks["20"] = lambda c: c.silent.discard("20")
        out = drive(car)
        assert out["handed_back"] is True and car.written.count("20") == 2

    @pytest.mark.parametrize("bad", ["ATSR F1", "ATH1"])
    def test_20_goes_out_when_a_setup_step_keeps_failing(self, bad):
        """The header still points at the module: a filter or headers command the adapter refuses can't stop 20."""
        car = TimedCar()
        car.hooks[SWEEP_REQ] = lambda c: c.refuse.add(bad)
        car.car["modules"]["60"]["AE01020304050607"] = "7F AE 01 02 03 04 22"
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_refused"
        assert_handed_back(car)

    @pytest.mark.parametrize("bad", ["ATAR", "ATSR F1"])
    def test_adapter_failure_mid_run_says_the_test_ran(self, bad):
        car = TimedCar()
        car.hooks[SWEEP_REQ] = lambda c: c.refuse.add(bad)
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error == "active_adapter" and bad in ex.value.cause
        assert "nothing was asked" not in ex.value.cause and "back to normal" in ex.value.fix
        assert "20" in car.written and any("back to normal" in s for s in car.said)

    def test_adapter_that_lost_its_headers_setting_still_confirms(self):
        car = TimedCar()

        def reset(c):
            c.headers = False

        car.hooks[SWEEP_REQ] = reset
        with pytest.raises(AdapterError) as ex:
            drive(car)
        assert ex.value.error != "active_not_handed_back"
        assert_handed_back(car)

    def test_state_check_waits_stop_at_the_resend_limit(self, monkeypatch):
        """Every adapter command of the check waits only as long as the 2 s allow, not a full wait each."""
        waits, real = [], Elm.link_cmd

        def spy(self, c, profile, wait=2.0, probe=False):
            waits.append((car.clock.t, c, wait))
            return real(self, c, profile, wait, probe)

        monkeypatch.setattr(Elm, "link_cmd", spy)
        handing, real_back = [], link_mod.ModuleLink.return_to_normal

        def back_spy(self, *args):
            handing.append(car.clock.t)
            return real_back(self, *args)

        monkeypatch.setattr(link_mod.ModuleLink, "return_to_normal", back_spy)
        car = TimedCar()
        car.costs = {"010D": 0.8, "010C": 0.8}
        with contextlib.suppress(AdapterError):
            drive(car)
        sends = car.times(SWEEP_REQ)
        in_check = [  # (seconds since the send before it, wait), without the hand-back's own setup commands
            (t - max(x for x in sends if x < t), w) for t, _, w in waits if sends[0] < t < handing[0]
        ]
        assert len(sends) > 1 and in_check and all(at_ + w <= guard.ACTIVE_RESEND_S + 0.11 for at_, w in in_check)

    def test_a_glitch_in_a_confirmed_hand_back_is_not_a_failure(self):
        car = TimedCar()
        seen = []

        def once(c):
            if not seen:
                seen.append(1)
                raise OSError("glitch")

        car.hooks["20"] = once
        assert drive(car)["handed_back"] is True and car.written.count("20") >= 1

    def test_stopped_says_it_is_back_to_normal(self):
        car = TimedCar()
        car.hooks[SWEEP_REQ] = lambda c: os.kill(os.getpid(), signal.SIGINT)
        with pytest.raises(KeyboardInterrupt):
            drive(car)
        assert "IPC confirmed it is back to normal" in car.said[-1]

    def test_a_screen_that_went_away_does_not_stop_the_hand_back(self):
        car = TimedCar()

        class Said(list):
            def append(self, text):
                if ae(car):
                    raise BrokenPipeError
                super().append(text)

        assert drive(car, said=Said())["handed_back"] is True
        assert_handed_back(car)


# ------------------------------------------------------------------------------------------------ the command


class Tty(io.StringIO):
    def __init__(self, text="", tty=True):
        super().__init__(text)
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
def truck(data_home, monkeypatch):
    vdir = data_home / "vehicles" / "truck"
    vdir.mkdir()
    (vdir / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
    car = TimedCar()
    monkeypatch.setattr(cmd, "vehicle_dir", lambda ns, write=False: vdir)
    monkeypatch.setattr(cmd._which, "typed_car", lambda ns, listings=True: (data_home, vdir))
    monkeypatch.setattr(cmd.makes, "for_vehicle", lambda v: (PROFILE, "made up"))
    monkeypatch.setattr(cmd, "port_setting", lambda ns: ("fake", None))

    @contextlib.contextmanager
    def opened(setting, lock):
        car.opened = True
        yield Elm(car, car.port, 38400)

    car.opened = False
    monkeypatch.setattr(cmd, "open_adapter", opened)
    monkeypatch.setattr(cmd.active_test.time, "monotonic", car.clock.now)
    monkeypatch.setattr(cmd.active_test.time, "sleep", car.clock.sleep)
    return car


def ns(action="run", name="sweep", try_unconfirmed=False):
    return types.SimpleNamespace(action=action, name=name, try_unconfirmed=try_unconfirmed, vehicle=None, port=None)


class TestCommand:
    def test_list(self, truck):
        out = cmd.COMMAND.run(ns("list", None)).data
        by = {t["name"]: t for t in out["tests"]}
        assert by["sweep"]["ready"] is True and by["pump"]["ready"] is False
        assert by["pump"]["variants"][0]["confirmed"] is False
        assert json.dumps(out) and not truck.opened

    def test_list_text_says_not_ready(self, truck):
        text = cmd.COMMAND.run(ns("list", None)).text
        assert "NOT CONFIRMED" in text and "--try-unconfirmed" in text

    def test_run_at_a_terminal(self, truck, monkeypatch):
        monkeypatch.setattr(sys, "stdin", Tty("yes\n"))
        err = Tty()
        monkeypatch.setattr(sys, "stderr", err)
        out = cmd.COMMAND.run(ns())
        assert out.data["result"]["handed_back"] is True and "your responsibility" in err.getvalue()
        assert_handed_back(truck)

    @pytest.mark.parametrize(("stdin_tty", "stderr_tty"), [(False, True), (True, False), (False, False)])
    def test_a_pipe_never_confirms(self, truck, monkeypatch, stdin_tty, stderr_tty):
        monkeypatch.setattr(sys, "stdin", Tty("yes\n", stdin_tty))
        monkeypatch.setattr(sys, "stderr", Tty("", stderr_tty))
        with pytest.raises(GuardRefusal) as ex:
            cmd.COMMAND.run(ns())
        assert ex.value.error == "active_needs_terminal" and not truck.opened

    def test_the_vin_is_checked_before_anything_else(self, truck, monkeypatch):
        def other_car(e, vdir, check):
            raise DataError("vin_mismatch", "This is another car.", "Pick the right one.")

        monkeypatch.setattr(sys, "stdin", Tty("yes\n"))
        monkeypatch.setattr(sys, "stderr", Tty())
        monkeypatch.setattr(cmd, "check_car", other_car)
        with pytest.raises(DataError, match="another car"):
            cmd.COMMAND.run(ns())
        assert ae(truck) == [] and "3C 0A" not in truck.written

    def test_an_advertised_vin_that_differs_is_said_and_the_test_runs(self, truck, monkeypatch):
        vin = "1FTFW1EF2EF123456"  # made up, allow-listed
        parts = ["00 00 00 " + ascii_hex(vin[0]), *(ascii_hex(vin[i : i + 4]) for i in range(1, 17, 4))]
        truck.car["replies"]["0902"] = {"10": [f"49 02 {n:02X} {p}" for n, p in enumerate(parts, 1)]}
        card = {"vehicle": {"vin": "9ZZFAKE0XGA100023", "vin_source": "listing"}}
        (cmd.vehicle_dir(None) / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
        monkeypatch.setattr(sys, "stdin", Tty("yes\n"))
        err = Tty()
        monkeypatch.setattr(sys, "stderr", err)
        assert cmd.COMMAND.run(ns()).data["result"]["handed_back"] is True
        assert "the VIN ends 123456. That is not the advertised VIN (scorecard.json: it ends 100023)" in err.getvalue()
        assert_handed_back(truck)

    def test_keys_typed_before_the_question_are_thrown_away(self, monkeypatch):
        main, term = os.openpty()
        try:
            with os.fdopen(term, "r", encoding="utf-8") as stdin:
                monkeypatch.setattr(sys, "stdin", stdin)

                class Err(Tty):
                    def flush(self):  # the question is on the screen: only what comes after the clearing counts
                        os.write(main, b"yes\n")
                        time.sleep(0.05)

                monkeypatch.setattr(sys, "stderr", Err())
                real = termios.tcflush

                def flush_then_type(fd, queue):
                    real(fd, queue)
                    os.write(main, b"no\n")

                monkeypatch.setattr(termios, "tcflush", flush_then_type)
                assert cmd._ask("? ") == "no\n"
        finally:
            os.close(main)

    def test_end_of_input_is_not_a_yes(self, truck, monkeypatch):
        monkeypatch.setattr(sys, "stdin", Tty(""))
        monkeypatch.setattr(sys, "stderr", Tty())
        with pytest.raises(GuardRefusal, match="yes"):
            cmd.COMMAND.run(ns())
        assert ae(truck) == []

    def test_unconfirmed_and_unknown_refused_before_the_port(self, truck, monkeypatch):
        monkeypatch.setattr(sys, "stdin", Tty("yes\n"))
        monkeypatch.setattr(sys, "stderr", Tty())
        with pytest.raises(GuardRefusal) as ex:
            cmd.COMMAND.run(ns(name="pump"))
        assert ex.value.error == "active_unconfirmed"
        with pytest.raises(UsageError, match="nope"):
            cmd.COMMAND.run(ns(name="nope"))
        with pytest.raises(UsageError):
            cmd.COMMAND.run(ns(name=None))
        assert not truck.opened

    def test_no_flag_stands_for_the_yes(self):
        import argparse

        p = argparse.ArgumentParser()
        cmd.COMMAND.add_arguments(p)
        flags = {o for a in p._actions for o in a.option_strings}
        assert flags <= {"-h", "--help", "--vehicle", "--port", "--try-unconfirmed"}

    def test_real_process_with_a_pipe_is_refused(self, tmp_path):
        """`echo yes | autodiag active-test run ...` as a real process: refused before the port is opened."""
        code = (
            "import sys, types; from test_active_tests import PROFILE, cmd, ns\n"
            "def opened(*a): print('PORT OPENED')\n"
            "cmd._which.typed_car = lambda n, listings=True: (None, 'truck')\n"
            "cmd.makes.for_vehicle = lambda v: (PROFILE, 'made up')\n"
            "cmd.port_setting = lambda n: ('fake', None)\n"
            "cmd.open_adapter = opened\n"
            "try: cmd.COMMAND.run(ns())\n"
            "except cmd.GuardRefusal as e: print(e.error)"
        )
        env = os.environ | {"PYTHONPATH": os.pathsep.join([os.path.dirname(__file__), *sys.path])}
        r = subprocess.run([sys.executable, "-c", code], input="yes\n", capture_output=True, text=True, env=env)
        assert r.stdout.strip() == "active_needs_terminal", r.stderr
