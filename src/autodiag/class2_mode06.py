"""Mode $06 on GM Class 2 (SAE J1850 VPW) trucks: read raw (ticket 39 item 4), graded where GM's document settles it
(ticket 42 item 2).

On a non-CAN car Mode 06 is not the CAN service the scan reads elsewhere (MIDs, unit and scaling IDs). GM's free
definitions document lists each test ID (TID) and component ID (CID) with its limit type, decimal range and hex
range: "Mode $06 data definitions for GM vehicles using J1850/Class2 diagnostic data link", rev3, 16 pages,
https://gsi.ext.gm.com/gmspo/mode6/ (the Class 2 PDF linked there). It names no model years or engines beyond "GM
vehicles using J1850/Class2"; its footnotes name the exceptions.

What this reads: `06 <TID>` for each TID the document lists, through the generic guard (Mode 06 is a read-only
OBD mode, functional header, no module link). Every reply frame `46 <TID> <CID> <2 bytes> <2 bytes>` becomes one
record. The two raw numbers are always kept, so a scan can be graded again later without the car.

A record gets a pass or fail only when its row is in GRADED. A row is there only when all of these hold:
- the document gives it one limit type, and that type agrees with bit 7 of the CID (clear = maximum, set = minimum:
  how the document's own "0-High" and "1-Low" read). Some CIDs are listed with both types, or as a minimum with the
  bit clear, and there the reply doesn't show which one applies;
- it is a measurement with a limit, not a set threshold, a status, or a "pass test" (missing one of those may only
  mean a later test decides);
- no footnote changes its meaning for some vehicles;
- its scale is not in doubt.
Every other row stays raw with a "not decoded" note (UNGRADED has the reasons).
"""

from __future__ import annotations

from typing import NamedTuple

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
    0x06: "Oxygen sensor heater, time to activity",
    0x07: "EGR",
    0x0A: "EVAP monitor 2 (.020 in leak)",
    0x0C: "Catalyst efficiency",
    0x0E: "Oxygen sensor heater current",
    0x16: "Oxygen sensor heater resistance",
}
RECORD_LEN = 7  # 46 TID CID value(2) limit(2)


class Row(NamedTuple):
    """One graded row of GM's document: how its two raw numbers read, and which side of the limit passes."""

    name: str
    limit: str  # "max" = at or below the limit passes, "min" = above it passes
    low: float  # the number the lowest raw count stands for
    high: float  # the number the highest raw count stands for
    unit: str
    page: int
    signed: bool = False  # raw is two's complement (8000 lowest, 7FFF highest; footnote 1, page 12)
    top: int = 0xFFFF  # highest raw count the document lists


VACUUM = (-3276.8, 3276.7, "inH2O")
INDEX = (-3276.8, 3276.7, "index-seconds")
DECAY = (-32.768, 32.767, "inH2O/s")
SLOPE = (-12800, 12799.609375, "% slope error")  # 0.390625 a step; the document rounds the top to 12799.6
TENTHS = (0, 6553.5, "s")
KPA = (-32.768, 32.767, "kPa")
CAT_MV = (-555, 554.9831, "mV")
CAT_S = (-32.768, 32.767, "s")
CAT_RATIO = (0, 1.999, "ratio")
O2_MV = (0, 2048, "mV")
SWITCH_MS = (0, 1024, "ms")
PERIOD_MS = (0, 2048, "ms")
AIRFLOW = (0, 255.996, "g/cyl")
EGR_KPA = (0, 32767.5, "kPa")
EGR_DIFF = (-45, 44.99863, "kPa")
INCHES = (0, 6.5535, "in")
LITERS = (0, 65.535, "L")
AMPS = (0, 5, "A")
OHMS = (-32.768, 32.767, "ohm")


def _count(unit):
    return (0, 65535, unit)


