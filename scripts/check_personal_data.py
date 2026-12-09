#!/usr/bin/env python3
"""Personal-data check: fail on a full VIN, a personal email address, a lat/long pair or an EXIF GPS position.

Runs on the working tree by default (tracked files plus untracked files that are not ignored).
`--history` scans every blob in every commit instead; run it before the first public push.

Binary files are scanned too: their printable runs (ASCII and UTF-16) as text, and any TIFF block (the EXIF in
a JPEG, PNG, HEIC or TIFF) for a GPS position.

Findings are printed masked (VIN: last 6 only) so the CI log never repeats the data.
A regex check is not proof: a person still reads the first public diff.

Stdlib only, so CI can run it before installing anything.
"""

from __future__ import annotations

import argparse
import fnmatch
import itertools
import os
import re
import struct
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

ALLOWLIST_PATH = "scripts/personal-data-allowlist.toml"

# Always allowed, on top of the allow-list file.
DEFAULT_EMAIL_ALLOW = (
    "*@users.noreply.github.com",
    "noreply@github.com",
    "*@example.com",
    "*@example.org",
    "*@example.net",
    "git@*",  # SSH clone URLs
)

# Domains whose last label is a file extension are image names like logo@2x.png, not addresses.
NOT_EMAIL_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "heic", "py", "md", "txt", "json", "csv"}

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist", "node_modules"}

