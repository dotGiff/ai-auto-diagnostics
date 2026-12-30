"""The read-only guard: every allow-list between autodiag and the car, in one module.

Ported from the old repo's `obd_tool.py` (the `raw` allow-list) and `make_profile.py` (the make-profile core),
unchanged in what they allow. The session (`adapter/session.py`) is the only code that writes to the serial port,
and it checks one of these before every write:

- `blocked(cmd)`: generic OBD-II. Read-only modes (READ_MODES: 01, 02, 03, 05, 06, 07, 09, 0A) and informational
  adapter commands (ADAPTER_CMDS). Everything else is refused: 04, 21, 22, UDS, ATCAF0, STPX, ATSH...
- `link_blocked(cmd, profile)`: the adapter commands a module link may write (LINK_CMDS): ATH0/1, ATSH and ATCRA
  with a module ID from the profile, the bus switches, ATTP to re-arm the receive filter, OBD_FILTER.
- `module_blocked(profile, bus, request_id, request)`: a make profile's enhanced reads. The request ID must be in
  the profile's module table on that bus, the service one the profile enables, a 22 read exactly one DID and a 21
  read exactly one local identifier the profile names for that module.
- `validate(profile)`: a make profile can name modules, identifiers and read services from ENABLEABLE. It can never
  enable a CORE_BLOCKED service or add a mode: a profile that tries is refused when it loads (ProfileError).
- `clear_permit(...)`: clearing codes (mode 04) is the one write to the car. The session sends it only after it
  reads 0100, ATRV and 010C itself and this check passes: the owner said yes (`--yes`), the ECU answered, and RPM
  and battery voltage show key on, engine off. In between, the session saves a new scan of the car (codes and freeze
  frame) and sends 04 only if that scan was saved with its codes read (`Elm.clear_codes`, `clear_codes_known`).

29-bit CAN (ticket 13): a profile whose default bus is protocol 7 or 9 (CAN29_PROTOCOLS) names its modules by the
full ISO 15765-4 physical IDs, request 18DA<target>F1 and response 18DAF1<target>, and nothing else is a module ID
there: no functional or broadcast target, no other priority, tester or format byte. Its link may set only those
headers and filters, the priority 18 and the functional OBD header (18DB33F1) it puts back. Same requests, same
services as 11-bit CAN. The 11-bit and Class 2 header commands are refused on it, and the 29-bit ones on them.

GM Class 2 (SAE J1850 VPW, ticket 38): a profile whose default bus is protocol 2 talks to one-byte module addresses
(two hex digits) with header `6C <addr> F1` and only the Class 2 reads in CLASS2_ENABLEABLE. Every service
in CORE_BLOCKED and CLASS2_BLOCKED stays refused there, $AE (device control) included.

The Class 2 probe (ticket 40, `autodiag module discover` on Class 2): `class2_probe_blocked(profile, target,
request)` allows exactly three reads, none of them a profile can enable (CLASS2_PROBE): 3F (tester present) only to
every node (FE), 3C with an ID block (CLASS2_ID_BLOCKS: never the VIN blocks) only to a module in the profile, and
22 <hi> <lo> 01 only to the profile's sweep module. FE is the one header outside the module table, and only the
probe's link may set it (`probe_link_blocked`); nothing but that 3F goes to it, and the session refuses any generic
read while it is set.

Active tests (ticket 41, `autodiag active-test`): `active_blocked(profile, target, os_id, request)` is the one path
for $AE. It allows only the exact bytes a named test in the profile lists for that module and that operating system ID
(OS ID, read from the car with 3C 0A), and 20 (return to normal) to the same module. The session sends them only with
an `active_permit(...)`: the test is in the profile, the OS ID is listed, the test is confirmed on a real truck or the
person asked to try it, the car's speed, RPM and voltage are what the test needs, and the person typed yes. Every
other path above still refuses $AE.

Nothing in a make profile, a config file or an argument can widen these lists.
"""

from __future__ import annotations

import math
import re
import string
from dataclasses import dataclass
from types import MappingProxyType

from autodiag.contract import GuardRefusal, UserError

# ------------------------------------------------------------------------------------------- generic OBD-II
# OBD requests: hex only, first byte a read-only service (SAE J1979): 01 current data, 02 freeze frame,
# 03 stored codes, 05 O2 sensor tests (non-CAN), 06 on-board test results, 07 pending codes, 09 vehicle info,
# 0A permanent codes. An odd digit count is allowed (the ELM's trailing "expected replies" digit).
# Mode 22 / UDS / KWP services are refused here even when they only read: only a make profile's named reads
# (module_blocked) reach them.
READ_MODES = frozenset({"01", "02", "03", "05", "06", "07", "09", "0A"})
# Adapter commands that only report, or set how replies are shown / which read is sent. Not here, on purpose:
# ATCAF0 (formatting off: the next "data" goes out as a raw CAN frame, e.g. 01 04 = clear codes), STPX/STPXR
# (send any message), ATWM/ATSD/ATPP/ATFC/ATCEA (keep-alive message, EEPROM, flow control, raw addressing),
# ATMA/STM (bus monitors), ATBRD/STSBR (baud: can lose the port), ATSH (a header turns a "read" into a frame
# to any CAN ID: ATSH 3B3 then 01 11 22 ...; generic reads never need it), and every command not named.
ADAPTER_CMDS = (
    r"ATZ", r"ATWS", r"ATD", r"ATI", r"AT@1", r"ATDPN?", r"ATRV", r"ATCS", r"ATIGN", r"ATKW",
    r"ATPPS", r"ATBD", r"ATE[01]", r"ATL[01]", r"ATS[01]", r"ATH[01]", r"ATCAF1", r"ATAT[0-2]",
    r"ATST[0-9A-F]{2}", r"ATSPA?[0-9A-C]", r"ATTPA?[1-9A-C]",
    r"STI", r"STDI", r"STSN", r"STMFR", r"STDICPO",
)  # fmt: skip
ADAPTER_RE = re.compile("|".join(ADAPTER_CMDS))

# ISO 14229 (UDS) / ISO 14230 (KWP) / SAE J1979 services that write, clear, actuate or unlock.
CORE_BLOCKED = MappingProxyType({
    "04": "clear DTCs (use the clear command)", "08": "on-board actuator test",
    "10": "diagnostic session control", "11": "ECU reset", "14": "clear diagnostic info",
    "27": "security access (seed/key)", "28": "communication control", "2C": "define data ID",
    "2E": "write data by ID", "2F": "I/O control (actuator)", "30": "I/O control (KWP actuator)",
    "31": "routine control", "34": "request download", "35": "request upload", "36": "transfer data",
    "37": "transfer exit", "3B": "write data (KWP)", "3D": "write memory by address",
    "85": "DTC setting control",
})  # fmt: skip
# Why generic OBD-II refuses a mode: the core blocklist, plus services 21 and 22 (reads, but only through a make
# profile).
KNOWN_WRITES = MappingProxyType({
    **CORE_BLOCKED,
    "21": "manufacturer data (service 21: only a make profile's named reads)",
    "22": "manufacturer data (Mode 22: only a make profile's named reads)",
})  # fmt: skip


def normalize(cmd: str) -> str:
    """The command as it will be sent: all whitespace removed, upper case (so an embedded CR can't smuggle a
    second command through)."""
    return "".join(str(cmd or "").split()).upper()


def blocked(cmd: str) -> str | None:
    """Reason string if generic OBD-II must refuse this command, else None. Allow-list: read-only OBD services
    (READ_MODES) and the adapter commands in ADAPTER_CMDS; everything else is refused."""
    c = normalize(cmd)
    if c.startswith(("AT", "ST")):
        return None if ADAPTER_RE.fullmatch(c) else "adapter command not on the read-only list"
    if len(c) < 2 or any(ch not in "0123456789ABCDEF" for ch in c):
        return "not a hex OBD request"
    if c[:2] in READ_MODES:
        return None
    return f"mode {c[:2]} = " + KNOWN_WRITES.get(c[:2], "not a read-only OBD mode")