# (TID, CID) -> Row. The page is the page of GM's document that lists it; names are ours.
GRADED = {
    (0x02, 0x12): Row("small leak decay rate", "max", *DECAY, 1, signed=True),
    (0x02, 0x20): Row("weak vacuum", "max", *INDEX, 1, signed=True),
    (0x02, 0x21): Row("purge leak, time", "max", *TENTHS, 1),
    (0x02, 0x26): Row("too much vacuum", "max", *VACUUM, 1, signed=True),
    # 52, 60, 66 and 71 print 0000 - FFFF with no footnote 1: an offset. So does 31, but see UNGRADED.
    (0x02, 0x36): Row("too much vacuum, time", "max", *TENTHS, 1),
    (0x02, 0x52): Row("small leak decay rate", "max", *DECAY, 1),
    (0x02, 0x60): Row("weak vacuum", "max", *INDEX, 1),
    (0x02, 0x62): Row(".020 in natural vacuum error", "max", *SLOPE, 1),
    (0x02, 0x66): Row("too much vacuum", "max", *VACUUM, 1),
    (0x02, 0x71): Row("purge leak, vacuum", "max", *VACUUM, 1),
    (0x02, 0x72): Row(".040 in natural vacuum error", "max", *SLOPE, 1),
    (0x03, 0x01): Row("bank 1", "max", *_count("counts"), 1),
    (0x03, 0x02): Row("bank 2", "max", *_count("counts"), 1),
    (0x03, 0x05): Row("pump off pressure error, bank 1", "max", *KPA, 2),
    (0x03, 0x15): Row("pump off pressure error, bank 2", "max", *KPA, 2),
    (0x03, 0x83): Row("pump on pressure error, bank 1", "min", *KPA, 2),
    (0x03, 0x84): Row("valve shut pressure error, bank 1", "min", *KPA, 2),
    (0x03, 0x93): Row("pump on pressure error, bank 2", "min", *KPA, 2),
    (0x03, 0x94): Row("valve shut pressure error, bank 2", "min", *KPA, 2),
    (0x03, 0x96): Row("pressure difference between banks", "min", *KPA, 2),
    (0x04, 0x20): Row("bank 1", "max", *CAT_MV, 2, signed=True),
    (0x04, 0x30): Row("bank 2", "max", *CAT_MV, 2, signed=True),
    (0x04, 0x60): Row("bank 1", "max", *CAT_MV, 2),
    (0x04, 0x70): Row("bank 2", "max", *CAT_MV, 3),
    (0x05, 0x0C): Row("lean test, bank 1 sensor 2", "max", *O2_MV, 3),
    (0x05, 0x15): Row("rich to lean half period, bank 1 sensor 1", "max", *PERIOD_MS, 4),
    (0x05, 0x16): Row("lean to rich half period, bank 1 sensor 1", "max", *PERIOD_MS, 4),
    (0x05, 0x17): Row("both half periods, bank 1 sensor 1", "max", *PERIOD_MS, 4),
    (0x05, 0x1A): Row("open circuit, bank 1 sensor 3", "max", *_count("samples"), 4),
    (0x05, 0x1C): Row("lean test, bank 1 sensor 3", "max", *O2_MV, 4),
    (0x05, 0x4A): Row("open circuit, bank 2 sensor 2", "max", *_count("samples"), 4),
    (0x05, 0x4C): Row("lean test, bank 2 sensor 2", "max", *O2_MV, 5),
    (0x05, 0x55): Row("rich to lean half period, bank 2 sensor 1", "max", *PERIOD_MS, 5),
    (0x05, 0x56): Row("lean to rich half period, bank 2 sensor 1", "max", *PERIOD_MS, 5),
    (0x05, 0x57): Row("both half periods, bank 2 sensor 1", "max", *PERIOD_MS, 5),
    (0x05, 0x5A): Row("open circuit, bank 2 sensor 3", "max", *_count("samples"), 5),
    (0x05, 0x85): Row("rich to lean switch time, bank 1 sensor 1", "min", *SWITCH_MS, 5),
    (0x05, 0x86): Row("lean to rich switch time, bank 1 sensor 1", "min", *SWITCH_MS, 5),
    (0x05, 0x87): Row("rich to lean switches, bank 1 sensor 1", "min", *_count("switches"), 5),
    (0x05, 0x88): Row("lean to rich switches, bank 1 sensor 1", "min", *_count("switches"), 5),
    (0x05, 0x89): Row("response ratio, bank 1 sensor 1", "min", 0, 8, "ratio", 5),
    (0x05, 0x8B): Row("rich test, bank 1 sensor 2", "min", *O2_MV, 5),
    (0x05, 0x9B): Row("rich test, bank 1 sensor 3", "min", *O2_MV, 5),
    (0x05, 0xC5): Row("rich to lean switch time, bank 2 sensor 1", "min", *SWITCH_MS, 5),
    (0x05, 0xC6): Row("lean to rich switch time, bank 2 sensor 1", "min", *SWITCH_MS, 5),
    (0x05, 0xC7): Row("rich to lean switches, bank 2 sensor 1", "min", *_count("switches"), 5),
    (0x05, 0xC8): Row("lean to rich switches, bank 2 sensor 1", "min", *_count("switches"), 5),
    (0x05, 0xC9): Row("response ratio, bank 2 sensor 1", "min", 0, 8, "ratio", 5),
    (0x05, 0xCB): Row("rich test, bank 2 sensor 2", "min", *O2_MV, 5),
    (0x05, 0xCD): Row("response difference, bank 2 sensor 1", "min", -32768, 32767, "ms", 5),
    (0x06, 0x35): Row("bank 1 sensor 1", "max", *_count("s"), 6),
    (0x06, 0x41): Row("bank 1 sensor 2", "max", *_count("s"), 6),
    (0x06, 0x47): Row("bank 1 sensor 3", "max", *_count("s"), 6),
    (0x06, 0x55): Row("bank 2 sensor 1", "max", *_count("s"), 6),
    (0x06, 0x61): Row("bank 2 sensor 2", "max", *_count("s"), 6),
    (0x06, 0x67): Row("bank 2 sensor 3", "max", *_count("s"), 6),
    (0x07, 0x02): Row("lowest exhaust pressure", "max", *EGR_KPA, 6),
    (0x07, 0x03): Row("airflow under expected, EGR closed at idle", "max", *AIRFLOW, 6),
    (0x07, 0x04): Row("airflow under expected, EGR closed off idle", "max", *AIRFLOW, 6),
    (0x07, 0x05): Row("airflow under expected, EGR open at idle", "max", *AIRFLOW, 6),
    (0x07, 0x06): Row("airflow too high, EGR closed at idle", "max", *AIRFLOW, 6),
    (0x07, 0x07): Row("airflow too high, EGR closed off idle", "max", *AIRFLOW, 6),
    (0x07, 0x08): Row("largest airflow error", "max", *AIRFLOW, 6),
    (0x07, 0x09): Row("EVRV stuck open", "max", *EGR_KPA, 6),
    (0x07, 0x0A): Row("VSV stuck closed", "max", *EGR_KPA, 6),
    (0x07, 0x4C): Row("cruise test", "max", *EGR_DIFF, 7),
    (0x07, 0x4D): Row("decel service test", "max", *EGR_DIFF, 7),
    (0x07, 0x4F): Row("quick test", "max", *EGR_DIFF, 7),
    (0x0A, 0x03): Row("weak vacuum", "max", *TENTHS, 7),
    (0x0A, 0x05): Row(".040 in leak size", "max", *INCHES, 7),
    (0x0A, 0x06): Row(".020 in leak size", "max", *INCHES, 7),
    (0x0A, 0x09): Row("natural vacuum, engine off", "max", 0, 4, "ratio", 7),
    (0x0A, 0x13): Row("weak vacuum, volume", "max", *LITERS, 7),
    (0x0A, 0x48): Row("purge vacuum", "max", *VACUUM, 8),
    (0x0A, 0x84): Row("weak vacuum follow-up", "min", *TENTHS, 8),
    (0x0A, 0xC2): Row("vent restriction", "min", *LITERS, 8),
    (0x0C, 0x20): Row("idle test, bank 1", "max", *CAT_S, 8, signed=True),
    (0x0C, 0x30): Row("idle test, bank 2", "max", *CAT_S, 8, signed=True),
    (0x0C, 0x60): Row("oxygen storage, bank 1", "max", *CAT_S, 8),
    (0x0C, 0x70): Row("oxygen storage, bank 2", "max", *CAT_S, 8),
    (0x0C, 0xE1): Row("oxygen storage ratio, bank 1", "min", *CAT_RATIO, 8),
    (0x0C, 0xF1): Row("oxygen storage ratio, bank 2", "min", *CAT_RATIO, 8),
    (0x0E, 0x11): Row("bad samples, bank 1 sensor 1", "max", *_count("samples"), 8),
    (0x0E, 0x13): Row("bad samples, bank 1 sensor 3", "max", *_count("samples"), 8),
    (0x0E, 0x21): Row("bad samples, bank 2 sensor 1", "max", *_count("samples"), 8),
    (0x0E, 0x22): Row("bad samples, bank 2 sensor 2", "max", *_count("samples"), 8),
    (0x0E, 0x23): Row("bad samples, bank 2 sensor 3", "max", *_count("samples"), 8),
    (0x0E, 0xB5): Row("low current, bank 1 sensor 1", "min", *AMPS, 9, top=0xFF),
    (0x0E, 0xC1): Row("low current, bank 1 sensor 2", "min", *AMPS, 9, top=0xFF),
    (0x0E, 0xC7): Row("low current, bank 1 sensor 3", "min", *AMPS, 9, top=0xFF),
    (0x0E, 0xD5): Row("low current, bank 2 sensor 1", "min", *AMPS, 9, top=0xFF),
    (0x0E, 0xE1): Row("low current, bank 2 sensor 2", "min", *AMPS, 9, top=0xFF),
    (0x0E, 0xE7): Row("low current, bank 2 sensor 3", "min", *AMPS, 9, top=0xFF),
    (0x16, 0x91): Row("bank 1 sensor 1", "min", *OHMS, 10),
    (0x16, 0x92): Row("bank 1 sensor 2", "min", *OHMS, 10),
    (0x16, 0x93): Row("bank 1 sensor 3", "min", *OHMS, 10),
    (0x16, 0xA1): Row("bank 2 sensor 1", "min", *OHMS, 11),
    (0x16, 0xA2): Row("bank 2 sensor 2", "min", *OHMS, 11),
    (0x16, 0xA3): Row("bank 2 sensor 3", "min", *OHMS, 11),
}

