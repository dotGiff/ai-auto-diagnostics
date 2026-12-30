"""Shared readers: the markdown scan parser and the drive log helpers that analysis and purchase both use. Stdlib only.

Moved unchanged from the old repo's `tools/scorecard.py`, where analysis tools (cat, cold, lean, evap, trend,
charging) imported them from the purchase scorecard. Here they sit next to `scan_data` and `cue`, so analysis never
imports purchase and purchase can import analysis.

    from autodiag.readers import PARTIAL, is_cruise, is_warm_idle, load_log, parse_scan
    scan = parse_scan(path)                 # an older scan_*.md as a flat dict
    scan = read_scan(path)                  # the same dict from the .md, else from its .json twin
    cols, rows = load_log(path)             # an `autodiag log` CSV, slow PIDs forward-filled
    idle = [r for r in rows if is_warm_idle(r)]
    cruise = [r for r in rows if is_cruise(r)]

Vehicle lookup (`resolve_dir`) moved to `autodiag.home`, the only module that knows the data home's layout.
"""

from __future__ import annotations

import contextlib
import csv
import datetime as dt
import io
import math
import re
from pathlib import Path

from autodiag.scan_data import (
    NO_ANSWER_FROM,
    NOT_READ_MARK,
    UNANSWERED,
    UnreadableFile,
    load_scan,
    mode0a_reply,
    unreadable,
)

KM_TO_MI = 0.621371

PARTIAL = "(couldn't decode the rest: more may be missing)"  # a code list cut short (scan_data dtc_undecoded)


# ----------------------------------------------------------------------------- scan parser
# A line only a scan .md has: its VIN, MIL, code, readiness monitor or Mode 06 line (as parse_scan reads them).
DTC_HEAD = re.compile(
    r"\s*(Stored \(confirmed\)|Pending|Permanent)(?:\s{2,}|\s+\S+:)"
)  # a code line, as parse_scan reads it
SCAN_LINE = re.compile(
    r"\s*(VIN:|MIL\b|(Stored \(confirmed\)|Pending|Permanent)\s+\S|[A-Z_]+_MONITORING\s+\S|\S.*\bval=)"
)


def check_scan_md(path):
    """Raise UnreadableFile naming a scan .md that parse_scan can't read whole: not UTF-8 text, no line a scan
    writes (cut to nothing, or some other file), a missing stored, pending or permanent line (every scan writes all
    three, a stopped one as "not read": the file was cut short), or a last line cut part-way (a Mode 06 row without
    its max=, a code line without its line end). parse_scan alone reads such a file as a scan with fewer or no
    codes (ticket 43)."""
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as ex:
        raise UnreadableFile(path, f"not UTF-8 text (byte {ex.start})") from None
    lines = text.splitlines()
    if not any(SCAN_LINE.match(line) for line in lines):
        raise UnreadableFile(path, "not a scan: no VIN, code, readiness or Mode 06 line")
    labels = {m.group(1) for line in lines if (m := DTC_HEAD.match(line))}
    gone = [label for label in ("Stored (confirmed)", "Pending", "Permanent") if label not in labels]
    if gone:
        raise UnreadableFile(path, f"cut short: no {', '.join(gone)} code line")
    last = next((line for line in reversed(lines) if line.strip()), "")
    if "val=" in last and not re.search(r"\bmax=-?[\d.]", last):
        raise UnreadableFile(path, f"cut short: its last Mode 06 row is incomplete: {last.strip()!r}")
    if DTC_HEAD.match(last) and not text.endswith("\n"):
        raise UnreadableFile(path, f"cut short: its last code line is incomplete: {last.strip()!r}")


