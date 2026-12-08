#!/usr/bin/env python3
"""Release version check: the tag, `__version__` and every file in `dist/` must name the same version.

The release workflow runs it before anything is published. `--tag` is optional so a Test PyPI dry run
(no tag) still checks that the built files match `__version__`.

Stdlib only, so CI can run it before installing anything.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

VERSION_FILE = "src/autodiag/__init__.py"
DIST_NAME = "ai_auto_diagnostics"
VERSION_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"\s*$', re.MULTILINE)
# PEP 440 in its normalized form, the form build tools write into file names.
CANONICAL_RE = re.compile(r"^\d+(\.\d+)*((a|b|rc)\d+)?(\.post\d+)?(\.dev\d+)?$")


def read_version(root: Path) -> str | None:
    match = VERSION_RE.search((root / VERSION_FILE).read_text(encoding="utf-8"))
    return match.group(1) if match else None


def dist_version(name: str) -> str | None:
    """Version from a wheel or sdist file name, or None if the name is not one of ours."""
    for suffix in (".tar.gz", ".whl"):
        if name.startswith(DIST_NAME + "-") and name.endswith(suffix):
            return name[len(DIST_NAME) + 1 : -len(suffix)].split("-")[0]
    return None


def check(root: Path, tag: str | None, dist: Path | None) -> list[str]:
    version = read_version(root)
    if version is None:
        return [f'no `__version__ = "..."` line in {VERSION_FILE}. Fix: put the version back there.']
    if not CANONICAL_RE.match(version):
        return [
            f"__version__ {version} is not in normalized PEP 440 form. "
            "Fix: write it like 0.1.0, 0.1.0rc1, 0.1.0.post1 or 0.1.0.dev1."
        ]
    problems = []
    if tag is not None and tag.removeprefix("v") != version:
        problems.append(
            f"tag {tag} does not match __version__ {version}. "
            f"Fix: set __version__ in {VERSION_FILE}, commit, and tag that commit v{version}."
        )
    if dist is not None:
        files = sorted(p.name for p in dist.iterdir() if p.is_file()) if dist.is_dir() else []
        kinds = {".whl" if f.endswith(".whl") else ".tar.gz" for f in files if dist_version(f) is not None}
        for f in files:
            found = dist_version(f)
            if found is None:
                problems.append(f"unexpected file {f} in {dist}. Fix: build into an empty folder.")
            elif found != version:
                problems.append(f"{f} is version {found}, not {version}. Fix: build into an empty folder.")
        if kinds != {".whl", ".tar.gz"}:
            problems.append(f"{dist} needs one wheel and one sdist. Fix: run `python -m build` (builds both).")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="repo root (default: cwd)")
    parser.add_argument("--tag", help="release tag, for example v0.1.0")
    parser.add_argument("--dist", type=Path, help="folder of built files to check")
    args = parser.parse_args(argv)
    problems = check(args.root.resolve(), args.tag, args.dist)
    for p in problems:
        print(p)
    if problems:
        print(f"release version check: FAIL, {len(problems)} problem(s).")
        return 1
    print(f"release version check: OK, version {read_version(args.root.resolve())}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
