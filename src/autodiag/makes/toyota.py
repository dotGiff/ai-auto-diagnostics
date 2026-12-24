"""Toyota and Lexus make profile: module codes and hybrid battery reads on HS-CAN. Data only; the rules live in
adapter/guard.py. Nothing here has been tried on a real car by this project.

Sources (each module and read names its own):
- opendbc, https://github.com/commaai/opendbc (commit dfc2b59, MIT): module addresses that answered on many Toyota and
  Lexus models. Addresses only.
- BETSY, https://github.com/alrighdee/BETSY (commit 4e804da, MIT), docs/PROTOCOL.md: measured on a 2009 US Prius. The
  service 13 code reads and the 7E3 battery reads.
- hvbat, https://github.com/alentrgovcevic/hvbat (commit b4355c8, MIT): a 2015 Yaris Hybrid. prius-dash,
  https://github.com/adamivar/prius-dash (commit e833c89, MIT): a 2010 Prius.
- etnga-obd: modules and reads of the e-TNGA electric cars, CC BY 4.0, kept in data/toyota_etnga.json with its credit.
Only facts (addresses, byte positions, scales) are used, written out here in our own words. Nothing comes from OBDb.

Module codes. 19 02 <mask> is the request for every module except the two older hybrid ones. etnga-obd confirms service
19 on the e-TNGA modules marked "seen" below, without saying which request form; on every other module it is "reported":
nobody we can cite has shown it. Mask 0D is our choice, not a source's: failing now, pending and confirmed, the least
core allows. The code form P0A80:00 is ours too.
Older hybrids answer 7E2 13 B0 and 7E3 13 80 instead (BETSY).

Hybrid battery. The scale and even the meaning of the 7E2 blocks differ by model: 21 81 is 14 blocks of 79.99 / 65535 V
on a 2010 Prius and 10 blocks of 1 / 913.5 V on a 2015 Yaris Hybrid, and 21 95 is resistance on one and looks like
temperature on the other. So the 7E2 reads stay raw. On 7E3 the 2009 Prius layout is used, but its block voltages are
not shown as volts: no source gives a pack voltage to check them against. The e-TNGA cell voltages are shown only when
their sum agrees with the pack voltage (capture/parts.py).

Left out: the modules behind 750 / 758, which need an extra address byte the link can't send; the e-TNGA odometer, whose
km unit is a guess; battery health and transmission temperature, which have no source we may use; presence checks for
`module discover`, for the same reason.
"""

import json
from importlib import resources

from autodiag.adapter.guard import Bus, Did, MakeProfile, Module, Part

ETNGA = json.loads(resources.files("autodiag").joinpath("data/toyota_etnga.json").read_text(encoding="utf-8"))

OPENDBC = "opendbc, https://github.com/commaai/opendbc"
BETSY = "BETSY, https://github.com/alrighdee/BETSY"
HVBAT = "hvbat, https://github.com/alentrgovcevic/hvbat"
PRIUS_DASH = "prius-dash, https://github.com/adamivar/prius-dash"
ETNGA_OBD = f"etnga-obd, {ETNGA['source']}, CC BY 4.0"

REPORTED_19 = "reported: 19 02 is the standard code read, not confirmed on this module by any source."
SEEN_19 = "seen: service 19 answered on e-TNGA electric cars (etnga-obd). On other models, reported."
NO_OLDER = " No source shows how to read these codes on older cars that don't answer it."


def _m(name, req, confidence, source, note, code_note=REPORTED_19, code_request=""):
    return Module(
        name=name,
        request_id=req,
        response_id=f"{int(req, 16) + 8:03X}",
        bus="HS-CAN",
        confidence=confidence,
        source=source,
        note=note,
        code_request=code_request,
        code_note=code_note,
    )


MODULES = (
    _m("ENGINE", "7E0", "seen", OPENDBC, "engine"),
    _m("ENGINE-700", "700", "seen", OPENDBC, "engine, many late models"),
    _m("TRANS", "7E1", "reported", OPENDBC, "transmission"),
    _m("TRANS-701", "701", "reported", OPENDBC, "transmission, late models"),
    _m(
        "HYBRID",
        "7E2",
        "seen",
        f"{OPENDBC}; {BETSY}",
        "hybrid control, older hybrids",
        "seen: answered on a 2009 Prius (BETSY). On other hybrids, reported.",
        "13B0",
    ),
    _m("EV-CONTROL", "7D2", "seen", OPENDBC, "hybrid or electric control, newer cars"),
    _m(
        "HV-BATTERY",
        "7E3",
        "seen",
        BETSY,
        "hybrid battery, 2004-2009 Prius",
        "seen: answered on a 2009 Prius (BETSY). On other hybrids, reported.",
        "1380",
    ),
    _m("BATTERY", "747", "seen", f"{OPENDBC}; {ETNGA_OBD}", "hybrid or electric battery, newer cars", SEEN_19),
    _m("BATTERY-713", "713", "reported", OPENDBC, "hybrid battery, other address"),
    _m("ABS", "7B0", "seen", f"{OPENDBC}; {ETNGA_OBD}", "ABS and stability control", SEEN_19 + NO_OLDER),
    _m("BRAKE-730", "730", "reported", OPENDBC, "brakes or parking brake", REPORTED_19 + NO_OLDER),
    _m("AIRBAG", "780", "seen", f"{OPENDBC}; {ETNGA_OBD}", "airbags", SEEN_19 + NO_OLDER),
    _m("AIRBAG-784", "784", "reported", OPENDBC, "airbags, second unit", REPORTED_19 + NO_OLDER),
    _m("STEERING", "7A1", "seen", OPENDBC, "power steering"),
    _m("STEERING-7A0", "7A0", "reported", OPENDBC, "power steering, other address"),
    _m("STEER-ANGLE", "7B3", "seen", OPENDBC, "steering angle sensor"),
    _m("CLUSTER", "7C0", "seen", f"{OPENDBC}; {ETNGA_OBD}", "instrument cluster", SEEN_19),
    _m("CLIMATE", "7C4", "seen", OPENDBC, "climate control"),
    *(
        _m(
            m["name"],
            m["request_id"],
            "seen",
            ETNGA_OBD,
            m["note"] + ", e-TNGA electric cars",
            SEEN_19 if m["codes_seen"] else REPORTED_19,
        )
        for m in ETNGA["modules"]
    ),
)

