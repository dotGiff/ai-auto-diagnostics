"""Every OBD value a scan reads, decoded from the reply lines the scan saved (SAE J1979 / ISO 15031-5). Pure: no
I/O, stdlib only.

`autodiag scan` keeps every OBD request it sends with headers on and the lines that came back (`raw_replies` in
the scan record). Everything here is worked out from those lines alone, so a saved scan can be decoded again later,
without the car, when a decoder is added or fixed:

    supported(raw)  {"01": {ECU: ["01", "03", ...]}, "06": {...}, "09": {...}}: what each ECU says it supports
    values(raw)     [row], one per ECU per request it answered (modes 01, 06 and 09), plus one for any refusal
    flags(rec)      [flag], plain hints for a car buyer (monitor run counts low for the car's age)

A row: {"request": "010C", "mode": "01", "id": "0C", "ecu": "PCM", "name": "Engine speed", "raw": ["41 0C 0A 8A"]
(the ECU's messages, as hex), "decoded": bool, "value": float | str | None, "units": str | None, and "parts":
{name: {"value", "units"}} when the value has more than one field, or one field that isn't the PID's first}. A
reply nothing here can decode yet (a PID with no decoder, a refusal, a short message) is still a row: decoded
false, value null, its raw bytes kept.

Formulas are written from SAE J1979 (Mode 01 PIDs, Mode 09 info types, the IUPR layouts). PIDs the scan and the
logger already decode take their formula from autodiag.j1979. PIDs whose layout is not written down here yet stay
raw-only rows; NOT_DECODED_NOTE says so in the scan.
"""

from __future__ import annotations

import re

from autodiag import class2_mode06
from autodiag.j1979 import (
    FUEL_STATUS,
    PIDS,
    SCAN_PIDS,
    Value,
    dtc_code,
    kpa,
    monitor_tests,
    percent,
    readiness,
    supported_bits,
    temp,
    trim,
    u16,
)
from autodiag.scan_data import MID_NAMES, NOT_READ, ecu_messages, ecu_name, header_kind, m6_status, qty

MODES = {"01": 0x41, "06": 0x46, "09": 0x49}  # the modes `values` decodes, and their positive reply byte


def s16(a, b):
    v = u16(a, b)
    return v - 0x10000 if v & 0x8000 else v


# ----------------------------------------------------------------------------------- Mode 01 field decoders
def count(n):
    return Value(n, "count")


def torque_pct(x):
    return Value(x - 125, "percent")


def b1(i, fn):
    """Field: the one-byte decoder fn applied to data byte i."""
    return lambda d: fn([d[i]])


def w(i, scale, units, offset=0):
    """Field: data bytes i and i+1 as an unsigned 16-bit count, times scale, plus offset."""
    return lambda d: Value(round(u16(d[i], d[i + 1]) * scale + offset, 6), units)


def sw(i, scale, units):
    """Field: data bytes i and i+1 as a signed 16-bit count, times scale."""
    return lambda d: Value(round(s16(d[i], d[i + 1]) * scale, 6), units)


class Reported(dict):
    """gated's fields. partial: the layout's first field isn't reported, so a lone field keeps its name in the row."""

    partial = False


def gated(*fields, other=0):
    """A PID whose byte A says which fields the ECU reports (bit set = field present). fields: (bit, name, decoder
    of the whole data). other: bits J1979 defines for fields not decoded here. A bit outside both is a layout this
    table doesn't know, so the reply stays raw only (ValueError)."""
    known = other
    for bit, _, _ in fields:
        known |= 1 << bit

    def dec(d):
        if d[0] & ~known:
            raise ValueError(f"support bits {d[0]:02X} not in this layout")
        out = Reported((name, fn(d)) for bit, name, fn in fields if d[0] >> bit & 1)
        out.partial = fields[0][1] not in out
        return out or "no fields reported"

    return dec


# Oxygen sensor locations, bit 0 first. PID 13 layout: 2 banks of 4 sensors. PID 1D layout: 4 banks of 2 sensors.
# PIDs 14-1B, 24-2B and 34-3B name their sensor by the layout the ECU supports (1D when it lists 1D).
O2_LOCATIONS_13 = [f"B{b}S{s}" for b in (1, 2) for s in (1, 2, 3, 4)]
O2_LOCATIONS_1D = [f"B{b}S{s}" for b in (1, 2, 3, 4) for s in (1, 2)]
O2_PIDS = {p for base in (0x14, 0x24, 0x34) for p in range(base, base + 8)}


def o2_present(names):
    return lambda d: " ".join(n for i, n in enumerate(names) if d[0] >> i & 1) or "none"


def o2_narrow(d):
    # A: voltage (0.005 V a bit); B: short term fuel trim for this sensor, FF = sensor not used in trim
    return {"voltage": Value(d[0] / 200, "volt"), "short_term_fuel_trim": None if d[1] == 0xFF else trim([d[1]])}


def o2_wide_v(d):
    return {"equivalence_ratio": w(0, 2 / 65536, "ratio")(d), "voltage": w(2, 8 / 65536, "volt")(d)}


