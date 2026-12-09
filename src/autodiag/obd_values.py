"""Every OBD value a scan reads, decoded from the reply lines the scan saved (SAE J1979 / ISO 15031-5). Pure: no
I/O, stdlib only.

`autodiag scan` keeps every OBD request it sends with headers on and the lines that came back (`raw_replies` in
the scan record). Everything here is worked out from those lines alone, so a saved scan can be decoded again later,
without the car, when a decoder is added or fixed:

    supported(raw)  {"01": {ECU: ["01", "03", ...]}, "06": {...}, "09": {...}}: what each ECU says it supports
    values(raw)     [row], one per ECU per request it answered (modes 01, 06 and 09)
    flags(rec)      [flag], plain hints for a car buyer (monitor run counts low for the car's age)

A row: {"request": "010C", "mode": "01", "id": "0C", "ecu": "PCM", "name": "Engine speed",
"raw": ["41 0C 0A 8A"] (the ECU's messages, as hex), "decoded": bool, "value": float | str | None,
"units": str | None, and "parts": {name: {"value", "units"}} when the value has more than one field}. A reply
nothing here can decode yet (a PID with no decoder, a refusal, a short message) is still a row: decoded false,
value null, its raw bytes kept.

Formulas are written from SAE J1979 (Mode 01 PIDs, Mode 09 info types, the IUPR layouts). PIDs whose layout is not
written down here yet stay raw-only rows; NOT_DECODED_NOTE says so in the scan.
"""

from __future__ import annotations

import re

from autodiag.j1979 import (
    FUEL_STATUS,
    Value,
    dtc_code,
    monitor_tests,
    readiness,
    supported_bits,
)
from autodiag.scan_data import MID_NAMES, _qty, ecu_messages, ecu_name, header_kind, m6_status

MODES = {"01": 0x41, "06": 0x46, "09": 0x49}  # the modes `values` decodes, and their positive reply byte


def u16(a, b):
    return (a << 8) | b


def s16(a, b):
    v = u16(a, b)
    return v - 0x10000 if v & 0x8000 else v


# ----------------------------------------------------------------------------------- Mode 01 field decoders
def pct(d):
    return Value(d[0] * 100.0 / 255.0, "percent")


def temp(d):
    return Value(d[0] - 40, "degree_Celsius")


def trim(x):
    return Value((x - 128) * 100.0 / 128.0, "percent")


def count(n):
    return Value(n, "count")


def torque_pct(x):
    return Value(x - 125, "percent")


O2_LOCATIONS = [f"B{b}S{s}" for b in (1, 2) for s in (1, 2, 3, 4)]  # PID 13 layout: 2 banks of 4 sensors


def o2_present_2(d):
    return " ".join(n for i, n in enumerate(O2_LOCATIONS) if d[0] >> i & 1) or "none"


def o2_present_4(d):
    names = [f"B{b}S{s}" for b in (1, 2, 3, 4) for s in (1, 2)]  # PID 1D layout: 4 banks of 2 sensors
    return " ".join(n for i, n in enumerate(names) if d[0] >> i & 1) or "none"


def o2_narrow(d):
    # A: voltage (0.005 V a bit); B: short term fuel trim for this sensor, FF = sensor not used in trim
    return {"voltage": Value(d[0] / 200, "volt"), "short_term_fuel_trim": None if d[1] == 0xFF else trim(d[1])}


def o2_wide_v(d):
    return {
        "equivalence_ratio": Value(u16(d[0], d[1]) * 2 / 65536, "ratio"),
        "voltage": Value(u16(d[2], d[3]) * 8 / 65536, "volt"),
    }


def o2_wide_ma(d):
    return {
        "equivalence_ratio": Value(u16(d[0], d[1]) * 2 / 65536, "ratio"),
        "current": Value(u16(d[2], d[3]) / 256 - 128, "milliampere"),
    }


def cat_temp(d):
    return Value(round(u16(d[0], d[1]) / 10 - 40, 1), "degree_Celsius")


