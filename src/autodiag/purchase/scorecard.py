#!/usr/bin/env python3
"""Used-car purchase scorecard: one scorecard.json per car, graded and rendered to HTML.

Contract: docs/purchase-check-spec.md (schema 1, standard checks, fill-obd thresholds, grading).

    autodiag scorecard init    <dir> --year Y --make M --model M [--trim ... --price N ...]
    autodiag scorecard fill-obd <dir> [--scan PATH] [--log PATH]
    autodiag scorecard set     <dir> <check_id> <status> [--value V] [--detail D] [--supersede WHY]
    autodiag scorecard status  <dir>
    autodiag scorecard grade   <dir>
    autodiag scorecard render  <dir> [--out PATH]
    autodiag scorecard sheet   <dir> [--out PATH]   (phone negotiation sheet)
    autodiag scorecard handoff <dir> [--out PATH]   (one-page mechanic handoff, autodiag.purchase.handoff)
    autodiag compare <car> <car> [...] [--offer DIR=PRICE] [--json] [--out PATH]   (autodiag.purchase.compare)

<dir> is a car folder holding scorecard.json: a path, or (through the `autodiag` commands) a name under the data
home's listings folder (cars you are looking at) or vehicles folder. Stdlib only.
"""

import argparse
import datetime as dt
import json
import math
import re
import statistics
import sys
from html import escape as html_escape
from pathlib import Path

from autodiag import home
from autodiag.analysis import charging, clear_check  # codes_not_cleared verdict and its thresholds
from autodiag.analysis.evap_check import EVAP_CODES
from autodiag.home import resolve_dir  # the vehicle lookup moved to autodiag.home (slice 2b)
from autodiag.obd_values import NORTH_AMERICA, VIN_YEARS, light_vehicle, model_year, rows_for  # VIN year (ticket 22)
from autodiag.purchase import check_info as info  # limits, range text and plain words per check (ticket 25)
from autodiag.purchase import make_patterns
from autodiag.readers import (  # noqa: F401  (moved here from this module in slice 2b; callers still use S.<name>)
    KM_TO_MI,
    PARTIAL,
    check_scan_md,
    fnum,
    is_cruise,
    is_warm_idle,
    load_log,
    load_log_reads,
    m6_row_status,
    mph,
    newest_log,
    parse_scan,
    read_scan,
)
from autodiag.scan_data import (
    DECODE_GAP,
    NOT_READ_MARK,
    UnreadableFile,
    code_gaps,
    load_scan,
    mode0a_reply,
    mode06_tests,
    not_read,
    scan_files,
    split_gap,
)

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "purchase-report.html"
STATUSES = ("pending", "pass", "warn", "fail", "na")
SEV_RANK = {"high": 0, "medium": 1, "low": 2}

# id, group, label, source, severity, dealbreaker
STANDARD_CHECKS = [
    ("title_clean", "paperwork", "Clean title", "listing", "high", True),
    ("vin_match", "paperwork", "VIN matches listing/title", "obd", "high", True),
    ("mileage_consistent", "paperwork", "Mileage consistent with history", "research", "high", True),
    ("open_recalls", "paperwork", "No open safety recalls", "research", "low", False),
    ("codes_not_cleared", "obd", "Codes not recently cleared", "obd", "high", True),
    ("readiness", "obd", "Readiness monitors complete", "obd", "medium", False),
    ("mil_off", "obd", "Check engine light off", "obd", "high", False),
    ("stored_codes", "obd", "No stored/pending codes", "obd", "high", False),
    ("permanent_codes", "obd", "No permanent codes", "obd", "high", False),
    ("calibration_stock", "obd", "Stock engine calibration", "obd", "low", False),
    ("misfires", "engine", "No misfires (Mode 06)", "obd", "high", False),
    ("idle_trims", "engine", "Fuel trims at warm idle", "obd", "medium", False),
    ("cruise_trims", "engine", "Fuel trims at cruise", "obd", "high", False),
    ("lambda_cruise", "engine", "Air-fuel ratio at cruise", "obd", "medium", False),
    ("cam_timing", "engine", "Cam timing (VVT) on target", "obd", "medium", False),
    ("under_load", "engine", "Pulls cleanly under load", "obd", "medium", False),
    ("cold_start", "engine", "Cold start (no rattle, smoke)", "inspection", "medium", False),
    ("cooling", "cooling", "Warms up and holds temperature", "obd", "high", True),
    ("charging", "charging", "Charging voltage", "obd", "medium", False),
    ("catalyst_b1", "emissions", "Catalytic converter, bank 1", "obd", "high", False),
    ("catalyst_b2", "emissions", "Catalytic converter, bank 2", "obd", "high", False),
    ("evap", "emissions", "Evap system", "obd", "medium", False),
    ("trans_shifts", "drivetrain", "Transmission shifts", "inspection", "high", True),
    ("brakes", "drivetrain", "Brakes", "inspection", "medium", False),
    ("steering_suspension", "drivetrain", "Steering and suspension", "inspection", "medium", False),
    ("oil_condition", "inspection", "Oil (no milky residue)", "inspection", "high", True),
    ("coolant_condition", "inspection", "Coolant level and condition", "inspection", "medium", False),
    ("leaks", "inspection", "No fluid leaks", "inspection", "medium", False),
    ("tires", "inspection", "Tires", "inspection", "low", False),
    ("rust", "inspection", "Frame/subframe rust", "inspection", "high", True),
    ("body_accident", "inspection", "No accident repair signs", "inspection", "medium", False),
    ("electrics_ac", "inspection", "A/C, heat, windows, lights", "inspection", "low", False),
]

GRADE_LABELS = {
    "A": "Good deal",
    "B+": "Good deal",
    "B-": "Fair price for its condition",
    "C-": "Only if you do the repairs yourself",
    "D": "Walk away or negotiate hard",
    "F": "Walk away",
}
# condition-only labels (no market tiers)
NO_DATA_LABEL = "Not enough data yet: no scan result"  # a B on nothing read is unknown, not "no problems"
COND_LABELS = {"B": "No problems found", "C": "Minor problems found", "D": "Serious problems found", "F": "Walk away"}

# A seller (or report) admitted a recent code clear (previsit answer --cleared-days at the fail level): the car
# can't be judged yet, but it weighs heavily against it until a key-on scan's clear_check verdict settles it.
# Not a dealbreaker F (owner decision, issue #13). Every ladder rung holds back this share of the good-condition
# value for whatever the clear may hide; compare adds it to the top of the true-cost range.
CANT_JUDGE_LABEL = "Can't judge yet: codes were cleared recently"
CLEARED_RESERVE_SHARE = 0.25

# How a failed/warned check reads in a red-flag list (the check labels are phrased as the passing state).
FLAG_TITLES = {
    "mil_off": "Check engine light on",
    "stored_codes": "Stored codes",
    "permanent_codes": "Permanent codes",
    "idle_trims": "Fuel trims off at idle",
    "cruise_trims": "Fuel trims off at cruise",
    "lambda_cruise": "Air-fuel off at cruise",
    "catalyst_b1": "Bank 1 converter failing",
    "catalyst_b2": "Bank 2 converter failing",
    "evap": "Evap leak",
    "misfires": "Misfires",
    "codes_not_cleared": "Codes recently cleared",
    "readiness": "Monitors incomplete",
    "vin_match": "VIN mismatch",
    "title_clean": "Title problem",
    "mileage_consistent": "Mileage doesn't add up",
}

# Short phrases for the generated verdict paragraph.
PASS_PHRASES = {
    "misfires": "no misfires",
    "charging": "good charging",
    "cooling": "normal cooling",
    "codes_not_cleared": "nobody cleared the codes before the sale",
    "cruise_trims": "correct fuel trims at cruise",
    "cam_timing": "cam timing on target",
    "trans_shifts": "good shifts",
    "under_load": "clean pulling under load",
}


# ----------------------------------------------------------------------------- helpers


def sc_path(d):
    return d / "scorecard.json"


def load(d):
    f = sc_path(d)
    if not f.exists():
        sys.exit(f"no scorecard: {f}  (run init first)")
    try:
        sc = json.loads(f.read_bytes().decode("utf-8"))
    except UnicodeDecodeError as ex:
        raise UnreadableFile(f, f"not UTF-8 text (byte {ex.start})") from None
    except json.JSONDecodeError as ex:
        raise UnreadableFile(f, f"not valid JSON ({ex}); a cut save, or edited by hand") from None
    if not isinstance(sc, dict):
        raise UnreadableFile(f, f"holds a JSON {type(sc).__name__}, not a scorecard")
    return mask_vin_match(sc)


FULL_VIN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b", re.I)


def vin_shown(vin):
    """A VIN as every output shows it: "…" and its last 6 characters (ticket 29). Only vehicle.vin keeps it whole."""
    vin = str(vin or "")
    return "…" + vin[-6:].upper() if len(vin) > 6 else vin


def mask_vin_match(sc):
    """Every string on the vin_match check (value, detail, overrides) with any full VIN cut to its last 6, in
    place: a scorecard written before ticket 29 kept the scanned VIN whole there, and `scorecard set --value` may be
    given one. vehicle.vin, which the compare needs, is left as it is."""

    def cut(x):
        if isinstance(x, str):
            return FULL_VIN.sub(lambda m: vin_shown(m.group(0)), x)
        if isinstance(x, list):
            return [cut(v) for v in x]
        if isinstance(x, dict):
            return {k: cut(v) for k, v in x.items()}
        return x

    for ch in (sc or {}).get("checks") or []:
        if isinstance(ch, dict) and ch.get("id") == "vin_match":
            ch.update(cut(ch))
    return sc


def save(d, sc):
    mask_vin_match(sc)  # a hand-typed `scorecard set vin_match --value <VIN>` is stored as the last 6 too
    home.replace_text(sc_path(d), json.dumps(sc, indent=2, ensure_ascii=False) + "\n")  # never half (B-10)


def money(v):
    return "$" + f"{int(round(v)):,}"


def mrange(r):
    if r is None:
        return "?"
    lo, hi = r
    return money(lo) if lo == hi else f"{money(lo)}–{int(round(hi)):,}"


def fmt_pct(v):
    return f"{v:+.1f}%"


def round50(v):
    return int(math.floor(v / 50.0 + 0.5) * 50)


def ceil50(v):
    return int(math.ceil(v / 50.0 - 1e-9) * 50)


def check_map(sc):
    return {c["id"]: c for c in sc.get("checks", [])}


MAYBE_MORE = "a module's code list may be incomplete"


def maybe_more(c):
    """True for a make-pattern check that rests on a module code list with no proven end (make_patterns). The engine
    code checks say it in their own words (PARTIAL)."""
    return bool(c.get("incomplete")) and c.get("id") not in ("stored_codes", "permanent_codes")


def kept_over_partial(c):
    """True for a check whose earlier result was kept because the newest scan's module code list may be incomplete
    (make_patterns.apply writes the note)."""
    return make_patterns.MAYBE_MORE_NOTE in str(c.get("scan_note") or "")


class FillChecks(dict):
    """fill-obd's check map: a standard check the scorecard lacks (a hand-trimmed file, e.g. the demo car) is added
    as `init` makes it the first time fill-obd looks it up, never a KeyError (ticket 26). Lookups that only read
    use .get, so they add nothing."""

    def __init__(self, sc):
        super().__init__(check_map(sc))
        self.sc = sc

    def __missing__(self, cid):
        ch = self[cid] = new_check({r[0]: r for r in STANDARD_CHECKS}[cid])  # not a standard id: KeyError
        self.sc.setdefault("checks", []).append(ch)
        return ch


def new_check(row):
    cid, group, label, source, sev, db = row
    return {
        "id": cid,
        "group": group,
        "label": label,
        "source": source,
        "severity": sev,
        "dealbreaker": db,
        "status": "pending",
        "value": None,
        "detail": None,
    }


def bank2_code(scan):
    """True when the scan lists a bank 2 catalyst code (P0430-P0434), stored, pending or permanent."""
    return bool(scan and codes_from(scan, CATALYST_CODES[2]))


def bank_evidence(scan, log_cols):
    """2 when the scan or the drive log shows a bank 2 (a Mode 06 catalyst or O2 test, an oxygen sensor in PID 13 or
    1D, a logged bank 2 reading); 1 when the scan names bank 1 and no other; None when the scan can't tell."""
    names = [m["name"] for m in (scan or {}).get("mode06") or [] if re.search(r"Catalyst|O2", m["name"])]
    seen = {int(b) for n in names for b in re.findall(r"Bank (\d)", n)}
    for pid in ("13", "1D"):
        for r in rows_for((scan or {}).get("record"), "01", pid):
            seen |= {int(b) for b in re.findall(r"\bB(\d)S\d", str(r.get("value") or ""))}
    if any(b > 1 for b in seen) or (log_cols and log_cols.get("b2_data")):
        return 2
    return 1 if seen else None


def bank_count(sc, scan=None, log_cols=None):
    """1 or 2, or None when nothing tells. A sign of bank 2 wins, over a saved count too: a listed bank 2 catalyst
    code (ticket 43), then bank_evidence. Then vehicle.banks, a scan that names bank 1 only, the engine text, and
    last a drive log that has bank 1 trims and no bank 2."""
    v = sc.get("vehicle", {})
    evidence = bank_evidence(scan, log_cols)
    if bank2_code(scan) or evidence == 2:
        return 2
    if v.get("banks") in (1, 2):
        return v["banks"]
    if evidence:
        return evidence
    eng = (v.get("engine") or "").lower()
    if re.search(r"\bv-?\s?(6|8|10|12)\b|\bv(6|8|10|12)\b|flat|boxer|\bh-?4\b|\bh-?6\b|w12", eng):
        return 2
    if re.search(r"inline|\bi-?[3456]\b|\bl-?[456]\b|straight|[3456]-cyl|\b(three|four|five)[- ]cyl", eng):
        return 1
    return 1 if log_cols and log_cols.get("b1_data") else None


# ----------------------------------------------------------------------------- scan parser


# ----------------------------------------------------------------------------- log analysis


def running_reads(rows, reads, col, settle_s):
    """Values of `col` in rows that hold one (not a blank cell) with the engine running (rpm > 500), at least
    `settle_s` seconds after that running stretch began: the cranking dip, which `autodiag log` copies into the
    next few rows until the next read, and the first seconds after a start are not judged."""
    out, start = [], None
    for r, read in zip(rows, reads, strict=False):
        t = r.get("t_s")
        if (r.get("rpm") or 0) <= info.RUNNING_RPM or t is None:
            start = None
            continue
        if start is None:
            start = t
        if col in read and r.get(col) is not None and t - start >= settle_s:
            out.append(r[col])
    return out


def running_minutes(rows):
    """Minutes with the engine running (rpm > 500), summed over steps under 5 s: key-on time with the engine off
    doesn't count as warm-up time."""
    s = 0.0
    for a, b in zip(rows, rows[1:], strict=False):
        if (a.get("rpm") or 0) > info.RUNNING_RPM and a.get("t_s") is not None and b.get("t_s") is not None:
            d = b["t_s"] - a["t_s"]
            if 0 < d < 5:
                s += d
    return round(s / 60, 1)


def loaded_rpm(rows, has_load):
    """Highest rpm in a row where the car is moving and (when the log has load_pct) the engine is working
    (load at least UNDER_LOAD_PCT): a rev in park or a coasting flare isn't a pull under load (audit B-6)."""
    return round(
        max(
            (
                r.get("rpm") or 0
                for r in rows
                if (mph(r) or 0) >= info.UNDER_LOAD_MPH
                and (not has_load or (r.get("load_pct") or 0) >= info.UNDER_LOAD_PCT)
            ),
            default=0,
        )
    )


def pct(vals, q):
    """The q-th fraction of vals by nearest rank (0 = lowest, 1 = highest)."""
    v = sorted(vals)
    return v[round(q * (len(v) - 1))]