def o2_wide_ma(d):
    return {
        "equivalence_ratio": w(0, 2 / 65536, "ratio")(d),
        "current": Value(u16(d[2], d[3]) / 256 - 128, "milliampere"),
    }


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
    17: "Engine manufacturer diagnostics (EMD)",
    18: "Engine manufacturer diagnostics enhanced (EMD+)",
    19: "Heavy duty OBD, child or partial (HD OBD-C)",
    20: "Heavy duty OBD (HD OBD)",
    21: "World wide harmonized OBD (WWH OBD)",
    23: "Heavy duty Euro OBD stage I without NOx control (HD EOBD-I)",
    24: "Heavy duty Euro OBD stage I with NOx control (HD EOBD-I N)",
    25: "Heavy duty Euro OBD stage II without NOx control (HD EOBD-II)",
    26: "Heavy duty Euro OBD stage II with NOx control (HD EOBD-II N)",
    28: "Brazil OBD phase 1 (OBDBr-1)",
    29: "Brazil OBD phase 2 (OBDBr-2)",
    30: "Korean OBD (KOBD)",
    31: "India OBD I (IOBD I)",
    32: "India OBD II (IOBD II)",
    33: "Heavy duty Euro OBD (HD EOBD-IV)",
}
OBD_STANDARDS.update({n: f"reserved ({n:02X})" for n in (14, 15, 16, 22, 27)})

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

EMISSION_REQUIREMENTS = {  # 01 5F
    0x0E: "Heavy duty vehicles (EURO IV) B1",
    0x0F: "Heavy duty vehicles (EURO V) B2",
    0x10: "Heavy duty vehicles (EURO EEV) C",
}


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


def monitors_this_drive(d, compression=None):
    """01 41: same layout as 01 01 bytes B-D, read as "enabled this drive cycle" and "not complete this drive
    cycle". Byte A is reserved. The ignition type (spark or compression) is defined in 01 01 byte B bit 3, so
    compression comes from that ECU's 01 01 reply; None (no 01 01 saved) falls back to the same bit here."""
    b = d[1] if compression is None else (d[1] & ~0x08) | (0x08 if compression else 0)
    r = readiness([0, b, d[2], d[3]])
    done = sum(r.monitors.values())
    out = {"summary": f"{done} of {len(r.monitors)} enabled monitors complete this drive"}
    out.update({k: "complete" if ok else "incomplete" for k, ok in r.monitors.items()})
    return out


# 01 7F: byte A says which totals are reported (bit 0 total, bit 1 idle, bit 2 with PTO), then three 4-byte counts
run_time = gated(
    *[
        (i, n, lambda d, i=i: Value(int.from_bytes(bytes(d[1 + 4 * i : 5 + 4 * i]), "big"), "second"))
        for i, n in enumerate(["total", "idle", "pto"])
    ]
)


def max_values(d):
    return {
        "equivalence_ratio": Value(d[0], "ratio"),
        "oxygen_sensor_voltage": Value(d[1], "volt"),
        "oxygen_sensor_current": Value(d[2], "milliampere"),
        "intake_manifold_pressure": Value(d[3] * 10, "kilopascal"),
    }


def bitmap_text(base):
    return lambda d: " ".join(f"{p:02X}" for p in sorted(supported_bits(base, d))) or "none"


def nte(what):
    """01 7D / 7E: not-to-exceed control area status, one bit each."""
    bits = [
        "inside the control area",
        "outside the control area",
        "inside the manufacturer-specific carve-out area",
        f"NTE deficiency for {what} active",
    ]
    return lambda d: ", ".join(t for i, t in enumerate(bits) if d[0] >> i & 1) or "none"


# Units for the logger's Mode 01 formulas (autodiag.j1979.PIDS), which return plain numbers.
LOGGER_UNITS = {
    0x0E: "degree",
    0x0F: "degree_Celsius",
    0x11: "percent",
    0x1F: "second",
    0x2E: "percent",
    0x2F: "percent",
    0x32: "pascal",
    0x33: "kilopascal",
    0x3C: "degree_Celsius",
    0x44: "ratio",
    0x53: "kilopascal",
    0x54: "pascal",
}


def shared(pid, like=None):
    """The formula autodiag.j1979 already has for pid: the scan snapshot's (SCAN_PIDS), else the logger's (PIDS)
    with its units. like: another PID with the same formula (catalyst temperatures 3D-3F use 3C's)."""
    for p, dec in SCAN_PIDS.values():
        if p == pid:
            return dec
    fn, units = PIDS[like or pid][2], LOGGER_UNITS[like or pid]
    return lambda d: Value(fn(d), units)


def two_banks(names):
    return lambda d: {names[0]: trim([d[0]]), names[1]: trim([d[1]])}


def pct_fields(*names):
    return [(i, n, b1(1 + i, percent)) for i, n in enumerate(names)]


