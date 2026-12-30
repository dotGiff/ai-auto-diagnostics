"""Ticket 13: make profiles on 29-bit CAN (ISO 15765-4 normal fixed addressing, 18DA<target>F1), guard first.

A made-up make on a made-up car: every address, name and byte here is invented. The fake car (tests/fake_car.py)
checks every write with the guard for this profile, so a test fails if the link sends anything the guard would refuse.
"""

import json
from dataclasses import replace

import pytest

from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import Elm
from autodiag.capture import discover, module_codes
from autodiag.capture import module_read as modcmd
from autodiag.makes import ford
from fake_car import FakeCar
from test_class2_link import c2_profile
from test_make_profile import FakeElm, dummy_profile

Bus, Module, Did, MakeProfile = guard.Bus, guard.Module, guard.Did, guard.MakeProfile


def mod29(name, target, bus="CAN", **kw):
    base = dict(request_id=f"18DA{target}F1", response_id=f"18DAF1{target}", confidence="reported", source="t")
    base.update(kw)
    return Module(name=name, bus=bus, **base)


def did(d, name="Test value", module="ENG", nbytes=2, **kw):
    return Did(did=d, name=name, module=module, nbytes=nbytes, unit="u", confidence="reported", source="t", **kw)


def profile29(protocol="7", **kw):
    base = dict(
        make="Test29",
        names=("Test29",),
        wmis=("ZZW",),
        buses=(Bus(name="CAN", protocol=protocol, default=True),),
        modules=(mod29("ENG", "10", presence_did="F187"), mod29("BODY", "4A", presence_did="F187")),
        dids=(
            did("ABCD"),
            did("ABCE", "Long block", module="BODY", nbytes=8),
            did("01", "Local", module="BODY", nbytes=1, service="21"),
        ),
        services=("21", "22", "1902", "3E00"),
        dtc_mask="0D",
    )
    base.update(kw)
    return MakeProfile(**base)


P29 = profile29()
SETUP = ["ATDPN", "ATH1", "ATCP 18"]
AIM_ENG = ["ATSH DA 10 F1", "ATCRA 18 DA F1 10"]
AIM_BODY = ["ATSH DA 4A F1", "ATCRA 18 DA F1 4A"]
RESTORE = ["ATCRA", "ATTP 7", "ATCP 18", "ATSH DB 33 F1", "ATH0"]
LONG = "62 AB CE 01 02 03 04 05 06 07 08"
CAR = {
    "protocol": "7",
    "replies": {"0100": {"10": "41 00 BE 3E B8 11"}},
    "modules": {
        "18DA10F1": {
            "22ABCD": "62 AB CD 00 05",
            "22F187": "62 F1 87 41 42 43",
            "19020D": "59 02 FF 01 23 45 09 41 56 00 08 C1 00 87 08",
        },
        "18DA4AF1": {
            "22ABCE": LONG,
            "2101": ["7F 21 78", "61 01 07"],
            "22F187": "7F 22 31",
            "19020D": "59 02 FF",
        },
    },
}


def elm_for(car=CAR, profile=P29):
    fake = FakeCar(car, profile)
    return Elm(fake, fake.port, 38400), fake


