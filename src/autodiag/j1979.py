"""SAE J1979 (ISO 15031-5) decoding for `autodiag scan`, pure: reply bytes in, values out. No I/O.

What it decodes: supported-PID and supported-MID bitmaps, readiness (01 01), the scan's live values and freeze
frame (modes 01 and 02), fuel system status, the freeze-frame trouble code, and Mode 06 test results with the
unit and scaling table (J1979 Appendix E). Numbers come back as `Value`s, printed the way scan files always have
("674.5 revolutions_per_minute"), so files written before and after this module read the same.

The logger's Mode 01 table (PIDS: column name, data bytes, decoder) lives here too; `autodiag log` and `live`
use it, and the scan takes each PID's data length from it. GAUGES, beside it, holds how `autodiag serve` shows each
of those columns: label, unit, decimals, dial ends and age limit.

Held field by field to python-OBD 0.7.3's output (tests/fixtures/obd_decode, tests/test_obd_decode.py), which
this module replaced. Where it deliberately differs, the test names the difference.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from autodiag.scan_data import (
    BASE_MONITORS,
    COMPRESSION_MONITORS,
    SPARK_MONITORS,
    TID_NAMES,
    ecu_messages,
    ecu_name,
    header_kind,
    pcm_payload,
)


class Value:
    """A number with units. str() is '<number> <units>', as scan files print it; .magnitude and .units as the
    scan record stores them."""

    __slots__ = ("magnitude", "units")

    def __init__(self, magnitude, units: str) -> None:
        self.magnitude, self.units = magnitude, units

    def __str__(self) -> str:
        return f"{self.magnitude} {self.units}"

    __repr__ = __str__

    def __eq__(self, other) -> bool:
        return isinstance(other, Value) and (self.magnitude, self.units) == (other.magnitude, other.units)

    __hash__ = None


def u16(a, b):
    return 256 * a + b


# ----------------------------------------------------------------------------------- logger table (mode 01)
def wr(d):  # wideband: lambda, current mA
    return {"lambda": round(u16(d[0], d[1]) * 2 / 65536, 3), "mA": round(u16(d[2], d[3]) / 256 - 128, 2)}


# pid: (log column name, data bytes, decoder -> value or dict)
PIDS = {
    # 0x01 monitor status: byte A bit 7 = check engine light (MIL), bits 0-6 = stored emission code count
    0x01: ("dtc", 4, lambda d: {"mil": d[0] >> 7, "count": d[0] & 0x7F}),
    # 0x03 fuel system status, bank 1 (byte A): 1 open loop (cold), 2 closed loop, 4 open (load/decel),
    # 8 open (fault), 16 closed (fault). Byte B is bank 2 on some cars; bank 1 is enough to time closed loop.
    0x03: ("fuel_sys", 2, lambda d: d[0]),
    0x04: ("load_pct", 1, lambda d: round(d[0] * 100 / 255, 1)),
    0x05: ("coolant_C", 1, lambda d: d[0] - 40),
    0x06: ("stft1_pct", 1, lambda d: round((d[0] - 128) * 100 / 128, 1)),
    0x07: ("ltft1_pct", 1, lambda d: round((d[0] - 128) * 100 / 128, 1)),
    0x08: ("stft2_pct", 1, lambda d: round((d[0] - 128) * 100 / 128, 1)),
    0x09: ("ltft2_pct", 1, lambda d: round((d[0] - 128) * 100 / 128, 1)),
    0x0B: ("map_kPa", 1, lambda d: d[0]),
    0x0C: ("rpm", 2, lambda d: u16(*d) / 4),
    0x0D: ("speed_kph", 1, lambda d: d[0]),
    0x0E: ("timing_deg", 1, lambda d: d[0] / 2 - 64),
    0x0F: ("iat_C", 1, lambda d: d[0] - 40),
    0x10: ("maf_gps", 2, lambda d: u16(*d) / 100),
    0x11: ("throttle_pct", 1, lambda d: round(d[0] * 100 / 255, 1)),
    0x14: ("o2_b1s1_V", 2, lambda d: d[0] / 200),  # narrowband upstream (cars without wideband 0x34/0x38)
    0x15: ("o2_b1s2_V", 2, lambda d: d[0] / 200),
    0x18: ("o2_b2s1_V", 2, lambda d: d[0] / 200),
    0x19: ("o2_b2s2_V", 2, lambda d: d[0] / 200),
    0x1F: ("run_s", 2, lambda d: u16(*d)),  # seconds since engine start (0 key-on engine off)
    0x2E: ("purge_cmd_pct", 1, lambda d: round(d[0] * 100 / 255, 1)),
    0x2F: ("fuel_level_pct", 1, lambda d: round(d[0] * 100 / 255, 1)),
    0x32: ("evap_Pa", 2, lambda d: (u16(*d) - 65536 if d[0] & 0x80 else u16(*d)) / 4),
    0x33: ("baro_kPa", 1, lambda d: d[0]),
    0x34: ("b1s1", 4, wr),
    0x38: ("b2s1", 4, wr),
    0x3C: ("cat_b1_C", 2, lambda d: round(u16(*d) / 10 - 40, 1)),
    0x3D: ("cat_b2_C", 2, lambda d: round(u16(*d) / 10 - 40, 1)),
    0x42: ("module_V", 2, lambda d: u16(*d) / 1000),
    0x44: ("cmd_lambda", 2, lambda d: round(u16(*d) * 2 / 65536, 3)),
    # SAE J1979 / Wikipedia "OBD-II PIDs": 0x53 = (256A+B)/200 kPa absolute, 0 to 327.675;
    # 0x54 = 256A+B as signed 16-bit, Pa, -32768 to 32767 (python-OBD's `- 32767` decode was wrong)
    0x53: ("evap_abs_kPa", 2, lambda d: round(u16(*d) / 200, 3)),
    0x54: ("evap_wide_Pa", 2, lambda d: u16(*d) - 65536 if d[0] & 0x80 else u16(*d)),
}


@dataclass(frozen=True)
class Gauge:
    """How to show one log column (`autodiag serve`). decimals: how many to show; the value itself is never rounded.
    scale: the ends of a dial, for drawing only, never a safe range. old_after_s: a reading older than this is no
    longer shown. codes: the column holds a code, and these are the names of the known ones."""

    label: str
    short: str
    unit: str | None = None
    decimals: int = 0
    scale: tuple | None = None
    old_after_s: int = 15
    codes: dict | None = None


_TRIM = {"unit": "%", "decimals": 1, "scale": (-25, 25)}
_O2 = {"unit": "V", "decimals": 2, "scale": (0, 1)}
_LAMBDA = {"unit": "λ", "decimals": 2, "scale": (0.7, 1.3)}
_PUMP = {"unit": "mA", "decimals": 2, "scale": (-2, 2)}
_CAT = {"unit": "°C", "scale": (0, 1000)}
_TANK = {"unit": "Pa", "scale": (-2500, 2500)}

# log column -> how to show it, in the order an app should offer them. Every PIDS column has an entry (a test checks).
GAUGES = {
    "rpm": Gauge("Engine speed", "RPM", "rpm", scale=(0, 8000), old_after_s=5),
    "speed_kph": Gauge("Vehicle speed", "Speed", "km/h", scale=(0, 200), old_after_s=5),
    "coolant_C": Gauge("Coolant temperature", "Coolant", "°C", scale=(-40, 130)),
    "fuel_level_pct": Gauge("Fuel level", "Fuel", "%", scale=(0, 100)),
    "module_V": Gauge("System voltage", "Volts", "V", decimals=1, scale=(10, 16)),
    "fuel_sys": Gauge(
        "Fuel system",
        "Fuel sys",
        codes={
            "1": "Open loop, cold",
            "2": "Closed loop",
            "4": "Open loop, load or slowing",
            "8": "Open loop, fault",
            "16": "Closed loop, fault",
        },
    ),
    "dtc_mil": Gauge("Check engine light", "Light", old_after_s=45, codes={"0": "Off", "1": "On"}),
    "dtc_count": Gauge("Stored trouble codes", "Codes", old_after_s=45),
    "iat_C": Gauge("Intake air temperature", "Intake", "°C", scale=(-40, 60)),
    "throttle_pct": Gauge("Throttle position", "Throttle", "%", scale=(0, 100), old_after_s=5),
    "load_pct": Gauge("Engine load", "Load", "%", scale=(0, 100)),
    "maf_gps": Gauge("Air flow", "Air flow", "g/s", decimals=1, scale=(0, 200)),
    "map_kPa": Gauge("Intake manifold pressure", "Manifold", "kPa", scale=(0, 255)),
    "baro_kPa": Gauge("Outside air pressure", "Outside", "kPa", scale=(60, 110)),
    "timing_deg": Gauge("Ignition timing advance", "Timing", "°", decimals=1, scale=(-20, 60)),
    "stft1_pct": Gauge("Short-term fuel trim, bank 1", "STFT 1", **_TRIM),
    "ltft1_pct": Gauge("Long-term fuel trim, bank 1", "LTFT 1", **_TRIM),
    "stft2_pct": Gauge("Short-term fuel trim, bank 2", "STFT 2", **_TRIM),
    "ltft2_pct": Gauge("Long-term fuel trim, bank 2", "LTFT 2", **_TRIM),
    "cmd_lambda": Gauge("Commanded air-fuel ratio (lambda)", "Target λ", **_LAMBDA),
    "b1s1_lambda": Gauge("Air-fuel ratio (lambda), bank 1", "Lambda 1", **_LAMBDA),
    "b2s1_lambda": Gauge("Air-fuel ratio (lambda), bank 2", "Lambda 2", **_LAMBDA),
    "b1s1_mA": Gauge("Air-fuel sensor current, bank 1", "A/F mA 1", **_PUMP),
    "b2s1_mA": Gauge("Air-fuel sensor current, bank 2", "A/F mA 2", **_PUMP),
    "o2_b1s1_V": Gauge("Upstream oxygen sensor, bank 1", "O2 up 1", **_O2),
    "o2_b2s1_V": Gauge("Upstream oxygen sensor, bank 2", "O2 up 2", **_O2),
    "o2_b1s2_V": Gauge("Downstream oxygen sensor, bank 1", "O2 down 1", **_O2),
    "o2_b2s2_V": Gauge("Downstream oxygen sensor, bank 2", "O2 down 2", **_O2),
    "cat_b1_C": Gauge("Catalytic converter temperature, bank 1", "Cat 1", **_CAT),
    "cat_b2_C": Gauge("Catalytic converter temperature, bank 2", "Cat 2", **_CAT),
    "purge_cmd_pct": Gauge("Fuel vapor purge, commanded", "Purge", "%", scale=(0, 100)),
    "evap_Pa": Gauge("Fuel tank vapor pressure", "Tank", **_TANK),
    "evap_wide_Pa": Gauge("Fuel tank vapor pressure, wide range", "Tank wide", **_TANK),
    "evap_abs_kPa": Gauge("Fuel tank vapor pressure, absolute", "Tank abs", "kPa", decimals=1, scale=(60, 120)),
    "run_s": Gauge("Time since engine start", "Run time", "s"),
}


def supported_bits(base, data):
    """PIDs (or MIDs) a supported-list reply names: data = its 4 bitmap bytes for base+1 .. base+0x20."""
    bits = int.from_bytes(bytes(list(data)[:4]).ljust(4, b"\0"), "big")
    return {base + i + 1 for i in range(32) if bits >> (31 - i) & 1}


# ----------------------------------------------------------------------------------- unit and scaling IDs
# J1979 Appendix E: id -> (signed, scale, units, offset). value = raw (two's complement when signed) * scale
# + offset, in that order, so the result is the same float scans have always printed.
UAS = {
    0x01: (False, 1, "count", 0.0),
    0x02: (False, 0.1, "count", 0.0),
    0x03: (False, 0.01, "count", 0.0),
    0x04: (False, 0.001, "count", 0.0),
    0x05: (False, 0.0000305, "count", 0.0),
    0x06: (False, 0.000305, "count", 0.0),
    0x07: (False, 0.25, "revolutions_per_minute", 0.0),
    0x08: (False, 0.01, "kilometer_per_hour", 0.0),
    0x09: (False, 1, "kilometer_per_hour", 0.0),
    0x0A: (False, 0.122, "millivolt", 0.0),
    0x0B: (False, 0.001, "volt", 0.0),
    0x0C: (False, 0.01, "volt", 0.0),
    0x0D: (False, 0.00390625, "milliampere", 0.0),
    0x0E: (False, 0.001, "ampere", 0.0),
    0x0F: (False, 0.01, "ampere", 0.0),
    0x10: (False, 1, "millisecond", 0.0),
    0x11: (False, 100, "millisecond", 0.0),
    0x12: (False, 1, "second", 0.0),
    0x13: (False, 1, "milliohm", 0.0),
    0x14: (False, 1, "ohm", 0.0),
    0x15: (False, 1, "kiloohm", 0.0),
    0x16: (False, 0.1, "degree_Celsius", -40.0),
    0x17: (False, 0.01, "kilopascal", 0.0),
    0x18: (False, 0.0117, "kilopascal", 0.0),
    0x19: (False, 0.079, "kilopascal", 0.0),
    0x1A: (False, 1, "kilopascal", 0.0),
    0x1B: (False, 10, "kilopascal", 0.0),
    0x1C: (False, 0.01, "degree", 0.0),
    0x1D: (False, 0.5, "degree", 0.0),
    0x1E: (False, 0.0000305, "ratio", 0.0),
    0x1F: (False, 0.05, "ratio", 0.0),
    0x20: (False, 0.00390625, "ratio", 0.0),
    0x21: (False, 1, "millihertz", 0.0),
    0x22: (False, 1, "hertz", 0.0),
    0x23: (False, 1, "kilohertz", 0.0),
    0x24: (False, 1, "count", 0.0),
    0x25: (False, 1, "kilometer", 0.0),
    0x26: (False, 0.1, "millivolt / millisecond", 0.0),
    0x27: (False, 0.01, "gps", 0.0),
    0x28: (False, 1, "gps", 0.0),
    0x29: (False, 0.25, "pascal / second", 0.0),
    0x2A: (False, 0.001, "kilogram / hour", 0.0),
    0x2B: (False, 1, "count", 0.0),
    0x2C: (False, 0.01, "gram", 0.0),
    0x2D: (False, 0.01, "milligram", 0.0),
    # 0x2E: on/off, see uas()
    0x2F: (False, 0.01, "percent", 0.0),
    0x30: (False, 0.001526, "percent", 0.0),
    0x31: (False, 0.001, "liter", 0.0),
    0x32: (False, 0.0000305, "inch", 0.0),
    0x33: (False, 0.00024414, "ratio", 0.0),
    0x34: (False, 1, "minute", 0.0),
    0x35: (False, 10, "millisecond", 0.0),
    0x36: (False, 0.01, "gram", 0.0),
    0x37: (False, 0.1, "gram", 0.0),
    0x38: (False, 1, "gram", 0.0),
    0x39: (False, 0.01, "percent", -327.68),
    0x3A: (False, 0.001, "gram", 0.0),
    0x3B: (False, 0.0001, "gram", 0.0),
    0x3C: (False, 0.1, "microsecond", 0.0),
    0x3D: (False, 0.01, "milliampere", 0.0),
    0x3E: (False, 0.00006103516, "millimeter ** 2", 0.0),
    0x3F: (False, 0.01, "liter", 0.0),
    0x40: (False, 1, "ppm", 0.0),
    0x41: (False, 0.01, "microampere", 0.0),
    0x81: (True, 1, "count", 0.0),
    0x82: (True, 0.1, "count", 0.0),
    0x83: (True, 0.01, "count", 0.0),
    0x84: (True, 0.001, "count", 0.0),
    0x85: (True, 0.0000305, "count", 0.0),
    0x86: (True, 0.000305, "count", 0.0),
    0x87: (True, 1, "ppm", 0.0),
    0x8A: (True, 0.122, "millivolt", 0.0),
    0x8B: (True, 0.001, "volt", 0.0),
    0x8C: (True, 0.01, "volt", 0.0),
    0x8D: (True, 0.00390625, "milliampere", 0.0),
    0x8E: (True, 0.001, "ampere", 0.0),
    0x90: (True, 1, "millisecond", 0.0),
    0x96: (True, 0.1, "degree_Celsius", 0.0),
    0x99: (True, 0.1, "kilopascal", 0.0),
    0x9C: (True, 0.01, "degree", 0.0),
    0x9D: (True, 0.5, "degree", 0.0),
    0xA8: (True, 1, "gps", 0.0),
    0xA9: (True, 0.25, "pascal / second", 0.0),
    0xAD: (True, 0.01, "milligram", 0.0),
    0xAE: (True, 0.1, "milligram", 0.0),
    0xAF: (True, 0.01, "percent", 0.0),
    0xB0: (True, 0.003052, "percent", 0.0),
    0xB1: (True, 2, "millivolt / second", 0.0),
    0xFC: (True, 0.01, "kilopascal", 0.0),
    0xFD: (True, 0.001, "kilopascal", 0.0),
    0xFE: (True, 0.25, "pascal", 0.0),
}
UAS_ONOFF = 0x2E  # 0 = off, anything else = on (a bool, not a number)


def uas(uid, data):
    """Raw bytes -> Value (or bool for 0x2E) by unit/scaling ID; None for an ID not in the table."""
    raw = int.from_bytes(bytes(data), "big")
    if uid == UAS_ONOFF:
        return raw != 0
    if uid not in UAS:
        return None
    signed, scale, units, offset = UAS[uid]
    if signed and raw >= 1 << (8 * len(data) - 1):
        raw -= 1 << (8 * len(data))
    v = raw * scale
    v += offset
    return Value(v, units)


def known_uas(uid):
    return uid == UAS_ONOFF or uid in UAS


# ----------------------------------------------------------------------------------- readiness (01 01)
# Byte C (supported) and D (not complete), bit 0 first; None = reserved. Byte B bits 0-2 / 4-6: BASE_MONITORS.
SPARK_BITS = [
    "CATALYST_MONITORING",
    "HEATED_CATALYST_MONITORING",
    "EVAPORATIVE_SYSTEM_MONITORING",
    "SECONDARY_AIR_SYSTEM_MONITORING",
    None,
    "OXYGEN_SENSOR_MONITORING",
    "OXYGEN_SENSOR_HEATER_MONITORING",
    "EGR_VVT_SYSTEM_MONITORING",
]
COMPRESSION_BITS = [
    "NMHC_CATALYST_MONITORING",
    "NOX_SCR_AFTERTREATMENT_MONITORING",
    None,
    "BOOST_PRESSURE_MONITORING",
    None,
    "EXHAUST_GAS_SENSOR_MONITORING",
    "PM_FILTER_MONITORING",
    "EGR_VVT_SYSTEM_MONITORING",
]
# Print order: the base monitors, then spark, then the compression-only ones (EGR/VVT sits with spark).
MONITOR_ORDER = BASE_MONITORS + SPARK_MONITORS + [m for m in COMPRESSION_MONITORS if m not in SPARK_MONITORS]


@dataclass
class Readiness:
    mil: bool
    dtc_count: int
    ignition: str  # "spark" | "compression"
    monitors: dict = field(default_factory=dict)  # name -> complete (bool), supported monitors only, print order


def readiness(data):
    """01 01 data bytes A B C D -> Readiness."""
    a, b, c, d = (list(data) + [0, 0, 0, 0])[:4]
    compression = bool(b & 0x08)
    got = {}
    for bit, name in enumerate(BASE_MONITORS):
        if b >> bit & 1:
            got[name] = not b >> (bit + 4) & 1
    for bit, name in enumerate(COMPRESSION_BITS if compression else SPARK_BITS):
        if name and c >> bit & 1:
            got[name] = not d >> bit & 1
    return Readiness(
        bool(a & 0x80),
        a & 0x7F,
        "compression" if compression else "spark",
        {n: got[n] for n in MONITOR_ORDER if n in got},
    )


# ----------------------------------------------------------------------------------- scan PIDs (modes 01 / 02)
FUEL_STATUS = [  # 01 03, one bit set per bank (bit 0 first)
    "Open loop due to insufficient engine temperature",
    "Closed loop, using oxygen sensor feedback to determine fuel mix",
    "Open loop due to engine load OR fuel cut due to deceleration",
    "Open loop due to system failure",
    "Closed loop, using at least one oxygen sensor but there is a fault in the feedback system",
]


def fuel_status(data):
    """01 03 data (bank 1, bank 2) -> (bank 1 text, bank 2 text), "" for a bank with not exactly one known bit;
    None when neither bank reads."""

    def one(x):
        return FUEL_STATUS[x.bit_length() - 1] if x and not x & (x - 1) and x.bit_length() <= len(FUEL_STATUS) else ""

    out = (one(data[0]), one(data[1]))
    return out if any(out) else None


def dtc_code(a, b):
    """Two DTC bytes -> letter + 4 hex digits (SAE J2012 / ISO 15031-6), e.g. 04 20 -> P0420, 9A 89 -> B1A89."""
    return "PCBU"[a >> 6] + str((a >> 4) & 3) + f"{a & 0xF:X}{b:02X}"


def _uas_of(uid):
    return lambda d: uas(uid, d)


def temp(d):
    return Value(d[0] - 40, "degree_Celsius")


def trim(d):
    return Value((d[0] - 128) * 100.0 / 128.0, "percent")


def percent(d):
    return Value(d[0] * 100.0 / 255.0, "percent")


def kpa(d):
    return Value(d[0], "kilopascal")


# name (as the scan record keys it) -> (pid, decoder of the PID's data bytes)
SCAN_PIDS = {
    "DISTANCE_SINCE_DTC_CLEAR": (0x31, _uas_of(0x25)),
    "WARMUPS_SINCE_DTC_CLEAR": (0x30, _uas_of(0x01)),
    "TIME_SINCE_DTC_CLEARED": (0x4E, _uas_of(0x34)),
    "RUN_TIME_MIL": (0x4D, _uas_of(0x34)),
    "DISTANCE_W_MIL": (0x21, _uas_of(0x25)),
    "COOLANT_TEMP": (0x05, temp),
    "RPM": (0x0C, _uas_of(0x07)),
    "SPEED": (0x0D, _uas_of(0x09)),
    "ENGINE_LOAD": (0x04, percent),
    "SHORT_FUEL_TRIM_1": (0x06, trim),
    "LONG_FUEL_TRIM_1": (0x07, trim),
    "SHORT_FUEL_TRIM_2": (0x08, trim),
    "LONG_FUEL_TRIM_2": (0x09, trim),
    "INTAKE_PRESSURE": (0x0B, kpa),
    "MAF": (0x10, _uas_of(0x27)),
    "FUEL_STATUS": (0x03, fuel_status),
    "CONTROL_MODULE_VOLTAGE": (0x42, _uas_of(0x0B)),
}
# Data bytes per PID: the logger's table, plus the scan-only PIDs.
DATA_BYTES = {pid: n for pid, (_, n, _) in PIDS.items()} | {0x21: 2, 0x30: 1, 0x31: 2, 0x4D: 2, 0x4E: 2, 0x02: 2}


def pid_value(name, data):
    """A scan PID's value from its data bytes (after mode and PID; mode 02: after the frame number too). Short
    data is padded with zeros and long data cut, to the PID's length."""
    pid, dec = SCAN_PIDS[name]
    n = DATA_BYTES[pid]
    return dec((list(data) + [0] * n)[:n])


