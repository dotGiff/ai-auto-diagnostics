"""The purchase scorecard on scans it couldn't fully read: unknown is never "none", never "clean".

Ported from the old repo, scorecard parts only (the scan and analysis parts moved with slices 4 and 5):
test_obd_tool.py ScorecardUndecoded, ReviewConsumers.test_scorecard_pending_code_plus_unreadable_stored_is_not_warn,
ReviewPartialDecodes.test_scorecard_partial_stored_is_marked_and_provisional and
test_compare_handoff_sheet_keep_the_marker; test_module_codes.py NotReadReaders' fill-obd tests (the old NoConnect
and MidCrash fakes are the new fake scan stopped at 0120 and 0600).

New in slice 6: a scan that stopped in its code read (`not_read: codes`, slice 4d), the clear check's `not_judged`
verdict (slice 5), and fill-obd given a scan's .json.
"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_module_codes  # module import: pytest must not collect its TestCase here again
from autodiag.analysis import clear_check
from autodiag.purchase import compare, handoff, scorecard
from autodiag.scan_data import load_scan

STEM = "scan_2026-12-02_0900"
NONE_CLAIMS = ("none found", "None found", "No stored or pending codes", "codes: none", "(none)")


def card(**listing):
    return {
        "vehicle": {"year": 2014, "make": "Ford", "model": "Kestrel"},
        "listing": {"asking_price": 5000, **listing},
        "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS],
    }


def blank_scan(**kw):
    scan = {
        "vin": None,
        "dtcs": {"stored": [], "pending": [], "permanent": []},
        "dtcs_undecoded": [],
        "mil": None,
        "monitors": {},
        "distance_km": None,
        "warmups": None,
        "minutes_since_clear": None,
        "calid": None,
        "cvn": None,
        "mode06": [],
        "date": None,
    }
    scan.update(kw)
    return scan


def save_scan(d, stop_at, modules=False):
    """A fake-adapter scan (stopped at `stop_at`, or a full read for None) saved as <d>/scans/<STEM>.md + .json."""
    md, rec, _ = test_module_codes.ScanWithModules().run_scan(modules=modules, stop_at=stop_at)
    (d / "scans").mkdir(parents=True, exist_ok=True)
    (d / "scans" / f"{STEM}.md").write_text(md, encoding="utf-8")
    rec["file"] = STEM
    (d / "scans" / f"{STEM}.json").write_text(json.dumps(rec), encoding="utf-8")
    return d / "scans" / f"{STEM}.md"


def fill(d, sc, scan_p):
    (d / "scorecard.json").write_text(json.dumps(sc), encoding="utf-8")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        scorecard.cmd_fill_obd(mock.Mock(dir=str(d), scan=str(scan_p), log=None))
    return json.loads((d / "scorecard.json").read_text(encoding="utf-8")), out.getvalue()


def every_text(d, sc):
    """What a person reads from this scorecard: status --all, the offer sheet and the mechanic handoff."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        scorecard.cmd_status(mock.Mock(dir=str(d), all=True))
    sheet = scorecard.sheet_text(scorecard.sheet_data(sc))
    h = handoff.handoff_data(sc, d)
    return "\n".join((out.getvalue(), sheet, handoff.handoff_text(h), handoff.handoff_html(h, "t"))), h