def analyze_log(path):
    cols, rows, reads = load_log_reads(path)
    has = lambda c: c in cols and any(r.get(c) is not None for r in rows)  # noqa: E731

    def total(r, b):
        s, l = r.get(f"stft{b}_pct"), r.get(f"ltft{b}_pct")  # noqa: E741
        return s + l if s is not None and l is not None else None

    read_in = {id(r): rd for r, rd in zip(rows, reads, strict=True)}  # a carried trim or λ is not another reading
    idle = [r for r in rows if is_warm_idle(r)]
    cruise_mask = [is_cruise(r) for r in rows]
    cruise = [r for r, m in zip(rows, cruise_mask, strict=False) if m]

    def trims(win):
        if len(win) < 30:
            return None
        res = {}
        for b in (1, 2):
            vals = [total(r, b) for r in win if f"stft{b}_pct" in read_in[id(r)]]
            vals = [t for t in vals if t is not None]
            res[f"b{b}"] = round(statistics.fmean(vals), 1) if len(vals) >= 30 else None
        return res

    def lam(c):
        vals = [r[c] for r in cruise if c in read_in[id(r)] and 0.5 <= r[c] <= 1.9]
        return round(statistics.median(vals), 3) if len(vals) >= 30 else None

    def crossings(c):
        n, prev = 0, None
        for r, m in zip(rows, cruise_mask, strict=False):
            v = r.get(c) if m else None
            if v is not None and prev is not None and (v - 0.45) * (prev - 0.45) < 0:
                n += 1
            prev = v
        return n

    t = [r["t_s"] for r in rows if r.get("t_s") is not None]
    cruise_s = 0.0
    for i in range(1, len(rows)):
        if (
            cruise_mask[i]
            and cruise_mask[i - 1]
            and rows[i].get("t_s") is not None
            and rows[i - 1].get("t_s") is not None
        ):
            d = rows[i]["t_s"] - rows[i - 1]["t_s"]
            if 0 < d < 5:
                cruise_s += d
    # charging: settled reads only (charging.py's 10 s settle); low judged on the median, as charging.py does, with
    # the 5th to 95th percentile shown, so one read taken while cranking can't set the verdict (audit B-2)
    volts = running_reads(rows, reads, "module_V", charging.SETTLE["idle"])
    cool = [r["coolant_C"] for r in rows if r.get("coolant_C") is not None]
    cool_reads = sorted((r["coolant_C"] for r, rd in zip(rows, reads, strict=False) if "coolant_C" in rd), reverse=True)
    speeds = [r["speed_kph"] for r in rows if r.get("speed_kph") is not None]
    # minutes until coolant first reached 80 °C
    warm_min = None
    for r in rows:
        if (r.get("coolant_C") or -99) >= 80 and r.get("t_s") is not None:
            warm_min = (r["t_s"] - t[0]) / 60 if t else None
            break
    wide = has("b1s1_lambda")
    drive = {
        "minutes": round((t[-1] - t[0]) / 60, 1) if len(t) > 1 else 0,
        "samples": len(rows),
        "cruise_minutes": round(cruise_s / 60, 1),
        "max_mph": round(max((mph(r) for r in rows if mph(r) is not None), default=0)),
        "max_rpm": round(max((r.get("rpm") or 0 for r in rows), default=0)),
        "loaded_rpm": loaded_rpm(rows, has("load_pct")),
        "has_speed": has("speed_kph"),
        "trims": {"idle": trims(idle), "cruise": trims(cruise)},
        "idle_samples": len(idle),
        "cruise_samples": len(cruise),
        "lambda_cruise": [lam("b1s1_lambda"), lam("b2s1_lambda")] if wide else None,
        "coolant_max_C": round(max(cool)) if cool else None,
        # the hottest temperature at least COOL_HELD_READS reads reached: one glitched read isn't an overheat
        "coolant_held_C": round(cool_reads[info.COOL_HELD_READS - 1])
        if len(cool_reads) >= info.COOL_HELD_READS
        else None,
        "run_minutes": running_minutes(rows),  # warm-up time counts the engine running, not key-on time (B-3)
        "moved": any(v > 0 for v in speeds) if speeds else None,
        "volts": [round(pct(volts, info.VOLT_LOW_Q), 1), round(pct(volts, 1 - info.VOLT_LOW_Q), 1)] if volts else None,
        # charging.py's regulator rule: 3+ rows in a row over 15.5 V (longest_run) fail
        "volts_median": round(statistics.median(volts), 2) if volts else None,
        "volts_spikes": charging.longest_run(volts, charging.THRESHOLDS["over_spike"]),
        "s2_crossings": (
            {
                "b1": crossings("o2_b1s2_V") if has("o2_b1s2_V") else None,
                "b2": crossings("o2_b2s2_V") if has("o2_b2s2_V") else None,
                "samples": max(
                    sum(m and c in rd for m, rd in zip(cruise_mask, reads, strict=False))
                    for c in ("o2_b1s2_V", "o2_b2s2_V")
                ),
            }
            if len(cruise) >= 30
            else None
        ),
    }
    b1_data, b2_data = (
        any(has(c) for c in (f"stft{b}_pct", f"b{b}s1_lambda", f"o2_b{b}s1_V", f"o2_b{b}s2_V")) for b in (1, 2)
    )
    extra = {"b1_data": b1_data, "b2_data": b2_data, "warm_min": warm_min, "has_wideband": wide}
    return drive, extra


# ----------------------------------------------------------------------------- fill-obd rules
def stamp(ch, by):
    """Who last wrote this check, and when (`set_by`, `set_at`). `source` is taken: it is the check's category.
    Writers: obd (fill-obd), manual (scorecard set), listing (init), vin (scorecard vin), previsit, drive_notes,
    walkthrough."""
    ch["set_by"], ch["set_at"] = by, dt.datetime.now().isoformat(timespec="seconds")


def setc(ch, status, value=None, detail=None, by="obd"):
    ch["status"], ch["value"], ch["detail"] = status, value, detail
    ch.pop("scan_note", None)  # a fresh result: no "couldn't read, kept" note
    ch.pop("override_write", None)  # another writer's result: a new base, not an override's hand decision
    for k in ("range", "readings", "monitors", "gauge"):  # belong to the old result; the new one attaches its own
        ch.pop(k, None)
    stamp(ch, by)


def override_lines(ch):
    """Display-time text for the check's active `scorecard set --supersede` overrides (not undone: the one rule,
    the same one that silences their steps), latest first. Each is the override's line, "(check now <status>)"
    when the check has since moved off the override's `to`, and the override's own --value/--detail (`wrote`).
    None of this is ever stored in the check's value/detail: every view renders it from `overrides[]` (the report's
    shownDetail() does the same), so no writer has to keep it in sync."""
    out = []
    for ov in reversed(standing_overrides(ch)):
        if not ov.get("line"):
            continue
        w = ov.get("wrote") or {}
        seg = ov["line"]
        if ov.get("to") and ov["to"] != ch.get("status"):
            seg += f" (check now {ch.get('status')})"
        if w.get("value"):
            seg += f" ({w['value']})"
        if w.get("detail"):
            seg += " · " + w["detail"]
        out.append(seg)
    return out


def display_detail(ch):
    """The check's detail as shown: the active overrides' text first, then the stored detail."""
    return " · ".join(override_lines(ch) + ([ch["detail"]] if ch.get("detail") else [])) or None


def override_write(ch):
    """The standing override this check's last write restated (`scorecard set` at that override's status), or
    None. Such a write is the hand decision of that override, never a walkthrough base."""
    if ch.get("set_by") != "manual" or not ch.get("override_write"):
        return None
    return next((ov for ov in standing_overrides(ch) if ov.get("id") == ch["override_write"]), None)


def band(x, ok, warn):
    return "pass" if x <= ok else ("warn" if x <= warn else "fail")


NOT_READ_TEXT = {
    "readiness": "readiness and the check engine light",
    "pids": "miles since the clear",
    "mode06": "Mode 06",
}
NOT_READ_CHECKS = {
    "readiness": ("readiness", "mil_off", "codes_not_cleared", "evap"),
    "pids": ("codes_not_cleared",),
    "mode06": ("misfires", "cam_timing", "catalyst_b1", "catalyst_b2", "evap"),
}


# Checks apply_scan decides from the key-on scan: each records the scan that set it (evidence_scan), so a check
# kept because a newer scan couldn't read its section still names its real evidence (handoff, #80).
SCAN_CHECKS = (
    "codes_not_cleared",
    "readiness",
    "mil_off",
    "stored_codes",
    "permanent_codes",
    "misfires",
    "cam_timing",
    "catalyst_b1",
    "catalyst_b2",
    "evap",
)


PERM_UNSUPPORTED = "Not supported on this car: no Mode 0A (cars before about 2010 don't have permanent codes)"


def keep_unread(C, scan, sections):
    """Mark each check fed by a section the scan couldn't read: its result is kept as it was, with a note (never
    downgraded to pending/na because the data is missing). -> {check id: note}."""
    texts = {}
    for sec in ("readiness", "pids", "mode06"):
        if sec in sections:
            for cid in NOT_READ_CHECKS[sec]:
                texts.setdefault(cid, []).append(NOT_READ_TEXT[sec])
    file = (scan.get("record") or {}).get("file") or "the key-on scan"
    notes = {}
    for cid, t in texts.items():
        if C[cid]["status"] == "pending":  # nothing earlier to keep: say what wasn't read (autodiag slice 6)
            setc(C[cid], "pending", None, f"Not read: {file} couldn't read {' or '.join(t)}. Re-scan with the key on")
            continue
        C[cid]["scan_note"] = notes[cid] = f"{file} couldn't read {' or '.join(t)}; kept previous result"
    return notes


def keep_unread_codes(ch, scan, what):
    """A code list the scan stopped before reading (`not_read: codes`, autodiag slice 4d) is unknown, never none: a
    decided check keeps its result with a note (as keep_unread), an undecided one says it wasn't read."""
    file = (scan.get("record") or {}).get("file") or "the key-on scan"
    if ch["status"] == "pending":
        setc(
            ch,
            "pending",
            None,
            f"Not read: {file} stopped before it read the {what} (unknown, not none). Re-scan with the key on",
        )
    else:
        ch["scan_note"] = f"{file} couldn't read the {what}; kept previous result"


# vehicle.vin_source: where vehicle.vin came from, listing | seller | title | scan (ticket 22). vin_match passes only
# against the first three.
LISTED_VIN = {"listing": "the listing", "seller": "the seller", "title": "the title"}


def scan_year(scan):
    """The year the scan was taken: from its file date, else this year."""
    return int(scan["date"][:4]) if re.match(r"\d{4}", str(scan.get("date") or "")) else dt.date.today().year


def vin_year(vin, taken):
    """The VIN's model year when the VIN alone settles it: a North American car or light truck VIN with position 7
    readable (49 CFR 565.15), and not later than the year after the scan. Else None: other markets, masked or odd
    VINs, and a year in the future (position 10 '5' with a letter at 7 reads 2035) say nothing for sure."""
    vin = (vin or "").upper()
    if len(vin) != 17 or vin[0] not in NORTH_AMERICA or not light_vehicle(vin) or not vin[6].isalnum():
        return None
    y = model_year(vin, taken)
    return y if y and y <= taken + 1 else None


def vin_year_warning(vin, listed, taken):
    """The year-mismatch line, or None. Position 10 repeats every 30 years: no warning when any of its years matches
    the listing. Then: the one year a North American VIN settles (vin_year), or every year the code can be up to the
    year after the scan. A VIN that names only future years warns nothing."""
    vin = (vin or "").upper()
    try:
        listed = int(listed)
    except (TypeError, ValueError):
        return None
    if len(vin) != 17 or vin[9] not in VIN_YEARS:
        return None
    first = 1980 + VIN_YEARS.index(vin[9])
    if (listed - first) % 30 == 0:
        return None
    one = vin_year(vin, taken)
    years = [one] if one else [y for y in range(first, taken + 2, 30)]
    if not years or (vin[0] in NORTH_AMERICA and light_vehicle(vin) and vin[6].isalnum() and not one):
        return None  # only a future year: nothing to compare
    said = " or ".join(str(y) for y in years)
    return f"VIN says {said}, listing says {listed}: the model research may be for the wrong car"


VIN_NO_SOURCE = (
    "The car's VIN matches the scorecard's VIN, but the scorecard doesn't say where that VIN came from (it may be a"
    " copy of an earlier scan). If it came from the listing, the seller or the title, record it with"
    " `autodiag scorecard vin <car> <VIN> --source listing|seller|title`, then run fill-obd again"
)


def vin_check(sc, ch, scan):
    """vin_match from the scan's VIN. It passes only against a VIN from the listing, the seller or the title, never
    against one fill-obd copied from a scan. A scorecard from before vehicle.vin_source (no source) counts as a scan
    copy when its VIN equals this scan's (pending, the detail names the fix), and as the listing's otherwise. Then
    the model-year check (VIN position 10 against vehicle.year), offline."""
    v = sc.setdefault("vehicle", {})
    got = scan["vin"]
    shown = vin_shown(got)  # the value and detail show the last 6 only; vehicle.vin keeps the whole VIN (ticket 29)
    src = v.get("vin_source")
    if not v.get("vin"):
        v["vin"], v["vin_source"] = got, "scan"
        setc(ch, "pending", shown, VIN_FROM_CAR)
    elif v["vin"].upper() == got.upper():
        if src in LISTED_VIN:
            setc(ch, "pass", shown, f"The car's computer reports the same VIN as {LISTED_VIN[src]}")
        elif ch.get("set_by") in (None, "obd"):  # a hand decision (the title compared by eye) stays
            setc(ch, "pending", shown, VIN_FROM_CAR if src == "scan" else VIN_NO_SOURCE)
    else:
        said = LISTED_VIN.get(src) or ("an earlier scan" if src == "scan" else "the listing")
        listed = vin_shown(v["vin"])
        same_tail = " (they differ before the last 6 characters)" if listed == shown else ""
        setc(ch, "fail", shown, f"The car reports {shown}, but {said} says {listed}{same_tail}")
    set_year_warning(ch, got, v.get("year"), scan_year(scan))


def set_year_warning(ch, vin, listed, taken):
    ch.pop("year_warning", None)
    w = vin_year_warning(vin, listed, taken)
    if w:
        ch["year_warning"] = w


VIN_FROM_CAR = "VIN read from the car; compare it to the title and the dash plate"
PERM_NO_REPLY = "No Mode 0A reply; if this car is 2010 or later, rescan (it may have timed out)"
PERM_TIMEOUT = "No Mode 0A reply, but a {year} car has permanent codes: the read likely timed out. Rescan"


def permanent_unanswered(sc, C, scan, state):
    """permanent_codes when no ECU gave a code list for Mode 0A. ECUs that refused it (7F 0A 11/12/31): na. Silence
    (NO DATA, a timeout): pending on a 2010 or later car, which must answer (the VIN's year, else vehicle.year); na
    on an earlier one; with no year at all na, and the detail says to rescan if the car is 2010 or later."""
    if state == "refused":
        setc(C["permanent_codes"], "na", "not supported", PERM_UNSUPPORTED)
        return
    year = vin_year(scan.get("vin"), scan_year(scan))
    if not year:  # no sure year in the VIN: the card's own year
        try:
            year = int((sc.get("vehicle") or {}).get("year"))
        except (TypeError, ValueError):
            year = None
    if year and year >= 2010:
        setc(C["permanent_codes"], "pending", None, PERM_TIMEOUT.format(year=year))
    elif year:
        setc(C["permanent_codes"], "na", "not supported", PERM_UNSUPPORTED)
    else:
        setc(C["permanent_codes"], "na", "not supported", PERM_NO_REPLY)