# ------------------------------------------------------------------------------------------- make profiles
# Read-only services a profile may enable, with the exact request length (hex digits) each must have. Read-only
# mappings, so nothing can widen them at run time.
ENABLEABLE = MappingProxyType(
    {
        "22": 6,  # read data by identifier: 22 + one 2-byte DID
        # KWP2000 readDataByLocalIdentifier (ISO 14230-3): 21 + one 1-byte identifier. It only reads: the request
        # has no field for a value, and writing by local identifier is its own service, 3B (30 for outputs), both
        # in CORE_BLOCKED.
        "21": 4,
        # KWP2000 readDiagnosticTroubleCodes (ISO 14230-3 clause 8.1, listed at https://www.ime-actia.de/en/?p=5089):
        # 13 + one byte that says which group of codes. The request has no value to write, and clearing is its own
        # service, 14, in CORE_BLOCKED. Measured on a 2009 hybrid, 13 B0 and 13 80 answer 53 and a list
        # (https://github.com/alrighdee/BETSY docs/PROTOCOL.md 7.1). The standard's own text was not read, so 13 is
        # tighter than the others: only the exact request a profile names for that one module (Module.code_request).
        "13": 4,
        "1901": 6,  # number of DTCs by status mask: 19 01 <mask>
        "1902": 6,  # DTCs by status mask: 19 02 <mask>
        "3E00": 4,  # tester present, no sub-function bits
    }
)
BUS_CMDS = ("STP 33", "STP 53", "STPR")  # OBDLink FRPM 8.6: HS-CAN ISO 15765 11/500, MS-CAN ISO 15765 11/125, query
# How to get back to each default bus, by its ATDPN protocol: (STN command, STPR reply that proves it).
# A non-default bus must leave with exactly this command and confirm with exactly ("STPR", reply).
DEFAULT_BUS_RETURN = {"6": ("STP 33", "33")}  # ISO 15765-4 CAN 11/500 on HS-CAN (OBDLink FRPM 8.6)
DEFAULT_HEADER = "7DF"  # SAE J1979 functional request ID, CAN 11-bit: what every other tool sends to
# Module IDs a profile may use (CAN 11-bit diagnostic range). Requests: 700-7F7 minus the functional broadcast and
# the J1979 response IDs (OBD_RESPONSE_IDS); responses: 700-7FF minus the broadcast, never equal to a request.
# Anything else (e.g. 3B3, a normal network message) could be a frame some module acts on, so no profile can name it.
REQUEST_ID_RANGE = (0x700, 0x7F7)
RESPONSE_ID_RANGE = (0x700, 0x7FF)
OBD_RESPONSE_IDS = range(0x7E8, 0x7F0)
# ISO 15765-4 (CAN 11-bit): the engine ECU answers on the first J1979 response ID and is asked on that minus 8.
# The enhanced logger may address only this module on the default bus (validate() refuses other log DIDs).
ENGINE_REQUEST_ID = format(OBD_RESPONSE_IDS[0] - 8, "X")
LOG_COLUMN = re.compile(r"[a-z][a-z0-9]*(?:_[A-Za-z0-9]+)*")  # log CSV style: rpm, coolant_C, o2_b1s2_V
# CAN protocols a link can re-select after a read with ATTP (re-arms the receive filter): 6/7 ISO 15765-4 500k
# 11/29-bit, 8/9 250k.
REARM_PROTOCOLS = "6789"
# The receive filter for the engine computers' replies on 11-bit CAN, all eight OBD_RESPONSE_IDS and nothing else: the
# ELM327 datasheet's own example (ELM327DSK p. 48, "Using the CAN Mask and Filter"), taken by every ELM327 since v1.0
# and by the OBDLink (FRPM rev. F p. 14). It chooses what the adapter listens to; nothing is sent to the car.
OBD_FILTER = (f"ATCF {OBD_RESPONSE_IDS[0]:X}", f"ATCM {0x7FF & ~(len(OBD_RESPONSE_IDS) - 1):X}")
DTC_MASK_REQUIRED = 0x0D  # ISO 14229-1 status bits 0 (testFailed), 2 (pending), 3 (confirmed): what reports show

# Everything a module link may write, as sent (one space where the adapter expects it). A request passes
# module_blocked() first.
LINK_CMDS = re.compile(
    r"ATH[01]|ATSH [0-9A-F]{3}|ATCRA( [0-9A-F]{3})?|ATTP [6-9]|STP 33|STP 53|STPR|[0-9A-F]{2}( [0-9A-F]+)?"
    r"|ATSH 6C [0-9A-F]{2} F1|ATSH 68 6A F1|ATSR F1|ATAR|ATAL|ATNL|ATDPN"
    r"|ATCP 18|ATSH DA [0-9A-F]{2} F1|ATSH DB 33 F1|ATCRA 18 DA F1 [0-9A-F]{2}"
    rf"|{'|'.join(OBD_FILTER)}"
)
CAN_LINK_ONLY = re.compile(
    rf"ATSH [0-9A-F]{{3}}|ATCRA( [0-9A-F]{{3}})?|ATTP [6-9]|STP 33|STP 53|STPR|{'|'.join(OBD_FILTER)}"
)
CAN29_LINK_ONLY = re.compile(r"ATCP 18|ATSH DA [0-9A-F]{2} F1|ATSH DB 33 F1|ATCRA 18 DA F1 [0-9A-F]{2}")
CLASS2_LINK_ONLY = re.compile(r"ATSH 6C [0-9A-F]{2} F1|ATSH 68 6A F1|ATSR F1|ATAR|ATAL|ATNL")

# ------------------------------------------------------------------------------------- 29-bit CAN (ISO 15765-4)
# ATDPN 7 = 29-bit 500k, 9 = 29-bit 250k (ELM327 datasheet, ELM327DSH, p. 24). ISO 15765-4 normal fixed addressing:
# priority 18, DA (one module) or DB (functional), target, source; F1 = the scan tool. 18DB33F1 is the OBD request to
# every ECU, what the adapter sends with no ATSH (OBDLink FRPM rev. F p. 14).
# As sent, a form every ELM327 and OBDLink takes: AT CP sets the priority byte (ELM327DSH p. 13), AT SH the other three
# (p. 23), AT CRA with four bytes the one ID let through (p. 14; FRPM p. 14). Flow control goes to the request ID, the
# reply's with its last two bytes swapped (FRPM p. 61), so a response must carry its own request's target.
# On an 11-bit protocol the adapter would keep only the last 11 bits of a three-byte AT SH (ELM327DSH p. 23), some other
# CAN ID: the link reads ATDPN before it sets any of these.
CAN29_PROTOCOLS = ("7", "9")
CAN29_PRIORITY = "18"
CAN29_DEFAULT_HEADER = "DB 33 F1"
# Targets a profile may name: 00-EF. F0-FD are testers, FE/FF every node (SAE J2178-1), 33 the functional OBD address.
CAN29_TARGET_RANGE = (0x00, 0xEF)
CAN29_NOT_MODULE = frozenset({"33"})

# ------------------------------------------------------------------------------------- GM Class 2 (J1850 VPW)
# Facts (research notes 2026-12-16, sources named there): Class 2 is SAE J1850 VPW at 10.4 kbit/s, ATDPN 2
# (ELM327 datasheet, ELM327DSJ, protocol numbers p. 36). A physical request goes out with header 6C <target> F1
# (F1 = the scan tool), the module answers 6C F1 <source> (fastfieros.com VPW page; PcmHammer VPW.cs, facts only).
# The legislated OBD header is 68 6A F1, what the adapter sends with no ATSH. No ISO-TP: a long answer is several
# frames, one per line.
# Receive filter: ELM327 AT SR / AT RA "only accept responses addressed to hh" (ELM327DSJ p. 24): it filters on the
# target byte, not the sender. So the link sets AT SR F1 (only frames sent to the scan tool) and keeps the frames of
# the module it asked by their sender byte in software (the 6C F1 <addr> header key). AT AR (p. 12) puts automatic
# receive back. AT AL / AT NL: allow long (more than 7 data bytes) messages and back to normal (p. 12).
CLASS2_PROTOCOL = "2"
CLASS2_TESTER = "F1"
CLASS2_DEFAULT_HEADER = "68 6A F1"
CLASS2_REPLY_PREFIX = "6CF1"  # reply header key before the sender byte (scan_data.parse_frame keys all 3 bytes)
# Reads a Class 2 profile may enable, with the exact request length (hex digits):
#   19 <status mask> FF 00  trouble codes by status, all groups (one frame per code, ends 00 00 and any status)
#   22 <hi> <lo> 01         one parameter by ID; GM requests carry a trailing 01 (research: reported, two sites)
#   3C <block>              read a data block (VIN pieces, part numbers)
#   20                      return to normal mode (ends any diagnostic state; sends nothing to the car's outputs)
# Not here on purpose: $12 (freeze frame): its request form is not in the research. $3F (tester present to all
# nodes, FE) is the probe's only (CLASS2_PROBE), never a profile's.
CLASS2_ENABLEABLE = MappingProxyType({"19": 8, "22": 8, "3C": 4, "20": 2})
# Class 2 services that write, clear, actuate, unlock, program or silence modules, on top of CORE_BLOCKED (04 10 11
# 14 27 28 2C 34-37 3B ...). Research notes: "Read but risky" and "Write/actuate/unlock" lists.
CLASS2_BLOCKED = MappingProxyType({
    "23": "read memory by address (raw memory, not a named read)",
    "2A": "dynamic data streaming (can flood the bus)",
    "A0": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "A1": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "A2": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "A3": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "A4": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "A5": "GM mode switch (A0-A5: 4x, programming and test modes)",
    "AE": "device control (active test; opens only through ticket 41's checked path)",
})  # fmt: skip
# One-byte module addresses a Class 2 profile may name: 00-EF, minus the legislated OBD targets 6A / 6B. F0-FD are
# scan tools (F1 is this one), FE is every node, FF is not an address: none of them is a module.
CLASS2_ADDRESS_RANGE = (0x00, 0xEF)
CLASS2_NOT_MODULE = frozenset({"6A", "6B"})
CLASS2_MASK_REQUIRED = 0x52  # bits 1 failing now, 4 history (stored), 6 failed this key-on (pending)
CLASS2_STATUS_MASK_DEFAULT = "D2"  # research: 19 D2 FF 00 includes pending codes
# The Class 2 probe's own reads (ticket 40), with the exact request length (hex digits). Separate from
# CLASS2_ENABLEABLE: no make profile can name them; only class2_probe_blocked() lets them through.
#   3F              tester present, to every node (header 6C FE F1): who is on the bus (research: $3F, FE = all nodes)
#   3C <block>      an ID block (CLASS2_ID_BLOCKS: hardware number, calibration ID, operating system ID)
#   22 <hi> <lo> 01 one parameter, to the profile's sweep module only (the opt-in sweep)
CLASS2_PROBE = MappingProxyType({"3F": 2, "3C": 4, "22": 8})
CLASS2_ALL_NODES = "FE"
# 04 hardware number, 08 calibration ID, 0A operating system ID (research notes). The probe skips 01-03 (VIN
# pieces); the GM profile reads them.
CLASS2_ID_BLOCKS = frozenset({"04", "08", "0A"})
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class ProfileError(ValueError):
    """A make profile that would widen the core rules, or is malformed. Never loaded."""


