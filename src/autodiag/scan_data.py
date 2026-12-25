"""Structured scan records: the JSON twin of every scans/scan_*.md. Stdlib only.

Ported from the old repo's `tools/scan_data.py`. A top-level module, not part of `capture/`, because analysis and
purchase read scans without touching the car. The record keeps the old repo's field names and values (`source` is
still "obd_tool" for a scan read live), so scans copied by `autodiag migrate` load unchanged.

`autodiag scan` writes scan_<stamp>.json next to scan_<stamp>.md. `convert` builds the same record from an
older markdown scan, so history counts too. It never overwrites a JSON unless force, and never one that
was written live (source "obd_tool") even then.

Other modules import it instead of parsing markdown:

    from autodiag.scan_data import load_scan, load_scans
    rec = load_scan("scans/scan_2026-12-01_1714.md")   # the .json if it exists, else converted from the .md
    for rec in load_scans(vehicle_dir): ...            # every scan, oldest first
    mode06_tests(rec)                                  # one result per real test: evap split-limit row pairs merged
                                                       # (judge pass/fail on these, not on raw mode06 rows)

Schema (SCHEMA = 1). Bump it on any change a reader must know about; add fields freely without a bump.
  schema        1
  source        "obd_tool" (written live) | "markdown" (converted from an older .md)
  file          scan file stem, e.g. "scan_2026-12-01_1714"
  taken_at      "YYYY-MM-DDTHH:MM" local time, from the stamp
  battery_v     float | null         ATRV at the OBD port
  protocol      str | null
  vin           str | null           as read (examples/ are masked with *); show users only vin_last6
  vin_last6     str | null           null when the VIN is missing or masked
  calibration   {"calid": {ECU: [str]}, "cvn": {ECU: [str]}}  (empty dicts on scans before Mode 09)
  ecus          {ECU: {"header": "7E8", "stored": [code], "pending": [code], "permanent": [code]}}
                ECU = "PCM", "TCM", "ECU#3"... or the CAN header when unnamed. An ECU listed here answered
                at least one of modes 03/07/0A. Codes keep the ECU's order.
  codes         {"stored": [...], "pending": [...], "permanent": [...]}  all ECUs, de-duplicated
  mil           bool | null          check engine light commanded on
  dtc_count     int | null           confirmed-code count from PID 01
  ignition      "spark" | "compression" | null
  readiness     {MONITOR_NAME: "complete" | "incomplete" | "not_supported"}  python-OBD names, e.g.
                EVAPORATIVE_SYSTEM_MONITORING. Monitors of the car's ignition type that it doesn't report
                are "not_supported". (Old markdown only listed supported ones; the type is inferred.)
  since_clear   {"distance_km": float|null, "warmups": int|null, "minutes": float|null}
  mil_on        {"distance_km": float|null, "minutes": float|null}
  pids          {PID_NAME: {"value": float | str | null, "units": str | null}}  key-on snapshot, python-OBD
                names (COOLANT_TEMP, SHORT_FUEL_TRIM_1, ...); FUEL_STATUS stays a string
  freeze_frame  {"dtc": str | null, "pids": {PID_NAME: {"value", "units"}}}
  mode06        [row]  one per test result, in scan order:
                  mid int (0x01..0xB1, see MID_NAMES) | null when an old .md name is ambiguous
                  mid_name str, tid int | null (null = not in the old .md), tid_name str | null (null for
                  manufacturer TIDs, shown as "Unknown"), index int (position within its MID),
                  value/min/max float, units str, status "PASS" | "FAIL" | "NOT RUN" (all three zero),
                  cylinder int (misfire MIDs A2..AD only),
                  uas int, signed bool (optional; only on rows a scan read live): the J1979 Unit and Scaling
                  ID of the test (byte 2 of its 9-byte record) and whether it is a signed ID (>= 0x80). Note
                  unsigned 0x39 (percent, offset -327.68) can still read negative. Absent on rows converted
                  from markdown: the .md never recorded them
  raw_dtc       {"03": [line], "07": [...], "0A": [...]}  ATH1 reply lines as received
  dtc_undecoded ["03" | "07" | "0A"]  modes whose code list is unknown: the reply carried data that no ECU's
                codes could be read from, or (03 / 07 only) an ECU that answered 0100 sent no code list (NO DATA, an
                empty reply, only a refusal), since an ECU with no codes still answers 43 00 / 47 00 (on J1850 and
                ISO 9141-2 it may stay silent to 03: listed unless its own 01 01 has the lamp off and counts 0 codes,
                see none_by_count), or (any of
                the three) a scan that stopped part-way didn't read it (optional; absent = none). Their code lists
                are unknown, not empty: never read them as "no codes". Mode 0A nobody answered is not listed: it
                means not supported (cars before about 2010)
  not_read      ["mode09" | "codes" | "readiness" | "pids" | "freeze_frame" | "mode06" | "all_values"]
                (optional; absent or [] = all read; load_scan defaults it to []). Sections the scan couldn't read this
                scan (the read stopped: Ctrl-C or the adapter went away, python-OBD didn't connect in older scans, or
                the adapter wasn't restored after --modules): from the failing section on, in this order. mode09
                covers vin/calibration, codes the stored, pending and permanent reads (a code mode the stop left
                unread is also in dtc_undecoded), readiness covers readiness/mil/dtc_count, pids covers
                pids/since_clear/mil_on, all_values the rest of the supported Mode 01 PIDs and Mode 09 info types.
                What was read before the stop is kept (values, raw_replies, the codes read). Their empty values are
                unknown, never "none" or "the car doesn't report it", and flags are not computed from them. A
                battery_v or protocol the stop left unread is null. Scans from before all_values never list it;
                scans from before slice 4d never list mode09 or codes.
  stopped       str (optional; only on a scan whose read stopped part-way): why, "Ctrl-C" for a Ctrl-C (or
                SIGTERM / SIGHUP), else the error that stopped it. Absent on scans from before it was saved.
  raw_replies   {request: [line]} (optional; absent on scans from before it was saved): every OBD request the scan
                sent with headers on (modes 01, 02, 06 and 09, e.g. "010C", "020C00", "0601", "090A"), in the
                order sent, and the reply lines as received. The trouble-code reads stay in raw_dtc. Everything below
                is decoded from these lines (autodiag.obd_values), so an older scan can be decoded again later.
  raw_unparsed  [line] (optional; converted records only): lines under the .md's raw replies heading that don't
                parse as "<request>: [reply lines]", kept as text so nothing read is dropped
  supported     {"01" | "06" | "09": {ECU: [id hex]}}  (with raw_replies) the PIDs, MIDs and info types each ECU
                lists as supported, e.g. {"01": {"PCM": ["01", "03", "04", ...]}}. A mode no ECU answered is absent
  values        [row]  (with raw_replies) one per ECU per mode 01 / 06 / 09 request it answered, in request order:
                  request "010C", mode "01", id "0C", ecu, name, raw [message hex] (the ECU's messages, mode
                  byte first), decoded bool, value float | str | null, units str | null, parts {field: {"value",
                  "units"}} (only when the value has several fields: readiness monitors, IUPR counters, O2 sensor
                  voltage and trim...; value/units are then the first field's; also a lone field that isn't the PID's
                  first, e.g. only "idle" of 01 7F's run times). decoded false = no decoder yet, a
                  refusal (name "Other reply (not decoded)") or a short message: value null, the raw kept
  flags         [{"flag": "iupr_low", "ecu", "text"}]  (with raw_replies) plain hints for a buyer from
                obd_values.flags, never a verdict
  taken_by      "clear" (optional; absent = taken by `autodiag scan`): the command that took the scan. `autodiag clear`
                saves one right before it clears codes, so what it erased stays on record.
  module_codes  (optional; only on `autodiag scan --modules`, absent otherwise; capture/module_codes.py). Other modules'
                codes by UDS 19 02 <mask>, kept apart from `codes`/`ecus` (engine Mode 03/07/0A):
                  read bool: false = not read at all, with reason str (no make profile, profile names no code
                    read, stopped); then every module's codes are unknown. When true:
                  make, chosen_by, bus (the default bus), buses [bus name] (default first, then extra buses such as
                    MS-CAN, #81), bus_status {bus: "read" | why not, e.g. "MS-CAN not available on this adapter or
                    firmware (STP 53 answered ?)", or "no module answered (...)" when every module asked there was
                    silent}, silent_buses [bus name] (those buses; same rule as module discover), switched [extra bus
                    entered], request ("19 02 8F"), protocol
                    (ATDPN), interrupted bool, error str|null,
                  adapter_restored bool (false = unplug and replug; the scan then skips the decoded sections),
                  restore_problems [str], unread [module name]: every module whose codes are unknown (any result
                  but codes / no_codes / incomplete), incomplete [module name]: every module with result "incomplete"
                  (absent on scans saved before 2026-12-24), status_bits_source, dtc_source,
                  modules {module name: {request_id, response_id, bus, note, result, result_text, nrc "xx"|null,
                    availability_mask "xx"|null, codes [{code (profile form, e.g. "B1A89:13"), dtc "B1A89",
                    failure_type "13", status "0A", stored, pending, failing_now, failed_this_cycle, lamp bool,
                    description}], stored / pending / failing_now [code] | null, raw [line]}}
                  result: "codes" | "no_codes" (only a complete 59 02 from the module's own ID) | "unsupported"
                    (7F 19 11/12/31) | "refused" (other 7F) | "no_answer" | "unreadable" | "adapter_error" |
                    "not_asked" | "incomplete" (GM Class 2 only: codes were read, but the reply had no end marker or two
                    answers differ, so codes may be missing: never a full list, and never clean; a null list = none of
                    that kind seen, so unknown). stored / pending / failing_now are null when the codes are unknown,
                    never [].
                  A module may also have request ("13 B0": the older code read it was asked instead of the block's
                    request; its codes have status and failure_type null and pending / failing_now null = unknown)
                    and code_note str (how sure that module's code read is); the block may have codes_note str.
                  GM Class 2 (J1850 VPW, ticket 39): class2 true, request "19 D2 FF 00", codes carry the Class 2
                    status flags (lamp, failed_this_key_on, history, failed_since_clear, not_run_since_clear,
                    failing_now; stored = history), failure_type null; status is the raw byte, the only place bits 20
                    and 01 (no known meaning) show; a module asked twice has both replies in raw, and a code whose
                    status changed between them is in codes once per status; reads [{did, name, module, service "22" |
                    "3C", status, value (raw hex or text, never a made-up number), unit, raw, nrc, confidence,
                    source}]: the profile's named reads, after the codes, through the same link.
  mode06_class2 (optional; GM Class 2 / J1850 VPW cars only; autodiag.class2_mode06): Mode 06 per GM test ID:
                source, decoded (true when any record was scaled), records [{ecu, tid, cid, monitor, value_raw,
                limit_raw (hex, always kept), name, value, limit, limit_type "max" | "min", unit, status "PASS" |
                "FAIL" | "NOT RUN" | null, note (why there is no verdict)}], answered [tid], skipped (reply
                lines damaged or not 7 bytes), raw {request: [line]}. Null status = no verdict,
                never a pass. Older scans have only the raw half; class2_mode06.results grades those too. Never
                copied into `mode06` (CAN rows).
"""

