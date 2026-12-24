"""Make profiles for enhanced (manufacturer) reads, and the registry that picks one for a vehicle.

One module per make, each exposing PROFILE (an adapter.guard.MakeProfile). load_profiles() validates every one
against the core rules: a profile can add modules, identifiers and read services from guard.ENABLEABLE, never a
blocked service.

Registry: the make written in the vehicle's profile.md (`Make: Ford`), else the VIN's WMI (first 3 characters,
from the newest scans/scan_*.json or profile.md). Unknown make or no profile: generic OBD-II only, no enhanced
reads, and the port is never opened for them.

Add a make: write makes/<make>.py with PROFILE, add its name to MAKES, cite sources (and licences) for every
table, and add tests with recorded replies.
"""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

from autodiag.adapter.guard import validate

MAKES = ["ford", "gm", "toyota"]


def profiles():
    return [importlib.import_module(f"autodiag.makes.{m}").PROFILE for m in MAKES]


def load_profiles():
    """Every make profile under autodiag/makes, validated (a bad one raises ProfileError: never half-loaded)."""
    return [validate(p) for p in profiles()]


def select(make=None, vin=None, profiles=None):  # noqa: A002 (old signature)
    """The profile for this make (when written), else for this VIN's WMI; None = generic OBD-II only."""
    profiles = [validate(p) for p in profiles] if profiles is not None else load_profiles()
    if make:
        m = make.strip().lower()
        return next((p for p in profiles if m in (n.lower() for n in p.names)), None)
    wmi = (vin or "").strip().upper()[:3]
    if len(wmi) == 3 and wmi.isalnum():
        return next((p for p in profiles if wmi in p.wmis), None)
    return None


MAKE_LINE = re.compile(r"^\s*(?:[-*]\s*)?\**make\**\s*:\s*\**\s*([A-Za-z][A-Za-z .'-]*?)\s*\**\s*$", re.I | re.M)
VIN_TEXT = re.compile(r"(?<![A-Z0-9*])([A-HJ-NPR-Z0-9]{3}[A-HJ-NPR-Z0-9*]{14})(?![A-Z0-9*])")


def vehicle_make(vehicle_dir):
    p = Path(vehicle_dir) / "profile.md"
    if not p.is_file():
        return None
    m = MAKE_LINE.search(p.read_text(encoding="utf-8", errors="replace"))
    return m.group(1) if m else None


def vehicle_vin(vehicle_dir):
    """VIN (possibly masked) from the newest scan JSON, else profile.md."""
    for j in sorted((Path(vehicle_dir) / "scans").glob("scan_*.json"), reverse=True):
        try:
            v = json.loads(j.read_text(encoding="utf-8")).get("vin")
        except (OSError, ValueError, AttributeError):
            continue
        if v:
            return v
    p = Path(vehicle_dir) / "profile.md"
    if p.is_file():
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if "VIN" in line:
                m = VIN_TEXT.search(line)
                if m:
                    return m.group(1)
    return None


def for_vehicle(vehicle_dir, profiles=None):  # noqa: A002 (old signature)
    """(profile or None, how it was chosen in plain words)."""
    make = vehicle_make(vehicle_dir)
    if make:
        p = select(make=make, profiles=profiles)
        return p, (f"make {make} from profile.md" if p else f"make {make} from profile.md: no make profile")
    vin = vehicle_vin(vehicle_dir)
    p = select(vin=vin, profiles=profiles)
    if p:
        return p, f"VIN WMI {vin[:3]}"
    return None, (
        "no make in profile.md and no VIN with a known WMI" if not vin else f"VIN WMI {vin[:3]}: no make profile"
    )
