"""The car file: `reports/car-file.md` in a vehicle folder, rewritten by `autodiag report`.

Assembled from what is already saved: the scans (`scan_data`), the clear check and trend verdicts (`analysis`), the
repairs tracked by `fix-check` (fixes.json), repair-log.csv, the purchase scorecard's saved grade and the saved next
step (`runs/next.json`, a "Next" line under the status). It makes no verdict of its own. Read only, except for the
one file it writes.

Unknown is never none: a section a scan didn't read, a code list that wouldn't decode, a clear check that wasn't
judged and pending scorecard checks all say so, and never read as "no codes" or "clean".

The text has no clock time in it, so the same files give the same car file, byte for byte.

    from autodiag import report
    car = report.build(vehicle_dir)        # {"text": markdown, "status": line, "codes": ..., ...}
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from autodiag import class2_mode06, plans
from autodiag.analysis import clear_check, trend
from autodiag.contract import DataError
from autodiag.scan_data import (
    DECODE_GAP,
    code_gaps,
    load_scan,
    mode06_tests,
    not_read,
    scan_files,
    split_gap,
    unreadable,
)

CAR_FILE = "car-file.md"
HEADER = "<!-- Written by `autodiag report`. Each run replaces this file: edit the car's own files, not this one. -->"
KINDS = ("stored", "pending", "permanent")
RECENT_LOG_ROWS = 5
UNREADABLE_FIX = (
    "Fix or move that file out of the vehicle folder (it is corrupt, not UTF-8, or not the shape autodiag writes), "
    "then run `autodiag report` again."
)
# The clear check's verdict, worded for the owner. Unknown and not judged never read as "no recent clear".
CLEAR_WORDS = {
    "recent": "recent clear",
    "clean": "no recent clear",
    "unknown": "unknown",
    "not_judged": "not judged",
}
FIX_WORDS = {"open": "open, not decided yet (`autodiag fix-check status`)", "not_held": "not held", "held": "held"}


def car_file_path(vdir: Path) -> Path:
    return vdir / "reports" / CAR_FILE


def is_car_file(path: Path) -> bool:
    """True when `path` is a file this module wrote (its first line is the header)."""
    try:
        with path.open(encoding="utf-8") as f:
            return f.readline().rstrip("\n") == HEADER
    except (OSError, UnicodeDecodeError):
        return False


# ----------------------------------------------------------------------------- reading, strictly
def _bad(path: Path, why: str) -> DataError:
    return DataError("unreadable_file", f"{path}: {why}.", UNREADABLE_FIX)


def _text(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as ex:
        raise _bad(path, f"not UTF-8 text (byte {ex.start})") from None
    except OSError as ex:
        raise _bad(path, ex.strerror or "can't read it") from None


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(_text(path))
    except ValueError as ex:
        raise _bad(path, f"not valid JSON ({ex})") from None
    if not isinstance(value, dict):
        raise _bad(path, f"holds a JSON {type(value).__name__}, not an object")
    return value


def _csv(path: Path) -> list[dict[str, str]]:
    try:
        return list(csv.DictReader(io.StringIO(_text(path).lstrip("﻿"), newline="")))
    except csv.Error as ex:
        raise _bad(path, f"not a readable CSV ({ex})") from None


def _check_inputs(vdir: Path) -> None:
    """Every file the car file is built from reads as UTF-8 (and JSON files as objects), before anything else reads
    them: the readers below replace bad bytes or crash, and neither names the file."""
    for p in sorted((vdir / "scans").glob("scan_*.md")) + sorted((vdir / "logs").glob("*.csv")):
        _text(p)
    for p in sorted((vdir / "scans").glob("scan_*.json")):
        _json(p)
    for name in ("history.csv", "repair-log.csv"):
        if (vdir / name).is_file():
            _csv(vdir / name)


def _list_of_dicts(value: Any, path: Path, key: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        raise _bad(path, f'"{key}" is not a list of objects')
    return value


def _strs(value: Any, path: Path, key: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise _bad(path, f'"{key}" is not a list of strings')
    return value


def _scalar(obj: dict[str, Any], path: Path, *keys: str) -> None:
    """Each of `keys` in `obj` is missing, null, a string or a number: never a list or an object."""
    for key in keys:
        value = obj.get(key)
        if value is not None and not isinstance(value, str | int | float):
            raise _bad(path, f'"{key}" is not a string or a number')


# ----------------------------------------------------------------------------- scans
def _scans(vdir: Path) -> list[tuple[Path, dict[str, Any]]]:
    out = []
    for p in scan_files(vdir):
        src = p.with_suffix(".json") if p.with_suffix(".json").exists() else p
        try:
            rec = load_scan(p)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as ex:
            raise _bad(src, f"not a scan autodiag can read ({type(ex).__name__})") from None
        if not isinstance(rec, dict):
            raise _bad(src, "not a scan record")
        for key in ("codes", "since_clear", "readiness"):
            if rec.get(key) is not None and not isinstance(rec[key], dict):
                raise _bad(src, f'"{key}" is not an object')
        _list_of_dicts(rec.get("mode06"), src, "mode06")
        for kind in KINDS:
            _strs((rec.get("codes") or {}).get(kind), src, f"codes.{kind}")
        _strs(rec.get("dtc_undecoded"), src, "dtc_undecoded")
        if not all(isinstance(v, str) for v in (rec.get("readiness") or {}).values()):
            raise _bad(src, '"readiness" values are not strings')
        _scalar(rec, src, "file", "taken_at", "vin_last6", "battery_v")
        out.append((src, rec))
    return out


def _codes_known(rec: dict[str, Any]) -> dict[str, list[str] | None]:
    """Each code list of one scan, or None where the scan didn't read it or couldn't decode it."""
    gone = unreadable(rec) | (set(KINDS) if "codes" in not_read(rec) else set())
    codes = rec.get("codes") or {}
    return {k: None if k in gone else list(codes.get(k) or []) for k in KINDS}


def _partial(rec: dict[str, Any] | None) -> dict[str, tuple[list[str], str, str]]:
    """{kind: (codes, status phrase, car-file tail)} for each code list read only in part (scan_data.code_gaps):
    some modules on the roster didn't answer (the named ones' codes are unknown), or a reply broke off after some
    codes decoded (ticket 29). The codes shown are real; the rest are unknown."""
    codes = (rec or {}).get("codes") or {}
    out = {}
    for k, why in code_gaps(rec or {}).items():
        got = list(codes.get(k) or [])
        base, silent = split_gap(why)
        names = ", ".join(silent)
        if silent and not base:
            out[k] = (got, f"no answer from {names}", f"not read from {names} (no answer): unknown, not none")
        elif base == DECODE_GAP and got:
            more = f"; not read from {names} (no answer)" if silent else ""
            out[k] = (got, "the rest couldn't be decoded", f"the rest couldn't be decoded{more}: more may be missing")
    return out


def _codes_phrase(codes: dict[str, list[str] | None], partial: dict[str, tuple[list[str], str, str]]) -> str:
    if all(v is None for v in codes.values()) and not partial:
        return "codes not read"
    if all(v == [] for v in codes.values()):
        return "no stored, pending or permanent codes"
    parts = []
    for k in KINDS:
        v = codes[k]
        if k in partial:
            got, why, _ = partial[k]
            parts.append(f"{len(got)} {k} ({', '.join(got)}; {why})" if got else f"{k} unknown ({why})")
        elif v is None:
            parts.append(f"{k} not read")
        elif v:
            parts.append(f"{len(v)} {k} ({', '.join(v)})")
        else:
            parts.append(f"no {k}")
    return ", ".join(parts)


def _code_line(kind: str, v: list[str] | None, partial: dict[str, tuple[list[str], str, str]]) -> str:
    if kind in partial:
        got, _, tail = partial[kind]
        return f"- {kind.capitalize()}: {', '.join(got) if got else 'none from the modules that answered'}; {tail}"
    if v is None:
        return f"- {kind.capitalize()}: not read (unknown)"
    return f"- {kind.capitalize()}: {', '.join(v) if v else 'none'}"


def _light(rec: dict[str, Any]) -> str:
    mil = rec.get("mil")
    if mil is None:
        return "not read" if "readiness" in not_read(rec) else "not reported"
    return "on" if mil else "off"


def _older_codes(scans: list[tuple[Path, dict[str, Any]]], codes: dict[str, list[str] | None]) -> list[str]:
    """For each code list the last scan didn't read, the newest earlier scan that did: shown with its name, never
    as the current state."""
    lines = []
    for k in KINDS:
        if codes[k] is not None:
            continue
        for _, rec in reversed(scans[:-1]):
            v = _codes_known(rec)[k]
            if v is not None:
                lines.append(
                    f"- Last read in {rec.get('file')} (older, may be out of date): {k} "
                    + (", ".join(v) if v else "none")
                )
                break
    return lines


def _module_codes(rec: dict[str, Any]) -> list[str]:
    mc = rec.get("module_codes")
    if not isinstance(mc, dict):
        return []
    if not mc.get("read"):
        return [f"- Other modules: not read ({mc.get('reason') or 'no reason saved'}): their codes are unknown"]
    mods = mc.get("modules") or {}
    with_codes = sorted(n for n, m in mods.items() if isinstance(m, dict) and m.get("codes"))
    unread = sorted(mc.get("unread") or [])
    line = f"- Other modules: {len(mods)} asked, {len(with_codes)} with codes"
    if with_codes:
        line += f" ({', '.join(with_codes)})"
    if mc.get("incomplete"):  # absent on scans saved before this field
        line += f"; code list may be incomplete: {', '.join(sorted(mc['incomplete']))}"
    if unread:
        line += f"; not read (unknown): {', '.join(unread)}"
    return [line]


def class2_mode06_lines(rec: dict[str, Any], name: str | None) -> list[str]:
    """GM Class 2 Mode 06 for the car report: the counts, then each failed test. [] when the scan has none."""
    rows = class2_mode06.results(rec)
    if not rows and not class2_mode06.lost(rec):
        return []
    out = [f"{name}: GM Class 2, {len(rows)} test{'s' if len(rows) != 1 else ''}: {class2_mode06.summary(rec)}."]
    fails = [f"- FAIL {class2_mode06.label(r)}: {class2_mode06.reading(r)}" for r in rows if r["status"] == "FAIL"]
    return out + ([""] + fails if fails else [])


def _readiness(rec: dict[str, Any]) -> str:
    if "readiness" in not_read(rec):
        return "not read"
    ready = {k: v for k, v in (rec.get("readiness") or {}).items() if v != "not_supported"}
    if not ready:
        return "not reported"
    inc = sorted(k for k, v in ready.items() if v == "incomplete")
    text = f"{len(ready) - len(inc)} of {len(ready)} monitors complete"
    return text + (f"; not ready: {', '.join(inc)}" if inc else "")


def _since_clear(rec: dict[str, Any]) -> str:
    if "pids" in not_read(rec):
        return "not read"
    sc = rec.get("since_clear") or {}
    km, wu = sc.get("distance_km"), sc.get("warmups")
    bits = []
    if km is not None:
        bits.append(f"{round(km * clear_check.MI_PER_KM):,} mi")
    if wu is not None:
        bits.append(f"{int(wu)} warm-ups")
    return ", ".join(bits) if bits else "not reported"


# ----------------------------------------------------------------------------- repairs
def _fixes(vdir: Path) -> list[dict[str, Any]] | None:
    p = vdir / "fixes.json"
    if not p.is_file():
        return None
    fixes = _list_of_dicts(_json(p).get("fixes"), p, "fixes")
    for f in fixes:
        _scalar(f, p, "id", "date", "odometer", "work", "status")
        _strs(f.get("codes"), p, "codes")
        for c in _list_of_dicts(f.get("checks"), p, "checks"):
            _scalar(c, p, "verdict", "scan")
    return fixes


def _fix_line(f: dict[str, Any]) -> str:
    odo = f.get("odometer")
    where = ", ".join(x for x in (str(f.get("date") or ""), f"{odo:,} mi" if isinstance(odo, int) else "") if x)
    codes = ", ".join(str(c) for c in f.get("codes") or []) or "no codes"
    status = FIX_WORDS.get(f.get("status") or "open", str(f.get("status")))
    line = f"- {f.get('id')} ({where}): {f.get('work') or 'repair'}. Codes: {codes}. Status: {status}"
    checks = f.get("checks") or []
    if checks and isinstance(checks[-1], dict) and checks[-1].get("verdict"):
        line += f"; last check {checks[-1].get('verdict')} ({checks[-1].get('scan')})"
    return line + "."


def _repair_rows(vdir: Path) -> list[dict[str, str]] | None:
    p = vdir / "repair-log.csv"
    return _csv(p) if p.is_file() else None


def _row_line(r: dict[str, str]) -> str:
    def cell(k: str) -> str:
        return " ".join((r.get(k) or "").split())

    odo = cell("odometer")
    head = ", ".join(x for x in (cell("date"), f"{odo} mi" if odo else "") if x) or "no date"
    line = f"- {head}: {cell('work_done') or '(no work described)'}"
    if cell("codes_after"):
        line += f" (codes after: {cell('codes_after')})"
    return line


# ----------------------------------------------------------------------------- scorecard
def _scorecard(vdir: Path) -> dict[str, Any] | None:
    p = vdir / "scorecard.json"
    if not p.is_file():
        return None
    sc = _json(p)
    checks = _list_of_dicts(sc.get("checks"), p, "checks")
    grade = sc.get("grade") or {}
    if not isinstance(grade, dict):
        raise _bad(p, '"grade" is not an object')
    for c in checks:
        _scalar(c, p, "id", "status", "severity")
    _scalar(grade, p, "letter", "label", "computed_at")
    for key in ("red_flags", "dealbreakers", "pending_high"):
        _strs(grade.get(key), p, f"grade.{key}")
    cant_judge = _list_of_dicts(grade.get("cant_judge"), p, "grade.cant_judge")
    # The saved grade was computed from the checks as they were then. Its red flags (every fail or warn) and pending
    # high checks are compute_grade's own lists: when the checks now give other lists, the grade is out of date.
    now_red = {c.get("id") for c in checks if c.get("status") in ("fail", "warn")}
    now_high = {c.get("id") for c in checks if c.get("status") == "pending" and c.get("severity") == "high"}
    out_of_date = bool(grade) and (
        set(grade.get("red_flags") or []) != now_red or set(grade.get("pending_high") or []) != now_high
    )
    counts = {s: sum(1 for c in checks if c.get("status") == s) for s in ("pass", "warn", "fail", "pending", "na")}
    return {
        "letter": grade.get("letter"),
        "label": grade.get("label"),
        "provisional": bool(grade.get("provisional")),
        "graded": bool(grade),
        "computed_at": grade.get("computed_at"),
        "red_flags": list(grade.get("red_flags") or []),
        "dealbreakers": list(grade.get("dealbreakers") or []),
        "pending_high": list(grade.get("pending_high") or []),
        "cant_judge": [str(x.get("id")) for x in cant_judge],
        "out_of_date": out_of_date,
        "counts": counts,
        "pending": counts["pending"],
    }


def _grade_phrase(g: dict[str, Any] | None) -> str:
    if g is None:
        return "no purchase scorecard"
    if not g["graded"]:
        return "purchase grade not graded yet"
    text = f"purchase grade {g['letter'] or 'none (no price)'}"
    notes = ["saved grade, checks have changed since"] if g["out_of_date"] else []
    notes += (["provisional"] if g["provisional"] else []) + ([f"{g['pending']} pending"] if g["pending"] else [])
    return text + (f" ({', '.join(notes)})" if notes else "")


# ----------------------------------------------------------------------------- the car file
def build(vdir: Path) -> dict[str, Any]:
    """The car file for vehicle folder `vdir`: its text and the data behind it. Reads only."""
    vdir = Path(vdir)
    _check_inputs(vdir)
    scans = _scans(vdir)
    fixes = _fixes(vdir)
    rows = _repair_rows(vdir)
    grade = _scorecard(vdir)
    open_fixes = [f for f in fixes or [] if (f.get("status") or "open") != "held"]

    last = scans[-1][1] if scans else None
    codes: dict[str, list[str] | None] = _codes_known(last) if last else dict.fromkeys(KINDS)
    partial = _partial(last)
    clear = None
    if last:
        try:
            clear = clear_check.verdict(last, clear_check.previous_scan(scans[-1][0]))
        except (ValueError, KeyError, TypeError, AttributeError) as ex:
            raise _bad(scans[-1][0], f"the clear check can't read it ({type(ex).__name__})") from None
    try:
        tr = trend.build(vdir, warn=lambda s: None)
    except (ValueError, KeyError, TypeError, AttributeError, csv.Error) as ex:
        raise DataError(
            "unreadable_file",
            f"{vdir}: a scan, log, history.csv or scorecard.json can't be read for the trends ({type(ex).__name__}).",
            "Run `autodiag trend --vehicle <name>` to see which file, fix or move it, then run the report again.",
        ) from None

    # status line
    if last is None:
        status = "**Status:** never scanned: codes, check engine light and readiness unknown. Run `autodiag scan`."
    else:
        bits = [
            _codes_phrase(codes, partial),
            f"check engine light {_light(last)}",
            f"clear check {CLEAR_WORDS.get(clear['verdict'], clear['verdict'])}" if clear else "clear check unknown",
            f"{len(open_fixes)} open repair{'s' if len(open_fixes) != 1 else ''}",
            _grade_phrase(grade),
        ]
        status = f"**Status:** {'; '.join(bits)}. Last scan {last.get('file')} ({last.get('taken_at') or 'no date'})."

    out = [HEADER, f"# Car file: {vdir.name}", "", status, ""]
    planned = plans.summary_lines(vdir, age=False)
    if planned:
        out += [f"**Next:** {' '.join(planned)}", ""]

    out += ["## Open codes", ""]
    if last is None:
        out.append("Unknown: no scan saved yet. Run `autodiag scan` with the key on.")
    else:
        out += [f"From {last.get('file')}:", ""]
        out += [_code_line(k, codes[k], partial) for k in KINDS]
        out += _older_codes(scans, codes)
        out += _module_codes(last)
    out.append("")

    out += ["## Last scan", ""]
    if last is None:
        out.append("Unknown: no scan saved yet.")
    else:
        vin6 = last.get("vin_last6")
        nr = [s for s in ("mode09", "codes", "readiness", "pids", "freeze_frame", "mode06", "all_values")]
        nr = [s for s in nr if s in not_read(last)]
        out += [
            f"- Scan: {last.get('file')} ({last.get('taken_at') or 'no date'})",
            f"- VIN ending: {vin6}" if vin6 else "- VIN: not read",
        ]
        if nr:
            out.append(f"- The scan stopped before it read: {', '.join(nr)}. Those parts are unknown, not empty.")
        bv = last.get("battery_v")
        out += [
            f"- Check engine light: {_light(last)}",
            f"- Readiness: {_readiness(last)}",
            f"- Since codes were cleared: {_since_clear(last)}",
            f"- Battery at the port: {bv} V" if bv is not None else "- Battery at the port: not read",
        ]
        if clear:
            word = CLEAR_WORDS.get(clear["verdict"], clear["verdict"])
            out.append(f"- Clear check: {word}. {clear['text']['owner']}")
    out.append("")

    out += ["## Open repair items", ""]
    if fixes is None:
        out.append("- No repair tracked with `autodiag fix-check`.")
    elif not open_fixes:
        out.append(f"- No open repair: all {len(fixes)} tracked with `autodiag fix-check` held.")
    else:
        out += [_fix_line(f) for f in open_fixes]
    if rows is None:
        out.append("- No repair log (repair-log.csv) yet.")
    else:
        recent = rows[::-1][:RECENT_LOG_ROWS]
        out += ["", f"Repair log, newest first ({len(recent)} of {len(rows)}):", ""]
        out += [_row_line(r) for r in recent] or ["- (empty)"]
    out.append("")

    out += ["## Mode 06", ""]
    tests = []
    if last is None:
        out.append("Unknown: no scan saved yet.")
    elif "mode06" in not_read(last):
        out.append(f"Not read: {last.get('file')} stopped before Mode 06. Results unknown.")
    else:
        tests = mode06_tests(last)
        class2 = class2_mode06_lines(last, last.get("file"))
        out += class2
        if not tests and not class2:
            out.append(f"{last.get('file')} has no Mode 06 results.")
        elif tests:
            n = {s: sum(1 for t in tests if t.get("status") == s) for s in ("PASS", "FAIL", "NOT RUN")}
            out.append(
                f"{last.get('file')}: {len(tests)} test{'s' if len(tests) != 1 else ''}: {n['PASS']} pass, "
                f"{n['FAIL']} fail, {n['NOT RUN']} not run."
            )
            fails = [t for t in tests if t.get("status") == "FAIL"]
            if fails:
                out.append("")
            for t in fails:
                u = f" {t['units']}" if t.get("units") else ""
                mid = f"MID 0x{t['mid']:02X}" if isinstance(t.get("mid"), int) else "MID ?"
                out.append(
                    f"- FAIL {t.get('mid_name') or '?'} ({mid}): {trend.fmt(t.get('value'))}{u}, "
                    f"limits {trend.fmt(t.get('min'))} to {trend.fmt(t.get('max'))}"
                )
    out.append("")

    out += ["## Trends", ""]
    src = tr["sources"]
    out += [f"From {len(src['scans'])} scan dates and {len(src['logs'])} logs.", ""]
    for f in src.get("not_read") or []:
        out.append(f"- Skipped {f}: it didn't read Mode 06, so its readings are missing, not unchanged.")
    shown = [m for m in tr["measures"] if m["flag"] or m["change"]["verdict"] == "moving"]
    trended = [m for m in tr["measures"] if m["change"]["verdict"] != "one reading"]
    for m in shown:
        u = m["units"] if m["kind"] == "log" else None
        c = m["change"]
        first, latest = trend.fmt(c["first"], u), trend.fmt(c["latest"], u)
        if m["flag_reason"] == "overall":
            text = f"worse, {first} to {latest}"
        elif m["flag_reason"] == "last_step":
            text = f"worse since the reading before, now {latest} ({first} at first)"
        elif m["flag_reason"] == "scan_fail":
            text = f"failing on the latest scan, {latest} ({trend.limit_text(m)})"
        else:
            text = f"moving toward its limit, {first} to {latest} (still in the safe half)"
        out.append(f"- {trend.label(m)}: {text}")
    if not tr["measures"]:
        out.append("No readings to trend yet.")
    elif not trended:
        out.append("One reading per measure so far: no trend yet.")
    elif not shown:
        out.append(
            f"Nothing worse, failing or moving toward its limit in the {len(trended)} measures with two or more dates."
        )
    out.append("")

    out += ["## Purchase grade", ""]
    if grade is None:
        out.append("No purchase scorecard for this car.")
    elif not grade["graded"]:
        out.append("Not graded yet: run `autodiag scorecard grade <car>`.")
    else:
        line = f"Grade {grade['letter'] or 'none (no price)'}: {grade['label'] or 'no label'}"
        line += " (provisional)." if grade["provisional"] else "."
        if grade["computed_at"]:
            line += f" Saved {grade['computed_at']}."
        out.append(line)
        if grade["out_of_date"]:
            out.append(
                "- Saved grade, checks have changed since: it may be out of date. Run `autodiag scorecard grade <car>`."
            )
        if grade["red_flags"]:
            out.append(f"- Red flags: {', '.join(grade['red_flags'])}")
        if grade["dealbreakers"]:
            out.append(f"- Dealbreakers: {', '.join(grade['dealbreakers'])}")
        if grade["cant_judge"]:
            out.append(f"- Can't judge yet: {', '.join(grade['cant_judge'])}")
    if grade is not None:
        c = grade["counts"]
        out.append(
            f"- Checks now: {c['pass']} pass, {c['warn']} warn, {c['fail']} fail, {c['pending']} pending, {c['na']} n/a"
        )
        if grade["pending"]:
            high = f" (high: {', '.join(grade['pending_high'])})" if grade["pending_high"] else ""
            out.append(f"- {grade['pending']} checks still pending{high}: the grade is not final.")

    return {
        "text": "\n".join(out).rstrip("\n") + "\n",
        "status": status,
        "codes": codes,
        "last_scan": last.get("file") if last else None,
        "open_repairs": [{"id": f.get("id"), "status": f.get("status") or "open"} for f in open_fixes],
        "purchase_grade": grade,
    }
