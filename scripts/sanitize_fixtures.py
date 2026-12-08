#!/usr/bin/env python3
"""Sanitize ported test fixtures: swap every VIN for a fake one before it enters the repo.

    python scripts/sanitize_fixtures.py <file or folder> ...          # rewrite in place, add fakes to the allow-list
    python scripts/sanitize_fixtures.py --check <file or folder> ...   # change nothing; exit 1 if anything would change

Rules (the same real VIN always gets the same fake, so cross-file tests still line up):
- A full VIN becomes `<WMI>FAKE0<check digit><model year>0<last 6>`: the maker code (first 3), the model-year
  character and the last 6 stay (the last 6 is what autodiag shows anyway); the rest is the fixed text FAKE0 and 0,
  and the check digit is recomputed so the fake is a valid VIN. Two different VINs that would get the same fake get
  a different 11th character. Each fake is added to `vins` in scripts/personal-data-allowlist.toml.
- A masked VIN (17 characters with `*` in it) keeps only its maker code and its last 6, when those are shown:
  `1FTFW1EF2EF******` becomes `1FT**************`, `***FW1EF2EF123456` becomes `***********123456`.
- A VIN already on the allow-list is left alone, so running it twice changes nothing the second time.

It only finds VINs. Locations, names and emails are for scripts/check_personal_data.py and a person reading the
diff. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_personal_data import ALLOWLIST_PATH, VIN_RE, Allowlist, _looks_like_vin  # noqa: E402

VIN_CHARS = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
# ISO 3779 / 49 CFR 565.15: transliteration values and position weights for the check digit (position 9).
_VALUES = {
    **{str(d): d for d in range(10)},
    **dict(zip("ABCDEFGH", range(1, 9), strict=True)),
    **dict(zip("JKLMN", range(1, 6), strict=True)),
    "P": 7,
    "R": 9,
    **dict(zip("STUVWXYZ", range(2, 10), strict=True)),
}
_WEIGHTS = (8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2)
FAKE_VDS = "FAKE0"
PLANTS = "0123456789ABCDEFGHJKLMNPRSTUVWXYZ"
MASKED_RE = re.compile(r"(?<![A-Za-z0-9*])([A-HJ-NPR-Za-hj-npr-z0-9*]{17})(?![A-Za-z0-9*])")


def check_digit(vin: str) -> str:
    total = sum(_VALUES[c] * w for c, w in zip(vin.upper(), _WEIGHTS, strict=True))
    r = total % 11
    return "X" if r == 10 else str(r)


def valid(vin: str) -> bool:
    v = vin.upper()
    return len(v) == 17 and all(c in VIN_CHARS for c in v) and v[8] == check_digit(v)


class Sanitizer:
    def __init__(self, allow: Allowlist) -> None:
        self.allow = allow
        self.fakes: dict[str, str] = {}  # real (upper) -> fake
        self.taken: set[str] = set(allow.vins)

    def fake(self, real: str) -> str:
        r = real.upper()
        if r in self.fakes:
            return self.fakes[r]
        for plant in PLANTS:
            body = r[:3] + FAKE_VDS + "0" + r[9] + plant + r[11:]
            f = body[:8] + check_digit(body) + body[9:]
            if f not in self.taken:
                break
        else:  # 33 VINs that share maker, year and last 6: not something a fixture set has
            raise SystemExit(f"too many VINs ending {r[-6:]}; sanitize them by hand")
        self.fakes[r] = f
        self.taken.add(f)
        return f

    def full(self, m: re.Match) -> str:
        token = m.group(1)
        if not _looks_like_vin(token) or self.allow.vin_ok(token) or token.upper() in self.taken:
            return token
        return self.fake(token)

    @staticmethod
    def masked(m: re.Match) -> str:
        token = m.group(1)
        if "*" not in token or token.count("*") == 17:
            return token
        wmi = token[:3] if "*" not in token[:3] else "***"
        tail = token[-6:] if "*" not in token[-6:] else "******"
        return wmi + "*" * 8 + tail

    def text(self, s: str) -> str:
        return MASKED_RE.sub(self.masked, VIN_RE.sub(self.full, s))


def files(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in paths:
        if p.is_dir():
            out += sorted(q for q in p.rglob("*") if q.is_file() and "__pycache__" not in q.parts)
        elif p.is_file():
            out.append(p)
        else:
            raise SystemExit(f"{p}: no such file or folder")
    return out


def add_to_allowlist(path: Path, fakes: list[str]) -> None:
    text = path.read_text(encoding="utf-8")
    m = re.search(r"^vins = \[(.*?)\]", text, re.S | re.M)
    if m is None:
        raise SystemExit(f"{path}: no `vins = [...]` list to add to")
    have = re.findall(r'"([^"]+)"', m.group(1))
    new = sorted(set(have) | set(fakes))
    body = "vins = [\n" + "".join(f'  "{v}",\n' for v in new) + "]" if new else "vins = []"
    path.write_text(text[: m.start()] + body + text[m.end() :], encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--check", action="store_true", help="change nothing; exit 1 if a file would change")
    ap.add_argument("--allowlist", type=Path, default=Path(ALLOWLIST_PATH))
    args = ap.parse_args(argv)
    s = Sanitizer(Allowlist.load(args.allowlist))
    changed = []
    for f in files(args.paths):
        try:
            before = f.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary: photos and the like carry no VIN text
        after = s.text(before)
        if after != before:
            changed.append(f)
            if not args.check:
                f.write_text(after, encoding="utf-8")
    for f in changed:
        print(("would change " if args.check else "changed ") + str(f))
    if s.fakes and not args.check:
        add_to_allowlist(args.allowlist, list(s.fakes.values()))
        print(f"{len(s.fakes)} fake VIN(s) in {args.allowlist}")
    return 1 if (args.check and changed) else 0


if __name__ == "__main__":
    sys.exit(main())
