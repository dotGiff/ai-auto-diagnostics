"""Is this the car the folder says it is? The VIN a command reads from the car (Mode 09, else a GM Class 2 truck's own
VIN blocks, capture.vin_read) against the VIN ending in the car folder's profile.md, checked in code before anything is
saved or sent to a module (audit C-3).

profile.md holds the last 6 VIN characters (`- VIN ending: ABC123`, written by `autodiag car new`) or a VIN with
masked characters (`VIN 3FA***********`). A car with no ending on file, or a car that gives no VIN, is not checked
and the note says so, before a clear too. A mismatch is refused with VinMismatch. Only the last 6 characters are
ever shown.
"""

from __future__ import annotations

import re
from pathlib import Path

from autodiag import obd_values
from autodiag.contract import GuardRefusal

PROFILE = "profile.md"
HIDDEN = "(the VIN reply: kept in the saved scan, not shown)"
PART_HIDDEN = "(part of the VIN: kept in the saved .json, not shown)"
ENDING = re.compile(r"(?i:VIN\W*ending)\W*([A-HJ-NPR-Z0-9]{6})(?![A-Za-z0-9])")  # the value: upper case only
TYPED = re.compile(r"(?i:VIN\W*ending)\s*:\s*([A-HJ-NPR-Za-hj-npr-z0-9]{6})\s*$")  # `- VIN ending: abc123`, by hand
MASKED = re.compile(r"(?<![A-Z0-9*])([A-HJ-NPR-Z0-9*]{17})(?![A-Z0-9*])")
PART = re.compile(r"VIN, part (\d)")  # the names makes.gm gives the three VIN blocks (3C 01 to 3C 03)
LAST_PART = "3"  # the block that holds the last 6
LAST6 = re.compile(r"[A-HJ-NPR-Z0-9]{6}")


class VinMismatch(GuardRefusal):
    """The car on the adapter is not the car the folder is for: nothing is saved, cleared or sent to a module."""


def profile_ending(vehicle_dir: Path) -> str | None:
    """The last 6 VIN characters profile.md gives, upper case; None when it gives none (not set, or masked)."""
    path = Path(vehicle_dir) / PROFILE
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "vin" not in line.lower():
            continue
        m = ENDING.search(line) or TYPED.search(line)
        if m:
            return m.group(1).upper()
        m = MASKED.search(line.upper())
        if m and LAST6.fullmatch(m.group(1)[-6:]):
            return m.group(1)[-6:]
    return None


def masked(vin: str | None) -> str | None:
    """A VIN as autodiag shows it: every character but the last 6 masked with *."""
    return obd_values.mask_vin(vin)


def masked_read(read: dict) -> dict:
    """A module read ({name, value, raw}) for output: a VIN block shows no more than the VIN's last 6 characters, and
    neither do its raw bytes, which spell the same text. Any other read is returned as it is."""
    part = PART.fullmatch(read.get("name") or "")
    if not part or read.get("value") is None:
        return read
    value = str(read["value"])
    keep = part[1] == LAST_PART
    out = {**read, "value": masked(value) if keep else "*" * len(value)}
    if read.get("raw") is not None and (not keep or len(value) > 6):
        out["raw"] = PART_HIDDEN
    return out


def masked_modules(rec: dict) -> dict:
    """A `module read` / `module probe` record for output: its VIN blocks masked (masked_read)."""
    if not isinstance(rec.get("modules"), dict):
        return rec
    return {
        **rec,
        "modules": {
            m: {**v, "dids": {k: masked_read(d) for k, d in v["dids"].items()}} if v.get("dids") else v
            for m, v in rec["modules"].items()
        },
    }


def masked_scan(rec: dict) -> dict:
    """A scan record for output: the VIN, and the decoded Mode 09 VIN row, show only the last 6."""
    out = dict(rec, vin=masked(rec.get("vin")))
    if "values" in rec:  # the decoded row, and its raw bytes (the VIN in hex)
        out["values"] = [
            {**r, "raw": [HIDDEN]} if obd_values.is_vin_row(r) else r for r in obd_values.masked_values(rec["values"])
        ]
    if rec.get("vin") and "0902" in (rec.get("raw_replies") or {}):
        out["raw_replies"] = {**rec["raw_replies"], "0902": [HIDDEN]}
    codes = rec.get("module_codes")
    if isinstance(codes, dict) and codes.get("reads"):
        out["module_codes"] = {**codes, "reads": [masked_read(r) for r in codes["reads"]]}
    return out


def check(vehicle_dir: Path, vin: str | None) -> str:
    """The note for the output when the VIN matches or can't be checked; raises VinMismatch when it doesn't match."""
    vehicle_dir = Path(vehicle_dir)
    on_file = profile_ending(vehicle_dir)
    read = (vin or "").strip().upper()[-6:]
    if on_file is None:
        return (
            f"VIN check: skipped, {vehicle_dir.name}/{PROFILE} has no VIN ending. Add a line `- VIN ending: <last 6>` "
            "so autodiag can check it is the right car."
        )
    if not LAST6.fullmatch(read):
        return f"VIN check: skipped, the car did not give its VIN (profile.md says it ends {on_file})."
    if read != on_file:
        raise VinMismatch(
            "vin_mismatch",
            f"This car's VIN ends {read}, but {vehicle_dir.name}'s profile.md says {on_file}. "
            "Nothing was saved or sent to a module.",
            "Pass the right car with --vehicle <name>, or make a folder for it with `autodiag car new <name> "
            f"--year <year> --make <make> --model <model> --vin-ending {read}`. If {vehicle_dir.name}/{PROFILE} is "
            "wrong, fix its VIN ending.",
        )
    return f"VIN check: the VIN ends {read}, as profile.md says."
