"""`autodiag nhtsa`: public NHTSA data for a car. `decode <VIN>` asks vPIC what the VIN says (year, make, model,
engine, plant); `recalls` and `complaints` take make, model and year. Needs the internet; the VIN is sent to NHTSA
(api.nhtsa.gov, vpic.nhtsa.dot.gov) and nowhere else, and nothing is saved. See autodiag.purchase.nhtsa."""

from __future__ import annotations

import argparse
import re

from autodiag.contract import AdapterError, Command, ExitCode, Result, UsageError
from autodiag.purchase import nhtsa

ACTIONS = ("decode", "recalls", "complaints")
VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action", choices=ACTIONS, help="decode <VIN>, recalls <make> <model> <year>, complaints <make> <model> <year>"
    )
    parser.add_argument("args", nargs="+", metavar="ARG")
    parser.add_argument("--top", type=int, default=8, help="complaints: how many components to list (default 8)")


def _text(action: str, out) -> str:
    if action == "decode":
        keep = ("year", "make", "model", "trim", "body", "engine", "transmission", "drive", "fuel", "plant")
        lines = [f"{k}: {out[k]}" for k in keep if out.get(k)]
        if out.get("error_code") not in (None, "0"):
            lines.append(f"vPIC note: {no_vin(out.get('error_text') or '')}")
        return "\n".join(lines) or "vPIC knows nothing about this VIN."
    car = f"{out['year']} {out['make']} {out['model']}"
    if action == "recalls":
        lines = [f"{out['count']} recall campaign(s) for the {car}."]
        lines += [f"- {r['campaign']} {r['component']}: {r['summary']}" for r in out["recalls"]]
    else:
        lines = [f"{out['total_complaints']} owner complaint(s) for the {car}, top components:"]
        lines += [f"- {t['component']}: {t['count']}" for t in out["top"]]
    return "\n".join([*lines, out["note"]])


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "decode":
        vin = "".join(ns.args).strip().upper()
        if len(ns.args) != 1 or not VIN.fullmatch(vin):
            raise UsageError(
                "bad_vin",
                "A VIN is 17 letters and digits (no I, O or Q).",
                "Pass the full VIN from the windshield or door sticker.",
            )
        call = lambda: nhtsa.decode(vin)  # noqa: E731
    else:
        if len(ns.args) != 3 or not ns.args[2].isdigit():
            raise UsageError(
                "bad_usage",
                f"{ns.action} takes <make> <model> <year>.",
                f"Example: `autodiag nhtsa {ns.action} Honda Civic 2014`.",
            )
        make, model, year = ns.args[0], ns.args[1], int(ns.args[2])
        if ns.action == "recalls":
            call = lambda: nhtsa.recalls(make, model, year)  # noqa: E731
        else:
            call = lambda: nhtsa.complaints(make, model, year, ns.top)  # noqa: E731
    try:
        out = call()
    except nhtsa.Fail as ex:
        raise AdapterError(
            "nhtsa_unreachable", no_vin(str(ex)), "Retry once the internet connection is back."
        ) from None
    if ns.action == "decode":  # the last 6 only, never the full VIN (audit C-23)
        out = {"vin_ending": vin[-6:], **{k: v for k, v in out.items() if k != "vin"}}
        if out.get("error_text"):
            out["error_text"] = no_vin(out["error_text"])
    return Result(data={"action": ns.action, "details": out}, text=_text(ns.action, out))


URL = re.compile(r"https?://([^/\s]+)\S*")
ANY_VIN = re.compile(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{11}([A-HJ-NPR-Z0-9]{6})(?![A-Z0-9])")


def no_vin(text: str) -> str:
    """An error as autodiag shows it: a request URL as its service's name, and any VIN as its last 6 (audit C-23)."""
    return ANY_VIN.sub(lambda m: "*" * 11 + m.group(1), URL.sub(lambda m: m.group(1), text))


COMMAND = Command(
    name="nhtsa",
    summary="Public NHTSA data: decode a VIN, list recalls and complaints for a make, model and year.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("recalls", "Honda", "Civic", "2014"),
    error_argv=("decode", "NOT-A-VIN"),
    error_exit=ExitCode.USAGE,
    description=__doc__,
)