# ------------------------------------------------------------------------------------------------ guard
class TestGuard:
    @pytest.mark.parametrize(
        "cmd",
        SETUP + AIM_ENG + AIM_BODY + RESTORE + ["ATH1"],
    )
    def test_link_commands_allowed(self, cmd):
        assert guard.link_blocked(cmd, P29) is None

    @pytest.mark.parametrize(
        "cmd",
        [
            "ATSH DA 11 F1",  # not in the table
            "ATSH DA 33 F1",
            "ATSH DA FE F1",
            "ATSH DA FF F1",
            "ATSH DB 10 F1",  # functional form with a module target
            "ATSH DB FE F1",
            "ATSH DB 33 F2",
            "ATSH DA 10 F2",  # another tester
            "ATSH DA F1 10",  # source and target swapped
            "ATSH DC 10 F1",
            "ATSH 18 DA 10 F1",  # not the form the link sends
            "ATSH 18DA10F1",
            "ATSH DA10F1",
            "ATSH da 10 f1",
            "ATCP 10",
            "ATCP 1C",
            "ATCP 00",
            "ATCP18",
            "ATCRA 18 DA F1 11",
            "ATCRA 18 DA 10 F1",
            "ATCRA 18 DB 33 F1",
            "ATCRA 14 DA F1 10",
            "ATCRA 18DAF110",
            "ATCRA 18 DA F1 XX",
            "ATSH DA 10 F1\r04",
            "ATSH DA 10 F1 04",
        ],
    )
    def test_any_other_29_bit_header_or_filter_refused(self, cmd):
        assert guard.link_blocked(cmd, P29)

    @pytest.mark.parametrize(
        "cmd",
        ["ATSH 7DF", "ATSH 7E0", "ATSH 0F1", "ATCRA 7E8", "ATTP 6", "ATTP 8", "ATTP 9", "STP 33", "STP 53", "STPR"]
        + ["ATCF 7E8", "ATCM 7F8"]
        + ["ATSH 68 6A F1", "ATSH 6C 10 F1", "ATSH 6C FE F1", "ATSR F1", "ATAR", "ATAL", "ATNL"],
    )
    def test_11_bit_and_class2_commands_refused_on_a_29_bit_profile(self, cmd):
        assert guard.link_blocked(cmd, P29)
        assert guard.probe_link_blocked(cmd, P29)

    @pytest.mark.parametrize("cmd", ["ATCP 18", *AIM_ENG, "ATSH DB 33 F1"])
    @pytest.mark.parametrize("profile", [ford.PROFILE, dummy_profile(), c2_profile(), None])
    def test_29_bit_commands_refused_everywhere_else(self, cmd, profile):
        assert guard.link_blocked(cmd, profile)
        assert guard.probe_link_blocked(cmd, profile)
        assert guard.blocked(cmd)  # `autodiag raw` and every generic read

    def test_requests_same_rules_as_11_bit(self):
        ok = [("18DA10F1", "22 ABCD"), ("18DA4AF1", "21 01"), ("18DA4AF1", "19 02 0D"), ("18DA10F1", "3E 00")]
        for rid, req in ok:
            assert guard.module_blocked(P29, "CAN", rid, req) is None, req
        refused = [
            ("18DA11F1", "22 ABCD"),
            ("18DB33F1", "3E 00"),
            ("18DAFFF1", "3E 00"),
            ("DA10F1", "22 ABCD"),
            ("7E0", "22 ABCD"),
            ("18DA10F1", "22 ABCE"),  # BODY's
            ("18DA10F1", "2E ABCD 00"),
            ("18DA10F1", "10 03"),
            ("18DA10F1", "31 01 0203"),
            ("18DA10F1", "14 FFFFFF"),
            ("18DA10F1", "04"),
        ]
        for rid, req in refused:
            assert guard.module_blocked(P29, "CAN", rid, req), (rid, req)

    def test_headers(self):
        assert guard.module_header(P29, "18DA10F1") == "DA10F1"
        assert guard.default_header(P29) == "DB 33 F1"
        assert guard.default_header(ford.PROFILE) == guard.default_header(None) == "7DF"
        assert guard.module_header(ford.PROFILE, "7E0") == "7E0"


