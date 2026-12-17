"""Mode $06 on GM Class 2 (SAE J1850 VPW) trucks, read raw (ticket 39 item 4).

On a non-CAN car Mode 06 is not the CAN service the scan reads elsewhere (MIDs, unit and scaling IDs), so the scan
used to skip it. GM's free definitions document says which test ID (TID) belongs to which monitor and lists each
component ID (CID) with its limit type and range: "Mode $06 data definitions for GM vehicles using J1850/Class2
diagnostic data link", rev3, 16 pages, https://gsi.ext.gm.com/gmspo/mode6/ (the Class 2 PDF linked there).

What this reads: `06 <TID>` for each TID the document lists, through the generic guard (Mode 06 is a read-only
OBD mode, functional header, no module link). Every reply frame `46 <TID> <CID> <2 bytes> <2 bytes>` becomes one
record with the TID's monitor name from the document and both 2-byte numbers as raw hex. Not decoded yet, on
purpose: the per-CID scaling and signedness (the document gives them as decimal and hex ranges per row, some rows
signed by its footnote 1) and the limit type (the document gives it per row; it does not follow one bit of the CID).
So no record is judged pass or fail here; the raw numbers are kept so a later change can decode them from the
document without a new scan.
"""

from __future__ import annotations

from autodiag import scan_data as sd

SOURCE = (
    "GM, Mode $06 data definitions for GM vehicles using J1850/Class2 diagnostic data link, rev3 "
    "(https://gsi.ext.gm.com/gmspo/mode6/)"
)
# TID -> monitor, from the section headings of the GM document above.
TIDS = {
    0x02: "EVAP monitor 1 (.040 in leak)",
    0x03: "Secondary air injection (AIR)",
    0x04: "Catalyst, steady state",
    0x05: "Oxygen sensors",
    0x06: "Oxygen sensors",
    0x07: "EGR",
    0x0A: "EVAP monitor 2 (.020 in leak)",
    0x0C: "Catalyst efficiency",
    0x0E: "Catalyst efficiency",
    0x16: "Catalyst efficiency",
}
RECORD_LEN = 7  # 46 TID CID value(2) limit(2)


def applies(vehicle_dir, vin=None):
    """True only when this car's make profile is GM Class 2 (profile.md make, else the VIN's WMI). Other makes on
    J1850 VPW (Chrysler, for one) have their own test IDs: GM's names would be wrong there, so they get no read."""
    from autodiag import makes

    profile, _ = makes.for_vehicle(vehicle_dir)
    if profile is None and not makes.vehicle_make(vehicle_dir) and vin:
        profile = makes.select(vin=vin)
    return profile is not None and profile.make == "GM" and profile.class2


def records(tid, lines):
    """Reply lines (headers on) to `06 <tid>` -> [record dicts], every ECU's frames in arrival order. A frame that
    isn't 46 <tid> plus exactly 5 bytes is skipped (counted in `skipped`)."""
    out, skipped = [], 0
    for hdr, msgs in sd.ecu_messages(lines).items():
        for m in msgs:
            if m[:2] != [0x46, tid]:
                continue
            if len(m) != RECORD_LEN:
                skipped += 1
                continue
            out.append(
                {
                    "ecu": sd.ecu_name(hdr),
                    "tid": f"{tid:02X}",
                    "cid": f"{m[2]:02X}",
                    "monitor": TIDS.get(tid, f"TID {tid:02X}"),
                    "value_raw": f"{m[3]:02X}{m[4]:02X}",
                    "limit_raw": f"{m[5]:02X}{m[6]:02X}",
                }
            )
    return out, skipped


def read(cmd):
    """cmd(request) -> reply lines (headers on). Asks every TID in TIDS -> the scan's `mode06_class2` block."""
    res = {"source": SOURCE, "decoded": False, "records": [], "raw": {}, "skipped": 0, "answered": []}
    for tid in TIDS:
        req = f"06{tid:02X}"
        lines = cmd(req)
        res["raw"][req] = list(lines)
        recs, skipped = records(tid, lines)
        res["records"] += recs
        res["skipped"] += skipped
        if recs:
            res["answered"].append(f"{tid:02X}")
    return res


def markdown(res):
    """Lines for the scan's Mode 06 section. No "val=" here: the scorecard's Mode 06 parser reads only CAN rows."""
    recs = res.get("records") or []
    out = [f"  GM Class 2 Mode 06, read raw ({len(recs)} records); scaling and pass/fail not decoded yet. {SOURCE}."]
    for r in recs:
        out.append(
            f"  {r['monitor'][:34]:34s} TID {r['tid']} CID {r['cid']}: test {r['value_raw']}, limit {r['limit_raw']}"
        )
    if not recs:
        out.append("  No ECU answered a Class 2 Mode 06 test ID.")
    if res.get("skipped"):
        out.append(f"  {res['skipped']} reply frames were not 7 bytes and were skipped (see raw replies).")
    return out
