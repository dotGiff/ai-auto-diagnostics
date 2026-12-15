"""Ticket 21: a scan with no code list from Mode 0A never fills `permanent_codes` as pass "none".

The raw 0A reply decides: an error reply is unknown (pending), ECUs that refuse 0A (7F 0A 11) mean na, and silence
(NO DATA, a timeout) is na unless the VIN says 2010 or later, when it is pending (rescan). Fixture scans from
obd_decode; the VINs are made up and allow-listed.
"""

import contextlib
import io
import json
import shutil
from pathlib import Path

import pytest

import purchase_kestrel
from autodiag.cli import main
from autodiag.purchase import scorecard as S

DECODE = Path(__file__).resolve().parent / "fixtures" / "obd_decode"
VIN_2014 = "1FTFW1EF2EF123456"  # North American, letter at 7: 2014
VIN_1998 = "1FAFAK102WF123456"  # North American, digit at 7: 1998
VIN_NON_US = "WF0FAKE0XSZ123456"  # not North American: 1995 or 2025, not settled
UNKNOWN = "The permanent-code reply couldn't be decoded: codes unknown"


def fill_obd(d, scan):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = main(["scorecard", "fill-obd", str(d), "--scan", str(scan)])
    return rc, out.getvalue()


def perm(d):
    c = {c["id"]: c for c in json.loads((d / "scorecard.json").read_text())["checks"]}["permanent_codes"]
    return c["status"], c["value"], c["detail"]


def car(tmp_path, year="keep"):
    d = tmp_path / "car"
    shutil.copytree(purchase_kestrel.kestrel(), d)
    if year != "keep":
        sc = json.loads((d / "scorecard.json").read_text())
        sc["vehicle"]["year"] = year
        (d / "scorecard.json").write_text(json.dumps(sc))
    return d


def place(d, name, ext):
    """Copy a fixture scan into the car's scans folder, as the .md alone or the .json alone."""
    dst = d / "scans" / f"{name}{ext}"
    shutil.copy(DECODE / f"{name}{ext}", dst)
    return dst


def json_scan(d, raw, vin, n=1):
    """The ISO 9141 scan's .json alone, with this 0A reply and VIN and no undecoded flag."""
    rec = json.loads((DECODE / "scan_iso9141.json").read_text())
    rec["raw_dtc"]["0A"] = raw
    rec["vin"] = vin
    rec["vin_last6"] = vin[-6:] if vin else None
    rec["dtc_undecoded"] = []
    rec["file"] = f"scan_2026-12-0{n}_1200"
    p = d / "scans" / f"{rec['file']}.json"
    p.write_text(json.dumps(rec))
    return p


ERRORS = [["CAN ERROR"], ["STOPPED"], ["?"], ["UNABLE TO CONNECT"], ["7E8 03 7F 0A 22"], ["7E8 03 7F 0A 78"]]


@pytest.mark.parametrize("raw", ERRORS, ids=[r[0] for r in ERRORS])
def test_error_reply_without_undecoded_flag_is_unknown_not_na(data_home, tmp_path, raw):
    d = car(tmp_path)
    rc, text = fill_obd(d, json_scan(d, raw, VIN_1998))
    assert rc == 0, text
    assert perm(d) == ("pending", None, UNKNOWN)


def test_refused_0a_is_na(data_home, tmp_path):
    d = car(tmp_path)
    assert fill_obd(d, json_scan(d, ["7E8 03 7F 0A 11"], VIN_2014))[0] == 0
    assert perm(d) == ("na", "not supported", S.PERM_UNSUPPORTED)


SILENT = [["NO DATA"], ["SEARCHING...", "NO DATA"], []]


@pytest.mark.parametrize("raw", SILENT, ids=["no-data", "searching", "empty"])
def test_silence_on_a_2010_or_later_car_is_pending(data_home, tmp_path, raw):
    d = car(tmp_path)
    assert fill_obd(d, json_scan(d, raw, VIN_2014))[0] == 0
    st, val, detail = perm(d)
    assert (st, val) == ("pending", None)
    assert "2014" in detail and "Rescan" in detail


@pytest.mark.parametrize("raw", SILENT, ids=["no-data", "searching", "empty"])
def test_silence_on_a_pre_2010_car_is_na(data_home, tmp_path, raw):
    d = car(tmp_path)
    assert fill_obd(d, json_scan(d, raw, VIN_1998))[0] == 0
    assert perm(d) == ("na", "not supported", S.PERM_UNSUPPORTED)
    assert "no Mode 0A" in S.PERM_UNSUPPORTED


@pytest.mark.parametrize("vin", [None, VIN_NON_US], ids=["no-vin", "non-us-vin"])
def test_silence_without_a_vin_year_is_na_and_says_rescan(data_home, tmp_path, vin):
    d = car(tmp_path, year=None)  # no year on the card either
    assert fill_obd(d, json_scan(d, ["NO DATA"], vin))[0] == 0
    assert perm(d) == ("na", "not supported", S.PERM_NO_REPLY)
    assert "if this car is 2010 or later, rescan" in S.PERM_NO_REPLY


def test_na_stays_na_on_a_second_fill(data_home, tmp_path):
    d = car(tmp_path)
    assert fill_obd(d, json_scan(d, ["NO DATA"], VIN_1998, 1))[0] == 0
    assert perm(d)[0] == "na"
    assert fill_obd(d, json_scan(d, ["SEARCHING...", "NO DATA"], VIN_1998, 2))[0] == 0
    assert perm(d) == ("na", "not supported", S.PERM_UNSUPPORTED)


def test_md_scans_use_their_raw_reply(data_home, tmp_path):
    """The .md alone: its raw 0A line decides as the .json's does (the diesel scan has no VIN, the ISO one a 2014)."""
    d = car(tmp_path, year=None)
    assert fill_obd(d, place(d, "scan_can11_diesel", ".md"))[0] == 0
    assert perm(d) == ("na", "not supported", S.PERM_NO_REPLY)
    assert fill_obd(d, place(d, "scan_iso9141", ".md"))[0] == 0
    assert perm(d)[0] == "pending"


@pytest.mark.parametrize("ext", [".md", ".json"])
def test_car_that_answers_0a_with_no_codes_still_passes(data_home, tmp_path, ext):
    d = car(tmp_path)
    assert fill_obd(d, json_scan(d, ["NO DATA"], VIN_1998))[0] == 0
    assert perm(d)[0] == "na"
    rc, text = fill_obd(d, place(d, "scan_can29", ext))  # PCM and TCM answer 0A with no codes
    assert rc == 0, text
    assert perm(d) == ("pass", "none", "No permanent codes")


@pytest.mark.parametrize("vin", [None, VIN_NON_US], ids=["no-vin", "non-us-vin"])
@pytest.mark.parametrize(
    "year,want",
    [(2014, "pending"), (2010, "pending"), (2009, "na"), (2005, "na"), (None, "na")],
)
def test_silence_without_a_vin_year_falls_back_to_the_card_year(data_home, tmp_path, vin, year, want):
    d = car(tmp_path, year=year)
    assert fill_obd(d, json_scan(d, ["NO DATA"], vin))[0] == 0
    st, val, detail = perm(d)
    assert st == want
    if want == "pending":
        assert detail == S.PERM_TIMEOUT.format(year=year) and "likely timed out" in detail and "Rescan" in detail
    elif year:
        assert detail == S.PERM_UNSUPPORTED
    else:
        assert detail == S.PERM_NO_REPLY
