"""Ported from the old repo's tests/test_cue.py (its drive_watch tests are in test_drive_runtime.py).

#103: every spoken cue is also printed (so the session can write it in chat), whatever the voice does; and
`cue --stats` speaks a summary of the newest saved scan without touching the adapter."""

import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest

from autodiag import cue
from autodiag import scan_data as sd
from autodiag.commands import cue as cue_command

SRC = Path(__file__).resolve().parents[1] / "src" / "autodiag"


def cue_main(argv):
    """The old `cue.main(argv)`: parse like `autodiag cue`, run against the current folder as the vehicle."""
    ap = argparse.ArgumentParser()
    cue_command._add_arguments(ap)
    return cue.run(ap.parse_args(argv), Path.cwd())


CUE_LINE = r"(?m)^CUE \d\d:\d\d:\d\d {}$"


def run(fn, *a, **kw):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = fn(*a, **kw)
    return rc, out.getvalue(), err.getvalue()


class CuePrintsAlways(unittest.TestCase):
    def test_voice_off_prints_only(self):
        with mock.patch.object(cue.pu, "voice_enabled", return_value=False), mock.patch.object(cue.pu, "speak") as sp:
            _, out, _ = run(cue_main, ["Spray the purge hose now"])
        self.assertRegex(out, CUE_LINE.format(r"Spray the purge hose now"))
        sp.assert_not_called()

    def test_voice_on_prints_and_speaks(self):
        with mock.patch.object(cue.pu, "voice_enabled", return_value=True), mock.patch.object(cue.pu, "speak") as sp:
            _, out, _ = run(cue_main, ["Let go"])
        self.assertRegex(out, CUE_LINE.format("Let go"))
        sp.assert_called_once_with("Let go", wait=True)

    def test_speech_failure_still_prints_and_carries_on(self):
        with (
            mock.patch.object(cue.pu, "voice_enabled", return_value=True),
            mock.patch.object(cue.pu, "speak", side_effect=OSError("no audio device")),
        ):
            rc, out, err = run(cue_main, ["Start the engine", "--then", "Done"])
        self.assertEqual(rc, 0)
        self.assertRegex(out, CUE_LINE.format("Start the engine"))
        self.assertRegex(out, CUE_LINE.format("Done"))  # the next cue still ran
        self.assertIn("not spoken", err)

    def test_countdown_every_mark_printed(self):
        with mock.patch.object(cue.pu, "voice_enabled", return_value=False), mock.patch.object(cue.time, "sleep"):
            _, out, _ = run(cue_main, ["Hold 2,500", "--for", "3", "--then", "Let go"])
        lines = [ln.split(" ", 2)[2] for ln in out.splitlines() if ln.startswith("CUE ")]
        self.assertEqual(lines, ["Hold 2,500", "2", "1", "Let go"])

    def test_other_spoken_lines_print_cue(self):
        """Review: every module that speaks does it only through say_cue."""
        for path in sorted(SRC.rglob("*.py")):
            if path.name == "voice.py":
                continue
            src = path.read_text(encoding="utf-8")
            name = path.relative_to(SRC).as_posix()
            with self.subTest(name):
                self.assertNotRegex(src, r"(?<![\w.])speak\(|pu\.speak\(")  # say_cue only
        with mock.patch.dict(os.environ, {"AUTODIAG_VOICE": "0"}):
            _, out, _ = run(cue.pu.say_cue, "Drive stopped.")
        self.assertRegex(out, CUE_LINE.format(r"Drive stopped\."))