_BIT = "GM lists it as a minimum, but its ID reads as a maximum"
_BOTH = "GM lists it both as a maximum and as a minimum"
_SET = "a set threshold, not a test result"
# 02/31 is printed as an offset, but may be a slip for a signed row: 71 repeats its name 40 hex higher, as 52, 60 and
# 66 repeat the signed 12, 20 and 26. The two scales can give opposite verdicts, so it gets neither.
_SCALE = "GM's document leaves its scale in doubt"
_NOTE = "GM's footnote reads it differently on some vehicles"


def _why(reason, tid, *cids):
    return {(tid, cid): reason for cid in cids}


# (TID, CID) the document lists but that stay raw -> why. Pages: TID 02 p1, 03 p1-2, 04 p3, 05 p3-5, 07 p6-7,
# 0A p7-8, 0C p8, 0E p8-9, 16 p10; footnotes p12-16.
UNGRADED = {
    **_why("a status, not a measurement", 0x02, 0x04),
    **_why(_BIT, 0x02, 0x06, 0x10, 0x11, 0x30, 0x40, 0x46, 0x50),
    **_why(_SCALE, 0x02, 0x31),
    **_why(_BOTH, 0x03, 0x03, 0x13, 0x16),
    **_why(_BIT, 0x03, 0x04, 0x14),
    **_why(_NOTE, 0x04, 0x61, 0x71),
    **_why(_SET, 0x05, 0x01, 0x02, 0x03, 0x04, 0x13, 0x14, 0x41, 0x42, 0x43, 0x44, 0x53, 0x54),
    **_why(_BOTH, 0x05, 0x05, 0x06, 0x09, 0x0D, 0x45, 0x46, 0x49, 0x4D),
    **_why(_BIT, 0x05, 0x07, 0x08, 0x0B, 0x1B, 0x47, 0x48, 0x4B),
    **_why(_NOTE, 0x05, 0x0A, 0x8D),
    **_why(_BIT, 0x07, 0x01),
    **_why(_BOTH, 0x07, 0x0B, 0x0C, 0x0D),
    **_why(_NOTE, 0x0A, 0x01, 0x0A, 0x0B, 0x0C, 0x0D),
    **_why(_BIT, 0x0A, 0x04, 0x07),
    **_why(_BOTH, 0x0A, 0x42),
    **_why("a pass test: missing it may only mean a later test decides", 0x0A, 0x87),
    **_why(_BIT, 0x0C, 0x61, 0x71),
    **_why(_NOTE, 0x0E, 0x12),
    **_why(_BOTH, 0x0E, 0x35, 0x41, 0x47, 0x55, 0x61, 0x67),
    **_why(_BOTH, 0x16, 0x11, 0x12, 0x13, 0x21, 0x22, 0x23),
}


