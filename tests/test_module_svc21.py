"""Ticket 13: make profile reads with service 21 (KWP2000 readDataByLocalIdentifier, ISO 14230-3), guard first.

A made-up make on a made-up car: every ID, name and byte here is invented. The fake car (tests/fake_car.py) checks
every write with the guard for this profile, so a test fails if the link sends anything the guard would refuse.
"""

import json
from dataclasses import replace

import pytest

from autodiag import makes
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import Elm
from autodiag.capture import log
from autodiag.capture import module_read as modcmd
from autodiag.makes import ford
from fake_car import FakeCar
from test_make_profile import RESTORE, FakeElm

Bus, Module, Did, MakeProfile = guard.Bus, guard.Module, guard.Did, guard.MakeProfile


def did21(did, name="Test value", module="ENG", nbytes=1, **kw):
    base = dict(unit="u", confidence="reported", source="from a test", service="21")
    base.update(kw)
    return Did(did=did, name=name, module=module, nbytes=nbytes, **base)


def kwp_profile(**kw):
    """Two modules that share local identifier 01, a raw block, and one plain 22 read."""
    base = dict(
        make="TestKwp",
        names=("TestKwp",),
        wmis=("ZZX",),
        buses=(Bus(name="CAN", protocol="6", default=True),),
        modules=(
            Module(name="ENG", request_id="7E0", response_id="7E8", bus="CAN", confidence="reported", source="t"),
            Module(name="TRN", request_id="7E1", response_id="7E9", bus="CAN", confidence="reported", source="t"),
        ),
        dids=(
            did21("01", "Fluid temp", add=-40, unit="°C"),
            did21("A5", "Raw block", nbytes=0, unit="raw"),
            did21("01", "Gear", module="TRN", unit=""),
            did21("ABCD", "Named 22 read", nbytes=2, service="22"),
        ),
        services=("21", "22", "3E00"),
    )
    base.update(kw)
    return MakeProfile(**base)


KWP = kwp_profile()
BLOCK = "61 A5 " + " ".join(f"{b:02X}" for b in range(0x10, 0x20))
CAR = {
    "protocol": "6",
    "replies": {"0100": {"7E8": "41 00 BE 3E B8 11"}},
    "modules": {
        "7E0": {"2101": "61 01 7B", "21A5": BLOCK, "22ABCD": "62 AB CD 00 05"},
        "7E1": {"2101": ["7F 21 78", "61 01 03"]},
    },
}


def elm_for(car=CAR, profile=KWP):
    fake = FakeCar(car, profile)
    return Elm(fake, fake.port, 38400), fake


# ------------------------------------------------------------------------------------------------ guard
class TestGuard:
    @pytest.mark.parametrize("rid,req", [("7E0", "21 01"), ("7E0", "2101"), ("7E0", "21 A5"), ("7E1", "21 01")])
    def test_named_identifiers_allowed(self, rid, req):
        assert guard.module_blocked(KWP, "CAN", rid, req) is None

    @pytest.mark.parametrize(
        "rid,req",
        [
            ("7E0", "21 02"),  # not named at all
            ("7E1", "21 A5"),  # named, but for the other module
            ("7E0", "21"),
            ("7E0", "21 0"),
            ("7E0", "21 01 00"),
            ("7E0", "21 01 A5"),  # two identifiers
            ("7E0", "21 AB CD"),  # a 22 identifier
            ("7E0", "22 01"),
            ("7E0", "22 00 01"),  # a 21 identifier asked as 22
            ("7E0", "61 01"),
            ("7E2", "21 01"),  # not a module in the profile
            ("7DF", "21 01"),  # the functional broadcast
        ],
    )
    def test_everything_else_refused(self, rid, req):
        assert guard.module_blocked(KWP, "CAN", rid, req) is not None

    def test_only_when_the_profile_enables_it(self):
        for prof in (replace(KWP, services=("22",)), ford.PROFILE):
            assert "21" in guard.module_blocked(prof, prof.default_bus().name, "7E0", "21 01")
        assert guard.module_blocked(None, "CAN", "7E0", "21 01") is not None

    def test_more_than_one_identifier_says_so(self):
        assert "one identifier per request" in guard.module_blocked(KWP, "CAN", "7E0", "21 01 A5")

    @pytest.mark.parametrize("sid", ["10", "14", "27", "2F", "30", "31", "3B", "11", "85", "04"])
    def test_blocked_services_stay_blocked(self, sid):
        assert "blocked in core" in guard.module_blocked(KWP, "CAN", "7E0", sid + " 01")
        with pytest.raises(guard.ProfileError):
            guard.validate(replace(KWP, services=("21", sid)))

    def test_generic_reads_still_refuse_21(self):
        assert "21" in guard.blocked("21 01")
        assert "make profile" in guard.blocked("2101")

    def test_exact_length_is_two_bytes(self):
        assert guard.ENABLEABLE["21"] == 4