# VIN alphabet: digits and letters except I, O, Q. 17 characters, not part of a longer token.
VIN_RE = re.compile(r"(?<![A-Za-z0-9])([A-HJ-NPR-Za-hj-npr-z0-9]{17})(?![A-Za-z0-9])")
EMAIL_RE = re.compile(r"(?<![\w.+-])([\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# Two decimals with 4 to 8 places each (about 10 m to 1 mm), in either order (GeoJSON and KML put longitude
# first). More than 8 places is float noise, not a coordinate. Tolerance, to keep OBD logs quiet:
# - 5 to 8 places: any comma, semicolon or whitespace between them.
# - 4 places: only "comma or semicolon, then a space", the way people write a pair by hand. A bare comma or
#   whitespace between two 4-place floats is how OBD CSVs and tables print sensor columns, so it passes.
_COORD = r"(-?\d{1,3}\.(\d{4,8}))(?!\d)"
# A lookahead, so a skipped 4-place pair does not hide the next pair on the line.
LATLONG_PAIR_RE = re.compile(r"(?<![\d.-])(?=" + _COORD + r"(\s*[,;]\s*|\s+)" + _COORD + r"(?!\.))")
_HAND_WRITTEN_SEP_RE = re.compile(r"\s*[,;]\s+")
# A lat, lng, lon, latitude or longitude key (also gps_lat, lat_deg) followed by a decimal with 3+ places.
# XMP writes GPSLatitude as degrees, a comma and decimal minutes plus N, S, E or W, as an attribute or element.
LATLONG_KEY_RE = re.compile(
    r"""(?i)(?<![a-z])(?:gps)?(lat|lng|lon|latitude|longitude)(?![a-z])\w*["']?\s*[:=>]\s*["']?"""
    r"""-?\d{1,3}(?:\.\d{3,}|,\d{1,2}(?:\.\d+)?[NSEW])"""
)
# Emails spelled out to dodge scrapers: the words "at" and "dot", or [at], (at), {at}, <at> and the same for dot.
# Prose says "at" and "dot" all the time, so a plain " at " needs a spelled-out dot or a personal mail provider,
# the last label must be a mail TLD, and the first domain word cannot be an article ("look at the dot com era").
_AT_BRACKETED = r"\s*[\[({<]\s*at\s*[\])}>]\s*"
_DOT_SPELLED = r"(?:\s*[\[({<]\s*dot\s*[\])}>]\s*|\s+dot\s+)"
_DOT_ANY = r"(?:" + _DOT_SPELLED + r"|\s*\.\s*)"
SPELLED_EMAIL_RE = re.compile(
    r"(?i)(?<![\w.+-])(?P<local>[\w+-]+(?:\.[\w+-]+)*)(?P<at>" + _AT_BRACKETED + r"|\s+at\s+)"
    r"(?P<domain>[a-z0-9-]+(?:" + _DOT_ANY + r"[a-z0-9-]+)+)(?![\w-])"
)
_DOT_SPELLED_RE = re.compile(r"(?i)" + _DOT_SPELLED)
_DOT_ANY_RE = re.compile(r"(?i)" + _DOT_ANY)
MAIL_TLDS = set(
    "com net org edu gov mil io co us uk ca au nz ie de fr nl be ch at es it se no dk fi jp in br mx me info biz "
    "app dev ai xyz email name".split()
)
# A plain " at " with a literal dot is caught only for these providers, the way people write a personal address.
MAIL_PROVIDERS = set(
    "gmail googlemail yahoo ymail hotmail outlook icloud aol protonmail proton gmx zoho fastmail comcast "
    "verizon sbcglobal yandex msn".split()
)
NOT_A_DOMAIN = set("the a an this that these those my your our their his her its one some any each every no".split())
# Printable runs in a binary file, read as text. 6+ characters keeps random bytes quiet.
ASCII_RUN_RE = re.compile(rb"[\x20-\x7e\t]{6,}")
UTF16_RUN_RE = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
TIFF_MARKS = (b"II*\0", b"MM\0*")
MAX_TIFF_BLOCKS = 64  # per file: a photo has one or two, the rest is chance in compressed data
# A VIN split into 2 or 3 pieces by single spaces or hyphens (5+6+6 with spaces, 9+8 with a hyphen).
# Each piece is 3+ characters and holds a digit or is all capitals; ISO 3779 puts digits in the last 4 places;
# 3+ letters and no "." at either end keep SVG path data ("500M330 500L415 473") out.
# Together with the no-I-O-Q alphabet this stays quiet on prose next to codes ("answered J1979 0100"), dates,
# short shas and UUIDs.
_VIN_PIECE_RE = re.compile(r"[A-Za-z0-9]+")
# OBD values are raw integers times a power-of-two scale (fuel trims step in 100/128 % = 0.78125, temperatures in
# 1/16 or 1/64), so two exact binary fractions side by side are sensor columns. A real 4+ place coordinate is a
# binary fraction about 1 time in 625 per value.
MAX_SCALE_DENOMINATOR = 2**16


@dataclass(frozen=True)
class Finding:
    where: str
    line: int
    kind: str
    shown: str

    def __str__(self) -> str:
        return f"{self.where}:{self.line}: {self.kind}: {self.shown}"


@dataclass(frozen=True)
class Allowlist:
    vins: frozenset[str]
    emails: tuple[str, ...]

    @classmethod
    def load(cls, path: Path | None) -> Allowlist:
        vins: set[str] = set()
        emails = list(DEFAULT_EMAIL_ALLOW)
        if path is not None and path.is_file():
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            vins.update(v.upper() for v in data.get("vins", []))
            emails.extend(data.get("emails", []))
        return cls(frozenset(vins), tuple(emails))

    def vin_ok(self, vin: str) -> bool:
        return vin.upper() in self.vins

    def email_ok(self, email: str) -> bool:
        low = email.lower()
        if low.rsplit(".", 1)[-1] in NOT_EMAIL_TLDS:
            return True
        return any(fnmatch.fnmatch(low, pat.lower()) for pat in self.emails)


def _looks_like_vin(token: str) -> bool:
    has_digit = any(c.isdigit() for c in token)
    has_alpha = any(c.isalpha() for c in token)
    if not (has_digit and has_alpha):
        return False
    # Masked examples keep only the last 6: XXXXXXXXXXX123456.
    return token[:11].upper() != "X" * 11


def mask_vin(vin: str) -> str:
    return "*" * 11 + vin[-6:]


def mask_email(email: str) -> str:
    """Keep the first letter and the top-level label only: a family domain names a person."""
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@***.{domain.rsplit('.', 1)[-1]}"


def _is_binary_fraction(text: str) -> bool:
    den = Fraction(text).denominator
    return den <= MAX_SCALE_DENOMINATOR and den & (den - 1) == 0


def _is_coordinate_pair(a_text: str, b_text: str) -> bool:
    a, b = float(a_text), float(b_text)
    if (abs(a) < 1 and abs(b) < 1) or (_is_binary_fraction(a_text) and _is_binary_fraction(b_text)):
        return False
    lat_first = abs(a) <= 90 and abs(b) <= 180
    lon_first = abs(b) <= 90 and abs(a) <= 180
    return lat_first or lon_first


def _has_digit(s: str) -> bool:
    return any(c.isdigit() for c in s)


def split_vins(line: str) -> Iterator[str]:
    """17-character VINs written as 2 or 3 pieces joined by one space or hyphen each."""
    pieces = list(_VIN_PIECE_RE.finditer(line))
    for i in range(len(pieces)):
        start = pieces[i].start()
        for n in (2, 3):
            window = pieces[i : i + n]
            if len(window) < n:
                break
            seps = [line[a.end() : b.start()] for a, b in itertools.pairwise(window)]
            if any(sep not in (" ", "-") for sep in seps):
                break
            end = window[-1].end()
            if line[start - 1 : start] == "." or line[end : end + 1] == ".":
                continue  # part of a decimal number, as in SVG path data
            token = "".join(m.group() for m in window)
            if (
                len(token) == 17
                and all(len(m.group()) >= 3 and (_has_digit(m.group()) or m.group().isupper()) for m in window)
                and VIN_RE.fullmatch(token)
                and token[-4:].isdigit()
                and sum(c.isalpha() for c in token) >= 3
                and _looks_like_vin(token)
            ):
                yield token


def spelled_emails(line: str, allow: Allowlist) -> Iterator[str]:
    """Emails written with "at" and "dot" in words, returned in the usual form."""
    for m in SPELLED_EMAIL_RE.finditer(line):
        labels = [x.lower() for x in _DOT_ANY_RE.split(m.group("domain"))]
        if labels[-1] not in MAIL_TLDS or labels[0] in NOT_A_DOMAIN:
            continue
        if not all(any(c.isalpha() for c in x) for x in labels):
            continue
        bracketed = m.group("at").strip().lower() != "at"
        spelled_dot = _DOT_SPELLED_RE.search(m.group("domain")) is not None
        provider = len(labels) == 2 and labels[0] in MAIL_PROVIDERS
        if not (bracketed or spelled_dot or provider):
            continue
        email = f"{m.group('local')}@{'.'.join(labels)}"
        if not allow.email_ok(email):
            yield email


def scan_text(text: str, where: str, allow: Allowlist, binary: bool = False) -> list[Finding]:
    """`binary`: the text is printable runs pulled from a binary file, where random bytes make an email-shaped
    run about once per 30 MB. There an email must end in a mail TLD written in one case: none in 300 MB of noise.
    """
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for m in VIN_RE.finditer(line):
            token = m.group(1)
            if _looks_like_vin(token) and not allow.vin_ok(token):
                findings.append(Finding(where, lineno, "full VIN", mask_vin(token)))
        for token in split_vins(line):
            if not allow.vin_ok(token):
                findings.append(Finding(where, lineno, "full VIN (split)", mask_vin(token)))
        for m in EMAIL_RE.finditer(line):
            email = m.group(1)
            tld = email.rsplit(".", 1)[-1]
            if binary and (tld.lower() not in MAIL_TLDS or not (tld.islower() or tld.isupper())):
                continue
            if not allow.email_ok(email):
                findings.append(Finding(where, lineno, "email address", mask_email(email)))
        for email in spelled_emails(line, allow):
            findings.append(Finding(where, lineno, "email address (spelled out)", mask_email(email)))
        for m in LATLONG_PAIR_RE.finditer(line):
            a, places_a, sep, b, places_b = m.groups()
            if min(len(places_a), len(places_b)) == 4 and not _HAND_WRITTEN_SEP_RE.fullmatch(sep):
                continue
            if _is_coordinate_pair(a, b):
                shown = f"{float(a):.0f}, {float(b):.0f} (rounded)"
                findings.append(Finding(where, lineno, "lat/long pair", shown))
                break  # one per line
        if LATLONG_KEY_RE.search(line):
            findings.append(Finding(where, lineno, "labelled coordinate", "lat/long value"))
    return findings


def _decode(data: bytes) -> str | None:
    head = data[:8192]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:  # anywhere: a NUL after the first 8 KB still makes UTF-8 decoding split tokens
        # UTF-16 without a BOM: every other byte is NUL in ASCII text.
        if head[1::2].count(0) > len(head) // 4:
            return data.decode("utf-16-le", errors="replace")
        if head[0::2].count(0) > len(head) // 4:
            return data.decode("utf-16-be", errors="replace")
        return None  # binary
    return data.decode("utf-8", errors="replace")


def binary_text(data: bytes) -> str:
    """The printable runs of a binary file, one per line: ASCII first, then UTF-16LE."""
    runs = [m.group().decode("ascii") for m in ASCII_RUN_RE.finditer(data)]
    runs += [m.group().decode("utf-16-le") for m in UTF16_RUN_RE.finditer(data)]
    return "\n".join(runs)


def _tiff_has_gps(data: bytes, base: int) -> bool:
    """True if the TIFF block at `base` has a GPS IFD with a non-zero latitude or longitude."""
    order = "<" if data[base : base + 2] == b"II" else ">"

    def u16(at: int) -> int:
        return struct.unpack_from(order + "H", data, base + at)[0]

    def u32(at: int) -> int:
        return struct.unpack_from(order + "I", data, base + at)[0]

    def entries(ifd: int) -> Iterator[tuple[int, int, int, int]]:
        """(tag, type, count, offset of the value field) for each entry, offsets relative to the block."""
        count = u16(ifd)
        if count > 1000:
            return
        for i in range(count):
            at = ifd + 2 + 12 * i
            yield u16(at), u16(at + 2), u32(at + 4), at + 8

    try:
        gps_ifd = next((u32(field) for tag, _t, _c, field in entries(u32(4)) if tag == 0x8825), None)
        if gps_ifd is None:
            return False
        for tag, typ, count, field in entries(gps_ifd):
            if tag in (0x0002, 0x0004) and typ in (5, 10) and 0 < count <= 8:  # (S)RATIONAL lat, long
                values = u32(field)
                nums = [u32(values + 8 * i) for i in range(count)]
                if any(nums):
                    return True
    except (struct.error, IndexError):
        return False
    return False


def exif_gps(data: bytes) -> bool:
    """A GPS position in any TIFF block: EXIF in JPEG, PNG eXIf, HEIC and WebP, or a bare TIFF file."""
    for mark in TIFF_MARKS:
        start = 0
        for _ in range(MAX_TIFF_BLOCKS):
            at = data.find(mark, start)
            if at < 0:
                break
            if _tiff_has_gps(data, at):
                return True
            start = at + 1
    return False


def scan_blob(data: bytes, where: str, allow: Allowlist) -> list[Finding]:
    findings: list[Finding] = []
    if exif_gps(data):
        findings.append(Finding(where, 1, "EXIF GPS position", "values hidden"))
    text = _decode(data)
    if text is None:
        findings.extend(scan_text(binary_text(data), f"{where} (binary)", allow, binary=True))
    else:
        findings.extend(scan_text(text, where, allow))
    return findings


def _is_git_repo(root: Path) -> bool:
    return (root / ".git").exists()


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], input=stdin, capture_output=True, check=True).stdout


