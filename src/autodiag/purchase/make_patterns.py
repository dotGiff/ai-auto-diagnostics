"""Scorecard rows from a make profile's known weak spots (ticket 39: GMT800 trucks), filled by `scorecard fill-obd`.

The data lives with the make (makes/<make>.py: PATTERNS, RECALL_YEARS); this file only matches it against a scan
record. Codes are looked for in the engine codes (Mode 03 / 07 / 0A) and in every module's codes from
`scan --modules` (module_codes). Per pattern:
- fail: a matching code is stored, permanent or failing now
- warn: a matching code is pending only (or any other status)
- pass: no matching code, the engine codes were read and at least one of the pattern's modules gave a code list
- pending: no matching code, but the codes that would show it couldn't be read (unknown, never "none")
A module list that may be incomplete (module_codes result "incomplete") counts for the codes it has, never for a pass:
the row says so, and it never replaces a worse earlier result.

Two more rows carry what a Class 2 read found: the named module reads (with their unit, or raw, never graded) and GM's
Class 2 Mode 06, graded only where class2_mode06 gives a verdict. Text reads (VIN pieces) are not copied into the
scorecard.
"""

from __future__ import annotations

import importlib
import re

from autodiag import class2_mode06
from autodiag import scan_data as sd

MAYBE_MORE_NOTE = "has a module code list that may be incomplete"  # scan_note words, read by scorecard

PATTERN_SEVERITY = {"drivetrain": "high", "engine": "medium", "emissions": "low"}


def _make_module(make):
    from autodiag import makes

    for name in makes.MAKES:
        mod = importlib.import_module(f"autodiag.makes.{name}")
        if mod.PROFILE.make == make:
            return mod
    return None


def _codes(rec):
    """{code: set of how it was seen} from the engine and module code lists; engine read; {module: a full list was
    read}; the modules whose list may be incomplete."""
    seen = {}
    codes = rec.get("codes") or {}
    undec = set(rec.get("dtc_undecoded") or [])
    for kind in ("stored", "pending", "permanent"):
        for c in codes.get(kind) or []:
            seen.setdefault(c, set()).add(kind)
    engine_read = "codes" in rec and not ({"03", "07"} & undec) and "codes" not in (rec.get("not_read") or [])
    mods, short = {}, []
    mc = rec.get("module_codes") or {}
    for name, m in (mc.get("modules") or {}).items():
        mods[name] = m.get("result") in ("codes", "no_codes")
        if m.get("result") == "incomplete":
            short.append(name)
        for c in m.get("codes") or []:
            how = seen.setdefault(c.get("dtc") or c.get("code"), set())
            how.add(f"{name} " + ("stored" if c.get("stored") else "pending" if c.get("pending") else "seen"))
            if c.get("failing_now"):
                how.add(f"{name} failing now")
    return seen, engine_read, mods, short


def _maybe(names):
    """'<module>'s code list may be incomplete. ' for each module named, '' for none."""
    return "".join(f"{n}'s code list may be incomplete. " for n in names)


def _note(note, codes):
    """The pattern's note for the codes seen: one text, or a table by code with "" for the codes it doesn't name."""
    if isinstance(note, str):
        return note
    return ". ".join(dict.fromkeys(note.get(c, note[""]) for c in codes))


