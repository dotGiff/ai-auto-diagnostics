"""Ticket 21: a scan that records Mode 0A as not supported fills `permanent_codes` as na, never pass "none".

Fixture scans only: obd_decode's ISO 9141 and CAN diesel scans got no Mode 0A reply; its CAN 29-bit scan answered
0A with no codes.
"""

import contextlib
import io
import json
import shutil
from pathlib import Path

import pytest

import purchase_kestrel
from autodiag.cli import main
from autodiag.purchase import scorecard

DECODE = Path(__file__).resolve().parent / "fixtures" / "obd_decode"
NO_0A = ["scan_iso9141", "scan_can11_diesel"]


def fill_obd(d, scan):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = main(["scorecard", "fill-obd", str(d), "--scan", str(scan)])
    return rc, out.getvalue()


def perm(d):
    c = {c["id"]: c for c in json.loads((d / "scorecard.json").read_text())["checks"]}["permanent_codes"]
    return c["status"], c["value"], c["detail"]


def car(tmp_path):
    d = tmp_path / "car"
    shutil.copytree(purchase_kestrel.kestrel(), d)
    return d


def place(d, name, ext):
    """Copy a fixture scan into the car's scans folder, as the .md alone or the .json alone."""
    dst = d / "scans" / f"{name}{ext}"
    shutil.copy(DECODE / f"{name}{ext}", dst)
    return dst


@pytest.mark.parametrize("ext", [".md", ".json"])
def test_no_mode0a_fills_na_and_stays_na(data_home, tmp_path, ext):
    d = car(tmp_path)
    first, second = (place(d, n, ext) for n in NO_0A)
    rc, text = fill_obd(d, first)
    assert rc == 0, text
    assert perm(d) == ("na", "not supported", scorecard.PERM_UNSUPPORTED)
    assert "no Mode 0A" in scorecard.PERM_UNSUPPORTED
    rc, text = fill_obd(d, second)  # a later fill from another scan with no 0A reply keeps it na
    assert rc == 0, text
    assert perm(d) == ("na", "not supported", scorecard.PERM_UNSUPPORTED)


@pytest.mark.parametrize("ext", [".md", ".json"])
def test_car_that_answers_0a_with_no_codes_still_passes(data_home, tmp_path, ext):
    d = car(tmp_path)
    assert fill_obd(d, place(d, NO_0A[0], ext))[0] == 0
    assert perm(d)[0] == "na"
    rc, text = fill_obd(d, place(d, "scan_can29", ext))  # PCM and TCM answer 0A with no codes
    assert rc == 0, text
    assert perm(d) == ("pass", "none", "No permanent codes")
