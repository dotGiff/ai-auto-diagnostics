"""What each purchase check means, its good range, its gauge and its labelled readings: one table keyed by check id.

The limits that grade the numeric checks live here too. `scorecard.apply_scan` and `apply_log` grade with these
constants, and `range_text` and `gauge` are built from the same ones, so the words, the gauge and the grade can't
disagree. The report, and later the phone sheet and the mechanic handoff, read the text from here, not from a
template.

Fields written on a check by `scorecard fill-obd` (scorecard.json), only on a check with a reading:
- `range`: one short line, "Good: ... Worth a look: ... Bad: ...". The phone sheet's text and the gauge's label.
- `gauge` (checks with a scale): {min, max, unit, zones: [{from, to, band}], ticks: [{at, label}],
  readings: [{label, value, text}]}. `band` is good, warn, bad or none (not judged).
- `readings`: labelled readings, [{"label", "value", "flag"?}]. `flag` is a short word ("misfiring") when that
  reading is outside the good range.
- `monitors` (readiness only): [{"id", "name", "status"}], one per monitor the car reports.
Older files without them still render: the report shows the row as before.
"""

import copy
import re

from autodiag.analysis.clear_check import FAIL_MI, FAIL_WARMUPS, WARN_MI, WARN_WARMUPS

# ----------------------------------------------------------------------------- limits (the one place)
TRIM_OK = 10  # total fuel trim, either bank: within +/- this is good (band(): <= ok pass)
TRIM_WARN = 15  # up to this is worth a look, over it is bad
LAMBDA_OK = 0.03  # air-fuel ratio at cruise: this far from 1.000 or less is good
LAMBDA_WARN = 0.05
CAM_OK = 3  # cam timing error, degrees: under this is good
CAM_WARN = 6  # under this is worth a look, this or more is bad
MISFIRE_WARN = 10  # misfire count on the worst cylinder: 0 good, up to this worth a look, over it bad
READY_WARN_MAX = 1  # readiness monitors not complete (evap not counted): this many is worth a look, more is bad
COOL_WARM = 80  # coolant, deg C: the engine should reach this
COOL_WARN = 108  # a peak over this is worth a look
COOL_FAIL = 112  # a peak over this is overheating
COOL_MIN_MINUTES = 10  # this long with the engine running, never reaching COOL_WARM: thermostat stuck open
COOL_HELD_READS = 3  # a peak must be read this many times to count (one glitched read isn't an overheat)
VOLT_FAIL_LO = 13.0  # charging, engine running: under this is bad
VOLT_WARN_LO = 13.2  # under this is worth a look
VOLT_FAIL_HI = 15.0  # over this is bad
RUNNING_RPM = 500  # over this the engine is running (drive-log verdicts judge only running rows)
VOLT_SPIKES = 3  # this many settled reads over 15.5 V (analysis/charging.py's over_spike) is overcharging
VOLT_LOW_Q = 0.05  # charging judges the 5th to 95th percentile of settled running reads, not one stray read
UNDER_LOAD_RPM = 3000  # the drive must rev at least this far to judge pulling under load
UNDER_LOAD_MPH = 5  # ... while moving at least this fast
UNDER_LOAD_PCT = 50  # ... with calculated load at least this (when the log has load_pct)

# Checks fill-obd grades from the test-drive log (the rest of the obd checks come from the key-on scan).
DRIVE_CHECKS = ("idle_trims", "cruise_trims", "lambda_cruise", "under_load", "cooling", "charging")


def _n(x):
    """10 -> "10", 13.2 -> "13.2"."""
    return f"{x:g}"


def _f(c):
    return round(c * 9 / 5 + 32)


def deg_c(x):
    return f"{_n(x)} °C ({_f(x)} °F)"


