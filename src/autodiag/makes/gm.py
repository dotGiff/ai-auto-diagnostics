"""GM make profile: GM Class 2 (SAE J1850 VPW) reads for GMT800 full-size trucks and SUVs, 2000-2005. Data only;
the rules live in adapter/guard.py (CLASS2_ENABLEABLE, CLASS2_BLOCKED) and the link in adapter/link.py.

Sources (research notes 2026-12-16, which name each one; facts only, no table copied):
- Bus: every 2000-2005 GMT800 talks Class 2 (J1850 VPW, 10.4 kbit/s); the BCM is the Class 2 gateway (GM 2005 LD
  C/K electrical PDF, gmupfitter.com). Headers 6C <target> F1, replies 6C F1 <source> (fastfieros.com VPW page;
  PcmHammer VPW.cs).
- Addresses: PCM 10, EBCM 29, SDM 58, BCM 40 and IPC 60 are "confirmed": they answered on one real GMT800 truck.
  EBCM 28 and HVAC 99 did not answer there, which doesn't rule them out on another truck: still asked, "reported".
- Services: 19 <mask> FF 00 (codes by status, one frame per code, ends with code 00 00, any status; D2 includes
  pending), 22 <hi> <lo> 01 (a parameter by ID, trailing 01 reported on two sites), 3C <block> (01-03 VIN pieces,
  04 hardware number, 08 calibration ID, 0A operating system ID, 6D reported as oil life). The PCM answered 01-04,
  08 and 0A on that truck ("confirmed"); 6D stays "reported".
- Parameters with a published formula, one byte each, not yet compared with a scan tool on a truck (ticket 42):
  trans temp 22 1940 = raw - 40 C (ScanGauge's GM VPW page, which leaves out the Allison transmission; OBD2 Australia
  gives the same). Oil life 22 119F = raw * 100 / 255 % (ScanGauge's GM VPW page; a Torque forum post gives the same).
  Pages: scangauge.com/x-gauge-commands/gm-specific-vpw/, obd2australia.com.au/auto-transmission-temperature-pids/,
  torque-bhp.com/community/main-forum/scangauge-2-pid-input-for-olm/ (read 2026-12-24).
- TCC 22 1110 and block 6D: no length or formula found, so both are read raw (nbytes 0): the bytes as sent, no value
  made up.
- Active tests (AE): none ships. The IPC gauge sweep AE 20 FF FF 00 00 00 00 is reported on a 2006 H2 cluster, but no
  source gives that cluster's OS ID; the PCM fuel pump test is reported with no bytes. How to add one: CONTRIBUTING.md.

Picked by the VIN's WMI (GM truck and SUV WMIs below) or the make in profile.md, and only used on protocol 2: a GM
on CAN (about 2007 on) reads ATDPN 6, and `scan --modules` then says so and sends nothing to a module.

WMIs: the public list (Wikibooks, Vehicle Identification Numbers (VIN codes)/World Manufacturer Identifier (WMI):
https://en.wikibooks.org/wiki/Vehicle_Identification_Numbers_(VIN_codes)/World_Manufacturer_Identifier_(WMI)):
Chevrolet, GMC and Cadillac trucks and SUVs built in the US (1G), Canada (2G) and Mexico (3G).
"""

from autodiag.adapter.guard import Bus, Did, MakeProfile, Module

RESEARCH = "research notes 2026-12-16"
TRUCK = "answered on one real GMT800 truck"
BUS = "CLASS2"


def _m(name, addr, source, note, confidence="reported"):
    return Module(
        name=name,
        request_id=addr,
        response_id="6CF1" + addr,
        bus=BUS,
        confidence=confidence,
        source=source,
        note=note,
    )


MODULES = (
    _m("PCM", "10", f"{TRUCK}; {RESEARCH} (PcmHammer, fastfieros)", "engine and transmission computer", "confirmed"),
    _m("EBCM", "28", f"{RESEARCH}: reported", "anti-lock brakes (EBCM)"),
    _m("EBCM-29", "29", f"{TRUCK}; {RESEARCH}", "anti-lock brakes, other address", "confirmed"),
    _m("SDM", "58", f"{TRUCK}; {RESEARCH}", "airbag (sensing and diagnostic module)", "confirmed"),
    _m("BCM", "40", f"{TRUCK}; {RESEARCH}", "body module, Class 2 gateway", "confirmed"),
    _m("IPC", "60", f"{TRUCK}; {RESEARCH}", "instrument cluster", "confirmed"),
    _m("HVAC", "99", f"{RESEARCH}: reported", "climate control"),
)