def fuel_system(d):
    def one(x):
        if not x:
            return "not used"
        if x & (x - 1) == 0 and x.bit_length() <= len(FUEL_STATUS):
            return FUEL_STATUS[x.bit_length() - 1]
        return f"unknown ({x:02X})"

    return {"bank_1": one(d[0]), "bank_2": one(d[1])}


SECONDARY_AIR = {
    1: "upstream",
    2: "downstream of catalytic converter",
    4: "from the outside atmosphere or off",
    8: "pump on for diagnostics",
}

OBD_STANDARDS = {
    1: "OBD-II as defined by CARB",
    2: "OBD as defined by the EPA",
    3: "OBD and OBD-II",
    4: "OBD-I",
    5: "Not OBD compliant",
    6: "EOBD (Europe)",
    7: "EOBD and OBD-II",
    8: "EOBD and OBD",
    9: "EOBD, OBD and OBD-II",
    10: "JOBD (Japan)",
    11: "JOBD and OBD-II",
    12: "JOBD and EOBD",
    13: "JOBD, EOBD and OBD-II",
}

FUEL_TYPES = [
    "Not available",
    "Gasoline",
    "Methanol",
    "Ethanol",
    "Diesel",
    "LPG",
    "CNG",
    "Propane",
    "Electric",
    "Bifuel running gasoline",
    "Bifuel running methanol",
    "Bifuel running ethanol",
    "Bifuel running LPG",
    "Bifuel running CNG",
    "Bifuel running propane",
    "Bifuel running electricity",
    "Bifuel running electric and combustion engine",
    "Hybrid gasoline",
    "Hybrid ethanol",
    "Hybrid diesel",
    "Hybrid electric",
    "Hybrid running electric and combustion engine",
    "Hybrid regenerative",
    "Bifuel running diesel",
]


def enum(table):
    def dec(d):
        return (
            table.get(d[0], f"unknown ({d[0]:02X})")
            if isinstance(table, dict)
            else (table[d[0]] if d[0] < len(table) else f"unknown ({d[0]:02X})")
        )

    return dec


def monitors_since_clear(d):
    r = readiness(d)
    out = {"mil": "on" if r.mil else "off", "dtc_count": count(r.dtc_count), "ignition": r.ignition}
    out.update({k: "complete" if done else "incomplete" for k, done in r.monitors.items()})
    return out


def monitors_this_drive(d):
    """01 41: same layout as 01 01 bytes B-D, read as "enabled this drive cycle" and "not complete this drive
    cycle". Byte A is reserved."""
    r = readiness([0] + list(d[1:4]))
    done = sum(r.monitors.values())
    out = {"summary": f"{done} of {len(r.monitors)} enabled monitors complete this drive"}
    out.update({k: "complete" if ok else "incomplete" for k, ok in r.monitors.items()})
    return out


def run_time(d):
    """01 7F: A = which of the three totals the ECU supports (bit 0 total, bit 1 idle, bit 2 with PTO), then three
    4-byte counts of seconds."""
    names = ["total", "idle", "pto"]
    out = {}
    for i, n in enumerate(names):
        if i == 0 or d[0] >> i & 1:
            b = d[1 + 4 * i : 5 + 4 * i]
            out[n] = Value(int.from_bytes(bytes(b), "big"), "second")
    return out


def max_values(d):
    return {
        "equivalence_ratio": Value(d[0], "ratio"),
        "oxygen_sensor_voltage": Value(d[1], "volt"),
        "oxygen_sensor_current": Value(d[2], "milliampere"),
        "intake_manifold_pressure": Value(d[3] * 10, "kilopascal"),
    }


def bitmap_text(base):
    return lambda d: " ".join(f"{p:02X}" for p in sorted(supported_bits(base, d))) or "none"


def _one(name, n, fn):
    return (name, n, fn)