class Refused(GuardRefusal):
    """The guard refused a write; nothing was sent."""

    def __init__(self, cause: str, fix: str = "Send only what the guard allows (see `autodiag raw --help`).") -> None:
        super().__init__("refused", cause, fix)


@dataclass(frozen=True)
class Bus:
    """name: e.g. "HS-CAN". protocol: ATDPN number this bus reads as (6 = ISO 15765-4 CAN 11/500).
    default: the bus OBD-II itself uses (no switch). enter/leave: adapter commands to switch to it and back
    (BUS_CMDS only; each must answer OK); confirm: (command, expected reply line) sent after `leave` to prove
    the adapter is back, e.g. ("STPR", "33"). enter_confirm: (command, expected reply) sent after `enter` to
    prove the switch took, e.g. ("STPR", "53")."""

    name: str
    protocol: str
    default: bool = False
    enter: tuple = ()
    leave: tuple = ()
    confirm: tuple = ()
    enter_confirm: tuple = ()


@dataclass(frozen=True)
class Module:
    """One module: request_id / response_id (CAN 11-bit, 3 hex, inside REQUEST_ID_RANGE / RESPONSE_ID_RANGE; CAN
    29-bit, 8 hex, 18DA<target>F1 / 18DAF1<target>),
    bus name, confidence (checked / seen / reported / unknown), source. presence_did: an identifier any present
    module answers (discovery). Names are unique in a profile: a module on two buses needs two entries."""

    name: str
    request_id: str
    response_id: str
    bus: str
    confidence: str
    source: str
    presence_did: str | None = None
    note: str = ""
    # The trouble-code request this module answers instead of the profile's 19 02 (CAN): "13" + one group byte, e.g.
    # "13B0". "" = 19 02 <dtc_mask>.
    code_request: str = ""
    code_note: str = ""  # how sure the code read is on this module; shown with its result


@dataclass(frozen=True)
class Part:
    """One value, or a row of `count` equal ones, inside a long read (Did.parts). at: first byte, counted from 0 after
    the echoed identifier; step: bytes from one to the next (0 = nbytes); each is raw * mul / div + add.
    sum_to: for block or cell voltages, whose scale differs by model. (did, part name) = the pack voltage their sum
    must agree with before they are shown; () = no pack voltage is known here, so they are never shown as volts."""

    name: str
    at: int
    nbytes: int
    unit: str
    mul: float = 1
    div: float = 1
    add: float = 0
    signed: bool = False
    count: int = 1
    step: int = 0
    sum_to: tuple | None = None

    def decode(self, data):
        """The values, or None when the reply is too short to hold them all."""
        step = self.step or self.nbytes
        if len(data) < self.at + step * (self.count - 1) + self.nbytes:
            return None
        spots = (self.at + step * i for i in range(self.count))
        raws = (int.from_bytes(bytes(data[i : i + self.nbytes]), "big", signed=self.signed) for i in spots)
        return [r * self.mul / self.div + self.add for r in raws]


@dataclass(frozen=True)
class Did:
    """One identifier: raw bytes big-endian (two's complement when signed); value = raw * mul / div + add.
    source: the label shown until it answers on this car. column: short name for a log column."""

    did: str
    name: str
    module: str
    nbytes: int
    unit: str
    confidence: str
    source: str
    mul: float = 1
    div: float = 1
    add: float = 0
    signed: bool = False
    column: str = ""
    # The read service. CAN: "22" (did = 4 hex) or "21" (one local identifier, did = 2 hex). GM Class 2: "22" (one
    # parameter, did = 4 hex) or "3C" (one data block, did = its 2-hex block number).
    service: str = "22"
    text: bool = False  # the bytes are ASCII text (a part number), not a number
    parts: tuple = ()  # CAN: what is known inside a long block (nbytes 0); the value stays the raw bytes
    length: int = 0  # the parts hold only for a reply of exactly this many bytes (0 = any that is long enough)
    numbers: bool = False  # nbytes 0: the source says the block holds numbers, so bytes that look like text aren't

    def decode(self, data):
        """Value from the data bytes after the echoed DID, or None when the length is wrong. nbytes 0 (Class 2
        and service 21): length and scaling not known, so the value is the bytes as hex (or as text), never a made-up
        number."""
        if self.nbytes == 0:
            if not data:
                return None
            if not self.text:
                return " ".join(f"{b:02X}" for b in data)
        elif len(data) != self.nbytes:
            return None
        if self.text:
            try:
                t = bytes(data).decode("ascii").strip("\x00 ")
            except UnicodeDecodeError:
                return None
            return t if t and t.isprintable() else None  # blank (all 00 or spaces) is "not read", never ""
        raw = int.from_bytes(bytes(data), "big", signed=self.signed)
        v = raw * self.mul / self.div + self.add
        return int(v) if float(v).is_integer() and self.mul == self.div == 1 and not self.add else v


@dataclass(frozen=True)
class ActiveBytes:
    """The bytes of one active test for one operating system: $AE bytes differ by OS, so each OS ID has its own."""

    os_id: str  # the module's 3C 0A reply, hex ("11223344")
    request: str  # the whole request after the header, hex, starting AE
    confirmed: bool  # seen to work on a real truck with this OS ID; False: only with --try-unconfirmed
    source: str  # where the bytes and the OS ID come from


@dataclass(frozen=True)
class ActiveTest:
    """One named active test (GM Class 2 $AE device control) of one module."""

    name: str  # what the person types: lower-case letters, digits and hyphens
    module: str  # a module name in the profile
    what: str  # what the person will see or hear, e.g. "sweeps every gauge needle"
    engine: str  # "off" or "running": what the test needs
    seconds: float  # the hard end: control is handed back at this time
    variants: tuple = ()  # ActiveBytes, one per OS ID


@dataclass(frozen=True)
class MakeProfile:
    make: str
    names: tuple  # make names as written in profile.md (case-insensitive)
    wmis: tuple  # VIN world manufacturer identifiers (first 3 characters)
    buses: tuple
    modules: tuple
    dids: tuple
    services: tuple  # keys of ENABLEABLE this make uses, e.g. ("21", "22", "1901", "1902", "3E00")
    attribution: str = ""  # where the tables come from, with licence
    # Module trouble codes (UDS 19 02 <mask>). dtc_mask: the status mask this make's own tools send (2 hex digits;
    # "" = no module code read). dtc_form: how this make's tools print a code, from {code} (letter + 4) and {ft}
    # (failure type, 2 hex). dtc_source: where both came from.
    dtc_mask: str = ""
    dtc_form: str = "{code}:{ft}"
    dtc_source: str = ""
    codes_note: str = ""  # one line printed under the module codes: what they can't show
    log_dids: tuple = ()  # DIDs the enhanced logger adds as log columns (each needs a column), in column order
    # Class 2 probe sweep (ticket 40): the one module a 22 sweep may address (a module name), the named parameters
    # asked first ((4-hex ID, name, source), ...), and the default range after them ((first, last), 4 hex each).
    sweep_module: str = ""
    sweep_pids: tuple = ()
    sweep_range: tuple = ()
    # Class 2 active tests (ActiveTest), sent only through active_permit and active_blocked
    active_tests: tuple = ()

    def bus(self, name):
        return next((b for b in self.buses if b.name == name), None)

    def default_bus(self):
        return next(b for b in self.buses if b.default)

    def bus_order(self):
        """Buses in the order reads visit them: the default first (no switch), then each extra bus once."""
        return [self.default_bus()] + [b for b in self.buses if not b.default]

    def modules_in_bus_order(self, modules=None):
        """Modules grouped by bus in bus_order(), profile order within a bus: one switch per extra bus."""
        mods = list(self.modules if modules is None else modules)
        return [m for b in self.bus_order() for m in mods if m.bus == b.name]

    def module(self, name):
        return next((m for m in self.modules if m.name == name), None)

    def module_at(self, bus, request_id):
        rid = norm(request_id)
        return next((m for m in self.modules if m.bus == bus and m.request_id == rid), None)

    def did(self, did, module=None):
        d = norm(did)
        return next((x for x in self.dids if x.did == d and (module is None or x.module == module)), None)

    def dids_for(self, module):
        return [d for d in self.dids if d.module == module]

    @property
    def class2(self):
        """True for a GM Class 2 (J1850 VPW) profile: its default bus is protocol 2."""
        return any(b.default and b.protocol == CLASS2_PROTOCOL for b in self.buses)

    @property
    def can29(self):
        """True for a 29-bit CAN profile: its default bus is protocol 7 or 9."""
        return any(b.default and b.protocol in CAN29_PROTOCOLS for b in self.buses)