def _raw(did, name, source, service="22", text=False, confidence="reported"):
    return Did(
        did=did,
        name=name,
        module="PCM",
        nbytes=0,
        unit="text" if text else "raw",
        confidence=confidence,
        source=source,
        service=service,
        text=text,
    )


def _scaled(did, name, unit, source, mul=1, div=1, add=0):
    """One byte with a published formula that no scan tool has been compared with yet: the name says so."""
    return Did(
        did=did,
        name=f"{name} ({UNCHECKED})",
        module="PCM",
        nbytes=1,
        unit=unit,
        confidence="reported",
        source=source,
        mul=mul,
        div=div,
        add=add,
    )


UNCHECKED = "not yet checked against a scan tool"
TEMP_SOURCE = "raw - 40, from ScanGauge's GM VPW page and OBD2 Australia; not for the Allison transmission"
OIL_SOURCE = "raw * 100 / 255, from ScanGauge's GM VPW page and a Torque forum post"

DIDS = (
    _scaled("1940", "Transmission fluid temp", "C", TEMP_SOURCE, add=-40),
    _scaled("119F", "Oil life", "%", OIL_SOURCE, mul=100, div=255),
    _raw("1110", "Torque converter clutch (raw, meaning not confirmed)", f"{RESEARCH}: reported"),
    _raw("6D", "Data block 6D (raw, reported as oil life, not confirmed)", f"{RESEARCH}: reported", service="3C"),
    _raw("01", "VIN, part 1", f"{TRUCK}; {RESEARCH}: 3C 01-03 VIN", service="3C", text=True, confidence="confirmed"),
    _raw("02", "VIN, part 2", f"{TRUCK}; {RESEARCH}: 3C 01-03 VIN", service="3C", text=True, confidence="confirmed"),
    _raw("03", "VIN, part 3", f"{TRUCK}; {RESEARCH}: 3C 01-03 VIN", service="3C", text=True, confidence="confirmed"),
    _raw("04", "Hardware number", f"{TRUCK}; {RESEARCH}: 3C 04", service="3C", confidence="confirmed"),
    _raw("08", "Calibration ID", f"{TRUCK}; {RESEARCH}: 3C 08", service="3C", confidence="confirmed"),
    _raw("0A", "Operating system ID", f"{TRUCK}; {RESEARCH}: 3C 0A", service="3C", confidence="confirmed"),
)

# Ticket 40: the opt-in parameter sweep on the PCM (`autodiag module discover --sweep`). Named first, then the range.
# Misfire counts: a community PID list (gmtnation.com forum, "More PIDs for Torque app" thread, page 15, read
# 2026-12-17) names 22 1205-1208 (cylinders 1-4) and 22 11EA-11ED (cylinders 5-8) as current misfire counts; one poster
# there found current and history swapped. Run time and odometer: no public number found (research notes "Unknown"),
# so the range is how a real truck shows them. The sweep prints raw bytes; DIDS above has the formulas.
MISFIRE_SOURCE = (
    "gmtnation.com forum, More PIDs for Torque app thread (p. 15): reported, current/history may be swapped"
)
SWEEP_PIDS = (
    *((f"{0x1205 + i:04X}", f"Misfire count, cylinder {i + 1} (reported)", MISFIRE_SOURCE) for i in range(4)),
    *((f"{0x11EA + i:04X}", f"Misfire count, cylinder {i + 5} (reported)", MISFIRE_SOURCE) for i in range(4)),
    ("1940", "Transmission fluid temp (reported)", TEMP_SOURCE),
    ("119F", "Oil life (reported)", OIL_SOURCE),
    ("1110", "Torque converter clutch (reported)", f"{RESEARCH}: reported"),
    ("1954", "Transmission bits (reported)", f"{RESEARCH}: reported"),
)
SWEEP_RANGE = ("1100", "11FF")

