"""Purchase reports never replace a file (docs/data-format.md: reports are new files, never replaced). New in
slice 6: the old scorecard wrote <date>_purchase-report.html, _offer-sheet.html and _mechanic-handoff.html (+ .txt)
over the same day's earlier report."""

import contextlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autodiag.purchase import scorecard
from purchase_kestrel import kestrel


class ReportsNeverReplace(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.d = Path(self.t.name) / "car"
        shutil.copytree(kestrel(), self.d)

    def tearDown(self):
        self.t.cleanup()

    def run_twice(self, fn):
        for _ in range(2):
            with contextlib.redirect_stdout(io.StringIO()):
                fn(mock.Mock(dir=str(self.d), out=None))
        return sorted(p.name for p in (self.d / "reports").iterdir())

    def test_render_twice_keeps_both(self):
        names = self.run_twice(scorecard.cmd_render)
        self.assertEqual(len([n for n in names if "purchase-report" in n]), 2, names)

    def test_sheet_twice_keeps_both(self):
        names = self.run_twice(scorecard.cmd_sheet)
        self.assertEqual(len([n for n in names if "offer-sheet" in n]), 2, names)

    def test_handoff_twice_keeps_both_twins(self):
        names = self.run_twice(scorecard.cmd_handoff)
        hand = [n for n in names if "mechanic-handoff" in n]
        self.assertEqual(len(hand), 4, names)
        self.assertEqual(
            {Path(n).stem for n in hand if n.endswith(".html")}, {Path(n).stem for n in hand if n.endswith(".txt")}
        )

    def test_out_writes_the_exact_path(self):
        out = Path(self.t.name) / "x.html"
        with contextlib.redirect_stdout(io.StringIO()):
            scorecard.cmd_sheet(mock.Mock(dir=str(self.d), out=str(out)))
        self.assertTrue(out.is_file())
        json.loads((self.d / "scorecard.json").read_text())  # still readable


if __name__ == "__main__":
    unittest.main()