class Stats(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.v = Path(self.tmp.name)
        (self.v / "scans").mkdir()
        self.cwd = os.getcwd()
        os.chdir(self.v)

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def save(self, stamp, **kw):
        rec = sd.new_scan(stamp)
        rec.update(kw)
        sd.save(rec, self.v / "scans" / f"scan_{stamp}.json")

    def test_newest_scan_summary(self):
        self.save("2026-12-01_0900", mil=True, codes={"stored": ["P0300"], "pending": [], "permanent": []})
        self.save(
            "2026-12-05_1014",
            mil=False,
            battery_v=12.43,
            codes={"stored": ["P0456"], "pending": [], "permanent": ["P0456", "P0442"]},
            readiness={
                "MISFIRE_MONITORING": "complete",
                "CATALYST_MONITORING": "incomplete",
                "EVAPORATIVE_SYSTEM_MONITORING": "incomplete",
                "EGR_SYSTEM": "not_supported",
            },
        )
        t = cue.stats_text(self.v)
        self.assertEqual(
            t,
            "Scan 12/05 at 10:14. Check engine light off. 1 stored code: P0456. "
            "No pending codes. 2 permanent codes: P0456, P0442. 2 monitors not ready. "
            "Battery 12.4 volts.",
        )

    def test_prefers_newest_key_on_scan(self):
        self.save(
            "2026-12-05_0900",
            mil=False,
            pids={"RPM": {"value": 0, "units": "rpm"}},
            codes={"stored": ["P0456"], "pending": [], "permanent": []},
        )
        self.save(
            "2026-12-05_0930",
            mil=False,
            pids={"RPM": {"value": 780.0, "units": "rpm"}},
            codes={"stored": [], "pending": [], "permanent": []},
        )
        t = cue.stats_text(self.v)
        self.assertTrue(t.startswith("Key-on scan 12/05 at 09:00."), t)
        self.assertIn("1 stored code: P0456.", t)

    def test_falls_back_to_newest_when_no_key_on_scan(self):
        for stamp, rpm in (("2026-12-04_0900", 700.0), ("2026-12-05_0930", 780.0)):
            self.save(
                stamp,
                mil=False,
                pids={"RPM": {"value": rpm, "units": "rpm"}},
                codes={"stored": [], "pending": [], "permanent": []},
            )
        self.assertTrue(cue.stats_text(self.v).startswith("Scan 12/05 at 09:30."))

    def test_old_key_on_scan_not_preferred_over_newer_day(self):
        """Review 2: a key-on scan from an earlier day never stands in for today's hot scan."""
        self.save(
            "2026-12-01_0800",
            mil=True,
            pids={"RPM": {"value": 0, "units": "rpm"}},
            codes={"stored": ["P0300"], "pending": [], "permanent": []},
        )
        self.save(
            "2026-12-05_0930",
            mil=False,
            pids={"RPM": {"value": 780.0, "units": "rpm"}},
            codes={"stored": [], "pending": [], "permanent": []},
        )
        t = cue.stats_text(self.v)
        self.assertTrue(t.startswith("Scan 12/05 at 09:30."), t)
        self.assertNotIn("P0300", t)
        self.assertNotIn("Last scan", t)

    def test_rpm_not_read_is_not_key_on(self):
        self.save("2026-12-05_0900", mil=False, not_read=["pids"], codes={"stored": [], "pending": [], "permanent": []})
        self.save(
            "2026-12-05_0930",
            mil=False,
            pids={"RPM": {"value": 780.0, "units": "rpm"}},
            codes={"stored": [], "pending": [], "permanent": []},
        )
        self.assertTrue(cue.stats_text(self.v).startswith("Scan 12/05 at 09:30."))

    def test_unknowns_are_never_none(self):
        self.save(
            "2026-12-05_1014",
            mil=None,
            dtc_undecoded=["03"],
            not_read=["readiness", "pids"],
            codes={"stored": [], "pending": [], "permanent": []},
        )
        t = cue.stats_text(self.v)
        self.assertIn("Check engine light unknown.", t)
        self.assertIn("Stored codes unreadable.", t)
        self.assertNotIn("No stored codes", t)
        self.assertIn("Monitors not read.", t)
        self.assertNotIn("Battery", t)

    def test_codes_a_stopped_scan_never_read_are_not_read_not_unreadable(self):
        self.save(
            "2026-12-05_1014",
            mil=None,
            dtc_undecoded=["03", "07", "0A"],
            not_read=["codes", "readiness", "pids"],
            raw_dtc={"03": ["43 00"]},  # stored was read (and couldn't be decoded); pending and permanent weren't
            codes={"stored": [], "pending": [], "permanent": []},
        )
        t = cue.stats_text(self.v)
        self.assertIn("Stored codes unreadable.", t)
        self.assertIn("Pending codes not read (the scan stopped).", t)
        self.assertIn("Permanent codes not read (the scan stopped).", t)
        self.assertNotIn("No pending codes", t)

    def test_cli_speaks_summary_read_only(self):
        self.save("2026-12-05_1014", mil=False, codes={"stored": [], "pending": [], "permanent": []})
        # read-only: importing the serial or adapter code during --stats would fail
        with (
            mock.patch.dict(sys.modules, {"serial": None, "autodiag.adapter.session": None, "autodiag.makes": None}),
            mock.patch.object(cue.pu, "voice_enabled", return_value=True),
            mock.patch.object(cue.pu, "speak") as sp,
        ):
            rc, out, _ = run(cue_main, ["--stats"])
        self.assertEqual(rc, 0)
        said = sp.call_args[0][0]
        self.assertIn("Check engine light off. No stored codes.", said)
        self.assertRegex(out, CUE_LINE.format(r"Scan 12/05 at 10:14\..*"))
        self.assertIn(said, out)  # the spoken words are the printed words

    def test_cli_no_scans(self):
        for p in (self.v / "scans").glob("*"):
            p.unlink()
        with mock.patch.object(cue.pu, "speak") as sp:
            rc, out, err = run(cue_main, ["--stats"])
        self.assertEqual(rc, 1)
        self.assertIn("no scans", err)
        sp.assert_not_called()


if __name__ == "__main__":
    unittest.main()


def test_autodiag_cue_json_lists_cues(data_home, capsys, monkeypatch):
    import json

    from autodiag.cli import main

    (data_home / "vehicles" / "demo-car").mkdir()
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    assert main(["cue", "Let go", "--then", "Done", "--vehicle", "demo-car", "--json"]) == 0
    out = capsys.readouterr()
    assert [c["text"] for c in json.loads(out.out)["cues"]] == ["Let go", "Done"]
    assert "CUE " in out.err  # live lines still reach the terminal


def test_autodiag_cue_timeout_is_one_cause_and_fix(data_home, capsys, monkeypatch):
    from autodiag.cli import main

    (data_home / "vehicles" / "demo-car").mkdir()
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    code = main(
        ["cue", "Go", "--when", "logs/none_*.csv", "--timeout", "0.01", "--poll", "0.01", "--vehicle", "demo-car"]
    )
    assert code == 2
    err = capsys.readouterr().err.strip().splitlines()
    assert len(err) == 2 and "timed out" in err[0]


def test_autodiag_cue_text_needs_no_vehicle(data_home, capsys, monkeypatch):
    """Ticket 23: a plain spoken cue reads no vehicle folder, so it works with no vehicle set."""
    import json

    from autodiag.cli import main

    monkeypatch.delenv("AUTODIAG_VEHICLE", raising=False)
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    assert main(["cue", "hello", "--for", "0", "--delay", "0", "--json"]) == 0
    assert [c["text"] for c in json.loads(capsys.readouterr().out)["cues"]] == ["hello"]


def test_autodiag_cue_text_needs_no_data_home(capsys, monkeypatch):
    """Ticket 23: nor a data home; the cue only speaks."""
    from autodiag.cli import main

    monkeypatch.delenv("AUTODIAG_VEHICLE", raising=False)
    monkeypatch.setenv("AUTODIAG_VOICE", "0")
    assert main(["cue", "hello"]) == 0
    assert "CUE " in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--stats"], ["Go", "--when", "logs/*.csv", "--timeout", "0.01"]])
def test_autodiag_cue_when_and_stats_still_need_a_vehicle(data_home, capsys, monkeypatch, argv):
    """Ticket 23: --when and --stats read the vehicle folder, so they still give the vehicle error."""
    import json

    from autodiag.cli import main

    monkeypatch.delenv("AUTODIAG_VEHICLE", raising=False)
    assert main(["cue", *argv, "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "no_vehicle"


def test_autodiag_cue_stats_with_no_data_home_says_run_init(capsys, monkeypatch, tmp_path):
    """Ticket 23: cue skips the CLI's data home check, so --stats must still name `autodiag init`."""
    import json

    from autodiag.cli import main

    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path / "missing"))
    assert main(["cue", "--stats", "--vehicle", "demo-car", "--json"]) == 4
    assert json.loads(capsys.readouterr().out)["error"] == "no_data_home"