import ast
import json
import re
import sys
from pathlib import Path

SCHEMA = 1
OBD_SECTIONS = ["readiness", "pids", "freeze_frame", "mode06", "all_values"]  # decoded sections, in read order
SCAN_SECTIONS = ["mode09", "codes", *OBD_SECTIONS]  # every section a stop can leave unread, in read order
LEGACY_SECTIONS = OBD_SECTIONS[:4]  # the sections a scan had before every supported value was read (all_values)
KM_PER_MI = 1.609344

# ----------------------------------------------------------------------------- tables (SAE J1979, python-OBD names)
ECU_NAMES = {"7E8": "PCM", "7E9": "TCM", "7EA": "ECU#3", "7EB": "ECU#4"}  # CAN 11-bit reply headers
ECU_HEADERS = {v: k for k, v in ECU_NAMES.items()}
# CAN 29-bit (18 DA F1 xx) and non-CAN (source byte last) name ECUs by address: 0x10 engine, 0x18 transmission
# (ISO 15765-4 / SAE J2178 conventions). Other addresses keep their header as the name.
ECU_ADDR_NAMES = {0x10: "PCM", 0x18: "TCM"}
DTC_MODES = {"03": "stored", "07": "pending", "0A": "permanent"}

BASE_MONITORS = ["MISFIRE_MONITORING", "FUEL_SYSTEM_MONITORING", "COMPONENT_MONITORING"]
SPARK_MONITORS = [
    "CATALYST_MONITORING",
    "HEATED_CATALYST_MONITORING",
    "EVAPORATIVE_SYSTEM_MONITORING",
    "SECONDARY_AIR_SYSTEM_MONITORING",
    "OXYGEN_SENSOR_MONITORING",
    "OXYGEN_SENSOR_HEATER_MONITORING",
    "EGR_VVT_SYSTEM_MONITORING",
]
COMPRESSION_MONITORS = [
    "NMHC_CATALYST_MONITORING",
    "NOX_SCR_AFTERTREATMENT_MONITORING",
    "BOOST_PRESSURE_MONITORING",
    "EXHAUST_GAS_SENSOR_MONITORING",
    "PM_FILTER_MONITORING",
    "EGR_VVT_SYSTEM_MONITORING",
]
IGNITION_MONITORS = {"spark": SPARK_MONITORS, "compression": COMPRESSION_MONITORS}

# PID name (python-OBD's command names, kept so older scans read the same) -> desc (the text the markdown prints).
PID_DESC = {
    "DISTANCE_SINCE_DTC_CLEAR": "Distance traveled since codes cleared",
    "WARMUPS_SINCE_DTC_CLEAR": "Number of warm-ups since codes cleared",
    "TIME_SINCE_DTC_CLEARED": "Time since trouble codes cleared",
    "RUN_TIME_MIL": "Time run with MIL on",
    "DISTANCE_W_MIL": "Distance Traveled with MIL on",
    "COOLANT_TEMP": "Engine Coolant Temperature",
    "RPM": "Engine RPM",
    "SHORT_FUEL_TRIM_1": "Short Term Fuel Trim - Bank 1",
    "LONG_FUEL_TRIM_1": "Long Term Fuel Trim - Bank 1",
    "SHORT_FUEL_TRIM_2": "Short Term Fuel Trim - Bank 2",
    "LONG_FUEL_TRIM_2": "Long Term Fuel Trim - Bank 2",
    "INTAKE_PRESSURE": "Intake Manifold Pressure",
    "MAF": "Air Flow Rate (MAF)",
    "FUEL_STATUS": "Fuel System Status",
    "CONTROL_MODULE_VOLTAGE": "Control module voltage",
}
FREEZE_PIDS = [
    "RPM",
    "SPEED",
    "COOLANT_TEMP",
    "ENGINE_LOAD",
    "SHORT_FUEL_TRIM_1",
    "LONG_FUEL_TRIM_1",
    "SHORT_FUEL_TRIM_2",
    "LONG_FUEL_TRIM_2",
    "INTAKE_PRESSURE",
    "FUEL_STATUS",
]


def _mid_names():
    n = {}
    for b in range(1, 5):
        for s in range(1, 5):
            n[(b - 1) * 4 + s] = f"O2 Sensor Monitor Bank {b} - Sensor {s}"
            n[0x40 + (b - 1) * 4 + s] = f"O2 Sensor Heater Monitor Bank {b} - Sensor {s}"
        n[0x20 + b] = f"Catalyst Monitor Bank {b}"
        n[0x30 + b] = f"EGR Monitor Bank {b}"
        n[0x34 + b] = f"VVT Monitor Bank {b}"
        n[0x60 + b] = f"Heated Catalyst Monitor Bank {b}"
        n[0x70 + b] = f"Secondary Air Monitor {b}"
        n[0x80 + b] = f"Fuel System Monitor Bank {b}"
    n.update(
        {
            0x39: 'EVAP Monitor (Cap Off / 0.150")',
            0x3A: 'EVAP Monitor (0.090")',
            0x3B: 'EVAP Monitor (0.040")',
            0x3C: 'EVAP Monitor (0.020")',
            0x3D: "Purge Flow Monitor",
            0x85: "Boost Pressure Control Monitor Bank 1",
            0x86: "Boost Pressure Control Monitor Bank 2",
            0x90: "NOx Absorber Monitor Bank 1",
            0x91: "NOx Absorber Monitor Bank 2",
            0x98: "NOx Catalyst Monitor Bank 1",
            0x99: "NOx Catalyst Monitor Bank 2",
            0xA1: "Misfire Monitor General Data",
            0xB0: "PM Filter Monitor Bank 1",
            0xB1: "PM Filter Monitor Bank 2",
        }
    )
    for c in range(1, 13):
        n[0xA1 + c] = f"Misfire Cylinder {c} Data"
    return n