def apply_scan(sc, scan, banks):
    C = FillChecks(sc)
    nr = not_read(scan.get("record"))
    for ch in C.values():
        ch.pop("scan_note", None)
    keep_unread(C, scan, nr)
    sc.setdefault("vehicle", {})
    # vin_match
    if scan["vin"] and NOT_READ_MARK in str(scan["vin"]):  # the scan stopped before the VIN: unknown, not a VIN
        if C["vin_match"]["status"] == "pending":
            setc(C["vin_match"], "pending", None, f"Not read: the scan {scan['vin']}")
    elif scan["vin"]:
        vin_check(sc, C["vin_match"], scan)
    # codes_not_cleared: one verdict, thresholds in autodiag.analysis.clear_check
    rec = scan.get("record") or {
        "since_clear": {
            "distance_km": scan["distance_km"],
            "minutes": scan["minutes_since_clear"],
            "warmups": int(scan["warmups"]) if scan["warmups"] is not None else None,
        },
        "readiness": scan["monitors"],
        "codes": scan["dtcs"],
        "dtc_undecoded": [
            m
            for m, k in (("03", "stored"), ("07", "pending"), ("0A", "permanent"))
            if k in (scan.get("dtcs_undecoded") or [])
        ],
    }
    cc = clear_check.verdict(rec, scan.get("prev_record"))
    ch = C["codes_not_cleared"]
    weak = (cc["miles"] is None and cc["warmups"] is None and not cc["cleared_since_prev"]) or bool(
        nr & {"readiness", "pids"}
    )
    # Can't tell → leave it. Never replace a decided check (a fill-obd run or a hand-set value, e.g. from
    # FORScan) with a weaker verdict that has no since-clear counters behind it.
    # Codes read fine but gone since the last scan, with the clear counters unread: the classic cleared-codes
    # sign, so a kept pass can't stand (#80). The previous stored/pending lists are on stored_codes.
    if "codes" in C["stored_codes"]:
        before = set(C["stored_codes"].get("codes") or []) | set(C["stored_codes"].get("pending_codes") or [])
    else:  # an older scorecard without the exact lists: the previous scan's own
        pc = (scan.get("prev_record") or {}).get("codes") or {}
        before = set(pc.get("stored") or []) | set(pc.get("pending") or [])
    now = set(scan["dtcs"].get("stored") or []) | set(scan["dtcs"].get("pending") or [])
    gone = sorted(before - now) if not ({"stored", "pending"} & set(scan.get("dtcs_undecoded") or [])) else []
    # Only a pass (or nothing decided) softens to "can't judge": a decided fail/warn (a clear already seen)
    # stays, since vanished codes are more evidence of a clear, not less.
    if nr & {"readiness", "pids"} and gone and ch["status"] not in ("fail", "warn"):
        since = scan.get("prev_fill_scan") or "the last scan"
        still = [c for c in gone if c in (scan["dtcs"].get("permanent") or [])]
        setc(
            ch,
            "pending",
            None,
            f"Can't judge: stored codes {', '.join(gone)} are gone since {since}"
            + (f" ({', '.join(still)} still permanent)" if still else "")
            + " and this scan couldn't read the clear counters (adapter/read failure). Re-scan with the key on",
        )
    elif cc["status"] != "pending" and not (weak and ch["status"] != "pending"):
        val = cc["value"].replace(" and ", " · ") if cc["value"] else None
        det = cc["text"]["buyer"] + (
            f" ({cc['engine_hours']:,.0f} engine hours since the clear)"
            if cc["engine_hours"] is not None and cc["verdict"] != "unknown"
            else ""
        )
        setc(ch, cc["status"], val, det)
        info.attach(
            ch,
            info.range_text("codes_not_cleared"),
            [
                info.reading(lbl, x)
                for lbl, x in (
                    ("Miles since the clear", f"{round(cc['miles']):,} mi" if cc["miles"] is not None else None),
                    ("Warm-ups since the clear", cc["warmups"]),
                )
                if x is not None
            ],
        )
    elif cc["verdict"] == "not_judged":  # old counters, but codes or monitors unread (autodiag slice 5): unknown
        if ch["status"] == "pending":
            setc(ch, "pending", cc["value"].replace(" and ", " · ") if cc["value"] else None, cc["text"]["buyer"])
        else:
            ch.setdefault(
                "scan_note", f"{cc['scan'] or 'the key-on scan'} couldn't read {cc['reason']}; kept previous result"
            )
    # readiness
    if scan["monitors"] and "readiness" not in nr:
        inc = [k for k, s in scan["monitors"].items() if s == "incomplete" and not k.startswith("EVAPORATIVE")]
        tot = len(scan["monitors"])
        done = sum(1 for s in scan["monitors"].values() if s == "complete")
        st = "pass" if not inc else ("warn" if len(inc) <= info.READY_WARN_MAX else "fail")
        det = (
            "All monitors complete"
            if done == tot
            else "All monitors complete except evap, which is normal"
            if not inc
            else "Incomplete: " + ", ".join(k.replace("_MONITORING", "").replace("_", " ").lower() for k in inc)
        )
        setc(C["readiness"], st, f"{done}/{tot} complete", det)
        info.attach(C["readiness"], info.range_text("readiness"), monitors=info.monitor_list(scan["monitors"]))
    # MIL / codes
    if scan["mil"] is not None and "readiness" not in nr:
        setc(
            C["mil_off"],
            "fail" if scan["mil"] else "pass",
            "ON" if scan["mil"] else "off",
            "Check engine light is on" if scan["mil"] else "Check engine light is off",
        )
    d = scan["dtcs"]
    stored, pending, perm = (list(dict.fromkeys(d[k])) for k in ("stored", "pending", "permanent"))
    undec = set(scan.get("dtcs_undecoded") or [])
    codes_unread = "codes" in nr  # the scan stopped before or during its code reads (autodiag slice 4d)
    if not (codes_unread and "stored" in undec):  # an unread list never replaces the exact codes compare uses
        C["stored_codes"]["codes"], C["stored_codes"]["pending_codes"] = stored, pending  # exact codes for compare
    if not (codes_unread and "permanent" in undec):
        C["permanent_codes"]["codes"] = perm
    # A list read from a reply that broke off is a floor, not the list: say so and keep the car provisional
    # (compare: "code list incomplete"), never let it read as the exact codes (#39).
    C["stored_codes"]["incomplete"] = bool({"stored", "pending"} & undec)
    C["permanent_codes"]["incomplete"] = "permanent" in undec
    # Modules on the roster that didn't answer the stored/pending read (ticket 16): the codes from the others are
    # real, theirs unknown. Named instead of "couldn't decode", which is a different failure. Each list's note sits
    # on that list, so a silent pending read never casts doubt on a complete stored list.
    gaps = code_gaps(scan.get("record") or {})
    split = {k: split_gap(gaps[k]) for k in ("stored", "pending") if k in gaps}
    no_answer = {k: f"no answer from {', '.join(sl)}" for k, (base, sl) in split.items() if sl and not base}
    garbled_silent = {  # a reply that broke off and a module that sent nothing: name both (ticket 29)
        k: f"no answer from {', '.join(sl)}" for k, (base, sl) in split.items() if sl and base == DECODE_GAP
    }
    note = {
        k: (
            f" ({no_answer[k]}: more may be missing)"
            if k in no_answer
            else f" (couldn't decode the rest; {garbled_silent[k]}: more may be missing)"
            if k in garbled_silent
            else f" {PARTIAL}"
        )
        if k in undec
        else ""
        for k in ("stored", "pending")
    }

    def unknown_cause(k):
        base, sl = split.get(k, (DECODE_GAP, []))
        names = f"no answer from {', '.join(sl)}" if sl else ""
        if base == "no ECU answered":
            return "no ECU answered"
        if base == DECODE_GAP or not base and not sl:
            return "the reply couldn't be decoded" + (f"; {names}" if names else "")
        return names or base

    if stored:
        if note["stored"] == note["pending"]:  # one cause for both lists (or none): one note at the end
            detail = ("; pending: " + ", ".join(pending) if pending else "") + note["stored"]
        else:
            detail = note["stored"] + (
                "; pending: " + (", ".join(pending) or "none from the modules that answered") + note["pending"]
                if pending or note["pending"]
                else ""
            )
        setc(C["stored_codes"], "fail", ", ".join(stored) + note["stored"], "Stored: " + ", ".join(stored) + detail)
    elif codes_unread and {"stored", "pending"} & undec:
        keep_unread_codes(
            C["stored_codes"], scan, " and ".join(k for k in ("stored", "pending") if k in undec) + " codes"
        )
    elif "pending" in undec and "stored" not in undec:  # stored read in full and empty, pending unknown (ticket 29)
        setc(
            C["stored_codes"],
            "pending",
            ", ".join(pending) or None,
            f"No stored codes; pending codes unknown ({unknown_cause('pending')})"
            + (f", pending seen: {', '.join(pending)}" if pending else "")
            + ". Read them with another scan tool",
        )
    elif {"stored", "pending"} & undec:  # unknown codes: never pass or warn
        setc(
            C["stored_codes"],
            "pending",
            ", ".join(pending) or None,
            (
                f"The modules that answered sent no stored code, but {' and '.join(dict.fromkeys(no_answer.values()))}"
                ": codes unknown"
                if no_answer and not garbled_silent
                else "No ECU answered the code read: codes unknown"
                if all(gaps.get(k) == "no ECU answered" for k in ("stored", "pending") if k in undec)
                else "The car answered, but its code reply couldn't be decoded"
                + "".join(f" and {x}" for x in dict.fromkeys([*garbled_silent.values(), *no_answer.values()]))
                + ": codes unknown"
            )
            + (f" (pending seen: {', '.join(pending)})" if pending else "")
            + ". Read them with another scan tool",
        )
    elif pending:
        setc(C["stored_codes"], "warn", ", ".join(pending), "Pending only (not yet confirmed): " + ", ".join(pending))
    else:
        setc(C["stored_codes"], "pass", "none", "No stored or pending codes")
    m0a = mode0a_reply(scan.get("record"))  # the raw reply decides; the .md's "not supported" line if none kept
    if m0a is None and "permanent" in (scan.get("dtcs_unsupported") or []):
        m0a = "silent"
    if perm:
        part = f" {PARTIAL}" if C["permanent_codes"]["incomplete"] else ""
        setc(
            C["permanent_codes"],
            "fail",
            f"{len(perm)} permanent{part}",
            ", ".join(perm)
            + " stay stored until the faults are fixed and the monitors pass. It fails an emissions inspection"
            + part,
        )
    elif codes_unread and "permanent" in undec:
        keep_unread_codes(C["permanent_codes"], scan, "permanent codes")
    elif "permanent" in (scan.get("dtcs_undecoded") or []) or m0a == "unknown":
        setc(C["permanent_codes"], "pending", None, "The permanent-code reply couldn't be decoded: codes unknown")
    elif m0a in ("refused", "silent"):  # no code list from Mode 0A: unknown, never "none" (ticket 21)
        permanent_unanswered(sc, C, scan, m0a)
    else:
        setc(C["permanent_codes"], "pass", "none", "No permanent codes")
    # calibration
    if scan["calid"] or scan["cvn"]:
        val = "CALID " + (scan["calid"] or "n/a") + " · CVN " + (scan["cvn"] or "n/a")
        claims = " ".join(sc.get("listing", {}).get("claims") or []).lower()
        tuned = any(w in claims for w in ("tune", "tuned", "flash", "chip"))
        det = (
            "Listing mentions a tune: compare CALID/CVN to the stock calibration"
            if tuned
            else "Compare to the stock calibration for this VIN if in doubt"
        )
        setc(C["calibration_stock"], "pending", val, det)
    # Mode 06 (not read in this scan: every check it feeds keeps its result, see keep_unread)
    if "mode06" in nr:
        apply_code_fails(C, scan, banks)
        return
    m6 = scan["mode06"]
    mis = {}
    for r in m6:
        mm = re.match(r"Misfire Cylinder (\d+)", r["name"])
        if mm and r["desc"].lower().startswith("misfire counts for last") and r["val"] is not None:
            mis[int(mm.group(1))] = r["val"]
    if mis:
        mx = max(mis.values())
        st = "pass" if mx == 0 else ("warn" if mx <= info.MISFIRE_WARN else "fail")
        val = " / ".join(str(int(mis[k])) for k in sorted(mis))
        det = (
            f"All {len(mis)} cylinders read 0 on the misfire counter"
            if mx == 0
            else "Misfires counted on cylinder " + ", ".join(str(k) for k in sorted(mis) if mis[k] > 0)
        )
        setc(C["misfires"], st, val, det)
        info.attach(
            C["misfires"],
            info.range_text("misfires"),
            info.misfire_readings(mis),
            gauge=info.gauge("misfires", [(f"Cyl {k}", int(mis[k])) for k in sorted(mis)]),
        )
    vvt_all = [r for r in m6 if r["name"].startswith("VVT Monitor") and r["val"] is not None]
    vvt_ran = [r for r in vvt_all if ran(r)]  # NOT RUN rows are no reading (audit B-5, as B-1)
    vvt_rows = [r for r in vvt_ran if is_degrees(r)]  # the 3/6° buying limits read degrees only
    vvt_other = [r for r in vvt_ran if not is_degrees(r)]  # other units: the car's own PASS/FAIL
    other_fail = [r for r in vvt_ran if r.get("fail")]  # the car's own FAIL counts on any row, degrees too
    vvt = [abs(r["val"]) for r in vvt_rows]
    if vvt:
        mx = max(vvt)
        st = "pass" if mx < info.CAM_OK else ("warn" if mx < info.CAM_WARN else "fail")
        det = "Cam phasers on target" if st == "pass" else "Cam timing error is high: chain stretch or phaser wear"
        if other_fail:
            st = "fail"
            det = "The car failed its own VVT test: " + ", ".join(sorted({r["name"] for r in other_fail}))
        val = f"{min(vvt):.1f}–{mx:.1f}° error" + (" · the car failed a VVT test" if other_fail else "")
        setc(C["cam_timing"], st, val, det)
        info.attach(
            C["cam_timing"],
            info.range_text("cam_timing"),
            info.cam_readings(vvt_rows),
            gauge=info.gauge("cam_timing", info.cam_pairs(vvt_rows)),
        )
    elif vvt_other:
        setc(
            C["cam_timing"],
            "fail" if other_fail else "pass",
            " / ".join(f"{r['val']:g} {r['unit']}".strip() for r in vvt_other),
            "The car failed its own VVT test: chain stretch or phaser wear"
            if other_fail
            else "VVT tests inside the car's own limits",
        )
        info.attach(
            C["cam_timing"],
            "Judged by the car's own limits: these VVT tests are not in degrees.",
            [
                info.reading(
                    r["name"], f"{r['val']:g} {r['unit']}".strip(), "the car failed this test" if r["fail"] else None
                )
                for r in vvt_other
            ],
        )
    elif vvt_all:
        setc(C["cam_timing"], "pending", "not run", "VVT tests have not run since the codes were last cleared")
    else:
        setc(C["cam_timing"], "na", None, "No VVT results in Mode 06")
    cat, cat_not_run = {}, set()
    for r in m6:
        mm = re.match(r"Catalyst Monitor Bank (\d)", r["name"])
        if not mm:
            continue
        b = int(mm.group(1))
        if not ran(r):  # all zeros: the test hasn't run since the last clear, never a 0.000 pass (audit B-1)
            cat_not_run.add(b)
        elif b not in cat or (r["fail"], r["val"] or 0) > (cat[b]["fail"], cat[b]["val"] or 0):
            cat[b] = r  # the worst row that ran: a failing row is never hidden by a later one
    for b in (1, 2):
        ch = C[f"catalyst_b{b}"]
        if b > banks:
            setc(ch, "na", None, "Single-bank engine")
        elif b not in cat and b in cat_not_run:
            setc(ch, "pending", "not run", "Catalyst monitor has not run since the codes were last cleared")
        elif b in cat:
            r = cat[b]
            st = "fail" if r["fail"] else "pass"
            setc(
                ch,
                st,
                f"{r['val']:.3f} / {r['max']:.3f}" if r["max"] is not None else f"{r['val']:.3f}",
                "Mode 06 score over the fail limit (lower is better)"
                if r["fail"]
                else "Mode 06 score inside the limit (lower is better)",
            )
            info.attach(
                ch,
                info.range_text(f"catalyst_b{b}", r["max"]),
                [info.reading("Test score", f"{r['val']:.3f}", "over the limit" if r["fail"] else None)]
                + ([info.reading("Fail limit", f"{r['max']:.3f}")] if r["max"] is not None else []),
            )
        else:
            setc(ch, "na" if b == 2 and banks == 1 else "pending", None, "No catalyst result in Mode 06")
    if cat:
        h = sc.setdefault("mode06_history", {})
        lim = next((r["max"] for r in cat.values() if r["max"] is not None), None)
        if lim is not None:
            h["catalyst_limit"] = round(lim, 3)
        hist = h.setdefault("catalyst", [])
        entry = {
            "date": scan["date"] or dt.date.today().isoformat(),
            "b1": round(cat[1]["val"], 3) if 1 in cat else None,
            "b2": round(cat[2]["val"], 3) if 2 in cat else None,
        }
        hist[:] = [e for e in hist if e.get("date") != entry["date"]] + [entry]
        hist.sort(key=lambda e: e.get("date") or "")
    ev = [r for r in m6 if "EVAP" in r["name"].upper() or r["name"].startswith("Purge")]
    if scan.get("record"):  # judge real tests, not rows: an evap split-limit pair is one test (scan_data)
        ev = [
            {"name": t["mid_name"] or f"MID 0x{t['mid']:02X}", "fail": t["status"] == "FAIL", "status": t["status"]}
            for t in mode06_tests(scan["record"])
            if t.get("mid") is not None and 0x39 <= t["mid"] <= 0x3D
        ]
    ev_not_run = bool(ev) and not any(ran(r) for r in ev)
    ev_skipped = sorted({r["name"] for r in ev if not ran(r)})
    # A leak test (0.150", 0.090", 0.040", 0.020"; not purge flow) listed but none ran: the car hasn't checked for a
    # leak, whatever purge flow or the monitor flag say (ticket 43). A car that lists no leak test keeps its monitor.
    leak_listed = [r for r in ev if not is_purge(r)]
    leak_not_run = bool(leak_listed) and not any(ran(r) for r in leak_listed)
    ev = [r for r in ev if ran(r)]  # a NOT RUN test is not a pass (audit B-1; evap_check reads it the same way)
    evap_mon = next((s for k, s in scan["monitors"].items() if k.startswith("EVAPORATIVE")), None)
    if any(r["fail"] for r in ev):
        names = sorted({r["name"] for r in ev if r["fail"]})
        size = [re.search(r'\(([\d.]+")\)', n).group(1) for n in names if re.search(r'\(([\d.]+")\)', n)]
        setc(
            C["evap"],
            "fail",
            (" / ".join(size) + " fail") if size else "fail",
            "Failed: " + ", ".join(names) + ". Needs a smoke test to find the leak",
        )
    elif evap_mon == "incomplete":
        setc(C["evap"], "pending", "incomplete", "monitor not complete")
    elif leak_not_run:
        setc(
            C["evap"],
            "pending",
            "not run",
            "Evap leak tests have not run since the codes were last cleared"
            + (" (only purge flow has a result)" if ev else ""),
        )
    elif ev and not leak_listed and evap_mon != "complete":  # purge flow ran, but nothing says a leak test did
        setc(C["evap"], "pending", "not run", "No evap leak test result (only purge flow has a result)")
    elif evap_mon == "complete" and not leak_listed:  # the monitor is trusted, but no leak test result to cite
        setc(
            C["evap"],
            "pass",
            "pass",
            "Evap monitor complete; Mode 06 lists no leak test" + (" (only purge flow has a result)" if ev else ""),
        )
    elif ev or evap_mon == "complete":
        setc(
            C["evap"],
            "pass",
            "pass",
            "Evap tests pass"
            if not ev_skipped
            else ("Evap tests that ran pass; not run yet: " if ev else "Evap monitor complete; not run yet: ")
            + ", ".join(ev_skipped),
        )
    elif ev_not_run:
        setc(C["evap"], "pending", "not run", "Evap tests have not run since the codes were last cleared")
    apply_code_fails(C, scan, banks)
    if scan.get("record"):  # a make's known weak spots from engine and module codes (ticket 39: GMT800)
        added = make_patterns.apply(sc, scan["record"])
        if any(r["id"] == "mode06_class2" for r in added):  # these rows read only the CAN Mode 06: point to the other
            for ch in (C["catalyst_b1"], C["catalyst_b2"], C["evap"]):
                detail = ch.get("detail") or ""
                if "Mode 06" in detail and CLASS2_NOTE not in detail:
                    ch["detail"] = detail + CLASS2_NOTE