def working_tree_files(root: Path) -> Iterator[Path]:
    if _is_git_repo(root):
        out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
        for rel in sorted(set(filter(None, os.fsdecode(out).split("\0")))):
            path = root / rel
            if path.is_file():
                yield path
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            yield Path(dirpath) / name


def history_blobs(root: Path) -> Iterator[tuple[str, bytes]]:
    """Every blob reachable from any ref, once each, with one path it was seen at."""
    out = os.fsdecode(_git(root, "rev-list", "--objects", "--all"))
    paths: dict[str, str] = {}
    for line in out.splitlines():
        sha, _, path = line.partition(" ")
        if path and sha not in paths:
            paths[sha] = path
    if not paths:
        return
    checks = _git(root, "cat-file", "--batch-check", stdin="\n".join(paths).encode() + b"\n").decode()
    blobs = [ln.split()[0] for ln in checks.splitlines() if ln.split()[1:2] == ["blob"]]
    if not blobs:
        return
    raw = _git(root, "cat-file", "--batch", stdin="\n".join(blobs).encode() + b"\n")
    pos = 0
    while pos < len(raw):
        header_end = raw.index(b"\n", pos)
        sha, _type, size = raw[pos:header_end].decode().split()
        start = header_end + 1
        end = start + int(size)
        yield f"{paths[sha]}@{sha[:10]}", raw[start:end]
        pos = end + 1


