"""The read-only guard (adapter/guard.py).

Ported from the old repo: `tests/test_obd_tool.py` RawGuardAllowList (#38) and `tests/test_make_profile.py`
CoreBlocklist, Guard, RawUnchanged and the validate() cases of ReviewRound1-3 (#78). Changes: imports and names
(`obd_tool.blocked` -> `guard.blocked`, `mp.guard` -> `guard.module_blocked`, `ModuleLink._send` ->
`Elm.link_cmd(c, profile)`, with requests now sent by `Elm.link_request`), and FORD is a test profile with
the same PCM IDs, DIDs, services and buses (the real Ford profile moves in slice 4). The rest is new for slice 3:
a make profile can't add a mode, the guard's lists can't be changed at run time, every write the session makes is
checked, and clearing codes needs a permit and the session's own readings.
"""

import dataclasses
import inspect
import itertools
import json
import re

import pytest

from autodiag.adapter import guard
from autodiag.adapter.session import Elm
from autodiag.cli import main
from autodiag.contract import ExitCode, GuardRefusal
from fake_adapter import FakeSerial

Bus, Module, Did, MakeProfile = guard.Bus, guard.Module, guard.Did, guard.MakeProfile

FORD = guard.validate(
    MakeProfile(
        make="Ford",
        names=("Ford",),
        wmis=("3FA",),
        buses=(
            Bus(name="HS-CAN", protocol="6", default=True),
            Bus(name="MS-CAN", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33")),
        ),
        modules=(
            Module(name="PCM", request_id="7E0", response_id="7E8", bus="HS-CAN", confidence="seen", source="test"),
            Module(name="BCM", request_id="726", response_id="72E", bus="MS-CAN", confidence="reported", source="t"),
        ),
        dids=(
            Did(did="1E1C", name="Trans fluid temp", module="PCM", nbytes=2, unit="C", confidence="seen", source="t"),
            Did(did="0382", name="Misfire count", module="PCM", nbytes=2, unit="", confidence="seen", source="t"),
        ),
        services=("22", "1901", "1902", "3E00"),
        dtc_mask="8F",
    )
)


def dummy_profile(services=("22",), buses=None, **kw):
    buses = buses or (Bus(name="BUS-A", protocol="6", default=True),)
    return MakeProfile(
        make="Dummy",
        names=("Dummy",),
        wmis=("ZZZ",),
        buses=buses,
        modules=(
            Module(name="ENG", request_id="701", response_id="709", bus="BUS-A", confidence="reported", source="test"),
        ),
        dids=(
            Did(
                did="ABCD",
                name="Test value",
                module="ENG",
                nbytes=2,
                unit="u",
                div=2,
                signed=True,
                confidence="reported",
                source="from a test",
            ),
        ),
        services=tuple(services),
        **kw,
    )


def replace(p, **kw):
    return dataclasses.replace(p, **kw)


# ------------------------------------------------------------------------------------------- old: raw allow-list
class TestRawGuardAllowList:
    """#38: `raw` is an allow-list. Before the fix every AT/ST command passed and only some modes were refused."""

    @pytest.mark.parametrize(
        "c", ["ATCAF0", "STPX D:04", "STPX H:7E0, D:2E F1 90 00", "STPXR", "85 02", "3001", "2C01", "ATCAF0 0104"]
    )
    def test_issue_bypasses_refused(self, c):
        assert guard.blocked(c) is not None

    @pytest.mark.parametrize(
        "c",
        ["04", "0 4", "14FFFFFF", "2E F1 90 00", "2F", "31 01", "10 03", "11 01", "27 01", "22 F1 90",
         "08 01", "3B", "3D", "ATWM 81 13 F1 3E", "ATSD 00", "ATPP 0C SV 23", "ATFC SD 30", "ATMA",
         "ATBRD 23", "STSBR 2000000", "STM", "ATCEA 10", "ZZ", "01XY", "0", "", "ATSH 3B3",
         "ATSH 7E0", "ATSH 18DA10F1", "AT SH 7DF"],
    )  # fmt: skip
    def test_writes_and_unknowns_refused(self, c):
        assert guard.blocked(c) is not None

    @pytest.mark.parametrize(
        "c",
        ["0100", "01 0C 0D", "010C1", "0201 00", "03", "0501", "0600", "07", "0902", "0A", "ATI",
         "ATRV", "ATDP", "ATDPN", "ATH1", "ATH0", "ATS1", "ATE0", "ATZ", "ATSP0", "ATSP6", "ATCAF1",
         "STI", "STDI", "STSN", "ati"],
    )  # fmt: skip
    def test_read_modes_and_info_commands_pass(self, c):
        assert guard.blocked(c) is None

    def test_embedded_newline_cannot_smuggle_a_second_command(self):
        assert guard.normalize("0100\r04") == "010004"  # sent as one mode-01 request
        assert guard.blocked("ATI\r04") is not None

    def test_refused_before_the_adapter_opens(self, data_home, monkeypatch, capsys):
        import autodiag.commands.raw as raw

        def opened(*a, **k):
            raise AssertionError("port opened")

        monkeypatch.setattr(raw, "open_adapter", opened)
        assert main(["raw", "0100", "ATCAF0", "0104", "--json"]) == ExitCode.GUARD
        cause = json.loads(capsys.readouterr().out)["cause"]
        assert "ATCAF0" in cause and "'0100'" not in cause


class TestRawUnchanged:
    @pytest.mark.parametrize(
        "c", ["ATSH 7E0", "ATSH7E0", "22 1E1C", "221E1C", "19 02 8F", "1902", "3E00", "ATCRA 7E8", "STP 53"]
    )
    def test_raw_still_refuses_headers_mode22_and_uds(self, c):
        assert guard.blocked(c) is not None


# ------------------------------------------------------------------------------------------- old: make profile core
class TestCoreBlocklist:
    @pytest.mark.parametrize("svc", ["04", "10", "11", "14", "27", "2E", "2F", "1003", "2701", "31 01"])
    def test_profile_enabling_a_blocked_service_is_refused(self, svc):
        with pytest.raises(guard.ProfileError) as cm:
            guard.validate(dummy_profile(services=("22", svc)))
        assert "core" in str(cm.value)
        with pytest.raises(guard.ProfileError):
            guard.validate(dummy_profile(services=(svc,)))

    @pytest.mark.parametrize("svc", ["1904", "3E80", "09", "01", "23"])
    def test_profile_cannot_name_an_unknown_service(self, svc):
        with pytest.raises(guard.ProfileError):
            guard.validate(dummy_profile(services=(svc,)))

    def test_bus_switch_commands_are_core_allow_listed(self):
        good = Bus(name="BUS-B", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33"))
        guard.validate(dummy_profile(buses=(Bus(name="BUS-A", protocol="6", default=True), good)))
        for cmd in ["STP 51", "STP 52", "STPX H:7E0", "ATSH 7E0", "ATCAF0", "STMA", "ATMA"]:
            bad = Bus(name="BUS-B", protocol="6", enter=(cmd,), leave=("STP 33",))
            with pytest.raises(guard.ProfileError):
                guard.validate(dummy_profile(buses=(Bus(name="BUS-A", protocol="6", default=True), bad)))

    def test_the_test_profiles_validate(self):
        assert guard.validate(FORD) is FORD
        assert guard.validate(dummy_profile()).make == "Dummy"


class TestModuleGuard:
    REFUSED = ["04", "08", "10", "11", "14", "27", "28", "2C", "2E", "2F", "31", "34", "35", "36", "37", "3B",
               "3D", "85"]  # fmt: skip

    @pytest.mark.parametrize("req", ["22 1E1C", "221E1C", "22 03 82", "19 02 8F", "19 01 8F", "3E 00"])
    def test_allowed_reads(self, req):
        assert guard.module_blocked(FORD, "HS-CAN", "7E0", req) is None

    @pytest.mark.parametrize("sid", REFUSED)
    def test_every_blocked_service_refused(self, sid):
        for req in (sid, sid + "01", sid + " 1E 1C 00"):
            why = guard.module_blocked(FORD, "HS-CAN", "7E0", req)
            assert why is not None
            assert sid in why

    @pytest.mark.parametrize("req", ["23 00 10 00 04", "1904 01", "3E 80", "09 02", "01 0C", "03", "A0", "22", "19",
                                     "19 02"])  # fmt: skip
    def test_not_named_services_refused(self, req):
        assert guard.module_blocked(FORD, "HS-CAN", "7E0", req) is not None

    @pytest.mark.parametrize("rid", ["7DF", "7E1", "726", "000", "7E8", "18DA10F1", "", "7G0"])
    def test_unknown_request_ids_refused(self, rid):
        assert guard.module_blocked(FORD, "HS-CAN", rid, "22 1E1C") is not None

    def test_wrong_bus_refused(self):
        assert guard.module_blocked(FORD, "MS-CAN", "7E0", "22 1E1C") is not None

    def test_two_dids_in_one_request_refused(self):
        why = guard.module_blocked(FORD, "HS-CAN", "7E0", "22 1E1C 0382")
        assert "one DID" in why

    def test_did_not_in_profile_refused(self):
        assert guard.module_blocked(FORD, "HS-CAN", "7E0", "22 F190") is not None

    @pytest.mark.parametrize(
        "req",
        ["ATSH 7E0", "ATSH7E0", "ATCAF0", "STPX H:7E0, D:22 1E 1C", "STPX D:04", "atsh 7e0", "ATCRA", "STP 53",
         "22 1E1C\rATCAF0"],
    )  # fmt: skip
    def test_adapter_commands_typed_by_the_user_refused(self, req):
        assert guard.module_blocked(FORD, "HS-CAN", "7E0", req) is not None

    def test_no_profile_refuses_everything(self):
        assert guard.module_blocked(None, "HS-CAN", "7E0", "22 1E1C") is not None


def module_ids(*pairs):
    """A dummy profile whose modules have these (request, response) IDs."""
    return replace(
        dummy_profile(),
        modules=tuple(
            Module(name=f"M{i}", request_id=q, response_id=r, bus="BUS-A", confidence="r", source="t")
            for i, (q, r) in enumerate(pairs)
        ),
        dids=(replace(dummy_profile().dids[0], module="M0"),),
    )


def bus_profile(enter="STP 53", leave="STP 33", **bus_kw):
    kw = dict(enter=(enter,), leave=(leave,), confirm=("STPR", "33"))
    kw.update(bus_kw)
    return replace(
        dummy_profile(),
        buses=(Bus(name="BUS-A", protocol="6", default=True), Bus(name="BUS-B", protocol="6", **kw)),
        modules=(
            Module(name="BODY", request_id="726", response_id="72E", bus="BUS-B", confidence="reported", source="t"),
        ),
        dids=(Did(did="ABCD", name="x", module="BODY", nbytes=1, unit="", confidence="reported", source="t"),),
    )


class TestValidateReviews:
    """#78 review rounds 1-3: core limits module IDs and names, bus commands are canonical, response = request + 8,
    a non-default bus must leave to the default bus and confirm it."""

    def test_core_limits_module_ids(self):
        bad = [("3B3", "3BB"),            # a normal network message ID
               ("7E8", "7E0"), ("7EF", "7F7"),  # OBD response IDs as requests
               ("7DF", "7E8"),            # functional broadcast
               ("7F8", "7FF"),            # above the request range
               ("6FF", "707"),            # below it
               ("7E0", "7E0"),            # request == response
               ("7E0", "7DF"),            # response = broadcast
               ("7E0", "6F8"),            # response outside 700-7FF
               ("7e0", "7e8")]  # not upper-case hex  # fmt: skip
        for q, r in bad:
            with pytest.raises(guard.ProfileError):
                guard.validate(module_ids((q, r)))
        with pytest.raises(guard.ProfileError):  # one module's request is another's response
            guard.validate(module_ids(("720", "728"), ("728", "730")))
        guard.validate(module_ids(("7E0", "7E8"), ("720", "728"), ("7D0", "7D8"), ("701", "709")))

    def test_duplicate_module_names_refused(self):
        p = replace(
            dummy_profile(),
            modules=(
                Module(name="ENG", request_id="701", response_id="709", bus="BUS-A", confidence="r", source="t"),
                Module(name="ENG", request_id="702", response_id="70A", bus="BUS-A", confidence="r", source="t"),
            ),
        )
        with pytest.raises(guard.ProfileError) as cm:
            guard.validate(p)
        assert "ENG" in str(cm.value)

    def test_control_characters_in_bus_commands_refused(self):
        for cmd in ["STP\r53", "STP\n53", "STP 53\r", "STP\t53", "STP  53", "stp 53", "STP53", " STP 53"]:
            for where in ("enter", "leave"):
                with pytest.raises(guard.ProfileError):
                    guard.validate(bus_profile(**{where: cmd}))
        with pytest.raises(guard.ProfileError):
            guard.validate(bus_profile(confirm=("STPR\r", "33")))

    def test_response_is_request_plus_8(self):
        for q, r in (("7A0", "700"), ("7A0", "7C0"), ("7E0", "7E9"), ("700", "6F8")):
            with pytest.raises(guard.ProfileError):
                guard.validate(module_ids((q, r)))
        guard.validate(module_ids(("7E0", "7E8"), ("720", "728"), ("7D0", "7D8")))

    def test_leave_must_return_to_the_default_bus(self):
        for kw in (dict(leave="STP 53", confirm=("STPR", "53")),  # stays on the other bus
                   dict(leave="STP 53"),
                   dict(confirm=()),                               # no confirm
                   dict(confirm=("STPR", "53")),                   # confirms the wrong bus
                   dict(confirm=("STP 33", "OK"))):  # fmt: skip
            with pytest.raises(guard.ProfileError):
                guard.validate(bus_profile(**kw))
        p = bus_profile()
        two_leave = replace(p, buses=(p.buses[0], replace(p.buses[1], leave=("STP 33", "STPR"))))
        with pytest.raises(guard.ProfileError):
            guard.validate(two_leave)
        guard.validate(bus_profile())

    def test_default_bus_needs_a_known_return_command(self):
        p = replace(
            bus_profile(),
            buses=(
                Bus(name="BUS-A", protocol="7", default=True),
                Bus(name="BUS-B", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33")),
            ),
        )
        with pytest.raises(guard.ProfileError):
            guard.validate(p)


class TestLinkSend:
    """#78 review round 2 (ModuleLink._send): the module link's writes are an allow-list too."""

    def test_send_refuses_control_characters(self):
        s = FakeSerial()
        e = Elm(s, "fake", 38400)
        for c in ["STP\r53", "ATH1\n", "22\x001E1C"]:
            with pytest.raises(guard.Refused):
                e.link_cmd(c, FORD)
        assert s.written == []

    def test_link_allow_list(self):
        for c in [
            "ATH1",
            "ATH0",
            "ATSH 7E0",
            "ATSH 726",
            "ATSH 7DF",
            "ATCRA 7E8",
            "ATCRA",
            "ATTP 6",
            "STP 33",
            "STP 53",
            "STPR",
        ]:
            assert guard.link_blocked(c, FORD) is None, c
        for c in ["ATCAF0", "STPX D:04", "STP 51", "STMA", "ATMA", "ATSH7E0", "ATSH 18DA10F1", "ATTP 1", "stp 53"]:
            assert guard.link_blocked(c, FORD) is not None, c

    def test_the_only_can_filter_is_the_engine_computers_reply_ids(self):
        """Ticket 50: 7E8 to 7EF, on an 11-bit profile only. ATCF / ATCM choose what the adapter listens to."""
        assert guard.OBD_FILTER == ("ATCF 7E8", "ATCM 7F8")
        for c in guard.OBD_FILTER:
            assert guard.link_blocked(c, FORD) is None, c
            assert guard.blocked(c) is not None, c  # never through `raw` or a generic read
            assert guard.link_blocked(c, None) is not None, c
        for c in [
            "ATCF 7E0", "ATCF 7DF", "ATCF 000", "ATCF 7E", "ATCF 7E80", "ATCF 7E8 ", "ATCF7E8", "atcf 7e8", "ATCF",
            "ATCF 18 DA F1 00", "ATCM 7FF", "ATCM 000", "ATCM 7F0", "ATCM7F8", "ATCM", "ATCM 1F FF FF 00",
            "ATCF 7E8\r04", "ATCM 7F8\r04", "ATCF 7E8|ATCM 7F8", "ATCFC0", "ATCFC1", "ATCAF0",
        ]:  # fmt: skip
            assert guard.link_blocked(c, FORD) is not None, c

    @pytest.mark.parametrize("c", ["04", "14", "1101", "2E 1E1C 00", "27 01", "31 01 FF00", "22 1E1C", "3E00"])
    def test_link_cmd_refuses_every_request(self, c):
        """Requests go through link_request and the module guard, never link_cmd."""
        s = FakeSerial()
        with pytest.raises(guard.Refused):
            Elm(s, "fake", 38400).link_cmd(c, FORD)
        assert s.written == []

    @pytest.mark.parametrize("c", ["ATSH 3B3", "ATSH 7E1", "ATCRA 7E0", "ATCRA 3BB"])
    def test_header_and_filter_must_name_a_profile_module(self, c):
        s = FakeSerial()
        with pytest.raises(guard.Refused):
            Elm(s, "fake", 38400).link_cmd(c, FORD)
        assert s.written == []

    def test_no_profile_no_link(self):
        s = FakeSerial()
        for c in ["ATH1", "ATSH 7E0", "STP 53"]:
            assert guard.link_blocked(c, None) is not None, c
            with pytest.raises(guard.Refused):
                Elm(s, "fake", 38400).link_cmd(c, None)
        assert s.written == []


class TestLinkRequest:
    def test_read_goes_to_the_module_the_header_names(self):
        s = FakeSerial({"22 1E1C": ["62 1E 1C 00 50"]})
        e = Elm(s, "fake", 38400)
        e.link_cmd("ATSH 7E0", FORD)
        assert e.link_request(FORD, "HS-CAN", "7E0", "22 1E1C") == ["62 1E 1C 00 50"]
        assert s.written == ["ATSH 7E0", "22 1E1C"]

    def test_refused_without_a_matching_header(self):
        s = FakeSerial()
        e = Elm(s, "fake", 38400)
        with pytest.raises(guard.Refused):
            e.link_request(FORD, "HS-CAN", "7E0", "22 1E1C")  # no ATSH yet
        e.link_cmd("ATSH 726", FORD)
        with pytest.raises(guard.Refused):
            e.link_request(FORD, "HS-CAN", "7E0", "22 1E1C")  # header points at the BCM
        assert s.written == ["ATSH 726"]

    def test_reset_clears_the_header(self):
        s = FakeSerial()
        e = Elm(s, "fake", 38400)
        e.link_cmd("ATSH 7E0", FORD)
        e.cmd("ATZ")
        with pytest.raises(guard.Refused):
            e.link_request(FORD, "HS-CAN", "7E0", "22 1E1C")
        assert s.written == ["ATSH 7E0", "ATZ"]

    @pytest.mark.parametrize("req", ["04", "2E 1E1C 00", "22 FFFF", "1101", "19 02 FF"])
    def test_module_guard_applies(self, req):
        s = FakeSerial()
        e = Elm(s, "fake", 38400)
        e.link_cmd("ATSH 7E0", FORD)
        with pytest.raises(guard.Refused):
            e.link_request(FORD, "HS-CAN", "7E0", req)
        assert s.written == ["ATSH 7E0"]

    def test_no_profile_no_request(self):
        s = FakeSerial()
        e = Elm(s, "fake", 38400)
        e.header = "7E0"
        with pytest.raises(guard.Refused):
            e.link_request(None, "HS-CAN", "7E0", "22 1E1C")
        assert s.written == []


# ------------------------------------------------------------------------------------------- new in slice 3
ALL_SERVICES = [f"{b:02X}" for b in range(256)]


class TestProfileCannotAddAMode:
    @pytest.mark.parametrize("mode", ALL_SERVICES)
    def test_any_service_outside_enableable_refused_at_load(self, mode):
        """No one-byte service can be enabled on its own, generic OBD modes included, except 22 (one DID)
        21 (one local identifier, ticket 13) and 13 (old trouble codes, ticket 13: only the exact request a
        module names, see test_module_svc13.py), the whole-service reads ENABLEABLE allows."""
        if mode in ("13", "21", "22"):
            guard.validate(dummy_profile(services=(mode,)))
            return
        with pytest.raises(guard.ProfileError):
            guard.validate(dummy_profile(services=(mode,)))

    @pytest.mark.parametrize("mode", sorted(guard.CORE_BLOCKED))
    def test_blocked_mode_with_any_sub_function_refused(self, mode):
        for sub in ("", "00", "01", "8F", "FF"):
            with pytest.raises(guard.ProfileError):
                guard.validate(dummy_profile(services=("22", mode + sub)))

    def test_valid_profile_leaves_generic_obd_unchanged(self):
        before = (set(guard.READ_MODES), guard.ADAPTER_RE.pattern)
        guard.validate(FORD)
        assert (set(guard.READ_MODES), guard.ADAPTER_RE.pattern) == before
        for c in ["22 1E1C", "19 02 8F", "3E00", "ATSH 7E0"]:
            assert guard.blocked(c) is not None

    def test_allow_lists_cannot_be_changed_at_run_time(self):
        with pytest.raises((TypeError, AttributeError)):
            guard.ENABLEABLE["04"] = 2
        with pytest.raises((TypeError, AttributeError)):
            guard.CORE_BLOCKED.pop("04")
        with pytest.raises((TypeError, AttributeError)):
            guard.READ_MODES.add("04")
        with pytest.raises(dataclasses.FrozenInstanceError):
            FORD.services = ("04",)

    def test_profile_reads_never_include_a_write_service(self):
        """Every request the module guard passes for FORD starts with a read service."""
        reads = ("22", "19", "3E")
        for sid, rest in itertools.product(ALL_SERVICES, ["", "00", "8F", "1E1C", "0382"]):
            req = sid + rest
            if guard.module_blocked(FORD, "HS-CAN", "7E0", req) is None:
                assert req.startswith(reads), req


class TestSessionWritesGoThroughTheGuard:
    def elm(self):
        s = FakeSerial()
        return Elm(s, "fake", 38400), s

    @pytest.mark.parametrize("c", ["04", "ATCAF0", "22 1E1C", "ATSH 7E0", "STPX D:04", "ATI\r04"])
    def test_cmd_refuses_unsent(self, c):
        e, s = self.elm()
        with pytest.raises(GuardRefusal):
            e.cmd(c)
        assert s.written == []

    def test_cmd_sends_the_normalized_command(self):
        e, s = self.elm()
        assert e.cmd("01 00") == ["41 00 BE 3F A8 13"]
        assert s.written == ["0100"]
        e.cmd("0100\r04")  # an embedded CR is removed: one mode-01 request, never a second command
        assert s.written == ["0100", "010004"]

    def test_no_write_path_outside_the_session(self):
        """Only adapter/session.py writes to a serial port in the package."""
        from pathlib import Path

        import autodiag

        src = Path(autodiag.__file__).parent
        pat = re.compile(
            r"serial\.Serial\(|open_serial\(|os\.write\(|\.s\.write\(|\.write\(\s*\(?[^)]*encode\(|\.write\(b['\"]"
        )
        writers = [p.relative_to(src).as_posix() for p in src.rglob("*.py") if pat.search(p.read_text("utf-8"))]
        assert sorted(writers) == ["adapter/session.py"]


class TestClearPermit:
    def args(self, **kw):
        a = dict(confirmed=True, ecu_answered=True, rpm=0.0, volts=12.4)
        a.update(kw)
        return a

    def test_all_checks_pass(self):
        permit = guard.clear_permit(**self.args())
        assert (permit.rpm, permit.volts) == (0.0, 12.4)

    def test_no_earlier_scan_is_needed(self):
        """Owner decision 2026-12-08: clear saves its own scan in the session, so no earlier scan is asked for."""
        assert "saved_scan" not in inspect.signature(guard.clear_permit).parameters
        guard.clear_precheck(True)  # nothing about scans

    @pytest.mark.parametrize(
        "kw, error",
        [
            (dict(confirmed=False), "clear_not_confirmed"),
            (dict(ecu_answered=False), "clear_no_ecu"),
            (dict(rpm=None), "clear_unconfirmed_engine_off"),
            (dict(volts=None), "clear_unconfirmed_engine_off"),
            (dict(rpm=750.0), "clear_engine_running"),
            (dict(volts=13.0), "clear_engine_running"),
            (dict(volts=14.2), "clear_engine_running"),
            (dict(volts=float("nan")), "clear_engine_running"),
            (dict(rpm=float("nan")), "clear_engine_running"),
            (dict(volts=0.0), "clear_bad_voltage"),
            (dict(volts=7.0), "clear_bad_voltage"),
            (dict(volts=8.99), "clear_bad_voltage"),
            (dict(volts=-0.1), "clear_bad_voltage"),
            (dict(volts=-12.4), "clear_bad_voltage"),
            (dict(volts=20.1), "clear_bad_voltage"),
            (dict(volts=124.0), "clear_bad_voltage"),
            (dict(volts=float("inf")), "clear_bad_voltage"),
        ],
    )
    def test_refused(self, kw, error):
        with pytest.raises(GuardRefusal) as cm:
            guard.clear_permit(**self.args(**kw))
        assert cm.value.error == error
        assert cm.value.exit_code == ExitCode.GUARD

    @pytest.mark.parametrize("volts", [9.0, 12.6, 12.99])
    def test_allowed_voltage_band(self, volts):
        permit = guard.clear_permit(**self.args(volts=volts))
        assert permit.volts == volts


CAR_OFF = {"0100": ["41 00 BE 3F A8 13"], "ATRV": ["12.4V"], "010C": ["41 0C 00 00"], "04": ["44"]}


class TestClearCodes:
    """Elm.clear_codes with a recording save step: the yes, the engine-off readings, the scan saved, then 04."""

    def run(self, replies, confirmed=True, save=None):
        s = FakeSerial(replies)
        saves = []  # what had been written to the adapter when the scan was saved

        def default_save(e):
            saves.append(list(s.written))
            return ("scan.md", "scan.json")

        e = Elm(s, "fake", 38400)
        return s, saves, lambda: e.clear_codes(confirmed, save or default_save, wait=0.2)

    def test_sends_04_only_after_its_readings_pass_and_the_scan_is_saved(self):
        s, saves, clear = self.run(CAR_OFF)
        permit, saved, reply = clear()
        assert reply == ["44"] and saved == ("scan.md", "scan.json")
        assert (permit.rpm, permit.volts) == (0.0, 12.4)
        readings = ["ATH0", "0100", "ATRV", "010C"]
        assert saves == [readings]  # the scan is saved after the first readings, before anything clears
        assert s.written == readings + readings + ["ATH1", "04"]  # read again right before 04

    @pytest.mark.parametrize(
        "change, error",
        [
            ({"010C": ["41 0C 0B B8"]}, "clear_engine_running"),  # 750 rpm
            ({"ATRV": ["14.1V"]}, "clear_engine_running"),
            ({"ATRV": ["?"]}, "clear_unconfirmed_engine_off"),
            ({"010C": ["NO DATA"]}, "clear_unconfirmed_engine_off"),
            ({"0100": ["UNABLE TO CONNECT"]}, "clear_no_ecu"),
        ],
    )
    def test_refused_readings_save_nothing_and_send_nothing_that_clears(self, change, error):
        s, saves, clear = self.run({**CAR_OFF, **change})
        with pytest.raises(GuardRefusal) as cm:
            clear()
        assert cm.value.error == error
        assert saves == []
        assert "04" not in s.written and "ATH1" not in s.written

    @pytest.mark.parametrize("failure", [OSError("disk full"), FileExistsError("scan_x.json"), None])
    def test_a_scan_that_is_not_saved_means_no_04(self, failure):
        def save(e):
            if failure is not None:
                raise failure
            return None  # the ECU stopped answering during the scan: nothing saved

        s, _, clear = self.run(CAR_OFF, save=save)
        with pytest.raises(GuardRefusal) as cm:
            clear()
        assert cm.value.error == "clear_scan_not_saved"
        assert cm.value.exit_code == ExitCode.GUARD
        assert "nothing was cleared" in cm.value.cause.lower() and cm.value.fix
        assert "04" not in s.written

    def test_ctrl_c_during_the_scan_is_not_swallowed(self):
        def save(e):
            raise KeyboardInterrupt

        s, _, clear = self.run(CAR_OFF, save=save)
        with pytest.raises(KeyboardInterrupt):
            clear()
        assert "04" not in s.written

    def test_engine_started_during_the_scan_refuses(self):
        s = FakeSerial(CAR_OFF)

        def save(e):
            s.replies["010C"] = ["41 0C 0B B8"]  # 750 rpm by the time the scan is done
            return ("scan.md", "scan.json")

        with pytest.raises(GuardRefusal) as cm:
            Elm(s, "fake", 38400).clear_codes(True, save, wait=0.2)
        assert cm.value.error == "clear_engine_running"
        assert "04" not in s.written

    def test_refuses_while_a_module_header_is_set(self):
        s, saves, clear = self.run(CAR_OFF)
        e = Elm(s, "fake", 38400)
        e.header = "7E0"
        with pytest.raises(GuardRefusal) as cm:
            e.clear_codes(True, lambda e: ("scan.md", "scan.json"), wait=0.2)
        assert cm.value.error == "clear_header_set" and s.written == []

    @pytest.mark.parametrize("atrv", ["-1.0V", "0.0V", "7.0V", "8.9V", "25.3V", "124V"])
    def test_out_of_range_voltage_reading_refuses(self, atrv):
        s, _, clear = self.run({**CAR_OFF, "ATRV": [atrv]})
        with pytest.raises(GuardRefusal) as cm:
            clear()
        assert cm.value.error == "clear_bad_voltage"
        assert "04" not in s.written

    def test_not_confirmed_never_talks_to_the_car(self):
        s, saves, clear = self.run(CAR_OFF, confirmed=False)
        with pytest.raises(GuardRefusal) as cm:
            clear()
        assert cm.value.error == "clear_not_confirmed"
        assert s.written == [] and saves == []

    def test_a_refusal_from_the_save_step_stands_and_sends_no_04(self):
        def save(e):
            guard.clear_codes_known(["07"], [], "scan_2026-12-08_0930.md")

        s, _, clear = self.run(CAR_OFF, save=save)
        with pytest.raises(GuardRefusal) as cm:
            clear()
        assert cm.value.error == "clear_codes_unknown"
        assert "04" not in s.written


@pytest.mark.parametrize("undecoded", [["03"], ["07"], ["0A"], ["03", "0A"]])
def test_clear_codes_known_refuses_unread_codes(undecoded):
    with pytest.raises(GuardRefusal) as cm:
        guard.clear_codes_known(undecoded, [], "scan_2026-12-08_0930.md")
    assert cm.value.error == "clear_codes_unknown" and cm.value.exit_code == ExitCode.GUARD
    assert all(f"mode {m}" in cm.value.cause for m in undecoded)
    assert "scan_2026-12-08_0930.md" in cm.value.fix


@pytest.mark.parametrize("unanswered", [["03"], ["07"], ["03", "07", "0A"]])
def test_clear_codes_known_refuses_stored_or_pending_nobody_answered(unanswered):
    with pytest.raises(GuardRefusal) as cm:
        guard.clear_codes_known([], unanswered, "scan_2026-12-08_0930.md")
    assert cm.value.error == "clear_codes_unknown"
    assert all(f"mode {m}" in cm.value.cause for m in unanswered if m != "0A")
    assert "mode 0A" not in cm.value.cause


@pytest.mark.parametrize("undecoded, unanswered", [(None, None), ([], []), ([], ["0A"])])
def test_clear_codes_known_passes_when_codes_were_read(undecoded, unanswered):
    """Permanent codes nobody answered (Mode 0A not supported before about 2010) don't stop a clear."""
    assert guard.clear_codes_known(undecoded, unanswered, "scan_2026-12-08_0930.md") is None
