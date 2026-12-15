"""Ticket 22: vin_match passes only against a listing, seller or title VIN, never against one copied from a scan; a
model year from the VIN that disagrees with the listing's year warns, offline.

The Kestrel copy carries the made-up masked VIN 3FAFAKE0XCR****** (position 10 'C': model year 2012).
"""

import contextlib
import io
import json
import shutil
from pathlib import Path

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
    full = "3FAFAKE01CR123456"  # made-up, allow-listed: init --vin refuses a masked VIN since ticket 29
    rc, text = run("scorecard", "init", str(d), "--year", "2012", "--make", "Ford", "--model", "Kestrel", "--vin", full)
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


# ----------------------------------------------------------------------------- fix round: old cards, `scorecard vin`
ROOT = Path(__file__).resolve().parents[1]
DEMO_VIN = "9ZZFAKE0XGA100023"  # examples/demo-car's made-up VIN (allow-listed)
NA_VIN = "1FTFW1EF2EF123456"  # made-up, allow-listed, valid check digit: 2014


def demo(tmp_path, source="keep"):
    d = tmp_path / "demo-car"
    shutil.copytree(ROOT / "examples" / "demo-car", d)
    if source != "keep":
        sc = json.loads((d / "scorecard.json").read_text())
        sc["vehicle"].pop("vin_source", None)
        (d / "scorecard.json").write_text(json.dumps(sc))
    return d


def demo_fill(d):
    rc, text = run("scorecard", "fill-obd", str(d), "--scan", str(max((d / "scans").glob("scan_*.json"))))
    assert rc == 0, text
    return text


def test_old_card_both_ways(data_home, tmp_path):
    """A card that passed vin_match before ticket 22: with no source it goes pending (a pass that may be a scan
    copy is worse) and the detail names the fix; with a source it passes."""
    for d in (car(tmp_path, "old", vin=VIN, vin_source=None), demo(tmp_path / "a", source=None)):
        sc = json.loads((d / "scorecard.json").read_text())
        for c in sc["checks"]:
            if c["id"] == "vin_match":
                c.update(status="pass", detail="The car's computer reports the same VIN as the listing", set_by="obd")
        (d / "scorecard.json").write_text(json.dumps(sc))
        demo_fill(d) if d.name == "demo-car" else fill(d)
        vm = vin_match(d)
        assert vm["status"] == "pending"
        assert "autodiag scorecard vin <car> <VIN> --source listing|seller|title" in vm["detail"]
    for d in (car(tmp_path, "new", vin=VIN, vin_source="listing"), demo(tmp_path / "b")):
        demo_fill(d) if d.name == "demo-car" else fill(d)
        assert vin_match(d)["status"] == "pass"


def test_shipped_and_fixture_cards_with_a_listing_vin_have_a_source():
    for p in [ROOT / "examples" / "demo-car", *sorted((ROOT / "tests" / "fixtures").rglob("scorecard.json"))]:
        p = p / "scorecard.json" if p.is_dir() else p
        v = json.loads(p.read_text())["vehicle"]
        if v.get("vin"):
            assert v.get("vin_source") == "listing", p


def test_vin_command_records_source_and_fill_passes(data_home, tmp_path):
    d = demo(tmp_path, source=None)
    demo_fill(d)
    assert vin_match(d)["status"] == "pending"
    rc, out = run("scorecard", "vin", str(d), DEMO_VIN.lower(), "--source", "title", "--json")
    assert rc == 0, out
    data = json.loads(out)
    assert (data["action"], data["vin_ending"], data["vin_source"]) == ("vin", DEMO_VIN[-6:], "title")
    assert "vin" not in data  # the action reports the last 6 only
    v = json.loads((d / "scorecard.json").read_text())["vehicle"]
    assert (v["vin"], v["vin_source"]) == (DEMO_VIN, "title")
    demo_fill(d)
    assert vin_match(d)["status"] == "pass"
    assert vin_match(d)["detail"].endswith("the title")


def test_vin_command_text_shows_last_6_and_year_warning(data_home, tmp_path):
    d = demo(tmp_path)
    rc, out = run("scorecard", "vin", str(d), NA_VIN, "--source", "seller")
    assert rc == 0, out
    assert "…123456 from the seller" in out and NA_VIN not in out
    assert "VIN says 2014, listing says 2016" in out  # the demo car is listed as a 2016
    assert vin_match(d)["year_warning"].startswith("VIN says 2014, listing says 2016")


@pytest.mark.parametrize(
    "args,error,fix",
    [
        (["NOT-A-VIN", "--source", "listing"], "bad_vin", "full VIN"),
        (["1FTFW1EF2EF12345O", "--source", "listing"], "bad_vin", "full VIN"),  # O is never in a VIN
        (["1FTFW1EF3EF123456", "--source", "listing"], "bad_vin", "Compare each character"),  # check digit
        ([NA_VIN], "bad_source", "--source listing"),
        ([NA_VIN, "--source", "scan"], "bad_source", "--source listing"),
        ([], "bad_usage", "autodiag scorecard vin <car> <VIN>"),
    ],
    ids=["not-a-vin", "letter-o", "check-digit", "no-source", "scan-source", "no-vin"],
)
def test_vin_command_errors_name_the_fix(data_home, tmp_path, args, error, fix):
    d = demo(tmp_path)
    before = (d / "scorecard.json").read_text()
    rc, out = run("scorecard", "vin", str(d), *args, "--json")
    assert rc != 0
    err = json.loads(out)
    assert err["error"] == error and fix in err["fix"], err
    assert (d / "scorecard.json").read_text() == before


