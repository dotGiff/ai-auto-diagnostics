"""Ticket 38: the module link over GM Class 2 (SAE J1850 VPW): guard, link steps, restore on every exit, replies.

A made-up Class 2 profile and a made-up car: no real truck's data. The fake car (tests/fake_car.py) checks every
write with the guard for this profile, so a test fails if the link sends anything the guard would refuse.
"""

import pytest

from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import Elm
from autodiag.makes import ford
from fake_adapter import LinkFake
from fake_car import FakeCar, j1850_crc

Bus, Module, Did, MakeProfile = guard.Bus, guard.Module, guard.Did, guard.MakeProfile


def c2_module(name, addr):
    return Module(
        name=name, request_id=addr, response_id="6CF1" + addr, bus="CLASS2", confidence="reported", source="test"
    )


def c2_profile(**kw):
    base = dict(
        make="TestC2",
        names=("TestC2",),
        wmis=("ZZY",),
        buses=(Bus(name="CLASS2", protocol="2", default=True),),
        modules=(c2_module("PCM", "10"), c2_module("ABS", "28")),
        dids=(
            Did(
                did="1940",
                name="Trans temp",
                module="PCM",
                nbytes=1,
                unit="°C",
                add=-40,
                confidence="reported",
                source="test",
            ),
            Did(
                did="6D",
                name="Oil life",
                module="PCM",
                nbytes=1,
                unit="%",
                confidence="reported",
                source="test",
                service="3C",
            ),
        ),  # fmt: skip
        services=("19", "22", "3C", "20"),
        dtc_mask="D2",
        dtc_form="{code}",
        dtc_source="test",
    )
    base.update(kw)
    return MakeProfile(**base)


C2 = guard.validate(c2_profile())
SETUP = ["ATDPN", "ATH1", "ATAL", "ATSR F1"]
RESTORE = ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]

CAR = {
    "protocol": "2",
    "replies": {"0100": {"10": "41 00 BE 3E B8 11"}},
    "modules": {
        "10": {"22194001": "62 19 40 7A", "3C6D": "7C 6D 50"},
        "28": {"19D2FF00": ["59 42 65 80", "59 43 06 10", "59 00 00 FF"]},
    },
}


def elm_for(car=CAR, profile=C2):
    fake = FakeCar(car, profile)
    return Elm(fake, fake.port, 38400), fake


# ------------------------------------------------------------------------------------------------ guard
class TestValidate:
    def test_class2_profile_validates(self):
        assert guard.validate(C2) is C2 and C2.class2
        assert not ford.PROFILE.class2

    @pytest.mark.parametrize(
        "mod",
        [
            Module(name="X", request_id="7E0", response_id="7E8", bus="CLASS2", confidence="r", source="t"),
            Module(name="X", request_id="40", response_id="6CF141", bus="CLASS2", confidence="r", source="t"),
            Module(name="X", request_id="40", response_id="486B40", bus="CLASS2", confidence="r", source="t"),
            c2_module("X", "F1"),  # the scan tool
            c2_module("X", "FE"),  # every node
            c2_module("X", "6A"),  # the legislated OBD target
            Module(name="X", request_id="40", response_id="6CF140", bus="OTHER", confidence="r", source="t"),
            Module(
                name="X",
                request_id="40",
                response_id="6CF140",
                bus="CLASS2",
                confidence="r",
                source="t",
                presence_did="F190",
            ),
        ],  # fmt: skip
    )
    def test_bad_module_refused(self, mod):
        with pytest.raises(guard.ProfileError):
            guard.validate(c2_profile(modules=(c2_module("PCM", "10"), mod)))

    def test_address_used_twice_refused(self):
        with pytest.raises(guard.ProfileError):
            guard.validate(c2_profile(modules=(c2_module("PCM", "10"), c2_module("PCM2", "10"))))

    @pytest.mark.parametrize(
        "svc", ["28", "A0", "A1", "A5", "23", "2A", "2C", "10", "27", "3B", "34", "36", "11", "04", "14", "AE"]
    )
    def test_blocked_service_cannot_be_enabled(self, svc):
        with pytest.raises(guard.ProfileError, match="blocked"):
            guard.validate(c2_profile(services=("19", "22", "3C", svc)))

    @pytest.mark.parametrize("svc", ["3F", "12", "1902", "3E00", "2F", "31"])
    def test_unknown_service_refused(self, svc):
        with pytest.raises(guard.ProfileError):
            guard.validate(c2_profile(services=("19", "22", "3C", svc)))

    def test_second_bus_refused(self):
        buses = (Bus(name="CLASS2", protocol="2", default=True), Bus(name="B", protocol="", enter=("STP 53",)))
        with pytest.raises(guard.ProfileError, match="one bus"):
            guard.validate(c2_profile(buses=buses))

    def test_dtc_form_with_failure_type_refused(self):
        with pytest.raises(guard.ProfileError, match="dtc_form"):
            guard.validate(c2_profile(dtc_form="{code}:{ft}"))

    def test_log_dids_refused(self):
        with pytest.raises(guard.ProfileError, match="CAN only"):
            guard.validate(c2_profile(log_dids=("1940",)))

    def test_block_did_must_be_two_hex(self):
        bad = Did(did="006D", name="x", module="PCM", nbytes=1, unit="", confidence="r", source="t", service="3C")
        with pytest.raises(guard.ProfileError):
            guard.validate(c2_profile(dids=(bad,)))

    def test_can_profile_cannot_use_a_3c_block(self):
        d = Did(did="6D", name="x", module="PCM", nbytes=1, unit="", confidence="r", source="t", service="3C")
        prof = MakeProfile(**dict(ford.PROFILE.__dict__, dids=(d,), log_dids=()))
        with pytest.raises(guard.ProfileError, match="Class 2 only"):
            guard.validate(prof)


