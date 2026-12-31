"""Is this the car the folder says it is? The VIN a command reads from the car (Mode 09, else a GM Class 2 truck's own
VIN blocks, capture.vin_read) against the VIN the car's folder has on file, checked in code before anything is saved or
sent to a module (audit C-3).

A folder's VIN on file (saved_vins, also what capture.which_car knows a saved car by) comes from:
- profile.md: the last 6 VIN characters (`- VIN ending: ABC123`, written by `autodiag car new`) or a VIN with masked
  characters (`VIN 3FA***********`);
- scorecard.json: `vehicle.vin`;
- the newest scan that has a VIN.
profile.md decides when it gives an ending. Without one, a VIN a car gave earlier decides: the newest scan's, or one
the scorecard copied from a scan. An advertised VIN (the scorecard's, from the listing, the seller or the title) never
stops a command: the note says when the car's own VIN is another one. A car with no VIN on file, or a car that gives no
VIN, is not checked and the note says so, before a clear too. A mismatch is refused with VinMismatch. Only the last 6
characters are ever shown.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

from autodiag import obd_values
from autodiag import scan_data as sd
from autodiag.contract import GuardRefusal
from autodiag.home import car_name, replace_text

PROFILE = "profile.md"
SCORECARD = "scorecard.json"
HIDDEN = "(the VIN reply: kept in the saved scan, not shown)"
PART_HIDDEN = "(part of the VIN: kept in the saved .json, not shown)"
ENDING = re.compile(r"(?i:VIN\W*ending)\W*([A-HJ-NPR-Z0-9]{6})(?![A-Za-z0-9])")  # the value: upper case only
TYPED = re.compile(r"(?i:VIN\W*ending)\s*:\s*([A-HJ-NPR-Za-hj-npr-z0-9]{6})\s*$")  # `- VIN ending: abc123`, by hand
NO_ENDING = re.compile(r"(?im)^([ \t]*[-*]?[ \t]*VIN ending[ \t]*:[ \t]*)(?:not set)?[ \t]*(?=\r?$)")  # no value yet
MASKED = re.compile(r"(?<![A-Z0-9*])([A-HJ-NPR-Z0-9*]{17})(?![A-Z0-9*])")
PART = re.compile(r"VIN, part (\d)")  # the names makes.gm gives the three VIN blocks (3C 01 to 3C 03)
LAST_PART = "3"  # the block that holds the last 6
LAST6 = re.compile(r"[A-HJ-NPR-Z0-9]{6}")
WHOLE = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
VIN_VALUES = {**{str(d): d for d in range(10)}, **dict(zip("ABCDEFGH", range(1, 9), strict=True))}
VIN_VALUES |= dict(zip("JKLMN", range(1, 6), strict=True)) | {"P": 7, "R": 9}
VIN_VALUES |= dict(zip("STUVWXYZ", range(2, 10), strict=True))
VIN_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
NORTH_AMERICA = "12345"  # a VIN's first character: these must have a right check digit


class VinMismatch(GuardRefusal):
    """The car on the adapter is not the car the folder is for: nothing is saved, cleared or sent to a module."""


def vin_check_digit_ok(vin: str) -> bool:
    """Whether the 17-character `vin` has the right North American check digit in position 9."""
    total = sum(VIN_VALUES[c] * w for c, w in zip(vin, VIN_WEIGHTS, strict=True)) % 11
    return vin[8] == ("X" if total == 10 else str(total))


def whole_vin(vin: object) -> str | None:
    """`vin` in upper case when it is a whole VIN; None when it is cut, masked or garbled (a character no VIN has, or
    a North American VIN with a wrong check digit)."""
    text = vin.strip().upper() if isinstance(vin, str) else ""
    if not WHOLE.fullmatch(text) or (text[0] in NORTH_AMERICA and not vin_check_digit_ok(text)):
        return None
    return text


@dataclass(frozen=True)
class SavedVin:
    """One place a car's folder has its VIN: `source` (the file) and the VIN, whole or its last 6 characters.
    `advertised`: the listing, the seller or the title gave it, not a car."""

    source: str
    vin: str = field(repr=False)
    advertised: bool = False

    @property
    def ending(self) -> str:
        return self.vin[-6:]

    def fits(self, vin: str) -> bool:
        """The same car as `vin` (whole or its last 6)? Whole VINs are compared when both are whole, else the last 6."""
        return self.vin == vin if len(self.vin) == len(vin) else self.ending == vin[-6:]


def _saved(source: str, vin: object) -> SavedVin | None:
    """A VIN from a file: whole, or the last 6 of a masked one; None for no VIN or a garbled one."""
    text = vin.strip().upper() if isinstance(vin, str) else ""
    known = whole_vin(text) or (text[-6:] if len(text) == 6 or "*" in text else "")
    return SavedVin(source, known) if len(known) == 17 or LAST6.fullmatch(known) else None


def _scorecard_vin(vehicle_dir: Path) -> SavedVin | None:
    """The scorecard's VIN: advertised unless vehicle.vin_source says a scan gave it (an older file doesn't say, and
    then it counts as the listing's, as in the scorecard's own check)."""
    try:
        card = json.loads((vehicle_dir / SCORECARD).read_text(encoding="utf-8"))
        found = _saved(SCORECARD, card["vehicle"]["vin"])
        return replace(found, advertised=card["vehicle"].get("vin_source") != "scan") if found else None
    except (OSError, ValueError, RecursionError, KeyError, TypeError):  # no scorecard, a damaged one, or no VIN in it
        return None


def _scan_vin(vehicle_dir: Path) -> SavedVin | None:
    """The newest scan's VIN, passing over scans that have none and damaged ones."""
    for path in reversed(sd.scan_files(vehicle_dir)):
        try:
            found = _saved(f"scans/{path.name}", sd.load_scan(path).get("vin"))
        except (OSError, ValueError, RecursionError):
            continue
        if found:
            return found
    return None