# pid -> (name, data bytes, decoder). A decoder gets exactly that many bytes and returns a Value, a str, or a dict
# of named fields (the first field is the row's value).
MODE01 = {
    0x01: _one("Monitor status since codes cleared", 4, monitors_since_clear),
    0x02: _one("Freeze frame trouble code", 2, lambda d: dtc_code(d[0], d[1])),
    0x03: _one("Fuel system status", 2, fuel_system),
    0x04: _one("Calculated engine load", 1, pct),
    0x05: _one("Engine coolant temperature", 1, temp),
    0x06: _one("Short term fuel trim, bank 1", 1, lambda d: trim(d[0])),
    0x07: _one("Long term fuel trim, bank 1", 1, lambda d: trim(d[0])),
    0x08: _one("Short term fuel trim, bank 2", 1, lambda d: trim(d[0])),
    0x09: _one("Long term fuel trim, bank 2", 1, lambda d: trim(d[0])),
    0x0A: _one("Fuel pressure (gauge)", 1, lambda d: Value(d[0] * 3, "kilopascal")),
    0x0B: _one("Intake manifold absolute pressure", 1, lambda d: Value(d[0], "kilopascal")),
    0x0C: _one("Engine speed", 2, lambda d: Value(u16(*d) / 4, "revolutions_per_minute")),
    0x0D: _one("Vehicle speed", 1, lambda d: Value(d[0], "kilometer_per_hour")),
    0x0E: _one("Timing advance", 1, lambda d: Value(d[0] / 2 - 64, "degree")),
    0x0F: _one("Intake air temperature", 1, temp),
    0x10: _one("Mass air flow rate", 2, lambda d: Value(u16(*d) / 100, "gps")),
    0x11: _one("Throttle position", 1, pct),
    0x12: _one("Commanded secondary air status", 1, enum(SECONDARY_AIR)),
    0x13: _one("Oxygen sensors present (2 banks)", 1, o2_present_2),
    0x1C: _one("OBD standard", 1, enum(OBD_STANDARDS)),
    0x1D: _one("Oxygen sensors present (4 banks)", 1, o2_present_4),
    0x1E: _one("Auxiliary input status", 1, lambda d: "PTO active" if d[0] & 1 else "PTO not active"),
    0x1F: _one("Run time since engine start", 2, lambda d: Value(u16(*d), "second")),
    0x21: _one("Distance traveled with MIL on", 2, lambda d: Value(u16(*d), "kilometer")),
    0x22: _one("Fuel rail pressure (relative to manifold vacuum)", 2, lambda d: Value(u16(*d) * 0.079, "kilopascal")),
    0x23: _one("Fuel rail gauge pressure", 2, lambda d: Value(u16(*d) * 10, "kilopascal")),
    0x2C: _one("Commanded EGR", 1, pct),
    0x2D: _one("EGR error", 1, lambda d: trim(d[0])),
    0x2E: _one("Commanded evaporative purge", 1, pct),
    0x2F: _one("Fuel tank level", 1, pct),
    0x30: _one("Warm-ups since codes cleared", 1, lambda d: count(d[0])),
    0x31: _one("Distance traveled since codes cleared", 2, lambda d: Value(u16(*d), "kilometer")),
    0x32: _one("Evap system vapor pressure", 2, lambda d: Value(s16(*d) / 4, "pascal")),
    0x33: _one("Absolute barometric pressure", 1, lambda d: Value(d[0], "kilopascal")),
    0x41: _one("Monitor status this drive cycle", 4, monitors_this_drive),
    0x42: _one("Control module voltage", 2, lambda d: Value(u16(*d) / 1000, "volt")),
    0x43: _one("Absolute load value", 2, lambda d: Value(u16(*d) * 100.0 / 255.0, "percent")),
    0x44: _one("Commanded air-fuel equivalence ratio", 2, lambda d: Value(u16(*d) * 2 / 65536, "ratio")),
    0x45: _one("Relative throttle position", 1, pct),
    0x46: _one("Ambient air temperature", 1, temp),
    0x47: _one("Absolute throttle position B", 1, pct),
    0x48: _one("Absolute throttle position C", 1, pct),
    0x49: _one("Accelerator pedal position D", 1, pct),
    0x4A: _one("Accelerator pedal position E", 1, pct),
    0x4B: _one("Accelerator pedal position F", 1, pct),
    0x4C: _one("Commanded throttle actuator", 1, pct),
    0x4D: _one("Time run with MIL on", 2, lambda d: Value(u16(*d), "minute")),
    0x4E: _one("Time since codes cleared", 2, lambda d: Value(u16(*d), "minute")),
    0x4F: _one("Maximum values (ratio, O2 voltage, O2 current, intake pressure)", 4, max_values),
    0x50: _one("Maximum air flow rate", 4, lambda d: Value(d[0] * 10, "gps")),
    0x51: _one("Fuel type", 1, enum(FUEL_TYPES)),
    0x52: _one("Ethanol fuel", 1, pct),
    0x53: _one("Absolute evap system vapor pressure", 2, lambda d: Value(u16(*d) / 200, "kilopascal")),
    0x54: _one("Evap system vapor pressure (wide range)", 2, lambda d: Value(s16(*d), "pascal")),
    0x55: _one(
        "Short term secondary O2 trim, banks 1 and 3", 2, lambda d: {"bank_1": trim(d[0]), "bank_3": trim(d[1])}
    ),
    0x56: _one("Long term secondary O2 trim, banks 1 and 3", 2, lambda d: {"bank_1": trim(d[0]), "bank_3": trim(d[1])}),
    0x57: _one(
        "Short term secondary O2 trim, banks 2 and 4", 2, lambda d: {"bank_2": trim(d[0]), "bank_4": trim(d[1])}
    ),
    0x58: _one("Long term secondary O2 trim, banks 2 and 4", 2, lambda d: {"bank_2": trim(d[0]), "bank_4": trim(d[1])}),
    0x59: _one("Fuel rail absolute pressure", 2, lambda d: Value(u16(*d) * 10, "kilopascal")),
    0x5A: _one("Relative accelerator pedal position", 1, pct),
    0x5B: _one("Hybrid battery pack remaining life", 1, pct),
    0x5C: _one("Engine oil temperature", 1, temp),
    0x5D: _one("Fuel injection timing", 2, lambda d: Value(u16(*d) / 128 - 210, "degree")),
    0x5E: _one("Engine fuel rate", 2, lambda d: Value(u16(*d) / 20, "liter / hour")),
    0x61: _one("Driver's demand engine torque", 1, lambda d: torque_pct(d[0])),
    0x62: _one("Actual engine torque", 1, lambda d: torque_pct(d[0])),
    0x63: _one("Engine reference torque", 2, lambda d: Value(u16(*d), "newton_meter")),
    0x64: _one(
        "Engine torque data (idle, points 1 to 4)",
        5,
        lambda d: {
            k: torque_pct(x) for k, x in zip(["idle", "point_1", "point_2", "point_3", "point_4"], d, strict=True)
        },
    ),
    0x7F: _one("Engine run time", 13, run_time),
    0x8E: _one("Engine friction torque", 1, lambda d: torque_pct(d[0])),
    0xA6: _one("Odometer", 4, lambda d: Value(int.from_bytes(bytes(d), "big") / 10, "kilometer")),
}
for _i, _loc in enumerate(O2_LOCATIONS):
    MODE01[0x14 + _i] = _one(f"Oxygen sensor {_loc} voltage", 2, o2_narrow)
    MODE01[0x24 + _i] = _one(f"Oxygen sensor {_loc} wide range (voltage)", 4, o2_wide_v)
    MODE01[0x34 + _i] = _one(f"Oxygen sensor {_loc} wide range (current)", 4, o2_wide_ma)
