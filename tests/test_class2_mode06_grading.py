"""Ticket 42 item 2: GM Class 2 Mode 06 pass/fail, only for rows GM's document settles. Every reply, value and limit
here is made up; none comes from a real truck."""

import copy
import io
import json

import pytest

from autodiag import class2_mode06 as c2
from autodiag import report, views
from autodiag.purchase import make_patterns, scorecard
from golden_cars import GMT800
from test_gm_class2 import truck_scan


def one(tid, cid, value, limit):
    line = f"48 6B 10 46 {tid:02X} {cid:02X} {value >> 8:02X} {value & 255:02X} {limit >> 8:02X} {limit & 255:02X} 00"
    recs, skipped = c2.records(tid, [line])
    assert skipped == 0 and len(recs) == 1
    return recs[0]


def rec_with(*rows):
    return {"mode06_class2": {"records": [one(*r) for r in rows]}, "mode06": []}


class TestScaling:
    @pytest.mark.parametrize(
        "tid, cid, raw, value, unit",
        [
            (0x02, 0x21, 0x0064, 10.0, "s"),  # unsigned
            (0x02, 0x26, 0xFFFF, -0.1, "inH2O"),  # signed: FFFF is just below zero
            (0x02, 0x26, 0x8000, -3276.8, "inH2O"),
            (0x02, 0x66, 0x0000, -3276.8, "inH2O"),  # offset: 0000 is the lowest number
            (0x02, 0x66, 0x8000, 0.0, "inH2O"),
            (0x04, 0x20, 0x8000, -555.0, "mV"),
            (0x04, 0x60, 0x8000, 0.0, "mV"),
            (0x07, 0x4C, 0x0000, -45.0, "kPa"),
            (0x0E, 0xB5, 0x00FF, 5.0, "A"),
            (0x06, 0x35, 0x001E, 30.0, "s"),
        ],
    )
    def test_value(self, tid, cid, raw, value, unit):
        r = one(tid, cid, raw, 0x0010)
        assert r["value"] == pytest.approx(value, abs=0.001) and r["unit"] == unit
        assert r["value_raw"] == f"{raw:04X}"  # the raw number always stays

    def test_every_row_cites_a_page_and_agrees_with_its_id_bit(self):
        for (tid, cid), row in c2.GRADED.items():
            assert tid in c2.TIDS and 1 <= row.page <= 11
            assert row.limit == ("min" if cid & 0x80 else "max"), (tid, cid)
        assert not set(c2.GRADED) & set(c2.UNGRADED)
        assert all(tid in c2.TIDS for tid, _ in c2.UNGRADED)

    def test_evap_rows_use_the_scale_the_document_prints(self):
        """Page 1 (0A/48: page 8): 8000 - 7FFF with footnote 1 is signed, 0000 - FFFF without it is an offset."""
        signed = {(0x02, c) for c in (0x12, 0x20, 0x26)}
        offset = {(0x02, c) for c in (0x52, 0x60, 0x66, 0x71)} | {(0x0A, 0x48)}
        assert {k for k in signed | offset if c2.GRADED[k].signed} == signed
        for tid, cid in signed | offset:  # the verdict and the numbers shown are on the same scale
            for value, limit in ((0x7FFF, 0x8001), (0x8001, 0x7FFF)):
                got = c2.judge(tid, cid, value, limit)
                assert got["status"] == ("PASS" if got["value"] <= got["limit"] else "FAIL")


