"""Titles of generic OBD-II trouble codes (SAE J2012), e.g. P0420 -> "Catalyst System Efficiency Below Threshold
Bank 1". The table (data/code_titles.tsv) is OBDex's English titles, CC0-1.0: see NOTICE and
scripts/build_code_titles.py. Maker-specific codes are never looked up: their meaning depends on the make.
"""

from __future__ import annotations

import re
from functools import cache
from importlib import resources

# Generic (SAE-defined) code ranges: P0, P2, P34-P39, B0/B3, C0/C3, U0/U3. The rest belong to the car maker.
GENERIC = re.compile(r"P[02][0-9A-F]{3}|P3[4-9][0-9A-F]{2}|[BCU][03][0-9A-F]{3}")


def is_generic(code: str) -> bool:
    return bool(GENERIC.fullmatch(code or ""))


@cache
def _titles() -> dict[str, str]:
    text = resources.files("autodiag").joinpath("data/code_titles.tsv").read_text(encoding="utf-8")
    return dict(line.split("\t", 1) for line in text.splitlines() if line and not line.startswith("#"))


def title(code: str) -> str | None:
    """The SAE title of a generic code, else None (a maker code, or a generic code the table doesn't list)."""
    return _titles().get(code) if is_generic(code) else None