class TestModuleBlocked:
    @pytest.mark.parametrize(
        "req",
        ["28 00", "A0", "A1 01", "A2", "A3", "A4", "A5", "23 00 10 00", "2A 01 FE", "2C FE 00", "10 02", "27 01",
         "3B 01 00", "34 00", "35 00", "36 00", "37", "11", "04", "14", "AE 04 04 04 00 00 00 00", "AE 20 FF FF"],
    )  # fmt: skip
    def test_each_listed_service_refused_with_a_reason(self, req):
        why = guard.module_blocked(C2, "CLASS2", "10", req)
        assert why and "blocked" in why

    @pytest.mark.parametrize("addr,req", [("28", "19 D2 FF 00"), ("10", "22 1940 01"), ("10", "3C 6D"), ("10", "20")])
    def test_named_reads_allowed(self, addr, req):
        assert guard.module_blocked(C2, "CLASS2", addr, req) is None

    @pytest.mark.parametrize(
        "addr,req",
        [
            ("10", "22 1940"),  # no trailing 01
            ("10", "22 1940 02"),
            ("10", "22 1110 01"),  # not named
            ("28", "22 1940 01"),  # named for the PCM, not the ABS
            ("10", "3C 0A"),  # block not named
            ("28", "19 FF FF 00"),  # not the profile's mask
            ("28", "19 D2 FF 00 00"),
            ("40", "19 D2 FF 00"),  # address not in the table
            ("FE", "20"),
            ("10", "3F"),
            ("10", "12 00"),
            ("10", "ATSH 6C 10 F1"),
            ("10", "2E 19 40 00"),
        ],
    )
    def test_everything_else_refused(self, addr, req):
        assert guard.module_blocked(C2, "CLASS2", addr, req) is not None

    def test_can_profile_unchanged(self):
        assert guard.module_blocked(ford.PROFILE, "HS-CAN", "7E0", "22 1E1C") is None
        assert guard.module_blocked(ford.PROFILE, "HS-CAN", "7E0", "22 1E1C 01") is not None

    def test_generic_raw_still_refuses_class2(self):
        for c in ("ATSH 6C 10 F1", "ATSR F1", "ATAL", "19 D2 FF 00", "3C 6D", "AE 20 FF FF"):
            assert guard.blocked(c) is not None


class TestLinkBlocked:
    @pytest.mark.parametrize(
        "cmd", ["ATH1", "ATH0", "ATAL", "ATNL", "ATSR F1", "ATAR", "ATSH 6C 10 F1", "ATSH 6C 28 F1", "ATSH 68 6A F1"]
    )
    def test_class2_link_commands_allowed(self, cmd):
        assert guard.link_blocked(cmd, C2) is None

    @pytest.mark.parametrize(
        "cmd",
        ["ATSH 6C 40 F1", "ATSH 6C FE F1", "ATSH 8C FE F1", "ATSR 28", "ATSR FE", "ATSH 7DF", "ATSH 7E0",
         "ATCRA", "ATCRA 7E8", "ATTP 6", "STP 33", "STP 53", "STPR", "ATSH 6C 10 F1\r04", "ATSP2",
         "ATCF 7E8", "ATCM 7F8"],
    )  # fmt: skip
    def test_other_commands_refused(self, cmd):
        assert guard.link_blocked(cmd, C2) is not None

    @pytest.mark.parametrize("cmd", ["ATAL", "ATNL", "ATSR F1", "ATAR", "ATSH 6C 10 F1", "ATSH 68 6A F1"])
    def test_class2_commands_refused_for_can_profiles(self, cmd):
        assert guard.link_blocked(cmd, ford.PROFILE) is not None