def norm(s) -> str:
    """As sent: whitespace removed (so an embedded CR can't smuggle a second command), upper case."""
    return "".join(str(s or "").split()).upper()


def _hex(s, n=None) -> bool:
    return bool(s) and re.fullmatch(r"[0-9A-F]+", s) is not None and (n is None or len(s) == n)


def _dtc_form_ok(form) -> bool:
    """Exactly one {code} and one {ft}, plain fields only; literal text safe in a markdown table cell."""
    try:
        parts = list(string.Formatter().parse(form)) if isinstance(form, str) else None
    except ValueError:
        return False
    if not parts:
        return False
    fields = []
    for text, name, spec, conv in parts:
        if re.search(r"[|`{}\x00-\x1f\x7f]", text):
            return False
        if name is None:
            continue
        if name not in ("code", "ft") or spec or conv:
            return False
        fields.append(name)
    return sorted(fields) == ["code", "ft"]


def _dtc_form_code_only(form) -> bool:
    """Class 2 codes have no failure-type byte: literal text plus exactly one {code}."""
    try:
        parts = list(string.Formatter().parse(form)) if isinstance(form, str) else None
    except ValueError:
        return False
    if not parts:
        return False
    fields = []
    for text, name, spec, conv in parts:
        if re.search(r"[|`{}\x00-\x1f\x7f]", text):
            return False
        if name is None:
            continue
        if name != "code" or spec or conv:
            return False
        fields.append(name)
    return fields == ["code"]


def class2_header(addr) -> str:
    """The physical request header for a Class 2 module address, as sent: "6C 28 F1"."""
    return f"6C {norm(addr)} {CLASS2_TESTER}"


def can29_header(request_id) -> str:
    """The AT SH bytes for a 29-bit request ID, as sent (AT CP holds the priority): 18DA10F1 -> "DA 10 F1"."""
    rid = norm(request_id)
    return f"{rid[2:4]} {rid[4:6]} {rid[6:]}"


def module_header(profile: MakeProfile | None, request_id) -> str:
    """The header (normalized) a module link sets to talk to this module: 6C28F1 on Class 2, DA10F1 on 29-bit CAN,
    the CAN ID on 11-bit CAN."""
    rid = norm(request_id)
    if profile is not None and profile.class2:
        return norm(class2_header(rid))
    return norm(can29_header(rid)) if profile is not None and profile.can29 else rid


def default_header(profile: MakeProfile | None) -> str:
    """The header a module link puts back: 68 6A F1 on Class 2, DB 33 F1 on 29-bit CAN, 7DF on 11-bit CAN."""
    if profile is not None and profile.class2:
        return CLASS2_DEFAULT_HEADER
    return CAN29_DEFAULT_HEADER if profile is not None and profile.can29 else DEFAULT_HEADER


def dtc_request(profile: MakeProfile, module: Module | None = None) -> str:
    """The trouble-code request the profile names, as hex: the module's own (13 <group>) if it has one, else
    19 02 <mask> (UDS) or 19 <mask> FF 00 (Class 2)."""
    if module is not None and module.code_request:
        return module.code_request
    mask = norm(profile.dtc_mask)
    return f"19{mask}FF00" if profile.class2 else f"1902{mask}"


def did_request(profile: MakeProfile, d: Did) -> str:
    """The request for one named read: 22 <did> or 21 <id> (CAN), 22 <did> 01 or 3C <block> (Class 2)."""
    if profile.class2:
        return f"3C{d.did}" if d.service == "3C" else f"22{d.did}01"
    return f"{d.service}{d.did}"


def _validate_class2(p: MakeProfile, bad) -> None:
    """The Class 2 half of validate(): one bus, one-byte addresses, Class 2 reads only."""
    for s in map(norm, p.services):
        if s[:2] in CORE_BLOCKED or s[:2] in CLASS2_BLOCKED:
            why = CORE_BLOCKED.get(s[:2]) or CLASS2_BLOCKED[s[:2]]
            bad(f"service {s[:2]} = {why} is blocked on Class 2; a make profile can't enable it")
        if s not in CLASS2_ENABLEABLE:
            bad(f"service {s} is not one core allows a Class 2 profile to enable ({', '.join(CLASS2_ENABLEABLE)})")
    if len(p.buses) != 1:
        bad("a Class 2 profile has exactly one bus (J1850 VPW); no bus switch")
    b = p.buses[0]
    if b.enter or b.leave or b.confirm or b.enter_confirm:
        bad(f"default bus {b.name} can't have switch commands")
    names = set()
    for m in p.modules:
        if m.name in names:
            bad(f"module name {m.name} used twice")
        names.add(m.name)
        if not _hex(m.request_id, 2):
            bad(f"module {m.name}: a Class 2 address is one byte (2 upper-case hex digits), not {m.request_id!r}")
        a = int(m.request_id, 16)
        if not CLASS2_ADDRESS_RANGE[0] <= a <= CLASS2_ADDRESS_RANGE[1] or m.request_id in CLASS2_NOT_MODULE:
            bad(
                f"module {m.name}: address {m.request_id} is not a module (00-EF, not the OBD targets 6A/6B; F0-FD "
                "are scan tools, FE is every node)"
            )
        if m.response_id != CLASS2_REPLY_PREFIX + m.request_id:
            bad(
                f"module {m.name}: response must be {CLASS2_REPLY_PREFIX}{m.request_id} (6C F1 <address>: the "
                "module's physical reply to the scan tool)"
            )
        if m.bus != b.name:
            bad(f"module {m.name}: unknown bus {m.bus}")
        if m.presence_did:
            bad(f"module {m.name}: no presence DID on Class 2 (discovery there is a later ticket)")
    if len({x.request_id for x in p.modules}) != len(p.modules):
        bad("a module address is used twice")
    if p.dtc_mask:
        if not _hex(norm(p.dtc_mask), 2) or norm(p.dtc_mask) != p.dtc_mask:
            bad("dtc_mask must be one status-mask byte (2 upper-case hex digits)")
        elif int(p.dtc_mask, 16) & CLASS2_MASK_REQUIRED != CLASS2_MASK_REQUIRED:
            # a narrower mask hides failing and pending codes: a false "no codes"
            bad(
                f"dtc_mask {p.dtc_mask} must include Class 2 status bits 1, 4 and 6 (failing now, history, failed "
                f"this key-on): mask & {CLASS2_MASK_REQUIRED:02X} == {CLASS2_MASK_REQUIRED:02X}"
            )
        if "19" not in map(norm, p.services):
            bad("dtc_mask needs service 19 (trouble codes by status) in services")
    if not _dtc_form_code_only(p.dtc_form):
        bad("dtc_form on Class 2 must be literal text plus exactly one {code} (no failure-type byte)")
    for d in p.dids:
        if d.service not in ("22", "3C"):
            bad(f"DID {d.did}: service must be 22 or 3C on Class 2")
        if d.service == "22" and not _hex(d.did, 4):
            bad(f"DID {d.did}: a 22 parameter ID must be 4 hex digits")
        if d.service == "3C" and not _hex(d.did, 2):
            bad(f"block {d.did}: a 3C block number must be 2 hex digits")
        if d.service not in map(norm, p.services):
            bad(f"DID {d.did}: service {d.service} is not in the profile's services")
        if not p.module(d.module):
            bad(f"DID {d.did}: unknown module {d.module}")
        if not 0 <= d.nbytes <= 8 or not d.div:  # 0: length not known, read raw
            bad(f"DID {d.did}: bad size or divisor")
    if p.log_dids:
        bad("log DIDs are CAN only (the enhanced logger addresses the CAN engine module)")
    if p.sweep_module and not p.module(p.sweep_module):
        bad(f"sweep_module {p.sweep_module}: not a module in the profile")
    if (p.sweep_pids or p.sweep_range) and not p.sweep_module:
        bad("sweep_pids and sweep_range need a sweep_module")
    for x in p.sweep_pids:
        if not isinstance(x, tuple) or len(x) != 3 or not _hex(x[0], 4):
            bad(f"sweep PID {x!r}: must be (4 upper-case hex digits, name, source)")
    if p.sweep_range and (
        len(p.sweep_range) != 2 or not all(_hex(x, 4) for x in p.sweep_range) or p.sweep_range[0] > p.sweep_range[1]
    ):
        bad("sweep_range must be (first, last), 4 upper-case hex digits each, first <= last")
    _validate_active(p, bad)


