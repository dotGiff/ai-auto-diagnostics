"""Ticket 13: the older trouble-code read (service 13, KWP2000), named parts inside a long read and the block voltage
check, guard first.

A made-up make on a made-up car: every ID, name and byte here is invented. The fake car (tests/fake_car.py) checks
every write with the guard for this profile.
"""

import json
from dataclasses import replace

import pytest

from autodiag import makes
from autodiag.adapter import guard
from autodiag.capture import module_codes as mc
from autodiag.capture import module_read as modcmd
from autodiag.capture import parts as mp
from autodiag.makes import ford, gm
from test_module_svc21 import did21, elm_for, kwp_profile

Module, Part = guard.Module, guard.Part


def mod(name, rid, code_request="", **kw):
    resp = f"{int(rid, 16) + 8:03X}"
    base = dict(name=name, request_id=rid, response_id=resp, bus="CAN", confidence="reported", source="t")
    return Module(**{**base, "code_request": code_request, **kw})


PACK = did21("B1", "Pack", nbytes=0, unit="raw", parts=(Part("Pack volts", 0, 2, "V", div=10),))
BLOCKS = did21(
    "B2",
    "Blocks",
    nbytes=0,
    unit="raw",
    parts=(Part("Block volts", 0, 2, "V", div=100, count=4, sum_to=("B1", "Pack volts")),),
)
LOOSE = did21("B3", "Loose", nbytes=0, unit="raw", parts=(Part("Loose volts", 0, 1, "V", count=3, sum_to=()),))


def old_profile(**kw):
    base = dict(
        modules=(mod("ENG", "7E0", "13B0", code_note="seen: made up."), mod("TRN", "7E1", "1380"), mod("ABS", "7B0")),
        dids=(PACK, BLOCKS, LOOSE, did21("B9", "Unknown block", nbytes=0, unit="raw")),
        services=("21", "13", "1902"),
        dtc_mask="0D",
        dtc_form="{code}:{ft}",
        dtc_source="a test",
        codes_note="A made-up limit.",
    )
    return kwp_profile(**{**base, **kw})


OLD = old_profile()


def car(**modules):
    return {
        "protocol": "6",
        "replies": {"0100": {"7E8": "41 00 BE 3E B8 11"}},
        "modules": {
            "7E0": {"13B0": "53 02 0A 7F C1 00", "21B1": "61 B1 01 90", "21B9": "61 B9 01 02 03"},
            "7E1": {"1380": "53 00"},
            **modules,
        },
    }