# ------------------------------------------------------------------------------------------------ link
class TestLinkOnFakeCar:
    def test_reads_through_the_link_and_restores(self):
        e, fake = elm_for()
        with ml.ModuleLink(e, C2) as link:
            temp = ml.read_did(link, C2.did("1940"))
            oil = ml.read_did(link, C2.did("6D"))
            codes = link.request("ABS", "19D2FF00")
        assert (temp["status"], temp["value"]) == ("ok", 82)
        assert (oil["status"], oil["value"]) == ("ok", 80)
        assert codes.status == "ok" and codes.frames == [[0x42, 0x65, 0x80], [0x43, 0x06, 0x10]]
        assert fake.written == (SETUP + ["ATSH 6C 10 F1", "22 194001", "3C 6D", "ATSH 6C 28 F1", "19 D2FF00"] + RESTORE)
        assert link.restored and e.header == "686AF1"

    def test_no_answer_module(self):
        e, _ = elm_for()
        with ml.ModuleLink(e, C2) as link:
            assert link.request("ABS", "20").status == "no_answer"
        assert link.restored

    def test_refused_request_sends_nothing_but_the_restore(self):
        e, fake = elm_for()
        with pytest.raises(guard.Refused):
            with ml.ModuleLink(e, C2) as link:
                link.request("PCM", "AE 04 04 04 00 00 00 00")
        assert fake.written == ["ATH0"]  # refused before any Class 2 step: nothing else to undo

    def test_session_refuses_a_read_when_the_header_points_elsewhere(self):
        e, _ = elm_for()
        e.link_cmd("ATSH 6C 10 F1", C2)
        with pytest.raises(guard.Refused, match="header"):
            e.link_request(C2, "CLASS2", "28", "19 D2FF00")


class ScriptedElm(LinkFake):
    def __init__(self, replies=None, more=None):
        self.replies, self.sent, self.more_lines = {"ATDPN": ["A2"], **(replies or {})}, [], list(more or [])

    def cmd(self, c, wait=5.0):
        self.sent.append(c)
        r = self.replies.get(c)
        if isinstance(r, type) and issubclass(r, BaseException) or isinstance(r, BaseException):
            raise r
        if r is None:
            return ["OK"] if c.startswith(("AT", "ST")) else ["NO DATA"]
        return list(r)

    def more(self, wait=1.0):
        out, self.more_lines = self.more_lines, []
        return out


class TestProtocolCheck:
    def test_not_vpw_stops_before_any_header(self):
        e = ScriptedElm({"ATDPN": ["6"]})
        with pytest.raises(ml.LinkError, match="not 2"):
            with ml.ModuleLink(e, C2) as link:
                link.request("PCM", "22194001")
        assert e.sent == ["ATDPN", "ATH0"]  # nothing Class 2 to undo on a CAN car
        assert not any(c.startswith("ATSH 6C") for c in e.sent)


class TestRestoreOnEveryExit:
    SEQ = SETUP + ["ATSH 6C 10 F1", "22 194001"]

    def test_ctrl_c(self):
        e = ScriptedElm({"22 194001": KeyboardInterrupt})
        with pytest.raises(KeyboardInterrupt):
            with ml.ModuleLink(e, C2) as link:
                link.request("PCM", "22194001")
        assert e.sent == self.SEQ + RESTORE and link.restored

    def test_adapter_error_mid_read(self):
        e = ScriptedElm({"22 194001": OSError("unplugged")})
        with pytest.raises(OSError):
            with ml.ModuleLink(e, C2) as link:
                link.request("PCM", "22194001")
        assert e.sent == self.SEQ + RESTORE

    def test_setup_step_fails(self):
        e = ScriptedElm({"ATSR F1": ["?"]})
        with pytest.raises(ml.LinkError):
            with ml.ModuleLink(e, C2) as link:
                link.request("PCM", "22194001")
        assert e.sent == SETUP + RESTORE

    def test_failed_restore_step_is_reported_and_the_rest_still_sent(self):
        e = ScriptedElm({"ATAR": OSError("gone"), "22 194001": ["6C F1 10 62 19 40 7A 00"]})
        with ml.ModuleLink(e, C2) as link:
            link.request("PCM", "22194001")
        assert not link.restored and e.sent[-4:] == RESTORE
        assert link.restore_problems and "ATAR" in link.restore_problems[0]

    def test_setup_sent_once_for_two_modules(self):
        e = ScriptedElm()
        with ml.ModuleLink(e, C2) as link:
            link.request("PCM", "22194001")
            link.request("ABS", "19D2FF00")
        assert e.sent == self.SEQ + ["ATSH 6C 28 F1", "19 D2FF00"] + RESTORE

    def test_restore_with_headers_on_for_a_logger(self):
        e = ScriptedElm()
        link = ml.ModuleLink(e, C2)
        link.request("PCM", "22194001")
        e.sent.clear()
        assert link.restore(headers_on=True)
        assert e.sent == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH1"]

    def test_restore_before_any_class2_step_sends_only_the_header_switch(self):
        e = ScriptedElm()
        assert ml.ModuleLink(e, C2).restore()
        assert e.sent == ["ATH0"]


