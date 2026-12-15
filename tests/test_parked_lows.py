"""Ticket 29: low findings parked from the 2026-12-14 bug sweep.

Every fixture here is made up: the golden fake car behind the fake adapter (tests/golden_cars.py), or a scan record
written by hand with invented values. Unknown is never "none".
"""

import json

import pytest

from autodiag import scan_data as sd
from golden_cars import SCENARIOS
from test_partial_module_codes import (
    CAR,
    LISTING,
    ROSTER,
    fill_listing,
    listing,  # noqa: F401  (fixture)
    run_text,
    scan_into,
    silent_tcm_rec,
    tcm_silent,
    with_replies,
)

# ----------------------------------------------------------------------------- wording: ticket 16 readers


def test_scorecard_says_stored_none_pending_unknown(listing, capsys, data_home):  # noqa: F811
    car = SCENARIOS["can11_spark"]  # both modules answer 03 with no code; only the PCM answers 07
    car = with_replies(car, **{"03": {"7E8": "43 00", "7E9": "43 00"}, "07": {"7E8": car["replies"]["07"]["7E8"]}})
    ch = fill_listing(capsys, data_home, car)["stored_codes"]
    assert (ch["status"], ch["value"]) == ("pending", None)
    assert (
        ch["detail"] == "No stored codes; pending codes unknown (no answer from TCM). Read them with another scan tool"
    )
    assert ch["incomplete"] is True


