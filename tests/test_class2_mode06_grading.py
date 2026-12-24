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
            (0x02, 0x31, 0x0000, -3276.8, "inH2O"),  # offset: 0000 is the lowest number
            (0x02, 0x31, 0x8000, 0.0, "inH2O"),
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
            (0x02, 0x31, 0x7FFF, 0x8000, "PASS"),  # offset: raw order is number order
            (0x02, 0x21, 0x0000, 0x0000, "NOT RUN"),
            (0x05, 0x87, 0x0000, 0x0000, "NOT RUN"),
            (0x02, 0x31, 0x0000, 0x0000, "NOT RUN"),
            (0x02, 0x31, 0x8000, 0x8000, "NOT RUN"),  # zero and zero once scaled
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