def _validate_active(p: MakeProfile, bad) -> None:
    """The active tests of a Class 2 profile: whole bytes and a source for every one, never a guess."""
    names = set()
    for t in p.active_tests:
        if not isinstance(t, ActiveTest):
            bad(f"active test {t!r}: must be an ActiveTest")
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", str(t.name)) or t.name in names:
            bad(f"active test {t.name!r}: the name must be unique, lower-case letters, digits and hyphens")
        names.add(t.name)
        if not p.module(t.module):
            bad(f"active test {t.name}: unknown module {t.module}")
        if not t.what:
            bad(f"active test {t.name}: say what it does (what)")
        if t.engine not in ACTIVE_ENGINE:
            bad(f"active test {t.name}: engine must be one of {', '.join(ACTIVE_ENGINE)}")
        if type(t.seconds) not in (int, float) or not math.isfinite(t.seconds) or t.seconds < ACTIVE_MIN_S:
            bad(f"active test {t.name}: seconds must be a number, {ACTIVE_MIN_S:g} or more (one reply can take that)")
        if not t.variants:
            bad(f"active test {t.name}: needs at least one ActiveBytes in variants (bytes for one OS ID)")
        ids = set()
        for v in t.variants:
            if not isinstance(v, ActiveBytes):
                bad(f"active test {t.name}: {v!r} must be an ActiveBytes")
            os_id, req = norm(v.os_id), norm(v.request)
            if not _whole_bytes(os_id) or os_id in ids:
                bad(f"active test {t.name}: OS ID {v.os_id!r} must be whole hex bytes, listed once")
            ids.add(os_id)
            if not _whole_bytes(req) or req[:2] != ACTIVE_SERVICE or not 2 <= len(req) // 2 <= ACTIVE_MAX_BYTES:
                bad(
                    f"active test {t.name}: request {v.request!r} must be the whole {ACTIVE_SERVICE} request in hex, "
                    f"2 to {ACTIVE_MAX_BYTES} bytes"
                )
            if type(v.confirmed) is not bool:
                bad(f"active test {t.name}: confirmed must be True or False")
            if not v.source:
                bad(f"active test {t.name}: OS ID {v.os_id} needs a source for its bytes")


def _validate_can11_module(p: MakeProfile, m: Module, responses: set, bad) -> None:
    """An 11-bit profile's module: both IDs in core's diagnostic ranges, response = request + 8."""
    if not (_hex(m.request_id, 3) and _hex(m.response_id, 3)):
        bad(
            f"module {m.name}: request/response IDs must be CAN 11-bit (3 upper-case hex digits) on protocol "
            f"{p.default_bus().protocol}"
        )
    q, r = int(m.request_id, 16), int(m.response_id, 16)
    if m.request_id == DEFAULT_HEADER or m.response_id == DEFAULT_HEADER:
        bad(f"module {m.name}: {DEFAULT_HEADER} is the functional broadcast ID, not a module")
    if not REQUEST_ID_RANGE[0] <= q <= REQUEST_ID_RANGE[1] or q in OBD_RESPONSE_IDS:
        bad(
            f"module {m.name}: request ID {m.request_id} is outside core's diagnostic request range "
            f"({REQUEST_ID_RANGE[0]:X}-{REQUEST_ID_RANGE[1]:X}, not the OBD response IDs "
            f"{OBD_RESPONSE_IDS[0]:X}-{OBD_RESPONSE_IDS[-1]:X})"
        )
    if not RESPONSE_ID_RANGE[0] <= r <= RESPONSE_ID_RANGE[1]:
        bad(
            f"module {m.name}: response ID {m.response_id} is outside core's diagnostic range "
            f"({RESPONSE_ID_RANGE[0]:X}-{RESPONSE_ID_RANGE[1]:X})"
        )
    if q == r:
        bad(f"module {m.name}: request and response ID are the same")
    if r != q + 8:
        bad(
            f"module {m.name}: response ID must be request ID + 8 ({q + 8:03X}): the adapter sends ISO-TP "
            "flow control to response - 8, which must be this module's request ID"
        )
    if m.request_id in responses:
        bad(f"module {m.name}: request ID {m.request_id} is another module's response ID")


def _validate_can29_module(p: MakeProfile, m: Module, bad) -> None:
    """A 29-bit profile's module: exactly 18DA<target>F1 and 18DAF1<the same target>, target a module address."""
    q = re.fullmatch(r"18DA([0-9A-F]{2})F1", m.request_id)
    if not q or m.response_id != f"18DAF1{q[1]}":
        bad(
            f"module {m.name}: on protocol {p.default_bus().protocol} request/response IDs must be CAN 29-bit, "
            f"18DA<target>F1 and 18DAF1<target> (8 upper-case hex digits), not {m.request_id!r} and {m.response_id!r}"
        )
    if not CAN29_TARGET_RANGE[0] <= int(q[1], 16) <= CAN29_TARGET_RANGE[1] or q[1] in CAN29_NOT_MODULE:
        bad(
            f"module {m.name}: 29-bit target {q[1]} is not one module's address "
            f"({CAN29_TARGET_RANGE[0]:02X}-{CAN29_TARGET_RANGE[1]:02X}, not {', '.join(sorted(CAN29_NOT_MODULE))})"
        )


def validate(p: MakeProfile) -> MakeProfile:
    """Raise ProfileError if the profile would widen the core rules or is malformed; else return it."""

    def bad(msg):
        raise ProfileError(f"{getattr(p, 'make', '?')} profile: {msg}")

    for m in p.modules:
        if m.code_request and (p.class2 or not re.fullmatch(r"13[0-9A-F]{2}", m.code_request)):
            bad(f"module {m.name}: code_request must be 13 and one group byte (e.g. 13B0), on CAN only")
        if m.code_request and "13" not in map(norm, p.services):
            bad(f"module {m.name}: code_request needs service 13 in services")
    if p.class2:
        if any(d.parts for d in p.dids):
            bad("named parts inside a read are CAN only")
        _validate_class2(p, bad)
        return p
    if p.sweep_module or p.sweep_pids or p.sweep_range:
        bad("the parameter sweep is Class 2 only (sweep_module, sweep_pids, sweep_range)")
    if p.active_tests:
        bad("active tests are Class 2 only (active_tests)")
    for s in p.services:
        s = norm(s)
        if s[:2] in CORE_BLOCKED:
            bad(f"service {s[:2]} = {CORE_BLOCKED[s[:2]]} is blocked in core; a make profile can't enable it")
        if s not in ENABLEABLE:
            bad(f"service {s} is not one core allows a profile to enable ({', '.join(ENABLEABLE)})")
    if sum(1 for b in p.buses if b.default) != 1:
        bad("needs exactly one default bus")
    elif p.default_bus().protocol not in REARM_PROTOCOLS or len(p.default_bus().protocol) != 1:
        bad(
            f"default bus {p.default_bus().name}: protocol {p.default_bus().protocol!r} isn't a CAN protocol the "
            f"link can re-select after a read (ATTP {'/'.join(REARM_PROTOCOLS)})"
        )
    for b in p.buses:
        cmds = (
            list(b.enter)
            + list(b.leave)
            + ([b.confirm[0]] if b.confirm else [])
            + ([b.enter_confirm[0]] if b.enter_confirm else [])
        )
        for c in cmds:
            if c not in BUS_CMDS:
                bad(
                    f"bus {b.name}: adapter command {c!r} is not exactly one of the core bus-switch commands "
                    f"({', '.join(BUS_CMDS)})"
                )
        if b.confirm and (len(b.confirm) != 2 or not re.fullmatch(r"[0-9A-Z]{1,8}", str(b.confirm[1]))):
            bad(f"bus {b.name}: confirm must be (command, expected reply) with a plain expected reply")
        if b.enter_confirm and (
            len(b.enter_confirm) != 2
            or b.enter_confirm[0] != "STPR"
            or not re.fullmatch(r"[0-9A-Z]{1,8}", str(b.enter_confirm[1]))
            or (b.confirm and b.enter_confirm[1] == b.confirm[1])
        ):
            bad(f"bus {b.name}: enter_confirm must be ('STPR', <this bus's preset>), different from the default's")
        if b.default and b.enter_confirm:
            bad(f"default bus {b.name} can't have switch commands")
        if b.default and (b.enter or b.leave):
            bad(f"default bus {b.name} can't have switch commands")
        if not b.default and not (b.enter and b.leave):
            bad(f"bus {b.name} needs enter and leave commands")
        if not b.default and b.protocol in CAN29_PROTOCOLS:
            bad(f"bus {b.name}: only a profile's default bus can be 29-bit CAN (protocol {b.protocol})")
        if not b.default:
            ret = DEFAULT_BUS_RETURN.get(p.default_bus().protocol)
            if ret is None:
                bad(
                    f"bus {b.name}: core doesn't know how to return to default protocol "
                    f"{p.default_bus().protocol}, so no bus switch is allowed"
                )
            if tuple(b.leave) != (ret[0],):
                bad(f"bus {b.name}: leave must be exactly {ret[0]!r} (back to the default bus)")
            if tuple(b.confirm) != ("STPR", ret[1]):
                bad(f"bus {b.name}: confirm must be ('STPR', {ret[1]!r}) to prove the adapter is back")
    seen, names = set(), set()
    responses = {m.response_id for m in p.modules}
    for m in p.modules:
        if m.name in names:
            bad(f"module name {m.name} used twice (a module on two buses needs two names, e.g. {m.name}-HS)")
        names.add(m.name)
        if p.can29:
            _validate_can29_module(p, m, bad)
        else:
            _validate_can11_module(p, m, responses, bad)
        if not p.bus(m.bus):
            bad(f"module {m.name}: unknown bus {m.bus}")
        if (m.bus, m.request_id) in seen:
            bad(f"module {m.name}: request ID {m.request_id} used twice on {m.bus}")
        seen.add((m.bus, m.request_id))
        if m.presence_did and not _hex(m.presence_did, 4):
            bad(f"module {m.name}: presence DID must be 4 hex digits")
        if m.presence_did and "22" not in map(norm, p.services):  # else discovery is refused at its first module
            bad(f"module {m.name}: a presence DID is a 22 read, and 22 is not in the profile's services")
    if p.dtc_mask:
        if not _hex(norm(p.dtc_mask), 2) or norm(p.dtc_mask) != p.dtc_mask:
            bad("dtc_mask must be one status-mask byte (2 upper-case hex digits)")
        if int(p.dtc_mask, 16) & DTC_MASK_REQUIRED != DTC_MASK_REQUIRED:
            # a narrower mask (00, 04, 08...) gets "59 02 <avail>" with no records back: a false "no codes"
            bad(
                f"dtc_mask {p.dtc_mask} must include bits 0, 2 and 3 (failing now, pending, confirmed): "
                f"mask & {DTC_MASK_REQUIRED:02X} == {DTC_MASK_REQUIRED:02X}"
            )
        if "1902" not in map(norm, p.services):
            bad("dtc_mask needs service 1902 (DTCs by status mask) in services")
    if not _dtc_form_ok(p.dtc_form):
        bad(
            "dtc_form must be literal text plus exactly one {code} and one {ft} (no attribute, index, conversion "
            "or format spec; no | ` { } or control characters in the text)"
        )
    for d in p.dids:
        if d.service not in ("21", "22") or d.text:
            bad(f"DID {d.did}: service {d.service} and text values are Class 2 only; CAN profiles read with 21 or 22")
        if d.service == "21" and not _hex(d.did, 2):
            bad(f"DID {d.did}: a service 21 identifier must be 2 upper-case hex digits")
        if d.service == "22" and not _hex(d.did, 4):
            bad(f"DID {d.did}: must be 4 hex digits")
        if d.service == "21" and "21" not in map(norm, p.services):
            bad(f"DID {d.did}: service 21 is not in the profile's services")
        if not p.module(d.module):
            bad(f"DID {d.did}: unknown module {d.module}")
        # 0 = read raw: a 21 read of unknown length, or a long block with named parts
        if not (0 if d.service == "21" or d.parts else 1) <= d.nbytes <= 8 or not d.div:
            bad(f"DID {d.did}: bad size or divisor")
        if not d.nbytes and (d.unit != "raw" or (d.mul, d.add, d.div) != (1, 0, 1)):  # the bytes are kept as hex
            bad(f"DID {d.did}: a read of unknown length (nbytes 0) must have unit 'raw' and no scaling")
        _validate_parts(p, d, bad)
    if p.log_dids and p.can29:
        bad("log DIDs need 11-bit CAN (the enhanced logger can't address a 29-bit CAN module yet)")
    cols = set()
    for x in p.log_dids:
        named = [d for d in p.dids if d.did == norm(x)]  # modules may share an identifier: the engine's is the one
        d = next((d for d in named if is_engine_module(p, d.module)), named[0] if named else None)
        if d is None:
            bad(f"log DID {x}: not in the DID table")
        if not LOG_COLUMN.fullmatch(d.column or ""):
            bad(f"log DID {x}: needs a log column name (lowercase, unit suffix, e.g. coolant_C), not {d.column!r}")
        if not d.nbytes:
            bad(f"log DID {x}: needs a known length (nbytes) to be a number in the log")
        if d.column in cols:
            bad(f"log DID {x}: column {d.column} used twice")
        cols.add(d.column)
        if not is_engine_module(p, d.module):
            bad(
                f"log DID {x}: module {d.module} isn't the engine module ({ENGINE_REQUEST_ID} on the default bus); "
                "the logger addresses nothing else"
            )
    return p


