"""Ticket 16: the engine module answers Mode 03/07 and a second module (TCM) does not.

Every reader shows the codes read from the modules that answered and names the silent one as not read: scan,
triage, clear-check, report (car file), scorecard and `cue --stats` agree. Unknown is never "none". The car is the
golden fake car (tests/golden_cars.py) behind the byte-level fake adapter; nothing here talks to a car.
"""

import contextlib
import io
import json
from pathlib import Path

import pytest

from autodiag import scan_data as sd
from autodiag.adapter import session
from autodiag.capture import scan as scan_mod
from autodiag.cli import main
from fake_car import FakeCar
from golden_cars import SCENARIOS

CAR = "fixture-car"
LISTING = "fixture-listing"


def tcm_silent(pcm_stored):
    """can11_spark with the TCM on the 0100 roster but silent on Modes 03 and 07; the PCM's 03 reply given."""
    car = {**SCENARIOS["can11_spark"]}
    replies = {**car["replies"]}
    replies["03"] = {"7E8": pcm_stored}
    replies["07"] = {"7E8": replies["07"]["7E8"]}
    car["replies"] = replies
    return car


def scan_into(folder: Path, car) -> dict:
    fake = FakeCar(car)
    with contextlib.redirect_stdout(io.StringIO()):
        _, js = scan_mod.scan(session.Elm(fake, fake.port, 38400), folder)
    return json.loads(js.read_text(encoding="utf-8"))


def run_json(capsys, *argv):
    code = main([*argv, "--json"])
    out = capsys.readouterr().out
    assert code == 0, out
    return json.loads(out)