NOTHING = "Nothing was saved or changed."


def saved_vins(vehicle_dir: Path) -> list[SavedVin]:
    """Every VIN the car's folder has on file, profile.md's first. A folder's sources can disagree (disagree)."""
    vehicle_dir = Path(vehicle_dir)
    found = _profile_vin(vehicle_dir), _scorecard_vin(vehicle_dir), _scan_vin(vehicle_dir)
    return [s for s in found if s]


def without_advertised(saved: list[SavedVin]) -> list[SavedVin]:
    """The VINs that say which car a folder is for: not the advertised one once a scan gave the car's own."""
    scanned = any(not s.advertised and s.source != PROFILE for s in saved)
    return [s for s in saved if not (scanned and s.advertised)]


def disagree(saved: list[SavedVin]) -> bool:
    """Whether a folder's own sources give different VINs."""
    return any(not a.fits(b.vin) for a in saved for b in saved)


def profile_ending(vehicle_dir: Path) -> str | None:
    """The last 6 VIN characters profile.md gives, upper case; None when it gives none (not set, or masked)."""
    saved = _profile_vin(vehicle_dir)
    return saved.ending if saved else None


def save_ending(vehicle_dir: Path, ending: str) -> bool:
    """Write the last 6 VIN characters into the profile.md of a car with no VIN on file: in its `VIN ending` line when
    that has no value, else on a new line. Nothing else in the file changes. Whether a VIN was written."""
    path = Path(vehicle_dir) / PROFILE
    if not LAST6.fullmatch(ending) or saved_vins(vehicle_dir):
        return False
    text = path.read_bytes().decode("utf-8") if path.exists() else f"# {Path(vehicle_dir).name}\n"
    new = NO_ENDING.sub(lambda m: f"{m.group(1).rstrip()} {ending}", text, count=1)
    if new == text:
        end = "\r\n" if "\r\n" in text else "\n"
        gap = "" if text.endswith("\n") or not text else end
        new = f"{text}{gap}{end}- VIN ending: {ending}{end}"
    replace_text(path, new)
    return True