# ----------------------------------------------------------------------------- ported
class ScorecardUndecoded(unittest.TestCase):
    """#39: a purchase check must not pass 'no stored or pending codes' on a reply it couldn't decode."""

    def test_undecoded_codes_stay_pending(self):
        md = (
            "# Scan 2026-12-02_1200\nStored (confirmed)   couldn't decode (reply under Raw DTC replies; codes "
            "unknown, NOT none)\nPending              couldn't decode (reply under Raw DTC replies; codes "
            "unknown, NOT none)\nPermanent            couldn't decode (reply under Raw DTC replies; codes "
            "unknown, NOT none)\n"
        )
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "scan_2026-12-02_1200.md"
            f.write_text(md, encoding="utf-8")
            scan = scorecard.parse_scan(f)
        self.assertEqual(scan["dtcs_undecoded"], ["stored", "pending", "permanent"])
        sc = {"vehicle": {}, "listing": {}, "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]}
        scorecard.apply_scan(sc, scan, 1)
        cm = scorecard.check_map(sc)
        self.assertEqual(cm["stored_codes"]["status"], "pending")
        self.assertEqual(cm["permanent_codes"]["status"], "pending")

    def test_scorecard_pending_code_plus_unreadable_stored_is_not_warn(self):
        sc = {"vehicle": {}, "listing": {}, "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]}
        scorecard.apply_scan(
            sc, blank_scan(dtcs={"stored": [], "pending": ["P0442"], "permanent": []}, dtcs_undecoded=["stored"]), 1
        )
        c = scorecard.check_map(sc)["stored_codes"]
        self.assertEqual(c["status"], "pending")
        self.assertIn("P0442", c["detail"])


class ReviewPartialDecodes(unittest.TestCase):
    """Round-2 review of #39: a code list that decoded only partly is never shown or used as complete."""

    def scorecard(self, stored, undecoded, permanent=()):
        sc = {
            "vehicle": {},
            "listing": {"asking_price": 5000},
            "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS],
        }
        scan = blank_scan(
            dtcs={"stored": list(stored), "pending": [], "permanent": list(permanent)}, dtcs_undecoded=list(undecoded)
        )
        scorecard.apply_scan(sc, scan, 1)
        return sc

    def test_scorecard_partial_stored_is_marked_and_provisional(self):
        sc = self.scorecard(["P0430", "P0457"], ["stored"])
        c = scorecard.check_map(sc)["stored_codes"]
        self.assertEqual(c["status"], "fail")
        self.assertTrue(c["incomplete"])
        self.assertEqual(c["value"], "P0430, P0457 " + scorecard.PARTIAL)
        self.assertIn(scorecard.PARTIAL, c["detail"])
        full = scorecard.check_map(self.scorecard(["P0430", "P0457"], []))["stored_codes"]
        self.assertEqual((full["value"], full["incomplete"]), ("P0430, P0457", False))  # control
        p = scorecard.check_map(self.scorecard([], [], permanent=["P0455"]))["permanent_codes"]
        self.assertNotIn(scorecard.PARTIAL, p["value"])
        p = scorecard.check_map(self.scorecard([], ["permanent"], permanent=["P0455"]))["permanent_codes"]
        self.assertEqual(p["value"], "1 permanent " + scorecard.PARTIAL)

    def test_compare_handoff_sheet_keep_the_marker(self):
        sc = self.scorecard(["P0430", "P0457"], ["stored"])
        row = compare.car("x", sc)
        self.assertIn(row["status"], ("provisional", "walk_away"))
        self.assertTrue(any("code list incomplete" in w for w in row["pending"]), row["pending"])
        full = compare.car("x", self.scorecard(["P0430", "P0457"], []))
        self.assertFalse(any("code list incomplete" in w for w in full["pending"]))
        h = handoff.handoff_text(handoff.handoff_data(sc))
        self.assertIn(scorecard.PARTIAL, h)
        g = scorecard.compute_grade(sc)
        shown, _ = scorecard.sheet_flags(sc, g, limit=10)
        st = [f for f in shown if f["id"] == "stored_codes"]
        self.assertTrue(st and scorecard.PARTIAL in st[0]["value"], shown)


class NotReadReaders(unittest.TestCase):
    """A scan saved after the decoded read was skipped or stopped must not downgrade decided checks (#80 review 2)."""

    DECIDED = {
        "catalyst_b2": ("fail", "0.900 / 0.750"),
        "catalyst_b1": ("pass", "0.300 / 0.750"),
        "evap": ("fail", "fail"),
        "cam_timing": ("pass", "0.5–1.0° error"),
        "misfires": ("pass", "0 / 0"),
        "readiness": ("pass", "8/8 complete"),
        "mil_off": ("pass", "off"),
        "codes_not_cleared": ("pass", "1,200 mi · 60 warm-ups"),
    }

    def fill(self, d, scan_p, decided):
        sc = {"vehicle": {}, "listing": {}, "checks": [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]}
        C = scorecard.check_map(sc)
        for cid, (st, val) in decided.items():
            scorecard.setc(C[cid], st, val, "earlier scan")
        sc, out = fill(d, sc, scan_p)
        return scorecard.check_map(sc), out

    def test_fill_obd_keeps_decided_checks_when_nothing_was_read(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            C, out = self.fill(d, save_scan(d, "0120", modules=True), self.DECIDED)
            for cid, (st, val) in self.DECIDED.items():
                self.assertEqual((C[cid]["status"], C[cid]["value"]), (st, val), cid)
                self.assertIn("couldn't read", C[cid]["scan_note"], cid)
                self.assertIn("kept previous result", C[cid]["scan_note"], cid)
            self.assertIn("Mode 06", C["catalyst_b2"]["scan_note"])
            self.assertEqual(C["stored_codes"]["status"], "fail")  # engine codes were read: still used
            self.assertIn("kept:", out)
            # the scan's own bank 2 catalyst code (P0430) says two banks; an unread Mode 06 alone saves no count
            self.assertEqual(json.loads((d / "scorecard.json").read_text())["vehicle"]["banks"], 2)

    def test_fill_obd_mid_crash_keeps_mode06_checks_only(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            C, _ = self.fill(d, save_scan(d, "0600", modules=True), self.DECIDED)
            for cid in ("catalyst_b2", "catalyst_b1", "evap", "cam_timing", "misfires"):
                self.assertEqual(C[cid]["status"], self.DECIDED[cid][0], cid)


# ----------------------------------------------------------------------------- new in slice 6
class StoppedInCodes(unittest.TestCase):
    """A scan that stopped before it read the codes (`not_read` starts at `codes`): every code line says not read."""

    def test_fresh_card_says_not_read_never_none(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            sc, _ = fill(d, card(), save_scan(d, "03"))
            C = scorecard.check_map(sc)
            self.assertFalse([c["id"] for c in sc["checks"] if c["status"] == "pass"])
            for cid in ("stored_codes", "permanent_codes"):
                self.assertEqual(C[cid]["status"], "pending", cid)
                self.assertIn("not read", C[cid]["detail"].lower(), cid)
                self.assertNotIn("couldn't be decoded", C[cid]["detail"], cid)
            text, h = every_text(d, sc)
            for claim in NONE_CLAIMS:
                self.assertNotIn(claim, text)
            self.assertFalse(h["cleared"])
            self.assertIn("couldn't read", text)

    def test_decided_code_checks_are_kept_with_a_note(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            sc = card()
            C = scorecard.check_map(sc)
            scorecard.setc(C["stored_codes"], "fail", "P0420", "Stored: P0420")
            C["stored_codes"].update(codes=["P0420"], pending_codes=[])
            scorecard.setc(C["permanent_codes"], "pass", "none", "No permanent codes")
            sc, out = fill(d, sc, save_scan(d, "03"))
            C = scorecard.check_map(sc)
            self.assertEqual((C["stored_codes"]["status"], C["stored_codes"]["value"]), ("fail", "P0420"))
            self.assertEqual(C["stored_codes"]["codes"], ["P0420"])  # the exact list compare uses is not wiped
            self.assertEqual(C["permanent_codes"]["status"], "pass")
            for cid in ("stored_codes", "permanent_codes"):
                self.assertIn("couldn't read", C[cid]["scan_note"], cid)
                self.assertIn("kept previous result", C[cid]["scan_note"], cid)
            self.assertIn("kept:", out)
            h = handoff.handoff_data(sc, d)
            self.assertNotIn("permanent_codes", {c["id"] for c in h["cleared"]})

    def test_stored_read_then_stopped_keeps_the_stored_list(self):
        """Stopped at the pending read: the stored codes it did read still count (fail), marked incomplete."""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            sc, _ = fill(d, card(), save_scan(d, "07"))
            c = scorecard.check_map(sc)["stored_codes"]
            self.assertEqual(c["status"], "fail")
            self.assertTrue(c["incomplete"])
            self.assertEqual(scorecard.check_map(sc)["permanent_codes"]["status"], "pending")


class NotJudged(unittest.TestCase):
    """Slice 5's clear-check verdict not_judged (old counters, but codes or monitors unread) is unknown, never clean."""

    def scan(self):
        rec = load_scan(Path(__file__).parent / "fixtures" / "kestrel" / "scans" / "scan_2026-12-01_1714.json")
        rec.update(
            file=STEM,
            dtc_undecoded=["03", "07"],
            codes={"stored": [], "pending": [], "permanent": []},
            not_read=["codes"],
        )
        self.assertEqual(clear_check.verdict(rec)["verdict"], "not_judged")  # the case under test
        return blank_scan(dtcs_undecoded=["stored", "pending"], distance_km=1951.0, warmups=68.0, record=rec)

    def test_fresh_card_is_pending_and_says_why(self):
        sc = card()
        scorecard.apply_scan(sc, self.scan(), 2)
        c = scorecard.check_map(sc)["codes_not_cleared"]
        self.assertEqual(c["status"], "pending")
        self.assertIn("Not judged", c["detail"])
        self.assertNotIn("codes_not_cleared", [x["id"] for x in sc["checks"] if x["status"] == "pass"])

    def test_decided_pass_is_kept_with_a_note_and_never_cleared(self):
        sc = card()
        scorecard.setc(scorecard.check_map(sc)["codes_not_cleared"], "pass", "1,000 mi · 50 warm-ups", "earlier")
        scorecard.apply_scan(sc, self.scan(), 2)
        c = scorecard.check_map(sc)["codes_not_cleared"]
        self.assertEqual((c["status"], c["value"]), ("pass", "1,000 mi · 50 warm-ups"))
        self.assertIn("couldn't read", c["scan_note"])
        self.assertIn("kept previous result", c["scan_note"])
        self.assertNotIn("codes_not_cleared", {x["id"] for x in handoff.handoff_data(sc)["cleared"]})


class JsonScanPath(unittest.TestCase):
    """fill-obd given a scan's .json (e.g. its .md was deleted) reads the same scan, never an empty one."""

    def test_json_only_matches_md(self):
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / "a", Path(t) / "b"
            sa, _ = fill(a, card(), save_scan(a, None))
            p = save_scan(b, None)
            p.unlink()  # only the .json left
            sb, _ = fill(b, card(), p.with_suffix(".json"))
            # readers.read_scan builds no calibration from a .json: that check stays pending (unknown) there
            pick = lambda sc: {  # noqa: E731
                c["id"]: (c["status"], c["value"]) for c in sc["checks"] if c["id"] != "calibration_stock"
            }
            self.assertEqual(pick(sa), pick(sb))
            self.assertEqual(scorecard.check_map(sb)["calibration_stock"]["status"], "pending")
            self.assertEqual(scorecard.check_map(sb)["stored_codes"]["status"], "fail")


class NeverScanned(unittest.TestCase):
    """QA on slice 6: a car with no scan yet, or a scan that read nothing, is unknown, never "no problems"."""

    def test_handoff_says_not_scanned_never_none(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            d.mkdir()
            sc = card()
            h = handoff.handoff_data(sc, d)
            text, html = handoff.handoff_text(h), handoff.handoff_html(h, "t")
            for claim in ("none found", "None found"):
                self.assertNotIn(claim, text + html)
            self.assertIn("not scanned yet", text)
            self.assertIn("None yet: not scanned yet", html)

    def test_grade_headline_says_not_enough_data(self):
        for sc in (card(), card(asking_price=None)):
            g = scorecard.compute_grade(sc)
            self.assertEqual(g["label"], scorecard.NO_DATA_LABEL)
            sheet = scorecard.sheet_text(scorecard.sheet_data(sc))
            self.assertNotIn("No problems found", sheet + g["headline"])
            self.assertIn(scorecard.NO_DATA_LABEL, sheet)
            self.assertNotIn("no problems found", str(compare.car("x", sc)).lower())

    def test_grade_headline_after_a_stopped_scan(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            sc, _ = fill(d, card(), save_scan(d, "0100"))
            self.assertEqual(scorecard.compute_grade(sc)["label"], scorecard.NO_DATA_LABEL)

    def test_a_scanned_clean_car_still_reads_no_problems(self):
        sc = card()
        C = scorecard.check_map(sc)
        for cid in scorecard.SCAN_CHECKS:
            scorecard.setc(C[cid], "pass", "ok", "read")
        self.assertEqual(scorecard.compute_grade(sc)["label"], scorecard.COND_LABELS["B"])

    def test_nothing_kept_never_says_kept(self):
        """A stopped scan with no earlier result: the checks it couldn't read are pending and say not read; no
        "Kept from an earlier scan" or "kept previous result" anywhere."""
        with tempfile.TemporaryDirectory() as t:
            d = Path(t) / "car"
            sc, out = fill(d, card(), save_scan(d, "0100"))
            text, _ = every_text(d, sc)
            for claim in ("Kept from an earlier scan", "kept previous result", "kept:"):
                self.assertNotIn(claim, text + out)
            self.assertFalse([c["id"] for c in sc["checks"] if c.get("scan_note")])
            self.assertIsNone(sc["vehicle"].get("vin"))  # "not read (...)" is never stored as the VIN
            self.assertNotIn("VIN …", text)
            ev = scorecard.check_map(sc)["readiness"]
            self.assertEqual(ev["status"], "pending")
            self.assertIn("not read", ev["detail"].lower())


if __name__ == "__main__":
    unittest.main()