MID_NAMES = _mid_names()  # python-OBD's names (it calls 0x86 "Bank 1" too; this table says Bank 2)
TID_NAMES = {  # standard TIDs; 0x80+ are manufacturer-defined (python-OBD: "Unknown")
    0x01: "Rich to lean sensor threshold voltage",
    0x02: "Lean to rich sensor threshold voltage",
    0x03: "Low sensor voltage for switch time calculation",
    0x04: "High sensor voltage for switch time calculation",
    0x05: "Rich to lean sensor switch time",
    0x06: "Lean to rich sensor switch time",
    0x07: "Minimum sensor voltage for test cycle",
    0x08: "Maximum sensor voltage for test cycle",
    0x09: "Time between sensor transitions",
    0x0A: "Sensor period",
    0x0B: "Average misfire counts for last ten driving cycles",
    0x0C: "Misfire counts for last/current driving cycles",
}


# ----------------------------------------------------------------------------- raw reply decoding (pure)
# ELM327 reply lines with headers on (ATH1) and spaces (ATS1), one per frame, in three shapes:
#   CAN 11-bit      7E8 06 43 02 04 30 04 57            header "7E8", then the ISO-TP PCI byte and data
#   CAN 29-bit      18 DA F1 10 06 43 02 04 30 04 57    header "18DAF110" (priority 18, DA, tester F1, ECU 10)
#   non-CAN         48 6B 10 43 01 33 04 20 00 00 7A    J1850 PWM/VPW, ISO 9141-2, ISO 14230 (KWP): 3 header bytes
#                                                       (source ECU last), the message, a checksum/CRC byte.
#                                                       No ISO-TP: one message per line, a long reply is several
#                                                       lines from one ECU (mode 03: 3 codes per line, no count byte;
#                                                       mode 09: 49 <infotype> <seq> then 4 data bytes).
# Headers: 3 hex chars = CAN 11-bit, 8 = CAN 29-bit, 6 = non-CAN. ECU names come from ecu_name().
STATUS_WORDS = ("SEARCHING", "NO DATA", "ERROR", "STOPPED", "UNABLE", "BUS INIT", "BUS BUSY", "?")


def parse_frame(line):
    """One reply line (ATH1) -> (header, data bytes) or None. CAN data starts at the PCI byte; non-CAN data is
    the message with the checksum byte dropped."""
    toks = (line or "").split()
    if not toks or any(w in line.upper() for w in STATUS_WORDS):
        return None
    hdr = None
    if len(toks[0]) == 3:
        hdr, toks = toks[0].upper(), toks[1:]
    if not toks or any(len(t) != 2 for t in toks):
        return None
    try:
        b = [int(t, 16) for t in toks]
    except ValueError:
        return None
    if hdr:
        return hdr, b
    if len(b) >= 6 and b[0] == 0x18 and b[1] in (0xDA, 0xDB) and b[2] == 0xF1:  # CAN 29-bit
        return "".join(f"{x:02X}" for x in b[:4]), b[4:]
    if len(b) >= 5:  # non-CAN: 3 header bytes, message, checksum
        h0 = b[0] & 0xC0 if b[0] & 0x80 else b[0]  # a KWP format byte carries the length: key one ECU as one
        return "".join(f"{x:02X}" for x in [h0] + b[1:3]), b[3:-1]
    return None


def header_kind(hdr):
    """'can11' | 'can29' | 'noncan' from a header string as parse_frame returns it."""
    return {3: "can11", 8: "can29", 6: "noncan"}.get(len(hdr or ""))


def ecu_messages(lines):
    """{ecu_header: [message bytes, ...]} in arrival order. CAN: ISO-TP frames reassembled (single, first +
    consecutive); a message still short at the end is kept as far as it got. Non-CAN: one message per line."""
    msgs, open_ = {}, {}
    for line in lines:
        fr = parse_frame(line)
        if not fr:
            continue
        hdr, b = fr
        if header_kind(hdr) == "noncan":
            msgs.setdefault(hdr, []).append(b)
            continue
        if not b:
            continue
        pci = b[0] >> 4
        if pci == 0:  # single frame
            msgs.setdefault(hdr, []).append(b[1 : 1 + (b[0] & 0xF)])
        elif pci == 1 and len(b) >= 2:  # first frame
            m = {"len": ((b[0] & 0xF) << 8) | b[1], "data": b[2:]}
            open_[hdr] = m
            msgs.setdefault(hdr, []).append(m)
        elif pci == 2 and hdr in open_:  # consecutive frame
            open_[hdr]["data"] += b[1:]
    return {h: [m["data"][: m["len"]] if isinstance(m, dict) else m for m in ms] for h, ms in msgs.items()}


def pcm_payload(lines, resp=None):
    """Payload of the engine ECU (else the first ECU by header) whose reply starts with byte `resp` (any reply
    when resp is None); [] when none answered. Replaces hard-coded '7E8' lookups, which miss 29-bit CAN and
    non-CAN cars."""
    pl = {h: p for h, ms in ecu_messages(lines).items() for p in ms if p and (resp is None or p[0] == resp)}
    for h in sorted(pl, key=lambda h: (ecu_name(h) != "PCM", h)):
        return pl[h]
    return []


DTC_RESPONSES = {0x43, 0x47, 0x4A}  # positive replies to modes 03, 07, 0A


def decode_dtcs(lines):
    """Decode mode 03/07/0A replies per ECU -> {header: [codes]}. CAN: [resp, count, a, b, a, b, ...];
    non-CAN: each line [resp, a, b, a, b, a, b] (3 codes, 00 00 padding). ECUs that sent only a negative
    reply (7F) are left out. An empty dict with data lines present means "couldn't decode" (dtc_undecoded)."""
    out = {}
    for hdr, msgs in ecu_messages(lines).items():
        start = 1 if header_kind(hdr) == "noncan" else 2
        codes, answered = [], False
        for data in msgs:
            if not data or data[0] not in DTC_RESPONSES:
                continue
            answered = True
            for i in range(start, len(data) - 1, 2):
                a, b = data[i], data[i + 1]
                if a or b:
                    c = "PCBU"[a >> 6] + str((a >> 4) & 3) + f"{a & 0xF:X}{b:02X}"
                    if c not in codes:
                        codes.append(c)
        if answered:
            out[hdr] = codes
    return out


def _data_line(line):
    toks = (line or "").replace(":", " ").split()
    return (
        bool(toks)
        and not any(w in line.upper() for w in STATUS_WORDS)
        and all(re.fullmatch(r"[0-9A-Fa-f]{1,3}", t) for t in toks)
    )


def _quiet_line(line):
    """Status text that means "no data here", not "data lost": NO DATA, SEARCHING..., BUS INIT: ...OK, OK."""
    u = (line or "").strip().upper()
    return (
        not u or u.startswith(("NO DATA", "SEARCHING")) or u == "OK" or (u.startswith("BUS INIT") and "ERROR" not in u)
    )


def _short_can(lines):
    """True when a CAN message arrived shorter than its own length: a single frame with fewer bytes than its PCI
    length ('7E9 06'), or a first frame whose consecutive frames didn't all come (lost frames, BUFFER FULL).
    Consecutive frames must count 21, 22, ... 2F, 20, ... per ECU: a repeat, a gap, or one with no first frame
    before it means frames were lost or doubled, so the message can't be trusted."""
    want, got, seq = {}, {}, {}
    for line in lines:
        fr = parse_frame(line)
        if not fr or header_kind(fr[0]) == "noncan" or not fr[1]:
            continue
        hdr, b = fr
        pci = b[0] >> 4
        if pci == 0 and len(b) - 1 < (b[0] & 0xF):
            return True
        if pci == 1:
            if hdr in want and got[hdr] < want[hdr]:
                return True
            want[hdr], got[hdr] = (((b[0] & 0xF) << 8) | b[1]) if len(b) > 1 else 1 << 16, len(b) - 2
            seq[hdr] = 1
        elif pci == 2:
            if hdr not in want or (b[0] & 0xF) != seq[hdr] or got[hdr] >= want[hdr]:
                return True
            seq[hdr] = (seq[hdr] + 1) & 0xF
            got[hdr] += len(b) - 1
    return any(got[h] < want[h] for h in want)


