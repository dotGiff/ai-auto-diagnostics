"""`autodiag compare`: rank two or more cars you are looking at by true cost (price plus the shop repairs their
scorecards found), at the asking price or at your offer. Read-only; `--out` also writes a phone page. See
autodiag.purchase.compare."""

from __future__ import annotations

import argparse

from autodiag.commands import _purchase as P
from autodiag.contract import Command, ExitCode, Result, UsageError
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


OFFER_FIX = "Write each offer as CAR=PRICE with a car being compared, like `--offer civic=8000`."


def _offers(items: list[str] | None, cars: list[str]) -> list[tuple[str, str]]:
    """Each --offer as (car, price), checked before any car is read (the ported parser's errors named DIR=PRICE)."""
    out = []
    for o in items or []:
        k, sep, v = o.rpartition("=")
        if not sep or not k:
            raise UsageError("bad_usage", f"--offer wants CAR=PRICE, got {o!r}.", OFFER_FIX)
        try:
            int(float(v.replace(",", "").lstrip("$")))
        except (ValueError, OverflowError):
            raise UsageError("bad_usage", f"--offer price isn't a number: {o!r}.", OFFER_FIX) from None
        if k not in cars:
            raise UsageError("bad_usage", f"--offer names a car that isn't being compared: {k!r}.", OFFER_FIX)
        out.append((k, v))
    return out


def _run(ns: argparse.Namespace) -> Result:
    if len(ns.cars) < 2:
        raise UsageError(
            "bad_usage", "compare needs two or more cars.", "Pass two or more cars, each with a scorecard."
        )
    offers = _offers(ns.offer, ns.cars)
    dirs = {c: P.car_dir(c) for c in ns.cars}
    argv = [str(d) for d in dirs.values()]
    for k, v in offers:
        argv += ["--offer", f"{dirs[k]}={v}"]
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
    example_argv=("kestrel", "corolla"),
    error_argv=("kestrel", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