@pytest.mark.parametrize(
    "vin,listed,warn",
    [
        ("1FAFAKE015F123456", 2020, None),  # position 10 '5', letter at 7: 2035, later than the scan's year + 1
        ("1FAFAKE015F123456", 2005, None),
        ("WF0FAKE0XSZ123456", 1995, None),  # non-US 1994-97 code 'S': 1995 or 2025, the listing's 1995 fits
        ("WF0FAKE0XSZ123456", 2014, "VIN says 1995 or 2025, listing says 2014"),
        ("1FAFAK102WF123456", 1998, None),  # digit at 7: 1998
        ("1FAFAK102WF123456", 2014, "VIN says 1998, listing says 2014"),
        ("1FTFW1EF2EF123456", 1984, None),  # 'E' is 1984 or 2014: same code, no false warning either way
    ],
)
def test_year_warning_rules(vin, listed, warn):
    from autodiag.purchase import scorecard

    got = scorecard.vin_year_warning(vin, listed, 2026)
    assert (got is None) if warn is None else got.startswith(warn)


# ----------------------------------------------------------------------------- fix round 2
def set_vin_match(d, **kw):
    from autodiag.purchase import scorecard

    sc = json.loads((d / "scorecard.json").read_text())
    scorecard.FillChecks(sc)["vin_match"].update(kw)  # the demo car lacks it: added as init makes it
    (d / "scorecard.json").write_text(json.dumps(sc))


def status_text(d):
    rc, out = run("scorecard", "status", str(d), "--json")
    assert rc == 0, out
    return json.loads(out)


@pytest.mark.parametrize(
    "args",
    [[NA_VIN, "--source", "seller"], [DEMO_VIN, "--source", "title"]],
    ids=["new-vin", "new-source"],
)
def test_vin_change_resets_a_pass_to_pending(data_home, tmp_path, args):
    d = demo(tmp_path)
    demo_fill(d)
    assert vin_match(d)["status"] == "pass"
    rc, out = run("scorecard", "vin", str(d), *args)
    assert rc == 0, out
    vm = vin_match(d)
    assert vm["status"] == "pending" and vm["value"] is None
    assert "autodiag scorecard fill-obd" in vm["detail"]
    st = next(c for c in status_text(d)["checks"] if c["id"] == "vin_match")
    assert st["status"] == "pending"
    rc, out = run("scorecard", "grade", str(d), "--json")
    assert rc == 0
    assert json.loads((d / "scorecard.json").read_text())["grade"].get("provisional") is True


def test_vin_unchanged_keeps_a_hand_set_result(data_home, tmp_path):
    d = demo(tmp_path)
    set_vin_match(d, status="pass", detail="title VIN compared by eye", set_by="manual")
    rc, out = run("scorecard", "vin", str(d), DEMO_VIN, "--source", "listing")
    assert rc == 0, out
    assert (vin_match(d)["status"], vin_match(d)["detail"]) == ("pass", "title VIN compared by eye")


WARN = "this matches the scanned VIN; check you read it from the listing, title or door sticker, not the scan"


def test_vin_equal_to_the_newest_scan_warns_and_records(data_home, tmp_path):
    d = demo(tmp_path)  # its newest scan reads DEMO_VIN
    rc, out = run("scorecard", "vin", str(d), DEMO_VIN, "--source", "seller")
    assert rc == 0, out
    assert out.count(WARN) == 1
    rc, out = run("scorecard", "vin", str(d), DEMO_VIN, "--source", "title", "--json")
    assert rc == 0, out
    assert json.loads(out)["warning"] == WARN
    assert json.loads((d / "scorecard.json").read_text())["vehicle"]["vin_source"] == "title"  # still recorded


def test_vin_equal_to_a_scan_copy_warns(data_home, tmp_path):
    d = car(tmp_path, vin=NA_VIN, vin_source="scan")  # the Kestrel scans read a masked VIN: only the copy matches
    rc, out = run("scorecard", "vin", str(d), NA_VIN, "--source", "listing", "--json")
    assert rc == 0, out
    assert json.loads(out)["warning"] == WARN


def test_vin_from_the_paper_does_not_warn(data_home, tmp_path):
    d = demo(tmp_path)
    rc, out = run("scorecard", "vin", str(d), NA_VIN, "--source", "title", "--json")
    assert rc == 0, out
    assert json.loads(out)["warning"] is None
    rc, out = run("scorecard", "vin", str(d), NA_VIN, "--source", "title")
    assert "scanned VIN" not in out
