"""Audit B: analysis commands on partial logs (B-7, B-16). Data: the made-up misfire fixture car and a made-up
lean_check test B log cut to its idle rows (no 2,500 rpm hold)."""

import csv
import shutil
from pathlib import Path

from autodiag.analysis import cat_check as cc

ROOT = Path(__file__).resolve().parent.parent
LEAN_FIX = ROOT / "tests" / "fixtures" / "lean_check"


def idle_only(src, dst, drop=()):
    """`src` without the rows at 1,000 rpm or more (and without the `drop` columns)."""
    with open(src, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    cols = [c for c in rows[0] if c not in drop]
    with open(dst, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(r for r in rows if float(r["rpm"]) < 1000)
    return dst


def test_catalyst_renders_an_idle_only_test_b_log(tmp_path):
    """B-7: a test B log with warm idle but no 2,500 rpm hold used to crash the text render (None formatted)."""
    d = tmp_path / "car"
    shutil.copytree(ROOT / "tests" / "fixtures" / "misfire" / "spread", d)
    (d / "logs").mkdir()
    idle_only(LEAN_FIX / "normal.csv", d / "logs" / "2026-12-07_0900_warm_idle_2500.csv")
    r = cc.analyse(d)
    assert r["gate"]["lean"]["load_total_pct"]  # the test B log was read; its 2,500 part is empty
    text = cc.render(r)
    assert "Lean running" in text
    assert "None" not in text


def test_newest_log_goes_by_the_date_in_its_name(tmp_path):
    """B-14: a copied or restored data home has file times that don't follow the dates. Every log picker uses
    the date in the name; the file time only breaks a tie."""
    import os

    from autodiag.analysis import cold_check, cooling_check, lean_check
    from autodiag.purchase import scorecard

    d = tmp_path / "car"
    (d / "logs").mkdir(parents=True)
    old = d / "logs" / "2026-11-28_warm_idle_2500_test_drive.csv"
    new = d / "logs" / "2026-12-01_test_drive.csv"
    same_day = d / "logs" / "2026-12-01_1530_test_drive.csv"
    for p in (old, new, same_day):
        p.write_text("t_s,rpm\n0,750\n", encoding="utf-8")
    os.utime(new, (1_000_000, 1_000_000))
    os.utime(same_day, (2_000_000, 2_000_000))  # same date: the later file time wins (HHMM only marks a repeat)
    os.utime(old, (3_000_000, 3_000_000))  # the oldest drive has the newest file time
    assert cooling_check.default_log(d) == same_day
    assert lean_check.newest(d, ["drive"]) == same_day
    assert scorecard.newest_test_drive(d) == same_day
    for p in (old.with_name("2026-11-28_cold_start.csv"), new.with_name("2026-12-01_cold_start.csv")):
        p.write_text("t_s,rpm\n0,750\n", encoding="utf-8")
    os.utime(d / "logs" / "2026-11-28_cold_start.csv", (3_000_000, 3_000_000))
    assert cold_check.newest_cold_log(d).name == "2026-12-01_cold_start.csv"


def test_lean_trims_leaves_out_maf_when_the_log_has_none(tmp_path):
    """B-16: a speed-density car (no MAF column) read "MAF None g/s"."""
    from autodiag.analysis import lean_check

    log = idle_only(LEAN_FIX / "normal.csv", tmp_path / "2026-12-07_0900_warm_idle_2500.csv", drop=("maf_gps",))
    r = lean_check.analyse_trims(log)
    text = "\n".join(r.get("lines") or []) + " " + str(r.get("verdict"))
    assert "None g/s" not in text
    assert "MAF" not in "\n".join(r.get("lines") or [])


def test_fnum_reads_nan_and_inf_as_no_value():
    """B-18: "nan" and "inf" in a log cell are not numbers to judge."""
    from autodiag.readers import fnum

    for cell in ("nan", "NaN", "inf", "-inf", "Infinity"):
        assert fnum(cell) is None
    assert fnum("13.5") == 13.5


def test_a_test_named_with_four_digits_is_not_a_time(tmp_path):
    """Review of B-14: "2026-12-01_2500_hold.csv" is a test named 2500, not 25:00."""
    from autodiag.readers import log_stamp

    assert log_stamp(tmp_path / "2026-12-01_2500_hold.csv") == "2026-12-01"
    assert log_stamp(tmp_path / "2026-12-01_1530_test_drive.csv") == "2026-12-01"


def test_one_binary_log_is_skipped_by_catalyst_and_trend(tmp_path):
    """Review of B-11: trend and catalyst skip a log they can't read, as before, rather than stopping."""
    from autodiag.analysis import cat_check, trend

    bad = tmp_path / "2026-12-30_junk.csv"
    bad.write_bytes(b"t_s,rpm\n\xff\xfe\x00\x01")
    assert cat_check.has_cruise_o2(bad) is False
    good = tmp_path / "2026-12-30_idle.csv"
    good.write_text("t_s,rpm\n0,750\n", encoding="utf-8")
    assert trend.window_stats([bad, good]) is not None  # the bad log is skipped, the good one read