for _i, _loc in enumerate(["B1S1", "B2S1", "B1S2", "B2S2"]):
    MODE01[0x3C + _i] = _one(f"Catalyst temperature {_loc}", 2, cat_temp)
for _base in range(0, 0x100, 0x20):
    MODE01[_base] = _one(f"PIDs supported {_base + 1:02X}-{_base + 0x20:02X}", 4, bitmap_text(_base))
MODE01 = dict(sorted(MODE01.items()))


# ----------------------------------------------------------------------------------- Mode 09
# In-use performance ratio (IUPR) counters, J1979 info types 08 (spark) and 0B (compression): the OBD monitoring
# conditions counter, the ignition cycle counter, then for each monitor its completions and its conditions met.
# Older ECUs report fewer counters (NODI says how many); counters past these names are kept as counter_<n>.
IUPR_SPARK = [
    "catalyst_bank_1",
    "catalyst_bank_2",
    "oxygen_sensor_bank_1",
    "oxygen_sensor_bank_2",
    "egr_vvt",
    "secondary_air",
    "evap",
    "secondary_oxygen_sensor_bank_1",
    "secondary_oxygen_sensor_bank_2",
    "air_fuel_ratio_sensor_bank_1",
    "air_fuel_ratio_sensor_bank_2",
    "particulate_filter_bank_1",
    "particulate_filter_bank_2",
]
IUPR_COMPRESSION = [
    "nmhc_catalyst",
    "nox_catalyst",
    "nox_adsorber",
    "pm_filter",
    "exhaust_gas_sensor",
    "egr_vvt",
    "boost_pressure",
]