# ------------------------------------------------------------------------------------------------ guard
class TestGuard:
    def test_only_the_exact_request_named_for_that_module(self):
        assert guard.module_blocked(OLD, "CAN", "7E0", "13 B0") is None
        assert guard.module_blocked(OLD, "CAN", "7E1", "1380") is None

    @pytest.mark.parametrize(
        "rid,req",
        [
            ("7E0", "1380"),  # the other module's group
            ("7E1", "13B0"),
            ("7B0", "13B0"),  # a module that names no 13 request
            ("7E0", "13"),
            ("7E0", "13B000"),
            ("7E0", "13FF00"),
            ("7E0", "1381"),
            ("7DF", "13B0"),
            ("7E0", "14B0"),  # clear, KWP2000
            ("7E0", "14FF00"),
            ("7E0", "14"),
            ("7E0", "04"),
        ],
    )
    def test_everything_else_refused(self, rid, req):
        assert guard.module_blocked(OLD, "CAN", rid, req)

    def test_nothing_without_13_in_services(self):
        with pytest.raises(guard.ProfileError, match="code_request needs service 13"):
            guard.validate(old_profile(services=("21", "1902")))

    def test_13_in_services_alone_allows_no_request(self):
        p = old_profile(modules=(mod("ENG", "7E0"),))
        guard.validate(p)
        assert guard.module_blocked(p, "CAN", "7E0", "13B0")

    @pytest.mark.parametrize("bad", ["13", "13B", "13B000", "14B0", "04", "1902", "13 B0", "13b0", "21B1", "13B0\n"])
    def test_code_request_shape(self, bad):
        with pytest.raises(guard.ProfileError, match="code_request"):
            guard.validate(old_profile(modules=(mod("ENG", "7E0", bad),)))

    def test_not_on_class_2(self):
        m = replace(gm.PROFILE.modules[0], code_request="13B0")
        with pytest.raises(guard.ProfileError, match="code_request"):
            guard.validate(replace(gm.PROFILE, modules=(m, *gm.PROFILE.modules[1:])))

    def test_generic_13_stays_refused(self):
        for req in ("13", "13B0", "1380"):
            assert guard.blocked(req)

    def test_ford_and_gm_name_no_13(self):
        for p in (ford.PROFILE, gm.PROFILE):
            assert "13" not in map(guard.norm, p.services)
            assert not any(m.code_request for m in p.modules)

    @pytest.mark.parametrize(
        "part",
        [
            Part("x", -1, 1, ""),
            Part("x", 0, 0, ""),
            Part("x", 0, 9, ""),
            Part("x", 0, 1, "", count=0),
            Part("x", 0, 1, "", div=0),
            Part("x", 0, 2, "", count=2, step=1),
            Part("x", 0, 2, "V", count=2),  # a row of volts with no pack check
            Part("x", 0, 2, "V", count=2, sum_to=("B1", "Nope")),
            Part("x", 0, 2, "V", count=2, sum_to=("EE", "Pack volts")),
            Part("x", 0, 2, "A", count=2, sum_to=("B1", "Pack volts")),
        ],
    )
    def test_bad_part_refused(self, part):
        with pytest.raises(guard.ProfileError, match="part x"):
            guard.validate(old_profile(dids=(PACK, replace(LOOSE, parts=(part,)))))

    def test_parts_need_the_raw_block_and_different_names(self):
        with pytest.raises(guard.ProfileError, match="nbytes 0"):
            guard.validate(old_profile(dids=(replace(PACK, nbytes=2),)))
        with pytest.raises(guard.ProfileError, match="names must differ"):
            guard.validate(old_profile(dids=(replace(PACK, parts=PACK.parts * 2),)))


# ------------------------------------------------------------------------------------------------ codes
class TestDecode13:
    def test_codes_without_a_status(self):
        recs = mc.decode_13([2, 0x0A, 0x7F, 0xC1, 0x00])
        assert [r["code"] for r in recs] == ["P0A7F", "U0100"]
        assert all(r["stored"] is True and r["pending"] is None and r["failing_now"] is None for r in recs)

    def test_zero_count_is_a_complete_empty_list(self):
        assert mc.decode_13([0]) == [] == mc.decode_13([0, 0, 0])

    @pytest.mark.parametrize("data", [[], [2, 0x0A, 0x7F], [1, 0x0A], [0, 0x0A, 0x7F], [1, 0, 0], [1, 0x0A, 0x7F, 9]])
    def test_anything_uncertain_is_an_error(self, data):
        with pytest.raises(ValueError):
            mc.decode_13(data)


def codes(c, tmp_path, profile=OLD):
    elm, fake = elm_for(c, profile)
    return mc.read_all(elm, profile, tmp_path), fake