# pid -> (name, data bytes, decoder). A decoder gets exactly that many bytes and returns a Value, a str, or a dict
# of named fields (the first field is the row's value). {loc} in a name is the oxygen sensor's location.
MODE01 = {
    0x01: ("Monitor status since codes cleared", 4, monitors_since_clear),
    0x02: ("Freeze frame trouble code", 2, lambda d: dtc_code(d[0], d[1])),
    0x03: ("Fuel system status", 2, fuel_system),
    0x04: ("Calculated engine load", 1, shared(0x04)),
    0x05: ("Engine coolant temperature", 1, shared(0x05)),
    0x06: ("Short term fuel trim, bank 1", 1, shared(0x06)),
    0x07: ("Long term fuel trim, bank 1", 1, shared(0x07)),
    0x08: ("Short term fuel trim, bank 2", 1, shared(0x08)),
    0x09: ("Long term fuel trim, bank 2", 1, shared(0x09)),
    0x0A: ("Fuel pressure (gauge)", 1, lambda d: Value(d[0] * 3, "kilopascal")),
    0x0B: ("Intake manifold absolute pressure", 1, shared(0x0B)),
    0x0C: ("Engine speed", 2, shared(0x0C)),
    0x0D: ("Vehicle speed", 1, shared(0x0D)),
    0x0E: ("Timing advance", 1, shared(0x0E)),
    0x0F: ("Intake air temperature", 1, shared(0x0F)),
    0x10: ("Mass air flow rate", 2, shared(0x10)),
    0x11: ("Throttle position", 1, shared(0x11)),
    0x12: ("Commanded secondary air status", 1, enum(SECONDARY_AIR)),
    0x13: ("Oxygen sensors present (2 banks)", 1, o2_present(O2_LOCATIONS_13)),
    0x1C: ("OBD standard", 1, enum(OBD_STANDARDS)),
    0x1D: ("Oxygen sensors present (4 banks)", 1, o2_present(O2_LOCATIONS_1D)),
    0x1E: ("Auxiliary input status", 1, lambda d: "PTO active" if d[0] & 1 else "PTO not active"),
    0x1F: ("Run time since engine start", 2, shared(0x1F)),
    0x21: ("Distance traveled with MIL on", 2, shared(0x21)),
    0x22: ("Fuel rail pressure (relative to manifold vacuum)", 2, lambda d: Value(u16(*d) * 0.079, "kilopascal")),
    0x23: ("Fuel rail gauge pressure", 2, lambda d: Value(u16(*d) * 10, "kilopascal")),
    0x2C: ("Commanded EGR", 1, percent),
    0x2D: ("EGR error", 1, trim),
    0x2E: ("Commanded evaporative purge", 1, shared(0x2E)),
    0x2F: ("Fuel tank level", 1, shared(0x2F)),
    0x30: ("Warm-ups since codes cleared", 1, shared(0x30)),
    0x31: ("Distance traveled since codes cleared", 2, shared(0x31)),
    0x32: ("Evap system vapor pressure", 2, shared(0x32)),
    0x33: ("Absolute barometric pressure", 1, shared(0x33)),
    0x41: ("Monitor status this drive cycle", 4, monitors_this_drive),
    0x42: ("Control module voltage", 2, shared(0x42)),
    0x43: ("Absolute load value", 2, lambda d: Value(u16(*d) * 100.0 / 255.0, "percent")),
    0x44: ("Commanded air-fuel equivalence ratio", 2, shared(0x44)),
    0x45: ("Relative throttle position", 1, percent),
    0x46: ("Ambient air temperature", 1, temp),
    0x47: ("Absolute throttle position B", 1, percent),
    0x48: ("Absolute throttle position C", 1, percent),
    0x49: ("Accelerator pedal position D", 1, percent),
    0x4A: ("Accelerator pedal position E", 1, percent),
    0x4B: ("Accelerator pedal position F", 1, percent),
    0x4C: ("Commanded throttle actuator", 1, percent),
    0x4D: ("Time run with MIL on", 2, shared(0x4D)),
    0x4E: ("Time since codes cleared", 2, shared(0x4E)),
    0x4F: ("Maximum values (ratio, O2 voltage, O2 current, intake pressure)", 4, max_values),
    0x50: ("Maximum air flow rate", 4, lambda d: Value(d[0] * 10, "gps")),
    0x51: ("Fuel type", 1, enum(FUEL_TYPES)),
    0x52: ("Ethanol fuel", 1, percent),
    0x53: ("Absolute evap system vapor pressure", 2, shared(0x53)),
    0x54: ("Evap system vapor pressure (wide range)", 2, shared(0x54)),
    0x55: ("Short term secondary O2 trim, banks 1 and 3", 2, two_banks(["bank_1", "bank_3"])),
    0x56: ("Long term secondary O2 trim, banks 1 and 3", 2, two_banks(["bank_1", "bank_3"])),
    0x57: ("Short term secondary O2 trim, banks 2 and 4", 2, two_banks(["bank_2", "bank_4"])),
    0x58: ("Long term secondary O2 trim, banks 2 and 4", 2, two_banks(["bank_2", "bank_4"])),
    0x59: ("Fuel rail absolute pressure", 2, lambda d: Value(u16(*d) * 10, "kilopascal")),
    0x5A: ("Relative accelerator pedal position", 1, percent),
    0x5B: ("Hybrid battery pack remaining life", 1, percent),
    0x5C: ("Engine oil temperature", 1, temp),
    0x5D: ("Fuel injection timing", 2, lambda d: Value(u16(*d) / 128 - 210, "degree")),
    0x5E: ("Engine fuel rate", 2, lambda d: Value(u16(*d) / 20, "liter / hour")),
    0x5F: ("Emission requirements the vehicle is designed to", 1, enum(EMISSION_REQUIREMENTS)),
    0x61: ("Driver's demand engine torque", 1, lambda d: torque_pct(d[0])),
    0x62: ("Actual engine torque", 1, lambda d: torque_pct(d[0])),
    0x63: ("Engine reference torque", 2, lambda d: Value(u16(*d), "newton_meter")),
    0x64: (
        "Engine torque data (idle, points 1 to 4)",
        5,
        lambda d: {
            k: torque_pct(x) for k, x in zip(["idle", "point_1", "point_2", "point_3", "point_4"], d, strict=True)
        },
    ),
    0x65: (
        "Auxiliary inputs and outputs",
        2,
        gated(
            (0, "power_take_off", lambda d: "active" if d[1] & 1 else "not active"),
            (1, "automatic_transmission", lambda d: "drive" if d[1] & 2 else "park or neutral"),
            (2, "manual_transmission", lambda d: "in gear" if d[1] & 4 else "neutral or clutch in"),
            (3, "glow_plug_lamp", lambda d: "on" if d[1] & 8 else "off"),
        ),
    ),
    0x66: (
        "Mass air flow sensors",
        5,
        gated((0, "sensor_a", w(1, 1 / 32, "gps")), (1, "sensor_b", w(3, 1 / 32, "gps"))),
    ),
    0x67: ("Engine coolant temperature sensors", 3, gated((0, "sensor_1", b1(1, temp)), (1, "sensor_2", b1(2, temp)))),
    0x68: (
        "Intake air temperature sensors",
        7,
        gated(*[(i, f"bank_{i // 3 + 1}_sensor_{i % 3 + 1}", b1(1 + i, temp)) for i in range(6)]),
    ),
    0x69: (
        "Commanded EGR and EGR error",
        7,
        gated(
            (0, "commanded_egr_a", b1(1, percent)),
            (1, "actual_egr_a", b1(2, percent)),
            (2, "egr_a_error", b1(3, trim)),
            (3, "commanded_egr_b", b1(4, percent)),
            (4, "actual_egr_b", b1(5, percent)),
            (5, "egr_b_error", b1(6, trim)),
        ),
    ),
    0x6A: (
        "Commanded diesel intake air flow and relative intake air flow position",
        5,
        gated(*pct_fields("commanded_a", "relative_position_a", "commanded_b", "relative_position_b")),
    ),
    0x6B: (
        "Exhaust gas recirculation temperature",
        5,
        gated(*[(i, f"bank_{i // 2 + 1}_sensor_{i % 2 + 1}", b1(1 + i, temp)) for i in range(4)]),
    ),
    0x6C: (
        "Commanded throttle actuator and relative throttle position",
        5,
        gated(*pct_fields("commanded_a", "relative_position_a", "commanded_b", "relative_position_b")),
    ),
    0x6D: (
        "Fuel pressure control system",
        11,
        gated(
            (0, "commanded_rail_pressure_a", w(1, 10, "kilopascal")),
            (1, "rail_pressure_a", w(3, 10, "kilopascal")),
            (2, "rail_temperature_a", b1(5, temp)),
            (3, "commanded_rail_pressure_b", w(6, 10, "kilopascal")),
            (4, "rail_pressure_b", w(8, 10, "kilopascal")),
            (5, "rail_temperature_b", b1(10, temp)),
        ),
    ),
    0x6E: (
        "Injection pressure control system",
        9,
        gated(
            *[
                (i, n, w(1 + 2 * i, 10, "kilopascal"))
                for i, n in enumerate(["commanded_a", "actual_a", "commanded_b", "actual_b"])
            ]
        ),
    ),
    0x6F: (
        "Turbocharger compressor inlet pressure",
        3,
        gated((0, "sensor_a", b1(1, kpa)), (1, "sensor_b", b1(2, kpa))),
    ),
    0x70: (
        "Boost pressure control",
        10,
        gated(
            *[
                (i, n, w(1 + 2 * i, 0.03125, "kilopascal"))
                for i, n in enumerate(["commanded_a", "sensor_a", "commanded_b", "sensor_b"])
            ],
            other=0x30,  # bits 4 and 5: the control status in byte J, not decoded here
        ),
    ),
    0x71: (
        "Variable geometry turbo control",
        6,
        gated(*pct_fields("commanded_a", "position_a", "commanded_b", "position_b"), other=0x30),  # status in F
    ),
    0x72: ("Wastegate control", 5, gated(*pct_fields("commanded_a", "position_a", "commanded_b", "position_b"))),
    0x73: (
        "Exhaust pressure",
        5,
        gated((0, "bank_1", w(1, 0.01, "kilopascal")), (1, "bank_2", w(3, 0.01, "kilopascal"))),
    ),
    0x74: (
        "Turbocharger speed",
        5,
        gated((0, "turbo_a", w(1, 10, "revolutions_per_minute")), (1, "turbo_b", w(3, 10, "revolutions_per_minute"))),
    ),
    0x77: (
        "Charge air cooler temperature",
        5,
        gated(*[(i, f"bank_{i // 2 + 1}_sensor_{i % 2 + 1}", b1(1 + i, temp)) for i in range(4)]),
    ),
    0x7C: (
        "Diesel particulate filter temperature",
        9,
        gated(
            *[
                (i, n, w(1 + 2 * i, 0.1, "degree_Celsius", -40))
                for i, n in enumerate(["bank_1_inlet", "bank_1_outlet", "bank_2_inlet", "bank_2_outlet"])
            ]
        ),
    ),
    0x7D: ("NOx NTE control area status", 1, nte("NOx")),
    0x7E: ("PM NTE control area status", 1, nte("PM")),
    0x7F: ("Engine run time", 13, run_time),
    0x84: ("Manifold surface temperature", 1, temp),
    0x87: (
        "Intake manifold absolute pressure sensors",
        5,
        gated((0, "sensor_a", w(1, 1 / 32, "kilopascal")), (1, "sensor_b", w(3, 1 / 32, "kilopascal"))),
    ),
    0x8D: ("Throttle position G", 1, percent),
    0x8E: ("Engine friction torque", 1, lambda d: torque_pct(d[0])),
    0x9D: (
        "Engine and vehicle fuel rate",
        4,
        lambda d: {"engine": w(0, 0.02, "gps")(d), "vehicle": w(2, 0.02, "gps")(d)},
    ),
    0x9E: ("Engine exhaust flow rate", 2, w(0, 0.2, "kilogram / hour")),
    0xA2: ("Cylinder fuel rate", 2, w(0, 1 / 32, "milligram / stroke")),
    0xA4: (
        "Transmission actual gear",
        4,
        gated((1, "gear", lambda d: d[1] >> 4), (1, "gear_ratio", w(2, 0.001, "ratio"))),
    ),
    0xA5: ("Commanded diesel exhaust fluid dosing", 4, gated((0, "dosing", lambda d: Value(d[1] / 2, "percent")))),
    0xA6: ("Odometer", 4, lambda d: Value(int.from_bytes(bytes(d), "big") / 10, "kilometer")),
}
for _i in range(8):
    MODE01[0x14 + _i] = ("Oxygen sensor {loc} voltage", 2, o2_narrow)
    MODE01[0x24 + _i] = ("Oxygen sensor {loc} wide range (voltage)", 4, o2_wide_v)
    MODE01[0x34 + _i] = ("Oxygen sensor {loc} wide range (current)", 4, o2_wide_ma)