def iupr_names(monitors):
    out = ["obd_conditions", "ignition_cycles"]
    for m in monitors:
        out += [f"{m}_completions", f"{m}_conditions"]
    return out


def iupr(monitors):
    names = iupr_names(monitors)

    def dec(body):
        vals = [u16(body[i], body[i + 1]) for i in range(0, len(body) - 1, 2)]
        return {(names[i] if i < len(names) else f"counter_{i + 1}"): count(v) for i, v in enumerate(vals)}

    return dec


def ascii_text(b):
    return bytes(x for x in b if 32 <= x < 127).decode().strip()


def ecu_name_text(body):
    """09 0A: 20 bytes, a 4-character acronym (zero padded), '-', then a 15-character name (zero padded)."""
    b = list(body[:20])
    if len(b) == 20 and b[4] == ord("-"):
        return f"{ascii_text(b[:4])}-{ascii_text(b[5:])}"
    return ascii_text(b)


# info type -> (name, record size or None for one block, decoder of the records or block)
MODE09 = {
    0x01: ("VIN message count", None, lambda b: count(b[0])),
    0x02: ("VIN", 17, lambda rs: ascii_text(rs[0])),
    0x03: ("Calibration ID message count", None, lambda b: count(b[0])),
    0x04: ("Calibration ID", 16, lambda rs: ", ".join(t for t in (ascii_text(r) for r in rs) if t)),
    0x05: ("CVN message count", None, lambda b: count(b[0])),
    0x06: ("Calibration verification number (CVN)", 4, lambda rs: ", ".join(bytes(r).hex().upper() for r in rs)),
    0x07: ("IUPR message count", None, lambda b: count(b[0])),
    0x08: ("Monitor run counts (IUPR, spark)", None, iupr(IUPR_SPARK)),
    0x09: ("ECU name message count", None, lambda b: count(b[0])),
    0x0A: ("ECU name", 20, lambda rs: ecu_name_text(rs[0])),
    0x0B: ("Monitor run counts (IUPR, compression)", None, iupr(IUPR_COMPRESSION)),
}
COUNT_TYPES = {0x01, 0x03, 0x05, 0x07, 0x09}  # one byte, the number of messages the next info type takes (non-CAN)


def mode09_body(hdr, msgs, it):
    """The data an ECU sent for info type `it`, after 49 <it>: CAN, one message 49 it NN data (NN, the item count,
    is dropped); non-CAN, one message per 4 bytes, 49 it <seq> d d d d, joined in seq order. Bitmaps and the
    message counts carry no NN on CAN."""
    mine = [p for p in msgs if len(p) >= 3 and p[0] == 0x49 and p[1] == it]
    if not mine:
        return None
    if header_kind(hdr) == "noncan":
        if it % 0x20 == 0 or it in COUNT_TYPES:
            return mine[-1][3:] if it % 0x20 == 0 else mine[-1][2:]
        return [b for p in sorted(mine, key=lambda p: p[2]) for b in p[3:]]
    p = mine[-1]
    return p[2:] if it % 0x20 == 0 or it in COUNT_TYPES else p[3:]


