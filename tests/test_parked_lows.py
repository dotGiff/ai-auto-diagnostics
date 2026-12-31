"""Ticket 29: low findings parked from the 2026-12-14 bug sweep.

Every fixture here is made up: the golden fake car behind the fake adapter (tests/golden_cars.py), or a scan record
written by hand with invented values. Unknown is never "none".
"""

import json

import pytest

from autodiag import scan_data as sd
from autodiag.cli import main
from golden_cars import SCENARIOS
from test_partial_module_codes import (
    CAR,
    LISTING,
    ROSTER,
    fill_listing,
    listing,  # noqa: F401  (fixture)
    run_json,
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


# ----------------------------------------------------------------------------- purchase (tickets 22, 24)


def test_history_checklist_asks_about_repairs_for_a_symptom():
    from autodiag.purchase import previsit as pv
    from test_previsit_symptom import PART, SYMPTOM, card

    items = {h["id"]: h for h in pv.history_checklist(card(PART, SYMPTOM))}
    assert items["model_cvt"]["item"] == "Records: CVT transmission"
    assert (
        items["model_cvt"]["look_for"]
        == "Proof of work, or report entries about it. Known problem: Judder and slipping"
    )
    assert items["model_vibration"]["item"] == "Any repair for vibration when accelerating"
    assert items["model_vibration"]["look_for"] == (
        "Receipts or report entries for work on it, and whether the seller has noticed it. "
        "Known problem: Felt at 40 mph"
    )


MISMATCH_VIN = "3FAFAKE01CR123456"  # made-up, allow-listed, valid check digit: 'C' at 10 with a letter at 7 is 2012


def test_init_vin_runs_the_year_check(data_home, capsys):
    assert (
        main(
            [
                "scorecard",
                "init",
                LISTING,
                "--year",
                "2015",
                "--make",
                "Fixture",
                "--model",
                "Car",
                "--vin",
                MISMATCH_VIN,
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "  warning: VIN says 2012, listing says 2015: the model research may be for the wrong car" in out
    sc = json.loads((data_home / "listings" / LISTING / "scorecard.json").read_text(encoding="utf-8"))
    ch = {c["id"]: c for c in sc["checks"]}["vin_match"]
    assert ch["year_warning"] == "VIN says 2012, listing says 2015: the model research may be for the wrong car"
    assert ch["status"] == "pending"


def test_init_vin_with_a_matching_year_warns_nothing(data_home, capsys):
    assert (
        main(
            [
                "scorecard",
                "init",
                LISTING,
                "--year",
                "2012",
                "--make",
                "Fixture",
                "--model",
                "Car",
                "--vin",
                MISMATCH_VIN,
            ]
        )
        == 0
    )
    assert "warning" not in capsys.readouterr().out


def test_scanned_vin_shows_the_last_6_only(listing, capsys, data_home):  # noqa: F811
    from golden_cars import VIN

    folder = data_home / "listings" / LISTING
    scan_into(folder, SCENARIOS["can11_spark"])
    text = run_text(capsys, "scorecard", "fill-obd", LISTING)
    data = run_json(capsys, "scorecard", "fill-obd", LISTING)
    sc = json.loads((folder / "scorecard.json").read_text(encoding="utf-8"))
    ch = {c["id"]: c for c in sc["checks"]}["vin_match"]
    assert ch["value"] == "…" + VIN[-6:]
    assert f"  vin_match          pending → pending  (…{VIN[-6:]})" in text.splitlines()
    assert {c["id"]: c for c in data["checks"]}["vin_match"]["value"] == "…" + VIN[-6:]
    assert VIN not in text and VIN not in json.dumps(data)
    assert sc["vehicle"]["vin"] == VIN  # kept whole for the compare


def test_a_mismatched_vin_detail_shows_the_last_6_only(listing, capsys, data_home):  # noqa: F811
    from golden_cars import VIN

    folder = data_home / "listings" / LISTING
    listed = "9ZZFAKE0XGA100023"  # made-up, allow-listed (the demo car's), valid check digit
    scan_into(folder, SCENARIOS["can11_spark"])  # before the VIN is on file: with it there, scan refuses this car
    assert main(["scorecard", "vin", LISTING, listed, "--source", "listing"]) == 0
    text = run_text(capsys, "scorecard", "fill-obd", LISTING)
    ch = {c["id"]: c for c in json.loads((folder / "scorecard.json").read_text())["checks"]}["vin_match"]
    assert (ch["status"], ch["value"]) == ("fail", "…" + VIN[-6:])
    assert ch["detail"] == f"The car reports …{VIN[-6:]}, but the listing says …{listed[-6:]}"
    assert VIN not in text and listed not in text


def test_an_older_scorecard_with_a_whole_vin_prints_the_last_6(listing, capsys, data_home):  # noqa: F811
    from golden_cars import VIN

    folder = data_home / "listings" / LISTING
    path = folder / "scorecard.json"
    sc = json.loads(path.read_text(encoding="utf-8"))
    for c in sc["checks"]:
        if c["id"] == "vin_match":
            c.update(status="fail", value=VIN, detail=f"The car reports {VIN}, but the listing says {MISMATCH_VIN}")
    path.write_text(json.dumps(sc), encoding="utf-8")
    data = run_json(capsys, "scorecard", "status", LISTING)
    ch = {c["id"]: c for c in data["checks"]}["vin_match"]
    assert ch["value"] == "…" + VIN[-6:]
    assert ch["detail"] == f"The car reports …{VIN[-6:]}, but the listing says …{MISMATCH_VIN[-6:]}"


def test_scan_copy_warning_checks_every_scan(listing, capsys, data_home):  # noqa: F811
    from golden_cars import VIN

    folder = data_home / "listings" / LISTING
    rec = scan_into(folder, SCENARIOS["can11_spark"])
    newer = {**rec, "file": "scan_2099-01-01_0900", "vin": MISMATCH_VIN}  # a later scan reads another VIN
    (folder / "scans" / "scan_2099-01-01_0900.json").write_text(json.dumps(newer), encoding="utf-8")
    code = main(["scorecard", "vin", LISTING, VIN, "--source", "listing"])
    out = capsys.readouterr()
    assert code == 0, out
    assert "this matches the scanned VIN" in out.out + out.err


# ----------------------------------------------------------------------------- other


@pytest.fixture
def demo_car(tmp_path, data_home):
    import shutil
    from pathlib import Path

    d = tmp_path / "demo-car"
    shutil.copytree(Path(__file__).resolve().parents[1] / "examples" / "demo-car", d)
    return d


def test_fill_obd_picks_a_json_only_scan(demo_car, capsys):
    text = run_text(capsys, "scorecard", "fill-obd", str(demo_car))
    assert text.splitlines()[0] == f"scan: {demo_car / 'scans' / 'scan_2026-10-12_1740.json'}"


def test_inspection_plan_on_the_demo_car_has_photo_steps(demo_car, capsys):
    text = run_text(capsys, "inspection", "plan", str(demo_car))
    assert text.splitlines()[0] == "2016 Example Demo Wagon: 15 photo steps"
    sc = json.loads((demo_car / "scorecard.json").read_text(encoding="utf-8"))
    assert {"oil_condition", "tires"} <= {c["id"] for c in sc["checks"]}
    assert len(sc["inspection"]["steps"]) == 15


# ----------------------------------------------------------------------------- QA fix round (2026-12-15)


def test_inspection_plan_names_each_check_it_adds(demo_car, capsys):
    text = run_text(capsys, "inspection", "plan", str(demo_car))
    added = [ln for ln in text.splitlines() if ln.startswith("added check: ")]
    assert "added check: oil_condition (pending)" in added
    assert "added check: tires (pending)" in added
    sc = json.loads((demo_car / "scorecard.json").read_text(encoding="utf-8"))
    assert all({c["id"]: c for c in sc["checks"]}[ln.split()[2]]["status"] == "pending" for ln in added)
    again = run_json(capsys, "inspection", "plan", str(demo_car))
    assert again["added_checks"] == []  # nothing left to add


def test_inspection_plan_json_lists_added_checks(demo_car, capsys):
    data = run_json(capsys, "inspection", "plan", str(demo_car))
    assert {"oil_condition", "tires"} <= set(data["added_checks"])
    assert run_json(capsys, "inspection", "status", str(demo_car))["added_checks"] == []


def test_inspection_plan_help_says_it_adds_missing_checks(capsys):
    with pytest.raises(SystemExit):
        main(["inspection", "--help"])
    assert "adding any standard photo check the scorecard lacks" in " ".join(capsys.readouterr().out.split())


def test_evap_per_list_line_names_the_silent_module(vehicle, capsys):
    scan_into(vehicle, tcm_silent("43 01 04 20"))
    lines = run_text(capsys, "evap", "scan", "--vehicle", CAR).splitlines()
    assert "  Stored     P0420 (no answer from TCM: more may be missing)" in lines
    assert "  Pending    unknown (no answer from TCM)" in lines
    assert not any("couldn't decode" in ln for ln in lines)


def test_evap_per_list_line_with_a_broken_reply_and_a_silent_module(vehicle, capsys):
    scan_into(vehicle, tcm_silent("43 01 04 20"))
    rewrite_scan(vehicle, **GARBLED_AND_SILENT)
    lines = run_text(capsys, "evap", "scan", "--vehicle", CAR).splitlines()
    assert "  Stored     P0420 (couldn't decode the rest; no answer from TCM: more may be missing)" in lines


@pytest.mark.parametrize(
    ("car", "condition"),
    [
        (lambda: tcm_silent("43 00"), "if TCM still doesn't answer"),
        (lambda: with_replies(SCENARIOS["can11_spark"], **{"03": {}, "07": {}}), "if no module answers again"),
    ],
    ids=["silent-tcm", "no-ecu"],
)
def test_misfire_next_step_follows_the_cause(vehicle, capsys, car, condition):
    scan_into(vehicle, car())
    data = run_json(capsys, "misfire", "check", "--vehicle", CAR)["details"]
    assert data["next"] == f"Re-scan (key on, engine off); {condition}, read codes with another scan tool."


def test_misfire_next_step_for_a_broken_reply_keeps_decode_wording():
    from autodiag.analysis.misfire import rescan_if

    rec = {"dtc_undecoded": ["03", "07"], "codes": {"stored": [], "pending": [], "permanent": []}}
    assert rescan_if(rec) == "if the code reply still won't decode"


def test_scorecard_set_vin_match_masks_a_full_vin(listing, capsys, data_home):  # noqa: F811
    from golden_cars import VIN

    folder = data_home / "listings" / LISTING
    out = run_text(capsys, "scorecard", "set", LISTING, "vin_match", "pass", "--value", VIN, "--detail", f"door {VIN}")
    data = run_json(capsys, "scorecard", "status", LISTING)
    raw = (folder / "scorecard.json").read_text(encoding="utf-8")
    assert f"…{VIN[-6:]}" in out and VIN not in out
    assert VIN not in raw
    ch = {c["id"]: c for c in data["checks"]}["vin_match"]
    assert (ch["value"], ch["detail"]) == (f"…{VIN[-6:]}", f"door …{VIN[-6:]}")


def test_scorecard_vin_change_says_it_differs_before_the_last_6(listing, capsys, data_home):  # noqa: F811
    first, second = "1FAFAK102WF123456", "1FAFAKE015F123456"  # made-up, allow-listed, same last 6
    assert main(["scorecard", "vin", LISTING, first, "--source", "listing"]) == 0
    capsys.readouterr()
    out = run_text(capsys, "scorecard", "vin", LISTING, second, "--source", "listing")
    assert "(was …123456 from listing, differs before the last 6 characters)" in out
    sc = json.loads((data_home / "listings" / LISTING / "scorecard.json").read_text(encoding="utf-8"))
    detail = {c["id"]: c for c in sc["checks"]}["vin_match"]["detail"]
    assert detail.startswith("VIN now …123456 (differs before the last 6 characters) from the listing")


@pytest.mark.parametrize(
    ("vin", "said"),
    [
        ("1FAFAKE0", "A VIN is 17 letters and digits"),
        ("3FAFAKE0XCR123456", "check digit (position 9) doesn't match"),
    ],
    ids=["format", "check-digit"],
)
def test_init_vin_is_validated_like_scorecard_vin(data_home, capsys, vin, said):
    argv = ["scorecard", "init", LISTING, "--year", "2015", "--make", "Fixture", "--model", "Car", "--vin", vin]
    assert main([*argv, "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "bad_vin" and said in err["cause"] and err["fix"]
    assert not (data_home / "listings" / LISTING).exists()


def test_init_vin_is_stored_upper_case_without_spaces(data_home, capsys):
    argv = ["scorecard", "init", LISTING, "--year", "2016", "--make", "Fixture", "--model", "Car"]
    assert main([*argv, "--vin", "9zz-fake0xga 100023"]) == 0
    sc = json.loads((data_home / "listings" / LISTING / "scorecard.json").read_text(encoding="utf-8"))
    assert sc["vehicle"]["vin"] == "9ZZFAKE0XGA100023"