def _profile_vin(vehicle_dir: Path) -> SavedVin | None:
    path = Path(vehicle_dir) / PROFILE
    if not path.is_file():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "vin" not in line.lower():
            continue
        m = ENDING.search(line) or TYPED.search(line)
        if m:
            return SavedVin(PROFILE, m.group(1).upper())
        m = MASKED.search(line.upper())
        if m and LAST6.fullmatch(m.group(1)[-6:]):
            return SavedVin(PROFILE, whole_vin(m.group(1)) or m.group(1)[-6:])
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


def said(saved: list[SavedVin]) -> str:
    """`profile.md says it ends 123456 and scorecard.json says it ends 654321`, never more than the last 6."""
    return " and ".join(f"{s.source} says it ends {s.ending}" for s in saved)


def check(vehicle_dir: Path, vin: str | None) -> str:
    """The note for the output when the VIN matches or can't be checked; raises VinMismatch when it doesn't match.

    profile.md's ending decides when there is one, on the last 6 alone. Without it, the VIN must fit
    one a car gave earlier (the newest scan's, or the scorecard's copy of a scan), and a garbled reply counts as no
    VIN. An advertised VIN only adds to the note."""
    vehicle_dir = Path(vehicle_dir)
    saved = saved_vins(vehicle_dir)
    if not saved:
        return (
            f"VIN check: skipped, {car_name(vehicle_dir)}/{PROFILE} has no VIN ending. Add a line "
            "`- VIN ending: <last 6>` so autodiag can check it is the right car."
        )
    by_profile = saved[0].source == PROFILE
    against = saved[:1] if by_profile else [s for s in saved if not s.advertised]
    last6 = (vin or "").strip().upper()[-6:]
    read = whole_vin(vin) or (last6 if by_profile and LAST6.fullmatch(last6) else None)
    if read is None:
        return f"VIN check: skipped, the car did not give its VIN ({said(against or saved)})."
    fits = [s for s in against if (s.ending == read[-6:] if by_profile else s.fits(read))]
    name, ending = car_name(vehicle_dir), read[-6:]
    if against and not fits:
        tail = " They differ before the last 6 characters." if ending in [s.ending for s in against] else ""
        if any(s.advertised and s.fits(read) for s in saved):
            tail += f" It is the VIN advertised for {name}."
        wrong = (
            f"If {name}/{PROFILE} is wrong, fix its VIN ending."
            if by_profile
            else f"If this is {name} and its saved VIN is wrong, put the line `- VIN ending: {ending}` in "
            f"{name}/{PROFILE}: that line decides."
        )
        raise VinMismatch(
            "vin_mismatch",
            f"This car's VIN ends {ending}, but {name}'s {said(against)}.{tail} {NOTHING}",
            "Pass the right car with --vehicle <name>, or make a folder for it with `autodiag car new <name> "
            f"--year <year> --make <make> --model <model> --vin-ending {ending}`. {wrong}",
        )
    by = fits or [s for s in saved if s.fits(read)]
    note = f"VIN check: the VIN ends {ending}" + (f", as {by[0].source} says." if by else ".")
    for s in (s for s in saved if s.advertised and not s.fits(read)):
        other = f"it ends {s.ending}" if s.ending != ending else "it differs before the last 6 characters"
        note += f" That is not the advertised VIN ({s.source}: {other}): this may not be the car they listed."
    rest = [s for s in saved if not s.advertised]
    if others := [s for s in rest if s.ending != ending]:
        note += f" {name}'s files disagree: {said(others)}, another VIN. Fix the wrong one."
    elif before := [s.source for s in rest if not s.fits(read)]:
        note += f" The whole VIN in {' and '.join(before)} differs before the last 6 characters: check it."
    return note