class TestValidate:
    @pytest.mark.parametrize("protocol", ["7", "9"])
    def test_both_29_bit_speeds_load(self, protocol):
        assert guard.validate(profile29(protocol)).can29

    def test_existing_profiles_are_not_29_bit(self):
        assert not ford.PROFILE.can29 and not c2_profile().can29

    @pytest.mark.parametrize(
        "req,resp",
        [
            ("18DB33F1", "18DAF133"),
            ("18DA33F1", "18DAF133"),  # the functional OBD address
            ("18DAFEF1", "18DAF1FE"),
            ("18DAFFF1", "18DAF1FF"),
            ("18DAF1F1", "18DAF1F1"),
            ("18DAF0F1", "18DAF1F0"),
            ("18DA10F2", "18DAF210"),
            ("14DA10F1", "14DAF110"),
            ("18DA10F1", "18DAF111"),  # another module's reply
            ("18DA10F1", "18DA10F1"),
            ("18da10f1", "18daf110"),
            ("18 DA 10 F1", "18 DA F1 10"),
            ("DA10F1", "DAF110"),
            ("10", "10"),
            ("18DA10F1\n", "18DAF110"),
            ("", ""),
            ("0000012B", "0000013B"),
        ],
    )
    def test_only_the_exact_form(self, req, resp):
        with pytest.raises(guard.ProfileError, match="29-bit"):
            guard.validate(profile29(modules=(mod29("ENG", "10", request_id=req, response_id=resp),), dids=()))

    def test_mixed_widths_refused(self):
        eleven = Module(name="ENG", request_id="7E0", response_id="7E8", bus="CAN", confidence="r", source="t")
        with pytest.raises(guard.ProfileError, match="29-bit"):  # an 11-bit module on a 29-bit bus
            guard.validate(profile29(modules=(eleven, mod29("BODY", "4A")), dids=()))
        with pytest.raises(guard.ProfileError, match="11-bit"):  # a 29-bit module on an 11-bit bus
            guard.validate(profile29("6", modules=(eleven, mod29("BODY", "4A")), dids=()))
        with pytest.raises(guard.ProfileError, match="11-bit"):
            guard.validate(profile29("6"))

    def test_no_bus_switch(self):
        ms = Bus(name="MS", protocol="", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33"))
        with pytest.raises(guard.ProfileError, match="bus MS"):
            guard.validate(profile29(buses=(Bus(name="CAN", protocol="7", default=True), ms)))

    def test_an_extra_bus_cant_be_29_bit(self):
        ms = Bus(name="MS", protocol="7", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33"))
        p = dummy_profile(buses=(Bus(name="BUS-A", protocol="6", default=True), ms))
        with pytest.raises(guard.ProfileError, match="bus MS.*29-bit"):
            guard.validate(p)

    def test_duplicates_refused(self):
        with pytest.raises(guard.ProfileError, match="twice"):
            guard.validate(profile29(modules=(mod29("ENG", "10"), mod29("BODY", "10")), dids=()))
        with pytest.raises(guard.ProfileError, match="twice"):
            guard.validate(profile29(modules=(mod29("ENG", "10"), mod29("ENG", "4A")), dids=()))

    def test_log_dids_not_supported_yet(self):
        p = profile29(dids=(did("ABCD", column="test_x"),), log_dids=("ABCD",))
        with pytest.raises(guard.ProfileError, match="29-bit"):
            guard.validate(p)


# ------------------------------------------------------------------------------------------------ session
class TestSession:
    def test_request_needs_that_modules_header(self):
        elm, fake = elm_for()
        with pytest.raises(guard.Refused):
            elm.link_request(P29, "CAN", "18DA10F1", "22 ABCD")
        elm.link_cmd("ATSH DA 4A F1", P29)
        assert elm.header == "DA4AF1"
        with pytest.raises(guard.Refused):
            elm.link_request(P29, "CAN", "18DA10F1", "22 ABCD")
        assert fake.written == ["ATSH DA 4A F1"]

    def test_header_not_confirmed(self):
        elm, fake = elm_for()
        fake.answer = lambda c: ["?"]
        elm.link_cmd("ATSH DA 10 F1", P29)
        assert elm.header is None
        with pytest.raises(guard.Refused):
            elm.link_request(P29, "CAN", "18DA10F1", "22 ABCD")

    def test_generic_commands_still_cant_set_a_header(self):
        elm, fake = elm_for()
        for c in ("ATSH DA 10 F1", "ATCP 18", "ATCRA 18 DA F1 10"):
            with pytest.raises(guard.Refused):
                elm.cmd(c)
        assert fake.written == []


# ------------------------------------------------------------------------------------------------ link
class TestLink:
    def test_exact_sequence_and_restore(self):
        elm, fake = elm_for()
        with ml.ModuleLink(elm, P29) as link:
            assert link.request("ENG", "22 ABCD").data == [0x00, 0x05]
            assert link.request("ENG", "3E 00").status == "no_answer"
            assert link.request("BODY", "22 ABCE").data == [1, 2, 3, 4, 5, 6, 7, 8]  # multi-frame
            rep = link.request("BODY", "21 01")  # busy, then the answer
            assert (rep.status, rep.data) == ("ok", [7])
        assert fake.written == (SETUP + AIM_ENG + ["22 ABCD", "3E 00"] + AIM_BODY + ["22 ABCE", "21 01"] + RESTORE)
        assert link.restored and fake.target is None and fake.filter is None and not fake.headers
        assert elm.header == "DB33F1"

    def test_250k(self):
        p = profile29("9")
        elm, fake = elm_for({**CAR, "protocol": "9"}, p)
        with ml.ModuleLink(elm, p) as link:
            assert link.request("ENG", "22 ABCD").status == "ok"
        assert fake.written == SETUP + AIM_ENG + ["22 ABCD"] + [c.replace("ATTP 7", "ATTP 9") for c in RESTORE]

    def test_generic_reads_work_again_after(self):
        elm, _ = elm_for()
        with ml.ModuleLink(elm, P29) as link:
            link.request("BODY", "22 ABCE")
        assert any("41 00" in ln for ln in elm.cmd("0100"))

    @pytest.mark.parametrize("dpn", ["6", "A6", "9", "A9", "2", "A", "", "?", "7 6"])
    def test_wrong_protocol_nothing_asked(self, dpn):
        """On an 11-bit bus the adapter would keep only the last 11 bits of the header: another CAN ID."""
        e = FakeElm({"ATDPN": [dpn]})
        link = ml.ModuleLink(e, P29)
        with pytest.raises(ml.LinkError, match="nothing was asked"):
            with link:
                link.request("ENG", "22 ABCD")
        assert e.sent == ["ATDPN", "ATH0"] and link.restored

    @pytest.mark.parametrize("step", ["ATH1", "ATCP 18", *AIM_ENG])
    def test_a_refused_setup_step_asks_nothing_and_restores(self, step):
        e = FakeElm({"ATDPN": ["A7"], step: ["?"]})
        with pytest.raises(ml.LinkError, match="nothing was asked"):
            with ml.ModuleLink(e, P29) as link:
                link.request("ENG", "22 ABCD")
        assert "22 ABCD" not in e.sent and e.sent[-5:] == RESTORE

    def test_lost_and_failed_restore_is_said_and_retried(self):
        e = FakeElm({"ATDPN": ["A7"], "ATSH DB 33 F1": ["?"]})
        link = ml.ModuleLink(e, P29)
        with link:
            link.request("ENG", "22 ABCD")
        assert link.restored is False and "ATSH DB 33 F1" in link.restore_problems[0]
        assert e.header == "DA10F1"  # the session still knows where the header points
        e.replies.pop("ATSH DB 33 F1")
        e.sent.clear()
        assert link.restore() and e.sent == RESTORE

    def test_ctrl_c_restores(self):
        e = FakeElm({"ATDPN": ["A7"], "22 ABCD": KeyboardInterrupt})
        link = ml.ModuleLink(e, P29)
        with pytest.raises(KeyboardInterrupt):
            with link:
                link.request("ENG", "22 ABCD")
        assert e.sent == SETUP + AIM_ENG + ["22 ABCD"] + RESTORE and link.restored

    def test_reused_after_restore_checks_the_protocol_again(self):
        elm, fake = elm_for()
        link = ml.ModuleLink(elm, P29)
        for _ in range(2):
            assert link.request("ENG", "22 ABCD").status == "ok"
            link.restore()
        assert fake.written == (SETUP + AIM_ENG + ["22 ABCD"] + RESTORE) * 2

    def test_no_every_node_probe(self):
        e = FakeElm({"ATDPN": ["A7"]})
        with pytest.raises(guard.Refused):
            ml.ModuleLink(e, P29).probe("FE", "3F")
        assert e.sent == []

    @pytest.mark.parametrize(
        "lines,status",
        [
            (["18 DA F1 10 05 62 AB CD 00 05"], "ok"),
            (["18 DA F1 10 05 62 AB CD 00 05 AA AA"], "ok"),
            (["18 DA F1 4A 05 62 AB CD 00 05"], "no_answer"),  # another module
            (["7E8 05 62 AB CD 00 05"], "no_answer"),
            (["NO DATA"], "no_answer"),
            (["18 DA F1 10 03 7F 22 31"], "not_supported"),
            (["18 DA F1 10 03 7F 22 11"], "service_not_supported"),
            (["18 DA F1 10 03 7F 22 22"], "refused"),
            (["18 DA F1 10 05 62 AB CE 00 05"], "unreadable"),  # another identifier
            (["18 DA F1 10 05 62 AB"], "unreadable"),
            (["18 DA F1 10 05"], "unreadable"),  # cut too short to parse: still this module's answer
            (["18 DA F1 10"], "unreadable"),
            (["18 DA F1 10 05 62 AB <RX ERROR"], "unreadable"),
            (["18 DA F1 10 10 0B 62 AB CD 01 02 03"], "unreadable"),  # the rest never came
            (["18 DA F1 10 10 0B 62 AB CD 01 02 03", "18 DA F1 10 22 04 05 06 07 08"], "unreadable"),
        ],
    )
    def test_classify(self, lines, status):
        assert ml.classify(lines, P29.module("ENG"), "22 ABCD").status == status


# ------------------------------------------------------------------------------------------------ commands
class TestModuleRead:
    def read(self, tmp_path, car=CAR, profile=P29):
        elm, fake = elm_for(car, profile)
        _, js = modcmd.run(
            elm, profile, tmp_path, "read", dids=["ABCD", "ABCE", "01"], today="2026-01-01", stamp="2026-01-01_0000"
        )
        return json.loads(js.read_text()), fake

    def test_read_and_saved(self, tmp_path, capsys):
        _, fake = self.read(tmp_path)
        sup = json.loads((tmp_path / ml.SUPPORT_FILE).read_text())["modules"]
        assert sup["BODY"]["request_id"] == "18DA4AF1" and sup["BODY"]["dids"]["01"]["status"] == "supported"
        assert fake.written[-5:] == RESTORE
        out = capsys.readouterr().out
        assert "header DB 33 F1" in out and "7DF" not in out

    @pytest.mark.parametrize("protocol", ["6", "9"])
    def test_wrong_protocol_named(self, tmp_path, protocol):
        with pytest.raises(SystemExit, match="29-bit.*reports ATDPN A" + protocol):
            self.read(tmp_path, {**CAR, "protocol": protocol})

    def test_11_bit_profile_on_a_29_bit_car(self, tmp_path):
        with pytest.raises(SystemExit, match="11-bit.*reports ATDPN A7"):
            elm, _ = elm_for(CAR, dummy_profile())
            modcmd.run(elm, dummy_profile(), tmp_path, "read", dids=["ABCD"])


class TestModuleCodes:
    def test_codes_multi_frame_and_none(self, tmp_path):
        elm, fake = elm_for()
        res = module_codes.read_all(elm, P29, tmp_path)
        assert res["restored"] and not res["error"]
        eng, body = res["modules"]["ENG"], res["modules"]["BODY"]
        assert [c["dtc"] for c in eng["codes"]] == ["P0123", "C0156", "U0100"]
        assert body["result"] == "no_codes" and body["codes"] == []
        assert fake.written == (["ATDPN"] + SETUP + AIM_ENG + ["19 020D"] + AIM_BODY + ["19 020D"] + RESTORE)

    @pytest.mark.parametrize(
        "reply,result",
        [("7F 19 11", "unsupported"), ("7F 19 22", "refused"), (None, "no_answer"), ("59 04 FF", "unreadable")],
    )
    def test_never_a_false_no_codes(self, tmp_path, reply, result):
        mods = {"18DA10F1": {"19020D": reply}, "18DA4AF1": {}}
        elm, _ = elm_for({**CAR, "modules": mods})
        assert module_codes.read_all(elm, P29, tmp_path)["modules"]["ENG"]["result"] == result

    @pytest.mark.parametrize("protocol", ["6", "9"])
    def test_wrong_protocol_nothing_asked(self, tmp_path, protocol):
        elm, fake = elm_for({**CAR, "protocol": protocol})
        res = module_codes.read_all(elm, P29, tmp_path)
        assert "29-bit" in res["error"] and fake.written == ["ATDPN", "ATH0"]


class TestDiscover:
    def test_modules_found(self, tmp_path, capsys):
        elm, fake = elm_for()
        discover.run(elm, P29, tmp_path, today="2026-01-01", stamp="2026-01-01_0000")
        inv = discover.load_inventory(tmp_path)
        assert set(inv["modules"]) == {"ENG", "BODY"}
        assert fake.written[-5:] == RESTORE
        out = capsys.readouterr().out
        assert "header DB 33 F1" in out and "7DF" not in out

    def test_wrong_protocol_named(self, tmp_path, capsys):
        elm, _ = elm_for({**CAR, "protocol": "6", "replies": {"0100": {"7E8": "41 00 BE 3E B8 11"}}})
        with pytest.raises(SystemExit, match="29-bit"):
            discover.run(elm, P29, tmp_path)
        out = capsys.readouterr().out
        assert "header DB 33 F1" in out and "7DF" not in out


# ------------------------------------------------------------------------------------------------ 11-bit unchanged
class TestElevenBitWireUnchanged:
    """The bytes the shipped Ford profile puts on the wire, pinned: no ATDPN check, no ATCP, three-digit IDs. (Class 2:
    tests/test_class2_link.py; the bus switch: tests/test_ms_can.py.)"""

    def test_ford_link(self):
        p = ford.PROFILE
        m = next(x for x in p.modules if x.bus == p.default_bus().name)
        req = guard.dtc_request(p)
        fake = FakeCar({"protocol": "6", "replies": {}, "modules": {m.request_id: {req: "59 02 FF"}}}, p)
        with ml.ModuleLink(Elm(fake, fake.port, 38400), p) as link:
            assert link.request(m, req).status == "ok"
        assert fake.written == [
            "ATH1",
            f"ATSH {m.request_id}",
            f"ATCRA {m.response_id}",
            f"{req[:2]} {req[2:]}",
            "ATCRA",
            "ATTP 6",
            "ATSH 7DF",
            "ATH0",
        ]

    def test_restore_text(self, tmp_path, capsys):
        p = replace(dummy_profile(), dtc_mask="")
        car = {"protocol": "6", "replies": {"0100": {"7E8": "41 00 BE 3E B8 11"}}, "modules": {}}
        elm, _ = elm_for(car, p)
        modcmd.run(elm, p, tmp_path, "read", dids=["ABCD"], today="2026-01-01", stamp="2026-01-01_0000")
        assert "Adapter restored (receive filter reset and re-armed, header 7DF, headers off)." in (
            capsys.readouterr().out
        )
