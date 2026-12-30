"""cold_check: cold-idle trim / λ wording, offline, on a synthetic cold start (#64, #40's λ rule).

The log: 6 s key-on (rpm 0), then 6 min of idle, coolant 15 → ~51 °C (all in the cold phase), open loop for
the first 30 s (PID 0x03 = 1), closed loop after (2). Trims and λ are fixed per bank.
"""

import csv
import shutil
import tempfile
import unittest
from pathlib import Path

from autodiag.analysis import cold_check

ROOT = Path(__file__).resolve().parent.parent

COLS = [
    "t_s",
    "wall",
    "rpm",
    "maf_gps",
    "coolant_C",
    "iat_C",
    "stft1_pct",
    "ltft1_pct",
    "stft2_pct",
    "ltft2_pct",
    "b1s1_lambda",
    "b2s1_lambda",
    "fuel_sys",
    "speed_kph",
]


def cold_start(path, s1, l1, s2, l2, lam1, lam2, closed_code=2, every=1):
    with open(path, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLS)
        for i in range(0, 732):  # 0.5 s rows
            t = i * 0.5
            running = t >= 6
            since = t - 6
            closed = running and since >= 30
            w.writerow(
                [
                    t,
                    f"07:{int(t // 60):02d}:{int(t % 60):02d}",
                    750 if running else 0,
                    3.0 if running else 0,
                    round(15 + max(since, 0) * 0.1, 1),
                    14,
                    s1 if closed else 0,
                    l1,
                    s2 if closed else 0,
                    l2,
                    lam1 if closed else 0.9,
                    lam2 if closed else 0.9,
                    "" if i % every else (closed_code if closed else (1 if running else 0)),
                    0,
                ]
            )
    return path


def edit(path, fn=lambda i, row: None, keep=lambda i: True):
    """Rewrite a log: `fn` edits each row's cells, only rows `keep` says stay."""
    with open(path, newline="") as f:
        rd = csv.DictReader(f)
        rows, cols = list(rd), rd.fieldnames
    for i, row in enumerate(rows):
        fn(i, row)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        w.writerows(r for i, r in enumerate(rows) if keep(i))
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.log = self.tmp / "2026-01-01_cold_start.csv"

    def line(self, r, start):
        line = next((x for x in r["verdict"] if x.startswith(start)), None)
        self.assertIsNotNone(line, r["verdict"])
        return line