def _scaled(row, raw):
    """(steps above the lowest number, number in the row's unit) for one raw 16-bit count."""
    n = (raw + 0x8000) & 0xFFFF if row.signed else raw
    return n, round(row.low + n * (row.high - row.low) / row.top, 4) + 0.0  # + 0.0: never "-0"


def judge(tid, cid, value_raw, limit_raw):
    """The decoded half of one record: {name, value, limit, limit_type, unit, status, note}. `status` is PASS, FAIL
    or NOT RUN, or None with the reason in `note`: such a record has no verdict and must never count as a pass."""
    out = dict.fromkeys(("name", "value", "limit", "limit_type", "unit", "status", "note"))
    row = GRADED.get((tid, cid))
    if row is None:
        return {**out, "note": f"not decoded: {UNGRADED.get((tid, cid), 'not in the GM document')}"}
    if max(value_raw, limit_raw) > row.top:
        return {**out, "name": row.name, "note": "not decoded: outside the range the GM document lists"}
    (v, value), (lim, limit) = _scaled(row, value_raw), _scaled(row, limit_raw)
    out.update(name=row.name, value=value, limit=limit, limit_type=row.limit, unit=row.unit)
    zero = round(-row.low * row.top / (row.high - row.low))  # steps from the lowest number up to 0
    if value_raw == limit_raw == 0 or v == lim == zero:
        out["status"] = "NOT RUN"
    elif v == lim and row.limit == "min":
        out["note"] = "no verdict: equal to the minimum, and GM doesn't say if that passes"
    elif row.limit == "min" and (value_raw == 0 or v == zero):  # a cleared result with its limit kept looks the same
        out["note"] = "no verdict: reads 0, so it failed or hasn't run since the codes were cleared"
    else:
        out["status"] = "PASS" if (v <= lim if row.limit == "max" else v > lim) else "FAIL"
    return out