def records(body, size):
    body = list(body)[len(body) % size :] if size else list(body)  # non-CAN VIN: leading pad bytes
    return [body[i : i + size] for i in range(0, len(body) - size + 1, size)]


# ----------------------------------------------------------------------------------- rows
REQUEST_RE = re.compile(r"^(01|06|09)([0-9A-F]{2})$")


def _hex(msg):
    return " ".join(f"{b:02X}" for b in msg)


def _row(request, mode, pid, hdr, name, msgs, decoded=None):
    row = {
        "request": request,
        "mode": mode,
        "id": f"{pid:02X}",
        "ecu": ecu_name(hdr),
        "name": name,
        "raw": [_hex(m) for m in msgs],
        "decoded": decoded is not None,
        "value": None,
        "units": None,
    }
    if decoded is None:
        return row
    if isinstance(decoded, dict):
        parts = {k: _qty(v) for k, v in decoded.items()}
        first = next(iter(parts.values()), {"value": None, "units": None})
        row.update(value=first["value"], units=first["units"])
        if len(parts) > 1:
            row["parts"] = parts
    else:
        row.update(_qty(decoded))
    return row


def _decode01(pid, data):
    name, n, fn = MODE01.get(pid, (f"PID {pid:02X}", None, None))
    if fn is None or len(data) < n:
        return name, None
    return name, fn(list(data[:n]))


def _decode09(it, hdr, msgs):
    name, size, fn = MODE09.get(it, (f"Info type {it:02X}", None, None))
    if it % 0x20 == 0:
        name, fn = f"Info types supported {it + 1:02X}-{it + 0x20:02X}", None
        body = mode09_body(hdr, msgs, it)
        return name, (bitmap_text(it)(body) if body is not None and len(body) >= 4 else None)
    body = mode09_body(hdr, msgs, it)
    if fn is None or not body:
        return name, None
    if size:
        rs = records(body, size)
        return name, (fn(rs) if rs else None)
    return name, fn(body)


def _decode06(mid, msg):
    """One ECU's Mode 06 reply to one MID -> a summary string and one text part per test."""
    if mid % 0x20 == 0:
        return f"MIDs supported {mid + 1:02X}-{mid + 0x20:02X}", bitmap_text(mid)(msg[2:6]) if len(msg) >= 6 else None
    name = MID_NAMES.get(mid, f"MID {mid:02X}")
    d = msg[1:]
    tests = monitor_tests(d)
    parts, counts = {}, {}
    known = {t.tid for t in tests}
    for t in tests:
        try:
            st = m6_status(float(t.value.magnitude), float(t.min.magnitude), float(t.max.magnitude))
            parts[f"TID {t.tid:02X}"] = f"{t.value} (limits {t.min.magnitude:g} to {t.max.magnitude:g}) {st}"
        except AttributeError:  # an on/off test (bool)
            st = "on" if t.value else "off"
            parts[f"TID {t.tid:02X}"] = st
        counts[st] = counts.get(st, 0) + 1
    for n in range(0, len(d) - len(d) % 9, 9):  # records with a unit/scaling ID no table knows: raw only
        tid = d[n + 1]
        if tid not in known:
            parts[f"TID {tid:02X}"] = f"raw only: {_hex(d[n : n + 9])}"
            counts["raw only"] = counts.get("raw only", 0) + 1
    if not parts:
        return name, None
    summary = f"{len(parts)} test{'s' if len(parts) != 1 else ''}: " + ", ".join(f"{v} {k}" for k, v in counts.items())
    return name, {"summary": summary, **parts}