def run_text(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    assert code == 0, out
    return out.out + out.err


@pytest.fixture(params=["43 01 04 20", "43 00"], ids=["pcm-P0420", "pcm-none"])
def partial(request, data_home, capsys, monkeypatch):
    """A vehicle and a listing, each with one scan of the partial car. -> (record, PCM stored codes)."""
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    vdir = data_home / "vehicles" / CAR
    vdir.mkdir()
    rec = scan_into(vdir, tcm_silent(request.param))
    assert main(["scorecard", "init", LISTING, "--year", "2014", "--make", "Fixture", "--model", "Car"]) == 0
    scan_into(data_home / "listings" / LISTING, tcm_silent(request.param))
    capsys.readouterr()
    return rec, rec["codes"]["stored"]


def test_scan_record_keeps_the_pcm_codes_and_marks_the_lists_unknown(partial):
    rec, stored = partial
    assert rec["dtc_undecoded"] == ["03", "07"]
    assert sd.silent_ecus(rec, "stored") == sd.silent_ecus(rec, "pending") == ["TCM"]
    assert sd.silent_ecus(rec, "permanent") == []
    assert sd.code_gaps(rec) == {"stored": "no answer from TCM", "pending": "no answer from TCM"}
    assert stored in ([], ["P0420"])


def test_triage_shows_pcm_codes_and_names_the_silent_module(partial, capsys, data_home):
    rec, stored = partial
    scan = next((data_home / "vehicles" / CAR / "scans").glob("scan_*.json"))
    data = run_json(capsys, "triage", str(scan))
    assert data["unread"] == ["stored", "pending"]
    assert data["not_read_from"] == {"stored": ["TCM"], "pending": ["TCM"]}
    assert data["no_codes"] is None
    found = {c["code"]: c["found_in"] for c in data["codes"]}
    assert found["P0420"] == (["stored", "permanent"] if stored else ["permanent"])
    text = run_text(capsys, "triage", str(scan))
    assert "Stored and pending codes not read from TCM (no answer): unknown, not none." in text
    assert "Codes not read: stored, pending" not in text


def test_clear_check_names_the_silent_module(partial, capsys):
    data = run_json(capsys, "clear-check", "--vehicle", CAR)["details"]
    assert data["codes_unreadable"] == ["pending", "stored"]
    assert data["codes_not_read_from"] == {"stored": ["TCM"], "pending": ["TCM"]}
    text = run_text(capsys, "clear-check", "--vehicle", CAR)
    assert "Stored and pending codes not read from TCM (no answer)" in text
    assert "couldn't decode" not in text


def test_report_shows_pcm_codes_and_names_the_silent_module(partial, capsys, data_home):
    _, stored = partial
    run_text(capsys, "report", CAR)
    car_file = (data_home / "vehicles" / CAR / "reports" / "car-file.md").read_text(encoding="utf-8")
    status = next(ln for ln in car_file.splitlines() if ln.startswith("**Status:**"))
    if stored:
        assert "1 stored (P0420; no answer from TCM)" in status, status
        assert "- Stored: P0420; not read from TCM (no answer): unknown, not none" in car_file
    else:
        assert "stored unknown (no answer from TCM)" in status, status
        assert "- Stored: none from the modules that answered; not read from TCM (no answer): unknown" in car_file
    assert "pending unknown (no answer from TCM)" in status, status
    assert "stored not read" not in status and "no stored" not in status
    assert "- Pending: none from the modules that answered; not read from TCM (no answer): unknown" in car_file


def test_scorecard_keeps_pcm_codes_and_never_passes_unknown(partial, capsys, data_home):
    _, stored = partial
    run_text(capsys, "scorecard", "fill-obd", LISTING)
    sc = json.loads((data_home / "listings" / LISTING / "scorecard.json").read_text(encoding="utf-8"))
    ch = {c["id"]: c for c in sc["checks"]}["stored_codes"]
    assert ch["incomplete"] is True
    if stored:
        assert ch["status"] == "fail"
        assert "P0420" in ch["value"] and "no answer from TCM" in ch["value"], ch
    else:
        assert ch["status"] == "pending", ch  # never "pass" / "none"
        assert "no answer from TCM" in ch["detail"], ch


def test_cue_stats_shows_pcm_codes_and_names_the_silent_module(partial, capsys):
    _, stored = partial
    text = run_text(capsys, "cue", "--stats", "--vehicle", CAR)
    assert ("1 stored code: P0420." if stored else "No stored codes from the modules that answered.") in text
    assert "Stored and pending codes: no answer from TCM." in text
    assert "unreadable" not in text


def test_scan_markdown_shows_pcm_codes_and_names_the_silent_module(partial, data_home):
    _, stored = partial
    md = next((data_home / "vehicles" / CAR / "scans").glob("scan_*.md")).read_text(encoding="utf-8")
    line = next(ln for ln in md.splitlines() if ln.startswith("Stored (confirmed)"))
    assert line.split(None, 2)[2] == f"PCM: {'P0420' if stored else 'none'}; no answer from TCM (codes unknown)"


ROSTER = {"0100": ["7E8 06 41 00 BF BB 80 13", "7E9 06 41 00 88 18 00 00"]}


@pytest.mark.parametrize(
    "rec, gaps",
    [
        (
            {"dtc_undecoded": ["03"], "raw_dtc": {"03": ["7E8 04 43 01 04 20"]}, "raw_replies": ROSTER},
            "no answer from TCM",
        ),
        ({"dtc_undecoded": ["03"], "raw_dtc": {"03": ["NO DATA"]}, "raw_replies": ROSTER}, "no ECU answered"),
        ({"dtc_undecoded": ["03"], "raw_dtc": {"03": ["7E8 04 43 01 04 20", "CAN ERROR"]}}, sd.DECODE_GAP),
        ({"dtc_undecoded": ["03"], "raw_dtc": {}, "not_read": ["codes"]}, "the scan stopped before it was read"),
        ({"dtc_undecoded": ["03"]}, sd.DECODE_GAP),  # no raw replies kept: the old wording
    ],
    ids=["silent-module", "nobody", "bad-reply", "stopped", "no-raw"],
)
def test_code_gaps_names_each_cause(rec, gaps):
    assert sd.code_gaps(rec) == {"stored": gaps}
    assert sd.code_gaps({"dtc_undecoded": []}) == {}


# QA round on ticket 16: the clear-check and scorecard sentences around an unread list, checked as whole text.

DONE = {
    "MISFIRE_MONITORING": "complete",
    "CATALYST_MONITORING": "complete",
    "EVAPORATIVE_SYSTEM_MONITORING": "complete",
}


def silent_tcm_rec(km=None, warmups=None, readiness=DONE, not_read=()):
    """A scan record: the PCM sent P0420 on 03 and nothing on 07, the TCM (on the roster) answered neither."""
    return {
        "file": "scan_synthetic",
        "taken_at": "2026-12-02T09:00",
        "since_clear": {"distance_km": km, "warmups": warmups, "minutes": None},
        "readiness": dict(readiness),
        "codes": {"stored": ["P0420"], "pending": [], "permanent": []},
        "dtc_undecoded": ["03", "07"],
        "raw_dtc": {"03": ["7E8 04 43 01 04 20"], "07": ["7E8 02 47 00"]},
        "raw_replies": ROSTER,
        "not_read": list(not_read),
    }


def test_clear_check_not_judged_reads_as_a_sentence():
    from autodiag.analysis import clear_check as cc

    r = cc.verdict(silent_tcm_rec(km=5000, warmups=120))
    assert r["verdict"] == "not_judged"
    assert r["text"]["buyer"] == (
        "Not judged: the counters say 3,107 mi and 120 warm-ups since the last clear, but this scan couldn't read "
        "the stored and pending codes from TCM (no answer), so a fault or a recent clear may not show. "
        "Re-scan with the key on."
    )


def test_clear_check_not_judged_with_monitors_too_reads_as_a_sentence():
    from autodiag.analysis import clear_check as cc

    r = cc.verdict(silent_tcm_rec(km=5000, warmups=120, readiness={}, not_read=["readiness"]))
    assert r["verdict"] == "not_judged"
    assert (
        "but this scan couldn't read the stored and pending codes from TCM (no answer) and the monitor status, "
        in (r["text"]["buyer"])
    )


def test_clear_check_unknown_reads_as_a_sentence():
    from autodiag.analysis import clear_check as cc

    r = cc.verdict(silent_tcm_rec(readiness={**DONE, "CATALYST_MONITORING": "incomplete"}))
    assert r["verdict"] == "unknown"
    assert r["text"]["buyer"] == (
        "Can't tell if the codes were cleared: the car doesn't report miles since the clear, some monitors aren't "
        "done, and this scan couldn't read the stored and pending codes from TCM (no answer)."
    )


def test_clear_check_unknown_names_a_bad_reply_as_a_sentence():
    from autodiag.analysis import clear_check as cc

    rec = silent_tcm_rec(readiness={**DONE, "CATALYST_MONITORING": "incomplete"})
    rec["raw_dtc"]["03"] = ["7E8 04 43 01 04 20", "CAN ERROR"]
    rec["dtc_undecoded"] = ["03"]
    assert cc.verdict(rec)["text"]["buyer"].endswith(
        "and this scan couldn't read the stored codes (the reply couldn't be decoded; no answer from TCM)."
    )  # the TCM on the roster sent nothing as well: both causes named (ticket 29)


def fill_listing(capsys, data_home, car):
    """Scan the listing (replacing any earlier scan) and fill its scorecard. -> {check id: check}."""
    folder = data_home / "listings" / LISTING
    for f in (folder / "scans").glob("scan_*"):
        f.unlink()
    scan_into(folder, car)
    run_text(capsys, "scorecard", "fill-obd", LISTING)
    sc = json.loads((folder / "scorecard.json").read_text(encoding="utf-8"))
    return {c["id"]: c for c in sc["checks"]}


def with_replies(car, **modes):
    return {**car, "replies": {**car["replies"], **modes}}


@pytest.fixture
def listing(data_home, capsys, monkeypatch):
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    assert main(["scorecard", "init", LISTING, "--year", "2014", "--make", "Fixture", "--model", "Car"]) == 0
    capsys.readouterr()


def test_scorecard_scan_note_reads_as_a_sentence(listing, capsys, data_home):
    first = fill_listing(capsys, data_home, SCENARIOS["can11_spark"])["codes_not_cleared"]
    assert first["status"] != "pending"
    old = with_replies(  # old counters (5,000 km, 120 warm-ups), monitors done but evap, a silent TCM: not judged
        tcm_silent("43 01 04 20"),
        **{
            "0131": {"7E8": "41 31 13 88"},
            "0130": {"7E8": "41 30 78"},
            "0101": {"7E8": "41 01 83 07 E5 04", "7E9": "41 01 00 00 00 00"},
        },
    )
    ch = fill_listing(capsys, data_home, old)["codes_not_cleared"]
    assert (ch["status"], ch["value"]) == (first["status"], first["value"])
    assert ch["scan_note"].endswith(
        " couldn't read the stored and pending codes from TCM (no answer); kept previous result"
    ), ch["scan_note"]


def test_scorecard_puts_the_silent_note_on_the_pending_list_only(listing, capsys, data_home):
    car = SCENARIOS["can11_spark"]  # both modules answer 03 (PCM P0420, TCM none); only the PCM answers 07
    car = with_replies(
        car, **{"03": {"7E8": "43 01 04 20", "7E9": "43 00"}, "07": {"7E8": car["replies"]["07"]["7E8"]}}
    )
    ch = fill_listing(capsys, data_home, car)["stored_codes"]
    assert ch["status"] == "fail"
    assert ch["value"] == "P0420"
    assert ch["detail"] == (
        "Stored: P0420; pending: none from the modules that answered (no answer from TCM: more may be missing)"
    )


def test_scorecard_no_ecu_answered_never_says_the_car_answered(listing, capsys, data_home):
    car = with_replies(SCENARIOS["can11_spark"], **{"03": {}, "07": {}})
    ch = fill_listing(capsys, data_home, car)["stored_codes"]
    assert ch["status"] == "pending"
    assert ch["detail"] == "No ECU answered the code read: codes unknown. Read them with another scan tool"
