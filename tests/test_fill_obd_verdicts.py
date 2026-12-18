"""Audit B: `scorecard fill-obd` verdicts that disagreed with the analysis commands on the same data (B-1, B-2,
B-3, B-5, B-6). Every scan and log here is made up: a fictional Acme Roadster, no VIN, no real car's numbers."""

import json

from autodiag.cli import main

SCAN_HEAD = """# Scan 2026-12-10_1000
Battery: 14.4V
Protocol: AUTO, ISO 15765-4 (CAN 11/500)
VIN: n/a
Stored (confirmed)   PCM: none
Pending              PCM: none
Permanent            PCM: none

## Readiness monitors & live snapshot
MIL (check engine light): OFF   DTC count: 0
  MISFIRE_MONITORING               complete
  FUEL_SYSTEM_MONITORING           complete
  COMPONENT_MONITORING             complete
  CATALYST_MONITORING              {cat}
  {evap_line}
  OXYGEN_SENSOR_MONITORING         complete
  EGR_VVT_SYSTEM_MONITORING        complete
  Distance traveled since codes cleared 30.0 kilometer
  Number of warm-ups since codes cleared 2.0 count

## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros
"""


def m6(name, val, lo, hi, unit="ratio", mark=""):
    """One Mode 06 line as `autodiag scan` writes it in the .md."""
    if not mark:
        mark = "(not run)" if val == lo == hi == 0 else ("<-- FAIL" if not lo <= val <= hi else "")
    return f"  {name:<38s} {'Unknown':<34s} val={val} {unit} min={lo} {unit} max={hi} {unit}   {mark}".rstrip() + "\n"


def run(capsys, *argv):
    code = main([*argv, "--json"])
    out = capsys.readouterr().out
    return code, json.loads(out)


def car(data_home, capsys):
    code, _ = run(capsys, "scorecard", "init", "roadster", "--year", "2015", "--make", "Acme", "--model", "Roadster")
    assert code == 0
    return data_home / "listings" / "roadster"


def write_scan(d, rows, cat="complete", evap="complete"):
    evap_line = f"EVAPORATIVE_SYSTEM_MONITORING    {evap}" if evap else ""
    text = SCAN_HEAD.format(cat=cat, evap_line=evap_line) + "".join(rows)
    (d / "scans" / "scan_2026-12-10_1000.md").write_text(text, encoding="utf-8")


def fill(capsys, d):
    code, out = run(capsys, "scorecard", "fill-obd", d.name)
    assert code == 0, out
    return {c["id"]: c for c in out["checks"]}