def values(raw):
    """[row] from {request: [reply lines]} (headers on): every ECU message to a mode 01, 06 or 09 request, decoded
    where a decoder exists, raw-only otherwise. Requests in their saved order, ECUs by header."""
    out = []
    for request, lines in (raw or {}).items():
        m = REQUEST_RE.match(request or "")
        if not m:
            continue
        mode, pid = m.group(1), int(m.group(2), 16)
        for hdr, msgs in sorted(ecu_messages(lines).items()):
            mine = [p for p in msgs if len(p) >= 2 and p[0] == MODES[mode] and p[1] == pid]
            other = [p for p in msgs if p and p not in mine]
            if mine:
                try:
                    if mode == "01":
                        name, dec = _decode01(pid, mine[-1][2:])
                    elif mode == "09":
                        name, dec = _decode09(pid, hdr, mine)
                    else:
                        name, dec = _decode06(pid, mine[-1])
                except (IndexError, ValueError, TypeError):  # a malformed reply: keep it raw
                    name, dec = f"{mode} {pid:02X}", None
                out.append(_row(request, mode, pid, hdr, name, mine, dec))
            if other:  # a refusal (7F) or anything unexpected: never dropped
                out.append(_row(request, mode, pid, hdr, "Other reply (not decoded)", other))
    return out


def supported(raw):
    """{"01" | "06" | "09": {ECU: [id hex, ...]}} from the supported-list replies in `raw`, sorted."""
    out = {}
    for request, lines in (raw or {}).items():
        m = REQUEST_RE.match(request or "")
        if not m or int(m.group(2), 16) % 0x20:
            continue
        mode, base = m.group(1), int(m.group(2), 16)
        for hdr, msgs in ecu_messages(lines).items():
            for p in msgs:
                if p[:2] != [MODES[mode], base]:
                    continue
                d = p[3:7] if mode == "09" and header_kind(hdr) == "noncan" else p[2:6]
                if len(d) < 4:
                    continue
                got = out.setdefault(mode, {}).setdefault(ecu_name(hdr), set())
                got |= supported_bits(base, d)
    return {
        mode: {e: [f"{x:02X}" for x in sorted(ids)] for e, ids in sorted(per.items())}
        for mode, per in sorted(out.items())
    }


# ----------------------------------------------------------------------------------- what a buyer looks at
# (label, mode, ids): the items the scan's "Car shopping" section shows, each "not supported" when no ECU lists it.
SHOPPING = [
    ("Odometer", "01", ["A6"]),
    ("Engine run time", "01", ["7F"]),
    ("Time run with MIL on", "01", ["4D"]),
    ("Monitors this drive", "01", ["41"]),
    ("Fuel type", "01", ["51"]),
    ("OBD standard", "01", ["1C"]),
    ("ECU name", "09", ["0A"]),
    ("CVN", "09", ["06"]),
    ("Monitor run counts", "09", ["08", "0B"]),  # spark or compression layout
]
NOT_SUPPORTED = "not supported"
RAW_HEADING = "## Raw replies (every OBD request, headers on)"
NOT_DECODED_NOTE = "raw only (not decoded yet; the bytes are saved, so a later version can decode this scan)"


def rows_for(rec, mode, id_):
    return [r for r in (rec or {}).get("values") or [] if r["mode"] == mode and r["id"] == id_]


def is_supported(rec, mode, id_):
    return any(id_ in ids for ids in ((rec or {}).get("supported") or {}).get(mode, {}).values())


VIN_YEARS = "ABCDEFGHJKLMNPRSTVWXY123456789"  # VIN position 10, model years 1980 (A) to 2009 (9), then again from 2010


def model_year(vin, taken_year):
    """Model year from VIN position 10: the latest year with that code not after the year the scan was taken plus
    one. None when the VIN is missing, masked or the code isn't a year code."""
    if not vin or len(vin) != 17 or vin[9] not in VIN_YEARS:
        return None
    y = 1980 + VIN_YEARS.index(vin[9])
    while y + 30 <= (taken_year or 0) + 1:
        y += 30
    return y


IUPR_LOW_PER_YEAR = 100  # ignition cycles a year: normal driving passes this within weeks