def parse_scan(path):
    """Parse a scan_*.md (autodiag scan, or the old repo's). Missing sections come back empty/None."""
    out = {
        "vin": None,
        "dtcs": {"stored": [], "pending": [], "permanent": []},
        "dtcs_undecoded": [],
        "dtcs_unsupported": [],  # code reads no ECU supports (Mode 0A on cars before about 2010): unknown, not none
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
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    m = re.search(r"scan_(\d{4}-\d{2}-\d{2})", str(path))
    if m:
        out["date"] = m.group(1)
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("VIN:"):
            vin = s[4:].strip()
            out["vin"] = vin if re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", vin) else (vin or None)
        elif s.startswith("Calibration ID:"):
            out["calid"] = s.split(":", 1)[1].strip() or None
        elif s.startswith("CVN:"):
            out["cvn"] = s.split(":", 1)[1].strip() or None
        elif re.match(r"(Stored \(confirmed\)|Pending|Permanent)\s{2,}", s) or re.match(
            r"(Stored \(confirmed\)|Pending|Permanent)\s+\S+:", s
        ):
            key = "stored" if s.startswith("Stored") else s.split()[0].lower()
            out["dtcs"][key] += re.findall(r"\b[PBCU][0-9A-F]{4}\b", s)
            if any(x in s for x in ("couldn't decode", NOT_READ_MARK, UNANSWERED, NO_ANSWER_FROM)):
                # codes unknown, never "none": a reply that wouldn't decode, a scan that stopped before this read
                # (autodiag scan, ticket 4d), no ECU answered, or an ECU on the roster didn't (ticket 16)
                out["dtcs_undecoded"].append(key)
            elif key == "permanent" and "not supported" in s:
                out["dtcs_unsupported"].append(key)
        elif s.startswith("MIL"):
            mm = re.search(r":\s*(ON|OFF)", s, re.I)
            if mm:
                out["mil"] = mm.group(1).upper() == "ON"
        elif re.match(r"[A-Z_]+_MONITORING\s+\S", s):
            name, st = s.split()[:2]
            out["monitors"][name] = st.lower()
        elif s.startswith("Distance traveled since codes cleared"):
            mm = re.search(r"([\d.]+)\s*(kilometer|km|mile|mi)", s)
            if mm:
                v = float(mm.group(1))
                out["distance_km"] = v if mm.group(2).startswith("k") else v / KM_TO_MI
        elif s.startswith("Number of warm-ups since codes cleared"):
            mm = re.search(r"([\d.]+)", s.split("cleared", 1)[1])
            if mm:
                out["warmups"] = float(mm.group(1))
        elif s.lower().startswith("time since trouble codes cleared"):
            mm = re.search(r"([\d.]+)\s*(minute|hour)?", s[len("time since trouble codes cleared") :])
            if mm:
                v = float(mm.group(1))
                out["minutes_since_clear"] = v * 60 if mm.group(2) == "hour" else v
        elif "val=" in s and line.startswith("  "):
            left, right = s.split("val=", 1)
            parts = re.split(r"\s{2,}", left.strip(), maxsplit=1)
            name = parts[0].strip()
            desc = parts[1].strip() if len(parts) > 1 else ""
            fail = "<-- FAIL" in right
            not_run = "(not run)" in right
            right = right.replace("<-- FAIL", "").replace("(not run)", "")
            nums = re.findall(r"(?:^|\b(min|max)=)(-?[\d.]+(?:e-?\d+)?)\s*([^=]*?)(?=\s+(?:min|max)=|$)", right.strip())
            rec = {"name": name, "desc": desc, "fail": fail, "val": None, "min": None, "max": None, "unit": ""}
            for key, num, unit in nums:
                try:
                    f = float(num)
                except ValueError:
                    continue
                if not key:
                    rec["val"], rec["unit"] = f, unit.strip()
                else:
                    rec[key] = f
            rec["status"] = m6_row_status(rec, not_run)
            out["mode06"].append(rec)
    return out


def m6_row_status(r, not_run=False):
    """PASS / FAIL / NOT RUN for one parse_scan Mode 06 row (scan_data.m6_status: all zeros = not run). A row
    the .md marks "(not run)", or one with value, min and max all 0, never ran since the last clear."""
    if r.get("status"):
        return r["status"]
    if not_run or (r.get("val") == 0 and r.get("min") == 0 and r.get("max") == 0):
        return "NOT RUN"
    return "FAIL" if r.get("fail") else "PASS"


def read_scan(path):
    """parse_scan's dict for a scan_*.md or scan_*.json: the .md when it is there, else built from the .json record
    (scan_data.load_scan), so a scan whose .md is missing still reads. Code lists the scan couldn't read stay
    unknown (dtcs_undecoded), never "none"."""
    p = Path(path)
    md = p.with_suffix(".md")
    if md.exists():
        return parse_scan(md)
    rec = load_scan(p)
    codes = rec.get("codes") or {}
    since = rec.get("since_clear") or {}
    m = re.search(r"scan_(\d{4}-\d{2}-\d{2})", p.name)
    m0a = mode0a_reply(rec)  # the raw 0A reply decides: an error reply is unknown, never "not supported"
    undec = unreadable(rec) | ({"permanent"} if m0a == "unknown" else set())
    return {
        "vin": rec.get("vin"),
        "dtcs": {k: list(codes.get(k) or []) for k in ("stored", "pending", "permanent")},
        "dtcs_undecoded": [k for k in ("stored", "pending", "permanent") if k in undec],
        "dtcs_unsupported": ["permanent"] if m0a in ("refused", "silent") else [],
        "mil": rec.get("mil"),
        "monitors": {k: v for k, v in (rec.get("readiness") or {}).items() if v != "not_supported"},  # as the .md
        "distance_km": since.get("distance_km"),
        "warmups": since.get("warmups"),
        "minutes_since_clear": since.get("minutes"),
        "calid": None,
        "cvn": None,
        "mode06": [
            {
                "name": r.get("mid_name") or "",
                "desc": r.get("tid_name") or "",
                "fail": r.get("status") == "FAIL",
                "val": r.get("value"),
                "min": r.get("min"),
                "max": r.get("max"),
                "unit": r.get("units") or "",
                "status": r.get("status")
                or m6_row_status({"val": r.get("value"), "min": r.get("min"), "max": r.get("max")}),
            }
            for r in rec.get("mode06") or []
        ],
        "date": m.group(1) if m else None,
    }


# ----------------------------------------------------------------------------- log analysis
READ_COL = "read"  # `autodiag log`'s last column: which of the row's values were read in that row (capture/log.py)


def readings(cols):
    """A log's columns without `read`, which marks the others and is no reading itself."""
    return [c for c in cols if c != READ_COL]


@contextlib.contextmanager
def log_text(path):
    """A log CSV opened for csv.reader; a file that isn't UTF-8 text or CSV raises UnreadableFile naming it
    (audit B-11), never a bare UnicodeDecodeError."""
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as ex:
        raise UnreadableFile(path, f"not UTF-8 text (byte {ex.start})") from None
    try:
        yield io.StringIO(text, newline="")
    except csv.Error as ex:
        raise UnreadableFile(path, f"not a readable CSV ({ex})") from None


def log_stamp(path):
    """The sort stamp of a log: the date at the start of its name, as `autodiag log` names it
    ("2026-12-01_test.csv"); a name without one falls back to its file time's date. Only the date: the HHMM
    `autodiag log` adds is there only for a second log of the same name that day, so it can't order two tests."""
    p = Path(path)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", p.name)
    if m:
        return m.group(1)
    return dt.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d")


REPEAT = re.compile(r"(\d{4}-\d{2}-\d{2})_([01]\d|2[0-3])([0-5]\d)_(.+)")
TWIN = re.compile(r"(.+)_([2-9]|[1-9]\d)(\.[^.]*)")  # open_new's _2.._99, not a test named "..._2500"


def repeat_rank(path):
    """(first-log name, (HHMM, twin number)) of a log: `autodiag log` names a second log of the same test that
    day "<date>_<HHMM>_<test>.csv", so it is newer than "<date>_<test>.csv" and any earlier HHMM repeat; a third
    in the same minute gets home.open_new's "_2". The first log of the day ranks lowest ("", 1)."""
    name = Path(path).name
    n = 1
    t = TWIN.fullmatch(name)
    if t:
        name, n = t.group(1) + t.group(3), int(t.group(2))
    m = REPEAT.match(name)
    return (f"{m.group(1)}_{m.group(4)}", (m.group(2) + m.group(3), n)) if m else (name, ("", n))


def newest_log(paths):
    """The newest of `paths` by the date in its name (log_stamp), file time and name breaking a same-day tie. A
    copied, restored or synced data home has file times that don't follow the dates (audit B-14). A timed
    repeat of the winner's test that day beats it whatever the file times say (repeat_rank)."""
    paths = list(paths)
    best = max(paths, key=lambda p: (log_stamp(p), p.stat().st_mtime, p.name), default=None)
    if best is None:
        return None
    first = repeat_rank(best)[0]
    return max((p for p in paths if repeat_rank(p)[0] == first), key=lambda p: repeat_rank(p)[1])


def fnum(x):
    """A cell as a float, or None when empty, not a number, or "nan"/"inf" (no reading to judge, audit B-18)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def newest_row(cols, rows):
    """The newest of a log's raw rows (lists of cells) as {column: cell}. coolant_C and module_V are blank between
    reads on a car read one PID at a time (capture/log.py): then their last reading, from up to 40 rows back."""
    last = dict(zip(cols, rows[-1], strict=False))
    last.pop(READ_COL, None)
    for col in ("coolant_C", "module_V"):
        if last.get(col) == "":
            i = cols.index(col)
            last[col] = next((r[i] for r in reversed(rows[-40:]) if len(r) > i and r[i]), "")
    return last


def load_log(path):
    """Read an `autodiag log` CSV, forward-filling slow PIDs (read every ~4th row)."""
    cols, rows, _ = load_log_reads(path)
    return cols, rows


def load_log_reads(path):
    """load_log plus, per row, the set of columns actually read in that row (not forward-filled). A verdict that
    must not judge a stale copy (the cranking voltage carried into the first running rows) uses it."""
    with log_text(path) as f:
        rdr = csv.DictReader(f)
        cols = readings(rdr.fieldnames or [])
        rows, reads, last = [], [], {}
        for r in rdr:
            row, read = {}, set()
            for c in cols:
                v = fnum(r.get(c))
                if v is None:
                    v = last.get(c)
                else:
                    last[c] = v
                    read.add(c)
                row[c] = v
            rows.append(row)
            reads.append(read)
    return cols, rows, reads


def mph(r):
    return r["speed_kph"] * KM_TO_MI if r.get("speed_kph") is not None else None


def is_warm_idle(r):
    """Warm idle: stopped (< 1 mph), under 1,000 RPM, coolant at least 80 °C. Rows must be forward-filled."""
    m = mph(r)
    return m is not None and m < 1 and (r.get("rpm") or 9e9) < 1000 and (r.get("coolant_C") or -99) >= 80


def is_cruise(r):
    """Cruise: 45 to 75 mph. Rows must be forward-filled (speed is a slow PID outside drive logs)."""
    m = mph(r)
    return m is not None and 45 <= m <= 75