CLASS2_NOTE = " (GM Class 2 Mode 06 has its own row)"
EVAP_FAIL_CODES = frozenset(c for c in EVAP_CODES if "P0440" <= c <= "P0457")  # the evap leak family (ticket 43)
CODE_FAIL_HEAD = re.compile(r"P\w{4} \([a-z, ]+\)(?:, P\w{4} \([a-z, ]+\))*: the car flagged [^.;]*")  # its detail
CATALYST_CODES = {  # catalyst efficiency codes per bank (SAE J2012: P0420-P0424 bank 1, P0430-P0434 bank 2)
    1: {f"P042{i}" for i in range(5)},
    2: {f"P043{i}" for i in range(5)},
}


def is_purge(r):
    """True for the evap purge-flow result (MID 0x3D), which is not a leak test."""
    return r["name"].lower().startswith("purge") or r["name"] == "MID 0x3D"


def codes_from(scan, family):
    """{code: [kinds]} for codes of `family` the scan lists as stored, pending or permanent, first seen first."""
    seen = {}
    for kind in ("stored", "pending", "permanent"):
        for c in (scan.get("dtcs") or {}).get(kind) or []:
            if c in family:
                seen.setdefault(c, []).append(kind)
    return seen


def apply_code_fails(C, scan, banks):
    """The car's own code beats a Mode 06 number (ticket 43): a catalyst code for a bank fails that bank's row, and
    an evap code (P0440-P0457) fails the evap row, whether stored, pending or permanent. What the row read before
    (a ratio, a test) stays in its detail and readings. A fail kept from an earlier scan (keep_unread) stays as it
    was."""
    rows = [
        (f"catalyst_b{b}", CATALYST_CODES[b], f"the car flagged the bank {b} converter") for b in (1, 2) if b <= banks
    ]
    rows.append(("evap", EVAP_FAIL_CODES, "the car flagged its evap system"))
    for cid, family, what in rows:
        codes = codes_from(scan, family)
        if not codes:
            continue
        ch = C[cid]
        if ch.get("status") == "fail" and ch.get("scan_note"):  # a fail kept from an earlier scan already says so
            continue
        before = ch.get("value") if ch.get("status") in ("pass", "warn", "fail") else None
        earlier = bool(ch.get("scan_note"))  # kept from an earlier scan: this scan didn't read its Mode 06
        kept = {k: ch[k] for k in ("range", "readings", "gauge") if k in ch}
        listed = ", ".join(f"{c} ({', '.join(k)})" for c, k in codes.items())
        prior = CODE_FAIL_HEAD.match(ch.get("detail") or "") if ch.get("status") == "fail" else None
        if prior:  # an earlier fill-obd's code fail: say this scan's codes in its place, never twice
            rest = ch["detail"][prior.end() :]
            value = ", ".join(codes) if rest.startswith(";") or not rest else ch.get("value")
            setc(ch, "fail", value, f"{listed}: {what}{rest}")
        elif ch.get("status") == "fail":  # Mode 06 failed it too: keep its value, add the codes
            setc(ch, "fail", before, f"{listed}: {what}. {ch['detail']}")
        else:
            read = "an earlier scan's Mode 06 read" if earlier else "Mode 06 read"
            setc(ch, "fail", ", ".join(codes), f"{listed}: {what}" + (f"; {read} {before}" if before else ""))
        ch.update(kept)


def is_degrees(r):
    """True for a Mode 06 row in degrees of angle (not °C). A row with no unit (older hand-made rows) counts as
    degrees, as before."""
    u = (r.get("unit") or "").strip().lower()
    return u in ("", "°", "deg", "degree", "degrees")


def ran(r):
    """False for a Mode 06 row or test that hasn't run since the last clear (status NOT RUN, or value and limits all
    zero: scan_data.m6_status). Rows without a status (hand-made dicts) are judged by their numbers."""
    return m6_row_status(r) != "NOT RUN"


def apply_log(sc, drive, extra, banks):
    C = FillChecks(sc)
    tr = drive["trims"]
    if banks == 1:
        for k in ("idle", "cruise"):
            if tr[k]:
                tr[k]["b2"] = None
        if drive.get("lambda_cruise"):
            drive["lambda_cruise"][1] = None
        if drive.get("s2_crossings"):
            drive["s2_crossings"]["b2"] = None

    def trim_check(cid, t, where):
        if not t or t.get("b1") is None:
            setc(C[cid], "pending", None, f"Fewer than 30 samples {where}")
            return
        vals = [x for x in (t.get("b1"), t.get("b2")) if x is not None]
        worst = max(abs(x) for x in vals)
        st = band(worst, info.TRIM_OK, info.TRIM_WARN)
        val = " / ".join(fmt_pct(x) for x in vals)
        if st == "pass":
            det = f"Total trim (short + long term) within ±{info.TRIM_OK}% {where}"
        else:
            lean = max(vals, key=abs) > 0
            det = (
                f"The computer adds {worst:.0f}% fuel {where}"
                if lean
                else f"The computer removes {worst:.0f}% fuel {where}"
            )
            if cid == "idle_trims" and lean:
                det += ". Lean at idle only points to a vacuum leak"
            elif lean:
                det += ". Lean at speed points to fuel delivery or the MAF sensor"
            else:
                det += ". Running rich"
        setc(C[cid], st, val, det)
        info.attach(
            C[cid],
            info.range_text(cid),
            info.trim_readings(t, banks),
            gauge=info.gauge(cid, info.bank_pairs([t.get("b1"), t.get("b2")], banks)),
        )

    trim_check("idle_trims", tr["idle"], "at warm idle")
    trim_check("cruise_trims", tr["cruise"], "at 45–75 mph")
    lam = drive.get("lambda_cruise")
    if not extra["has_wideband"] or lam is None:
        setc(C["lambda_cruise"], "na", None, "No wideband O2 data")
    elif lam[0] is None:
        setc(C["lambda_cruise"], "pending", None, "Not enough cruise data")
    else:
        vals = [x for x in lam if x is not None]
        dev = max(abs(x - 1) for x in vals)
        st = "pass" if dev <= info.LAMBDA_OK else ("warn" if dev <= info.LAMBDA_WARN else "fail")
        setc(
            C["lambda_cruise"],
            st,
            "λ " + " / ".join(f"{x:.3f}" for x in vals),
            "Air-fuel ratio on target at cruise"
            if st == "pass"
            else ("Lean at cruise" if max(vals, key=lambda x: abs(x - 1)) > 1 else "Rich at cruise"),
        )
        info.attach(
            C["lambda_cruise"],
            info.range_text("lambda_cruise"),
            info.lambda_readings(lam, banks),
            gauge=info.gauge("lambda_cruise", info.bank_pairs(lam, banks)),
        )
    pulled = drive.get("loaded_rpm", drive["max_rpm"])  # older callers (and tests) give only max_rpm
    mis = C.get("misfires", {}).get("status")
    if pulled >= info.UNDER_LOAD_RPM and mis != "fail":
        setc(
            C["under_load"],
            "pass",
            f"{pulled:,} rpm · {drive['max_mph']} mph",
            f"Reached {pulled:,} rpm under load on the move"
            + ("; misfire counters clean" if mis == "pass" else "; misfire counters not read"),
        )
    else:
        setc(
            C["under_load"],
            "pending",
            f"{drive['max_rpm']:,} rpm max" + (f", {pulled:,} under load" if pulled != drive["max_rpm"] else ""),
            f"Rev past {info.UNDER_LOAD_RPM:,} rpm under load during the drive, on the move"
            + ("" if drive.get("has_speed", True) else " (this log has no speed column)"),
        )
    info.attach(
        C["under_load"],
        info.range_text("under_load"),
        [info.reading("Highest rpm", f"{drive['max_rpm']:,}"), info.reading("Top speed", f"{drive['max_mph']} mph")],
        gauge=info.gauge("under_load", [("Highest", drive["max_rpm"])]),
    )
    cmax = drive.get("coolant_max_C")
    if cmax is not None:
        held = drive.get("coolant_held_C", cmax)  # older callers (and tests) pass only the peak
        held = cmax if held is None else held
        run_min = drive.get("run_minutes", drive["minutes"])
        if held > info.COOL_FAIL:
            setc(C["cooling"], "fail", f"peak {cmax} °C", "Overheated during the drive")
        elif held > info.COOL_WARN:
            setc(C["cooling"], "warn", f"peak {cmax} °C", "Ran hotter than normal")
        elif cmax > info.COOL_WARN:
            setc(C["cooling"], "warn", f"peak {cmax} °C", "One coolant read ran hot but didn't hold: check the sensor")
        elif held >= info.COOL_WARM:  # warm on 3+ reads, not one glitched read (as the overheat test)
            setc(C["cooling"], "pass", f"peak {cmax} °C", "Warmed up and held steady")
        elif drive.get("moved") is False:
            setc(C["cooling"], "pending", f"peak {cmax} °C", "The car never moved: drive it to judge warm-up")
        elif cmax >= info.COOL_WARM and held >= info.COOL_WARM - 5 and run_min >= info.COOL_MIN_MINUTES:  # held
            # near 80 °C and passed it on under 3 reads (one hot read over a cold engine still reads as stuck open):
            # a warm-up, not stuck open either (a short run that ends as it passes 80 °C stays pending below)
            setc(
                C["cooling"],
                "warn",
                f"peak {cmax} °C",
                f"Reached {info.COOL_WARM} °C only briefly and didn't hold it: check the thermostat and sensor",
            )
        elif run_min >= info.COOL_MIN_MINUTES:
            setc(
                C["cooling"],
                "fail",
                f"peak {cmax} °C",
                f"Never reached 80 °C after {info.COOL_MIN_MINUTES}+ minutes running: thermostat stuck open",
            )
        else:
            setc(C["cooling"], "pending", f"peak {cmax} °C", "Engine ran too briefly to judge warm-up")
        info.attach(
            C["cooling"],
            info.range_text("cooling"),
            [
                info.reading("Hottest coolant", info.deg_c(cmax)),
                info.reading("Engine running", f"{drive.get('run_minutes', drive['minutes'])} min"),
            ],
            gauge=info.gauge("cooling", [("Hottest", cmax)]),
        )
    v = drive.get("volts")
    if v:
        lo, hi = v
        spikes = drive.get("volts_spikes") or 0
        med = drive.get("volts_median")  # older callers (and tests) give only the range: judge its ends, as before
        med_lo, med_hi = (lo, hi) if med is None else (med, med)
        # a median under 13.0 or over 15.0 V fails, as charging.py judges step medians; a low tail with a good median
        # is smart charging and a high tail is recharging after the start: both a look, not a fail
        st = (
            "fail"
            if med_lo < info.VOLT_FAIL_LO or med_hi > info.VOLT_FAIL_HI or spikes >= info.VOLT_SPIKES
            else ("warn" if lo < info.VOLT_WARN_LO or hi > info.VOLT_FAIL_HI else "pass")
        )
        setc(
            C["charging"],
            st,
            f"{lo:.1f}–{hi:.1f} V",
            f"{spikes} reads in a row over {charging.THRESHOLDS['over_spike']:.1f} V: the voltage regulator overcharges"
            if st == "fail" and not (med_lo < info.VOLT_FAIL_LO or med_hi > info.VOLT_FAIL_HI)
            else {
                "pass": "Steady with the engine running",
                "warn": "A little high at times (normal for a while after a start)"
                if lo >= info.VOLT_WARN_LO
                else "A little low; some cars use smart charging",
                "fail": "Outside 13.0–15.0 V with the engine running",
            }[st],
        )
        info.attach(
            C["charging"],
            info.range_text("charging"),
            [
                info.reading(
                    "Low (most reads above)",
                    f"{lo:.1f} V",
                    "outside the good range" if lo < info.VOLT_WARN_LO else None,
                ),
                info.reading(
                    "High (most reads below)",
                    f"{hi:.1f} V",
                    "outside the good range" if hi > info.VOLT_FAIL_HI else None,
                ),
            ],
            gauge=info.gauge("charging", [("Low", lo), ("High", hi)]),
        )
    xs = drive.get("s2_crossings")
    if xs:
        for b in (1, 2):
            n = xs.get(f"b{b}")
            if n is not None and C.get(f"catalyst_b{b}", {}).get("status") != "na":
                ch = C[f"catalyst_b{b}"]
                extra_txt = f"Downstream O2 crossed 0.45 V {n:,} times in {xs['samples']:,} cruise samples"
                base = (ch["detail"] or "").split(". Downstream O2")[0]
                ch["detail"] = (base + ". " if base else "") + extra_txt
                o2 = "Downstream O2 switches at cruise"
                ch["readings"] = [r for r in ch.get("readings") or [] if r["label"] != o2] + [
                    info.reading(o2, f"{n:,} in {xs['samples']:,} samples")
                ]
                stamp(ch, "obd")