def _from_hex(text, size):
    data = bytes.fromhex(text)
    if len(data) != size:
        raise ValueError(f"{text!r} is not {size} bytes")
    return int.from_bytes(data)


def results(rec):
    """Every Class 2 Mode 06 record of a scan with its verdict, worked out from the raw numbers, so scans saved
    before the grading existed get it too. The scan's own records are left as they are."""
    out = []
    block = rec.get("mode06_class2")
    saved = block.get("records") if isinstance(block, dict) else None
    for r in saved if isinstance(saved, list) else []:
        r = r if isinstance(r, dict) else {}
        try:
            nums = [_from_hex(r[k], n) for k, n in (("tid", 1), ("cid", 1), ("value_raw", 2), ("limit_raw", 2))]
        except (KeyError, TypeError, ValueError):
            nums = [-1, -1, 0, 0]  # a damaged record: no row matches, so it stays raw
        monitor = TIDS.get(nums[0]) or r.get("monitor") or "?"
        out.append({**r, "monitor": monitor, **judge(*nums)})
    return out


def lost(rec):
    """How many Class 2 Mode 06 replies never came, or came damaged or cut short: one may have held a failed test, so
    a scan with any is never a clean pass. Counted again from the raw replies (older scans counted fewer kinds)."""
    block = rec.get("mode06_class2")
    if not isinstance(block, dict):
        return 0
    saved = block.get("skipped") if isinstance(block.get("skipped"), int) else 0
    try:
        return max(saved, sum(records(int(req[2:], 16), lines)[1] for req, lines in block["raw"].items()))
    except (AttributeError, KeyError, TypeError, ValueError):
        return saved