class TestValidate:
    def test_profile_with_21_validates(self):
        assert guard.validate(KWP) is KWP

    @pytest.mark.parametrize(
        "bad",
        [
            did21("0001"),
            did21("1"),
            did21("0g"),
            did21("a5"),
            did21("01", nbytes=9),
            did21("01", nbytes=-1),
            did21("01", module="NOPE"),
            did21("01", div=0),
            did21("01", text=True),
            did21("01", service="22"),  # a 22 identifier is 2 bytes
            did21("ABCD", service="22", nbytes=0),  # 22 rules are as they were
            did21("01", service="3C"),
            did21("01", service="1A"),
        ],
    )
    def test_bad_identifier_refused(self, bad):
        with pytest.raises(guard.ProfileError):
            guard.validate(replace(KWP, dids=(bad,)))

    def test_21_read_needs_21_in_services(self):
        with pytest.raises(guard.ProfileError, match="services"):
            guard.validate(replace(KWP, services=("22",)))

    @pytest.mark.parametrize("kw", [{"unit": "°C"}, {"unit": "raw", "add": -40}, {"unit": "raw", "mul": 2}])
    def test_a_read_of_unknown_length_must_say_raw(self, kw):
        # its bytes are kept as hex: a unit or scaling would make hex 50 look like 50 degrees
        with pytest.raises(guard.ProfileError, match="raw"):
            guard.validate(replace(KWP, dids=(did21("A5", nbytes=0, **kw),)))

    def test_a_presence_did_needs_22_in_services(self):
        eng = replace(KWP.modules[0], presence_did="F187")
        with pytest.raises(guard.ProfileError, match="presence DID"):
            guard.validate(kwp_profile(modules=(eng, KWP.modules[1]), dids=KWP.dids[:1], services=("21", "3E00")))

    def test_a_raw_block_cannot_be_a_log_column(self):
        raw = did21("A5", nbytes=0, unit="raw", column="block")
        with pytest.raises(guard.ProfileError, match="log DID A5"):
            guard.validate(replace(KWP, dids=(raw,), log_dids=("A5",)))


# ------------------------------------------------------------------------------------------------ link
class TestLink:
    def test_exact_sequence_and_restore(self):
        elm, fake = elm_for()
        with ml.ModuleLink(elm, KWP) as link:
            r = ml.read_did(link, KWP.did("01", "ENG"))
        assert (r["status"], r["value"], r["raw"]) == ("ok", 0x7B - 40, "7B")
        assert fake.written == ["ATH1", "ATSH 7E0", "ATCRA 7E8", "21 01"] + RESTORE
        assert link.restored

    def test_multi_frame_block_is_raw_hex(self):
        elm, _ = elm_for()
        with ml.ModuleLink(elm, KWP) as link:
            r = ml.read_did(link, KWP.did("A5"))
        assert r["status"] == "ok"
        assert r["value"] == r["raw"] == BLOCK[6:]

    def test_busy_then_answer(self):
        elm, _ = elm_for()
        with ml.ModuleLink(elm, KWP) as link:
            r = ml.read_did(link, KWP.did("01", "TRN"))
        assert (r["status"], r["value"]) == ("ok", 3)

    def read(self, lines, more=None):
        with ml.ModuleLink(FakeElm({"21 01": lines}, more), KWP) as link:
            return ml.read_did(link, KWP.did("01", "ENG"))

    def test_busy_then_late_answer(self):
        r = self.read(["7E8 03 7F 21 78"], more=["7E8 03 61 01 28"])
        assert (r["status"], r["value"]) == ("ok", 0)

    def test_busy_forever_is_no_answer(self, monkeypatch):
        monkeypatch.setattr(ml, "PENDING_WAIT", 0.05)
        r = self.read(["7E8 03 7F 21 78"])
        assert (r["status"], r["value"]) == ("no_answer", None)

    @pytest.mark.parametrize(
        "code,status",
        [("31", "not_supported"), ("11", "service_not_supported"), ("12", "service_not_supported"), ("22", "refused")],
    )
    def test_negative_replies(self, code, status):
        r = self.read([f"7E8 03 7F 21 {code}"])
        assert (r["status"], r["value"], r["nrc"]) == (status, None, int(code, 16))

    @pytest.mark.parametrize(
        "lines",
        [
            ["7E8 03 61 02 28"],  # another identifier
            ["7E8 02 61 01"],  # no data
            ["7E8 04 61 01 28 28"],  # longer than the profile says
            ["7E8 03 62 01 28"],  # another service
            ["7E8 03 61"],  # cut short
            ["7E8 03 7F 22 31"],  # a refusal of something else
        ],
    )
    def test_wrong_or_cut_reply_is_unreadable(self, lines):
        r = self.read(lines)
        assert (r["status"], r["value"]) == ("unreadable", None)

    def test_another_module_does_not_count(self):
        assert self.read(["7E9 03 61 01 28"])["status"] == "no_answer"

    def test_multi_frame_missing_a_frame_is_unreadable(self):
        lines = ["7E8 10 12 61 A5 10 11 12 13", "7E8 22 1B 1C 1D 1E 1F"]
        with ml.ModuleLink(FakeElm({"21 A5": lines}), KWP) as link:
            assert ml.read_did(link, KWP.did("A5"))["status"] == "unreadable"