class TestCodes:
    def test_each_module_gets_its_own_request(self, tmp_path):
        res, _ = codes(car(**{"7B0": {"19020D": "59 02 0D"}}), tmp_path)
        eng, trn, abs_ = (res["modules"][n] for n in ("ENG", "TRN", "ABS"))
        assert (eng["result"], eng["stored"], eng["pending"], eng["failing_now"]) == (
            "codes",
            ["P0A7F", "U0100"],
            None,
            None,
        )
        assert (trn["result"], abs_["result"]) == ("no_codes", "no_codes")
        md = "\n".join(mc.markdown(res))
        assert "| CAN | ENG | 7E0 / 7E8 | 2 codes | P0A7F, U0100 | unknown | unknown |" in md
        assert "- ENG (13 B0): seen: made up." in md
        assert "**A made-up limit.**" in md
        json.dumps(res)

    def test_silent_or_refusing_module_is_not_read_never_no_codes(self, tmp_path):
        res, _ = codes(car(**{"7E1": {"1380": "7F 13 11"}}), tmp_path)
        assert res["modules"]["TRN"]["result"] == "unsupported"
        assert "(7F 13 11)" in res["modules"]["TRN"]["result_text"]
        assert res["modules"]["ABS"]["result"] == "no_answer"
        rows = [ln for ln in mc.markdown(res) if ln.startswith("| CAN | ")]
        assert not any("no codes" in ln for ln in rows if "| ABS |" in ln or "| TRN |" in ln)

    def test_a_short_reply_is_unreadable(self, tmp_path):
        res, _ = codes(car(**{"7E1": {"1380": "53 02 0A 7F"}}), tmp_path)
        assert res["modules"]["TRN"]["result"] == "unreadable"
        assert res["modules"]["TRN"]["stored"] is None

    def test_makes_without_it_keep_their_record(self):
        for p in (ford.PROFILE, gm.PROFILE):
            assert not {"request", "code_note"} & set(mc._blank(p.modules[0], "no_answer"))


# ------------------------------------------------------------------------------------------------ parts
def read(tmp_path, c, dids, profile=OLD, name="read"):
    elm, _ = elm_for(c, profile)
    md, js = modcmd.run(elm, profile, tmp_path, name, dids=dids, today="2026-01-01", stamp="2026-01-01_0000")
    return md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))


def eng_car(**replies):
    return car(**{"7E0": replies})


def blocks(*volts):
    return "61 B2 " + " ".join(f"{n >> 8:02X} {n & 255:02X}" for n in (round(v * 100) for v in volts))


class TestParts:
    def shown(self, tmp_path, c, dids):
        md, rec = read(tmp_path, c, dids)
        got = {(m, i): d["parts"] for m, r in rec["modules"].items() for i, d in r["dids"].items() if "parts" in d}
        return md, rec, got

    def test_blocks_shown_when_the_sum_agrees(self, tmp_path):
        c = eng_car(**{"21B1": "61 B1 01 90", "21B2": blocks(10, 10.1, 9.9, 10)})
        md, _, got = self.shown(tmp_path, c, ["B1", "B2"])
        assert got["ENG", "B2"][0]["values"] == [10.0, 10.1, 9.9, 10.0]
        assert "10, 10.1, 9.9, 10 V" in md

    @pytest.mark.parametrize("total,ok", [(38.0, True), (42.0, True), (37.9, False), (42.1, False), (44.6, False)])
    def test_edge_of_the_allowance(self, tmp_path, total, ok):
        c = eng_car(**{"21B1": "61 B1 01 90", "21B2": blocks(10, 10, 10, total - 30)})
        _, _, got = self.shown(tmp_path, c, ["B1", "B2"])
        assert (got["ENG", "B2"][0]["values"] is not None) is ok

    def test_wrong_scale_shows_raw_and_says_so(self, tmp_path):
        c = eng_car(**{"21B1": "61 B1 01 90", "21B2": blocks(11.2, 11.1, 11.1, 11.2)})
        md, rec, got = self.shown(tmp_path, c, ["B1", "B2"])
        assert got["ENG", "B2"][0]["values"] is None
        assert "the scale isn't known" in md
        assert rec["modules"]["ENG"]["dids"]["B2"]["raw"] == "04 60 04 56 04 56 04 60"

    @pytest.mark.parametrize("pack", ["7F 21 12", None, "61 B1 01", "61 B1 00 00"])
    def test_no_usable_pack_voltage(self, tmp_path, pack):
        c = eng_car(**({"21B1": pack} if pack else {}), **{"21B2": blocks(10, 10, 10, 10)})
        md, _, got = self.shown(tmp_path, c, ["B1", "B2"])
        assert got["ENG", "B2"][0]["values"] is None
        assert "the scale isn't known" in md

    def test_pack_not_asked_for(self, tmp_path):
        _, _, got = self.shown(tmp_path, eng_car(**{"21B2": blocks(10, 10, 10, 10)}), ["B2"])
        assert got["ENG", "B2"][0]["values"] is None
        assert "wasn't read" in got["ENG", "B2"][0]["why"]

    def test_never_volts_without_a_pack_voltage(self, tmp_path):
        _, _, got = self.shown(tmp_path, eng_car(**{"21B3": "61 B3 0E 0F 0E"}), ["B3"])
        assert got["ENG", "B3"][0]["values"] is None

    def test_short_reply(self, tmp_path):
        c = eng_car(**{"21B1": "61 B1 01 90", "21B2": "61 B2 03 E8"})
        _, _, got = self.shown(tmp_path, c, ["B1", "B2"])
        assert "too short" in got["ENG", "B2"][0]["why"]

    def test_signed_step_and_scale(self):
        assert Part("x", 1, 1, "", count=2, step=2, add=-50).decode([0, 60, 0, 70]) == [10, 20]
        assert Part("x", 0, 2, "", div=10, signed=True).decode([0xFF, 0x9C]) == [-10.0]
        assert Part("x", 0, 2, "").decode([1]) is None