def range_text(cid, limit=None):
    """The good range for a check, in one short line built from the limits above. `limit`: the catalyst test's own
    fail limit from the car (catalyst_b1/b2). None for a check with no number."""
    if cid in ("idle_trims", "cruise_trims"):
        return f"Good: within ±{TRIM_OK}%. Worth a look: {TRIM_OK} to {TRIM_WARN}%. Bad: over {TRIM_WARN}%."
    if cid == "lambda_cruise":
        return (
            f"Good: λ between {1 - LAMBDA_OK:.2f} and {1 + LAMBDA_OK:.2f}. "
            f"Worth a look: between {1 - LAMBDA_WARN:.2f} and {1 + LAMBDA_WARN:.2f}. Bad: outside that."
        )
    if cid == "cam_timing":
        return (
            f"Good: under {_n(CAM_OK)}°. Worth a look: {_n(CAM_OK)} to {_n(CAM_WARN)}°. Bad: {_n(CAM_WARN)}° or more."
        )
    if cid == "misfires":
        return f"Good: 0 on every cylinder. Worth a look: 1 to {MISFIRE_WARN}. Bad: over {MISFIRE_WARN}."
    if cid == "readiness":
        some = "1 not complete" if READY_WARN_MAX == 1 else f"1 to {READY_WARN_MAX} not complete"
        return f"Good: all complete (evap may lag). Worth a look: {some}. Bad: {READY_WARN_MAX + 1} or more."
    if cid == "cooling":
        return (
            f"Good: peaks at {_n(COOL_WARM)} to {_n(COOL_WARN)} °C. Worth a look: over {_n(COOL_WARN)} to "
            f"{_n(COOL_FAIL)} °C, or reaching {_n(COOL_WARM)} °C only briefly. "
            f"Bad: over {_n(COOL_FAIL)} °C, or under {_n(COOL_WARM)} °C after "
            f"{COOL_MIN_MINUTES} minutes running."
        )
    if cid == "charging":
        return (
            f"Good: {VOLT_WARN_LO:.1f} to {VOLT_FAIL_HI:.1f} V. Worth a look: {VOLT_FAIL_LO:.1f} to "
            f"{VOLT_WARN_LO:.1f} V, or over {VOLT_FAIL_HI:.1f} V at times. Bad: a median under {VOLT_FAIL_LO:.1f} or "
            f"over {VOLT_FAIL_HI:.1f} V, or {VOLT_SPIKES}+ reads in a row over 15.5 V. Judged on reads 10 s after the "
            "engine starts, leaving out the top and bottom 5%."
        )
    if cid == "under_load":
        return (
            f"Good: {UNDER_LOAD_RPM:,} rpm or more on the move with {UNDER_LOAD_PCT}%+ load and no misfires. "
            "Under that: not judged yet."
        )
    if cid == "codes_not_cleared":
        return (
            f"Good: {WARN_MI} mi and {WARN_WARMUPS} warm-ups or more since a clear. Worth a look: fewer. "
            f"Bad: under {FAIL_MI} mi or {FAIL_WARMUPS} warm-ups."
        )
    if cid in ("catalyst_b1", "catalyst_b2"):
        if limit is None:
            return "Lower is better. The car gave no limit; its own pass or fail is used."
        return f"Good: {limit:.3f} or lower (the car's own limit). Bad: over it."
    return None


# ----------------------------------------------------------------------------- gauges
def _zones(*edges):
    """_zones(lo, "bad", a, "warn", b, ...) -> [{from, to, band}] for consecutive edges."""
    return [{"from": edges[i], "to": edges[i + 2], "band": edges[i + 1]} for i in range(0, len(edges) - 2, 2)]


def _signed(x):
    return "0" if x == 0 else f"{x:+g}"


def pct_text(v):
    """A trim percent with its sign; zero (or what rounds to it) prints plain, never +0.0% or -0.0%."""
    s = f"{v:+.1f}"
    return ("0.0" if float(s) == 0 else s) + "%"