class TestStatus:
    @pytest.mark.parametrize(
        "tid, cid, value, limit, status",
        [
            (0x02, 0x21, 0x0010, 0x0020, "PASS"),
            (0x02, 0x21, 0x0021, 0x0020, "FAIL"),
            (0x02, 0x21, 0x0020, 0x0020, "PASS"),  # at a maximum passes (footnotes 7 to 9)
            (0x05, 0x87, 0x0030, 0x0020, "PASS"),
            (0x05, 0x87, 0x001F, 0x0020, "FAIL"),
            (0x05, 0x87, 0x0020, 0x0020, None),  # at a minimum: GM doesn't say
            (0x02, 0x26, 0xFFFF, 0x0001, "PASS"),  # signed: -0.1 against 0.1
            (0x02, 0x26, 0x0001, 0xFFFF, "FAIL"),
            (0x02, 0x26, 0x7FFF, 0x8000, "FAIL"),
            (0x02, 0x66, 0x7FFF, 0x8000, "PASS"),  # offset: raw order is number order
            (0x02, 0x21, 0x0000, 0x0000, "NOT RUN"),
            (0x05, 0x87, 0x0000, 0x0000, "NOT RUN"),
            (0x02, 0x66, 0x0000, 0x0000, "NOT RUN"),
            (0x02, 0x66, 0x8000, 0x8000, "NOT RUN"),  # zero and zero once scaled
        ],
    )
    def test_status(self, tid, cid, value, limit, status):
        r = one(tid, cid, value, limit)
        assert r["status"] == status
        assert bool(r["note"]) == (status is None)

    @pytest.mark.parametrize(
        "tid, cid, value, limit",
        [
            (0x02, 0x99, 1, 2),  # not in the document
            *((0x02, cid, 1, 2) for cid in (0x84, 0x90, 0x91, 0xB0, 0xC0, 0xC6)),  # nor these
            (0x02, 0x31, 0x0001, 0x8001),  # signed and offset readings give opposite verdicts
            (0x07, 0x0C, 1, 2),  # listed both as a maximum and a minimum
            (0x07, 0x0D, 1, 2),
            (0x02, 0x04, 0x50, 0x100),  # a status, not a measurement
            (0x02, 0x11, 0x20, 0x10),  # minimum, but its ID reads as a maximum
            (0x05, 0x05, 1, 2),  # listed both as a maximum and a minimum
            (0x05, 0x01, 1, 2),  # a set threshold, not a test result
            (0x0A, 0x0A, 1, 2),  # a footnote changes it for some vehicles
            (0x0E, 0xB5, 0x0100, 0x0010),  # above the document's range
            (0x0E, 0xB5, 0x0010, 0x0100),
        ],
    )
    def test_stays_raw(self, tid, cid, value, limit):
        r = one(tid, cid, value, limit)
        assert r["status"] is None and r["value"] is None and r["limit"] is None and r["note"].startswith("not decoded")

    def test_zero_on_an_unknown_row_is_not_called_not_run(self):
        assert one(0x02, 0x99, 0, 0)["status"] is None

    def test_short_and_long_frames_are_skipped(self):
        lines = ["48 6B 10 46 02 21 00 10 00 00", "48 6B 10 46 02 21 00 10 00 20 00 00"]
        assert c2.records(0x02, lines) == ([], 2)

    def test_monitor_names(self):
        assert "heater" in c2.TIDS[0x06] and "heater current" in c2.TIDS[0x0E] and "heater resistance" in c2.TIDS[0x16]


class TestSavedScans:
    def test_old_scan_is_graded_from_its_raw_numbers(self):
        old = {"tid": "02", "cid": "21", "monitor": "old name", "value_raw": "0021", "limit_raw": "0020", "ecu": "PCM"}
        res = c2.results({"mode06_class2": {"decoded": False, "records": [old]}})
        assert res[0]["status"] == "FAIL" and "status" not in old

    @pytest.mark.parametrize("bad", [{}, {"tid": "02", "cid": "21", "value_raw": "zz", "limit_raw": None}])
    def test_damaged_record_stays_raw(self, bad):
        assert c2.results({"mode06_class2": {"records": [bad]}})[0]["status"] is None

    def test_no_class2_block(self):
        assert c2.results({}) == [] and c2.results({"mode06_class2": None}) == []