# ----------------------------------------------------------------------------- B-1 catalyst and evap NOT RUN
def test_catalyst_not_run_is_pending_not_pass(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Catalyst Monitor Bank 1", 0.0, 0.0, 0.0)], cat="INCOMPLETE")
    c = fill(capsys, d)
    assert c["catalyst_b1"]["status"] == "pending"
    assert "not run" in c["catalyst_b1"]["detail"].lower()
    sc = json.loads((d / "scorecard.json").read_text())
    hist = (sc.get("mode06_history") or {}).get("catalyst") or []
    assert all(e.get("b1") is None for e in hist)  # a test that never ran is not a 0.000 reading


def test_failing_catalyst_row_wins_over_a_later_not_run_row(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(
        d,
        [
            m6("Catalyst Monitor Bank 1", 0.1, 0.0, 0.45),
            m6("Catalyst Monitor Bank 2", 0.9, 0.0, 0.45),
            m6("Catalyst Monitor Bank 2", 0.0, 0.0, 0.0),
        ],
    )
    c = fill(capsys, d)
    assert c["catalyst_b1"]["status"] == "pass"
    assert c["catalyst_b2"]["status"] == "fail"
    assert c["catalyst_b2"]["value"].startswith("0.900")


def test_worst_catalyst_row_that_ran_is_judged(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(
        d,
        [
            m6("Catalyst Monitor Bank 1", 0.9, 0.0, 0.45),
            m6("Catalyst Monitor Bank 1", 0.2, 0.0, 0.45),
        ],
    )
    assert fill(capsys, d)["catalyst_b1"]["status"] == "fail"


def test_evap_rows_that_never_ran_are_not_a_pass(data_home, capsys):
    d = car(data_home, capsys)
    rows = [m6('EVAP Monitor (0.020")', 0.0, 0.0, 0.0, "pascal"), m6('EVAP Monitor (0.040")', 0.0, 0.0, 0.0, "pascal")]
    write_scan(d, rows, evap="")  # a car that doesn't report the evap readiness monitor
    c = fill(capsys, d)
    assert c["evap"]["status"] == "pending"
    assert "not run" in (c["evap"]["detail"] or "").lower()


def test_evap_that_ran_and_passed_still_passes(data_home, capsys):
    d = car(data_home, capsys)
    rows = [
        m6('EVAP Monitor (0.020")', -900.0, -1000.0, 0.0, "pascal"),
        m6('EVAP Monitor (0.040")', 0.0, 0.0, 0.0, "pascal"),
    ]
    write_scan(d, rows, evap="")
    assert fill(capsys, d)["evap"]["status"] == "pass"


# ----------------------------------------------------------------------------- drive logs
def write_log(d, rows, name="2026-12-10_test_drive.csv", cols="t_s,wall,rpm,coolant_C,speed_kph,module_V"):
    (d / "logs" / name).write_text("\n".join([cols, *rows]) + "\n", encoding="utf-8")


def engine_start_log(volts_running=14.2, n=40):
    """Key on, one cranking read, the engine catches (slow columns not re-read yet), then a long idle."""
    rows, t = [], 0.0
    for _ in range(10):
        rows.append(f"{t:.1f},10:00:00,0,20,0,12.2")
        t += 0.5
    rows.append(f"{t:.1f},10:00:05,250,20,0,10.6")  # cranking: the slow voltage read lands here
    t += 0.5
    for _ in range(3):
        rows.append(f"{t:.1f},10:00:06,900,20,0,10.6")  # caught; `autodiag log` copies the slow reads forward
        t += 0.5
    for _ in range(n):
        rows.append(f"{t:.1f},10:00:10,750,90,0,{volts_running}")  # short: the 3 copied cranking reads are >5%
        t += 0.5
    return rows


# B-2 charging
def test_charging_ignores_the_cranking_read(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, engine_start_log())
    c = fill(capsys, d)
    assert c["charging"]["status"] == "pass", c["charging"]
    assert "10.6" not in c["charging"]["value"]


def test_charging_still_fails_a_low_running_voltage(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, engine_start_log(volts_running=12.4))
    assert fill(capsys, d)["charging"]["status"] == "fail"


# B-3 cooling
def cold_visit_log(off_min=7, run_min=5, peak=62, speed=30):
    """Key on with the engine off at -5 °C, then the engine runs and climbs to `peak` °C."""
    rows, t = [], 0.0
    for _ in range(int(off_min * 60)):
        rows.append(f"{t:.1f},10:00:00,0,-5,0,12.3")
        t += 1
    n = int(run_min * 60)
    for i in range(n):
        rows.append(f"{t:.1f},10:10:00,1500,{-5 + (peak + 5) * (i + 1) / n:.1f},{speed},14.1")
        t += 1
    return rows


def test_key_on_time_is_not_warm_up_time(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, cold_visit_log(off_min=7, run_min=5))
    c = fill(capsys, d)
    assert c["cooling"]["status"] == "pending", c["cooling"]  # not the dealbreaker fail that grades the car F


def test_ten_running_minutes_cold_is_still_stuck_open(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, cold_visit_log(off_min=1, run_min=12))
    c = fill(capsys, d)
    assert c["cooling"]["status"] == "fail"
    assert "stuck open" in c["cooling"]["detail"]


def test_idling_in_the_driveway_does_not_judge_the_thermostat(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, cold_visit_log(off_min=1, run_min=12, speed=0))
    assert fill(capsys, d)["cooling"]["status"] == "pending"


def test_one_hot_coolant_read_is_not_an_overheat(data_home, capsys):
    d = car(data_home, capsys)
    rows = [f"{t},10:00:00,800,{120 if t == 300 else 90},40,14.1" for t in range(900)]
    write_log(d, rows)
    assert fill(capsys, d)["cooling"]["status"] != "fail"


def test_a_held_overheat_still_fails(data_home, capsys):
    d = car(data_home, capsys)
    rows = [f"{t},10:00:00,800,{118 if 300 <= t < 330 else 90},40,14.1" for t in range(900)]
    write_log(d, rows)
    c = fill(capsys, d)
    assert c["cooling"]["status"] == "fail"
    assert "Overheated" in c["cooling"]["detail"]


# ----------------------------------------------------------------------------- B-5 cam timing
def test_vvt_row_in_percent_is_judged_by_its_own_limits(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("VVT Monitor Bank 1", 45.0, 0.0, 100.0, "percent")])
    c = fill(capsys, d)
    assert c["cam_timing"]["status"] == "pass", c["cam_timing"]
    assert "°" not in (c["cam_timing"]["value"] or "")


def test_vvt_row_in_percent_that_the_car_fails_is_a_fail(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("VVT Monitor Bank 1", 120.0, 0.0, 100.0, "percent")])
    assert fill(capsys, d)["cam_timing"]["status"] == "fail"


def test_vvt_degrees_keep_the_buying_limits(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(
        d, [m6("VVT Monitor Bank 1", 0.4, 0.0, 17.32, "degree"), m6("VVT Monitor Bank 2", 7.0, 0.0, 17.32, "degree")]
    )
    c = fill(capsys, d)
    assert c["cam_timing"]["status"] == "fail"
    assert c["cam_timing"]["value"] == "0.4–7.0° error"


def test_vvt_rows_that_never_ran_are_not_judged(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("VVT Monitor Bank 1", 0.0, 0.0, 0.0, "degree")])
    c = fill(capsys, d)
    assert c["cam_timing"]["status"] == "pending"
    assert "not run" in c["cam_timing"]["detail"].lower()


# ----------------------------------------------------------------------------- B-6 under load
LOAD_COLS = "t_s,wall,rpm,coolant_C,speed_kph,module_V,load_pct"


def test_a_rev_in_park_is_not_a_drive_under_load(data_home, capsys):
    d = car(data_home, capsys)
    rows = [
        f"{t},10:00:00,{3200 if 100 <= t < 110 else 750},90,0,14.2,{25 if 100 <= t < 110 else 20}" for t in range(900)
    ]
    write_log(d, rows, cols=LOAD_COLS)
    c = fill(capsys, d)
    assert c["under_load"]["status"] == "pending", c["under_load"]


def test_a_rev_on_the_move_with_no_load_is_not_under_load(data_home, capsys):
    d = car(data_home, capsys)
    rows = [
        f"{t},10:00:00,{3200 if 100 <= t < 110 else 1500},90,60,14.2,{15 if 100 <= t < 110 else 30}" for t in range(900)
    ]
    write_log(d, rows, cols=LOAD_COLS)
    assert fill(capsys, d)["under_load"]["status"] == "pending"


def test_pulling_hard_on_the_move_passes_and_says_what_was_checked(data_home, capsys):
    d = car(data_home, capsys)
    rows = [
        f"{t},10:00:00,{3400 if 100 <= t < 110 else 1500},90,80,14.2,{85 if 100 <= t < 110 else 30}" for t in range(900)
    ]
    write_log(d, rows, cols=LOAD_COLS)
    c = fill(capsys, d)["under_load"]
    assert c["status"] == "pass"
    assert c["value"].startswith("3,400 rpm")
    assert "full load" not in c["detail"]
    assert "misfire" in c["detail"].lower()  # says the counters weren't read (no scan here)


# ----------------------------------------------------------------------------- review round 1
def test_overcharge_spikes_fail_even_inside_the_percentiles(data_home, capsys):
    d = car(data_home, capsys)
    rows = [f"{t},10:00:00,1500,90,60,{15.6 if 100 <= t < 104 else 14.2}" for t in range(300)]  # 4 in a row
    write_log(d, rows)
    c = fill(capsys, d)["charging"]
    assert c["status"] == "fail"
    assert "regulator" in c["detail"]


def test_a_degree_vvt_row_the_car_fails_is_a_fail(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("VVT Monitor Bank 1", 2.0, 0.0, 1.0, "degree")])
    assert fill(capsys, d)["cam_timing"]["status"] == "fail"