def _validate_parts(p: MakeProfile, d: Did, bad) -> None:
    if d.parts and d.nbytes:
        bad(f"DID {d.did}: parts need nbytes 0 (the whole reply is kept as hex)")
    if d.length and any(x.at + (x.step or x.nbytes) * (x.count - 1) + x.nbytes > d.length for x in d.parts):
        bad(f"DID {d.did}: a part ends past the block's length")
    if len({x.name for x in d.parts}) != len(d.parts):
        bad(f"DID {d.did}: part names must differ")
    for x in d.parts:
        if x.at < 0 or not 1 <= x.nbytes <= 8 or x.count < 1 or not x.div or (x.step and x.step < x.nbytes):
            bad(f"DID {d.did}: part {x.name}: bad position, size, count or divisor")
        if x.unit == "V" and x.count > 1 and x.sum_to is None:
            bad(f"DID {d.did}: part {x.name}: a row of voltages needs sum_to (the pack voltage to check it against)")
        if x.sum_to:
            pack = next(
                (y for o in p.dids_for(d.module) if o.did == x.sum_to[0] for y in o.parts if y.name == x.sum_to[1]),
                None,
            )
            if pack is None or pack.sum_to is not None or pack.count != 1 or pack.unit != x.unit:
                bad(f"DID {d.did}: part {x.name}: sum_to names no single {x.unit} value on the {d.module}")


def is_engine_module(p: MakeProfile, name: str) -> bool:
    """The module the logger may address: the engine ECU (ENGINE_REQUEST_ID) on the profile's default bus."""
    m = p.module(name)
    return bool(m) and m.bus == p.default_bus().name and m.request_id == ENGINE_REQUEST_ID


def module_blocked(profile: MakeProfile | None, bus: str, request_id: str, request: str) -> str | None:
    """None if this request may go to (bus, request_id); else the reason it is refused. Allow-list."""
    c = norm(request)
    if profile is None:
        return "no make profile for this car: generic OBD-II only, no enhanced reads"
    if c.startswith(("AT", "ST")):
        return "adapter command typed as a request: the module command composes its own adapter commands"
    if not _hex(c) or len(c) % 2:
        return "not a hex request (whole bytes)"
    sid = c[:2]
    if sid in CORE_BLOCKED:
        return f"service {sid} = {CORE_BLOCKED[sid]}: blocked in core, no make profile can allow it"
    if profile.class2:
        return _class2_blocked(profile, bus, request_id, c)
    if not profile.bus(bus):
        return f"bus {bus} is not in the {profile.make} profile"
    mod = profile.module_at(bus, request_id)
    if not mod:
        return f"request ID {norm(request_id) or '(none)'} on {bus} is not in the {profile.make} module table"
    key = next((k for k in map(norm, profile.services) if c.startswith(k)), None)
    if key is None:
        return f"service {sid} is not a read the {profile.make} profile names"
    if key not in ENABLEABLE:  # only a profile that skipped validate() gets here
        return f"service {key} is not one core allows a profile to enable"
    if len(c) != ENABLEABLE[key]:
        if key == "22" and len(c) > 6:
            return "one DID per request (this asks for more than one)"
        if key == "21" and len(c) > 4:
            return "one identifier per request (this asks for more than one)"
        return f"service {key} request must be {ENABLEABLE[key] // 2} bytes"
    if key == "22":
        did = c[2:]
        if not profile.did(did, mod.name) and did != (mod.presence_did or ""):
            return f"DID {did} is not in the {profile.make} profile for the {mod.name}"
    if key == "21" and not any(d.did == c[2:] and d.service == "21" for d in profile.dids_for(mod.name)):
        return f"service 21 identifier {c[2:]} is not in the {profile.make} profile for the {mod.name}"
    if key == "13" and c != mod.code_request:
        return f"code request {c} is not the one the {profile.make} profile names for the {mod.name}"
    return None


def _class2_blocked(profile: MakeProfile, bus: str, request_id: str, c: str) -> str | None:
    """module_blocked() for a Class 2 profile: c is the normalized request, already past CORE_BLOCKED."""
    sid = c[:2]
    if sid in CLASS2_BLOCKED:
        return f"service {sid} = {CLASS2_BLOCKED[sid]}: blocked on Class 2, no make profile can allow it"
    if not profile.bus(bus):
        return f"bus {bus} is not in the {profile.make} profile"
    mod = profile.module_at(bus, request_id)
    if not mod:
        return f"address {norm(request_id) or '(none)'} on {bus} is not in the {profile.make} module table"
    if sid not in map(norm, profile.services):
        return f"service {sid} is not a read the {profile.make} profile names"
    if sid not in CLASS2_ENABLEABLE:  # only a profile that skipped validate() gets here
        return f"service {sid} is not one core allows a Class 2 profile to enable"
    if len(c) != CLASS2_ENABLEABLE[sid]:
        return f"service {sid} request must be {CLASS2_ENABLEABLE[sid] // 2} bytes on Class 2"
    if sid == "19" and c != dtc_request(profile):
        return f"the only code read is the profile's own ({dtc_request(profile)})"
    if sid == "22":
        if c[6:] != "01":
            return "a Class 2 22 read is 22 <hi> <lo> 01"
        if not any(d.did == c[2:6] and d.service == "22" for d in profile.dids_for(mod.name)):
            return f"parameter {c[2:6]} is not in the {profile.make} profile for the {mod.name}"
    if sid == "3C" and not any(d.did == c[2:4] and d.service == "3C" for d in profile.dids_for(mod.name)):
        return f"block {c[2:4]} is not in the {profile.make} profile for the {mod.name}"
    return None


