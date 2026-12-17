"""Scorecard rows from a make profile's known weak spots (ticket 39: GMT800 trucks), filled by `scorecard fill-obd`.

The data lives with the make (makes/<make>.py: PATTERNS, RECALL_YEARS); this file only matches it against a scan
record. Codes are looked for in the engine codes (Mode 03 / 07 / 0A) and in every module's codes from
`scan --modules` (module_codes). Per pattern:
- fail: a matching code is stored, permanent or failing now
- warn: a matching code is pending only (or any other status)
- pass: no matching code, the engine codes were read and at least one of the pattern's modules gave a code list
- pending: no matching code, but the codes that would show it couldn't be read (unknown, never "none")

Two information rows (status na, never graded) carry what a Class 2 read found but can't judge yet: the named
module reads (raw values, labelled with their source) and the raw GM Mode 06 records. Text reads (VIN pieces) are
not copied into the scorecard.
"""

from __future__ import annotations

import importlib

PATTERN_SEVERITY = {"drivetrain": "high", "engine": "medium", "emissions": "low"}
PATTERN_MODULES = {  # which module's code list must have been read for a "pass"
    "gm_trans_4l60e": ("PCM",),
    "gm_abs_wheel_speed": ("EBCM", "EBCM-29"),
    "gm_transfer_case": ("EBCM", "EBCM-29", "BCM", "PCM"),  # the transfer case module's address is unknown
    "gm_knock": ("PCM",),
    "gm_evap": ("PCM",),
}


def _make_module(make):
    from autodiag import makes

    for name in makes.MAKES:
        mod = importlib.import_module(f"autodiag.makes.{name}")
        if mod.PROFILE.make == make:
            return mod
    return None


def _codes(rec):
    """{code: set of how it was seen} from the engine and module code lists; (engine read, {module: readable})."""
    seen = {}
    codes = rec.get("codes") or {}
    undec = set(rec.get("dtc_undecoded") or [])
    for kind in ("stored", "pending", "permanent"):
        for c in codes.get(kind) or []:
            seen.setdefault(c, set()).add(kind)
    engine_read = not ({"03", "07"} & undec) and "codes" not in (rec.get("not_read") or [])
    mods = {}
    mc = rec.get("module_codes") or {}
    for name, m in (mc.get("modules") or {}).items():
        mods[name] = m.get("result") in ("codes", "no_codes")
        for c in m.get("codes") or []:
            how = seen.setdefault(c.get("dtc") or c.get("code"), set())
            how.add(f"{name} " + ("stored" if c.get("stored") else "pending" if c.get("pending") else "seen"))
            if c.get("failing_now"):
                how.add(f"{name} failing now")
    return seen, engine_read, mods


def rows(rec, make, year=None):
    """[check dict] for this make's patterns and info rows, from one scan record; [] when the make has none."""
    mod = _make_module(make)
    if mod is None or not getattr(mod, "PATTERNS", ()):
        return []
    seen, engine_read, mods = _codes(rec)
    out = []
    for pid, group, label, codes, note, source in mod.PATTERNS:
        hit = {c: sorted(seen[c]) for c in codes if c in seen}
        ch = {"id": pid, "group": group, "label": label, "source": "obd", "dealbreaker": False}
        ch["severity"] = PATTERN_SEVERITY.get(group, "medium")
        recall = ""
        lo, hi = getattr(mod, "RECALL_YEARS", (None, None))
        if pid.endswith("abs_wheel_speed") and year is not None and lo is not None and lo <= int(year) <= hi:
            recall = " Check NHTSA recall 05V-379 (2000-2002 Suburban and Tahoe ABS) for this VIN."
        if hit:
            hows = " ".join(sorted({h for v in hit.values() for h in v}))
            hard = any(w in hows for w in ("stored", "permanent", "failing now"))
            status = "fail" if hard else "warn"
            value = ", ".join(hit)
            detail = "; ".join(f"{c}: {', '.join(v)}" for c, v in hit.items()) + f". {note}.{recall} Source: {source}"
        elif engine_read and any(mods.get(m) for m in PATTERN_MODULES.get(pid, ())):
            status, value, detail = "pass", "no codes", f"None of {', '.join(codes)} seen.{recall}"
        else:
            status, value = "pending", None
            detail = f"Not read: the codes that would show {', '.join(codes)} couldn't be read. Re-scan with --modules"
        out.append({**ch, "status": status, "value": value, "detail": detail})
    out += info_rows(rec)
    return out


def info_rows(rec):
    """The na rows: named module reads and raw Class 2 Mode 06, when the scan has them."""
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
                "detail": "; ".join(
                    f"{r['name']}: {r['value'] if r.get('status') == 'ok' else r['status']}" for r in reads
                )
                + ". Raw values, labelled reported until a real truck confirms them",
            }
        )
    m6 = rec.get("mode06_class2")
    if m6:
        recs = m6.get("records") or []
        out.append(
            {
                "id": "mode06_class2",
                "group": "emissions",
                "label": "GM Class 2 Mode 06 (not graded)",
                "source": "obd",
                "severity": "low",
                "dealbreaker": False,
                "status": "na",
                "value": f"{len(recs)} records",
                "detail": "Raw only, GM scaling not decoded yet: "
                + (
                    "; ".join(
                        f"{r['monitor']} CID {r['cid']} test {r['value_raw']} limit {r['limit_raw']}" for r in recs[:8]
                    )
                    or "no records"
                )
                + (f" (+{len(recs) - 8} more)" if len(recs) > 8 else ""),
            }
        )
    return out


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
    year = (sc.get("vehicle") or {}).get("year")
    try:
        year = int(year) if year is not None else None
    except (TypeError, ValueError):
        year = None
    new = rows(rec, make, year)
    checks = sc.setdefault("checks", [])
    for row in new:
        old = next((c for c in checks if c.get("id") == row["id"]), None)
        if old is None:
            checks.append(row)
        else:
            old.update({k: v for k, v in row.items()})
    return new
