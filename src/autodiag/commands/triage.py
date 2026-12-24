"""`autodiag triage`: sort a scan's trouble codes into families, triage order and safety stops.

The tables are package data (`autodiag/data/triage.toml`). This module also holds the small scan reader triage needs:
it reads only the `codes`, `dtc_undecoded` and `mil` keys of a scan JSON file, and its raw code and 0100 replies to
name a module that didn't answer a code read.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from dataclasses import dataclass
from functools import cache, partial
from importlib import resources
from pathlib import Path
from typing import Any

from autodiag import scan_data as sd
from autodiag import views
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError

# The scan JSON schema this reader knows. A newer one may have moved the keys it reads.
SCAN_SCHEMA = 1
CODE_KINDS = ("stored", "pending", "permanent")
# Scan key `dtc_undecoded` names OBD modes whose codes could not be read: Mode 03 stored, 07 pending, 0A permanent.
_MODE_KIND = {"03": "stored", "07": "pending", "0A": "permanent"}

_CODE = re.compile(r"^[PBCU][0-3][0-9A-F]{3}$")
_PATTERN = re.compile(r"^([PBCU][0-3][0-9A-F]*)(x*)$")
# Sorts codes no triage row lists after every rank.
_NO_RANK = 99


@dataclass(frozen=True)
class _Range:
    letter: str
    lo: int
    hi: int

    def __contains__(self, code: str) -> bool:
        return code[0] == self.letter and self.lo <= int(code[1:], 16) <= self.hi


def _parse_pattern(text: str) -> _Range:
    """`P0171`, `P0300-P0312` or `P030x` as a range of codes. Digits compare as hex."""
    lo_text, _, hi_text = text.partition("-")
    lo, hi = _bounds(lo_text), _bounds(hi_text or lo_text)
    if lo[0] != hi[0] or lo[1] > hi[2]:
        raise RuntimeError(f"bad code range {text!r} in triage.toml")
    return _Range(lo[0], lo[1], hi[2])


def _bounds(text: str) -> tuple[str, int, int]:
    match = _PATTERN.match(text)
    if match is None or len(text) != 5:
        raise RuntimeError(f"bad code pattern {text!r} in triage.toml")
    fixed, wild = match.groups()
    digits = fixed[1:]
    return text[0], int(digits + "0" * len(wild), 16), int(digits + "F" * len(wild), 16)


@dataclass(frozen=True)
class _Row:
    fields: dict[str, Any]
    ranges: tuple[_Range, ...]

    def matches(self, code: str) -> bool:
        return any(code in r for r in self.ranges)


@dataclass(frozen=True)
class Tables:
    safety_stops: tuple[dict[str, str], ...]
    triage: tuple[_Row, ...]
    families: tuple[_Row, ...]
    unlisted_note: str
    no_codes_note: str


def _rows(raw: list[dict[str, Any]]) -> tuple[_Row, ...]:
    rows = []
    for item in raw:
        fields = {k: v for k, v in item.items() if k != "codes"}
        rows.append(_Row(fields, tuple(_parse_pattern(c) for c in item["codes"])))
    ids = [r.fields["id"] for r in rows]
    if len(set(ids)) != len(ids):
        raise RuntimeError("duplicate ids in triage.toml")
    return tuple(rows)


@cache
def tables() -> Tables:
    text = resources.files("autodiag").joinpath("data", "triage.toml").read_text(encoding="utf-8")
    raw = tomllib.loads(text)
    stops = tuple(raw["safety_stops"])
    triage = _rows(raw["triage"])
    stop_ids = {s["id"] for s in stops}
    for row in triage:
        stop = row.fields.get("safety_stop")
        if (row.fields["rank"] == 1) != (stop is not None):
            raise RuntimeError(f"triage row {row.fields['id']!r}: rank 1 rows, and only they, name a safety stop")
        if stop is not None and stop not in stop_ids:
            raise RuntimeError(f"triage row {row.fields['id']!r} names an unknown safety stop {stop!r}")
    return Tables(stops, triage, _rows(raw["families"]), raw["unlisted"]["note"], raw["no_codes"]["note"])


def _first(rows: tuple[_Row, ...], code: str) -> dict[str, Any] | None:
    return next((dict(r.fields) for r in rows if r.matches(code)), None)


def lookup(code: str) -> dict[str, Any]:
    """Family, triage row and safety for one code (already upper case and valid)."""
    t = tables()
    family = _first(t.families, code)
    row = _first(t.triage, code)
    stop = row.pop("safety_stop", None) if row else None
    return {
        "code": code,
        "family": family,
        "triage": row,
        "safety": bool(row and row["rank"] == 1),
        "safety_stop": stop,
        "note": None if family else t.unlisted_note,
    }


def triage(found: dict[str, list[str]]) -> list[dict[str, Any]]:
    """One entry per code, safety and root causes first. `found` maps each code to where it was found."""
    entries = [{**lookup(code), "found_in": kinds} for code, kinds in found.items()]
    return sorted(entries, key=lambda e: (e["triage"]["rank"] if e["triage"] else _NO_RANK, e["code"]))


# ----------------------------------------------------------------------------- input


def _parse_codes(raw: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for part in re.split(r"[\s,]+", raw.strip()):
        if not part:
            continue
        code = part.upper()
        if not _CODE.match(code):
            raise UsageError(
                "bad_code",
                f"{part!r} is not a trouble code.",
                "Give codes like P0171: a letter P, B, C or U, then four digits (A to F allowed after the first).",
            )
        found.setdefault(code, ["given"])
    if not found:
        raise UsageError("no_codes_given", "--codes was empty.", "Give one or more codes, like --codes P0171,P0300.")
    return found


def _scan_path(raw: str) -> Path:
    path = Path(raw).expanduser()
    if path.suffix == ".md":
        path = path.with_suffix(".json")
    if not path.is_file():
        raise DataError(
            "scan_not_found",
            f"There is no scan file at {path}.",
            "Pass the scan_*.json file `autodiag scan` wrote (its result lists it), or give codes with --codes.",
        )
    return path


def _bad_scan(path: Path, why: str) -> DataError:
    return DataError(
        "bad_scan",
        f"{path} is not a scan file autodiag can read: {why}.",
        "Pass a scan_*.json file that `autodiag scan` wrote, or give codes with --codes.",
    )


def load_scan(path: Path) -> tuple[dict[str, list[str]], list[str], bool | None, dict[str, str], dict[str, list[str]]]:
    """Codes (each with the lists it was in), the code lists that could not be read, the MIL state, why each unread
    list is unknown (scan_data.code_gaps), and the other modules whose code list may be incomplete, with the codes
    they did give."""
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise _bad_scan(path, exc.strerror or str(exc)) from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _bad_scan(path, "not JSON") from exc
    if not isinstance(rec, dict):
        raise _bad_scan(path, "not a scan record")
    schema = rec.get("schema")
    if isinstance(schema, int) and not isinstance(schema, bool) and schema > SCAN_SCHEMA:
        raise DataError(
            "scan_too_new",
            f"{path} uses scan schema {schema}; this autodiag reads up to {SCAN_SCHEMA}.",
            "Upgrade autodiag (`pip install -U ai-auto-diagnostics`).",
        )
    if not isinstance(rec.get("codes"), dict):
        raise _bad_scan(path, "no codes section")
    found: dict[str, list[str]] = {}
    for kind in CODE_KINDS:
        codes = rec["codes"].get(kind, [])
        if not isinstance(codes, list):
            raise _bad_scan(path, f"codes.{kind} is not a list")
        for code in codes:
            if not isinstance(code, str) or not _CODE.match(code.upper()):
                raise _bad_scan(path, f"codes.{kind} holds {str(code)[:20]!r}, which is not a trouble code")
            kinds = found.setdefault(code.upper(), [])
            if kind not in kinds:
                kinds.append(kind)
    undecoded = rec.get("dtc_undecoded") or []
    if not isinstance(undecoded, list):
        raise _bad_scan(path, "dtc_undecoded is not a list")
    unread = [_MODE_KIND[m] for m in _MODE_KIND if m in undecoded]
    mil = rec.get("mil")
    gaps = sd.code_gaps(rec)  # the same kinds as unread: both come from dtc_undecoded
    return found, unread, mil if isinstance(mil, bool) else None, gaps, _modules_incomplete(rec)


def _modules_incomplete(rec: dict[str, Any]) -> dict[str, list[str]]:
    mods = (rec.get("module_codes") or {}).get("modules") or {}
    return {
        name: list(dict.fromkeys(c["code"] for c in r.get("codes") or []))
        for name, r in mods.items()
        if r.get("result") == "incomplete"
    }


# ----------------------------------------------------------------------------- command


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("scan", nargs="?", help="scan_*.json file to triage (the .md beside it works too)")
    parser.add_argument("--codes", help="triage these codes instead of a scan, like P0171,P0300")


_LIGHT = {True: "on", False: "off", None: "not read"}


def _code_lines(entry: dict[str, Any]) -> list[str]:
    row, family = entry["triage"], entry["family"]
    head = f"{entry['code']} ({', '.join(entry['found_in'])})"
    head += f": rank {row['rank']}, {row['name']}" if row else ": no triage row"
    lines = [head]
    if family:
        lines.append(f"  {family['meaning']}. Usual causes: {family['causes']}. First test: {family['first_test']}")
    else:
        lines.append(f"  {entry['note']}")
    if row:
        lines.append(f"  First move: {row['first_move']}")
    return lines


def _gap_lines(entries: list[dict[str, Any]], unread: list[str], gaps: dict[str, str]) -> list[str]:
    """Which code lists are incomplete and why, when some were not read; the codes found are the ones read."""
    if not unread:
        return []
    found_in = {k for e in entries for k in e["found_in"]}
    return sd.code_gaps_text(gaps, dict.fromkeys(found_in, True))


def _module_lines(modules: dict[str, list[str]]) -> list[str]:
    """Modules whose code list may be incomplete. Their codes are named, not triaged: the table is for engine codes."""
    return [
        f"{name}'s code list may be incomplete"
        + (f" (it gave {', '.join(codes)}, not triaged here)" if codes else "")
        + ": see the scan report."
        for name, codes in modules.items()
    ]


def _text(source: str, mil: bool | None, entries: list[dict[str, Any]], gap_lines: list[str], t: Tables) -> str:
    lines = [f"{source}. Check engine light: {_LIGHT[mil]}.", ""]
    stops = {s["id"]: s for s in t.safety_stops}
    for entry in entries:
        if entry["safety"]:
            stop = stops[entry["safety_stop"]]
            lines.append(f"SAFETY {entry['code']}. Check: {stop['sign']}. If so: {stop['action']}.")
    if any(e["safety"] for e in entries):
        lines.append("")
    for entry in entries:
        lines += _code_lines(entry)
    if gap_lines:
        lines += gap_lines
    elif not entries:
        lines.append(t.no_codes_note)
    lines += ["", "Before any test, stop if:"]
    lines += [f"- {s['sign']}: {s['action']}." for s in t.safety_stops]
    return "\n".join(lines)


def _run(ns: argparse.Namespace) -> Result:
    if (ns.scan is None) == (ns.codes is None):
        raise UsageError(
            "scan_or_codes",
            "Give a scan file or --codes, not both and not neither.",
            "Run `autodiag triage <scan_*.json>`, or `autodiag triage --codes P0171,P0300`.",
        )
    if ns.codes is not None:
        found, unread, mil, gaps, scan = _parse_codes(ns.codes), [], None, {}, None
        modules: dict[str, list[str]] = {}
        source = f"Codes given: {', '.join(found)}"
    else:
        path = _scan_path(ns.scan)
        found, unread, mil, gaps, modules = load_scan(path)
        scan = str(path)
        source = f"Scan {path.name}"
    t = tables()
    entries = triage(found)
    gap_lines = _gap_lines(entries, unread, gaps)
    if modules:
        if not entries and not unread:
            gap_lines.append("No engine codes.")
        gap_lines += _module_lines(modules)
    headline = f"{source}. Check engine light: {_LIGHT[mil]}."
    data = {
        "scan": scan,
        "mil": mil,
        "codes": entries,
        "unread": unread,
        "not_read_from": sd.not_read_from(gaps),
        "modules_incomplete": modules,
        "safety": any(e["safety"] for e in entries),
        "safety_stops": [dict(s) for s in t.safety_stops],
        "no_codes": t.no_codes_note if not entries and not unread and not modules else None,
    }
    text = _text(source, mil, entries, gap_lines, t)
    return Result(data=data, text=text, view=partial(views.triage, data, headline, gap_lines))


COMMAND = Command(
    name="triage",
    summary="Sort a scan's trouble codes into families, safety first, with the first test for each.",
    run=_run,
    result_keys=(
        "scan",
        "mil",
        "codes",
        "unread",
        "not_read_from",
        "modules_incomplete",
        "safety",
        "safety_stops",
        "no_codes",
    ),
    add_arguments=_add_arguments,
    example_argv=("--codes", "P0171"),
    error_argv=("no-such-scan.json",),
    error_exit=ExitCode.DATA,
    description=(
        "Look up each code in a scan (stored, pending and permanent) in the DTC family table: what it means, the "
        "usual causes, the first test, and its triage rank (lower goes first; rank 1 is the safety row, with the "
        "safety stop to check). Codes no family lists get a note to look them up for the make. Also lists the "
        "safety stops to check before any test. Reads the scan only; writes nothing."
    ),
)