def class2_probe_blocked(profile: MakeProfile | None, target: str, request: str) -> str | None:
    """None if the Class 2 probe may send this request to `target` (a one-byte address, or FE = every node); else
    the reason it is refused. Allow-list (CLASS2_PROBE): 3F only to FE; 3C <ID block> only to a module in the
    profile; 22 <hi> <lo> 01 only to the profile's sweep module. Everything in CORE_BLOCKED and CLASS2_BLOCKED, every
    4x service and every other request is refused."""
    if profile is None or not profile.class2:
        return "the Class 2 probe needs a Class 2 (J1850 VPW) make profile"
    if _CONTROL.search(str(request or "")) or _CONTROL.search(str(target or "")):
        return "a control character in the request"
    c, t = norm(request), norm(target)
    if not _hex(c) or len(c) % 2:
        return "not a hex request (whole bytes)"
    sid = c[:2]
    if sid in CORE_BLOCKED or sid in CLASS2_BLOCKED:
        return f"service {sid} = {CORE_BLOCKED.get(sid) or CLASS2_BLOCKED[sid]}: never sent by the probe"
    if sid not in CLASS2_PROBE:
        return f"service {sid} is not one of the probe's reads ({', '.join(CLASS2_PROBE)})"
    if len(c) != CLASS2_PROBE[sid]:
        return f"service {sid} request must be {CLASS2_PROBE[sid] // 2} bytes in the probe"
    if sid == "3F":
        return None if t == CLASS2_ALL_NODES else f"3F goes only to every node ({CLASS2_ALL_NODES}), not {t}"
    mod = profile.module_at(profile.default_bus().name, t)
    if mod is None:
        return f"address {t or '(none)'} is not in the {profile.make} module table"
    if sid == "3C":
        return (
            None
            if c[2:] in CLASS2_ID_BLOCKS
            else f"block {c[2:]} is not an ID block ({', '.join(sorted(CLASS2_ID_BLOCKS))})"
        )
    if c[6:] != "01":
        return "a Class 2 22 read is 22 <hi> <lo> 01"
    if mod.name != profile.sweep_module:
        return f"the parameter sweep goes only to the {profile.make} profile's sweep module, not the {mod.name}"
    return None


def probe_link_blocked(cmd: str, profile: MakeProfile | None) -> str | None:
    """link_blocked() for the Class 2 probe's link: the same, plus exactly `ATSH 6C FE F1` (every node) on a Class 2
    profile. Only the probe sends through this (Elm.link_cmd(..., probe=True)); every other link stays on
    link_blocked, which refuses FE."""
    if profile is not None and profile.class2 and cmd == f"ATSH {class2_header(CLASS2_ALL_NODES)}":
        return None
    return link_blocked(cmd, profile)


def link_blocked(cmd: str, profile: MakeProfile | None) -> str | None:
    """None if a module link may write this adapter command exactly as given; else the reason. Requests are not
    adapter commands: they go through `module_blocked` (the session's `link_request`). A control character (CR, LF,
    NUL...) would split or corrupt the command, so it is refused before anything is written. ATSH may only name the
    functional header or a module request ID in the profile, ATCRA only a module response ID, so a header can't
    point a later read at some other CAN ID."""
    if _CONTROL.search(cmd):
        return f"adapter command {cmd!r} contains a control character"
    if not LINK_CMDS.fullmatch(cmd):
        return f"adapter command {cmd!r} is not one the module link sends (LINK_CMDS allow-list)"
    if not cmd.startswith(("AT", "ST")):
        return f"{cmd!r} is a request, not an adapter command: send it with the module guard (link_request)"
    if profile is None:
        return "no make profile for this car: no module link"
    arg = cmd.split(" ", 1)[1] if " " in cmd else ""
    if profile.class2:
        if CAN_LINK_ONLY.fullmatch(cmd) or CAN29_LINK_ONLY.fullmatch(cmd):
            return f"adapter command {cmd!r} is CAN only; the {profile.make} profile is Class 2 (J1850 VPW)"
        if cmd.startswith("ATSH 6C") and arg[3:5] not in {m.request_id for m in profile.modules}:
            return f"header {arg} is not a module address in the {profile.make} profile"
        return None
    if CLASS2_LINK_ONLY.fullmatch(cmd):
        return f"adapter command {cmd!r} is Class 2 (J1850 VPW) only; the {profile.make} profile is CAN"
    if profile.can29:
        if CAN_LINK_ONLY.fullmatch(cmd) and cmd not in ("ATCRA", f"ATTP {profile.default_bus().protocol}"):
            return f"adapter command {cmd!r} is not for 29-bit CAN; the {profile.make} profile is 29-bit"
        if (
            cmd.startswith("ATSH")
            and arg != CAN29_DEFAULT_HEADER
            and arg not in {can29_header(m.request_id) for m in profile.modules}
        ):
            return f"header {arg} is not a module's in the {profile.make} profile"
        if cmd.startswith("ATCRA") and arg and norm(arg) not in {m.response_id for m in profile.modules}:
            return f"receive filter {arg} is not a module response ID in the {profile.make} profile"
        return None
    if CAN29_LINK_ONLY.fullmatch(cmd):
        return f"adapter command {cmd!r} is 29-bit CAN only; the {profile.make} profile is 11-bit"
    if cmd.startswith("ATSH") and arg != DEFAULT_HEADER and arg not in {m.request_id for m in profile.modules}:
        return f"header {arg} is not a module request ID in the {profile.make} profile"
    if cmd.startswith("ATCRA") and arg and arg not in {m.response_id for m in profile.modules}:
        return f"receive filter {arg} is not a module response ID in the {profile.make} profile"
    return None


# ------------------------------------------------------------------------------------------- clearing codes
CLEAR_REQUEST = "04"
RUNNING_V = 13.0  # at the OBD port: this or more means the engine (alternator) is running; clear refuses
# Key on, engine off, a healthy 12 V car reads inside this; outside it clear refuses (design ADR 0005).
VOLTS_RANGE = (9.0, 20.0)


@dataclass(frozen=True)
class ClearPermit:
    """Every clear-codes check passed, with the readings that showed it."""

    rpm: float
    volts: float


def clear_permit(confirmed: bool, ecu_answered: bool, rpm: float | None, volts: float | None) -> ClearPermit:
    """A ClearPermit, or a GuardRefusal naming the check that failed. Checks, in order: the owner's yes (`--yes`),
    the ECU answered 0100 (key on), RPM and voltage readable, voltage inside VOLTS_RANGE, engine off (RPM 0 and
    voltage under RUNNING_V). The session takes the readings itself (`Elm.clear_codes`): once before it saves the
    scan it keeps on record, and again right before it sends 04."""
    clear_precheck(confirmed)
    if not ecu_answered:
        raise GuardRefusal(
            "clear_no_ecu", "The ECU did not answer 0100.", "Turn the ignition to ON (engine off), then retry."
        )
    if rpm is None or volts is None:
        raise GuardRefusal(
            "clear_unconfirmed_engine_off",
            "Couldn't read RPM or voltage, so can't confirm the engine is off.",
            "Check the adapter is seated, key on and engine off, then retry.",
        )
    if volts < VOLTS_RANGE[0] or volts > VOLTS_RANGE[1]:  # NaN passes here and is refused just below
        raise GuardRefusal(
            "clear_bad_voltage",
            f"The adapter read {volts:g} V at the port, outside {VOLTS_RANGE[0]:g} to {VOLTS_RANGE[1]:g} V: a bad "
            "reading or a weak battery, so the engine-off check can't be trusted.",
            "Check the adapter is seated and the battery is charged (ATRV should read about 12 V with the key on), "
            "then retry.",
        )
    if rpm != 0 or not volts < RUNNING_V:  # `not <` so a NaN reading refuses too
        raise GuardRefusal(
            "clear_engine_running",
            f"The engine appears to be running (RPM {rpm:g}, battery {volts:g} V; running is RPM > 0 or "
            f"voltage >= {RUNNING_V:g} V).",
            "Turn the engine off, leave the key on, and retry.",
        )
    return ClearPermit(rpm=rpm, volts=volts)


def clear_precheck(confirmed: bool) -> None:
    """The clear check that needs nothing from the car: the owner's yes. Raises a GuardRefusal without it.
    `autodiag clear` runs this before it opens the port, `Elm.clear_codes` before it sends anything."""
    if not confirmed:
        raise GuardRefusal(
            "clear_not_confirmed",
            "Clearing erases stored and pending codes, freeze frame and readiness monitors (a buyer or inspector "
            "will see 'monitors incomplete').",
            "Only with the owner's explicit approval, key on, engine off: rerun with --yes.",
        )


# --------------------------------------------------------------------------------------------- active tests
ACTIVE_SERVICE = "AE"
RETURN_TO_NORMAL = "20"
ACTIVE_MAX_BYTES = 8  # a J1850 frame holds 12 bytes: 3 of header, 1 of checksum
ACTIVE_RESEND_S = 2.0  # reported, not proven: a module drops a test not sent again in about this long
ACTIVE_MIN_S = 1.0  # the shortest test: the runner waits this long for one reply
ACTIVE_ENGINE = ("off", "running")


def _whole_bytes(s: str) -> bool:
    return bool(s) and len(s) % 2 == 0 and _hex(s)


@dataclass(frozen=True)
class CarState:
    """Readings that say whether a test may run. None: the car did not give that reading."""

    speed: float | None  # km/h
    rpm: float | None
    volts: float | None