def test_a_cut_scorecard_is_unreadable_for_set_too(data_home, capsys):
    d = car(data_home, capsys)
    (d / "scorecard.json").write_text('{"checks": [', encoding="utf-8")
    code, out = run(capsys, "scorecard", "set", d.name, "evap", "pass")
    assert out.get("error") == "unreadable_file", out
    assert "scorecard.json" in out["cause"]


def test_scattered_single_high_reads_are_not_overcharging(data_home, capsys):
    d = car(data_home, capsys)
    rows = [f"{t},10:00:00,1500,90,60,{15.6 if t % 50 == 0 else 14.2}" for t in range(300)]
    write_log(d, rows)
    assert fill(capsys, d)["charging"]["status"] == "pass"


def test_smart_charging_low_tail_is_a_look_not_a_fail(data_home, capsys):
    """Median 14.0 V with 20% of reads at 12.8 V (decel and idle): charging.py calls this smart charging."""
    d = car(data_home, capsys)
    write_log(d, [f"{t},10:00:00,1500,90,60,{12.8 if t % 5 == 0 else 14.0}" for t in range(600)])
    assert fill(capsys, d)["charging"]["status"] == "warn"


def test_evap_pass_says_which_tests_have_not_run(data_home, capsys):
    d = car(data_home, capsys)
    rows = [
        m6('EVAP Monitor (0.020")', -900.0, -1000.0, 0.0, "pascal"),
        m6('EVAP Monitor (0.040")', 0.0, 0.0, 0.0, "pascal"),
    ]
    write_scan(d, rows, evap="")
    c = fill(capsys, d)["evap"]
    assert c["status"] == "pass"
    assert "not run yet" in c["detail"]