class RowSpacing(Base):
    """Ticket 51: how exact a time is comes from how far apart the readings are."""

    def start(self, fn=lambda i, row: None, keep=lambda i: True):
        cold_start(self.log, 2, 3, 2, 3, 1.0, 1.0)
        return cold_check.analyse(edit(self.log, fn, keep))

    def test_half_second_rows_as_before(self):
        r = self.start()
        self.assertIn("started within one sample (< 1 s crank)", self.line(r, "Start captured"))
        self.assertEqual(r["start"]["crank_s"], 0.0)
        self.assertNotIn("crank_range_s", r["start"])
        self.assertIn("Closed loop 30 s after the start (normal; PID 0x03).", r["verdict"])
        self.assertNotIn("closed_between_s", r["loop"])

    def test_wide_rows_give_no_crank_time(self):
        r = self.start(keep=lambda i: i % 20 == 0)  # rows at 0, 10, 20 s ...; running from 6 s
        line = self.line(r, "Start captured")
        self.assertNotIn("one sample", line)
        self.assertIn("two readings 10 s apart", line)
        self.assertIsNone(r["start"]["crank_s"])
        self.assertEqual(r["start"]["crank_range_s"], [0.0, 10.0])

    def test_one_cranking_row_between_wide_rows_is_no_long_crank(self):
        def fn(i, row):
            if i == 20:
                row["rpm"] = 200

        r = self.start(fn, keep=lambda i: i % 20 == 0)  # 0 rpm at 0 s, 200 at 10 s, running at 20 s
        line = self.line(r, "Start captured")
        self.assertNotIn("LONG", line)
        self.assertIn("between 0 and 20 s", line)

    def test_a_long_crank_still_shows_on_wide_rows(self):
        def fn(i, row):
            row["rpm"] = 0 if i < 20 else 200 if i < 60 else 750

        r = self.start(fn, keep=lambda i: i % 20 == 0)
        line = self.line(r, "Start captured")
        self.assertIn("LONG crank", line)
        self.assertIn("between 10 and 30 s", line)

    def test_rpm_left_blank_while_cranking_is_no_reading(self):
        def fn(i, row):
            if 4 <= i < 12:  # no answer from 2 s to 6 s
                row["rpm"] = ""

        r = self.start(fn)
        self.assertIn("two readings 4.5 s apart", self.line(r, "Start captured"))

    def test_half_second_cranking_rows_as_before(self):
        def fn(i, row):
            if 4 <= i < 12:
                row["rpm"] = 200

        line = self.line(self.start(fn), "Start captured")
        self.assertIn("cranked about 4.0 s (LONG crank: over 3 s)", line)

    def test_wide_rows_give_a_closed_loop_range(self):
        # open at 30 s, closed at 40 s; the start is between 0 and 10 s. Without `read` marks the 30 s cell could be
        # a copy from up to 3 rows earlier.
        r = self.start(keep=lambda i: i % 20 == 0)
        line = self.line(r, "Closed loop")
        self.assertIn("within 40 s of the start", line)
        self.assertIn("normal", line)
        self.assertEqual(r["loop"]["closed_between_s"], [0.0, 40.0])

    def test_read_marks_narrow_the_range(self):
        cold_start(self.log, 2, 3, 2, 3, 1.0, 1.0)
        edit(self.log, keep=lambda i: i % 20 == 0)
        lines = self.log.read_text().splitlines()
        self.log.write_text("\n".join([lines[0] + ",read", *(x + ",xfff" for x in lines[1:])]) + "\n")
        r = cold_check.analyse(self.log)
        self.assertEqual(r["loop"]["closed_between_s"], [20.0, 40.0])
        self.assertIn("between 20 and 40 s after the start", self.line(r, "Closed loop"))

    def test_a_range_across_the_limit_is_not_judged_one_way(self):
        def fn(i, row):
            row["fuel_sys"] = 2 if float(row["t_s"]) >= 75 else 1

        line = self.line(self.start(fn, keep=lambda i: i % 20 == 0), "Closed loop")
        self.assertIn("normal or a little slow", line)

    def test_copies_stay_unsure_with_blank_first_cells_or_a_cut_last_row(self):
        def fn(i, row):
            row["fuel_sys"] = "" if i < 20 and blank else 2 if float(row["t_s"]) >= 75 else 1

        for blank, cut in ((False, False), (True, False), (False, True)):
            with self.subTest(blank=blank, cut=cut):
                cold_start(self.log, 2, 3, 2, 3, 1.0, 1.0)
                edit(self.log, fn, keep=lambda i: i % 20 == 0)
                if cut:
                    self.log.write_text(self.log.read_text() + "370.0,07:06")
                r = cold_check.analyse(self.log)
                self.assertEqual(r["loop"]["closed_between_s"], [30.0, 80.0])

    def test_already_cranking_at_the_first_wide_row_has_no_upper_limit(self):
        def fn(i, row):
            if i == 0:
                row["rpm"] = 200

        r = self.start(fn, keep=lambda i: i % 20 == 0)
        self.assertIn("already cranking at the first reading", self.line(r, "Start captured"))
        self.assertEqual(r["start"]["crank_range_s"], [0.0, None])

    def test_no_rpm_reading_before_it_ran_gives_no_crank_time(self):
        def fn(i, row):
            if i < 12:
                row["rpm"] = ""

        for step in (1, 20):
            with self.subTest(step=step):
                r = self.start(fn, keep=lambda i: i % step == 0)  # noqa: B023
                line = self.line(r, "Start captured")
                self.assertNotIn("one sample", line)
                self.assertIn("no rpm reading before it was running", line)
                self.assertEqual(r["start"]["crank_range_s"], [0.0, None])

    def test_a_failed_first_try_is_no_long_crank(self):
        def fn(i, row):
            row["rpm"] = 200 if i == 20 else 0 if i < 100 else 750

        line = self.line(self.start(fn, keep=lambda i: i % 20 == 0), "Start captured")
        self.assertNotIn("LONG", line)
        self.assertIn("between 0 and 50 s", line)

    def test_no_open_loop_reading_gives_no_lower_limit(self):
        def fn(i, row):
            row["fuel_sys"] = 2 if float(row["t_s"]) >= 200 else ""

        r = self.start(fn, keep=lambda i: i % 20 == 0)
        self.assertEqual(r["loop"]["closed_between_s"], [0.0, 200.0])

    def test_closed_loop_goes_by_when_fuel_sys_was_read(self):
        def fn(i, row):
            if 20 <= i < 260:  # not answered from 10 s to 130 s; closed loop came at 36 s
                row["fuel_sys"] = ""

        r = self.start(fn)
        self.assertEqual(r["loop"]["closed_between_s"], [3.5, 124.5])
        self.assertIn("normal or SLOW", self.line(r, "Closed loop"))

    def test_joined_late_wide_rows(self):
        r = self.start(keep=lambda i: i >= 20 and i % 20 == 0)  # already running at the first row
        self.assertIn("between 0 and 30 s into the log", self.line(r, "Closed loop"))


