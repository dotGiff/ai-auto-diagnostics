"""Ticket 39: the GM Class 2 make profile on a made-up GMT800 truck: all-module codes, named reads, Mode 06,
and the scorecard rows. No real truck's data (tests/golden_cars.py GMT800 is made up)."""

import contextlib
import copy
import io
import json
import re
from pathlib import Path
from unittest import mock

import pytest

from autodiag import class2_mode06, makes
from autodiag.adapter import guard
from autodiag.adapter.session import Elm
from autodiag.capture import module_codes as mc
from autodiag.capture import module_read
from autodiag.capture import scan as scan_mod
from autodiag.makes import gm
from autodiag.purchase import make_patterns, scorecard
from fake_car import FakeCar
from golden_cars import GMT800

GM = gm.PROFILE
SRC = Path(__file__).resolve().parents[1] / "src" / "autodiag"


def truck_scan(tmp_path, car=GMT800, make="Chevrolet"):
    (tmp_path / "profile.md").write_text(f"- Make: {make}\n", encoding="utf-8")
    fake = FakeCar(car, GM)
    with contextlib.redirect_stdout(io.StringIO()):
        md, js = scan_mod.scan(Elm(fake, fake.port, 38400), tmp_path, modules=True)
    return fake, md, json.loads(js.read_text(encoding="utf-8"))


class TestProfile:
    def test_validates_and_is_class2(self):
        assert guard.validate(GM) is GM and GM.class2
        assert {m.name: m.request_id for m in GM.modules} == {
            "PCM": "10", "EBCM": "28", "EBCM-29": "29", "SDM": "58", "BCM": "40", "IPC": "60", "HVAC": "99",
        }  # fmt: skip

    def test_confirmed_only_where_a_real_truck_answered(self):
        by_module = {m.name: m.confidence for m in GM.modules}
        assert {n for n, c in by_module.items() if c == "confirmed"} == {"PCM", "EBCM-29", "SDM", "BCM", "IPC"}
        assert by_module["EBCM"] == by_module["HVAC"] == "reported"  # still in the table, so still asked
        by_read = {(d.service, d.did): d.confidence for d in GM.dids}
        assert {k for k, c in by_read.items() if c == "confirmed"} == {
            ("3C", b) for b in ("01", "02", "03", "04", "08", "0A")
        }
        for key in (("22", "1110"), ("3C", "6D")):
            did = next(d for d in GM.dids if (d.service, d.did) == key)
            assert (did.confidence, did.unit, did.nbytes) == ("reported", "raw", 0), key

    @pytest.mark.parametrize(
        ("pid", "unit", "raw", "value"),
        [("1940", "C", 0x00, -40), ("1940", "C", 0x7A, 82), ("1940", "C", 0xFF, 215)]
        + [("119F", "%", 0x00, 0), ("119F", "%", 0x80, 50.196), ("119F", "%", 0xFF, 100)],
    )
    def test_published_formulas(self, pid, unit, raw, value):
        d = GM.did(pid, "PCM")
        assert d.unit == unit and d.decode(bytes([raw])) == pytest.approx(value, abs=0.001)
        assert d.decode(b"") is None and d.decode(bytes([raw, 0])) is None  # one byte only: no made-up number
        assert d.confidence == "reported" and "ScanGauge" in d.source
        assert "not yet checked against a scan tool" in d.name
        assert pid in [p for p, _, _ in GM.sweep_pids]

    @pytest.mark.parametrize("make", ["Chevrolet", "GMC", "chevy", "GM"])
    def test_picked_by_make(self, make):
        assert makes.select(make=make) is not None and makes.select(make=make).make == "GM"

    @pytest.mark.parametrize("wmi", ["1GC", "1GN", "1GT", "1GK", "2GC", "3GN"])
    def test_picked_by_wmi(self, wmi):
        assert makes.select(vin=wmi).make == "GM"

    def test_no_gm_data_in_core(self):
        for f in (
            "adapter/guard.py",
            "adapter/link.py",
            "capture/module_codes.py",
            "makes/__init__.py",
            "purchase/make_patterns.py",
        ):
            src = (SRC / f).read_text(encoding="utf-8")
            for x in ("1940", "119F", "1110", "EBCM", "SDM", "PCM", "BCM", "05V-379", "gm_[a-z_]+"):
                assert re.search(rf"\b{x}\b", src) is None, (f, x)

    def test_reads_are_named_and_writes_refused(self):
        assert guard.module_blocked(GM, "CLASS2", "10", "22 1940 01") is None
        assert guard.module_blocked(GM, "CLASS2", "10", "3C 0A") is None
        assert guard.module_blocked(GM, "CLASS2", "28", "19 D2 FF 00") is None
        for req in ("AE 04 04 04 00 00 00 00", "14", "04", "3B 01 00", "27 01", "A0", "28 00"):
            assert guard.module_blocked(GM, "CLASS2", "10", req) is not None