NOT_SUPPORTED_NRC = {0x11, 0x12, 0x31}  # service / sub-function not supported, request out of range: a real "no"


def _nrc(hdr, msg):
    """NRC byte of a negative reply (7F SID [PID] NRC), else None. Non-CAN replies may carry a PID byte
    (7F 03 00 21), so the NRC is the last byte there; CAN messages are cut to their own length (7F 03 21)."""
    if len(msg) < 3 or msg[0] != 0x7F:
        return None
    return msg[-1] if header_kind(hdr) == "noncan" else msg[2]


RESPONSE_PENDING = 0x78  # NRC: "busy, the answer follows" (ISO 14229 / J1979)


def awaiting_reply(lines):
    """True when an ECU's last message so far is 7F <sid> 78 (response pending): its real answer is still coming."""
    return any(ms and _nrc(h, ms[-1]) == RESPONSE_PENDING for h, ms in ecu_messages(lines).items())


def dtc_undecoded(lines, per_ecu=None):
    """True when a mode 03/07/0A reply can't be trusted as a complete code list. Then the scan must say
    "couldn't decode", never "none": an unread reply must not look like a code-free car. That is:
      - any line that is neither hex data nor a quiet status (NO DATA, SEARCHING..., BUS INIT: ...OK): CAN ERROR,
        BUS ERROR, UNABLE TO CONNECT, STOPPED, BUFFER FULL, ?, or a frame flagged <DATA ERROR / <RX ERROR;
      - a CAN reply whose count byte promises more codes than arrived (truncated ISO-TP: lost consecutive frames),
        or any CAN frame shorter than its own length (_short_can);
      - an ECU whose last message is a negative reply other than 7F xx 11/12/31 (not supported: a real answer):
        78 "response pending" with no answer after it, 21 busy, 22 conditions not correct, 10, or any unknown NRC;
      - a non-CAN 43/47/4A line cut short: it always carries 3 code slots (6 bytes after the mode byte);
      - data lines that decode to no ECU at all, unless every message was a negative reply (7F: not supported).
    NO DATA alone, or only 7F replies, is not undecoded."""
    per_ecu = decode_dtcs(lines) if per_ecu is None else per_ecu
    if any(not _data_line(ln) and not _quiet_line(ln) for ln in lines) or _short_can(lines):
        return True
    for hdr, msgs in ecu_messages(lines).items():
        last = [m for m in msgs if m][-1:]
        if last and last[0][0] == 0x7F and _nrc(hdr, last[0]) not in NOT_SUPPORTED_NRC:
            return True
        if header_kind(hdr) == "noncan":
            if any(d and d[0] in DTC_RESPONSES and len(d) < 7 for d in msgs):
                return True
            continue
        for d in msgs:
            if d and d[0] in DTC_RESPONSES and (len(d) < 2 or (len(d) - 2) // 2 < d[1]):
                return True
    if per_ecu or not any(_data_line(ln) for ln in lines):
        return False
    msgs = [m for ms in ecu_messages(lines).values() for m in ms]
    return not (msgs and all(m[:1] == [0x7F] for m in msgs))  # (only 7F 11/12/31 get here: checked above)


MAY_STAY_SILENT = ("486B", "416B")  # reply headers of SAE J1850 (VPW, PWM) and ISO 9141-2


def none_by_count(lines, lines0101):
    """ECU headers that sent nothing to Mode 03 and report no codes themselves: their own 01 01 says 0 codes and
    lamp off. SAE J1979 (APR2002, 5.3.4, the note under Table 48) makes the 03 reply optional on SAE J1850 and ISO
    9141-2 for an ECU with no codes, so this silence plus that count reads as none. Never on CAN or ISO 14230-4,
    where an ECU must answer, never without the count, and never for Mode 07 (01 01 counts stored codes only)."""
    if dtc_undecoded(lines):
        return set()
    spoke = {h for h, ms in ecu_messages(lines).items() if any(ms)}
    return {
        h
        for h, ms in ecu_messages(lines0101 or []).items()
        if h.startswith(MAY_STAY_SILENT)
        and h not in spoke
        and (st := [m for m in ms if m[:2] == [0x41, 0x01] and len(m) >= 6])
        and all(m[2] == 0 for m in st)
    }


def silent_03_is_none(rec):
    """True when Mode 03 got NO DATA in this scan record, no ECU sent anything to it and `none_by_count`
    covers every ECU heard on 0100, 01 01, 07 or 0A, from the record's own raw replies: the car's stored code list is
    known to be empty. False when the 0100 or 01 01 reply is missing, or any of these replies has a line that can't be
    read as a whole frame: it may hide another ECU."""
    lines = _raw_lines(rec, "raw_dtc", "03")
    lines0101 = _raw_lines(rec, "raw_replies", "0101")
    lines0100 = _raw_lines(rec, "raw_replies", "0100")
    if not lines0101 or not lines0100:
        return False
    if not any(ln.strip().upper().startswith("NO DATA") for ln in lines or []):
        return False  # an empty reply is a read that never finished, not a silent car
    every = lines + lines0100 + lines0101
    every += (_raw_lines(rec, "raw_dtc", "07") or []) + (_raw_lines(rec, "raw_dtc", "0A") or [])
    if any(not _quiet_line(ln) and parse_frame(ln) is None for ln in every):
        return False
    heard = set(ecu_messages(every))
    return bool(heard) and heard <= none_by_count(lines, lines0101)


def unreadable(rec):
    """{"stored", "pending", "permanent"} kinds whose code list is unknown in this scan record (dtc_undecoded).
    Readers must treat those lists as unknown, never as "no codes"."""
    return {DTC_MODES[m] for m in (rec or {}).get("dtc_undecoded") or [] if m in DTC_MODES}


def mode0a_reply(rec):
    """How this scan's Mode 0A (permanent codes) read went, from its raw reply, never from flags alone:
    None       no raw 0A reply kept: can't tell
    "unknown"  a reply that can't be trusted (CAN ERROR, STOPPED, ?, UNABLE TO CONNECT, a negative reply other than
               not-supported such as 7F 0A 22 or 7F 0A 78, a cut-short frame) or one the scan flagged undecoded
    "answered" an ECU answered with a code list (maybe empty)
    "refused"  only not-supported negative replies (7F 0A 11/12/31): the ECUs said no
    "silent"   nobody answered (NO DATA, SEARCHING then NO DATA, nothing): no Mode 0A, or a timeout"""
    rec = rec or {}
    raw = (rec.get("raw_dtc") or {}).get("0A")
    if raw is None:
        return None
    raw = [str(x) for x in raw]
    if "0A" in (rec.get("dtc_undecoded") or []) or dtc_undecoded(raw):
        return "unknown"
    if decode_dtcs(raw):
        return "answered"
    return "refused" if any(ecu_messages(raw).values()) else "silent"


KIND_MODES = {v: k for k, v in DTC_MODES.items()}


def _raw_lines(rec, key, request):
    lines = ((rec or {}).get(key) or {}).get(request)
    return [str(x) for x in lines] if isinstance(lines, list) else None


def silent_ecus(rec, kind):
    """ECU names that answered 0100 (the roster, from raw_replies) but sent no code list for this stored or pending
    read, sorted: their codes are unknown. [] when none, or when the record keeps no raw replies to tell from."""
    mode = KIND_MODES.get(kind)
    roster, lines = _raw_lines(rec, "raw_replies", "0100"), _raw_lines(rec, "raw_dtc", mode)
    if mode not in ("03", "07") or roster is None or lines is None:
        return []
    asked = {h for h, ms in ecu_messages(roster).items() if any(p[:2] == [0x41, 0x00] for p in ms)}
    gone = asked - set(decode_dtcs(lines))
    counted = none_by_count(lines, _raw_lines(rec, "raw_replies", "0101")) if mode == "03" else set()
    return sorted(ecu_name(h) for h in gone - counted or gone)


NO_ANSWER_GAP = "no answer from "  # code_gaps' cause when ECUs on the roster sent no code list
DECODE_GAP = "the scan couldn't decode the reply"


def code_gaps(rec):
    """{kind: why its code list is unknown} for each unreadable kind (see `unreadable`), in kind order:
    "the scan stopped before it was read", "no answer from TCM" (codes from the ECUs that answered are real, the
    named ones' are unknown), "no ECU answered" or "the scan couldn't decode the reply"."""
    out = {}
    for kind in ("stored", "pending", "permanent"):
        if kind not in unreadable(rec):
            continue
        lines = _raw_lines(rec, "raw_dtc", KIND_MODES[kind])
        silent = silent_ecus(rec, kind)
        if lines is None and "codes" in ((rec or {}).get("not_read") or []):
            out[kind] = "the scan stopped before it was read"
        elif lines is not None and not dtc_undecoded(lines) and not decode_dtcs(lines):
            out[kind] = "no ECU answered"
        elif lines is not None and silent and not dtc_undecoded(lines):
            out[kind] = NO_ANSWER_GAP + ", ".join(silent)
        elif silent:  # a reply that wouldn't decode and a module that sent nothing: name both (ticket 29)
            out[kind] = f"{DECODE_GAP}; {NO_ANSWER_GAP}{', '.join(silent)}"
        else:
            out[kind] = DECODE_GAP
    return out


def split_gap(why):
    """One `code_gaps` cause -> (cause without the silent modules or "", [silent ECU names]).
    "no answer from TCM" -> ("", ["TCM"]); "the scan couldn't decode the reply; no answer from TCM" ->
    (DECODE_GAP, ["TCM"]); "no ECU answered" -> ("no ECU answered", [])."""
    base, sep, names = why.partition(NO_ANSWER_GAP)
    if not sep:
        return why, []
    return base.removesuffix("; "), names.split(", ")


def partial_note(why):
    """The note after a code list some codes of which were read, from its `code_gaps` cause: "(no answer from TCM:
    more may be missing)", "(couldn't decode the rest; no answer from TCM: more may be missing)", else "(couldn't
    decode the rest: more may be missing)" (readers.PARTIAL)."""
    base, silent = split_gap(why or DECODE_GAP)
    names = ", ".join(silent)
    if silent and not base:
        return f"(no answer from {names}: more may be missing)"
    if silent:
        return f"(couldn't decode the rest; no answer from {names}: more may be missing)"
    return "(couldn't decode the rest: more may be missing)"


def not_read_from(gaps):
    """{kind: [ECU name]} for the kinds in `code_gaps` that some ECUs didn't answer."""
    return {k: split_gap(why)[1] for k, why in gaps.items() if split_gap(why)[1]}


def gap_groups(gaps):
    """[(kinds, why)] from `code_gaps`, kinds with the same cause together, in kind order."""
    by_why = {}
    for kind, why in gaps.items():
        by_why.setdefault(why, []).append(kind)
    return [(kinds, why) for why, kinds in by_why.items()]


def _gap_clause(kinds, why):
    what = " and ".join(kinds) + " codes"
    base, silent = split_gap(why)
    if silent and not base:
        return f"{what} not read from {', '.join(silent)} (no answer)"
    if base == DECODE_GAP:
        tail = f", and not read from {', '.join(silent)} (no answer)" if silent else ""
        return f"{what} unreadable ({base}){tail}"
    return f"{what} not read ({why})"


def code_gaps_text(gaps, codes=None):
    """One sentence per cause from `code_gaps`, e.g. "Stored and pending codes not read from TCM (no answer):
    unknown, not none." With `codes` ({kind: codes}), a kind that still has codes says those are only the ones
    read. [] when gaps is empty."""
    out = []
    for kinds, why in gap_groups(gaps):
        clause = _gap_clause(kinds, why)
        line = f"{clause[0].upper()}{clause[1:]}: unknown, not none."
        some = [k for k in kinds if (codes or {}).get(k)]
        if some:
            line += f" The {' and '.join(some)} codes shown " + (
                "are from the modules that answered." if why.startswith(NO_ANSWER_GAP) else "are the ones read."
            )
        out.append(line)
    return out


def unreadable_text(kinds, rec=None, gaps=None):
    """'stored and pending codes unreadable' style phrase, or '' when kinds is empty. With the scan record `rec`
    (or its `code_gaps` as `gaps`), each kind's cause, e.g. 'stored and pending codes not read from TCM (no
    answer)'."""
    ks = [k for k in ("stored", "pending", "permanent") if k in kinds]
    if (rec is not None or gaps is not None) and ks:
        gaps = code_gaps(rec) if gaps is None else gaps
        return "; ".join(_gap_clause(g, why) for g, why in gap_groups({k: gaps.get(k, DECODE_GAP) for k in ks}))
    return f"{' and '.join(ks)} codes unreadable (the scan couldn't decode the reply)" if ks else ""


def m6_status(v, lo, hi):
    """PASS / FAIL / NOT RUN from magnitudes. All-zero value and limits = not run."""
    if v == lo == hi == 0:
        return "NOT RUN"
    return "PASS" if lo <= v <= hi else "FAIL"


# MIDs whose split-limit row pairs are merged: the evap leak-size tests (0x3A 0.090", 0x3B 0.040", 0x3C 0.020").
# Each must pull the tank down to a vacuum (Pa); reaching the boundary or going past it (more negative) is the
# pass, so "at or below the boundary passes" is known to be right for them.
# Not merged: 0x3D purge flow passes ABOVE its limit (one real scan: -0.5 Pa, limits -996.25..8191.75, PASS), and
# nothing shows which side passes for 0x39 (cap off / 0.150"). Every other MID stays one row per test too, even
# if two rows look like a split pair: Mode 06 doesn't say which side of a split passes, and for a "higher
# passes" test the at-or-below rule would read a real fail as a pass. Leaving the rows separate shows one FAIL
# row, which is noisy but never hides a fail. Add a MID here only when its passing direction is known.
SPLIT_MIDS = frozenset({0x3A, 0x3B, 0x3C})


def _split_pair(a, b):
    """True when two rows of one MID are one test reported twice: same value and units, limit ranges that only
    touch at one boundary (one row's max is the other's min)."""
    if a.get("mid") not in SPLIT_MIDS:
        return False
    if a.get("mid") != b.get("mid") or a.get("value") != b.get("value") or a.get("units") != b.get("units"):
        return False
    lo, hi = sorted((a, b), key=lambda r: (r.get("min"), r.get("max")))
    return lo.get("max") == hi.get("min") and lo.get("min") < lo.get("max") and hi.get("min") < hi.get("max")


def mode06_tests(rec):
    """One result per real Mode 06 test (pure; the rows in rec["mode06"] are left as they are).

    Some PCMs report one test as two rows of the same MID with the same value and complementary limits, e.g.
    one Ford's evap 0.090" test (MID 0x3A): [-1992.5, 8191.75] and [-8192, -1992.5]. Any value passes one
    row and fails the other, so reading the rows one by one always finds a FAIL. Such a pair is merged into one
    test, but only for the evap leak-size MIDs in SPLIT_MIDS (0x3A-0x3C). Mode 06 doesn't say which side passes;
    the rule here: **at or below the shared boundary passes** (the row whose max is the boundary). That matches
    the evap-leak reference (the 0.090" test must pull the tank down to -1,992.5 Pa or deeper: -2,400 passes, the
    test car's -519 fails). Other MIDs are never merged (see SPLIT_MIDS for why). An all-zero row is NOT RUN and
    is never paired.

    Each test: {"mid", "mid_name", "tid", "indexes": [row index...], "value", "min", "max" (the passing range),
                "units", "status": "PASS" | "FAIL" | "NOT RUN", "split": bool, "boundary": float | None}
    """
    rows = list(rec.get("mode06") or [])
    used, out = set(), []
    for i, r in enumerate(rows):
        if i in used:
            continue
        used.add(i)
        t = {
            "mid": r.get("mid"),
            "mid_name": r.get("mid_name"),
            "tid": r.get("tid"),
            "indexes": [r.get("index")],
            "value": r.get("value"),
            "min": r.get("min"),
            "max": r.get("max"),
            "units": r.get("units"),
            "status": r.get("status"),
            "split": False,
            "boundary": None,
        }
        if r.get("status") != "NOT RUN":
            j = next(
                (
                    j
                    for j in range(i + 1, len(rows))
                    if j not in used and rows[j].get("status") != "NOT RUN" and _split_pair(r, rows[j])
                ),
                None,
            )
            if j is not None:
                used.add(j)
                lo = min((r, rows[j]), key=lambda x: x.get("min"))
                b = lo.get("max")
                t.update(
                    indexes=[r.get("index"), rows[j].get("index")],
                    min=lo.get("min"),
                    max=b,
                    split=True,
                    boundary=b,
                    status="PASS" if r.get("value") <= b else "FAIL",
                )
        out.append(t)
    return out


# ----------------------------------------------------------------------------- builder (live and converted)
def new_scan(stamp, source="obd_tool"):
    """Empty record for scan_<stamp> (stamp = YYYY-MM-DD_HHMM)."""
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})", stamp or "")
    return {
        "schema": SCHEMA,
        "source": source,
        "file": f"scan_{stamp}",
        "taken_at": f"{m.group(1)}T{m.group(2)}:{m.group(3)}" if m else None,
        "battery_v": None,
        "protocol": None,
        "vin": None,
        "vin_last6": None,
        "calibration": {"calid": {}, "cvn": {}},
        "ecus": {},
        "codes": {"stored": [], "pending": [], "permanent": []},
        "mil": None,
        "dtc_count": None,
        "ignition": None,
        "readiness": {},
        "since_clear": {"distance_km": None, "warmups": None, "minutes": None},
        "mil_on": {"distance_km": None, "minutes": None},
        "pids": {},
        "freeze_frame": {"dtc": None, "pids": {}},
        "mode06": [],
        "raw_dtc": {},
    }