def flags(rec):
    """Plain hints for a buyer, from the scan record alone. One rule so far:

    iupr_low: an ECU's ignition cycle counter (Mode 09 IUPR, 08 or 0B) is under IUPR_LOW_PER_YEAR for each year of
    the car's age (model year from the VIN; counted as one year when the VIN gives no year, or the car is this
    year's). The counters climb every time the car is started, and go back to zero when the ECU's memory is cleared
    (battery off, a reflash, some code clears). A low count on an older car means that happened recently: codes or
    memory recently cleared. It is a hint to ask about, never a verdict."""
    out = []
    year = int(rec["taken_at"][:4]) if re.match(r"\d{4}", (rec or {}).get("taken_at") or "") else None
    my = model_year(rec.get("vin"), year)
    age = max(1, year - my) if my and year else 1
    for r in rec.get("values") or []:
        if r["mode"] != "09" or r["id"] not in ("08", "0B") or not r.get("parts"):
            continue
        ign = (r["parts"].get("ignition_cycles") or {}).get("value")
        if not isinstance(ign, float) or ign >= IUPR_LOW_PER_YEAR * age:
            continue
        car = f"a {my} model year car (about {age} year{'s' if age != 1 else ''} old)" if my else "a car of unknown age"
        out.append(
            {
                "flag": "iupr_low",
                "ecu": r["ecu"],
                "text": (
                    f"{r['ecu']} monitor run counts are low for the car's age: {int(ign)} ignition cycles on {car}. "
                    "Codes or memory were likely cleared recently. A hint, not a verdict: ask why."
                ),
            }
        )
    return out


def derive(rec):
    """Fill rec's supported, values and flags from rec["raw_replies"] (a record without raw_replies, a scan from
    before they were saved, is left as it is)."""
    if "raw_replies" not in rec:
        return rec
    rec["supported"] = supported(rec["raw_replies"])
    rec["values"] = values(rec["raw_replies"])
    rec["flags"] = flags(rec)
    return rec


# ----------------------------------------------------------------------------------- markdown
def _fmt(v, units):
    if v is None:
        return "n/a"
    if isinstance(v, float) and v.is_integer() and units in ("count", "second", "minute"):
        v = int(v)
    return f"{v}{' ' + units if units else ''}"


def _text(row):
    if not row["decoded"]:
        return f"{NOT_DECODED_NOTE}: {' | '.join(row['raw'])}"
    if row.get("parts"):
        return "; ".join(f"{k}: {_fmt(v['value'], v['units'])}" for k, v in row["parts"].items())
    return _fmt(row["value"], row["units"])


def markdown(rec):
    """The scan's lines for every value, the car-shopping summary and the raw replies (from_markdown reads the raw
    replies back and decodes them again, so the .md alone rebuilds all of this)."""
    out = ["", "## Every supported value"]
    sup = rec.get("supported") or {}
    for mode, label in (("01", "Mode 01 PIDs"), ("06", "Mode 06 MIDs"), ("09", "Mode 09 info types")):
        per = sup.get(mode) or {}
        out.append(f"Supported {label}: " + ("; ".join(f"{e}: {' '.join(ids)}" for e, ids in per.items()) or "none"))
    for mode in ("01", "09", "06"):
        rows = [r for r in rec.get("values") or [] if r["mode"] == mode and int(r["id"], 16) % 0x20]
        if rows:
            out.append(f"Mode {mode}:")
            rows.sort(key=lambda r: (r["id"], r["ecu"]))
            out += [f"  {r['ecu']:6s} {r['mode']} {r['id']}  {r['name']}: {_text(r)}" for r in rows]
    out += ["", "## Car shopping"]
    for label, mode, ids in SHOPPING:
        rows = [r for i in ids for r in rows_for(rec, mode, i)]
        where = " / ".join(f"{mode} {i}" for i in ids)
        if rows:
            txt = "; ".join(f"{r['ecu']}: {_text(r)}" for r in rows)
        elif any(is_supported(rec, mode, i) for i in ids):
            txt = "supported, but no answer"
        else:
            txt = NOT_SUPPORTED
        out.append(f"  {label} ({where}): {txt}")
    fl = rec.get("flags") or []
    out += [f"Flag: {f['text']}" for f in fl] or ["Flags: none"]
    out += ["", RAW_HEADING]
    out += [f"  {req}: {lines}" for req, lines in (rec.get("raw_replies") or {}).items()]
    return out