def gauge_scale(cid):
    """The gauge's scale for a check, from the limits above: {min, max, unit, zones, ticks}. None for a check with no
    sensible scale (catalyst pass or fail, codes cleared, readiness)."""
    if cid in ("idle_trims", "cruise_trims"):
        end = TRIM_WARN + (TRIM_WARN - TRIM_OK)
        zones = _zones(-end, "bad", -TRIM_WARN, "warn", -TRIM_OK, "good", TRIM_OK, "warn", TRIM_WARN, "bad", end)
        ticks = [-TRIM_WARN, -TRIM_OK, 0, TRIM_OK, TRIM_WARN]
        return {"min": -end, "max": end, "unit": "%", "zones": zones, "ticks": [(t, _signed(t)) for t in ticks]}
    if cid == "lambda_cruise":
        w, o = LAMBDA_WARN, LAMBDA_OK
        end = w + (w - o)
        zones = _zones(1 - end, "bad", 1 - w, "warn", 1 - o, "good", 1 + o, "warn", 1 + w, "bad", 1 + end)
        ticks = [1 - w, 1 - o, 1, 1 + o, 1 + w]
        return {"min": 1 - end, "max": 1 + end, "unit": "λ", "zones": zones, "ticks": [(t, f"{t:.2f}") for t in ticks]}
    if cid == "cam_timing":
        end = CAM_WARN + (CAM_WARN - CAM_OK)
        zones = _zones(0, "good", CAM_OK, "warn", CAM_WARN, "bad", end)
        return {"min": 0, "max": end, "unit": "°", "zones": zones, "ticks": [(t, _n(t)) for t in (0, CAM_OK, CAM_WARN)]}
    if cid == "misfires":
        end = 2 * MISFIRE_WARN
        zones = _zones(0, "good", 0.5, "warn", MISFIRE_WARN, "bad", end)
        return {
            "min": 0,
            "max": end,
            "unit": "",
            "zones": zones,
            "ticks": [(0, "0"), (MISFIRE_WARN, str(MISFIRE_WARN))],
        }
    if cid == "cooling":
        lo, hi = COOL_WARM - 20, COOL_FAIL + 8
        zones = _zones(lo, "bad", COOL_WARM, "good", COOL_WARN, "warn", COOL_FAIL, "bad", hi)
        ticks = (COOL_WARM, COOL_WARN, COOL_FAIL)
        return {"min": lo, "max": hi, "unit": "°C", "zones": zones, "ticks": [(t, _n(t)) for t in ticks]}
    if cid == "charging":
        lo, hi = VOLT_FAIL_LO - 0.5, VOLT_FAIL_HI + 0.5
        zones = _zones(lo, "bad", VOLT_FAIL_LO, "warn", VOLT_WARN_LO, "good", VOLT_FAIL_HI, "bad", hi)
        ticks = (VOLT_FAIL_LO, VOLT_WARN_LO, VOLT_FAIL_HI)
        return {"min": lo, "max": hi, "unit": "V", "zones": zones, "ticks": [(t, f"{t:.1f}") for t in ticks]}
    if cid == "under_load":
        hi = UNDER_LOAD_RPM * 3 // 2
        zones = _zones(0, "none", UNDER_LOAD_RPM, "good", hi)
        return {"min": 0, "max": hi, "unit": "rpm", "zones": zones, "ticks": [(UNDER_LOAD_RPM, f"{UNDER_LOAD_RPM:,}")]}
    return None


def _fmt(cid, v, unit):
    if cid in ("idle_trims", "cruise_trims"):
        return pct_text(v)
    if cid == "lambda_cruise":
        return f"{v:.3f}"
    if cid == "under_load":
        return f"{v:,} rpm"
    if cid == "misfires":
        return str(int(v))
    return f"{v:g}{'' if unit == '°' else ' '}{unit}"


def gauge(cid, pairs):
    """The gauge field for a check: its scale plus one marker per (label, number) reading. None without a scale or a
    reading."""
    scale = gauge_scale(cid)
    pts = [(lbl, v) for lbl, v in pairs if v is not None]
    if scale is None or not pts:
        return None
    out = {
        "min": round(scale["min"], 4),
        "max": round(scale["max"], 4),
        "unit": scale["unit"],
        "zones": [{**z, "from": round(z["from"], 4), "to": round(z["to"], 4)} for z in scale["zones"]],
        "ticks": [{"at": round(t, 4), "label": lbl} for t, lbl in scale["ticks"]],
        "readings": [{"label": lbl, "value": v, "text": _fmt(cid, v, scale["unit"])} for lbl, v in pts],
    }
    if any(lbl.startswith("B2") for lbl, _ in pts):
        out["note"] = "B1 is the side of the engine with cylinder 1, B2 the other side."
    return out


def attach(ch, range=None, readings=None, monitors=None, gauge=None):  # noqa: A002  (the fields are named so)
    """Write the range, readings, monitor list and gauge on a check right after its result is set."""
    for k, v in (("range", range), ("readings", readings), ("monitors", monitors), ("gauge", gauge)):
        if v is not None:
            ch[k] = v