class TestDisplay:
    def test_markdown(self):
        res = rec_with((0x02, 0x21, 0x21, 0x20), (0x05, 0x87, 0x30, 0x20), (0x02, 0x99, 1, 2), (0x02, 0x36, 0, 0))
        lines = c2.markdown(res["mode06_class2"])
        text = "\n".join(lines)
        assert "1 pass, 1 fail, 1 not run, 1 without a verdict" in lines[0]
        assert "3.3 s, maximum 3.2 s   <-- FAIL" in text and "minimum 32 switches" in text and "(not run)" in text
        assert "test 0001, limit 0002 (not decoded" in text
        assert "val=" not in text  # the scorecard's CAN parser must not read these

    def test_scan_end_to_end(self, tmp_path):
        car = copy.deepcopy(GMT800)
        car["replies"]["0605"] = {"10": ["46 05 87 00 10 00 20", "46 05 C7 00 30 00 20"]}
        _, md, rec = truck_scan(tmp_path, car)
        m6 = rec["mode06_class2"]
        assert m6["decoded"] is True and rec["mode06"] == []
        assert [r["status"] for r in m6["records"]] == [None, None, "PASS", "FAIL", "PASS"]
        assert "<-- FAIL" in md.read_text(encoding="utf-8")

    def test_scan_view_lists_only_the_fail(self):
        from rich.console import Console

        rec = rec_with((0x02, 0x21, 0x21, 0x20), (0x05, 0x87, 0x30, 0x20), (0x02, 0x99, 1, 2))
        con = Console(record=True, width=140, file=io.StringIO())
        con.print(views.scan(rec, ""))
        text = con.export_text()
        assert "CID 21" in text and "3.3 s" in text and "CID 87" not in text and "CID 99" not in text


class TestScorecard:
    def row(self, *rows):
        return next(r for r in make_patterns.info_rows(rec_with(*rows)) if r["id"] == "mode06_class2")

    def test_raw_rows_are_never_a_pass(self):
        r = self.row((0x02, 0x99, 1, 2), (0x02, 0x04, 0x50, 0x100))
        assert r["status"] == "na" and "2 without a verdict" in r["value"]

    def test_pass_with_raw_rows_beside_it_is_not_a_pass(self):
        r = self.row((0x05, 0x87, 0x30, 0x20), (0x02, 0x99, 1, 2))
        assert r["status"] == "na" and "1 pass" in r["value"]

    def test_not_run_is_not_a_pass(self):
        assert self.row((0x05, 0x87, 0x30, 0x20), (0x02, 0x21, 0, 0))["status"] == "na"

    def test_all_pass(self):
        assert self.row((0x05, 0x87, 0x30, 0x20))["status"] == "pass"

    def test_a_fail_shows_even_past_the_eighth_row(self):
        r = self.row(*[(0x02, 0x99, 1, 2)] * 12, (0x02, 0x21, 0x21, 0x20))
        assert r["status"] == "fail" and "CID 21" in r["detail"] and "3.3 s" in r["detail"]

    def test_no_records(self):
        r = make_patterns.info_rows({"mode06_class2": {"records": []}})[0]
        assert r["status"] == "na"

    def test_grade_flags_the_fail_only(self):
        fail = self.row((0x02, 0x21, 0x21, 0x20))
        raw = self.row((0x02, 0x99, 1, 2))
        assert scorecard.compute_grade({"checks": [fail]})["red_flags"] == ["mode06_class2"]
        assert scorecard.compute_grade({"checks": [raw]})["red_flags"] == []
        json.dumps([fail, raw])


def test_car_report_counts():
    lines = report.class2_mode06_lines(rec_with((0x02, 0x21, 0x21, 0x20), (0x02, 0x99, 1, 2)), "scan_x")
    assert "0 pass, 1 fail, 0 not run, 1 without a verdict" in lines[0]
    assert any(ln.startswith("- FAIL") and "CID 21" in ln for ln in lines) and "CID 99" not in "\n".join(lines)


