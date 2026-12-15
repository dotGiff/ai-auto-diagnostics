"""Structured scan records (autodiag.scan_data). Ported from the old repo's tests/test_scan_data.py; the live scan
path (obd_tool.scan against fakes) moved to tests/test_scan.py with the scan command.
"""

import contextlib
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

import pytest

from autodiag import scan_data as sd

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "scan_data"
EXAMPLE_SCANS = FIX / "example"  # the old repo's examples/<car>/scans, VIN masked to the maker code
REAL = ["scan_2026-11-28_1127", "scan_2026-12-01_1714"]  # real test car scans (VIN masked)
SYNTH = "scan_2026-12-02_0900"  # synthetic: two ECUs, multi-frame, newest format


def md_mode06_lines(text):
    return [ln for ln in text.splitlines() if ln.startswith("  ") and " val=" in ln]


class ConvertRealScans(unittest.TestCase):
    """The two bundled test car scans convert to the frozen expected records, value for value."""

    def test_matches_expected_fixture(self):
        for stem in REAL:
            with self.subTest(stem):
                got = sd.from_markdown((EXAMPLE_SCANS / f"{stem}.md").read_text(encoding="utf-8"), f"{stem}.md")
                want = json.loads((FIX / f"{stem}.expected.json").read_text(encoding="utf-8"))
                self.assertEqual(got, want)

    def test_examples_json_is_current(self):
        """examples/.../scans/*.json are what the converter makes today (re-run `scan_data convert --force`)."""
        for stem in REAL:
            with self.subTest(stem):
                self.assertEqual(
                    sd.load_scan(EXAMPLE_SCANS / f"{stem}.json"),  # load_scan adds not_read [] (#80)
                    dict(
                        sd.from_markdown((EXAMPLE_SCANS / f"{stem}.md").read_text(encoding="utf-8"), f"{stem}.md"),
                        not_read=[],
                    ),
                )

    def test_codes_readiness_counters(self):
        rec = sd.from_markdown((EXAMPLE_SCANS / "scan_2026-11-28_1127.md").read_text(encoding="utf-8"))
        self.assertEqual(
            rec["ecus"],
            {
                "PCM": {
                    "header": "7E8",
                    "stored": ["P0430", "P0457"],
                    "pending": ["P0430", "P0457"],
                    "permanent": ["P0455", "P0430", "P0457"],
                }
            },
        )
        self.assertTrue(rec["mil"])
        self.assertEqual(rec["dtc_count"], 2)
        self.assertEqual(rec["ignition"], "spark")
        self.assertEqual(rec["readiness"]["EVAPORATIVE_SYSTEM_MONITORING"], "incomplete")
        self.assertEqual(rec["readiness"]["CATALYST_MONITORING"], "complete")
        self.assertEqual(rec["readiness"]["SECONDARY_AIR_SYSTEM_MONITORING"], "not_supported")
        self.assertEqual(sum(v == "complete" for v in rec["readiness"].values()), 7)
        self.assertEqual(rec["since_clear"], {"distance_km": 1649.0, "warmups": 61, "minutes": None})
        self.assertEqual(rec["mil_on"], {"distance_km": 1505.0, "minutes": None})
        self.assertIsNone(rec["vin_last6"])  # examples/ VIN is masked

    def test_mode06_values_exact(self):
        """Every val/min/max/unit on every Mode 06 line, and FAIL exactly where the .md says FAIL."""
        for stem in REAL:
            text = (EXAMPLE_SCANS / f"{stem}.md").read_text(encoding="utf-8")
            rows = sd.from_markdown(text)["mode06"]
            lines = md_mode06_lines(text)
            self.assertEqual(len(rows), len(lines))
            for row, line in zip(rows, lines, strict=True):
                with self.subTest(stem=stem, line=line):
                    m = re.search(r"val=(\S+) (.+?) min=(\S+) .+? max=(\S+) ", line + " ")
                    self.assertEqual(
                        (row["value"], row["units"], row["min"], row["max"]),
                        (float(m.group(1)), m.group(2), float(m.group(3)), float(m.group(4))),
                    )
                    self.assertEqual(row["status"] == "FAIL", "<-- FAIL" in line)
                    self.assertIsNotNone(row["mid"])
        rows = sd.from_markdown((EXAMPLE_SCANS / "scan_2026-12-01_1714.md").read_text(encoding="utf-8"))["mode06"]
        cat2 = [r for r in rows if r["mid"] == 0x22]
        self.assertEqual([(r["value"], r["max"], r["status"]) for r in cat2], [(0.546875, 0.44921875, "FAIL")])
        cyl3 = [r for r in rows if r.get("cylinder") == 3]
        self.assertEqual([r["tid"] for r in cyl3], [0x0B, 0x0C, None, None])
        self.assertEqual(sum(r["status"] == "NOT RUN" for r in rows), 7)  # 0.090" x1, 0.020" x3, purge x3

    def test_raw_replies_decode_to_same_codes(self):
        """Recorded raw ATH1 replies (incl. the multi-frame 0A) through the live decoder = the printed codes."""
        for stem in REAL:
            conv = sd.from_markdown((EXAMPLE_SCANS / f"{stem}.md").read_text(encoding="utf-8"))
            live = sd.new_scan(stem[5:])
            for mode, lines in conv["raw_dtc"].items():
                sd.set_dtcs(live, mode, sd.decode_dtcs(lines), lines)
            self.assertEqual(live["ecus"], conv["ecus"])
            self.assertEqual(live["codes"], conv["codes"])