def ecu_name(hdr):
    """Display name for a reply header: PCM/TCM/ECU#3... for CAN 11-bit, by address for 29-bit and non-CAN."""
    if hdr in ECU_NAMES:
        return ECU_NAMES[hdr]
    if header_kind(hdr) in ("can29", "noncan"):
        return ECU_ADDR_NAMES.get(int(hdr[-2:], 16), hdr)
    return hdr


def set_battery(rec, text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*V", text or "", re.I)
    rec["battery_v"] = float(m.group(1)) if m else None


def set_vin(rec, vin):
    vin = (vin or "").strip()
    rec["vin"] = vin if vin and vin != "n/a" else None
    tail = (rec["vin"] or "")[-6:]
    rec["vin_last6"] = tail if len(tail) == 6 and "*" not in tail else None


def set_calibration(rec, calid, cvn):
    """calid/cvn: {ecu_header_or_name: [str]} as read_mode09 returns them."""
    rec["calibration"] = {
        "calid": {ecu_name(h): list(v) for h, v in calid.items() if v},
        "cvn": {ecu_name(h): list(v) for h, v in cvn.items() if v},
    }


def set_dtcs(rec, mode, per_ecu, raw_lines=None, undecoded=False):
    """mode '03'/'07'/'0A'; per_ecu {header or ECU name: [codes]} (decode_dtcs output). undecoded: the reply
    had data but no codes could be read (dtc_undecoded), recorded in rec["dtc_undecoded"]."""
    kind = DTC_MODES[mode]
    if undecoded and mode not in rec.setdefault("dtc_undecoded", []):
        rec["dtc_undecoded"].append(mode)
    for key, codes in per_ecu.items():
        name = ecu_name(key)
        hdr = key if header_kind(key) and re.fullmatch(r"[0-9A-F]+", key) else ECU_HEADERS.get(name)
        e = rec["ecus"].setdefault(name, {"header": hdr, "stored": [], "pending": [], "permanent": []})
        e[kind] = list(codes)
        for c in codes:
            if c not in rec["codes"][kind]:
                rec["codes"][kind].append(c)
    if raw_lines is not None:
        rec["raw_dtc"][mode] = list(raw_lines)


def set_status(rec, status):
    """status: j1979.Readiness (PID 0101): mil, dtc_count, ignition, monitors {name: complete} (supported only)."""
    rec["mil"] = bool(status.mil)
    rec["dtc_count"] = int(status.dtc_count)
    rec["ignition"] = status.ignition or None
    for k, done in status.monitors.items():
        rec["readiness"][k] = "complete" if done else "incomplete"


def qty(value):
    """Decoded value -> {"value", "units"}: a j1979.Value -> float + unit text, else str (None stays)."""
    if value is None:
        return {"value": None, "units": None}
    if hasattr(value, "magnitude"):
        return {"value": float(value.magnitude), "units": str(value.units)}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return {"value": float(value), "units": None}
    return {"value": str(value), "units": None}


def set_pid(rec, name, value):
    rec["pids"][name] = qty(value)


def set_freeze(rec, dtc=None, name=None, value=None):
    if name is None:  # ("P0700", "title"), as j1979.freeze_dtc gives it; the .md prints that tuple
        m = re.search(r"\b[PCBU][0-9A-F]{4}\b", str(dtc[0] if isinstance(dtc, (tuple, list)) and dtc else dtc))
        rec["freeze_frame"]["dtc"] = m.group(0) if m else None
    else:
        rec["freeze_frame"]["pids"][name] = qty(value)


def mode06_uas(data):
    """{tid: unit/scaling ID} from one raw Mode 06 reply's data bytes (0x46, then 9-byte records
    MID TID UAS valHi valLo minHi minLo maxHi maxLo); a later record of the same TID wins, as in
    j1979.monitor_tests."""
    d = list(data or [])[1:]
    out = {}
    for n in range(0, len(d) - len(d) % 9, 9):
        out[d[n + 1]] = d[n + 2]
    return out


def add_mode06(rec, mid, mid_name, tid, tid_name, value, lo, hi, units=None, uas=None):
    """Append one Mode 06 result and return the row (its status drives the markdown flag)."""

    def mag(x):
        return float(getattr(x, "magnitude", x))

    if units is None:
        units = str(getattr(value, "units", "")) or None
    v, mn, mx = mag(value), mag(lo), mag(hi)
    if tid_name in ("Unknown", ""):
        tid_name = None
    name = MID_NAMES.get(mid, mid_name) if mid is not None else mid_name
    row = {
        "mid": mid,
        "mid_name": name,
        "tid": tid,
        "tid_name": tid_name,
        "index": sum(1 for r in rec["mode06"] if (r["mid"], r["mid_name"]) == (mid, name)),
        "value": v,
        "min": mn,
        "max": mx,
        "units": units,
        "status": m6_status(v, mn, mx),
    }
    if mid is not None and 0xA2 <= mid <= 0xAD:
        row["cylinder"] = mid - 0xA1
    if uas is not None:
        row["uas"], row["signed"] = int(uas), int(uas) >= 0x80
    rec["mode06"].append(row)
    return row


def finish(rec):
    """Derived fields, the same for live and converted records: since_clear, mil_on, not_supported monitors."""
    p = rec["pids"]

    def km(name):
        v = p.get(name)
        if not v or not isinstance(v.get("value"), float):
            return None
        u = v.get("units") or ""
        if u.startswith("kilometer"):
            return v["value"]
        return v["value"] * KM_PER_MI if u.startswith("mile") else None

    def minutes(name):
        v = p.get(name)
        if not v or not isinstance(v.get("value"), float):
            return None
        u = v.get("units") or ""
        return v["value"] * 60 if u.startswith("hour") else (v["value"] if u.startswith("minute") else None)

    w = p.get("WARMUPS_SINCE_DTC_CLEAR")
    rec["since_clear"] = {
        "distance_km": km("DISTANCE_SINCE_DTC_CLEAR"),
        "warmups": int(w["value"]) if w and isinstance(w.get("value"), float) else None,
        "minutes": minutes("TIME_SINCE_DTC_CLEARED"),
    }
    rec["mil_on"] = {"distance_km": km("DISTANCE_W_MIL"), "minutes": minutes("RUN_TIME_MIL")}
    from autodiag import obd_values  # it imports this module

    obd_values.derive(rec)
    if rec["readiness"]:
        if rec["ignition"] not in IGNITION_MONITORS:
            names = set(rec["readiness"])
            spark = names & (set(SPARK_MONITORS) - set(COMPRESSION_MONITORS))
            comp = names & (set(COMPRESSION_MONITORS) - set(SPARK_MONITORS))
            rec["ignition"] = "spark" if spark and not comp else ("compression" if comp and not spark else None)
        for name in BASE_MONITORS + IGNITION_MONITORS.get(rec["ignition"], []):
            rec["readiness"].setdefault(name, "not_supported")
    return rec


# ----------------------------------------------------------------------------- markdown -> record
M6_RE = re.compile(
    r"val=(?P<v>\S+)(?P<vu>.*?)\smin=(?P<lo>\S+)(?P<lu>.*?)\smax=(?P<hi>\S+)(?P<hu>.*?)"
    r"(?:\s+\[MID (?P<mid>[0-9A-F]{2}) TID (?P<tid>[0-9A-F]{2})\])?"
    r"(?P<flag>\s+(?:<-- FAIL|\(not run\)))?\s*$"
)
ONOFF = {"True": 1.0, "False": 0.0}  # how a Mode 06 on/off test's value and limits print in the .md
DTC_LINE = re.compile(r"(Stored \(confirmed\)|Pending|Permanent)\s+(.*)$")
DTC_LABEL_MODE = {"Stored (confirmed)": "03", "Pending": "07", "Permanent": "0A"}
UNDECODED = "couldn't decode"  # the scan prints this instead of "none" when dtc_undecoded
UNANSWERED = "no ECU answered (codes unknown)"  # ...and this when no ECU answered 03 / 07 (also dtc_undecoded)
NONE_BY_COUNT = "none (no reply to 03, and its own 01 01 counts 0 codes)"  # an ECU in none_by_count
NO_ANSWER_FROM = "no answer from"  # ...and "no answer from TCM (codes unknown)" when an ECU that answered 0100 didn't
NOT_READ = "not read (the scan stopped before it was read)"  # any value or section a stopped scan left unread
NOT_READ_MARK = "not read ("  # how every not-read line starts: never "none", never "not supported"


def _value_units(text):
    t = text.strip()
    if t in ("None", ""):
        return {"value": None, "units": None}
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?(?:e[-+]?\d+)?)\s*(.*)", t)
    if m:
        return {"value": float(m.group(1)), "units": m.group(2).strip() or None}
    return {"value": t, "units": None}