def test_zero_against_zero_is_not_run_on_every_row_that_spans_zero():
    spans = {k: r for k, r in c2.GRADED.items() if r.low < 0}
    assert spans
    for (tid, cid), row in spans.items():
        zero = 0 if row.signed else 0x8000
        got = c2.judge(tid, cid, zero, zero)
        assert (got["value"], got["status"]) == (0, "NOT RUN"), f"{tid:02X}/{cid:02X}"


@pytest.mark.parametrize("block", ["abc", ["x"], {"records": "abc"}, {"records": 7}])
def test_damaged_block_has_no_records(block):
    assert c2.results({"mode06_class2": block}) == []


def _saved(value_raw):
    return {"tid": "02", "cid": "21", "value_raw": value_raw, "limit_raw": "0020"}


@pytest.mark.parametrize("bad", ["x", None, {}, *map(_saved, ("-1", "", "10", "1FFFF", "zz", None, 3))])
def test_damaged_record_stays_raw_everywhere(bad):
    rec = {"mode06_class2": {"records": [bad]}}
    (row,) = c2.results(rec)
    assert row["status"] is None and row["value"] is None
    (scored,) = make_patterns.info_rows(rec)
    assert scored["status"] == "na"
    assert "1 without a verdict" in report.class2_mode06_lines(rec, "made-up.json")[0]
    views.scan(rec, "")


# Each graded row's scale, written out again from GM's document rather than read from GRADED: IDs, the number raw
# 0000 stands for, the number the highest raw count stands for, and the unit.
SCALES = [
    ("0221 0236 0A03 0A84", 0, 6553.5, "s"),
    ("0266 0271 0A48", -3276.8, 3276.7, "inH2O"),
    ("0252", -32.768, 32.767, "inH2O/s"),
    ("0260", -3276.8, 3276.7, "index-seconds"),
    ("0262 0272", -12800, 12799.6, "% slope error"),
    ("0301 0302", 0, 65535, "counts"),
    ("0305 0315 0383 0384 0393 0394 0396", -32.768, 32.767, "kPa"),
    ("0460 0470", -555, 554.983, "mV"),
    ("050C 051C 054C 058B 059B 05CB", 0, 2048, "mV"),
    ("0515 0516 0517 0555 0556 0557", 0, 2048, "ms"),
    ("051A 054A 055A 0E11 0E13 0E21 0E22 0E23", 0, 65535, "samples"),
    ("0585 0586 05C5 05C6", 0, 1024, "ms"),
    ("0587 0588 05C7 05C8", 0, 65535, "switches"),
    ("0589 05C9", 0, 8, "ratio"),
    ("05CD", -32768, 32767, "ms"),
    ("0635 0641 0647 0655 0661 0667", 0, 65535, "s"),
    ("0702 0709 070A", 0, 32767.5, "kPa"),
    ("0703 0704 0705 0706 0707 0708", 0, 255.996, "g/cyl"),
    ("074C 074D 074F", -45, 44.9986, "kPa"),
    ("0A05 0A06", 0, 6.5535, "in"),
    ("0A09", 0, 4, "ratio"),
    ("0A13 0AC2", 0, 65.535, "L"),
    ("0C60 0C70", -32.768, 32.767, "s"),
    ("0CE1 0CF1", 0, 1.999, "ratio"),
    ("0EB5 0EC1 0EC7 0ED5 0EE1 0EE7", 0, 5, "A"),
    ("1691 1692 1693 16A1 16A2 16A3", -32.768, 32.767, "ohm"),
]
# Signed rows (two's complement): 0 at raw 0000, one step below zero at FFFF, the lowest number at 8000.
SIGNED = {  # one step, lowest number, unit
    "0212": (0.001, -32.768, "inH2O/s"),
    "0220": (0.1, -3276.8, "index-seconds"),
    "0226": (0.1, -3276.8, "inH2O"),
    "0420": (0.0169, -555, "mV"),
    "0430": (0.0169, -555, "mV"),
    "0C20": (0.001, -32.768, "s"),
    "0C30": (0.001, -32.768, "s"),
}