def reading(label, value, flag=None):
    r = {"label": label, "value": value}
    if flag:
        r["flag"] = flag
    return r


def bank_label(b, banks):
    if banks == 1:
        return "Bank 1 (all cylinders)"
    return "Bank 1 (the side with cylinder 1)" if b == 1 else "Bank 2 (the other side)"


def bank_pairs(vals, banks):
    """[("B1", x), ("B2", y)] for a gauge, from a [bank 1, bank 2] list; a single-bank engine has only B1."""
    return [(f"B{b}", x) for b, x in zip((1, 2), vals, strict=False) if x is not None and (b == 1 or banks == 2)]


def trim_readings(t, banks):
    return [
        reading(
            bank_label(b, banks), pct_text(t[f"b{b}"]), "outside the good range" if abs(t[f"b{b}"]) > TRIM_OK else None
        )
        for b in (1, 2)
        if t.get(f"b{b}") is not None
    ]


def lambda_readings(lam, banks):
    return [
        reading(bank_label(b, banks), f"λ {x:.3f}", "outside the good range" if abs(x - 1) > LAMBDA_OK else None)
        for b, x in zip((1, 2), lam, strict=False)
        if x is not None
    ]


def cam_labels(rows):
    """One label per Mode 06 VVT test; a bank with more than one test (intake and exhaust cams) numbers them."""
    names = [r["name"].replace("VVT Monitor ", "Cam timing, ") for r in rows]
    return [n + (f", test {names[: i + 1].count(n)}" if names.count(n) > 1 else "") for i, n in enumerate(names)]


def cam_readings(rows):
    return [
        reading(name, f"{abs(r['val']):.1f}° off target", "outside the good range" if abs(r["val"]) >= CAM_OK else None)
        for name, r in zip(cam_labels(rows), rows, strict=True)
    ]


def cam_pairs(rows):
    return [
        (name.replace("Cam timing, Bank ", "B"), round(abs(r["val"]), 2))
        for name, r in zip(cam_labels(rows), rows, strict=True)
    ]


def misfire_readings(mis):
    return [reading(f"Cyl {k}", int(mis[k]), "misfiring" if mis[k] > 0 else None) for k in sorted(mis)]


# ----------------------------------------------------------------------------- readiness monitors
MONITORS = {  # id: plain name
    "MISFIRE_MONITORING": "Misfire",
    "FUEL_SYSTEM_MONITORING": "Fuel system",
    "COMPONENT_MONITORING": "Sensors and switches",
    "CATALYST_MONITORING": "Catalytic converter",
    "HEATED_CATALYST_MONITORING": "Heated catalytic converter",
    "EVAPORATIVE_SYSTEM_MONITORING": "Evap (fuel vapor)",
    "SECONDARY_AIR_SYSTEM_MONITORING": "Secondary air",
    "OXYGEN_SENSOR_MONITORING": "Oxygen sensors",
    "OXYGEN_SENSOR_HEATER_MONITORING": "Oxygen sensor heaters",
    "EGR_VVT_SYSTEM_MONITORING": "EGR and cam timing",
    "BOOST_PRESSURE_MONITORING": "Turbo boost",
    "EXHAUST_GAS_SENSOR_MONITORING": "Exhaust gas sensors",
    "NMHC_CATALYST_MONITORING": "Diesel catalyst",
    "NOX_SCR_AFTERTREATMENT_MONITORING": "Diesel NOx cleanup",
    "PM_FILTER_MONITORING": "Diesel particulate filter",
}


def monitor_name(mid):
    return MONITORS.get(mid) or mid.replace("_MONITORING", "").replace("_", " ").capitalize()


def monitor_list(monitors):
    """The scan's {monitor id: status} as the readiness check's `monitors` field."""
    return [{"id": k, "name": monitor_name(k), "status": s} for k, s in monitors.items()]