def _per_ecu(text):
    """'PCM: a, b; TCM: none' -> {"PCM": [a, b], "TCM": []}; 'none' / 'n/a' -> {}."""
    out = {}
    for part in text.split(";"):
        if ":" not in part:
            continue
        name, vals = part.split(":", 1)
        vals = vals.strip()
        out[name.strip()] = (
            [] if vals in ("none", "", NONE_BY_COUNT) else [v.strip() for v in vals.split(",") if v.strip()]
        )
    return out


def _mid_from_name(name):
    """Markdown name (cut at 38 chars) -> MID, or None when no or several MIDs fit."""
    hits = [m for m, n in MID_NAMES.items() if n == name] or [m for m, n in MID_NAMES.items() if n[:38] == name]
    return hits[0] if len(hits) == 1 else None


def _tid_from_desc(desc):
    if not desc or desc == "Unknown":
        return None
    hits = [t for t, n in TID_NAMES.items() if n[:34] == desc or n == desc]
    return hits[0] if len(hits) == 1 else None


def from_markdown(text, name=None):
    """Build a record from the text of a scan_*.md (any version, the old repo's too). name: file name, for the stamp."""
    stamp = None
    m = re.search(r"^# Scan (\d{4}-\d{2}-\d{2}_\d{4})", text, re.M) or re.search(
        r"scan_(\d{4}-\d{2}-\d{2}_\d{4})", name or ""
    )
    if m:
        stamp = m.group(1)
    rec = new_scan(stamp, source="markdown")
    section = "head"
    for line in text.splitlines():
        s = line.strip()
        if line.startswith("## "):
            low = s.lower()
            if low.startswith("## raw replies"):
                rec.setdefault("raw_replies", {})
            section = (
                "replies"
                if low.startswith("## raw replies")
                else "status"
                if "readiness" in low
                else "freeze"
                if "freeze" in low
                else "mode06"
                if low.startswith("## mode 6")
                else "raw"
                if "raw dtc" in low
                else "other"
            )
            continue
        if not s:
            continue
        if section == "head":
            if s.startswith("Battery:"):
                set_battery(rec, s[8:])
            elif s.startswith("Protocol:"):
                rec["protocol"] = None if s[9:].strip().startswith(NOT_READ_MARK) else (s[9:].strip() or None)
            elif s.startswith("VIN:"):
                set_vin(rec, None if s[4:].strip().startswith(NOT_READ_MARK) else s[4:])
            elif s.startswith("Calibration ID:"):
                rec["calibration"]["calid"] = {k: v for k, v in _per_ecu(s[15:]).items() if v}
            elif s.startswith("CVN:"):
                rec["calibration"]["cvn"] = {k: v for k, v in _per_ecu(s[4:]).items() if v}
            else:
                dm = DTC_LINE.match(s)
                if dm:
                    set_dtcs(
                        rec,
                        DTC_LABEL_MODE[dm.group(1)],
                        _per_ecu(dm.group(2)),
                        undecoded=any(x in dm.group(2) for x in (UNDECODED, UNANSWERED, NO_ANSWER_FROM, NOT_READ_MARK)),
                    )
        elif section == "status":
            mm = re.match(r"MIL \(check engine light\):\s*(ON|off)\s+DTC count:\s*(\d+)", s, re.I)
            if mm:
                rec["mil"] = mm.group(1).upper() == "ON"
                rec["dtc_count"] = int(mm.group(2))
                continue
            mm = re.fullmatch(r"([A-Z_]+_MONITORING)\s+(complete|INCOMPLETE)", s)
            if mm:
                rec["readiness"][mm.group(1)] = mm.group(2).lower()
                continue
            for pid, desc in PID_DESC.items():
                if s.startswith(desc + " "):
                    rec["pids"][pid] = _value_units(s[len(desc) :])
                    break
        elif section == "freeze":
            if s.startswith("Freeze-frame DTC:"):
                set_freeze(rec, dtc=s.split(":", 1)[1].strip())
            else:
                parts = s.split(None, 1)
                if parts and parts[0] in FREEZE_PIDS:
                    rec["freeze_frame"]["pids"][parts[0]] = _value_units(parts[1] if len(parts) > 1 else "")
        elif section == "mode06" and " val=" in line:
            prefix, rest = line.split(" val=", 1)
            mm = M6_RE.match("val=" + rest)
            if not mm:
                continue
            try:  # an on/off test prints True / False; the live record keeps it as 1.0 / 0.0
                v, lo, hi = (ONOFF[t] if t in ONOFF else float(t) for t in mm.group("v", "lo", "hi"))
            except ValueError:  # any other value that isn't a number: not a row
                continue
            mid_name, tid_desc = prefix[2:40].strip(), prefix[41:].strip()
            mid = int(mm.group("mid"), 16) if mm.group("mid") else _mid_from_name(mid_name)
            tid = int(mm.group("tid"), 16) if mm.group("tid") else _tid_from_desc(tid_desc)
            tid_name = TID_NAMES.get(tid) if tid is not None and tid < 0x80 else None
            add_mode06(
                rec,
                mid,
                mid_name,
                tid,
                tid_name,
                v,
                lo,
                hi,
                units=mm.group("vu").strip() or None,
            )
        elif section == "replies":
            mm = re.match(r"([0-9A-F]{2,8}):\s*(\[.*\])\s*$", s)
            rec.setdefault("raw_replies", {})
            lines = None
            if mm:
                try:
                    lines = ast.literal_eval(mm.group(2))
                except (ValueError, SyntaxError):
                    pass
                if not isinstance(lines, list) or not all(isinstance(x, str) for x in lines):
                    lines = None  # only a list of reply lines is a reply
            if lines is None:  # a line that doesn't parse: kept as text, never dropped
                rec.setdefault("raw_unparsed", []).append(s)
            else:
                rec["raw_replies"][mm.group(1)] = lines
        elif section == "raw":
            mm = re.match(r"(03|07|0A):\s*(\[.*\])\s*$", s)
            if mm:
                try:
                    rec["raw_dtc"][mm.group(1)] = list(ast.literal_eval(mm.group(2)))
                except (ValueError, SyntaxError):
                    pass
    why = md_stopped(text)
    if why:
        rec["stopped"] = why
    nr = md_not_read(text)
    if nr:  # a section the scan says it couldn't read carries nothing, as in a live scan's own record ...
        rec["not_read"] = nr
        blank = new_scan(stamp)
        # ... except what a scan that names them read before it stopped: the scan kept that part of its section
        gone = nr[1:] if re.search(r"^" + re.escape(NOT_READ_LINE), text, re.M) else nr
        for sec, keys in (
            ("readiness", ("readiness", "mil", "dtc_count")),
            ("pids", ("pids", "since_clear", "mil_on")),
            ("freeze_frame", ("freeze_frame",)),
            ("mode06", ("mode06",)),
        ):
            if sec in gone:
                rec.update({k: blank[k] for k in keys})
    return finish(rec)