class TestScanModules:
    def test_all_module_codes(self, tmp_path):
        fake, md, rec = truck_scan(tmp_path)
        m = rec["module_codes"]
        assert m["read"] and m["make"] == "GM" and m["class2"] and m["request"] == "19 D2 FF 00"
        mods = m["modules"]
        assert mods["PCM"]["stored"] == ["P1870"]
        assert mods["EBCM"]["stored"] == ["C0265", "C0035"] and mods["EBCM"]["failing_now"] == ["C0265"]
        assert mods["BCM"]["pending"] == ["C0327"] and mods["BCM"]["stored"] == []
        assert mods["IPC"]["result"] == "no_codes"
        assert mods["HVAC"]["result"] == "unsupported"
        for silent in ("SDM", "EBCM-29"):
            assert mods[silent]["result"] == "no_answer" and mods[silent]["stored"] is None
        lamp = {c["code"]: c["lamp"] for c in mods["EBCM"]["codes"]}
        assert lamp == {"C0265": True, "C0035": False}
        assert m["adapter_restored"] is True

    def test_named_reads(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        reads = {r["did"]: r for r in rec["module_codes"]["reads"]}
        assert (reads["1940"]["value"], reads["1940"]["unit"]) == (82, "C")
        assert reads["1940"]["confidence"] == "reported" and reads["1940"]["raw"]
        assert reads["119F"]["value"] == pytest.approx(50.196, abs=0.001) and reads["119F"]["unit"] == "%"
        assert reads["1110"]["value"] == "00 3C"
        assert reads["6D"]["value"] == "50" and reads["6D"]["service"] == "3C"
        assert reads["0A"]["value"] == "00 BC 61 50"
        assert reads["02"]["value"] == "INOQ00"

    def test_wrong_length_reply_is_not_a_number(self, tmp_path):
        car = copy.deepcopy(GMT800)
        car["modules"]["10"]["22194001"] = "62 19 40 7A 01"
        _, md, rec = truck_scan(tmp_path, car)
        r = next(r for r in rec["module_codes"]["reads"] if r["did"] == "1940")
        assert r["status"] == "unreadable" and r["value"] is None and r["raw"] == "7A 01"
        assert "82 C" not in md.read_text(encoding="utf-8")

    def test_mode06_raw(self, tmp_path):
        _, md, rec = truck_scan(tmp_path)
        m6 = rec["mode06_class2"]
        assert m6["decoded"] is True and "gsi.ext.gm.com" in m6["source"]
        assert [(r["tid"], r["cid"], r["value_raw"], r["limit_raw"]) for r in m6["records"]] == [
            ("02", "04", "0050", "0100"),
            ("02", "11", "0020", "0010"),
            ("04", "20", "0F80", "1040"),
        ]
        assert m6["skipped"] == 1 and m6["answered"] == ["02", "04"]
        text = md.read_text(encoding="utf-8")
        assert "GM Class 2 Mode 06 (3 records)" in text and "val=" not in text.split("GM Class 2 Mode 06")[1][:400]
        assert rec["mode06"] == []  # the CAN Mode 06 rows stay empty

    def test_mode06_rows_use_gm_names_not_can_ones(self, tmp_path):
        car = copy.deepcopy(GMT800)
        car["replies"]["060C"] = {"10": "46 0C 60 90 00 A0 00"}
        _, md, rec = truck_scan(tmp_path, car)
        names = {r["id"]: r["name"] for r in rec["values"] if r["mode"] == "06"}
        assert names == {t: class2_mode06.TIDS[int(t, 16)] for t in ("02", "04", "07", "0C")}
        assert not any(r["decoded"] for r in rec["values"] if r["mode"] == "06")  # raw here, graded in its own section
        text = md.read_text(encoding="utf-8")
        assert "EVAP monitor 1" in text and "O2 Sensor Monitor" not in text

    def test_markdown_has_codes_and_reads(self, tmp_path):
        _, md, _ = truck_scan(tmp_path)
        text = md.read_text(encoding="utf-8")
        assert "GM Class 2 19 (codes by status, all groups)" in text
        assert "### Module reads" in text
        temp = next(x for x in text.splitlines() if "Transmission fluid temp" in x)
        oil = next(x for x in text.splitlines() if "Oil life" in x)
        assert "| 82 C |" in temp and "| 50.2 % |" in oil
        for line in (temp, oil):
            assert "not yet checked against a scan tool" in line and "ScanGauge" in line
        assert "| CLASS2 | EBCM | C0265 |" in text

    def test_link_writes_only_what_the_guard_allows_and_restores(self, tmp_path):
        fake, _, _ = truck_scan(tmp_path)  # FakeCar asserts the guard on every write
        sent = fake.written
        assert not [c for c in sent if c.replace(" ", "").startswith(("AE", "14", "04", "3B", "27"))]
        i = sent.index("ATAR")
        assert sent[i : i + 4] == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]
        assert "ATSR F1" in sent and "ATAL" in sent

    def test_unsupported_module_text_names_class2(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        txt = rec["module_codes"]["modules"]["HVAC"]["result_text"]
        assert "Class 2 code read" in txt and "UDS" not in txt

    def test_mode06_skipped_for_other_vpw_makes(self, tmp_path):
        fake, _, rec = truck_scan(tmp_path, make="Jeep")
        assert "mode06_class2" not in rec and "module_codes" in rec
        assert not [c for c in fake.written if c.replace(" ", "").startswith("0602")]

    def test_module_read_prints_values(self, tmp_path):
        fake = FakeCar(GMT800, GM)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            md, js = module_read.run(
                Elm(fake, fake.port, 38400), GM, tmp_path, "read", dids=["1940", "119F", "02", "6D"]
            )
        text = out.getvalue()
        assert "82 C" in text and "50.2 %" in text and text.count("not yet checked against a scan tool") == 2
        dids = json.loads(js.read_text(encoding="utf-8"))["modules"]["PCM"]["dids"]
        assert dids["1940"]["source"].startswith("answered on this car; formula raw - 40")  # not "checked"
        assert "50 (hex)" in text and "****** (hex)" not in text and "******" in text and "header 68 6A F1" in text
        assert "INOQ00" not in text  # a VIN block shows no more than the VIN's last 6
        assert "7DF" not in text and md.exists() and js.exists()

    def test_module_read_wrong_protocol_names_class2(self, tmp_path):
        car = copy.deepcopy(GMT800)
        car["protocol"] = "6"
        car["replies"] = {"0100": {"7E8": "41 00 BE 3E B8 11"}}
        fake = FakeCar(car, GM)
        with pytest.raises(SystemExit, match="J1850 VPW"):
            module_read.run(Elm(fake, fake.port, 38400), GM, tmp_path, "read", dids=["1940"])

    def test_can_gm_is_refused_with_a_reason(self, tmp_path):
        car = copy.deepcopy(GMT800)
        car["protocol"] = "6"
        car["replies"] = {"0100": {"7E8": "41 00 BE 3E B8 11"}}
        fake = FakeCar(car, GM)
        res = mc.read_all(Elm(fake, fake.port, 38400), GM, tmp_path)
        assert "Class 2 only" in res["error"] and "Nothing was sent to a module" in res["error"]
        assert not [c for c in fake.written if guard.CLASS2_LINK_ONLY.fullmatch(c)]  # no 68 6A F1 left on CAN
        assert res["restored"] is True

    def test_stop_during_reads_keeps_what_was_read(self, tmp_path, monkeypatch):
        real, calls = mc.ml.read_did, []

        def stop_on_third(link, d):
            calls.append(d.did)
            if len(calls) == 3:
                raise KeyboardInterrupt
            return real(link, d)

        monkeypatch.setattr(mc.ml, "read_did", stop_on_third)
        fake = FakeCar(GMT800, GM)
        with contextlib.redirect_stdout(io.StringIO()):
            res = mc.read_all(Elm(fake, fake.port, 38400), GM, tmp_path)
        assert res["interrupted"] and res["restored"]
        st = [r["status"] for r in res["reads"]]
        assert st[:2] == ["ok", "ok"] and set(st[2:]) == {"stopped"} and len(st) == len(GM.dids)


class TestMode06Records:
    def test_frames_from_any_ecu_in_order(self):
        recs, skipped = class2_mode06.records(
            0x02, ["48 6B 10 46 02 04 00 50 01 00 00", "48 6B 10 46 03 01 00 01 00 02 00"]
        )
        assert [r["cid"] for r in recs] == ["04"] and skipped == 0
        assert recs[0]["ecu"] == "PCM" and recs[0]["monitor"].startswith("EVAP monitor 1")

    def test_no_answer(self):
        assert class2_mode06.records(0x02, ["NO DATA"]) == ([], 0)


class TestScorecardRows:
    def rows(self, tmp_path, year=None):
        _, _, rec = truck_scan(tmp_path)
        return {r["id"]: r for r in make_patterns.rows(rec, "GM", year)}

    def test_pattern_statuses(self, tmp_path):
        r = self.rows(tmp_path)
        assert r["gm_trans_4l60e"]["status"] == "fail" and "P1870" in r["gm_trans_4l60e"]["value"]
        assert r["gm_abs_wheel_speed"]["status"] == "fail"
        assert r["gm_abs_wheel_speed"]["value"] == "C0265, C0035"
        assert r["gm_transfer_case"]["status"] == "warn"  # C0327 pending only
        assert r["gm_knock"]["status"] == "pass"
        assert r["gm_evap"]["status"] == "fail"  # P0455 stored in the engine
        assert r["module_reads"]["status"] == "na" and "INOQ00" not in r["module_reads"]["detail"]
        detail = r["module_reads"]["detail"]
        assert "scan tool): 82 C;" in detail and "scan tool): 50.2 %;" in detail and "00 3C raw;" in detail
        assert detail.endswith("what those numbers mean is not confirmed")
        assert r["mode06_class2"]["status"] == "na" and "1 pass" in r["mode06_class2"]["value"]

    @pytest.mark.parametrize("codes", [["C0265"], ["C0035"], ["C0265", "C0035"]])
    def test_abs_note_fits_the_codes_seen(self, codes):
        ebcm = {"result": "codes", "codes": [{"code": c, "dtc": c, "stored": True} for c in codes]}
        rec = {"codes": {}, "module_codes": {"modules": {"EBCM": ebcm}}}
        d = next(r for r in make_patterns.rows(rec, "GM") if r["id"] == "gm_abs_wheel_speed")["detail"]
        assert ("inside the ABS module" in d) == ("C0265" in codes)
        assert ("sensor corrosion" in d) == ("C0035" in codes)

    def test_transmission_row_names_no_single_transmission(self, tmp_path):
        row = self.rows(tmp_path)["gm_trans_4l60e"]  # the 2500 trucks have another one; the id stays for old scorecards
        assert "4L60E" not in row["label"]

    def test_scan_from_before_the_formulas_still_shows_raw(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        old = next(r for r in rec["module_codes"]["reads"] if r["did"] == "1940")
        old.update(name="Transmission fluid temp (raw, scaling not confirmed)", unit="raw", value="7A")
        r = {x["id"]: x for x in make_patterns.rows(rec, "GM")}
        assert "(raw, scaling not confirmed): 7A raw;" in r["module_reads"]["detail"]

    def test_transfer_case_never_passes_on_silence(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        rec["module_codes"]["modules"]["BCM"]["codes"] = []
        r = {x["id"]: x for x in make_patterns.rows(rec, "GM")}
        assert r["gm_transfer_case"]["status"] == "pending"  # its module's address is unknown: never "none seen"
        assert "no known address" in r["gm_transfer_case"]["detail"]
        assert "--modules" not in r["gm_transfer_case"]["detail"]  # a re-scan can't settle it

    def test_record_without_codes_is_not_read(self):
        r = {x["id"]: x for x in make_patterns.rows({}, "GM")}  # an old record with no codes field
        assert {r[k]["status"] for k in ("gm_trans_4l60e", "gm_knock", "gm_evap")} == {"pending"}

    def test_recall_note_only_for_2000_to_2002(self, tmp_path):
        assert "05V-379" in self.rows(tmp_path, 2001)["gm_abs_wheel_speed"]["detail"]
        assert "05V-379" not in self.rows(tmp_path, 2004)["gm_abs_wheel_speed"]["detail"]

    def test_unread_module_is_pending_not_pass(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        for m in ("EBCM", "EBCM-29"):
            rec["module_codes"]["modules"][m].update(result="no_answer", codes=[])
        r = {x["id"]: x for x in make_patterns.rows(rec, "GM")}
        assert r["gm_abs_wheel_speed"]["status"] == "pending"  # C codes, ABS module not read: unknown

    def test_fill_obd_adds_the_rows(self, tmp_path):
        _, md, _ = truck_scan(tmp_path)
        card = {"vehicle": {"year": 2001, "make": "Chevrolet", "model": "test truck", "vin": "1GN"}, "checks": []}
        (tmp_path / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
        args = mock.Mock(dir=str(tmp_path), scan=str(md.with_suffix(".json")), log=None)
        with contextlib.redirect_stdout(io.StringIO()):
            scorecard.cmd_fill_obd(args)
        c = scorecard.check_map(json.loads((tmp_path / "scorecard.json").read_text(encoding="utf-8")))
        assert c["gm_trans_4l60e"]["status"] == "fail" and c["gm_trans_4l60e"]["severity"] == "high"
        assert "05V-379" in c["gm_abs_wheel_speed"]["detail"]
        assert c["mode06_class2"]["status"] == "na"
        for cid in ("catalyst_b1", "evap"):  # they read CAN Mode 06 only: never "no result" with no pointer
            assert c[cid]["detail"].count("GM Class 2 Mode 06 has its own row") == 1
        g = scorecard.compute_grade(json.loads((tmp_path / "scorecard.json").read_text(encoding="utf-8")))
        assert g is not None

    def test_no_rows_without_a_make(self):
        assert make_patterns.apply({}, {"codes": {"stored": ["P1870"]}, "protocol": "SAE J1850 VPW"}) == []

    def test_class2_mask_floor(self):
        import dataclasses

        assert guard.validate(dataclasses.replace(GM, dtc_mask="D2"))
        with pytest.raises(ValueError, match="bits 1, 4 and 6"):
            guard.validate(dataclasses.replace(GM, dtc_mask="10"))

    def test_engine_only_scan_still_gives_rows(self):
        rec = {"codes": {"stored": ["P0455"], "pending": [], "permanent": []}, "protocol": "SAE J1850 VPW"}
        sc = {"vehicle": {"make": "Chevrolet", "year": 2003, "vin": "1GC"}, "checks": []}
        r = {x["id"]: x for x in make_patterns.apply(sc, rec)}
        assert r["gm_evap"]["status"] == "fail"
        assert r["gm_knock"]["status"] == "pass"  # P codes only: the engine codes settle it
        assert r["gm_abs_wheel_speed"]["status"] == "pending"  # C codes need the ABS module's list
        assert {c["id"] for c in sc["checks"]} == set(r)

    def test_gm_car_by_make_name_gets_no_truck_rows(self):
        rec = {"codes": {"stored": ["P0455"]}, "protocol": "SAE J1850 VPW"}
        assert make_patterns.apply({"vehicle": {"make": "Chevrolet", "vin": "1G1"}}, rec) == []
        assert make_patterns.apply({"vehicle": {"make": "Chevrolet"}}, rec) == []  # no VIN: not known to be a truck

    def test_later_scan_without_modules_keeps_a_pass(self, tmp_path):
        _, _, rec = truck_scan(tmp_path)
        sc = {"vehicle": {"make": "GMC", "vin": "1GT"}, "checks": []}
        make_patterns.apply(sc, rec)
        assert scorecard.check_map(sc)["gm_transfer_case"]["status"] == "warn"
        rec2 = {"codes": {"stored": [], "pending": [], "permanent": []}, "protocol": "SAE J1850 VPW", "file": "s2"}
        make_patterns.apply(sc, rec2)
        c = scorecard.check_map(sc)
        assert (
            c["gm_transfer_case"]["status"] == "warn" and "kept previous result" in c["gm_transfer_case"]["scan_note"]
        )
        assert c["gm_knock"]["status"] == "pass" and "scan_note" not in c["gm_knock"]

    def test_no_rows_for_a_can_gm(self):
        rec = {"codes": {"stored": ["P0455"]}, "protocol": "ISO 15765-4 (CAN 11/500)"}
        assert make_patterns.apply({"vehicle": {"make": "GMC"}}, rec) == []

    def test_ford_card_unchanged(self):
        sc = {"vehicle": {"make": "Ford"}, "checks": []}
        assert make_patterns.apply(sc, {"codes": {"stored": ["P0455"]}, "protocol": "x"}) == [] and sc["checks"] == []


def test_blank_text_block_is_none():
    d = next(x for x in GM.dids if x.text)
    assert d.decode([0, 0, 0x20]) is None and d.decode(list(b"AB1")) == "AB1"
    assert d.decode([0x41, 0xFF]) is None  # not ASCII: not read, never shown as text