def history_metadata(root: Path) -> Iterator[tuple[str, bytes]]:
    """What a push publishes besides file contents: commit authors, committers and messages, tag messages, and
    every path that ever existed."""
    if not _git(root, "rev-list", "--all", "--max-count=1").strip():
        return
    log = _git(root, "log", "--all", "--format=commit %h%n%an <%ae>%n%cn <%ce>%n%B")
    yield "commit metadata", log
    tags = _git(
        root, "for-each-ref", "refs/tags", "--format=%(refname:short)%0a%(taggername) %(taggeremail)%0a%(contents)"
    )
    if tags.strip():
        yield "tag metadata", tags
    paths = sorted(
        {ln.partition(" ")[2] for ln in os.fsdecode(_git(root, "rev-list", "--objects", "--all")).splitlines()}
    )
    yield "paths in history", "\n".join(p for p in paths if p).encode()


def run(root: Path, history: bool, allow: Allowlist) -> tuple[int, list[Finding]]:
    findings: list[Finding] = []
    count = 0
    sources: Iterable[tuple[str, bytes]]
    if history:
        sources = itertools.chain(history_metadata(root), history_blobs(root))
    else:
        files = list(working_tree_files(root))
        rels = [p.relative_to(root).as_posix() for p in files]
        names = ("file paths", "\n".join(rels).encode())
        sources = itertools.chain([names], zip(rels, (p.read_bytes() for p in files), strict=True))
    for where, data in sources:
        count += 1
        findings.extend(scan_blob(data, where, allow))
    return count, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo or folder to scan (default: cwd)")
    parser.add_argument("--history", action="store_true", help="scan every blob in git history")
    parser.add_argument("--allowlist", type=Path, help=f"allow-list TOML (default: <root>/{ALLOWLIST_PATH})")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    allow = Allowlist.load(args.allowlist or root / ALLOWLIST_PATH)
    count, findings = run(root, args.history, allow)
    scope = "history blobs" if args.history else "files"
    for f in findings:
        print(f)
    if findings:
        print(f"personal-data check: FAIL, {len(findings)} finding(s) in {count} {scope}.")
        print(
            "Fix: remove the value, mask a VIN to its last 6 characters, or add a fake VIN "
            f"or a non-personal email pattern to {ALLOWLIST_PATH}."
        )
        return 1
    print(f"personal-data check: OK, {count} {scope} scanned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