@dataclass(frozen=True)
class ActivePermit:
    """Every active-test check passed. `target`: the module's address; `request`: the one $AE request it covers."""

    test: ActiveTest
    target: str
    os_id: str
    request: str
    confirmed: bool
    state: CarState


def active_state_blocked(test: ActiveTest, s: CarState) -> str | None:
    """Why the car's state rules the test out, else None. A reading the car didn't give, or NaN, rules it out."""
    if s.speed is None:
        return "the car did not report its speed"
    if s.speed != 0:
        return f"the car is moving ({s.speed:g} km/h)"
    if s.rpm is None or s.volts is None:
        return "the car did not report RPM or the adapter did not report voltage"
    if test.engine == "running":
        return None if s.rpm > 0 else "the engine is not running, and this test needs it running"
    if not VOLTS_RANGE[0] <= s.volts <= VOLTS_RANGE[1]:
        return f"the adapter read {s.volts:g} V, so engine off can't be confirmed"
    if s.rpm != 0 or not s.volts < RUNNING_V:
        return f"the engine appears to be running (RPM {s.rpm:g}, {s.volts:g} V), and this test needs it off"
    return None


def active_variant(test: ActiveTest, os_id: str) -> ActiveBytes:
    """The test's bytes for this OS ID, or a GuardRefusal that names the ID and how to add it."""
    want = norm(os_id)
    for v in test.variants:
        if norm(v.os_id) == want:
            return v
    raise GuardRefusal(
        "active_os_not_listed",
        f"{test.module} reports OS ID {want or '(none)'}, which the test {test.name} has no bytes for. "
        "The bytes differ by OS ID, so nothing was sent.",
        f"If a source gives the {test.name} bytes for this OS ID, add an ActiveBytes with that ID, confirmed=False, to "
        "the test's variants in the make profile (CONTRIBUTING.md, Active tests).",
    )


def active_precheck(test: ActiveTest, try_unconfirmed: bool, variant: ActiveBytes | None = None) -> None:
    """A test (or, once the OS ID is known, its `variant`) that nobody has confirmed on a real truck needs
    --try-unconfirmed. Raises a GuardRefusal without it."""
    confirmed = variant.confirmed if variant else any(v.confirmed for v in test.variants)
    if not confirmed and try_unconfirmed is not True:
        raise GuardRefusal(
            "active_unconfirmed",
            f"The test {test.name} is not confirmed on a real truck"
            + (f" with OS ID {norm(variant.os_id)}." if variant else "."),
            "To be the first to try it on your own truck, add --try-unconfirmed. Every safety step still runs.",
        )


def active_check_state(test: ActiveTest, state: CarState) -> None:
    why = active_state_blocked(test, state)
    if why:
        raise GuardRefusal(
            "active_state",
            f"Not running {test.name}: {why}.",
            f"Park, set the parking brake, key on, engine {test.engine}, then retry.",
        )


def active_yes(test: ActiveTest, typed: str | None) -> None:
    """Only the word yes starts a test. Raises a GuardRefusal on anything else."""
    if not isinstance(typed, str) or typed.strip().lower() != "yes":
        raise GuardRefusal(
            "active_not_confirmed",
            f"{test.name} was not run: only the word yes, typed by the person at the terminal, starts it.",
            "Run it again and type yes when the car is ready.",
        )


def active_permit(
    profile: MakeProfile, test: ActiveTest, os_id: str, typed: str | None, state: CarState, try_unconfirmed: bool
) -> ActivePermit:
    """An ActivePermit, or a GuardRefusal naming the check that failed. Checks, in order: the test is in the profile,
    its bytes are listed for this OS ID, it is confirmed (or the person asked to try it), the person typed yes, and
    the car's state, read right before."""
    if test not in profile.active_tests:
        raise GuardRefusal(
            "active_not_in_profile",
            f"The {profile.make} profile has no such active test.",
            "Run `autodiag active-test list`.",
        )
    v = active_variant(test, os_id)
    active_precheck(test, try_unconfirmed, v)
    active_yes(test, typed)
    active_check_state(test, state)
    return ActivePermit(test, profile.module(test.module).request_id, norm(os_id), norm(v.request), v.confirmed, state)


def active_blocked(profile: MakeProfile | None, target: str, os_id: str, request: str) -> str | None:
    """Why this active-test request may not go to the module at `target` running `os_id`, else None. Allowed: the
    exact $AE bytes a test of that module lists for that OS ID, and 20 to a module that has such a test."""
    if _CONTROL.search(str(request)):
        return "control characters in the request"
    if profile is None or not profile.class2:
        return "active tests need a GM Class 2 make profile"
    t, o, r = norm(target), norm(os_id), norm(request)
    mod = profile.module_at(profile.default_bus().name, t)
    listed = {
        norm(v.request)
        for x in profile.active_tests
        if mod is not None and x.module == mod.name
        for v in x.variants
        if norm(v.os_id) == o
    }
    if not listed:
        return f"no active test is listed for module {t or '(none)'} with OS ID {o or '(none)'}"
    if r != RETURN_TO_NORMAL and r not in listed:
        return "not the exact bytes of an active test listed for this module and OS ID"
    return None


CODE_MODES = MappingProxyType({"03": "stored", "07": "pending", "0A": "permanent"})
# Modes some ECU must answer with a code list (43 / 47, "none" included) before a clear. On CAN and ISO 14230-4 an ECU
# with no codes still answers. On older cars (SAE J1850, ISO 9141-2) it may stay silent to 03: the caller leaves 03 out
# of `unanswered` when every ECU's own 01 01 counts 0 codes with the lamp off (`scan_data.silent_03_is_none`). Never
# for 07: 01 01 counts stored codes only. Not 0A: cars before about 2010 don't support Mode 0A, so no answer there
# means "not supported".
MUST_ANSWER = ("03", "07")


def clear_codes_known(undecoded: list[str] | None, unanswered: list[str] | None, scan: str) -> None:
    """The scan clear saved is its record of what the clear erases, so its stored, pending and permanent codes must
    have been read. `undecoded`: the scan's `dtc_undecoded` modes (a reply no codes could be read from).
    `unanswered`: modes no ECU answered with a code list (NO DATA, an empty reply, no frame, only a refusal),
    without a 03 whose silence is known to mean no codes; only MUST_ANSWER counts. Raises a
    GuardRefusal naming them, else None. Readiness, PIDs, freeze frame and Mode 06 a scan that finished couldn't read
    don't count: the scan says so itself. A scan that stopped part-way never gets here: it refuses with
    clear_scan_stopped."""
    unread = [m for m in CODE_MODES if m in (undecoded or [])]
    silent = [m for m in MUST_ANSWER if m in (unanswered or []) and m not in unread]
    if not (unread or silent):
        return
    parts = []
    if unread:
        parts.append("couldn't read the " + ", ".join(f"{CODE_MODES[m]} (mode {m})" for m in unread) + " codes")
    if silent:
        parts.append(
            "got no code list from any ECU for the "
            + ", ".join(f"{CODE_MODES[m]} (mode {m})" for m in silent)
            + " codes (NO DATA, no reply or a refusal)"
        )
    rule = (
        " Only an older car (J1850 or ISO 9141-2) may stay silent to mode 03, and only when each of its computers "
        "counts 0 codes with the check-engine light off (01 01)."
    )
    raise GuardRefusal(
        "clear_codes_unknown",
        f"The scan taken before clearing {' and '.join(parts)}, so there is no record of what a clear would erase. "
        "Nothing was cleared." + (rule if "03" in (unanswered or []) else ""),
        f"The scan is saved ({scan}). Check the adapter is seated, key on and engine off, then retry; "
        "`autodiag raw 03 07 0A 0101` shows the replies.",
    )


def clear_scan_stopped(cause: BaseException, scan: str, not_read: list[str]) -> GuardRefusal:
    """The refusal when the scan clear saves before 04 stopped at any request, before or after its trouble codes:
    nothing was cleared. The partial scan is saved. cause: the error that stopped it, which picks the fix (an adapter
    error: check the adapter; a UserError: its own fix; anything else: a bug). not_read: its sections not read ([]: a
    stop after every section was read, at the last adapter command)."""
    why = str(cause) or type(cause).__name__
    if not_read:
        what = (
            f"before it read everything ({', '.join(not_read)} not read), so there is no full record of what a clear "
            "would erase (codes, freeze frame, readiness, Mode 06)"
        )
    else:
        what = "after it read everything, at its last adapter command, so the adapter may not answer the clear either"
    if isinstance(cause, OSError):
        fix = "Check the adapter is seated, key on and engine off, then retry."
    elif isinstance(cause, UserError):
        fix = cause.fix
    else:
        why = f"{type(cause).__name__}: {why}"
        fix = "This is a bug. Rerun with AUTODIAG_DEBUG=1 for the full traceback and file an issue."
    return GuardRefusal(
        "clear_scan_stopped",
        f"The scan taken before clearing stopped ({why}) {what}. Nothing was cleared.",
        f"What it read is saved ({scan}). {fix}",
    )


def clear_scan_not_saved(why: str) -> GuardRefusal:
    """The refusal when the scan clear saves before 04 failed: nothing was cleared."""
    return GuardRefusal(
        "clear_scan_not_saved",
        f"Couldn't save a scan of the car before clearing ({why}), so nothing was cleared.",
        "Check the key is on and the data folder is writable (`autodiag scan` should save), then retry.",
    )