def freeze_dtc(data, title=None):
    """01 02 data -> (code, title or "") as scans print it; 00 00 reads as P0000 (no freeze frame stored)."""
    a, b = (list(data) + [0, 0])[:2]
    code = dtc_code(a, b)
    return code, (title(code) if title else None) or ""


# ----------------------------------------------------------------------------------- Mode 06
@dataclass
class MonitorTest:
    tid: int
    desc: str
    uas: int
    value: object
    min: object
    max: object


def monitor_tests(data):
    """One Mode 06 reply's data (after the 46: 9-byte records MID TID UAS value min max, 2 bytes each) -> [MonitorTest].
    Order: the standard TIDs (TID_NAMES) by TID, then the others as they came; a later record of the same TID
    replaces the earlier one; a record with a unit/scaling ID not in the table, and stray bytes past the last
    whole record, are dropped."""
    d = list(data)
    tests = {tid: None for tid in TID_NAMES}
    for n in range(0, len(d) - len(d) % 9, 9):
        _mid, tid, uid = d[n : n + 3]
        if not known_uas(uid):
            continue
        v, lo, hi = (uas(uid, d[n + i : n + i + 2]) for i in (3, 5, 7))
        tests[tid] = MonitorTest(tid, TID_NAMES.get(tid, "Unknown"), uid, v, lo, hi)
    return [t for t in tests.values() if t is not None]