NOT_READ_LINE = "Not read in this scan: "  # the scan writes it (failed scans only), then the sections, comma-joined
NOT_READ_LEGACY = (
    "python-obd could not connect",
    "couldn't read: the adapter wasn't confirmed restored",
    "couldn't read: python-obd stopped",
)


STOPPED_CTRL_C = "Ctrl-C"  # `stopped` of a scan stopped by Ctrl-C (or SIGTERM / SIGHUP, which take that path)


def md_stopped(text):
    """Why a scan .md says its read stopped: "Ctrl-C", the error it names, or None (not said)."""
    m = re.search(
        r"^couldn't read: (?:stopped \((Ctrl-C)\)|the read stopped \((.*)\)) (?:while reading|at) ", text, re.M
    )
    return (m.group(1) or m.group(2)) if m else None


def md_not_read(text):
    """not_read from a scan .md: the scan's "Not read in this scan: …" line, else (an .md written before that
    line) any of its couldn't-read messages = every section, unknown rather than absent. [] for a full read."""
    m = re.search(r"^" + re.escape(NOT_READ_LINE) + r"(.+?)\.?\s*$", text, re.M)
    if m:
        got = [x.strip() for x in m.group(1).split(",")]
        return [x for x in SCAN_SECTIONS if x in got] or list(OBD_SECTIONS)
    return list(LEGACY_SECTIONS) if any(x in text for x in NOT_READ_LEGACY) else []