# ----------------------------------------------------------------------------- what each check is (one sentence)
ABOUT = {
    "title_clean": "No insurer ever wrote the car off (salvage, rebuilt, flood).",
    "vin_match": "The serial number the car reports matches the listing and title.",
    "mileage_consistent": "The odometer agrees with the history report.",
    "open_recalls": "Safety recalls not yet fixed; dealers fix them free.",
    "codes_not_cleared": "Clearing codes resets these counters, so low numbers can mean a hidden problem.",
    "readiness": "Clearing codes resets these self-tests, and any not complete can hide a problem; evap often lags, "
    "which is normal.",
    "mil_off": "On means the computer found a fault.",
    "stored_codes": "Faults the computer saved; pending ones aren't confirmed yet.",
    "permanent_codes": "Codes that stay until the fault is really fixed.",
    "calibration_stock": "The engine software ID; a tune can fail emissions.",
    "misfires": "Times each cylinder failed to burn its fuel.",
    "idle_trims": "Fuel the computer adds (+) or removes (-) at warm idle; near 0 is healthy.",
    "cruise_trims": "Fuel the computer adds (+) or removes (-) at highway speed; near 0 is healthy.",
    "lambda_cruise": "The air-fuel mix at cruise; 1.00 is ideal.",
    "cam_timing": "How far cam timing misses its target; high means chain or phaser wear.",
    "under_load": "Whether the engine pulls cleanly when revved hard.",
    "cold_start": "No rattle, knock or smoke at the first start of the day.",
    "cooling": "The engine warms up and doesn't overheat.",
    "charging": "The voltage the alternator holds with the engine running.",
    "catalyst_b1": "The car's own converter test; lower is better. Bank 1 is the side with cylinder 1.",
    "catalyst_b2": "The car's own converter test; lower is better. Bank 2 is the side without cylinder 1.",
    "evap": "The system that keeps fuel vapor in the tank.",
    "trans_shifts": "Smooth, on-time shifts with no slipping.",
    "brakes": "Stops straight with no grinding or pulsing.",
    "steering_suspension": "No clunks, no wander, wheel straight.",
    "oil_condition": "Milky oil can mean a head gasket leak.",
    "coolant_condition": "Coolant at the line and clean.",
    "leaks": "No wet spots of oil, coolant or fluid.",
    "tires": "Even wear, enough tread, no cracks.",
    "rust": "Frame rust can make a car unsafe.",
    "body_accident": "Mismatched paint or gaps can mean a crash.",
    "electrics_ac": "A/C, heat, windows, locks and lights work.",
}

BY = {
    "manual": "Entered by hand",
    "listing": "From the listing",
    "previsit": "From the seller's answers and the history report",
    "drive_notes": "From the drive notes",
    "walkthrough": "From the photo walkthrough",
}


def _date(*texts):
    for t in texts:
        m = re.search(r"\d{4}-\d{2}-\d{2}", str(t or ""))
        if m:
            return m.group(0)
    return None


def reading_source(sc, ch):
    """Where the check's reading came from, in plain words: "Key-on scan, 2026-12-01" or "Test drive log, ...".
    None when nothing was read yet."""
    by = ch.get("set_by")
    if ch.get("status") == "pending" and ch.get("value") in (None, ""):
        return None
    if by and by != "obd":
        d = _date(ch.get("set_at"))
        return BY.get(by, by) + (f", {d}" if d else "")
    if ch.get("source") != "obd" and by != "obd":
        return None
    drive = sc.get("drive") or {}
    log, scan = drive.get("log"), ch.get("evidence_scan") or drive.get("scan")
    parts = []
    if ch["id"] not in DRIVE_CHECKS and scan:
        parts.append("Key-on scan" + (f", {_date(scan)}" if _date(scan) else ""))
    if log and (ch["id"] in DRIVE_CHECKS or any("O2" in r.get("label", "") for r in ch.get("readings") or [])):
        parts.append("test drive log" + (f", {_date(log)}" if _date(log) else ""))
    if not parts:
        d = _date(ch.get("set_at"))
        return "Car's computer" + (f", {d}" if d else "")
    out = " and ".join(parts)
    return out[0].upper() + out[1:]


def for_report(sc):
    """A copy of the scorecard with each check's text for the report: `about` (what the check is, one sentence) and
    `reading_from`. Nothing here is saved to scorecard.json."""
    out = copy.deepcopy(sc)
    for ch in out.get("checks") or []:
        if ch.get("id") in ABOUT:
            ch["about"] = ABOUT[ch["id"]]
        src = reading_source(out, ch)
        if src:
            ch["reading_from"] = src
    return out