for _i, _loc in enumerate(["B1S1", "B2S1", "B1S2", "B2S2"]):
    MODE01[0x3C + _i] = (f"Catalyst temperature {_loc}", 2, shared(0x3C + _i, like=0x3C))
for _bank, _pid in ((1, 0x75), (2, 0x76)):  # turbocharger A, B
    MODE01[_pid] = (
        f"Turbocharger {'AB'[_bank - 1]} temperature",
        7,
        gated(
            (0, "compressor_inlet", b1(1, temp)),
            (1, "compressor_outlet", b1(2, temp)),
            (2, "turbine_inlet", w(3, 0.1, "degree_Celsius", -40)),
            (3, "turbine_outlet", w(5, 0.1, "degree_Celsius", -40)),
        ),
    )
for _bank, _pid in ((1, 0x78), (2, 0x79)):
    MODE01[_pid] = (
        f"Exhaust gas temperature, bank {_bank}",
        9,
        gated(*[(i, f"sensor_{i + 1}", w(1 + 2 * i, 0.1, "degree_Celsius", -40)) for i in range(4)]),
    )
for _bank, _pid in ((1, 0x7A), (2, 0x7B)):
    MODE01[_pid] = (
        f"Diesel particulate filter, bank {_bank}",
        7,
        gated(
            (0, "delta_pressure", sw(1, 0.01, "kilopascal")),
            (1, "inlet_pressure", w(3, 0.01, "kilopascal")),
            (2, "outlet_pressure", w(5, 0.01, "kilopascal")),
        ),
    )