class TestVin:
    TEXT = "ZZZ12345678901234"  # made up

    def hexed(self):
        return " ".join(f"{b:02X}" for b in self.TEXT.encode())

    def test_block_of_vin_text_is_not_saved_or_printed(self, tmp_path, capsys):
        md, rec = read(tmp_path, eng_car(**{"21B9": "61 B9 " + self.hexed()}), ["B9"])
        everything = md + json.dumps(rec) + capsys.readouterr().out
        assert self.hexed() not in everything
        assert self.TEXT not in everything
        assert "redacted" in md
        assert rec["modules"]["ENG"]["dids"]["B9"]["raw"] is None

    def test_known_layout_checks_this_cars_own_vin(self, tmp_path):
        (tmp_path / "profile.md").write_text(f"# car\n- VIN: {self.TEXT}\n", encoding="utf-8")
        md, rec = read(tmp_path, eng_car(**{"21B1": "61 B1 " + self.hexed()}), ["B1"])
        assert self.hexed() not in md + json.dumps(rec)

    def test_known_layout_holding_a_whole_vin_is_not_saved(self, tmp_path):
        """No VIN on file for this car: a run of exactly 17 VIN characters ending in 4 digits is still a VIN."""
        md, rec = read(tmp_path, eng_car(**{"21B1": "61 B1 " + self.hexed() + " 00"}), ["B1"])
        assert self.hexed() not in md + json.dumps(rec)
        assert rec["modules"]["ENG"]["dids"]["B1"]["raw"] is None

    @pytest.mark.parametrize("ident,text", [("04", "12593058"), ("0A", "12593058"), ("01", "ZZZ00")])
    def test_gm_reads_are_left_alone(self, tmp_path, ident, text):
        """The GM profile names its VIN blocks on purpose; a read the owner asked for is shown."""
        did = next(d for d in gm.PROFILE.dids if d.service == "3C" and d.did == ident)
        raw = " ".join(f"{b:02X}" for b in text.encode())
        r = {"value": text, "raw": raw, "note": ""}
        mp.hide_vin(r, did, tmp_path)
        assert r == {"value": text, "raw": raw, "note": ""}

    def test_plain_block_is_kept(self, tmp_path):
        md, rec = read(tmp_path, eng_car(**{"21B9": "61 B9 01 02 03"}), ["B9"])
        assert rec["modules"]["ENG"]["dids"]["B9"]["raw"] == "01 02 03"


def test_show_rounds_and_explains():
    assert mp.show({"name": "x", "unit": "V", "values": [3.70004, 3.71], "why": ""}) == "3.7, 3.71 V"
    assert mp.show({"name": "x", "unit": "", "values": [14], "why": ""}) == "14"
    assert mp.show({"name": "x", "unit": "V", "values": None, "why": "too short"}) == "not decoded (too short)"


def test_every_shipped_profile_still_loads():
    for p in makes.profiles():
        guard.validate(p)