# Class 2 code status bits (research notes): 80 lamp requested, 40 failed this key-on, 10 history (stored),
# 08 failed since clear, 04 not run since clear, 02 failing now. 19 D2 FF 00 asks for 80, 40, 10 and 02.
STATUS_SOURCE = f"GM Class 2 code status bits, {RESEARCH}"

PROFILE = MakeProfile(
    make="GM",
    names=("GM", "General Motors", "Chevrolet", "Chevy", "GMC", "Cadillac"),
    wmis=("1GC", "1GN", "1GT", "1GK", "1GY", "2GC", "2GN", "2GT", "2GK", "3GC", "3GN", "3GT", "3GK"),
    buses=(Bus(name=BUS, protocol="2", default=True),),  # ATDPN 2: SAE J1850 VPW (ELM327 datasheet p. 36)
    modules=MODULES,
    dids=DIDS,
    services=("19", "22", "3C"),
    attribution=f"GM Class 2 facts from the {RESEARCH} (sources named there); no table copied",
    dtc_mask="D2",
    dtc_form="{code}",
    dtc_source=STATUS_SOURCE,
    sweep_module="PCM",
    sweep_pids=SWEEP_PIDS,
    sweep_range=SWEEP_RANGE,
)

# GMT800 patterns for the scorecard (purchase/make_patterns.py): codes that point at a known weak spot. Each row:
# id, scorecard group, label, codes, note, source. The note is one text, or a table by code
# ("" for the rest). A code is matched in the engine codes and every module's codes.
PATTERNS = (
    (
        "gm_trans_4l60e",
        "drivetrain",
        "Transmission slip and shift codes (converter clutch, shift solenoid B)",
        ("P1870", "P0757"),
        "P1870 is converter clutch slip, on a 4L60E often a worn TCC valve bore; P0757 is shift solenoid B",
        f"{RESEARCH}: P1870 reported (go-parts), P0757 confirmed (GM 2004/2005 4L60E DTC PDFs)",
    ),
    (
        "gm_abs_wheel_speed",
        "drivetrain",
        "ABS module and wheel speed sensor codes",
        ("C0265", "C0035", "C0040", "C0045", "C0050"),
        {
            "C0265": "C0265 is a fault inside the ABS module (its relay circuit), not a wheel speed sensor; check the "
            "module's power and ground before replacing it",
            "": "wheel speed sensor corrosion is common",
        },
        f"{RESEARCH}: C0265 reported (owner and repair forums, no GM manual); C0035-C0050 are GM's wheel speed "
        "sensor codes",
    ),
    (
        "gm_transfer_case",
        "drivetrain",
        "Transfer case codes (Service 4WD)",
        ("C0306", "C0321", "C0327"),
        "often the transfer case encoder motor; check 4WD engages",
        f"{RESEARCH}: reported (go-parts C0306, tahoeyukonforum NP246 thread)",
    ),
    ("gm_knock", "engine", "Knock sensor codes", ("P0327", "P0332"), "knock sensors under the intake", RESEARCH),
    (
        "gm_evap",
        "emissions",
        "EVAP vent and large leak codes",
        ("P0446", "P0455"),
        "EVAP vent or a large leak",
        RESEARCH,
    ),
)
# Which modules' code lists can show each pattern; a pattern of P codes alone is also settled by the engine codes.
PATTERN_MODULES = {
    "gm_trans_4l60e": ("PCM",),
    "gm_abs_wheel_speed": ("EBCM", "EBCM-29"),
    "gm_transfer_case": (),  # the transfer case module's address is unknown: never "none seen", only a code seen
    "gm_knock": ("PCM",),
    "gm_evap": ("PCM",),
}
# (pattern id, first year, last year, note): NHTSA recall 05V-379 (research notes), some trucks of these years.
RECALLS = (("gm_abs_wheel_speed", 2000, 2002, "Check NHTSA recall 05V-379 (ABS) for this VIN."),)
# The patterns are for GMT800 trucks: only a VIN with one of the profile's truck WMIs gets them, never a car that
# was matched by make name alone.