# ----------------------------------------------------------------------------- files
def json_path(path):
    return Path(path).with_suffix(".json")


def save(rec, path, new=False):
    """Write rec as JSON to `path` (a .json path, or the .md it belongs next to). new=True: never replace a file
    (raises FileExistsError), for a live scan's twin."""
    p = json_path(path)
    with p.open("x" if new else "w", encoding="utf-8") as f:
        f.write(dumps(rec))
    return p


def dumps(rec):
    """JSON text: indented, one line per Mode 06 row and per value row so diffs and eyeballing stay easy."""
    keys = [k for k in ("mode06", "values") if k in rec]
    body = dict(rec, **{k: f"\0{k}" for k in keys})
    text = json.dumps(body, indent=1, ensure_ascii=False)
    for k in keys:
        rows = rec.get(k) or []
        lst = "[\n  " + ",\n  ".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n ]" if rows else "[]"
        text = text.replace(f'"\\u0000{k}"', lst)
    return text + "\n"


class UnreadableFile(ValueError):
    """A data file autodiag can't read: cut short, not text, not JSON, or not the shape its schema says. The
    message names the file, so the user knows which one to move aside (audit B-11, B-12)."""

    def __init__(self, path, why):
        self.path, self.why = Path(path), why
        super().__init__(f"{path}: {why}")


def _is_num(v):
    return isinstance(v, int | float) and not isinstance(v, bool)


def check_record(rec, path):
    """Raise UnreadableFile unless `rec` has the shapes the analysis commands rely on: an object; codes,
    since_clear, readiness, pids and freeze_frame objects (or null); code lists of strings; since_clear numbers
    (or null); dtc_undecoded a list of strings; mode06 a list of objects whose value is a number (min and max a
    number or null, status a string or null)."""
    if not isinstance(rec, dict):
        raise UnreadableFile(path, f"holds a JSON {type(rec).__name__}, not a scan record")
    for key in ("codes", "since_clear", "readiness", "pids", "freeze_frame"):
        if rec.get(key) is not None and not isinstance(rec[key], dict):
            raise UnreadableFile(path, f'"{key}" is not an object')
    for kind, codes in (rec.get("codes") or {}).items():
        if codes is not None and not (isinstance(codes, list) and all(isinstance(c, str) for c in codes)):
            raise UnreadableFile(path, f'"codes.{kind}" is not a list of strings')
    for key, v in (rec.get("since_clear") or {}).items():
        if v is not None and not _is_num(v):
            raise UnreadableFile(path, f'"since_clear.{key}" is not a number')
    und = rec.get("dtc_undecoded")
    if und is not None and not (isinstance(und, list) and all(isinstance(x, str) for x in und)):
        raise UnreadableFile(path, '"dtc_undecoded" is not a list of strings')
    if not all(isinstance(v, str) for v in (rec.get("readiness") or {}).values()):
        raise UnreadableFile(path, '"readiness" values are not strings')
    m6 = rec.get("mode06")
    if m6 is not None and not (isinstance(m6, list) and all(isinstance(r, dict) for r in m6)):
        raise UnreadableFile(path, '"mode06" is not a list of objects')
    for i, r in enumerate(m6 or []):
        if not _is_num(r.get("value")):
            raise UnreadableFile(path, f'"mode06[{i}].value" is not a number')
        if r.get("status") is not None and not isinstance(r["status"], str):
            raise UnreadableFile(path, f'"mode06[{i}].status" is not a string')
        for key in ("min", "max"):  # a one-sided limit may be null
            if r.get(key) is not None and not _is_num(r[key]):
                raise UnreadableFile(path, f'"mode06[{i}].{key}" is not a number')
    return rec


def load_scan(path):
    """Structured record for one scan: its .json if present, else converted from the .md (nothing written).
    UnreadableFile (a ValueError naming the file) when the file is cut, not text, or not a scan record."""
    p = Path(path)
    j = json_path(p)
    if j.exists():
        try:
            rec = json.loads(j.read_bytes().decode("utf-8"))
        except UnicodeDecodeError as ex:
            raise UnreadableFile(j, f"not UTF-8 text (byte {ex.start})") from None
        except json.JSONDecodeError as ex:
            raise UnreadableFile(j, f"not valid JSON ({ex})") from None
        check_record(rec, j)
    else:
        md = p.with_suffix(".md")
        rec = from_markdown(md.read_text(encoding="utf-8", errors="replace"), md.name)
    if isinstance(rec, dict):
        rec.setdefault("not_read", [])
        if rec.get("file") and p.stem.startswith(f"{rec['file']}_"):
            rec["file"] = p.stem  # a second scan in the same minute is saved as <name>_2: not the first one's name
    return rec


def not_read(rec):
    """Set of scan sections that couldn't be read (see `not_read` in the schema)."""
    nr = (rec or {}).get("not_read") or []
    return {x for x in nr if x in SCAN_SECTIONS} if isinstance(nr, list) else set(OBD_SECTIONS)


def scan_files(vehicle_dir):
    """One path per scan stem under <vehicle_dir>/scans (the .md, else the .json), oldest first."""
    d = Path(vehicle_dir) / "scans"
    stems = {}
    for p in sorted(d.glob("scan_*.json")) + sorted(d.glob("scan_*.md")):
        stems[p.stem] = p
    return [stems[k] for k in sorted(stems)]


def load_scans(vehicle_dir):
    """Every scan of a vehicle as records, oldest first."""
    return [load_scan(p) for p in scan_files(vehicle_dir)]


# ----------------------------------------------------------------------------- CLI
def _targets(args):
    paths = []
    for a in args or ["."]:
        p = Path(a)
        if p.is_dir():
            d = p / "scans" if (p / "scans").is_dir() else p
            paths += sorted(d.glob("scan_*.md"))
        elif p.suffix == ".md" and p.exists():
            paths.append(p)
        else:
            sys.exit(f"{a}: not a scan .md or a vehicle/scans dir")
    return paths


def convert(args, force=False, stdout=False):
    paths = _targets(args)
    if not paths:
        print("no scans/scan_*.md here")
    for md in paths:
        rec = from_markdown(md.read_text(encoding="utf-8", errors="replace"), md.name)
        if stdout:
            print(dumps(rec), end="")
            continue
        j = json_path(md)
        if j.exists():
            try:
                live = json.loads(j.read_text(encoding="utf-8")).get("source") == "obd_tool"
            except (ValueError, AttributeError):
                live = False
            if live or not force:
                print(f"kept   {j}" + (" (written by a live scan)" if live else " (exists; --force to rewrite)"))
                continue
        save(rec, md)
        c = rec["codes"]
        print(
            f"wrote  {j}  (codes {len(c['stored'])} stored / {len(c['pending'])} pending / "
            f"{len(c['permanent'])} permanent, {len(rec['readiness'])} monitors, {len(rec['mode06'])} Mode 06 rows)"
        )


def number(v):
    """A scaled reading for people: one decimal from 10 up, three below (50.196 -> 50.2, 82.0 -> 82). The saved
    record keeps the whole value."""
    return f"{round(v, 1 if abs(v) >= 10 else 3):.10g}" if isinstance(v, float) else f"{v}"