# ------------------------------------------------------------------------------------------------ module read
class TestSharedIdentifierInTheLog:
    """Two modules may name the same one-byte identifier: the logger's is always the engine's, in any table order."""

    ENG01 = did21("01", "Fluid temp", add=-40, unit="°C", column="fluid_C")
    TRN01 = did21("01", "Gear", module="TRN", unit="", column="gear")

    @pytest.mark.parametrize("engine_first", [True, False])
    def test_the_engines_is_logged(self, tmp_path, monkeypatch, engine_first):
        dids = (self.ENG01, self.TRN01) if engine_first else (self.TRN01, self.ENG01)
        prof = guard.validate(kwp_profile(dids=dids, log_dids=("01",)))
        monkeypatch.setattr(makes, "for_vehicle", lambda *a, **kw: (prof, "test"))
        res = [{"did": "01", "module": m, "status": "ok"} for m in ("ENG", "TRN")]
        ml.record_support(tmp_path, prof, res, "2026-01-01")
        elm, fake = elm_for(profile=prof)
        enh = log.EnhancedLog.setup(elm, tmp_path, ())
        assert [(d.module, d.column) for d in enh.dids] == [("ENG", "fluid_C")]
        assert "ATSH 7E1" not in fake.written

    def test_unsupported_on_the_engine_is_said_so(self, tmp_path, monkeypatch, capsys):
        a5 = did21("A5", "Other", column="other_C")
        prof = guard.validate(kwp_profile(dids=(self.ENG01, self.TRN01, a5), log_dids=("01", "A5")))
        monkeypatch.setattr(makes, "for_vehicle", lambda *a, **kw: (prof, "test"))
        res = [
            {"did": "01", "module": "ENG", "status": "not_supported"},
            {"did": "01", "module": "TRN", "status": "ok"},
            {"did": "A5", "module": "ENG", "status": "ok"},
        ]
        ml.record_support(tmp_path, prof, res, "2026-01-01")
        elm, _ = elm_for(profile=prof)
        enh = log.EnhancedLog.setup(elm, tmp_path, ())
        assert enh.columns == ["other_C"]
        out = capsys.readouterr().out
        assert "not supported at the last probe: 01" in out and "not on the engine module" not in out

    def test_only_another_modules_is_still_refused(self):
        with pytest.raises(guard.ProfileError, match="TRN isn't the engine module"):
            guard.validate(kwp_profile(dids=(self.TRN01,), log_dids=("01",)))


class TestModuleRead:
    def run(self, tmp_path, dids=None, profile=KWP):
        elm, fake = elm_for(profile=profile)
        md, js = modcmd.run(elm, profile, tmp_path, "read", dids=dids, today="2026-01-01", stamp="2026-01-01_0000")
        return md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8")), fake

    def test_saved_and_shown_like_a_22_read(self, tmp_path):
        md, rec, _ = self.run(tmp_path)
        eng = rec["modules"]["ENG"]["dids"]
        assert (eng["01"]["value"], eng["01"]["raw"], eng["01"]["status"]) == (83, "7B", "ok")
        assert eng["A5"]["value"] == BLOCK[6:]
        assert eng["ABCD"]["value"] == 5
        assert rec["modules"]["TRN"]["dids"]["01"]["value"] == 3
        assert "| ENG | 01 | Fluid temp | 83 °C |" in md
        assert "services 21 and 22, one identifier per request" in md
        assert "7F 21 31" in md
        sup = json.loads((tmp_path / ml.SUPPORT_FILE).read_text(encoding="utf-8"))
        assert sup["modules"]["TRN"]["dids"]["01"]["status"] == "supported"

    def test_an_identifier_two_modules_share_is_read_from_both(self, tmp_path):
        _, rec, fake = self.run(tmp_path, dids=["01"])
        assert rec["modules"]["ENG"]["dids"]["01"]["value"] == 83
        assert rec["modules"]["TRN"]["dids"]["01"]["value"] == 3
        assert fake.written.count("21 01") == 2

    def test_a_22_only_report_reads_as_before(self, tmp_path):
        prof = replace(KWP, dids=(KWP.did("ABCD"),), services=("22",))
        md, _, _ = self.run(tmp_path, profile=prof)
        assert "Read-only: Mode 22 one identifier per request, default session, through the module guard." in md
        assert "“not supported on this car” = 7F 22 31;" in md