def test_one_glitched_warm_read_is_not_a_warm_up(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, [f"{t},10:00:00,1500,{85 if t == 400 else 62},40,14.1" for t in range(900)])  # 15 min running
    c = fill(capsys, d)["cooling"]
    assert c["status"] == "fail"  # one hot read over an engine that held 62 °C: still stuck open, not a warm-up
    assert "stuck open" in c["detail"]


def test_a_high_tail_after_the_start_is_a_look_not_a_fail(data_home, capsys):
    d = car(data_home, capsys)
    write_log(d, [f"{t},10:00:00,1500,90,60,{15.2 if t < 40 else 14.4}" for t in range(400)])
    assert fill(capsys, d)["charging"]["status"] == "warn"


def test_a_peak_reached_only_briefly_is_not_stuck_open(data_home, capsys):
    """QA of B-3: a 20-minute drive warming slowly to 78 °C, then 2 reads at 81 °C. The peak passed 80 °C but
    didn't hold, so it is not a warm-up, and not the stuck-open fail either."""
    d = car(data_home, capsys)
    n = 20 * 60
    rows = [f"{t},10:00:00,1500,{81 if t >= n - 2 else 40 + 38 * t / (n - 3):.1f},50,14.1" for t in range(n)]
    write_log(d, rows)
    c = fill(capsys, d)["cooling"]
    assert c["status"] == "warn", c
    assert "stuck open" not in c["detail"]
    assert "briefly" in c["detail"]


def test_a_short_drive_that_just_reached_80_is_pending(data_home, capsys):
    """Review of the QA fix: 6 minutes warming normally, the log ending as it passes 80 °C, is too short to
    judge, not a brief-peak warning."""
    d = car(data_home, capsys)
    n = 6 * 60
    rows = [f"{t},10:00:00,1500,{81 if t >= n - 2 else 40 + 38 * t / (n - 3):.1f},50,14.1" for t in range(n)]
    write_log(d, rows)
    assert fill(capsys, d)["cooling"]["status"] == "pending"