for _base in range(0, 0x100, 0x20):
    MODE01[_base] = (f"PIDs supported {_base + 1:02X}-{_base + 0x20:02X}", 4, bitmap_text(_base))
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
    0x0D: ("Engine serial number", None, ascii_text),  # ASCII, read as one block (padding dropped)
    0x0F: ("Exhaust regulation or type approval number", None, ascii_text),
}
COUNT_TYPES = {0x01, 0x03, 0x05, 0x07, 0x09}  # one byte, the number of messages the next info type takes (non-CAN)


def mode09_body(hdr, msgs, it):
    """The data an ECU sent for info type `it`, after 49 <it>: CAN, one message 49 it NN data (NN, the item count,
    is dropped); non-CAN, one message per 4 bytes, 49 it <seq> d d d d, joined in seq order (a seq sent twice
    counts once, the last copy). Bitmaps and the message counts carry no NN on CAN."""
    mine = [p for p in msgs if len(p) >= 3 and p[0] == 0x49 and p[1] == it]
    if not mine:
        return None
    if header_kind(hdr) == "noncan":
        if it % 0x20 == 0 or it in COUNT_TYPES:
            return mine[-1][3:] if it % 0x20 == 0 else mine[-1][2:]
        by_seq = {p[2]: p for p in mine}
        return [b for seq in sorted(by_seq) for b in by_seq[seq][3:]]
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
        parts = {k: qty(v) for k, v in decoded.items()}
        first = next(iter(parts.values()), {"value": None, "units": None})
        row.update(value=first["value"], units=first["units"])
        if len(parts) > 1 or getattr(decoded, "partial", False):
            row["parts"] = parts
    else:
        row.update(qty(decoded))
    return row