class SensorFaults(Base):
    """Ticket 51: no "within normal" on trims the car couldn't measure."""

    def trims(self, *args, fn=lambda i, row: None, **kw):
        cold_start(self.log, *args, **kw)
        r = cold_check.analyse(edit(self.log, fn))
        return r, self.line(r, "Trims at")

    def test_closed_loop_with_a_fault_is_not_normal(self):
        r, line = self.trims(2, 3, 2, 3, 1.0, 1.0, closed_code=16)
        self.assertNotIn("Within normal", line)
        self.assertIn("fault in the feedback", line)
        self.assertIn("fault in the feedback", self.line(r, "Closed loop"))
        self.assertGreater(r["phases"]["cold (<60 °C)"]["feedback_fault_rows"], 10)

    def test_a_dead_front_sensor_leaves_its_bank_unjudged(self):
        r, line = self.trims(2, 3, 2, 3, 1.0, 0.0, fn=lambda i, row: row.update(b2s1_lambda=0.0))
        self.assertIn("Within normal on B1.", line)
        self.assertIn("B2 can't be judged", line)
        self.assertTrue(r["phases"]["cold (<60 °C)"]["B2"]["front_sensor_reads_nothing"])

    def test_a_dead_front_sensor_is_not_lean_or_a_bank_difference(self):
        _, line = self.trims(2, 3, 12, 8, 1.0, 0.0)
        self.assertNotIn("LEAN on", line)
        self.assertNotIn("points leaner", line)

    def test_the_live_bank_still_reads_lean(self):
        _, line = self.trims(12, 8, 12, 8, 1.0, 0.0)
        self.assertIn("LEAN on B1 ", line)
        self.assertIn("B2 can't be judged", line)

    def test_a_dead_banks_trim_is_not_read_as_near_its_ceiling(self):
        _, line = self.trims(2, 3, 48, 3, 1.0, 0.0, fn=lambda i, row: row.update(b2s1_lambda=0.0))
        self.assertNotIn("ceiling", line)
        self.assertIn("B2 can't be judged", line)

    def test_no_rich_only_when_cold_from_unfit_warm_trims(self):
        for s1, lam, code, said in ((2, 1.0, 2, True), (2, 1.0, 16, False), (2, 0.0, 2, False), (15, 1.0, 16, False)):
            with self.subTest(s1=s1, lam=lam, code=code):
                cold_start(self.log, s1, 5, -10, -5, 1.0, 1.0)
                warm = cold_start(self.tmp / "warm.csv", 2, 3, 2, 3, 1.0, lam, closed_code=code)
                edit(warm, lambda i, row: row.update(coolant_C=90), keep=lambda i: i > 80)
                r = cold_check.analyse(self.log, warm)
                self.assertEqual("rich only when cold" in self.line(r, "Warm idle"), said)

    def test_a_fault_that_starts_while_warming_is_said(self):
        warming = {"fuel_sys": 16}, {"b2s1_lambda": 0.0}
        for cells, said in zip(warming, ("fault in the feedback", "B2 can't be judged"), strict=True):
            with self.subTest(said=said):

                def fn(i, row, cells=cells):
                    if i > 400:
                        row.update(coolant_C=70, **cells)

                r, line = self.trims(2, 3, 2, 3, 1.0, 1.0, fn=fn)
                self.assertIn("Within normal.", line)
                self.assertIn(said, self.line(r, "Later, warming (60–80 °C):"))

    def test_one_bank_engine_has_no_other_bank(self):
        cold_start(self.log, 2, 3, "", "", 0.0, "")
        r = cold_check.analyse(edit(self.log, lambda i, row: row.update(stft2_pct="", b1s1_lambda=0.0)))
        line = self.line(r, "Trims at")
        self.assertIn("B1 can't be judged", line)
        self.assertNotIn("other bank", line)

    def test_a_fault_in_the_warm_log_is_said_when_the_cold_one_had_it_too(self):
        cold_start(self.log, 12, 8, 2, 3, 1.0, 1.0)
        edit(self.log, lambda i, row: row.update(fuel_sys=16) if i == 400 else None)
        warm = cold_start(self.tmp / "warm.csv", 2, 3, 2, 3, 1.0, 1.0, closed_code=16)
        edit(warm, lambda i, row: row.update(coolant_C=90), keep=lambda i: i > 80)
        line = self.line(cold_check.analyse(self.log, warm), "Warm idle")
        self.assertIn("PID 0x03 = 16", line)
        self.assertIn("651 of these 651 rows", line)

    def test_both_front_sensors_dead(self):
        _, line = self.trims(2, 3, 2, 3, 0.0, 0.0)
        self.assertNotIn("Within normal", line)
        self.assertIn("B1, B2 can't be judged", line)

    def test_narrowband_front_sensor_at_zero(self):
        cold_start(self.log, 2, 3, 2, 3, 1.0, 1.0)
        text = self.log.read_text().replace("b1s1_lambda", "o2_b1s1_V").replace("b2s1_lambda", "o2_b2s1_V")
        self.log.write_text(text)
        r = cold_check.analyse(edit(self.log, lambda i, row: row.update(o2_b2s1_V=0.0)))
        self.assertIn("Within normal on B1.", self.line(r, "Trims at"))

    def test_lean_only_when_cold_needs_a_working_sensor_when_warm(self):
        cold_start(self.log, 12, 8, 2, 3, 1.0, 1.0)
        for lam, code, said in ((1.0, 2, True), (0.0, 2, False), (1.0, 16, False)):
            with self.subTest(lam=lam, code=code):
                warm = cold_start(self.tmp / "warm.csv", 2, 3, 2, 3, lam, 1.0, closed_code=code)
                edit(warm, lambda i, row: row.update(coolant_C=90), keep=lambda i: i > 80)
                r = cold_check.analyse(self.log, warm)
                self.assertEqual("Lean only when cold" in self.line(r, "Warm idle"), said)


