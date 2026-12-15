"""Ticket 26: `scorecard fill-obd` on a scorecard that lacks a standard check adds the check, never crashes.

The demo-car scorecards hold 5 checks, so fill-obd used to stop with KeyError 'catalyst_b2'. No adapter; fixtures only.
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

ROOT = Path(__file__).resolve().parents[1]
DEMO_CARS = [ROOT / "examples" / "demo-car", ROOT / "tests" / "fixtures" / "report" / "demo-car"]
ROWS = {r[0]: r for r in scorecard.STANDARD_CHECKS}


def fill_obd(d, *extra):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main(["scorecard", "fill-obd", str(d), *extra])
    return rc, out.getvalue() + err.getvalue()


def checks(d):
    return json.loads((d / "scorecard.json").read_text())["checks"]


def ids(d):
    return [c["id"] for c in checks(d)]


@pytest.mark.parametrize("use_scan", [False, True], ids=["no-scan", "scan"])
@pytest.mark.parametrize("src", DEMO_CARS, ids=["examples", "fixtures-report"])
def test_fill_obd_runs_on_demo_car(data_home, tmp_path, src, use_scan):
    d = tmp_path / "demo-car"
    shutil.copytree(src, d)
    # the demo cars hold .json scans only, which fill-obd doesn't pick by itself: pass the newest
    scan = ("--scan", str(max((d / "scans").glob("scan_*.json")))) if use_scan else ()
    before = ids(d)
    rc, text = fill_obd(d, *scan)
    assert rc == 0, text
    assert "KeyError" not in text
    after = ids(d)
    assert after[: len(before)] == before  # existing checks keep their place
    assert "catalyst_b2" in after
    assert len(after) == len(set(after))
    by_id = {c["id"]: c for c in checks(d)}
    assert by_id["catalyst_b2"]["status"] == "na"  # the demo car is single-bank
    if scan:
        assert by_id["catalyst_b1"]["status"] in ("pass", "fail")  # read from the scan's Mode 06 bank 1 row
        assert by_id["vin_match"]["status"] in ("pass", "pending")
    for cid in after[len(before) :]:  # every added check is a standard row, as init makes it
        c = by_id[cid]
        _, group, label, source, sev, db = ROWS[cid]
        assert (c["group"], c["label"], c["source"], c["severity"], c["dealbreaker"]) == (group, label, source, sev, db)
    rc, text = fill_obd(d, *scan)  # a rerun adds nothing more
    assert rc == 0, text
    assert ids(d) == after


def results(d):
    return {c["id"]: (c["status"], c["value"], c["detail"]) for c in checks(d)}


@pytest.fixture(scope="module")
def kestrel_baseline(tmp_path_factory):
    """fill-obd on the full Kestrel scorecard (newest scan and the test-drive log): the results to match."""
    d = tmp_path_factory.mktemp("baseline") / "car"
    shutil.copytree(purchase_kestrel.kestrel(), d)
    before = results(d)
    return d, before


@pytest.mark.parametrize("missing", list(ROWS))
def test_fill_obd_without_any_one_standard_check(data_home, tmp_path, kestrel_baseline, missing):
    """The Kestrel scorecard minus one standard check: fill-obd never crashes, the check it writes comes back with the
    same result as on the full scorecard, and every other check gets the same result too."""
    base_dir, base_before = kestrel_baseline
    full = tmp_path / "full"
    shutil.copytree(base_dir, full)
    assert fill_obd(full)[0] == 0
    want = results(full)
    d = tmp_path / "car"
    shutil.copytree(base_dir, d)
    sc = json.loads((d / "scorecard.json").read_text())
    assert missing in {c["id"] for c in sc["checks"]}
    sc["checks"] = [c for c in sc["checks"] if c["id"] != missing]
    (d / "scorecard.json").write_text(json.dumps(sc))
    rc, text = fill_obd(d)
    assert rc == 0, text
    got = results(d)
    assert len(ids(d)) == len(got)
    for cid, r in want.items():
        if cid == missing and want[cid] == base_before[cid]:
            continue  # fill-obd doesn't write it: whether it's added is not this test's business
        assert got.get(cid) == r, cid
