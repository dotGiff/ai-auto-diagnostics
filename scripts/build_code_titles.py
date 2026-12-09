"""Rebuild src/autodiag/data/code_titles.tsv: the English title of every generic (SAE J2012) trouble code, from OBDex.

OBDex (https://github.com/foerbsnavi/OBDex) publishes its data under CC0-1.0 (LICENSE-DATA); see NOTICE. Only each
code and its English title are kept: no descriptions, causes or repair text. Maker-specific codes (P1, P30-P33,
B1/B2, C1/C2, U1/U2) are left out, as `autodiag` never looks those up.

  python scripts/build_code_titles.py            # fetch the pinned commit and rewrite the file
  python scripts/build_code_titles.py --check    # fetch and fail if the file differs

To move to a newer OBDex, change PIN (a full commit SHA), run it, read the diff, and update NOTICE.
Standard library only. Each file is parsed line by line, and anything this parser doesn't expect stops the build.
"""

from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from pathlib import Path

PIN = "9ba1ffa095f3140d9e21b985b322ddea3134bb60"  # OBDex main, 2026-11-07
RAW = f"https://raw.githubusercontent.com/foerbsnavi/OBDex/{PIN}/"
FILES = [f"data/generic/{f}_enriched.yaml" for f in ("P0xxx", "P2xxx", "P3xxx", "B0xxx", "C0xxx", "U0xxx", "U3xxx")]
OUT = Path(__file__).resolve().parents[1] / "src" / "autodiag" / "data" / "code_titles.tsv"
HEADER = f"# Generic OBD-II code titles (SAE J2012), from OBDex commit {PIN}, CC0-1.0. See NOTICE.\n"

CODE = re.compile(r"- code: ([PCBU][0-9A-F]{4})")
EN = re.compile(r"    en: (.+)")
GENERIC = re.compile(r"P[02][0-9A-F]{3}|P3[4-9][0-9A-F]{2}|[BCU][03][0-9A-F]{3}")  # as autodiag.code_titles


def fetch(path: str) -> str:
    with urllib.request.urlopen(RAW + path, timeout=120) as r:
        return r.read().decode("utf-8")


def scalar(text: str) -> str:
    """One plain or quoted YAML scalar on a single line."""
    if text[:1] == "'" and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    if text[:1] == '"' and text.endswith('"'):
        body = text[1:-1]
        if "\\" in body:
            raise ValueError(f"escape in a double-quoted title: {text!r}")
        return body
    if text[:1] in "|>&*!{[" or " #" in text:
        raise ValueError(f"title is not a plain one-line scalar: {text!r}")
    return text


def parse(text: str, name: str) -> dict[str, str]:
    """{code: English title} from one OBDex YAML file: `- code:` items, each with a `title:` block whose `en:` line
    comes first or second."""
    out, code, in_title = {}, None, False
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = CODE.fullmatch(line)
        if m:
            if code and code not in out:
                raise ValueError(f"{name}: {code} has no English title")
            code, in_title = m.group(1), False
            if code in out:
                raise ValueError(f"{name}: {code} listed twice")
            continue
        if line == "  title:":
            in_title = True
            continue
        if in_title:
            m = EN.fullmatch(line)
            if m:
                nxt = lines[i + 1] if i + 1 < len(lines) else ""
                if nxt.startswith("      "):
                    raise ValueError(f"{name}: {code} title runs over more than one line")
                title = scalar(m.group(1).strip())
                if not title or "\t" in title:
                    raise ValueError(f"{name}: {code} has an empty or tabbed title")
                out[code], in_title = title, False
            elif not line.startswith("    "):
                in_title = False
    if code and code not in out:
        raise ValueError(f"{name}: {code} has no English title")
    return out


def build() -> str:
    licence = fetch("LICENSE-DATA")
    if "CC0 1.0 Universal" not in licence:
        raise SystemExit("OBDex LICENSE-DATA at the pinned commit is not CC0 1.0: stop and check the licence.")
    titles: dict[str, str] = {}
    for f in FILES:
        got = parse(fetch(f), f)
        if not got:
            raise SystemExit(f"{f}: no codes read")
        titles.update(got)
    rows = [f"{c}\t{t}\n" for c, t in sorted(titles.items()) if GENERIC.fullmatch(c)]
    return HEADER + "".join(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail if the bundled file differs from the pinned build")
    args = ap.parse_args(argv)
    text = build()
    if args.check:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text
        print(f"{OUT.name}: {'current' if same else 'differs from the pinned OBDex build'}")
        return 0 if same else 1
    OUT.write_text(text, encoding="utf-8")
    print(f"Wrote {OUT} ({text.count(chr(10)) - 1} codes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