class ColdTrims(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def trims_line(self, *args):
        r = cold_check.analyse(cold_start(self.tmp / "2026-01-01_cold_start.csv", *args))
        line = next((x for x in r["verdict"] if x.startswith("Trims at")), None)
        self.assertIsNotNone(line, r["verdict"])
        return line

    def test_plus13_is_borderline_not_within_normal(self):
        # #64: +13% total on both banks is above the ±10% normal band
        line = self.trims_line(6, 7, 6, 7, 1.0, 1.0)
        self.assertIn("B1 +13%, B2 +13%", line)
        self.assertNotIn("Within normal", line)
        self.assertIn("BORDERLINE on B1, B2", line)

    def test_plus5_is_within_normal(self):
        line = self.trims_line(2, 3, 2, 3, 1.0, 1.0)
        self.assertIn("Within normal", line)

    def test_plus18_is_lean(self):
        line = self.trims_line(10, 8, 2, 3, 1.0, 1.0)
        self.assertIn("LEAN on B1", line)

    def test_one_bank_lean_on_lambda_is_lean(self):
        # #40's rule in cold_check too: λ over 1.05 is lean even with small trims
        line = self.trims_line(2, 3, 2, 3, 1.0, 1.09)
        self.assertIn("LEAN on B2", line)
        self.assertIn("reads lean on wideband", line)
        self.assertNotIn("Within normal", line)

    def test_lambda_threshold_uses_unrounded_median(self):
        line = self.trims_line(2, 3, 2, 3, 1.0, 1.034)
        self.assertIn("BORDERLINE on B2", line)

    def test_other_bank_rich_is_not_hidden_by_lambda_lean(self):
        # review: B1 −15% with B2 λ 1.09 printed only "LEAN on B2"
        line = self.trims_line(-10, -5, 2, 3, 1.0, 1.09)
        self.assertIn("LEAN on B2", line)
        self.assertIn("B1 runs RICH (-15%", line)

    def test_other_bank_borderline_is_not_hidden_by_rich(self):
        line = self.trims_line(-10, -5, 6, 7, 1.0, 1.0)
        self.assertIn("RICH on B1", line)
        self.assertIn("B2 is BORDERLINE lean", line)

    def test_fuel_sys_16_counts_as_closed_loop(self):
        # review r2: PID 0x03 = 16 (closed loop, O2 sensor fault) was read as open loop: no trims line at all
        for every in (1, 4):
            with self.subTest(every=every):
                r = cold_check.analyse(
                    cold_start(
                        self.tmp / "2026-01-01_cold_start.csv", 2, 3, 2, 3, 1.0, 1.09, closed_code=16, every=every
                    )
                )
                line = next((x for x in r["verdict"] if x.startswith("Trims at")), "")
                self.assertIn("LEAN on B2", line, r["verdict"])
        self.assertTrue(cold_check.is_closed({"fuel_sys": 16}))
        self.assertFalse(cold_check.is_closed({"fuel_sys": 4}))

    def test_phases_output_is_rounded(self):
        r = cold_check.analyse(cold_start(self.tmp / "2026-01-01_cold_start.csv", 2, 3, 2, 3, 1.0, 1.034))
        self.assertEqual(r["phases"]["cold (<60 °C)"]["B2"]["lambda"], 1.03)

    def test_lambda_just_out_of_band_is_borderline(self):
        line = self.trims_line(2, 3, 2, 3, 1.0, 1.04)
        self.assertIn("BORDERLINE on B2", line)


if __name__ == "__main__":
    unittest.main()
