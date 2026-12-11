"""`autodiag compare`: rank two or more cars you are looking at by true cost (price plus the shop repairs their
scorecards found), at the asking price or at your offer. Read-only; `--out` also writes a phone page. See
autodiag.purchase.compare."""

from __future__ import annotations

import argparse

from autodiag.commands import _purchase as P
from autodiag.contract import Command, ExitCode, Result
from autodiag.purchase import compare


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "cars", nargs="+", metavar="car", help="two or more cars: names in the listings or vehicles folder"
    )
    parser.add_argument(
        "--offer",
        action="append",
        metavar="CAR=PRICE",
        help="grade this car at your offer instead of its asking price (repeatable)",
    )
    parser.add_argument("--out", help="also write a phone-friendly HTML page here")


def _run(ns: argparse.Namespace) -> Result:
    dirs = {c: P.car_dir(c) for c in ns.cars}
    argv = [str(d) for d in dirs.values()]
    for o in ns.offer or []:
        k, sep, v = o.rpartition("=")
        argv += ["--offer", f"{dirs[k]}={v}" if sep and k in dirs else o]
    P.opt(argv, "--out", ns.out)
    run = P.run(
        compare,
        argv,
        "compare",
        vdir=None,
        error="compare_failed",
        record="compare",
        fix="Pass two or more cars, each with a scorecard (`autodiag scorecard init`).",
    )
    files = [ns.out] if ns.out else []
    return Result(data={"comparison": run.data}, text=run.text, files=files)


COMMAND = Command(
    name="compare",
    summary="Rank two or more cars you are looking at by true cost: price plus the shop repairs found.",
    run=_run,
    result_keys=("comparison",),
    add_arguments=_add_arguments,
    example_argv=("fusion", "corolla"),
    error_argv=("fusion", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