PRIUS_2009 = f"seen on a 2009 Prius ({BETSY}); reported on other hybrids"
DIFFERS = "raw: scale and meaning differ by model, not known for this car; reported"


def _block(did, module, name, source, confidence, parts=(), length=0, numbers=True):
    return Did(
        did=did,
        name=name,
        module=module,
        nbytes=0,
        unit="raw",
        confidence=confidence,
        source=source,
        service="21" if len(did) == 2 else "22",
        parts=parts,
        length=length,
        numbers=numbers,
    )


def _etnga_part(p):
    return Part(**{k: tuple(v) if k == "sum_to" else v for k, v in p.items()})


# Lengths are the 14-block battery's: other packs move the bytes.
# Bytes from 0 after the service and identifier. A two-byte value here is (raw - 32768) / 100.
BATTERY_2009 = (
    _block(
        "CE",
        "HV-BATTERY",
        "Battery charge, current, blocks",
        PRIUS_2009,
        "seen",
        (
            Part("Charge", 0, 1, "%", div=2),
            Part("Current", 1, 2, "A", div=100, add=-327.68),
            Part("Block voltages, 1 to 14", 3, 2, "V", div=100, add=-327.68, count=14, sum_to=()),
        ),
        length=31,
    ),
    _block(
        "CF",
        "HV-BATTERY",
        "Battery temperatures",
        PRIUS_2009,
        "seen",
        (
            Part("Charge swing", 6, 1, "%", div=2),
            Part("Temperatures, 1 to 3", 10, 2, "°C", div=100, add=-327.68, count=3),
        ),
        length=16,  # with more than 17 blocks, block voltages come first in this reply
    ),
    _block(
        "D0",
        "HV-BATTERY",
        "Battery block resistance",
        PRIUS_2009,
        "seen",
        (Part("Blocks", 0, 1, ""), Part("Block resistance, 1 to 14", 15, 1, "mOhm", count=14)),
        length=29,
    ),
)
HYBRID_RAW = (
    _block("81", "HYBRID", "Battery block voltages", f"{DIFFERS} ({PRIUS_DASH}; {HVBAT})", "reported"),
    _block("95", "HYBRID", "Block resistance or temperature", f"{DIFFERS} ({PRIUS_DASH}; {HVBAT})", "reported"),
    _block("87", "HYBRID", "Battery temperatures", f"{DIFFERS} ({PRIUS_DASH})", "reported"),
    _block("98", "HYBRID", "Battery current", f"{DIFFERS} ({PRIUS_DASH})", "reported"),
    _block(
        "01",
        "HYBRID",
        "Battery charge and other values",
        f"{DIFFERS} ({PRIUS_DASH}; {HVBAT})",
        "reported",
        numbers=False,
    ),
)
ETNGA_READS = tuple(
    _block(
        r["did"],
        r["module"],
        r["name"],
        f"seen on e-TNGA electric cars ({ETNGA_OBD}); reported on other models",
        "seen",
        tuple(_etnga_part(p) for p in r["parts"]),
    )
    for r in ETNGA["reads"]
)

PROFILE = MakeProfile(
    make="Toyota",
    names=("Toyota", "Lexus"),
    # Toyota and Lexus WMIs from the public list (Wikibooks, Vehicle Identification Numbers (VIN codes)/World
    # Manufacturer Identifier (WMI): https://en.wikibooks.org/wiki/Vehicle_Identification_Numbers_(VIN_codes)/
    # World_Manufacturer_Identifier_(WMI)). Left out: codes shared with other makers and Toyotas built by another
    # maker on its own platform. JTM is also on the Subaru Solterra, which Toyota builds on e-TNGA.
    wmis=tuple(
        "AHT JTB JTD JTE JTF JTG JTH JTJ JTK JTL JTM JTN JTP JT1 JT2 JT3 JT4 JT5 JT6 JT7 JT8 LFM LTV LVG MBJ MHF MR0 "
        "MR1 MR2 MR3 NMT PN1 PN2 RKL RL4 SB1 TW1 VNK XW7 1NX 2T1 2T2 2T3 3TM 3TY 4TA 4T1 4T3 4T4 5TB 5TD 5TE 5TF 5YF "
        "58A 6T1 7A4 7MU 7SV 8AJ 9BR 93R".split()
    ),
    buses=(Bus(name="HS-CAN", protocol="6", default=True),),
    modules=MODULES,
    dids=BATTERY_2009 + HYBRID_RAW + ETNGA_READS,
    services=("21", "22", "13", "1902"),
    attribution=(
        "module addresses from opendbc (MIT); hybrid reads from BETSY, hvbat and prius-dash (MIT). " + ETNGA["credit"]
    ),
    dtc_mask="0D",
    dtc_form="{code}:{ft}",
    dtc_source=(
        "19 02 by ISO 14229-1, mask 0D and code form chosen by autodiag; 13 B0 and 13 80 from "
        "https://github.com/alrighdee/BETSY docs/PROTOCOL.md"
    ),
    codes_note=(
        "An airbag result here can't show whether an airbag ever went off, even when it says “no codes”: "
        "no source has a read for that."
    ),
)