def newest_test_drive(d):
    """The newest test-drive log by the date in its name (readers.newest_log), cold starts left out."""
    return newest_log(p for p in (d / "logs").glob("*test_drive*.csv") if "cold_start" not in p.name)


def cmd_fill_obd(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    before = {c["id"]: (c["status"], c["value"]) for c in sc.setdefault("checks", [])}
    scan_p = (
        Path(a.scan) if a.scan else max(scan_files(d), default=None, key=lambda p: p.stem)
    )  # the newest scan by name, .md or .json alone (the demo car ships .json only, ticket 29)
    log_p = Path(a.log) if a.log else newest_test_drive(d)
    if scan_p and not scan_p.is_absolute() and not scan_p.exists():
        scan_p = d / scan_p
    if log_p and not log_p.is_absolute() and not log_p.exists():
        log_p = d / log_p
    if scan_p and scan_p.with_suffix(".md").exists():  # read_scan reads the .md first: a damaged one is named
        check_scan_md(scan_p.with_suffix(".md"))
    scan = read_scan(scan_p) if scan_p else None  # the .md, else the .json twin: a .json is never read as an empty .md
    if scan:
        try:  # structured record for the cleared-codes verdict (the .json twin, else converted from the .md)
            scan["record"] = load_scan(scan_p)
            scan["prev_record"] = clear_check.previous_scan(scan_p)  # same rule as the clear_check CLI
        except (OSError, ValueError):
            pass
    drive = extra = None
    if log_p:
        drive, extra = analyze_log(log_p)
    known = bank_count(sc, scan, extra)
    if known:  # never saved as a guess: a saved count is trusted on the next run
        sc.setdefault("vehicle", {})["banks"] = known
    banks = known or 2  # not known: bank 2's row stays open, never "single-bank"
    rel = lambda p: str(p.resolve().relative_to(d.resolve())) if p.resolve().is_relative_to(d.resolve()) else str(p)  # noqa: E731
    prev_scan = (sc.get("drive") or {}).get("scan")
    if scan:
        if prev_scan and prev_scan != rel(scan_p):
            scan["prev_fill_scan"] = Path(prev_scan).name
        apply_scan(sc, scan, banks)
        C = check_map(sc)
        for cid in SCAN_CHECKS:
            ch = C.get(cid)
            if ch is None:
                continue
            if not ch.get("scan_note"):
                ch["evidence_scan"] = rel(scan_p)
            elif "evidence_scan" not in ch:  # kept: the scan that set it is the one fill-obd used before
                ch["evidence_scan"] = prev_scan if prev_scan and prev_scan != rel(scan_p) else None
    if drive:
        apply_log(sc, drive, extra, banks)
        for k in ("idle_samples", "cruise_samples"):
            drive.pop(k, None)
        # rebuild the log-derived keys (no stale values from an earlier log), but keep what drive_notes --apply
        # wrote: the driver's remarks are not in the log and can't be re-derived from it
        kept = {k: v for k, v in (sc.get("drive") or {}).items() if k.startswith("notes")}
        sc["drive"] = {"log": rel(log_p), "scan": rel(scan_p) if scan_p else None, **drive, **kept}
    elif scan:
        sc.setdefault("drive", {})["scan"] = rel(scan_p)
    if banks == 1:
        C = FillChecks(sc)
        setc(C["catalyst_b2"], "na", None, "Single-bank engine")
    save(d, sc)
    print(f"scan: {scan_p or 'none'}\nlog:  {log_p or 'none'}\nbanks: {known or 'not known yet'}")
    changed = 0
    for c in sc["checks"]:
        if (c["status"], c["value"]) != before.get(c["id"]):
            changed += 1
            ob = before.get(c["id"], ("new", None))[0]
            more = f"  ({MAYBE_MORE})" if maybe_more(c) else ""
            print(f"  {c['id']:18s} {ob} → {c['status']}" + (f"  ({c['value']})" if c["value"] else "") + more)
    if not changed:
        print("  no check changed")
    for c in sc["checks"]:
        if c.get("scan_note"):
            print(f"  {c['id']:18s} kept: {c['scan_note']}")
    yw = check_map(sc).get("vin_match", {}).get("year_warning")
    if yw:
        print(f"  warning: {yw}")


# ----------------------------------------------------------------------------- init / set
def cmd_init(a):
    d = resolve_dir(a.dir)
    if sc_path(d).exists():
        sys.exit(f"refusing to overwrite {sc_path(d)}")
    for sub in ("listing", "scans", "logs", "reports"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    today = dt.date.today().isoformat()
    sc = {
        "schema": 1,
        "vehicle": {
            "year": a.year,
            "make": a.make,
            "model": a.model,
            "trim": a.trim,
            "engine": a.engine,
            "transmission": a.transmission,
            "drivetrain": a.drivetrain,
            "vin": a.vin,
            "vin_source": "listing" if a.vin else None,
            "mileage": a.mileage,
            "location": a.location,
        },
        "listing": {
            "source": a.source or ("none" if not (a.url or a.price) else "owner"),
            "url": a.url,
            "asking_price": a.price,
            "assumed_price": None,
            "price_note": None,
            "title_status": a.title_status or "unknown",
            "seller_type": "unknown",
            "claims": [],
            "captured": today,
        },
        "market": {"as_of": None, "tiers": {}, "tier_notes": {}, "approximate": True, "sources": []},
        "model_issues": [],
        "recalls": [],
        "checks": [new_check(r) for r in STANDARD_CHECKS],
        "repairs": [],
        "drive": {},
        "mode06_history": {},
        "seller_questions": [],
        "watchlist": [],
        "before_you_pay": [],
        "grade": {},
        "notes": [],
    }
    ts = sc["listing"]["title_status"]
    if ts == "clean":
        setc(
            check_map(sc)["title_clean"],
            "pass",
            "clean",
            "Listing says clean title. Confirm on the paper title",
            by="listing",
        )
    elif ts in ("salvage", "rebuilt"):
        setc(check_map(sc)["title_clean"], "fail", ts, f"{ts.capitalize()} title", by="listing")
    elif ts == "lien":
        setc(check_map(sc)["title_clean"], "warn", "lien", "Lien on the title: pay through the lender", by="listing")
    vm = check_map(sc)["vin_match"]
    if a.vin:  # the same model-year check as `scorecard vin` and fill-obd (ticket 29)
        set_year_warning(vm, a.vin, a.year, dt.date.today().year)
    save(d, sc)
    print(f"created {sc_path(d)}  ({len(sc['checks'])} checks pending)")
    if vm.get("year_warning"):
        print(f"  warning: {vm['year_warning']}")


SET_RANK = {"pass": 0, "na": 0, "pending": 1, "warn": 2, "fail": 3}
STEP_RANK = {"concern": 2, "fail": 3}  # a walkthrough step's result as a check rank (concern → warn)


def standing_overrides(ch):
    """The check's active `scorecard set --supersede` overrides: not undone by a newer photo answer. The one rule for
    "active": these silence their steps and are always shown."""
    return [ov for ov in ch.get("overrides") or [] if not ov.get("undone")]


def override_covers(ch, step):
    """True when a standing override overruled this step and the step has had no new answer since."""
    n = len(step.get("history") or [])
    return any(
        step.get("id") in ov.get("steps", []) and (ov.get("seen") or {}).get(step.get("id")) == n
        for ov in standing_overrides(ch)
    )


def step_floor(ch, step):
    """The lowest check rank `scorecard set` may go to without a new reason, for a photo-backed step: its own result
    (concern = warn, fail = fail), or, when a standing override covers it, the most lenient such override's `to`."""
    n = len(step.get("history") or [])
    tos = [
        SET_RANK.get(ov.get("to"), 0)
        for ov in standing_overrides(ch)
        if step.get("id") in ov.get("steps", []) and (ov.get("seen") or {}).get(step.get("id")) == n
    ]
    return min(tos) if tos else STEP_RANK[step["status"]]


def photo_backed(sc, ch, status=None):
    """Walkthrough steps for this check (autodiag.purchase.inspection) whose answer is a concern/fail backed by a
    photo, as
    (step, floor). With `status`: only those that status would go below (they need a reason). Decided from the
    steps, not from who last wrote the check."""
    from autodiag.purchase import inspection  # (imports this module; loaded lazily to avoid a cycle)

    out = []
    for st in (sc.get("inspection") or {}).get("steps") or []:
        if (
            st.get("check") == ch["id"]
            and st.get("status") in STEP_RANK
            and any(e.get("evidence") == "photo" and e.get("result") in STEP_RANK for e in inspection.window(st))
        ):
            floor = step_floor(ch, st)
            if status is None or SET_RANK.get(status, 0) < floor:
                out.append((st, floor))
    return out


def eye_backed(sc, ch, status):
    """Walkthrough steps for this check whose concern/fail is the buyer's word only (`--by-eye`, no photo) and that
    `status` would go below. Overruling them needs no reason, but it is recorded as an override all the same, so
    the step stops voting until it gets a newer answer (#65)."""
    photo = {st["id"] for st, _ in photo_backed(sc, ch)}
    return [
        st
        for st in (sc.get("inspection") or {}).get("steps") or []
        if st.get("check") == ch["id"]
        and st.get("status") in STEP_RANK
        and st["id"] not in photo
        and SET_RANK.get(status, 0) < step_floor(ch, st)
    ]


def set_check(sc, check_id, status, value=None, detail=None, supersede=None):
    """`scorecard set`. Making a check milder than a photo-backed walkthrough concern/fail needs `supersede` (why);
    the override is kept on the check (`overrides[]`) and shown ahead of its detail (display_detail). Making a check
    worse never needs one.
    Making it milder than a by-eye concern/fail needs no reason but is recorded the same way (`by_eye: true`), so
    the overruled step stops voting until it gets a newer answer.
    Returns (check, override or None). Raises SystemExit on refusal."""
    C = check_map(sc)
    if check_id not in C:
        sys.exit(f"unknown check '{check_id}'. Known: " + ", ".join(C))
    ch = C[check_id]
    supersede = " ".join(str(supersede or "").split()) or None
    if status == "na" and photo_backed(sc, ch):
        shown = ", ".join(soft_lower(st.get("title") or st["id"]) for st, _ in photo_backed(sc, ch))
        sys.exit(
            f'{check_id}: a photo shows something ({shown}), so it can\'t be "not applicable". '
            f'Use pending, warn or pass with --supersede "why".'
        )
    if status == "na":  # a by-eye concern/fail saw something too: na would drop it from every list, unshown
        seen = [
            st
            for st in (sc.get("inspection") or {}).get("steps") or []
            if st.get("check") == check_id and st.get("status") in STEP_RANK
        ]
        if seen:
            shown = ", ".join(soft_lower(st.get("title") or st["id"]) for st in seen)
            sys.exit(
                f'{check_id}: a by-eye answer saw something ({shown}), so it can\'t be "not applicable". '
                f"Answer that step again instead, or use pending, warn or pass."
            )
    steps = [st for st, _ in photo_backed(sc, ch, status)]
    names = ", ".join(soft_lower(st.get("title") or st["id"]) for st in steps)
    if steps and not supersede:
        worst = "fail" if any(st["status"] == "fail" for st in steps) else "concern"
        sys.exit(
            f"{check_id}: the photo walkthrough has a {worst} ({names}). Setting it {status} overrules "
            f'a photo: add --supersede "why" (e.g. the mechanic found it dry on the lift), or re-answer the '
            f"step with `inspection record ... --supersede`."
        )
    eff, plain, from_ov = (
        None,
        None,
        False,
    )  # the walkthrough's effective base now, and the check's text that isn't an override's
    if (sc.get("inspection") or {}).get("steps"):
        from autodiag.purchase import inspection  # (lazy: it imports this module)

        eff = inspection.refresh_base(sc, check_id) or {}  # what the check was before this write stays the base
        pre = (sc["inspection"].get("base") or {}).get(check_id) or {}
        # Invariant: an override's own value/detail lives only on the override (`wrote`) and is shown (by
        # display_detail) only while it is active. The check's value/detail never hold it: an override write, a
        # restating write and a write leaving the override's status all keep only the base's own text (`plain`).
        from_ov = eff.get("override") is not None or bool(ch.get("override_write"))
        plain = {k: (None if is_assumed(pre) else pre.get(k)) for k in ("value", "detail")}
    eye = eye_backed(sc, ch, status)
    ov = None
    if steps or eye:
        mine = [st for st in (sc.get("inspection") or {}).get("steps") or [] if st.get("check") == check_id]
        ov = {
            "id": len(ch.get("overrides") or []) + 1,
            "reason": supersede,
            "by": "manual",
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "to": status,
            "was": {k: ch.get(k) for k in ("status", "value", "set_by", "set_at")},
            "steps": [st["id"] for st in steps + eye],
            "seen": {st["id"]: len(st.get("history") or []) for st in mine},
            "undone": None,
            "wrote": {"value": value, "detail": detail},
        }
        allst = steps + eye
        was = "fail" if any(st["status"] == "fail" for st in allst) else "concern"
        names = ", ".join(soft_lower(st.get("title") or st["id"]) for st in allst)
        if not steps:  # only by-eye answers overruled: no reason needed, and the line says so
            ov["by_eye"] = True
        ov["line"] = f"Override: {'photo' if steps else 'by-eye'} walkthrough {was} ({names}) → {status} by hand" + (
            f": {supersede}" if supersede else ""
        )
        ch.setdefault("overrides", []).append(ov)
    hand = ov or next((o for o in reversed(standing_overrides(ch)) if o.get("to") == status), None)
    ch["status"] = status
    if plain is not None and (hand or from_ov):
        # an override write, or one leaving it: the check keeps only text that isn't the override's (the base's)
        ch["value"], ch["detail"] = plain["value"], plain["detail"]
    if not hand:  # a plain hand result: its own text goes on the check
        if value is not None:
            ch["value"] = value
        if detail is not None:
            ch["detail"] = detail
    # A write at a standing override's status restates that override (its hand decision, not a base); any other
    # write is a plain hand result. Override lines are never put in `detail` (display_detail renders them).
    if hand:
        ch["override_write"] = hand.get("id")
        if not ov:  # restating: --value/--detail given now belong to the override, never to the check
            hand.setdefault("wrote", {"value": None, "detail": None})
            for k, v in (("value", value), ("detail", detail)):
                if v is not None:
                    hand["wrote"][k] = v
    else:
        ch.pop("override_write", None)
    if maybe_more(ch):  # a person's result no longer rests on the scan's code list
        ch.pop("incomplete")
    if kept_over_partial(ch):
        ch.pop("scan_note")
    stamp(ch, "manual")
    return ch, ov


def cmd_set(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    ch, ov = set_check(sc, a.check_id, a.status, a.value, a.detail, a.supersede)
    save(d, sc)
    shown = display_detail(ch)
    print(
        f"{ch['id']}: {ch['status']}" + (f" ({ch['value']})" if ch["value"] else "") + (f" · {shown}" if shown else "")
    )
    if a.supersede and not ov:
        print(
            "(--supersede not needed: this doesn't overrule a photo-backed walkthrough answer; nothing recorded for it)"
        )


VIN_RE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


VIN_CHANGED = "VIN now …{tail} from {said}: run `autodiag scorecard fill-obd` to compare it with the car's VIN"
VIN_FROM_SCAN_WARNING = (
    "this matches the scanned VIN; check you read it from the listing, title or door sticker, not the scan"
)


def scan_vins(d):
    """Every VIN the car's scans read (scan_*.md or .json, one per scan), upper case: a typed VIN equal to any of
    them may be a copy of a scan, not only the newest one (ticket 29)."""
    out = set()
    for p in scan_files(d):
        try:
            got = read_scan(p)["vin"]
        except (OSError, ValueError, KeyError):
            continue
        if got and VIN_RE.fullmatch(str(got).upper()):
            out.add(str(got).upper())
    return out


def vin_from_scan_warning(d, sc, vin):
    """The warning line when a typed VIN equals one that came from a scan (vehicle.vin_source scan, or any scan's
    VIN): it may have been copied from the scan, not read off the listing, title or door sticker. Else None."""
    v = sc.get("vehicle") or {}
    vin = (vin or "").upper()
    copied = v.get("vin_source") == "scan" and str(v.get("vin") or "").upper() == vin
    return VIN_FROM_SCAN_WARNING if copied or vin in scan_vins(d) else None


def cmd_vin(a):
    """Record the car's VIN and where it came from (listing, seller or title): the VIN vin_match compares the scan
    with. A new VIN or source sets vin_match back to pending until fill-obd compares again; a hand-set result stays
    only when nothing changed. Prints only the last 6 characters. Warns when the VIN's model year disagrees with
    vehicle.year, and when it equals a scanned VIN (recorded anyway)."""
    vin = re.sub(r"[\s-]", "", a.vin or "").upper()
    if not VIN_RE.fullmatch(vin):
        sys.exit("a VIN is 17 letters and digits (no I, O or Q): pass the full VIN from the title or the door sticker")
    d = resolve_dir(a.dir)
    sc = load(d)
    scan_warn = vin_from_scan_warning(d, sc, vin)
    v = sc.setdefault("vehicle", {})
    old, old_src = v.get("vin"), v.get("vin_source")
    v["vin"], v["vin_source"] = vin, a.source
    ch = FillChecks(sc)["vin_match"]
    same_tail = bool(old) and str(old).upper() != vin and str(old).upper()[-6:] == vin[-6:]
    tail = vin[-6:] + (" (differs before the last 6 characters)" if same_tail else "")
    if str(old or "").upper() != vin or old_src != a.source:
        setc(ch, "pending", None, VIN_CHANGED.format(tail=tail, said=LISTED_VIN[a.source]), by="vin")
    set_year_warning(ch, vin, v.get("year"), dt.date.today().year)
    save(d, sc)
    was = (
        f" (was …{str(old)[-6:]}"
        + (f" from {old_src}" if old_src else "")
        + (", differs before the last 6 characters" if same_tail else "")
        + ")"
        if old and old != vin
        else ""
    )
    print(f"VIN …{vin[-6:]} from {LISTED_VIN[a.source]}{was}. Run `fill-obd` to compare it with the car's VIN")
    if scan_warn:
        print(f"  warning: {scan_warn}")
    if ch.get("year_warning"):
        print(f"  warning: {ch['year_warning']}")


# ----------------------------------------------------------------------------- grading
def issue_ids(issues):
    """One unique id per model_issues[] entry, in order: its `id`, else its area as a slug; a repeat gets _2, _3…
    (two issues with the same area must stay separately addressable)."""
    out, seen = [], set()
    for mi in issues:
        base = str(mi.get("id") or re.sub(r"[^a-z0-9]+", "_", str(mi.get("area") or "").lower()).strip("_"))
        iid, n = base, 1
        while iid and iid in seen:
            n += 1
            iid = f"{base}_{n}"
        seen.add(iid)
        out.append(iid)
    return out


def range_of(r, key):
    """A repair's [lo, hi] for `key`, or None when missing or not two numbers (e.g. [null, null] = not priced)."""
    v = r.get(key)
    if (
        isinstance(v, (list, tuple))
        and len(v) == 2
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in v)
    ):
        return [v[0], v[1]]
    return None


def repair_priced(r):
    """A repair with a real shop or DIY range: present, two numbers, not all zero."""
    return any(any(range_of(r, k) or [0, 0]) for k in ("shop", "diy"))


def shop_or_diy(r):
    """What the grade counts for a repair: its shop range, else its DIY range as a floor (a shop never charges less
    than the parts), else None. A DIY-only repair is never $0 in the grade (it also makes the grade provisional)."""
    return (
        range_of(r, "shop")
        if any(range_of(r, "shop") or [0, 0])
        else (range_of(r, "diy") if any(range_of(r, "diy") or [0, 0]) else None)
    )


def shop_unknown(repairs):
    """Repairs priced DIY only (no real shop range): the grade counts them at the DIY range until a shop quote."""
    return [r for r in repairs if not any(range_of(r, "shop") or [0, 0]) and any(range_of(r, "diy") or [0, 0])]


def sum_ranges(repairs, key):
    """Sum of the repairs' [lo, hi] ranges; a missing or null range counts as unpriced ($0), never a crash."""
    rs = [range_of(r, key) or [0, 0] for r in repairs]
    return [sum(x[0] for x in rs), sum(x[1] for x in rs)]


def is_assumed(c):
    return c["status"] == "pass" and (c.get("detail") or "").lower().startswith("not inspected")


def admitted_clear(sc):
    """The codes_not_cleared check when a seller or report admitted a recent clear (previsit set it to fail) and no
    key-on scan has settled it yet (fill-obd's clear_check verdict re-stamps it `obd`; `scorecard set` → manual)."""
    c = check_map(sc).get("codes_not_cleared")
    return c if c and c.get("status") == "fail" and c.get("set_by") == "previsit" else None


def compute_grade(sc):
    checks = sc.get("checks", [])
    fails = [c for c in checks if c["status"] == "fail"]
    adm = admitted_clear(sc)
    dealbreakers = [c["id"] for c in fails if c.get("dealbreaker") and c is not adm]
    high_fail = any(c.get("severity") == "high" for c in fails)
    red = sorted(
        (c for c in checks if c["status"] in ("fail", "warn")),
        key=lambda c: (c is not adm, c["status"] != "fail", SEV_RANK.get(c.get("severity"), 3)),
    )
    pending_high = [c["id"] for c in checks if c["status"] == "pending" and c.get("severity") == "high"]
    repairs = sc.get("repairs") or []
    diy, shop = sum_ranges(repairs, "diy"), sum_ranges(repairs, "shop")
    # as-is value and the ladder: shop prices, with DIY-only repairs counted at their DIY range (never $0)
    dly = shop_unknown(repairs)
    unpriced = [r for r in repairs if not repair_priced(r)]  # neither range: counted $0, so the grade can't be firm
    cost = [
        sum(x[0] for x in (shop_or_diy(r) or [0, 0] for r in repairs)),
        sum(x[1] for x in (shop_or_diy(r) or [0, 0] for r in repairs)),
    ]
    lst = sc.get("listing", {})
    price = lst.get("asking_price")
    assumed = False
    if price is None and lst.get("assumed_price") is not None:
        price, assumed = lst["assumed_price"], True
    good = (sc.get("market", {}).get("tiers") or {}).get("good")
    g = {
        "letter": None,
        "label": None,
        "price": price,
        "price_is_assumed": assumed,
        "ladder": [],
        "as_is": None,
        "as_is_mid": None,
        "repairs": {
            "diy": diy,
            "shop": shop,
            "counted": cost,
            "shop_unknown": [str(r.get("item") or "a repair") for r in dly],
            "unpriced": [str(r.get("item") or "a repair") for r in unpriced],
        },
        "repair_share_pct": None,
        "provisional": bool(pending_high or adm or dly or unpriced),
        "red_flags": [c["id"] for c in red],
        "pending_high": pending_high,
        "cant_judge": (
            [{"id": adm["id"], "value": adm.get("value"), "settled_by": "key-on scan (clear_check)"}] if adm else []
        ),
        "risk_reserve": 0,
        "dealbreakers": dealbreakers,
        "basis": "price" if good else "condition",
        # an admitted clear (set_by previsit) is no OBD result: the car is still before its drive
        # what a seller or report said (set_by previsit) is no OBD result: the car is still before its drive
        "pre_drive": all(
            c["status"] == "pending" for c in checks if c.get("source") == "obd" and c.get("set_by") != "previsit"
        ),
        "note": (
            "The ladder is against private-party value; dealer prices typically run higher, so compare "
            "against dealer retail too"
            if lst.get("seller_type") == "dealer"
            else None
        ),
        "computed_at": dt.datetime.now().isoformat(timespec="seconds"),
    }
    if good:
        glo, ghi = good
        gmid = (glo + ghi) / 2
        smid = (cost[0] + cost[1]) / 2
        g["as_is"] = [max(0, glo - cost[1]), max(0, ghi - cost[0])]
        g["as_is_mid"] = max(0, round(gmid - smid))
        res = g["risk_reserve"] = round50(CLEARED_RESERVE_SHARE * gmid) if adm else 0
        top = max(0, round50(g["as_is_mid"] - 0.10 * gmid - res))  # never a negative price
        bminus = max(top, round50(g["as_is"][1] - res))
        cminus = max(bminus, ceil50(ghi - diy[0] - res))
        topg = "B+" if high_fail else "A"
        g["ladder"] = [
            {"grade": topg, "max": top, "label": GRADE_LABELS[topg]},
            {"grade": "B-", "max": bminus, "label": GRADE_LABELS["B-"]},
            {"grade": "C-", "max": cminus, "label": GRADE_LABELS["C-"]},
            {"grade": "D", "max": None, "label": GRADE_LABELS["D"]},
        ]
        g["repair_share_pct"] = [round(100 * cost[0] / ghi), round(100 * cost[1] / glo)] if glo and ghi else None
        if price is not None:
            rung = next(r for r in g["ladder"] if r["max"] is None or price <= r["max"])
            g["letter"], g["label"] = rung["grade"], rung["label"]
    else:
        letter = "D" if high_fail else ("C" if fails else "B")
        g["letter"], g["label"] = letter, COND_LABELS[letter]
    if g["label"] == COND_LABELS["B"] and not any(
        c["status"] in ("pass", "warn", "fail") for c in sc.get("checks", []) if c["id"] in SCAN_CHECKS
    ):
        g["label"] = NO_DATA_LABEL  # wording only: the letter and the scoring are unchanged (autodiag slice 6)
    if dealbreakers:
        g["letter"], g["label"] = "F", GRADE_LABELS["F"]
    elif adm:
        g["label"] = CANT_JUDGE_LABEL
    g["headline"], g["explanation"] = explain(sc, g)
    return g


def pretty(letter):
    return (letter or "").replace("-", "−")


def explain(sc, g):
    C = check_map(sc)
    lab = lambda cid: C[cid]["label"] if cid in C else cid  # noqa: E731
    passed = [cid for cid in PASS_PHRASES if cid in C and C[cid]["status"] == "pass" and not is_assumed(C[cid])]
    parts = []
    if g["dealbreakers"]:
        parts.append(
            "Dealbreaker: " + ", ".join(lab(i).lower() for i in g["dealbreakers"]) + " failed. Walk away at any price."
        )
        head = "Walk away: " + lab(g["dealbreakers"][0]).lower() + " failed."
        return head, " ".join(parts)
    if g.get("cant_judge"):
        cj = g["cant_judge"][0]
        parts.append(
            "Can't judge yet: the codes were cleared recently"
            + (f" ({cj['value']})" if cj.get("value") else "")
            + ". Whatever was wrong may not show yet. That weighs heavily against this car"
            + (
                f": every price below holds back {money(g['risk_reserve'])} for what the clear may hide"
                if g.get("risk_reserve")
                else ""
            )
            + ". A key-on scan after a week of normal driving settles it."
        )
    if passed:
        ph = [PASS_PHRASES[i] for i in passed[:5]]
        good_txt = ", ".join(ph[:-1]) + (" and " if len(ph) > 1 else "") + ph[-1]
        parts.append(f"The good news: {good_txt}.")
    shop, diy = g["repairs"]["shop"], g["repairs"]["diy"]
    fails = [c for c in sc.get("checks", []) if c["status"] == "fail"]
    if shop[1] > 0:
        s = f"But it needs {mrange(shop)} of repairs at a shop ({mrange(diy)} if you do them yourself)."
        if g.get("repair_share_pct"):
            lo, hi = g["repair_share_pct"]
            s += f" That's {lo}–{hi}% of what a good-condition example sells for."
        parts.append(s)
    unknown = g["repairs"].get("shop_unknown") or []
    if unknown:
        dly = sum_ranges(shop_unknown(sc.get("repairs") or []), "diy")
        what = unknown[0] if len(unknown) == 1 else f"{len(unknown)} repairs ({' · '.join(unknown)})"
        parts.append(
            f"Shop price unknown for {what}"
            + f": counted at the DIY price ({mrange(dly)}) until a shop quote is in, so the real cost is"
            " likely higher."
        )
    nop = g["repairs"].get("unpriced") or []
    if nop:
        what = nop[0] if len(nop) == 1 else f"{len(nop)} repairs ({' · '.join(nop)})"
        parts.append(f"No price yet for {what}: counted as $0 until it's priced, so the real cost is higher.")
    covered = {cid for r in sc.get("repairs") or [] if repair_priced(r) for cid in r.get("check_ids") or []}
    symptoms = {"mil_off", "stored_codes", "permanent_codes"}
    judged_later = {x["id"] for x in g.get("cant_judge") or []}  # said above: a red flag, not a repair to price
    unpriced = [c for c in fails if c["id"] not in covered and c["id"] not in symptoms and c["id"] not in judged_later]
    if unpriced:
        parts.append("Not priced in yet: " + ", ".join(c["label"].lower() for c in unpriced) + ".")
    elif fails and not shop[1]:
        found = [c for c in fails if c["id"] not in judged_later]
        if found:
            parts.append(
                "Problems found: " + ", ".join(FLAG_TITLES.get(c["id"], c["label"]).lower() for c in found) + "."
            )
    letter = pretty(g["letter"])
    if g["basis"] == "condition":
        parts.append(f"No market prices yet, so this is a condition-only grade: {letter}.")
        head = f"{letter}: {g['label'].lower()}. Add market prices for a price grade."
    elif g["price"] is None:
        parts.append(f"No asking price yet. Fair price as-is: {mrange(g['as_is'])}.")
        head = f"Fair price as-is: {mrange(g['as_is'])}."
    else:
        note = sc["listing"].get("price_note") or ""
        note = note[:1].lower() + note[1:]
        why = (
            " (assumed" + (f": {note}" if sc["listing"].get("price_note") else "") + ")"
            if g["price_is_assumed"]
            else ""
        )
        parts.append(f"At {money(g['price'])}{why} it's a {letter}.")
        lad = {r["grade"]: r["max"] for r in g["ladder"]}
        top = g["ladder"][0]
        if g["letter"] not in ("A", "B+", "B-"):
            parts.append(
                f"It's a fair price at {money(lad['B-'])} or less, and a good deal at {money(top['max'])} or less."
            )
        elif g["letter"] == "B-":
            parts.append(f"At {money(top['max'])} or less it's a good deal.")
        head = f"{g['label']}. Fair price as-is: {mrange(g['as_is'])}."
    if g.get("cant_judge"):
        head = CANT_JUDGE_LABEL + " (" + (pretty(g["letter"]) or "–") + " for now). A key-on scan settles it."
    if g.get("pre_drive"):
        parts.append("Before the drive: this grade assumes the drive and inspection come out clean.")
    if g["provisional"]:
        ph = g["pending_high"]
        if g["repairs"].get("shop_unknown"):
            parts.append("Provisional until a shop quote is in for the DIY-only repairs.")
        if g["repairs"].get("unpriced"):
            parts.append("Provisional until every repair is priced.")
        if ph:  # an admitted clear alone makes it provisional: said above, no empty list here
            parts.append(
                ("Provisional until these are checked: " + ", ".join(lab(i).lower() for i in ph) + ".")
                if len(ph) <= 4
                else f"Provisional: {len(ph)} high-severity checks are still pending."
            )
    return head, " ".join(parts)


def cmd_grade(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    g = compute_grade(sc)
    sc["grade"] = g
    save(d, sc)
    print_grade(sc, g)


def print_grade(sc, g):
    C = check_map(sc)  # noqa: F841
    p = "" if g["price"] is None else f" at {money(g['price'])}" + (" (assumed)" if g["price_is_assumed"] else "")
    print(
        f"Grade {pretty(g['letter']) or '–'}{p} · {g['label'] or 'no price'}"
        + (" · PROVISIONAL" if g["provisional"] else "")
    )
    if g.get("note"):
        print("Note: " + g["note"])
    if g["ladder"]:
        print(
            ("Ladder (if the drive and inspection are clean): " if g.get("pre_drive") else "Ladder: ")
            + " · ".join(
                f"{pretty(r['grade'])} ≤ {money(r['max'])}" if r["max"] is not None else f"{pretty(r['grade'])} above"
                for r in g["ladder"]
            )
        )
        print(f"As-is {mrange(g['as_is'])} (mid {money(g['as_is_mid'])})")
    sh, dy = g["repairs"]["shop"], g["repairs"]["diy"]
    if sh[1]:
        share = (
            f" · {g['repair_share_pct'][0]}–{g['repair_share_pct'][1]}% of value" if g.get("repair_share_pct") else ""
        )
        print(f"Repairs: shop {mrange(sh)} · DIY {mrange(dy)}{share}")
    if g["red_flags"]:
        print("Red flags: " + ", ".join(g["red_flags"]))
    if g["dealbreakers"]:
        print("DEALBREAKER: " + ", ".join(g["dealbreakers"]))
    if g.get("cant_judge"):
        print(
            "CAN'T JUDGE YET: " + ", ".join(x["id"] for x in g["cant_judge"]) + " (seller or report admitted a recent"
            " clear; the key-on scan settles it)"
            + (f" · ladder holds back {money(g['risk_reserve'])}" if g.get("risk_reserve") else "")
        )
    if g["pending_high"]:
        print("Pending (high): " + ", ".join(g["pending_high"]))


# ----------------------------------------------------------------------------- status
def cmd_status(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    v = sc.get("vehicle", {})
    name = " ".join(str(x) for x in (v.get("year"), v.get("make"), v.get("model"), v.get("trim")) if x)
    bits = [name]
    if v.get("mileage"):
        bits.append(f"{v['mileage']:,} mi")
    if v.get("vin"):
        bits.append("VIN …" + v["vin"][-6:])
    print(" · ".join(bits))
    yw = check_map(sc).get("vin_match", {}).get("year_warning")
    if yw:
        print(f"Warning: {yw}")
    g = compute_grade(sc)
    p = "" if g["price"] is None else f" at {money(g['price'])}" + (" (assumed)" if g["price_is_assumed"] else "")
    print(f"Grade now: {pretty(g['letter']) or '–'}{p}" + (" · provisional" if g["provisional"] else ""))
    checks = sc.get("checks", [])
    cnt = {s: sum(1 for c in checks if c["status"] == s) for s in STATUSES}
    print(
        f"✓{cnt['pass']} pass · !{cnt['warn']} warn · ✕{cnt['fail']} fail · ?{cnt['pending']} pending · –{cnt['na']} n/a"  # noqa: E501
    )
    red = [c for c in checks if c["status"] in ("fail", "warn")]
    red.sort(key=lambda c: (c["status"] != "fail", SEV_RANK.get(c.get("severity"), 3)))
    if red:
        print("Red flags:")
        for c in red:
            mark = "✕" if c["status"] == "fail" else "!"
            db = (
                " CAN'T JUDGE YET (key-on scan settles it)"
                if c is admitted_clear(sc)
                else " DEALBREAKER"
                if c["status"] == "fail" and c.get("dealbreaker")
                else ""
            )
            print(f" {mark} {FLAG_TITLES.get(c['id'], c['label'])}" + (f": {c['value']}" if c["value"] else "") + db)
            if maybe_more(c):
                print(f"     ({MAYBE_MORE})")
            if c.get("scan_note"):
                print(f"     ({c['scan_note']})")
    pend = sorted((c for c in checks if c["status"] == "pending"), key=lambda c: SEV_RANK.get(c.get("severity"), 3))
    high = [c for c in pend if c.get("severity") == "high"]
    rest = [c for c in pend if c.get("severity") != "high"]
    if high:
        print("Still to check (high):")
        for c in high:
            print(f" ? {c['label']}" + (f" ({MAYBE_MORE})" if maybe_more(c) else ""))
    if rest and (a.all or len(rest) <= 6):
        print("Still to check:")
        for c in rest:
            more = f"; {MAYBE_MORE}" if maybe_more(c) else ""
            print(f" ? {c['label']} ({c.get('severity') or 'no severity'}{more})")
    elif rest:
        print(f"+ {len(rest)} medium/low pending (status --all to list)")
    kept = [c for c in checks if c.get("scan_note") and c["status"] not in ("fail", "warn")]
    if kept:  # a newer scan couldn't read the section these come from: the result shown is the earlier one
        print("Kept from an earlier scan:")
        for c in kept:
            print(f" {'✓' if c['status'] == 'pass' else '?'} {c['label']}: {c['status']} ({c['scan_note']})")
    ins = inspection_summary(sc)
    if ins:
        print(ins["line"])


# ----------------------------------------------------------------------------- inspection walkthrough
def soft_lower(t):
    """Lowercase only plain words, so "Weak spot: 6F35 transmission" keeps 6F35 and "A/C" stays A/C."""
    return " ".join(
        w if any(ch.isdigit() for ch in w) or (len(w) > 1 and w.isupper()) else w.lower() for w in str(t).split(" ")
    )


def inspection_summary(sc):
    """Counts and the not-checked list from the photo walkthrough (autodiag.purchase.inspection). None without one.
    A step nobody answered, or answered "not checked", is never counted as a pass."""
    steps = (sc.get("inspection") or {}).get("steps") or []
    if not steps:
        return None
    cnt = {k: sum(1 for s in steps if s.get("status") == k) for k in ("pass", "concern", "fail", "not_checked")}
    missing = [s.get("title") or s.get("id") for s in steps if s.get("status") not in ("pass", "concern", "fail")]
    line = (
        f"Walkthrough: {len(steps) - cnt['not_checked']}/{len(steps)} photo steps checked · ✓{cnt['pass']} "
        f"!{cnt['concern']} ✕{cnt['fail']}"
        + (f" · not checked: {', '.join(soft_lower(m) for m in missing)}" if missing else "")
    )
    return {"total": len(steps), "counts": cnt, "not_checked": missing, "line": line}


# ----------------------------------------------------------------------------- render
def cmd_render(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    sc["grade"] = compute_grade(sc)
    save(d, sc)
    v = sc.get("vehicle", {})
    model = str(v.get("model") or "")
    if len(model) <= 3 and v.get("make"):  # "2015 Mazda 3", not "2015 3"
        model = f"{v['make']} {model}"
    title = " ".join(str(x) for x in (v.get("year"), model) if x) + " Buy Check"
    data = vin_safe_copy(info.for_report(sc))  # a published page: VIN last 6 only, everywhere in the embedded JSON
    data["_render"] = {"date": dt.date.today().isoformat(), "title": title}
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
    html = TEMPLATE.read_text(encoding="utf-8")
    if "/*SCORECARD_JSON*/" not in html:
        sys.exit(f"template missing /*SCORECARD_JSON*/ placeholder: {TEMPLATE}")
    esc = title.replace("&", "&amp;").replace("<", "&lt;")
    html = html.replace("{{TITLE}}", esc).replace("/*SCORECARD_JSON*/", blob)
    out = write_report(d, a.out, "purchase-report", {".html": html})[0]
    print_grade(sc, sc["grade"])
    print(out)


def write_report(d, out, name, texts):
    """`--out` writes that exact path (and its twins); the default is a new <date>_<name> file in the car's reports/,
    never replacing an earlier one (autodiag data format). Returns the paths, in the order of `texts`."""
    if out:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        paths = [out.with_suffix(sfx) if i else out for i, sfx in enumerate(texts)]
        for path, text in zip(paths, texts.values(), strict=False):
            path.write_text(text, encoding="utf-8")
        return paths
    (d / "reports").mkdir(parents=True, exist_ok=True)
    return home.write_new_twins(d / "reports" / f"{dt.date.today().isoformat()}_{name}{next(iter(texts))}", texts)


# ----------------------------------------------------------------------------- phone negotiation sheet
SHEET_FLAGS = 5
SYMPTOMS = {"mil_off", "stored_codes", "permanent_codes"}  # read through the repairs that fix them


def negotiation(g):
    """Opening, target and walk-away, read straight off the grade's ladder (no new math).

    opening = the top rung (good deal), target = B− (fair for its condition), walk_away = C− (above it: D).
    None when there is no ladder (no market prices). A dealbreaker means walk away at any price.
    upside_down: the shop repairs eat the whole good-condition value (as-is mid or as-is hi is $0).
    An opening of $0 alone isn't upside down: there's no good-deal price, but target and walk-away still stand.
    """
    if g.get("dealbreakers"):
        return {"walk_away_any_price": True, "upside_down": False, "opening": None, "target": None, "walk_away": None}
    lad = g.get("ladder") or []
    if not lad:
        return None
    by = {r["grade"]: r["max"] for r in lad}
    as_is = g.get("as_is") or [0, 0]
    upside_down = not g.get("as_is_mid") or not as_is[1]  # shop repairs eat the whole good-condition value
    return {
        "walk_away_any_price": False,
        "upside_down": upside_down,
        "opening": lad[0]["max"],
        "target": by.get("B-"),
        "walk_away": by.get("C-"),
    }


# a VIN-like run standing on its own: 17 VIN characters with at least one letter and one digit, not part of a
# longer letter/digit run (a 17-digit listing id, a hash or a part number survives); the car's own VIN is also
# caught glued to text by vin_tail_masker's known-VIN pattern
VIN_RUN_RE = re.compile(
    r"(?<![A-Za-z0-9])(?=[A-Za-z0-9]*[A-Za-z])(?=[A-Za-z0-9]*[0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])", re.I
)


def vin_tail_masker(sc):
    """Shared pages show a VIN as its last 6 only: the car's VIN (separators allowed between its characters) and
    any 17-character VIN-like run (e.g. a different VIN read from the car on a mismatch) become "…<last 6>"."""
    known = re.sub(r"[^A-Za-z0-9]", "", str((sc.get("vehicle") or {}).get("vin") or "").split("*")[0])
    # a masked VIN ("3FAHP0HG5CR******") goes whole, stars included
    rx = re.compile(r"[^A-Za-z0-9]*".join(map(re.escape, known)) + r"\**", re.I) if len(known) >= 8 else None

    def tail(m):
        flat = re.sub(r"[^A-Za-z0-9]", "", m.group(0))
        return "…" + flat[-6:].upper() if len(flat) == 17 else "[VIN]"

    def mask(t):
        if t is None:
            return t
        t = str(t)
        t = rx.sub(tail, t) if rx else t
        return VIN_RUN_RE.sub(tail, t)

    return mask


def vin_safe_copy(sc):
    """A deep copy for a shared page: every string through vin_tail_masker, and vehicle.vin as "…<last 6>" (None
    when the last 6 aren't known). The scorecard itself keeps the full VIN."""
    mask = vin_tail_masker(sc)

    def walk(o):
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        if isinstance(o, list):
            return [walk(v) for v in o]
        return mask(o) if isinstance(o, str) else o

    out = walk(sc)
    vin = re.sub(r"[^A-Za-z0-9*]", "", str((sc.get("vehicle") or {}).get("vin") or ""))
    if isinstance(out.get("vehicle"), dict) and "vin" in out["vehicle"]:
        out["vehicle"]["vin"] = "…" + vin[-6:].upper() if len(vin) == 17 and "*" not in vin[-6:] else None
    return out


def sheet_flags(sc, g, limit=SHEET_FLAGS):
    """Red flags in grade order, one entry per repair (each listed once, with its own ranges), then repairs that
    cover no red flag ("other"), then nothing else. Returns (shown, hidden) where hidden = {count, shop, diy},
    so the shown ranges plus the hidden sums add up to the grade's repair totals."""
    C = check_map(sc)
    repairs = sc.get("repairs") or []
    fixes = {}
    for i, r in enumerate(repairs):
        for cid in r.get("check_ids") or []:
            fixes.setdefault(cid, []).append(i)
    entries, used = [], set()
    # symptoms fold into repairs only when some repair fixes a red flag behind them; else they'd vanish
    folded = any(fixes.get(f) for f in g.get("red_flags") or [] if f not in SYMPTOMS)
    for cid in g.get("red_flags") or []:
        c = C.get(cid, {"id": cid, "label": cid, "value": None})
        title = FLAG_TITLES.get(cid, c["label"]) + (" (code list may be incomplete)" if maybe_more(c) else "")
        idx = fixes.get(cid) or []
        if idx:
            for i in idx:
                if i not in used:
                    used.add(i)
                    r = repairs[i]
                    entries.append(
                        {
                            "id": cid,
                            "title": title,
                            "value": c.get("value"),
                            "repair": r.get("item"),
                            "shop": range_of(r, "shop"),
                            "diy": range_of(r, "diy"),
                            "other": False,
                        }
                    )
        elif not (cid in SYMPTOMS and folded):
            entries.append(
                {
                    "id": cid,
                    "title": title,
                    "value": c.get("value"),
                    "repair": None,
                    "shop": None,
                    "diy": None,
                    "other": False,
                    "cant_judge": any(x["id"] == cid for x in g.get("cant_judge") or []),
                }
            )
    for i, r in enumerate(repairs):
        if i not in used:
            entries.append(
                {
                    "id": None,
                    "title": "Other repair",
                    "value": None,
                    "repair": r.get("item"),
                    "shop": range_of(r, "shop"),
                    "diy": range_of(r, "diy"),
                    "other": True,
                }
            )
    mask = vin_tail_masker(sc)
    for f in entries:  # values and repair items go on shared pages (sheet, compare): VIN last 6 only
        f["value"], f["repair"] = mask(f["value"]), mask(f["repair"])
    shown, rest = entries[:limit], entries[limit:]
    return shown, {"count": len(rest), "shop": sum_ranges(rest, "shop"), "diy": sum_ranges(rest, "diy")}


CANT_JUDGE_COST = "can't judge yet: weighs heavily; the key-on scan settles it"


def cost_text(f):
    """Shop range first; DIY-only repairs still show their cost; 'not priced yet' only when neither is known."""
    if f.get("cant_judge"):
        return CANT_JUDGE_COST
    if f["shop"]:
        return f"shop {mrange(f['shop'])}, DIY {mrange(f['diy']) if f['diy'] else '?'}"
    if f["diy"]:
        return f"DIY {mrange(f['diy'])}, shop ?"
    return "not priced yet"


def sheet_data(sc, g=None):
    """Everything the sheet shows, from compute_grade (the same numbers render puts in the full report)."""
    g = g or compute_grade(sc)
    v = sc.get("vehicle", {})
    vin = str(v.get("vin") or "")
    vin6 = vin[-6:] if len(vin) >= 6 and "*" not in vin[-6:] else None
    C = check_map(sc)
    codes = [
        C[k]["value"] for k in ("stored_codes",) if k in C and C[k]["status"] in ("fail", "warn") and C[k].get("value")
    ]
    flags, hidden = sheet_flags(sc, g)
    return {
        "name": " ".join(str(x) for x in (v.get("year"), v.get("make"), v.get("model"), v.get("trim")) if x),
        "mileage": v.get("mileage"),
        "vin6": vin6,
        "letter": g["letter"],
        "label": g["label"],
        "price": g["price"],
        "price_is_assumed": g["price_is_assumed"],
        "provisional": g["provisional"],
        "pending_high": [C[i]["label"] if i in C else i for i in g["pending_high"]],
        "pre_drive": g.get("pre_drive"),
        "dealbreakers": [C[i]["label"] if i in C else i for i in g["dealbreakers"]],
        "negotiation": negotiation(g),
        "flags": flags,
        "hidden": hidden,
        "cant_judge": bool(g.get("cant_judge")),
        "risk_reserve": g.get("risk_reserve") or 0,
        "repairs": g["repairs"],
        "as_is": g["as_is"],
        "codes": vin_tail_masker(sc)(codes[0]) if codes else None,
        "inspection": inspection_summary(sc),
        "kept": kept_line(sc),
    }


def kept_line(sc):
    """One line naming the checks fill-obd kept from an earlier scan because the newest couldn't read their
    section (scan_note), or None."""
    kept = [c for c in sc.get("checks", []) if c.get("scan_note")]
    if not kept:
        return None
    partial = [c for c in kept if kept_over_partial(c)]
    why = [
        ("the newest couldn't read them, adapter/read failure", [c for c in kept if c not in partial]),
        ("in the newest, " + MAYBE_MORE, partial),
    ]
    return "; ".join(
        f"Kept from an earlier scan ({w}): " + ", ".join(f"{c['label'].lower()} {c['status']}" for c in cs)
        for w, cs in why
        if cs
    )


UPSIDE_DOWN = "Repairs cost more than the car is worth: walk away, or parts-car price only."


def price_gap_lines(s):
    """Provisional because a repair isn't fully priced: the offer numbers count it at $0 (no price) or at its DIY
    price (no shop price), so they run high."""
    out, r = [], s.get("repairs") or {}
    n = len(r.get("unpriced") or [])
    if n:
        out.append(
            f"Provisional: {n} repair{'s' if n > 1 else ''} not priced yet, counted as $0: offer numbers run high."
        )
    n = len(r.get("shop_unknown") or [])
    if n:
        out.append(f"Provisional: no shop price for {n} repair{'s' if n > 1 else ''}, counted at the DIY price.")
    return out


def hidden_text(h):
    cost = f": shop {mrange(h['shop'])}, DIY {mrange(h['diy'])}" if h["shop"][1] or h["diy"][1] else ""
    return f"+ {h['count']} more in the full report{cost}"


def sheet_text(s):
    lines = [
        s["name"] + (f" · {s['mileage']:,} mi" if s["mileage"] else "") + (f" · VIN …{s['vin6']}" if s["vin6"] else "")
    ]
    p = "" if s["price"] is None else f" at {money(s['price'])}" + (" (assumed)" if s["price_is_assumed"] else "")
    lines.append(
        f"Grade {pretty(s['letter']) or '–'}{p}: {s['label'] or 'no price'}"
        + (" · provisional" if s["provisional"] else "")
    )
    if s.get("cant_judge"):
        lines.append(cant_judge_text(s))
    n = s["negotiation"]
    if n and n["walk_away_any_price"]:
        lines.append("WALK AWAY at any price: " + ", ".join(x.lower() for x in s["dealbreakers"]) + " failed.")
    elif n and n["upside_down"]:
        lines.append(UPSIDE_DOWN)
    elif n:
        lines.append(
            f"Open {money(n['opening'])}"
            + (" (no good-deal price)" if not n["opening"] else "")
            + f" · Target {money(n['target'])} · Walk away above {money(n['walk_away'])}"
        )
    else:
        lines.append("No market prices yet: no offer numbers.")
    multi = {}
    for f in s["flags"]:
        multi[f["id"]] = multi.get(f["id"], 0) + 1
    for i, f in enumerate(s["flags"], 1):
        what = f" ({f['value']})" if f["value"] else ""
        if f["repair"] and (f["other"] or multi.get(f["id"], 0) > 1):
            what += f" ({f['repair']})"
        lines.append(f"{i}. {f['title']}{what}: {cost_text(f)}")
    if s["hidden"]["count"]:
        lines.append(hidden_text(s["hidden"]))
    sh, dy = s["repairs"]["shop"], s["repairs"]["diy"]
    if sh[1]:
        lines.append(f"Repairs total: shop {mrange(sh)} · DIY {mrange(dy)}")
    lines += price_gap_lines(s)
    if s["codes"]:
        lines.append(f"Show the seller: codes {s['codes']}")
    if s.get("inspection") and s["inspection"]["not_checked"]:
        lines.append(inspection_gap_text(s["inspection"]))
    if s.get("kept"):
        lines.append(s["kept"])
    return "\n".join(lines)


def cant_judge_text(s):
    return "RED FLAG: codes cleared recently. Can't judge the car until a key-on scan after a week of driving" + (
        f"; offers hold back {money(s['risk_reserve'])} for what the clear may hide." if s.get("risk_reserve") else "."
    )


def inspection_gap_text(ins):
    miss = ins["not_checked"]
    return (
        f"Not checked in the walkthrough ({len(miss)} of {ins['total']}): "
        + ", ".join(soft_lower(m) for m in miss[:6])
        + (f" + {len(miss) - 6} more" if len(miss) > 6 else "")
    )


SHEET_CSS = """
:root { --bg:#F2F4F5; --surface:#FFFFFF; --ink:#16202A; --muted:#5A6774; --line:#D5DBE0; --accent:#1D5C8C;
  --good:#2C7A4B; --warn:#A86B12; --bad:#B23A2E; --bad-soft:#F6DEDA; color-scheme: light; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#0E141A; --surface:#161F28; --ink:#E5EBF0;
  --muted:#94A2AF; --line:#2A3643; --accent:#72AADA; --good:#5DC08B; --warn:#E2A94B; --bad:#F07468;
  --bad-soft:#3B1C19; color-scheme: dark; } }
:root[data-theme="dark"] { --bg:#0E141A; --surface:#161F28; --ink:#E5EBF0; --muted:#94A2AF; --line:#2A3643;
  --accent:#72AADA;
  --good:#5DC08B; --warn:#E2A94B; --bad:#F07468; --bad-soft:#3B1C19; color-scheme: dark; }
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 16px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; overflow-x: hidden; }
main { max-width: 480px; margin: 0 auto; padding: 16px; display: grid; gap: 12px; }
main > * { min-width: 0; }
h1 { font-size: 22px; line-height: 1.2; margin: 0; overflow-wrap: anywhere; }
p { margin: 0; overflow-wrap: anywhere; }
.muted { color: var(--muted); font-size: 14px; }
.card { background: var(--surface); border: 1px solid var(--line); border-radius: 10px; padding: 12px 14px; }
.grade { font-size: 18px; font-weight: 600; }
.nums { display: grid; gap: 8px; }
.num { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 4px 12px; }
.num b { font-size: 40px; line-height: 1.05; font-variant-numeric: tabular-nums; letter-spacing: -.01em; }
.num span { font-size: 15px; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
.open b { color: var(--good); } .target b { color: var(--accent); } .walk b { color: var(--bad); }
.stop { background: var(--bad-soft); border-color: var(--bad); color: var(--ink); font-size: 20px; font-weight: 700; }
ol { margin: 0; padding-left: 22px; display: grid; gap: 10px; }
li { overflow-wrap: anywhere; }
.cost { font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }
.total { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 2px 12px; font-weight: 600;
  font-variant-numeric: tabular-nums; }
"""


def sheet_html(s, title):
    e = lambda x: html_escape(str(x))  # noqa: E731
    n = s["negotiation"]
    out = [
        "<!doctype html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{e(title)}</title>",
        f"<style>{SHEET_CSS}</style>",
        "</head>",
        "<body>",
        "<main>",
    ]
    sub = " · ".join(
        x for x in ((f"{s['mileage']:,} mi" if s["mileage"] else ""), (f"VIN …{s['vin6']}" if s["vin6"] else "")) if x
    )
    out.append(f"<header><h1>{e(s['name'])}</h1>" + (f'<p class="muted">{e(sub)}</p>' if sub else "") + "</header>")
    p = "" if s["price"] is None else f" at {money(s['price'])}" + (" (assumed)" if s["price_is_assumed"] else "")
    out.append(
        f'<p class="grade">Grade {e(pretty(s["letter"]) or "–")}{e(p)}: {e((s["label"] or "no price").lower())}</p>'
    )
    if s.get("cant_judge"):
        out.append(f'<div class="card stop">{e(cant_judge_text(s))}</div>')
    if n and n["walk_away_any_price"]:
        out.append(
            f'<div class="card stop">Walk away at any price: {e(", ".join(x.lower() for x in s["dealbreakers"]))} failed.</div>'  # noqa: E501
        )
    elif n and n["upside_down"]:
        out.append(f'<div class="card stop">{e(UPSIDE_DOWN)}</div>')
    elif n:
        out.append(
            '<section class="card nums" aria-label="Offer numbers">'
            f'<div class="num open"><span>Open at</span><b>{money(n["opening"])}</b></div>'
            f'<div class="num target"><span>Target</span><b>{money(n["target"])}</b></div>'
            f'<div class="num walk"><span>Walk away above</span><b>{money(n["walk_away"])}</b></div>'
            + (
                '<p class="muted">No good-deal price at this repair cost: open low and work up to the target.</p>'
                if not n["opening"]
                else ""
            )
            + '<p class="muted">Between target and walk-away it only pays if you do the repairs yourself.</p></section>'
        )
    else:
        out.append(
            '<div class="card">No market prices yet, so no offer numbers. Grade it with market prices first.</div>'
        )
    if s["flags"]:
        items = []
        for f in s["flags"]:
            head = f"<b>{e(f['title'])}</b>" + (f' <span class="muted">{e(f["value"])}</span>' if f["value"] else "")
            what = f" · {e(f['repair'])}" if f["repair"] else ""
            if f.get("cant_judge"):
                body = f'<p class="muted">{e(CANT_JUDGE_COST)}</p>'
            elif f["shop"]:
                body = (
                    f'<div class="cost">{e(mrange(f["shop"]))}</div>'
                    f'<p class="muted">shop · DIY {e(mrange(f["diy"]) if f["diy"] else "?")}{what}</p>'
                )
            elif f["diy"]:
                body = f'<div class="cost">DIY {e(mrange(f["diy"]))}</div><p class="muted">shop ?{what}</p>'
            else:
                body = f'<p class="muted">not priced yet{what}</p>'
            items.append(f"<li>{head}{body}</li>")
        more = f'<p class="muted">{e(hidden_text(s["hidden"]))}</p>' if s["hidden"]["count"] else ""
        out.append(f'<section class="card"><p class="muted">Red flags</p><ol>{"".join(items)}</ol>{more}</section>')
    sh, dy = s["repairs"]["shop"], s["repairs"]["diy"]
    if sh[1]:
        out.append(
            f'<div class="card total"><span>Repairs, shop</span><span>{e(mrange(sh))}</span>'
            f'<span class="muted">Repairs, DIY</span><span class="muted">{e(mrange(dy))}</span></div>'
        )
    notes = price_gap_lines(s)
    if s["codes"]:
        notes.append(f"Show the seller: codes {s['codes']} and the scan.")
    if s["pre_drive"]:
        notes.append("Before the drive: assumes the drive and inspection come out clean.")
    if s["provisional"] and s["pending_high"]:
        notes.append("Not checked yet: " + ", ".join(x.lower() for x in s["pending_high"]) + ".")
    if s.get("inspection") and s["inspection"]["not_checked"]:
        notes.append(inspection_gap_text(s["inspection"]) + ".")
    if s.get("kept"):
        notes.append(s["kept"] + ".")
    for t in notes:
        out.append(f'<p class="muted">{e(t)}</p>')
    out += ["</main>", "</body>", "</html>"]
    return "\n".join(out) + "\n"


def cmd_sheet(a):
    d = resolve_dir(a.dir)
    sc = load(d)
    s = sheet_data(sc)
    v = sc.get("vehicle", {})
    title = " ".join(str(x) for x in (v.get("year"), v.get("model")) if x) + " Offer Sheet"
    out = write_report(d, a.out, "offer-sheet", {".html": sheet_html(s, title)})[0]
    print(sheet_text(s))
    print(out)


# ----------------------------------------------------------------------------- mechanic handoff (autodiag.purchase.handoff)  # noqa: E501
def cmd_handoff(a):
    from autodiag.purchase import handoff  # (imports this module; loaded lazily to avoid a cycle)

    d = resolve_dir(a.dir)
    sc = load(d)
    h = handoff.handoff_data(sc, d)
    title = f"{h['name']} Mechanic Handoff"  # the filtered name: listing fields only in their known shapes
    text = handoff.handoff_text(h)
    out, txt = write_report(
        d, a.out, "mechanic-handoff", {".html": handoff.handoff_html(h, title), ".txt": text + "\n"}
    )
    print(text)
    print(out)
    print(txt)


# ----------------------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description="Used-car purchase scorecard (docs/purchase-check-spec.md)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("init", help="create a scorecard with all standard checks pending")
    p.add_argument("dir")
    p.add_argument("--year", type=int, required=True)
    p.add_argument("--make", required=True)
    p.add_argument("--model", required=True)
    for f in ("trim", "engine", "transmission", "drivetrain", "vin", "url", "source", "location"):
        p.add_argument(f"--{f}")
    p.add_argument("--title-status", choices=["clean", "salvage", "rebuilt", "lien", "unknown"])
    p.add_argument("--mileage", type=int)
    p.add_argument("--price", type=int, help="asking price")
    p.set_defaults(fn=cmd_init)
    p = sp.add_parser("fill-obd", help="fill OBD checks and drive data from a scan and a drive log")
    p.add_argument("dir")
    p.add_argument("--scan")
    p.add_argument("--log")
    p.set_defaults(fn=cmd_fill_obd)
    p = sp.add_parser("set", help="record a check result")
    p.add_argument("dir")
    p.add_argument("check_id")
    p.add_argument("status", choices=STATUSES)
    p.add_argument("--value")
    p.add_argument("--detail")
    p.add_argument(
        "--supersede",
        metavar="WHY",
        help="required to make milder a check the photo walkthrough set "
        "to concern/fail: why the photo is overruled (kept on the check and shown in the report)",
    )
    p.set_defaults(fn=cmd_set)
    p = sp.add_parser("vin", help="record the car's VIN and where it came from (listing, seller or title)")
    p.add_argument("dir")
    p.add_argument("vin")
    p.add_argument("--source", choices=list(LISTED_VIN), required=True)
    p.set_defaults(fn=cmd_vin)
    p = sp.add_parser("status", help="phone-readable summary")
    p.add_argument("dir")
    p.add_argument("--all", action="store_true", help="list every pending check")
    p.set_defaults(fn=cmd_status)
    p = sp.add_parser("grade", help="compute and save the grade")
    p.add_argument("dir")
    p.set_defaults(fn=cmd_grade)
    p = sp.add_parser("render", help="grade, then write the HTML report")
    p.add_argument("dir")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_render)
    p = sp.add_parser("sheet", help="phone negotiation sheet: top red flags, opening, target, walk-away")
    p.add_argument("dir")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_sheet)
    p = sp.add_parser("handoff", help="one-page mechanic handoff: cleared by OBD, red flags to confirm, lift checks")
    p.add_argument("dir")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_handoff)
    p = sp.add_parser("compare", help="rank two or more prospects by true cost (price + shop repairs)")
    from autodiag.purchase import compare  # (autodiag.purchase.compare imports this module, so import it late)

    compare.add_args(p)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
