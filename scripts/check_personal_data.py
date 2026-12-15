#!/usr/bin/env python3
"""Personal-data check: fail on a full VIN, a personal email address, a lat/long pair or an EXIF GPS position.

Runs on the working tree by default (tracked files plus untracked files that are not ignored).
`--history` scans every blob in every commit instead; run it before the first public push.

Binary files are scanned too: their printable runs (ASCII and UTF-16) as text, and any TIFF block (the EXIF in
a JPEG, PNG, HEIC or TIFF) for a GPS position.

Findings are printed masked (VIN: last 6 only) so the CI log never repeats the data.
A regex check is not proof: a person still reads the first public diff.

Optional local block list (`personal-data-blocklist.local.toml` at the repo root, gitignored): words that name
this owner's own things, such as their cars, which cannot be listed in a public repo without publishing them.
When the file exists its terms are checked too, in the tree and with --history; when it does not, that part is
skipped. CI has no list. Findings never print the term. Terms and text are compared after Unicode NFKC and case
folding, so a full-width or compatibility look-alike of a term is caught too.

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
import threading
import tomllib
import unicodedata
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

ALLOWLIST_PATH = "scripts/personal-data-allowlist.toml"
BLOCKLIST_PATH = "personal-data-blocklist.local.toml"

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
# Also file names and code: pkg@1.2.3.tar.gz, a@b.yaml, user@host.local, numpy's w@x.shape.
NOT_EMAIL_TLDS = set(
    "png jpg jpeg gif svg webp heic py md txt json csv lock yaml yml toml ini cfg ts tsx js jsx mjs sh rs go rb "
    "html htm xml zip gz tgz tar whl local lan internal localdomain shape dtype size ndim".split()
)

SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache", "build", "dist", "node_modules"}

# VIN alphabet: digits and letters except I, O, Q. 17 characters, not part of a longer token.
VIN_RE = re.compile(r"(?<![A-Za-z0-9])([A-HJ-NPR-Za-hj-npr-z0-9]{17})(?![A-Za-z0-9])")
EMAIL_RE = re.compile(r"(?<![\w.+-])([\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})")
# Two decimals with 4 to 8 places each (about 10 m to 1 mm), in either order (GeoJSON and KML put longitude
# first). More than 8 places is float noise, not a coordinate. Tolerance, to keep OBD logs quiet:
# - 5 to 8 places: any comma, semicolon or whitespace between them.
# - 4 places: only "comma or semicolon, then a space", the way people write a pair by hand. A bare comma or
#   whitespace between two 4-place floats is how OBD CSVs and tables print sensor columns, so it passes,
#   except as a bracketed GeoJSON position ([lng,lat] with nothing else before the comma).
_COORD = r"(-?\d{1,3}\.(\d{4,8}))(?!\d)"
# A lookahead, so a skipped 4-place pair does not hide the next pair on the line. No ":" before the first
# number, so the seconds of a timestamp (10:00:01.123456) do not pair with the next column.
LATLONG_PAIR_RE = re.compile(r"(?<![\d.:-])(?=" + _COORD + r"(\s*[,;]\s*|\s+)" + _COORD + r"(?!\.\d))")
_HAND_WRITTEN_SEP_RE = re.compile(r"\s*[,;]\s+")
# In a row of 3+ decimals of 4+ places each (a table of sensor values or a list of floats), a pair counts
# only when both values are 10 or more, unless a line of the file names latitude and longitude (a CSV header).
_DECIMAL_ROW_RE = re.compile(r"(?<![\w.:-])-?\d+\.\d{4,}(?:(?:\s*[,;]\s*|\s+)-?\d+\.\d{4,}){2,}(?![\w.])")
_HEADER_LINE_RE = re.compile(r"""[\w ."'-]*(?:[,;\t][\w ."'-]*)+""")
GEO_CONTEXT_RE = re.compile(r"(?i)(?<![a-z])(?:lat|latitude)(?![a-z]).*(?<![a-z])(?:lng|lon|longitude)(?![a-z])")
# Hemisphere letters after each value: decimal degrees (with or without a degree sign), degrees and decimal
# minutes, or degrees-minutes-seconds with prime marks or exiftool's "deg".
_HEMI = (
    r"\d{1,3}(?:\.\d{3,}\s*°?|\s*(?:°|deg\b|\s)\s*\d{1,2}(?:\.\d+)?\s*['′]?"
    r"""(?:\s*\d{1,2}(?:\.\d+)?\s*["″]?)?)\s*"""
)
HEMISPHERE_PAIR_RE = re.compile(r"(?<![\w.])" + _HEMI + r"[NS](?:\s*[,;/]\s*|\s+)" + _HEMI + r"[EW](?![A-Za-z])")
# A lat, lng, lon, latitude or longitude key (also gps_lat, lat_deg) followed by a decimal with 3+ places.
# XMP writes GPSLatitude as degrees, a comma and decimal minutes plus N, S, E or W, as an attribute or element.
LATLONG_KEY_RE = re.compile(
    r"""(?i)(?<![a-z])(?:gps)?(lat|lng|lon|latitude|longitude)(?:(?![a-z])\w*["']?\s*[:=>]\s*["']?|\s+)"""
    r"""-?\d{1,3}(?:\.\d{3,}|,\d{1,2}(?:\.\d+)?[NSEW])"""
)
# Emails spelled out to dodge scrapers: the words "at" and "dot", or [at], (at), {at}, <at> and the same for dot.
# Prose says "at" and "dot" all the time, so a plain " at " needs a spelled-out dot or a personal mail provider,
# the last label must be a mail TLD, and the first domain word cannot be an article ("look at the dot com era").
_AT_BRACKETED = r"\s*[\[({<]\s*at\s*[\])}>]\s*"
_DOT_SPELLED = r"(?:\s*[\[({<]\s*(?:dot|\.)\s*[\])}>]\s*|\s+dot\s+)"
_DOT_ANY = r"(?:" + _DOT_SPELLED + r"|\s*\.\s*)"
SPELLED_EMAIL_RE = re.compile(
    r"(?i)(?<![\w.+-])(?P<local>[\w+-]+(?:\.[\w+-]+)*)(?P<at>" + _AT_BRACKETED + r"|\s+at\s+|\s*@\s*)"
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
# With a plain " at ", prose puts a verb, pronoun or noun before it ("I work at Google dot com", "look at
# gmail.com"). A word from this list before " at " is prose, not a mailbox.
PROSE_BEFORE_AT = set(
    "look looks looking looked work works working worked stay stays staying stayed talk talks talking talked "
    "wait waits waiting waited meet meets meeting met live lives living lived start starts starting started "
    "stop stops stopped arrive arrives arrived point points pointed aim aimed hit hits check checks checked "
    "find finds found see sees saw seen sign signed log logged run runs running ran hosted served stored "
    "located available value values index offset address docs page site online it is are was were be been "
    "me us him her them you we they i up in out here there laugh laughed good bad best "
    "great well".split()
)
# Printable runs in a binary file, read as text. 6+ characters keeps random bytes quiet.
ASCII_RUN_RE = re.compile(rb"[\x20-\x7e\t]{6,}")
UTF16_RUN_RE = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
UTF16BE_RUN_RE = re.compile(rb"(?:\x00[\x20-\x7e]){6,}")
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
        # A file extension ends an image or package name (logo@2x.png), unless what is left is still an
        # address, as in a file named after one.
        while low.rsplit(".", 1)[-1] in NOT_EMAIL_TLDS:
            low = low.rsplit(".", 1)[0]
            rest = low.rpartition("@")[2]
            if "." not in rest or rest.rsplit(".", 1)[-1] not in MAIL_TLDS:
                return True
        return any(fnmatch.fnmatch(low, pat.lower()) for pat in self.emails)


class BlocklistError(ValueError):
    """The block list can't be used as written. The message names the file and the fix, never a term."""


def _string_list(data: dict, key: str, shown: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        msg = f'`{key}` must be a list of strings. Fix: write it as {key} = ["...", "..."].'
        raise BlocklistError(f"{shown}: {msg}")
    return value


INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u180e\u200b\u200c\u200d\u2060\ufeff"))  # soft hyphen, zero-width


def fold(text: str) -> str:
    """Text as block-list terms are compared: soft hyphens and zero-width characters dropped, Unicode NFKC
    (full-width and other compatibility look-alikes become the plain letters), then case folded. Confusables from
    other scripts (a Cyrillic "о" for a Latin "o") are not folded."""
    return unicodedata.normalize("NFKC", text.translate(INVISIBLE)).casefold()


_MARK = 0xF0000  # private-use code points stand in for "term N" while masking, so no term matches inside one


def _toml_line(e: Exception) -> str:
    """ "line N" of a TOML error, never its message: tomllib quotes keys and table names, which may be terms."""
    n = getattr(e, "lineno", None)
    if n is None:
        m = re.search(r"\bline (\d+)", str(e))
        n = m.group(1) if m else None
    return f"line {n}" if n else "position unknown"


@dataclass(frozen=True)
class Blocklist:
    """Local terms that must not appear anywhere (case and Unicode look-alikes ignored, see `fold`), and longer
    phrases that may hold one, such as a cited source's URL. Empty when the file is missing. `source` is the file as
    findings name it; `warnings` are problems that don't stop the check (a repeated term), printed by number."""

    terms: tuple[str, ...] = ()
    allow: tuple[str, ...] = ()
    source: str = BLOCKLIST_PATH
    warnings: tuple[str, ...] = ()

    @classmethod
    def load(cls, path: Path | None, shown: str = BLOCKLIST_PATH) -> Blocklist:
        if path is None or not path.is_file():
            return cls(source=shown)
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise BlocklistError(
                f"{shown}: not valid TOML ({_toml_line(e)}). Fix: see the example in CONTRIBUTING.md."
            ) from None
        except UnicodeDecodeError:
            raise BlocklistError(f"{shown}: not UTF-8 text. Fix: save it as UTF-8.") from None
        raw = _string_list(data, "terms", shown)
        said = cls(tuple(fold(t) for t in raw if fold(t).strip())).mask(shown)  # a path can hold a term too
        for i, t in enumerate(raw, start=1):
            if not fold(t).strip():
                raise BlocklistError(
                    f"{said}: term {i} is empty or only spaces, so it would match everything or nothing. "
                    "Fix: remove it or write the word."
                )
        terms = tuple(fold(t) for t in raw)
        first: dict[str, int] = {}
        warnings = []
        for i, t in enumerate(terms, start=1):
            if t in first:
                warnings.append(f"{shown}: term {i} repeats term {first[t]}. Fix: drop the copy.")
            first.setdefault(t, i)
        allow = [fold(a) for a in _string_list(data, "allow", said) if a.strip()]
        for i, phrase in enumerate(allow, start=1):
            rest = phrase
            for term in terms:
                rest = rest.replace(term, "")
            if any(phrase in term for term in terms) or not any(c.isalnum() for c in rest):
                raise BlocklistError(
                    f"{said}: allow entry {i} covers a whole term, so it would switch that term off. "
                    "Fix: allow only a longer phrase that holds the term, such as a cited URL, or drop the entry."
                )
        return cls(terms, tuple(sorted(allow, key=len, reverse=True)), shown, tuple(warnings))

    def hits(self, line: str) -> list[int]:
        """1-based numbers of the terms found in `line`, after removing the allowed phrases."""
        if not self.terms:
            return []
        low = fold(line)
        for phrase in self.allow:
            low = low.replace(phrase, " ")
        return [i for i, term in enumerate(self.terms, start=1) if term in low]

    def mask(self, text: str) -> str:
        """`text` with every term, allowed or not, replaced by "term N" (its first number), for anything printed.
        One pass, longest term first, so a term never matches inside another's "term N". A term written as a
        look-alike prints from the folded text, so it is masked too."""
        terms = [t for t in self.terms if t]
        if not terms:
            return text
        num: dict[str, int] = {}
        for i, t in enumerate(self.terms, start=1):
            num.setdefault(t, i)
        rx = re.compile("|".join(re.escape(t) for t in sorted(num, key=len, reverse=True) if t), re.IGNORECASE)

        def mark(m: re.Match) -> str:
            return chr(_MARK + num.get(fold(m.group(0)), num.get(m.group(0).lower(), 1)))

        text = rx.sub(mark, text)
        if any(t in fold(text) for t in terms):
            text = rx.sub(mark, fold(text))
        return re.sub(f"[{chr(_MARK + 1)}-{chr(_MARK + 0xFFFD)}]", lambda m: f"term {ord(m.group(0)) - _MARK}", text)


def _looks_like_vin(token: str) -> bool:
    has_digit = any(c.isdigit() for c in token)
    has_alpha = any(c.isalpha() for c in token)
    if not (has_digit and has_alpha):
        return False
    # Masked examples keep only the last 6: XXXXXXXXXXX123456.
    return token[:11].upper() != "X" * 11


def _is_hex(token: str) -> bool:
    """Short shas and CAN frames: a real VIN nearly always has a letter past F."""
    return all(c in "0123456789abcdefABCDEF" for c in token)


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
                and not _is_hex(token)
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
        at = m.group("at").strip().lower()
        spelled_dot = _DOT_SPELLED_RE.search(m.group("domain")) is not None
        if at == "@":  # a literal @ with only literal dots is a plain email, found by EMAIL_RE
            if not spelled_dot:
                continue
        elif at == "at":
            if m.group("local").lower() in PROSE_BEFORE_AT:
                continue
            provider = len(labels) == 2 and labels[0] in MAIL_PROVIDERS
            if not (spelled_dot or provider):
                continue
        email = f"{m.group('local')}@{'.'.join(labels)}"
        if not allow.email_ok(email):
            yield email


def scan_text(
    text: str, where: str, allow: Allowlist, binary: bool = False, block: Blocklist | None = None
) -> list[Finding]:
    """`binary`: the text is printable runs pulled from a binary file, where random bytes make an email-shaped
    run about once per 30 MB. There an email's domain must be all lowercase and end in a mail TLD: none in 600 MB
    of noise.
    """
    findings: list[Finding] = []
    geo_context = any(
        GEO_CONTEXT_RE.search(ln) and _HEADER_LINE_RE.fullmatch(ln.strip()) for ln in text.splitlines()[:50]
    )
    for lineno, line in enumerate(text.splitlines(), start=1):
        for n in block.hits(line) if block else ():
            findings.append(Finding(where, lineno, "blocked term", f"term {n} of {block.mask(block.source)}"))
        for m in VIN_RE.finditer(line):
            token = m.group(1)
            if _looks_like_vin(token) and not (token.islower() and _is_hex(token)) and not allow.vin_ok(token):
                findings.append(Finding(where, lineno, "full VIN", mask_vin(token)))
        for token in split_vins(line):
            if not allow.vin_ok(token):
                findings.append(Finding(where, lineno, "full VIN (split)", mask_vin(token)))
        for m in EMAIL_RE.finditer(line):
            email = m.group(1)
            if line[m.end() : m.end() + 1] == "(":
                continue  # a method call, as in q@k.transpose(0, 1)
            domain = email.rpartition("@")[2]
            if binary and (domain.rsplit(".", 1)[-1] not in MAIL_TLDS or not domain.islower()):
                continue
            if not allow.email_ok(email):
                findings.append(Finding(where, lineno, "email address", mask_email(email)))
        for email in spelled_emails(line, allow):
            findings.append(Finding(where, lineno, "email address (spelled out)", mask_email(email)))
        rows = [] if geo_context else [r.span() for r in _DECIMAL_ROW_RE.finditer(line)]
        for m in LATLONG_PAIR_RE.finditer(line):
            a, places_a, sep, b, places_b = m.groups()
            if any(lo <= m.start() < hi for lo, hi in rows) and min(abs(float(a)), abs(float(b))) < 10:
                continue
            bracketed = line[m.start() - 1 : m.start()] == "[" and line[m.end(4) : m.end(4) + 1] in ("]", ",")
            short = min(len(places_a), len(places_b)) == 4
            if short and not (_HAND_WRITTEN_SEP_RE.fullmatch(sep) or bracketed):
                continue
            if _is_coordinate_pair(a, b):
                shown = f"{float(a):.0f}, {float(b):.0f} (rounded)"
                findings.append(Finding(where, lineno, "lat/long pair", shown))
                break  # one per line
        if HEMISPHERE_PAIR_RE.search(line):
            findings.append(Finding(where, lineno, "lat/long pair (N/S, E/W)", "values hidden"))
        if LATLONG_KEY_RE.search(line):
            findings.append(Finding(where, lineno, "labelled coordinate", "lat/long value"))
    return findings


def _decode(data: bytes) -> str | None:
    head = data[:8192]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:  # anywhere: a NUL after the first 8 KB still makes UTF-8 decoding split tokens
        # UTF-16 without a BOM: nearly every other byte is NUL and the rest are not. A database or other
        # zero-padded binary has NULs on both sides, so it goes to the binary scan, which reads UTF-16 runs too.
        for nuls, chars, codec in ((head[1::2], head[0::2], "utf-16-le"), (head[0::2], head[1::2], "utf-16-be")):
            if nuls.count(0) >= len(nuls) * 0.9 and chars.count(0) <= len(chars) * 0.05:
                return data.decode(codec, errors="replace")
        return None  # binary
    return data.decode("utf-8", errors="replace")


def binary_text(data: bytes) -> str:
    """The printable runs of a binary file, one per line: ASCII first, then UTF-16LE and UTF-16BE."""
    runs = [m.group().decode("ascii") for m in ASCII_RUN_RE.finditer(data)]
    runs += [m.group().decode("utf-16-le") for m in UTF16_RUN_RE.finditer(data)]
    runs += [m.group().decode("utf-16-be") for m in UTF16BE_RUN_RE.finditer(data)]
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


def scan_blob(data: bytes, where: str, allow: Allowlist, block: Blocklist | None = None) -> list[Finding]:
    findings: list[Finding] = []
    if exif_gps(data):
        findings.append(Finding(where, 1, "EXIF GPS position", "values hidden"))
    text = _decode(data)
    if text is None:
        findings.extend(scan_text(binary_text(data), f"{where} (binary)", allow, binary=True, block=block))
    else:
        findings.extend(scan_text(text, where, allow, block=block))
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


def _history_objects(root: Path) -> list[tuple[str, str]]:
    """(sha, path) for every object reachable from any ref; path is empty for commits and root trees."""
    out = os.fsdecode(_git(root, "rev-list", "--objects", "--all"))
    return [(sha, path) for sha, _, path in (ln.partition(" ") for ln in out.splitlines())]


def history_blobs(root: Path, objects: list[tuple[str, str]]) -> Iterator[tuple[str, bytes]]:
    """Every blob reachable from any ref, once each, with one path it was seen at. Streamed: one blob in memory
    at a time."""
    paths: dict[str, str] = {}
    for sha, path in objects:
        if path and sha not in paths:
            paths[sha] = path
    if not paths:
        return
    checks = _git(root, "cat-file", "--batch-check", stdin="\n".join(paths).encode() + b"\n").decode()
    blobs = [ln.split()[0] for ln in checks.splitlines() if ln.split()[1:2] == ["blob"]]
    if not blobs:
        return
    proc = subprocess.Popen(
        ["git", "-C", str(root), "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    assert proc.stdin is not None and proc.stdout is not None

    def feed() -> None:
        assert proc.stdin is not None
        try:
            proc.stdin.write("\n".join(blobs).encode() + b"\n")
        finally:
            proc.stdin.close()

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        for _ in blobs:
            sha, _type, size = proc.stdout.readline().decode().split()
            data = proc.stdout.read(int(size))
            proc.stdout.read(1)  # the newline after each object
            yield f"{paths[sha]}@{sha[:10]}", data
    finally:
        proc.stdout.close()
        writer.join()
        if proc.wait() != 0:
            raise subprocess.CalledProcessError(proc.returncode, "git cat-file --batch")


def history_metadata(root: Path, objects: list[tuple[str, str]]) -> Iterator[tuple[str, bytes]]:
    """What a push publishes besides file contents: commit authors, committers and messages, tag messages,
    branch and tag names, and every path that ever existed."""
    if not objects:
        return
    log = _git(root, "log", "--all", "--format=commit %h%n%an <%ae>%n%cn <%ce>%n%B")
    yield "commit metadata", log
    tags = _git(
        root, "for-each-ref", "refs/tags", "--format=%(refname:short)%0a%(taggername) %(taggeremail)%0a%(contents)"
    )
    if tags.strip():
        yield "tag metadata", tags
    yield "ref names", _git(root, "for-each-ref", "--format=%(refname)")
    # rev-list names each object once, so a file whose contents also sit at another path (an empty file, a
    # copy) needs the log's file lists too.
    names = _git(root, "log", "--all", "--format=", "--name-only", "--no-renames", "-m", "-z")
    paths = {p for _, p in objects} | set(os.fsdecode(names).replace("\n", "\0").split("\0"))
    yield "paths in history", "\n".join(sorted(p for p in paths if p)).encode()


def run(root: Path, history: bool, allow: Allowlist, block: Blocklist | None = None) -> tuple[int, list[Finding]]:
    findings: list[Finding] = []
    count = 0
    sources: Iterable[tuple[str, bytes]]
    if history:
        objects = _history_objects(root)
        sources = itertools.chain(history_metadata(root, objects), history_blobs(root, objects))
    else:
        files = [p for p in working_tree_files(root) if p != root / BLOCKLIST_PATH]
        rels = [p.relative_to(root).as_posix() for p in files]
        names = ("file paths", "\n".join(rels).encode())
        sources = itertools.chain([names], zip(rels, (p.read_bytes() for p in files), strict=True))
    for where, data in sources:
        count += 1
        findings.extend(scan_blob(data, where, allow, block))
    return count, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo or folder to scan (default: cwd)")
    parser.add_argument("--history", action="store_true", help="scan every blob in git history")
    parser.add_argument("--allowlist", type=Path, help=f"allow-list TOML (default: <root>/{ALLOWLIST_PATH})")
    parser.add_argument(
        "--blocklist", type=Path, help=f"local block list TOML (default: <root>/{BLOCKLIST_PATH}, skipped if absent)"
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    allow = Allowlist.load(args.allowlist or root / ALLOWLIST_PATH)
    if args.blocklist is not None and not args.blocklist.is_file():
        print(f"personal-data check: no block list at {args.blocklist}. Fix the --blocklist path or drop the flag.")
        return 2
    try:
        if args.blocklist is not None:
            block = Blocklist.load(args.blocklist, str(args.blocklist))
        else:
            block = Blocklist.load(root / BLOCKLIST_PATH)
    except BlocklistError as e:
        print(f"personal-data check: {e}")
        return 2
    for w in block.warnings:
        print(f"personal-data check: warning: {block.mask(w)}")
    count, findings = run(root, args.history, allow, block)
    scope = "history blobs" if args.history else "files"
    for f in findings:
        # a path, commit or found value can hold a term too; the fixed words ("blocked term N") are never masked
        shown = f.shown if f.kind == "blocked term" else block.mask(f.shown)
        print(f"{block.mask(f.where)}:{f.line}: {f.kind}: {shown}")
    if findings:
        print(f"personal-data check: FAIL, {len(findings)} finding(s) in {count} {scope}.")
        print(
            "Fix: remove the value, mask a VIN to its last 6 characters, or add a fake VIN "
            f"or a non-personal email pattern to {ALLOWLIST_PATH}. For a blocked term, reword it, or add the "
            f"longer phrase that holds it (a cited source) to `allow` in {block.mask(block.source)}."
        )
        return 1
    print(f"personal-data check: OK, {count} {scope} scanned.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