def name_of(mode, id_, o2_layout_1d=False):
    """The row name for one request: the table's name, else a plain one ("PID 83"). o2_layout_1d: the ECU lists
    PID 1D, so its oxygen sensor PIDs follow the 4-bank layout."""
    if mode == "01":
        name = MODE01.get(id_, (f"PID {id_:02X}",))[0]
        if id_ in O2_PIDS:
            name = name.format(loc=(O2_LOCATIONS_1D if o2_layout_1d else O2_LOCATIONS_13)[(id_ & 0x0F) - 4])
        return name
    if id_ % 0x20 == 0:
        what = {"06": "MIDs", "09": "Info types"}[mode]
        return f"{what} supported {id_ + 1:02X}-{id_ + 0x20:02X}"
    if mode == "09":
        return MODE09.get(id_, (f"Info type {id_:02X}",))[0]
    return MID_NAMES.get(id_, f"MID {id_:02X}")


def _decode01(pid, data, compression=None):
    """Decoded value of one Mode 01 reply's data, or None (no decoder, or short). compression: 01 41 only, the
    ignition type from the same ECU's 01 01 (None when not saved)."""
    _, n, fn = MODE01.get(pid, (None, None, None))
    if fn is None or len(data) < n:
        return None
    d = list(data[:n])
    return monitors_this_drive(d, compression) if pid == 0x41 else fn(d)


def _decode09(it, hdr, msgs):
    body = mode09_body(hdr, msgs, it)
    if it % 0x20 == 0:
        return bitmap_text(it)(body) if body is not None and len(body) >= 4 else None
    _, size, fn = MODE09.get(it, (None, None, None))
    if fn is None or not body:
        return None
    if size:
        rs = records(body, size)
        return fn(rs) if rs else None
    return fn(body)


def _decode06(mid, msg):
    """One ECU's Mode 06 reply to one MID -> a summary string and one text part per test."""
    if mid % 0x20 == 0:
        return bitmap_text(mid)(msg[2:6]) if len(msg) >= 6 else None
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
        return None
    summary = f"{len(parts)} test{'s' if len(parts) != 1 else ''}: " + ", ".join(f"{v} {k}" for k, v in counts.items())
    return {"summary": summary, **parts}


def values(raw):
    """[row] from {request: [reply lines]} (headers on): every ECU message to a mode 01, 06 or 09 request, decoded
    where a decoder exists, raw-only otherwise. Requests in their saved order, ECUs by header."""
    raw = raw or {}
    layout_1d = {e for e, ids in supported(raw).get("01", {}).items() if "1D" in ids}
    compression = {  # the ignition type each ECU gives in 01 01 byte B bit 3 (for 01 41)
        h: bool(p[3] & 0x08)
        for h, ms in ecu_messages(raw.get("0101") or []).items()
        for p in ms
        if len(p) >= 4 and p[:2] == [0x41, 0x01]
    }
    out = []
    for request, lines in raw.items():
        m = REQUEST_RE.match(request or "")
        if not m:
            continue
        mode, pid = m.group(1), int(m.group(2), 16)
        for hdr, msgs in sorted(ecu_messages(lines).items()):
            mine = [p for p in msgs if len(p) >= 2 and p[0] == MODES[mode] and p[1] == pid]
            pending = [0x7F, int(mode, 16), 0x78]  # "response pending": the real answer follows
            other = [p for p in msgs if p and p not in mine and not (mine and p[:3] == pending)]
            if mine:
                class2 = mode == "06" and header_kind(hdr) == "noncan"
                if class2:  # only a GM Class 2 car is asked this off CAN
                    name = class2_mode06.TIDS.get(pid, f"TID {pid:02X}")
                else:
                    name = name_of(mode, pid, ecu_name(hdr) in layout_1d)
                try:
                    if mode == "01":
                        dec = _decode01(pid, mine[-1][2:], compression.get(hdr))
                    elif mode == "09":
                        dec = _decode09(pid, hdr, mine)
                    else:  # Class 2 records are decoded in class2_mode06, not by the CAN layout
                        dec = None if class2 else _decode06(pid, mine[-1])
                except (IndexError, ValueError, TypeError):  # a malformed reply or unknown layout: keep it raw
                    dec = None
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
NORTH_AMERICA = "12345"  # VIN position 1 for cars built for North America (US, Canada, Mexico)
# North American WMIs (VIN positions 1 to 3) of makers that build only vehicles the position 7 rule doesn't cover
# (49 CFR 565.15: passenger cars, MPVs and trucks of 10,000 lb GVWR or less; not motorcycles, heavy trucks,
# buses or trailers). Only WMIs known to carry no car or light truck: anything else keeps the rule.
NOT_LIGHT_VEHICLE_WMIS = frozenset(
    {
        "1HD",  # Harley-Davidson motorcycles
        "5HD",  # Harley-Davidson motorcycles
        "56K",  # Indian motorcycles
        "5VP",  # Victory motorcycles
        "1FU",  # Freightliner heavy trucks
        "1FV",  # Freightliner heavy trucks
        "4UZ",  # Freightliner custom chassis (motorhomes, buses)
        "1XK",  # Kenworth heavy trucks
        "1XP",  # Peterbilt heavy trucks
        "1M1",  # Mack heavy trucks
        "1M2",  # Mack heavy trucks
        "4V4",  # Volvo heavy trucks
        "1HT",  # International heavy trucks
        "3HS",  # International heavy trucks
        "1BA",  # Blue Bird buses
    }
)