def rows(rec, make, year=None):
    """[check dict] for this make's patterns and info rows, from one scan record; [] when the make has none. A row
    whose modules' code lists may be incomplete has "incomplete" true, and its detail names them."""
    mod = _make_module(make)
    if mod is None or not getattr(mod, "PATTERNS", ()):
        return []
    seen, engine_read, mods, short = _codes(rec)
    modules = getattr(mod, "PATTERN_MODULES", {})
    recalls = getattr(mod, "RECALLS", ())
    out = []
    for pid, group, label, codes, note, source in mod.PATTERNS:
        hit = {c: sorted(seen[c]) for c in codes if c in seen}
        ch = {"id": pid, "group": group, "label": label, "source": "obd", "dealbreaker": False}
        ch["severity"] = PATTERN_SEVERITY.get(group, "medium")
        recall = "".join(
            f" {text}" for rid, lo, hi, text in recalls if rid == pid and year is not None and lo <= year <= hi
        )
        hows = {h for v in hit.values() for h in v}
        part = [m for m in short if m in modules.get(pid, ()) or any(h.startswith(f"{m} ") for h in hows)]
        maybe = _maybe(part)
        all_p = all(c.startswith("P") for c in codes)
        read = not part and (all_p or any(mods.get(m) for m in modules.get(pid, ())))
        if hit:
            hard = any(w in " ".join(hows) for w in ("stored", "permanent", "failing now"))
            status = "fail" if hard else "warn"
            value = ", ".join(hit)
            detail = (
                "; ".join(f"{c}: {', '.join(v)}" for c, v in hit.items())
                + f". {maybe}{_note(note, hit)}.{recall} Source: {source}"
            )
        elif engine_read and read:
            status, value, detail = "pass", "no codes", f"None of {', '.join(codes)} seen.{recall}"
        else:
            status, value = "pending", None
            if part and engine_read:
                detail = f"{maybe}None of {', '.join(codes)} seen, but one could be missing. Re-scan with --modules"
            elif not engine_read or all_p:
                detail = f"Not read: the codes that would show {', '.join(codes)} couldn't be read. Re-scan"
                detail += "" if all_p else " with --modules"
            elif not modules.get(pid):
                detail = (
                    f"Not read yet: the module that would show {', '.join(codes)} has no known address "
                    "(the Class 2 probe, ticket 40, finds it)"
                )
            else:
                detail = (
                    f"Not read: the codes that would show {', '.join(codes)} couldn't be read. Re-scan with --modules"
                )
        row = {**ch, "status": status, "value": value, "detail": detail}
        out.append({**row, "incomplete": True} if part else row)
    out += info_rows(rec)
    return out


RAW_NOTE = ". Raw values are in hex: what those numbers mean is not confirmed"


def read_value(r):
    """One module read for the scorecard: a scaled value with its unit, raw bytes marked raw, or why there is none."""
    if r.get("status") != "ok":
        return r["status"]
    if r.get("unit") == "raw":
        return f"{r['value']} raw"
    return f"{sd.number(r['value'])} {r.get('unit') or ''}".rstrip()


def info_rows(rec):
    """Named module reads (never graded) and Class 2 Mode 06, when the scan has them. Mode 06 fails on any failed
    test, passes only when every record passed and no reply was lost, and is na otherwise: a raw or not-run record
    is never a pass."""
    out = []
    reads = [r for r in ((rec.get("module_codes") or {}).get("reads") or []) if r.get("unit") != "text"]
    if reads:
        ok = [r for r in reads if r.get("status") == "ok"]
        out.append(
            {
                "id": "module_reads",
                "group": "obd",
                "label": "Module reads (not graded)",
                "source": "obd",
                "severity": "low",
                "dealbreaker": False,
                "status": "na",
                "value": f"{len(ok)} of {len(reads)} answered",
                "detail": "; ".join(f"{r['name']}: {read_value(r)}" for r in reads)
                + (RAW_NOTE if any(r.get("unit") == "raw" for r in ok) else ""),
            }
        )
    m6 = rec.get("mode06_class2")
    if m6:
        recs = class2_mode06.results(rec)
        fails = [r for r in recs if r["status"] == "FAIL"]
        clean = recs and not class2_mode06.lost(rec) and all(r["status"] == "PASS" for r in recs)
        status = "fail" if fails else "pass" if clean else "na"
        shown = sorted(recs, key=lambda r: (r["status"] != "FAIL", r["status"] is None))[: max(8, len(fails))]
        out.append(
            {
                "id": "mode06_class2",
                "group": "emissions",
                "label": "GM Class 2 Mode 06" + (" (not graded)" if status == "na" else ""),
                "source": "obd",
                "severity": "medium" if fails else "low",
                "dealbreaker": False,
                "status": status,
                "value": class2_mode06.summary(rec) if recs or class2_mode06.lost(rec) else "no records",
                "detail": "Pass or fail only where GM's own document settles it: "
                + (
                    "; ".join(
                        f"{'FAIL ' if r['status'] == 'FAIL' else ''}{class2_mode06.label(r)}: "
                        f"{class2_mode06.reading(r)}{' (not run)' if r['status'] == 'NOT RUN' else ''}"
                        for r in shown
                    )
                    or "no records"
                )
                + (f" (+{len(recs) - len(shown)} more)" if len(recs) > len(shown) else ""),
                "fails": sorted({f"TID {r['tid']} CID {r['cid']}" for r in fails}),
            }
        )
    return out


def _unread_fails(old, rec):
    """Class 2 Mode 06 tests that failed in the earlier row and that this scan has no result for."""
    read = {f"TID {r['tid']} CID {r['cid']}" for r in class2_mode06.results(rec) if r["status"]}
    return [t for t in old.get("fails") or [] if t not in read]