class ConvertSyntheticScan(unittest.TestCase):
    """Synthetic two-ECU scan in the newest .md format ([MID xx TID yy] tags, (not run), Mode 09, EVAP block).
    Made by running obd_tool.scan() against the fakes below; frozen so the converter can't drift."""

    def setUp(self):
        self.rec = sd.from_markdown((FIX / f"{SYNTH}.md").read_text(encoding="utf-8"), f"{SYNTH}.md")

    def test_matches_expected_fixture(self):
        want = json.loads((FIX / f"{SYNTH}.expected.json").read_text(encoding="utf-8"))
        self.assertEqual(self.rec, want)

    def test_multi_ecu_multi_frame(self):
        self.assertEqual(
            self.rec["ecus"]["TCM"],
            {"header": "7E9", "stored": ["P0700", "P0731", "P0741"], "pending": ["P0731"], "permanent": []},
        )
        self.assertEqual(self.rec["ecus"]["PCM"]["permanent"], ["P0455", "P0430", "P0457"])
        self.assertEqual(self.rec["codes"]["stored"], ["P0430", "P0457", "P0700", "P0731", "P0741"])
        self.assertEqual(self.rec["calibration"]["calid"], {"PCM": ["TESTCAL-PCM-0001"]})

    def test_tags_give_mid_and_tid(self):
        rows = self.rec["mode06"]
        self.assertTrue(all(r["mid"] is not None and r["tid"] is not None for r in rows))
        self.assertEqual([r["status"] for r in rows if r["mid"] == 0x3A], ["PASS", "NOT RUN", "FAIL"])
        o2 = [r for r in rows if r["mid"] == 0x01]
        self.assertEqual(
            [(r["tid"], r["tid_name"]) for r in o2], [(0x01, "Rich to lean sensor threshold voltage"), (0x85, None)]
        )
        self.assertEqual({r.get("cylinder") for r in rows if r["mid"] >= 0xA2}, {1, 2})


class Loader(unittest.TestCase):
    def test_prefers_json_then_converts(self):
        with tempfile.TemporaryDirectory() as t:
            scans = Path(t) / "scans"
            scans.mkdir()
            md = scans / "scan_2026-11-28_1127.md"
            md.write_text((EXAMPLE_SCANS / md.name).read_text(encoding="utf-8"), encoding="utf-8")
            only_json = sd.new_scan("2026-12-03_0800")
            sd.save(sd.finish(only_json), scans / "scan_2026-12-03_0800.json")
            self.assertEqual(sd.load_scan(md)["source"], "markdown")  # converted on the fly
            self.assertFalse(md.with_suffix(".json").exists())  # ...and nothing written
            recs = sd.load_scans(t)
            self.assertEqual([r["file"] for r in recs], ["scan_2026-11-28_1127", "scan_2026-12-03_0800"])
            with contextlib.redirect_stdout(io.StringIO()):
                sd.convert([t])
            self.assertTrue(md.with_suffix(".json").exists())
            j = md.with_suffix(".json")
            j.write_text(j.read_text(encoding="utf-8").replace('"markdown"', '"obd_tool"'), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                sd.convert([t], force=True)  # never rewrites a live JSON
            self.assertIn("written by a live scan", out.getvalue())


def test_save_new_never_replaces_a_file(tmp_path):
    md = tmp_path / "scan_2026-01-01_0900.md"
    js = md.with_suffix(".json")
    js.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        sd.save({"a": 1}, md, new=True)
    assert js.read_text(encoding="utf-8") == "keep"