def light_vehicle(vin):
    """Whether VIN position 7 picks the model-year cycle for this North American VIN: True for cars and light trucks
    (any WMI not listed in NOT_LIGHT_VEHICLE_WMIS), False for a known motorcycle, heavy truck or bus maker, or a small
    maker (position 3 is 9: the WMI goes on in positions 12 to 14, so the VIN alone doesn't say what it is), or a VIN
    too short to have a WMI."""
    wmi = (vin or "")[:3].upper()
    return len(wmi) == 3 and wmi[2] != "9" and wmi not in NOT_LIGHT_VEHICLE_WMIS


def model_year(vin, taken_year):
    """Model year from VIN position 10. On a North American car or light truck VIN (position 1 is 1 to 5, see
    light_vehicle), position 7 picks the 30-year cycle: a digit means 1980 to 2009, a letter 2010 or later (49 CFR
    565.15). Otherwise (other markets, motorcycles, heavy trucks, buses, small makers, or position 7 masked) it is the
    latest year with that code not after the year the scan was taken plus one. None when the VIN is missing, masked
    at position 10 or the code isn't a year code."""
    vin = (vin or "").upper()
    if len(vin) != 17 or vin[9] not in VIN_YEARS:
        return None
    y = 1980 + VIN_YEARS.index(vin[9])
    rule = vin[0] in NORTH_AMERICA and light_vehicle(vin)
    if rule and vin[6].isdigit():
        return y
    if rule and vin[6].isalpha():
        y += 30
    while y + 30 <= (taken_year or 0) + 1:
        y += 30
    return y


IUPR_LOW_PER_YEAR = 100  # ignition cycles a year: normal driving passes this within weeks