# ----------------------------------------------------------------------------------- which ECU's answer
def engine_ecu(lines_0100):
    """The engine ECU's header from an ATH1 0100 reply: the only ECU that answered, else the one named PCM, else
    the one that lists the most PIDs. None when no ECU answered."""
    sup = {h: p for h, ms in ecu_messages(lines_0100).items() for p in ms if p[:2] == [0x41, 0x00]}
    if len(sup) <= 1:
        return next(iter(sup), None)
    for h in sup:
        if ecu_name(h) == "PCM":
            return h
    return max(sup, key=lambda h: bin(int.from_bytes(bytes(sup[h][2:6]), "big")).count("1"))


def answer(lines, ecu, service, pid):
    """Data bytes after <service> <pid> in `ecu`'s reply (headers on); None when it didn't answer. `ecu` None:
    the engine ECU's answer, else the first ECU's."""
    msgs = ecu_messages(lines)
    if ecu is not None:
        msgs = {ecu: msgs.get(ecu, [])}
    for ms in msgs.values():
        for p in ms:
            if len(p) >= 2 and p[0] == service and p[1] == pid:
                return p[2:]
    if ecu is None:
        p = pcm_payload(lines, service)
        return p[2:] if len(p) >= 2 and p[1] == pid else None
    return None


def is_can(lines):
    """True when the ECUs answered on CAN (11- or 29-bit), from any ATH1 reply."""
    hdrs = list(ecu_messages(lines))
    return bool(hdrs) and all(header_kind(h) in ("can11", "can29") for h in hdrs)