# ------------------------------------------------------------------------------------------------ replies
def rep(lines, module="ABS", req="19D2FF00"):
    return ml.classify(lines, C2.module(module), req)


def frame(payload, addr="28"):
    """One reply line from module `addr`, with its real J1850 checksum."""
    b = [0x6C, 0xF1, int(addr, 16)] + [int(x, 16) for x in payload.split()]
    return " ".join(f"{x:02X}" for x in b + [j1850_crc(b)])


class TestClass2Replies:
    def test_codes_end_on_the_terminator(self):
        r = rep(["6C F1 28 59 42 65 80 00", "6C F1 28 59 00 00 FF 00"])
        assert r.status == "ok" and r.frames == [[0x42, 0x65, 0x80]]

    def test_only_the_terminator_is_no_codes(self):
        r = rep(["6C F1 28 59 00 00 FF 00"])
        assert r.status == "ok" and r.frames == []

    @pytest.mark.parametrize("status", ["FF", "00", "20", "01", "7E"])
    def test_code_00_00_ends_the_list_with_any_status(self, status):
        end = frame(f"59 00 00 {status}")
        r = rep([frame("59 42 65 81"), end])
        assert r.status == "ok" and r.frames == [[0x42, 0x65, 0x81]]
        r = rep([end])
        assert r.status == "ok" and r.frames == []

    def test_codes_with_no_end_frame_are_incomplete_never_ok(self):
        r = rep([frame("59 42 65 80"), frame("59 43 06 10")])
        assert r.status == "incomplete" and r.frames == [[0x42, 0x65, 0x80], [0x43, 0x06, 0x10]]

    @pytest.mark.parametrize(
        "msgs",
        [
            ["59 42 65", "59 00 00 FF"],  # a code frame one byte short
            ["59 42 65 80 00", "59 00 00 20"],  # one byte long
            ["59 42 65"],  # short, and no end
            ["59 42 65 80", "59 00 00"],  # the end frame itself cut short
            ["59 00 00 20 00"],
            ["59"],
            ["59 00 00 20", "59 42 65 80"],  # end first
            ["59 42 65 80", "59 00 00 20", "59 43 06 10", "59 00 00 20"],  # end in the middle
            ["59 00 00 20", "59 00 00 FF"],  # end twice
            ["59 42 65 80", "7F 19 D2 FF 00 22"],  # codes, then a refusal
        ],
    )
    def test_malformed_lists_are_unreadable(self, msgs):
        r = rep([frame(m) for m in msgs])
        assert r.status == "unreadable" and r.frames == []

    def test_frames_from_another_module_ignored(self):
        r = rep(["6C F1 40 59 12 34 80 00", "6C F1 28 59 00 00 FF 00", "48 6B 10 41 00 BE 3E B8 11 00"])
        assert r.status == "ok" and r.frames == []

    def test_negative_reply_code_is_the_last_byte(self):
        r = rep(["6C F1 28 7F 19 D2 FF 00 12 00"])
        assert (r.status, r.nrc) == ("service_not_supported", 0x12)
        r = rep(["6C F1 28 7F 19 D2 FF 00 22 00"])
        assert (r.status, r.nrc) == ("refused", 0x22)

    def test_silence_is_no_answer(self):
        assert rep(["NO DATA"]).status == "no_answer"

    def test_parameter_echo_must_match(self):
        assert rep(["6C F1 10 62 19 40 7A 00"], "PCM", "22194001").data == [0x7A]
        assert rep(["6C F1 10 62 11 10 7A 00"], "PCM", "22194001").status == "unreadable"
        assert rep(["6C F1 10 7C 6D 50 00"], "PCM", "3C6D").data == [0x50]
        assert rep(["6C F1 10 7C 0A 50 00"], "PCM", "3C6D").status == "unreadable"

    def test_two_answers_to_one_read_are_unreadable(self):
        assert rep(["6C F1 10 62 19 40 7A 00"] * 2, "PCM", "22194001").status == "unreadable"

    def test_busy_then_answer(self):
        e = ScriptedElm({"22 194001": ["6C F1 10 7F 22 19 40 01 78 00"]}, more=["6C F1 10 62 19 40 7A 00"])
        with ml.ModuleLink(e, C2) as link:
            r = link.request("PCM", "22194001")
        assert r.status == "ok" and r.data == [0x7A]