def flags(rec):
    """Plain hints for a buyer, from the scan record alone. One rule so far:

    iupr_low: an ECU's ignition cycle counter (Mode 09 IUPR, 08 or 0B) is under IUPR_LOW_PER_YEAR for each year of
    the car's age (model year from the VIN; checked as one year old when the VIN gives no year). A car whose model
    year is the scan's year or later is never flagged: it is too new for any count to be low. The counters climb
    every time the car is started. A low count on an older car means the counters were reset: a reflash or a replaced
    computer, or on cars that keep them in keep-alive memory a power loss (CARB 13 CCR 1968.2). Clearing codes does
    not reset them. It is a hint to ask about, never a verdict."""
    out = []
    if "mode09" in ((rec or {}).get("not_read") or []):  # the VIN wasn't read: the car's age is unknown, not absent
        return out
    year = int(rec["taken_at"][:4]) if re.match(r"\d{4}", (rec or {}).get("taken_at") or "") else None
    my = model_year(rec.get("vin"), year) if year else None
    if my and my >= year:
        return out
    age = year - my if my else 1
    if my:
        car = f"a {my} model year car (about {age} year{'s' if age != 1 else ''} old)"
    else:
        car = "a car of unknown age (no model year in the VIN, so checked as if one year old)"
    for r in rec.get("values") or []:
        if r["mode"] != "09" or r["id"] not in ("08", "0B") or not r.get("parts"):
            continue
        ign = (r["parts"].get("ignition_cycles") or {}).get("value")
        if not isinstance(ign, float) or ign >= IUPR_LOW_PER_YEAR * age:
            continue
        out.append(
            {
                "flag": "iupr_low",
                "ecu": r["ecu"],
                "text": (
                    f"{r['ecu']} monitor run counts are low for the car's age: {int(ign)} ignition cycles on {car}. "
                    "The counters may have been reset: the engine computer reflashed or replaced, or on some cars a "
                    "power loss. Clearing codes does not reset them. "
                    "A hint, not a verdict: ask why."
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
    if isinstance(v, float) and v.is_integer() and units in (None, "count", "second", "minute"):
        v = int(v)
    return f"{v}{' ' + units if units else ''}"


def _refusal(msg):
    b = msg.split()
    return len(b) >= 3 and b[0] == "7F"


IUPR_WORDS = {"egr": "EGR", "vvt": "VVT", "nmhc": "NMHC", "nox": "NOx", "pm": "PM"}  # the rest: plain lowercase


def is_iupr_row(row):
    return row.get("mode") == "09" and row.get("id") in ("08", "0B") and bool(row.get("parts"))


def _iupr_label(name):
    """catalyst_bank_1 -> Catalyst bank 1, egr_vvt -> EGR/VVT, nox_catalyst -> NOx catalyst."""
    words = " ".join(IUPR_WORDS.get(w, w) for w in name.split("_")).replace("EGR VVT", "EGR/VVT")
    return words[:1].upper() + words[1:]


def _iupr_head(row):
    """A monitor run counts row's own counters: ignition cycles and OBD monitoring conditions met."""
    p = row["parts"]
    bits = [
        f"{_fmt(p[k]['value'], None)} {what}"
        for k, what in (("ignition_cycles", "ignition cycles"), ("obd_conditions", "times OBD conditions met"))
        if k in p
    ]
    return ", ".join(bits) or "no counters"


def iupr_lines(row, indent):
    """One line per monitor of a monitor run counts row (09 08 / 09 0B), in readable words: how often it completed
    and how often its conditions were met. Counters past the named ones are listed as Counter <n>."""
    p, out, seen = row["parts"], [], set()
    for k in p:
        m = re.fullmatch(r"(.+)_(completions|conditions)", k)
        if not m or k == "obd_conditions" or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        done, met = p.get(f"{m.group(1)}_completions"), p.get(f"{m.group(1)}_conditions")
        bits = [f"completed {_fmt(done['value'], None)}" if done else None]
        bits.append(f"conditions met {_fmt(met['value'], None)}" if met else None)
        out.append(f"{indent}{_iupr_label(m.group(1))}: {', '.join(b for b in bits if b)}")
    for k in p:
        m = re.fullmatch(r"counter_(\d+)", k)
        if m:
            out.append(f"{indent}Counter {m.group(1)}: {_fmt(p[k]['value'], None)}")
    return out


def _text(row):
    if not row["decoded"] and row["raw"] and all(_refusal(m) for m in row["raw"]):
        codes = ", ".join(sorted({m.split()[2] for m in row["raw"]}))
        if codes == "78":  # response pending, and the real answer never came: no answer, not a "no"
            return f"no answer (the ECU said response pending, 7F 78, then sent nothing): {' | '.join(row['raw'])}"
        return f"refused (negative reply 7F, code {codes}): {' | '.join(row['raw'])}"
    if not row["decoded"]:
        return f"{NOT_DECODED_NOTE}: {' | '.join(row['raw'])}"
    if is_iupr_row(row):  # the monitors follow on their own lines (iupr_lines)
        return _iupr_head(row)
    if row.get("parts"):
        return "; ".join(f"{k}: {_fmt(v['value'], v['units'])}" for k, v in row["parts"].items())
    if is_vin_row(row):  # shown with the last 6 only; the .json keeps the whole VIN (audit B-4)
        return _fmt(mask_vin(row["value"]), row["units"])
    return _fmt(row["value"], row["units"])


def is_vin_row(row):
    return row.get("mode") == "09" and row.get("id") == "02"


def mask_vin(value):
    """A VIN as autodiag shows it: every character but the last 6 masked with *."""
    if not isinstance(value, str) or not value:
        return value
    return "*" * max(len(value) - 6, 0) + value[-6:]


def masked_values(rows):
    """The values rows with any VIN shown as the last 6 (for output; the saved record keeps it whole)."""
    return [{**r, "value": mask_vin(r.get("value"))} if is_vin_row(r) else r for r in rows or []]


def markdown(rec):
    """The scan's lines for every value, the car-shopping summary and the raw replies (from_markdown reads the raw
    replies back and decodes them again, so the .md alone rebuilds all of this)."""
    out = ["", "## Every supported value"]
    sup = rec.get("supported") or {}
    stopped = "all_values" in (rec.get("not_read") or [])  # what wasn't read is unknown, never "none"
    none = NOT_READ if stopped else "none"
    for mode, label in (("01", "Mode 01 PIDs"), ("06", "Mode 06 MIDs"), ("09", "Mode 09 info types")):
        per = sup.get(mode) or {}
        out.append(f"Supported {label}: " + ("; ".join(f"{e}: {' '.join(ids)}" for e, ids in per.items()) or none))
    for mode in ("01", "09", "06"):
        rows = [r for r in rec.get("values") or [] if r["mode"] == mode and int(r["id"], 16) % 0x20]
        if rows:
            out.append(f"Mode {mode}:")
            rows.sort(key=lambda r: (r["id"], r["ecu"]))
            for r in rows:
                out.append(f"  {r['ecu']:6s} {r['mode']} {r['id']}  {r['name']}: {_text(r)}")
                if is_iupr_row(r):
                    out += iupr_lines(r, " " * 6)
    out += ["", "## Car shopping"]
    for label, mode, ids in SHOPPING:
        rows = [r for i in ids for r in rows_for(rec, mode, i)]
        where = " / ".join(f"{mode} {i}" for i in ids)
        if any(is_iupr_row(r) for r in rows):  # a long block: the counters on one line, a line per monitor
            out.append(f"  {label} ({where}):" + (f" {rows[0]['ecu']}: {_text(rows[0])}" if len(rows) == 1 else ""))
            for r in rows:
                if len(rows) > 1:
                    out.append(f"    {r['ecu']}: {_text(r)}")
                out += iupr_lines(r, " " * (4 if len(rows) == 1 else 6)) if is_iupr_row(r) else []
            continue
        if rows:
            txt = "; ".join(f"{r['ecu']}: {_text(r)}" for r in rows)
        elif stopped:
            txt = NOT_READ
        elif any(is_supported(rec, mode, i) for i in ids):
            txt = "supported, but no answer"
        else:
            txt = NOT_SUPPORTED
        out.append(f"  {label} ({where}): {txt}")
    fl = rec.get("flags") or []
    out += [f"Flag: {f['text']}" for f in fl] or [f"Flags: {'not checked, ' + NOT_READ if stopped else 'none'}"]
    out += ["", RAW_HEADING]
    out += [f"  {req}: {lines}" for req, lines in (rec.get("raw_replies") or {}).items()]
    return out
