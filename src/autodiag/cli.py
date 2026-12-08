"""The single `autodiag` entry point.

Slice 1 stub: `--help` and `--version` only. The command contract (result objects, `--json`,
`{error, cause, fix}` errors and exit codes) lands in slice 1b.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from autodiag import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autodiag",
        description="Read-only OBD-II car diagnostics.",
    )
    parser.add_argument("--version", action="version", version=f"autodiag {__version__}")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
