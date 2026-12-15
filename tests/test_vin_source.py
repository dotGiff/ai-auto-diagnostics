"""Ticket 22: vin_match passes only against a listing, seller or title VIN, never against one copied from a scan; a
model year from the VIN that disagrees with the listing's year warns, offline.

The Kestrel copy carries the made-up masked VIN 3FAFAKE0XCR****** (position 10 'C': model year 2012).
"""

import contextlib
import io
import json
import shutil

import pytest

import purchase_kestrel
from autodiag.cli import main

VIN = purchase_kestrel.MASKED_VIN


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        rc = main(list(argv))
    return rc, out.getvalue()


def car(tmp_path, name="car", **vehicle):
    d = tmp_path / name
    shutil.copytree(purchase_kestrel.kestrel(), d)
    sc = json.loads((d / "scorecard.json").read_text())
    for k, v in vehicle.items():
        if v is None:
            sc["vehicle"].pop(k, None)
        else:
            sc["vehicle"][k] = v
    for c in sc["checks"]:
        if c["id"] == "vin_match":
            c.update(status="pending", value=None, detail=None)
            c.pop("set_by", None)
    (d / "scorecard.json").write_text(json.dumps(sc))
    return d


def vin_match(d):
    return {c["id"]: c for c in json.loads((d / "scorecard.json").read_text())["checks"]}["vin_match"]


def fill(d):
    rc, text = run("scorecard", "fill-obd", str(d))
    assert rc == 0, text
    return text


def test_two_fills_on_listing_without_vin_stay_pending(data_home, tmp_path):
    d = car(tmp_path, vin=None, vin_source=None)
    fill(d)
    sc = json.loads((d / "scorecard.json").read_text())
    assert (sc["vehicle"]["vin"], sc["vehicle"]["vin_source"]) == (VIN, "scan")
    assert vin_match(d)["status"] == "pending"
    fill(d)  # the second fill compares the scan with its own copy: never a pass
    assert vin_match(d)["status"] == "pending"
    assert "compare it to the title" in vin_match(d)["detail"]


@pytest.mark.parametrize("src,said", [("listing", "the listing"), ("seller", "the seller"), ("title", "the title")])
def test_listed_vin_that_matches_passes(data_home, tmp_path, src, said):
    d = car(tmp_path, vin=VIN, vin_source=src)
    fill(d)
    assert vin_match(d)["status"] == "pass"
    assert vin_match(d)["detail"].endswith(said)


def test_listed_vin_that_differs_fails(data_home, tmp_path):
    other = VIN.replace("FAKE", "FAKF")
    d = car(tmp_path, vin=other, vin_source="listing")
    fill(d)
    assert vin_match(d)["status"] == "fail"


def test_old_scorecard_without_source(data_home, tmp_path):
    """No vin_source (a scorecard from before ticket 22): equal to the scan's VIN counts as a scan copy, a different
    VIN as the listing's."""
    d = car(tmp_path, vin=VIN, vin_source=None)
    fill(d)
    assert vin_match(d)["status"] == "pending"
    d2 = car(tmp_path, "other", vin=VIN.replace("FAKE", "FAKF"), vin_source=None)
    fill(d2)
    assert vin_match(d2)["status"] == "fail"
    assert "the listing says" in vin_match(d2)["detail"]


def test_hand_pass_survives_a_fill(data_home, tmp_path):
    d = car(tmp_path, vin=None, vin_source=None)
    fill(d)
    rc, text = run("scorecard", "set", str(d), "vin_match", "pass", "--detail", "title VIN compared by eye")
    assert rc == 0, text
    fill(d)
    assert vin_match(d)["status"] == "pass"


def test_init_records_listing_source(data_home, tmp_path):
    d = tmp_path / "new-car"
    rc, text = run("scorecard", "init", str(d), "--year", "2012", "--make", "Ford", "--model", "Kestrel", "--vin", VIN)
    assert rc == 0, text
    assert json.loads((d / "scorecard.json").read_text())["vehicle"]["vin_source"] == "listing"


def test_year_mismatch_warns_with_both_years(data_home, tmp_path):
    d = car(tmp_path, year=2014)
    text = fill(d)
    want = "VIN says 2012, listing says 2014: the model research may be for the wrong car"
    assert want in text
    assert vin_match(d)["year_warning"] == want
    rc, out = run("scorecard", "status", str(d))
    assert rc == 0 and want in out
    rc, out = run("scorecard", "status", str(d), "--json")
    assert rc == 0
    vm = next(c for c in json.loads(out)["checks"] if c["id"] == "vin_match")
    assert vm["year_warning"] == want


def test_year_match_no_warning(data_home, tmp_path):
    d = car(tmp_path, year=2012)
    assert "VIN says" not in fill(d)
    assert "year_warning" not in vin_match(d)