def summary(rec):
    """counts() for a scan, plus the replies that were lost when there are any."""
    n = lost(rec)
    return counts(results(rec)) + (f", {n} {'reply' if n == 1 else 'replies'} lost" if n else "")


def counts(rows):
    """'1 pass, 0 fail, 2 not run, 3 without a verdict' for results() rows."""
    n = {s: sum(1 for r in rows if r["status"] == s) for s in ("PASS", "FAIL", "NOT RUN", None)}
    return f"{n['PASS']} pass, {n['FAIL']} fail, {n['NOT RUN']} not run, {n[None]} without a verdict"


def label(r):
    """'Oxygen sensors, lean test, bank 1 sensor 2 (TID 05 CID 0C)'."""
    name = f", {r['name']}" if r.get("name") else ""
    return f"{r['monitor']}{name} (TID {r.get('tid', '?')} CID {r.get('cid', '?')})"


def limit_text(r):
    return f"{'maximum' if r['limit_type'] == 'max' else 'minimum'} {r['limit']:.7g} {r['unit']}"


def reading(r):
    """'3.3 s, maximum 3.2 s', or the raw numbers and why they are raw."""
    if r["value"] is None:
        return f"test {r.get('value_raw')}, limit {r.get('limit_raw')} ({r['note']})"
    return f"{r['value']:.7g} {r['unit']}, {limit_text(r)}" + (f" ({r['note']})" if r["note"] else "")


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
    isn't 46 <tid> plus exactly 5 bytes, or a line that can't be read as a frame, is skipped (counted in `skipped`).
    So is a request that got nothing at all or only another request's answer, and an ECU whose last word was "busy"
    or "still working". A plain NO DATA, or a refusal as the ECU doesn't have the test, is not: nothing was lost."""
    out, skipped = [], sum(1 for ln in lines if sd.parse_frame(ln) is None and not sd._quiet_line(ln))
    stray = False
    skipped += not lines  # the adapter wouldn't settle or timed out: not even a NO DATA
    for hdr, msgs in sd.ecu_messages(lines).items():
        for i, m in enumerate(msgs):
            if m[:1] == [0x7F]:
                skipped += i == len(msgs) - 1 and sd._nrc(hdr, m) not in sd.NOT_SUPPORTED_NRC
                continue
            if m[:2] not in ([0x46, tid], [0x46], []):
                stray = True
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
                    **judge(tid, m[2], m[3] << 8 | m[4], m[5] << 8 | m[6]),
                }
            )
    return out, skipped or int(stray and not out)  # only another request's answer came: this one's was lost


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
    res["decoded"] = any(r["value"] is not None for r in res["records"])
    return res


def markdown(res):
    """Lines for the scan's Mode 06 section. No "val=" here: the scorecard's Mode 06 parser reads only CAN rows."""
    rec = {"mode06_class2": res}
    rows = results(rec)
    out = [f"  GM Class 2 Mode 06 ({len(rows)} records): {summary(rec)}. {SOURCE}."]
    flags = {"FAIL": "   <-- FAIL", "NOT RUN": "   (not run)"}
    out += [f"  {label(r)}: {reading(r)}{flags.get(r['status'], '')}" for r in rows]
    if lost(rec):
        out.append("  Lost replies never came, or came damaged or cut short, and were left out (see raw replies).")
    elif not rows:
        out.append("  No ECU answered a Class 2 Mode 06 test ID.")
    return out