@pytest.fixture
def vehicle(data_home, monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    vdir = data_home / "vehicles" / CAR
    vdir.mkdir()
    return vdir


def rewrite_scan(vdir, **changes):
    """Edit the vehicle's one scan record by hand (invented values) and drop its .md, so readers use the record."""
    js = next((vdir / "scans").glob("scan_*.json"))
    rec = {**json.loads(js.read_text(encoding="utf-8")), **changes}
    js.write_text(json.dumps(rec), encoding="utf-8")
    for md in (vdir / "scans").glob("scan_*.md"):
        md.unlink()
    return rec


def test_report_car_file_shows_the_codes_a_broken_reply_gave(vehicle, capsys):
    rec = scan_into(vehicle, SCENARIOS["can11_spark"])
    raw = {**rec["raw_dtc"], "03": ["7E8 04 43 01 04 20", "CAN ERROR"]}
    replies = {k: v for k, v in rec["raw_replies"].items() if k != "0100"}  # no roster: the reply alone is the gap
    rewrite_scan(
        vehicle, raw_dtc=raw, raw_replies=replies, dtc_undecoded=["03"], codes={**rec["codes"], "stored": ["P0420"]}
    )
    run_text(capsys, "report", CAR)
    car_file = (vehicle / "reports" / "car-file.md").read_text(encoding="utf-8")
    status = next(ln for ln in car_file.splitlines() if ln.startswith("**Status:**"))
    assert status.startswith("**Status:** 1 stored (P0420; the rest couldn't be decoded), no pending, "), status
    assert "- Stored: P0420; the rest couldn't be decoded: more may be missing" in car_file.splitlines()
    assert "Stored: not read (unknown)" not in car_file


def test_clear_check_evidence_with_only_pending_unknown_keeps_the_permanent_check():
    from autodiag.analysis import clear_check as cc

    rec = silent_tcm_rec(km=5000, warmups=120)
    rec["dtc_undecoded"] = ["07"]
    rec["raw_dtc"]["03"] = ["7E8 02 43 00", "7E9 02 43 00"]
    rec["codes"]["stored"] = []
    r = cc.verdict(rec)
    assert r["evidence"][-1] == "Pending codes not read from TCM (no answer): unknown, not none"
    assert not any("can't be checked" in e for e in r["evidence"])


def test_clear_check_evidence_with_stored_unknown_still_says_permanent_cant_be_checked():
    from autodiag.analysis import clear_check as cc

    r = cc.verdict(silent_tcm_rec(km=5000, warmups=120))
    assert r["evidence"][-1] == (
        "Stored and pending codes not read from TCM (no answer): permanent codes with no stored code can't be checked"
    )


def test_cue_stats_says_no_ecu_answered(vehicle, capsys):
    scan_into(vehicle, with_replies(SCENARIOS["can11_spark"], **{"03": {}, "07": {}}))
    text = run_text(capsys, "cue", "--stats", "--vehicle", CAR)
    assert (
        "Stored codes unknown: no ECU answered. Pending codes unknown: no ECU answered. 1 permanent code: P0420."
        in (text)
    )
    assert "unreadable" not in text


GARBLED_AND_SILENT = {  # the PCM's 03 reply broke off and the TCM on the roster sent nothing
    "dtc_undecoded": ["03"],
    "raw_dtc": {"03": ["7E8 04 43 01 04 20", "CAN ERROR"]},
    "raw_replies": ROSTER,
    "codes": {"stored": ["P0420"], "pending": [], "permanent": []},
}


def test_code_gaps_names_a_broken_reply_and_a_silent_module_together():
    gaps = sd.code_gaps(GARBLED_AND_SILENT)
    assert gaps == {"stored": "the scan couldn't decode the reply; no answer from TCM"}
    assert sd.not_read_from(gaps) == {"stored": ["TCM"]}
    assert sd.code_gaps_text(gaps, {"stored": ["P0420"]}) == [
        "Stored codes unreadable (the scan couldn't decode the reply), and not read from TCM (no answer): unknown, "
        "not none. The stored codes shown are the ones read."
    ]
    assert sd.unreadable_text({"stored"}, GARBLED_AND_SILENT) == (
        "stored codes unreadable (the scan couldn't decode the reply), and not read from TCM (no answer)"
    )


def test_cue_stats_with_a_broken_reply_and_a_silent_module_names_both(vehicle, capsys):
    rec = scan_into(vehicle, tcm_silent("43 01 04 20"))
    rewrite_scan(vehicle, raw_dtc={**rec["raw_dtc"], "03": GARBLED_AND_SILENT["raw_dtc"]["03"]})
    text = run_text(capsys, "cue", "--stats", "--vehicle", CAR)
    assert "Stored codes unreadable." in text
    assert "Stored and pending codes: no answer from TCM." in text


def test_scorecard_with_a_broken_reply_and_a_silent_module_names_both(listing, capsys, data_home):  # noqa: F811
    car = tcm_silent("43 00")
    car = with_replies(car, **{"03": {"7E8": "43 00"}})
    folder = data_home / "listings" / LISTING
    rec = scan_into(folder, car)
    rewrite_scan(folder, raw_dtc={**rec["raw_dtc"], "03": ["7E8 02 43 00", "CAN ERROR"]})  # .json only now
    run_text(capsys, "scorecard", "fill-obd", LISTING)
    ch = {c["id"]: c for c in json.loads((folder / "scorecard.json").read_text())["checks"]}["stored_codes"]
    assert ch["status"] == "pending"
    assert ch["detail"] == (
        "The car answered, but its code reply couldn't be decoded and no answer from TCM: codes unknown. "
        "Read them with another scan tool"
    )


SILENT_TOO = "stored and pending codes not read from TCM (no answer)"


def test_analysis_readers_name_the_silent_module(vehicle, capsys):
    scan_into(vehicle, tcm_silent("43 00"))
    texts = {}
    for argv in (
        ["catalyst", "--vehicle", CAR],
        ["evap", "scan", "--vehicle", CAR],
        ["misfire", "check", "--vehicle", CAR],
    ):
        texts[argv[0]] = run_text(capsys, *argv)
    lines = texts["catalyst"].splitlines()
    assert f"Codes: {SILENT_TOO}, so catalyst codes can't be ruled out." in lines
    assert (
        f"  Misfires: NOT clear. No misfire counts flagged, but {SILENT_TOO}, so misfires can't be ruled out." in lines
    )
    assert f"• Codes: {SILENT_TOO}" in texts["evap"].splitlines()
    assert f"No misfire counts flagged, but {SILENT_TOO}, so misfires can't be ruled out." in texts["misfire"]
    for name, text in texts.items():
        assert "couldn't decode the reply" not in text, name


def test_converter_gate_names_the_silent_module(vehicle):
    from autodiag.analysis import converter_gate

    g = converter_gate.gate(vehicle, scans=[silent_tcm_rec()])
    assert (
        f"newest scan (scan_synthetic): {SILENT_TOO}, so lean/rich codes can't be ruled out: re-scan, or read codes "
        "with another tool" in g["lean"]["reasons"]
    )
    assert "couldn't decode" not in json.dumps(g)


def test_fix_check_names_the_silent_module(tmp_path):
    import shutil

    from autodiag.analysis import fix_check
    from test_fix_check import FIX

    d = tmp_path / "held"
    shutil.copytree(FIX / "held", d)
    latest = sorted((d / "scans").glob("scan_*.json"))[-1]
    rec = json.loads(latest.read_text())
    rec.update(
        dtc_undecoded=["03", "07"],
        raw_dtc={**(rec.get("raw_dtc") or {}), "03": ["7E8 02 43 00"], "07": ["7E8 02 47 00"]},
        raw_replies={**(rec.get("raw_replies") or {}), "0100": ROSTER["0100"]},
    )
    latest.write_text(json.dumps(rec))
    res = fix_check.evaluate(d, fix_check.pick_fix(fix_check.load_fixes(d)))
    assert {c["reason"] for c in res["codes"]} == {"codes_unreadable"}
    for c in res["codes"]:
        assert c["text"] == f"can't tell: in the latest scan, {SILENT_TOO}, so a returned code would not show."