def test_scale_and_sign_of_every_graded_row():
    want = {i: ({0: 0, 0xFFFF: -step, 0x8000: low}, unit) for i, (step, low, unit) in SIGNED.items()}
    for ids, low, high, unit in SCALES:
        want |= {i: ({0: low, 0xFF if unit == "A" else 0xFFFF: high}, unit) for i in ids.split()}
    assert sorted(want) == sorted(f"{t:02X}{c:02X}" for t, c in c2.GRADED)
    for i, (points, unit) in want.items():
        for raw, value in points.items():
            got = c2.judge(int(i[:2], 16), int(i[2:], 16), raw, 1)
            assert got["value"] == pytest.approx(value, abs=0.05 if unit == "% slope error" else 0.0006), (i, raw)
            assert got["unit"] == unit, i


@pytest.mark.parametrize("value, limit, status", [(1, 2, "FAIL"), (1, 0, "PASS"), (0, 0, "NOT RUN")])
def test_a_tiny_number_is_not_zero(value, limit, status):
    assert one(0x0C, 0xE1, value, limit)["status"] == status


GOOD = "48 6B 10 46 05 87 00 30 00 20 00"


class TestLostReplies:
    @pytest.mark.parametrize(
        "line",
        [
            "48 6B 10 46 02 21 00 21 00 <DATA ERROR",
            "48 6B 10 46 02",
            "48 6B 10 46",
            "BUS ERROR",
            "48 6B 10 4G 02 21 00",
        ],
    )
    def test_a_damaged_line_is_counted(self, line):
        assert c2.records(0x02, [line]) == ([], 1)

    @pytest.mark.parametrize("line", ["NO DATA", "SEARCHING...", "BUS INIT: OK", "", "48 6B 10 7F 06 02 00 12 00"])
    def test_a_plain_no_answer_is_not(self, line):
        assert c2.records(0x02, [line]) == ([], 0)

    @pytest.mark.parametrize(
        "lines",
        [
            [],
            ["48 6B 10 7F 06 02 00 78 00"],
            ["48 6B 10 7F 06 02 00 21 00"],
            [GOOD],  # the answer to another test ID
        ],
    )
    def test_an_answer_that_never_came_is_counted(self, lines):
        assert c2.records(0x02, lines) == ([], 1)
        rec = {"mode06_class2": c2.read(lambda r: {"0602": lines, "0605": [GOOD]}.get(r, ["NO DATA"]))}
        assert make_patterns.info_rows(rec)[0]["status"] == "na"

    def test_a_late_answer_after_still_working_is_not_lost(self):
        got, skipped = c2.records(0x05, ["48 6B 10 7F 06 05 00 78 00", GOOD])
        assert len(got) == 1 and skipped == 0

    def test_only_lost_replies_never_reads_as_no_answer(self):
        rec = {"mode06_class2": c2.read(lambda r: ["48 6B 10 46 02 21 00"] if r == "0602" else ["NO DATA"])}
        assert "No ECU answered" not in "\n".join(c2.markdown(rec["mode06_class2"]))
        assert "1 reply lost" in make_patterns.info_rows(rec)[0]["value"]

    def rec(self, lost="48 6B 10 46 02 21 00 21 00 <DATA ERROR"):
        replies = {"0602": [lost], "0605": [GOOD]}
        return {"mode06_class2": c2.read(lambda r: replies.get(r, ["NO DATA"]))}

    def test_a_lost_reply_is_never_a_pass_and_shows_everywhere(self):
        from rich.console import Console

        rec = self.rec()
        (row,) = make_patterns.info_rows(rec)
        assert row["status"] == "na" and "1 reply lost" in row["value"]
        assert "1 reply lost" in report.class2_mode06_lines(rec, "made-up.json")[0]
        assert "1 reply lost" in c2.markdown(rec["mode06_class2"])[0]
        con = Console(record=True, width=140, file=io.StringIO())
        con.print(views.scan(rec, ""))
        assert "1 reply lost" in con.export_text()

    def test_old_scan_counts_what_its_raw_replies_lost(self):
        rec = self.rec()
        rec["mode06_class2"]["skipped"] = 0  # saved before damaged lines were counted
        assert c2.lost(rec) == 1

    @pytest.mark.parametrize("raw", ["x", {"0602": 3}, {"06zz": ["BUS ERROR"]}, {"0602": [None, 4]}, None])
    def test_damaged_raw_replies_do_not_crash(self, raw):
        assert c2.lost({"mode06_class2": {"raw": raw, "skipped": 2}}) == 2

    def test_a_fail_still_fails(self):
        rec = self.rec()
        rec["mode06_class2"]["records"].append(one(0x02, 0x36, 0x21, 0x20))
        assert make_patterns.info_rows(rec)[0]["status"] == "fail"