def _how(row, code):
    """How a row's detail says a code was seen ("<module> stored"), without the earlier-scan words."""
    m = re.search(rf"\b{code}: ([^.;]*)", row.get("detail") or "")
    return m[1].split(" in an earlier scan")[0] if m else "seen"


def _keep_codes(old, row):
    """A row with codes from a list that may be incomplete, plus what the earlier row had and this one doesn't (its
    codes, a worse status): that list can't prove they are gone."""
    now = row["value"].split(", ")
    had = re.findall(r"\b[PCBU][0-9A-F]{4}\b", str(old.get("value") or ""))
    gone = [c for c in had if c not in now]
    fell = old["status"] == "fail" and row["status"] == "warn"
    said = [f"{c}: {_how(old, c)} in an earlier scan" for c in (had if fell else gone) if _how(old, c) != _how(row, c)]
    if not said and not fell:
        return row
    detail = "; ".join(said) + ". " if said else "Failed in an earlier scan. "
    return {
        **row,
        "status": old["status"] if fell else row["status"],
        "value": ", ".join(now + gone),
        "detail": detail + row["detail"],
    }


def apply(sc, rec):
    """Put this scan's pattern and info rows into the scorecard's checks (replacing earlier ones by id). The make
    comes from the module read, else the scorecard's make or the scan's VIN. Patterns are tied to one bus: a
    Class 2 make's rows only come from a J1850 VPW scan (a later CAN truck of the same make has other weak spots).
    Without a module read the rows still come from the engine codes, pending where those can't show them."""
    from autodiag import makes

    rec = rec or {}
    mc = rec.get("module_codes") or {}
    make = mc.get("make") if mc.get("read") else None
    if not make:
        prof = makes.select(make=(sc.get("vehicle") or {}).get("make")) or makes.select(vin=rec.get("vin"))
        make = prof.make if prof else None
    prof = makes.select(make=make) if make else None
    if prof is None:
        return []
    if prof.class2 and not mc.get("class2") and "J1850 VPW" not in (rec.get("protocol") or "").upper():
        return []
    vin = (sc.get("vehicle") or {}).get("vin") or rec.get("vin") or ""
    if prof.wmis and vin[:3].upper() not in prof.wmis:  # make name alone: could be a car, not one of the trucks
        return []
    year = (sc.get("vehicle") or {}).get("year")
    try:
        year = int(year) if year is not None else None
    except (TypeError, ValueError):
        year = None
    new = rows(rec, make, year)
    checks = sc.setdefault("checks", [])
    partial = _codes(rec)[3]
    for row in new:
        old = next((c for c in checks if c.get("id") == row["id"]), None)
        if old and row["id"] not in ("module_reads", "mode06_class2") and not row.get("incomplete"):
            # a module that showed one of the old codes, any module: its list has to be full to clear them
            said = old.get("detail") or ""
            if was := [m for m in partial if re.search(rf"\b{re.escape(m)} (stored|pending|seen|failing now)\b", said)]:
                row = {**row, "incomplete": True, "detail": _maybe(was) + row["detail"]}
        short = row.get("incomplete")
        if old is None:
            checks.append(row)
        elif short and (
            (row["status"] == "pass" and old.get("status") in ("warn", "fail"))
            or (row["status"] == "pending" and old.get("status") not in (None, "pending"))
        ):
            old["scan_note"] = f"{rec.get('file') or 'this scan'} {MAYBE_MORE_NOTE}; kept previous result"
        elif short and row["status"] in ("warn", "fail") and old.get("status") in ("warn", "fail"):
            old.update(_keep_codes(old, row))
            old.pop("scan_note", None)
        elif row["status"] == "pending" and old.get("status") not in (None, "pending"):
            old["scan_note"] = f"{rec.get('file') or 'this scan'} couldn't read these codes; kept previous result"
        elif row["id"] == "mode06_class2" and old.get("status") in ("pass", "fail") and not class2_mode06.results(rec):
            old["scan_note"] = f"{rec.get('file') or 'this scan'} got no usable Mode 06 answer; kept previous result"
        elif row["id"] == "mode06_class2" and (unread := _unread_fails(old, rec)):
            tests = f"{rec.get('file') or 'this scan'} got no result for {', '.join(unread)}, which failed before"
            if row["status"] == "fail":  # new fails to show: the earlier ones stay on the list until re-read
                old.update({**row, "fails": sorted({*row["fails"], *unread}), "detail": f"{row['detail']}. {tests}"})
                old.pop("scan_note", None)
            else:
                old["scan_note"] = f"{tests}; kept previous result"
        else:
            old.pop("incomplete", None)
            old.update(row)
            old.pop("scan_note", None)
    return new
