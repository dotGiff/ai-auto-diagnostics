"""The car's VIN for the right-car check when the generic request gives none. A GM Class 2 truck (SAE J1850 VPW,
protocol 2) can refuse Mode 09; its engine computer still gives the VIN in three data blocks, 3C 01 to 3C 03 (5, 6 and
6 characters), which the GM profile names. The blocks are read through the module link and the guard, used for the
check, and never saved here."""

from __future__ import annotations

import re

from autodiag import makes
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.vin_check import vin_check_digit_ok

BLOCKS = (("01", 5), ("02", 6), ("03", 6))  # 3C block, characters in it
MODULE = "PCM"
FILL = b"\x00\xff "  # what may pad a block
VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


def whole(parts: list[bytes]) -> str | None:
    """The VIN the three blocks spell, or None when they don't spell one: a block of the wrong length, a character no
    VIN has, or a wrong check digit. A garbled read is then "no VIN", never another car."""
    if [len(p) for p in parts] != [n for _, n in BLOCKS]:
        return None
    vin = b"".join(parts).decode("latin-1").upper()
    return vin if VIN.fullmatch(vin) and vin_check_digit_ok(vin) else None


def in_reads(results) -> str | None:
    """The VIN in a module read's results (link.read_did's), when all three blocks are among them."""
    got = {r["did"]: r["raw"] for r in results if r["module"] == MODULE and r["status"] == "ok" and r["raw"]}
    try:
        return whole([bytes.fromhex(got[b]).strip(FILL) for b, _ in BLOCKS])
    except (KeyError, ValueError):
        return None


def from_engine_computer(e, vehicle_dir) -> tuple[str | None, bool | None]:
    """(the VIN or None, is the adapter back on the car's own header) for a car whose Mode 09 gave no VIN. Asks the
    car nothing (None, None) unless the car's make profile is GM Class 2 with the VIN blocks and the adapter is on
    protocol 2. Headers are off afterwards when anything was asked."""
    profile, _ = makes.for_vehicle(vehicle_dir)
    return read_blocks(e, profile) if profile is not None and profile.class2 else (None, None)


def read_blocks(e, profile, before_restore=None, headers_on=False) -> tuple[str | None, bool | None]:
    """from_engine_computer with the Class 2 profile given, for a caller that doesn't know the car yet (which_car).
    before_restore(): called when the reads are over, before the adapter is put back. headers_on: leave them on."""
    dids = [next((d for d in profile.dids_for(MODULE) if (d.service, d.did) == ("3C", b)), None) for b, _ in BLOCKS]
    if None in dids or " ".join(e.cmd("ATDPN")).strip().upper().lstrip("A") != guard.CLASS2_PROTOCOL:
        return None, None
    parts: list[bytes] = []
    link = ml.ModuleLink(e, profile)
    try:
        try:
            for d in dids:
                r = ml.read_did(link, d)
                if r["status"] != "ok":
                    break
                parts.append(bytes.fromhex(r["raw"]).strip(FILL))
        finally:
            if before_restore:
                before_restore()
            link.restore(headers_on=headers_on)
    except (guard.Refused, ml.LinkError):  # the adapter wouldn't point at the engine computer: no VIN
        parts = []
    return whole(parts), bool(link.restored)