def _truck_card(tmp_path, *rows):
    _, _, rec = truck_scan(tmp_path)
    rec["mode06_class2"] = {"records": [one(*r) for r in rows]}
    sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
    make_patterns.apply(sc, rec)
    return sc, rec


def _check(sc):
    return next(c for c in sc["checks"] if c["id"] == "mode06_class2")


def test_a_scan_with_no_answers_keeps_the_earlier_fail(tmp_path):
    sc, rec = _truck_card(tmp_path, (0x02, 0x21, 0x21, 0x20))
    assert _check(sc)["status"] == "fail"
    make_patterns.apply(sc, {**rec, "mode06_class2": {"records": []}})
    assert _check(sc)["status"] == "fail" and "kept previous result" in _check(sc)["scan_note"]
    make_patterns.apply(sc, {**rec, "mode06_class2": {"records": [one(0x02, 0x21, 0x10, 0x20)]}})
    assert _check(sc)["status"] == "pass" and "scan_note" not in _check(sc)


@pytest.mark.parametrize("later", [(0x05, 0x87, 0x30, 0x20), (0x02, 0x99, 1, 2)])
def test_a_scan_that_missed_the_failed_test_keeps_the_fail(tmp_path, later):
    sc, rec = _truck_card(tmp_path, (0x02, 0x21, 0x21, 0x20), (0x05, 0x87, 0x30, 0x20))
    make_patterns.apply(sc, {**rec, "mode06_class2": {"records": [one(*later)]}})
    assert _check(sc)["status"] == "fail" and "TID 02 CID 21" in _check(sc)["scan_note"]


def test_a_new_fail_does_not_hide_an_earlier_one(tmp_path):
    sc, rec = _truck_card(tmp_path, (0x02, 0x21, 0x21, 0x20))
    for later in ((0x05, 0x87, 0x10, 0x20), (0x05, 0x87, 0x30, 0x20)):  # another test fails, then passes
        make_patterns.apply(sc, {**rec, "mode06_class2": {"records": [one(*later)]}})
        assert _check(sc)["status"] == "fail" and "TID 02 CID 21" in str(_check(sc))
    both = [one(0x02, 0x21, 0x10, 0x20), one(0x05, 0x87, 0x30, 0x20)]
    make_patterns.apply(sc, {**rec, "mode06_class2": {"records": both}})
    assert _check(sc)["status"] == "pass" and _check(sc)["fails"] == []


def test_a_zero_under_a_minimum_has_no_verdict():
    """A truck may clear the result and keep the limit: a 0 there is a failed test or one that hasn't run."""
    r = c2.judge(0x05, 0x87, 0, 20)  # switches, minimum 20
    assert r["status"] is None and "reads 0" in r["note"]
    assert c2.judge(0x03, 0x83, 0x8000, 0x9000)["status"] is None  # 0 kPa on a scale that starts below 0
    assert c2.judge(0x05, 0x87, 1, 20)["status"] == "FAIL"
