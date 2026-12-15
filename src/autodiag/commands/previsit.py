"""`autodiag previsit`: before you go see a car. `draft` writes the seller message and the history-report checklist
into the scorecard; `answer` records the seller's (or the history report's) facts with their own words and
re-grades; `suggest` reads a pasted reply and suggests `answer` lines, changing nothing. A seller's word never passes
a check the scan or a report can settle. See autodiag.purchase.previsit."""

from __future__ import annotations

import argparse

from autodiag.commands import _purchase as P
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.purchase import previsit

ACTIONS = ("draft", "answer", "suggest")
FACTS = (
    "title",
    "accidents",
    "loss_record",
    "cleared_days",
    "cleared",
    "mil",
    "price",
    "symptom",
    "records",
    "odometer_ok",
)


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "action",
        choices=ACTIONS,
        help="draft: seller message and history checklist. answer: "
        "record facts and re-grade. suggest <text>: suggest answer lines for a pasted reply",
    )
    parser.add_argument("car", help="the car: a name in the listings or vehicles folder, or its folder")
    parser.add_argument("text", nargs="*", help="suggest: the pasted reply (default: read from stdin)")
    g = parser.add_argument_group("answer")
    g.add_argument("--from", dest="origin", choices=["seller", "report"])
    g.add_argument("--quote", help="the seller's (or report's) own words for these facts")
    g.add_argument(
        "--title", choices=["clean", "salvage", "rebuilt", "flood", "lemon", "missing", "lien", "not-in-name"]
    )
    g.add_argument("--accidents", choices=["none", "minor", "major", "unknown"])
    g.add_argument("--loss-record", choices=["none", "total-loss", "flood", "theft"])
    g.add_argument("--cleared-days", type=int, help="days since the codes were cleared, by their account")
    g.add_argument("--cleared", choices=["never", "unknown"])
    g.add_argument("--mil", choices=["on", "off"])
    g.add_argument("--price", type=int, help="the seller's asking or will-accept price (--from seller)")
    g.add_argument("--issue", nargs=2, metavar=("MODEL_ISSUE_ID", "yes|no|unknown"))
    g.add_argument("--symptom", help="the seller's description (recorded only, never matched)")
    g.add_argument("--price-repair", action="store_true", help="with --issue <id> yes: add that issue's repair")
    g.add_argument("--records", choices=["yes", "no", "partial"])
    g.add_argument("--odometer-ok", choices=["yes", "no", "tmu"])


def _argv(ns: argparse.Namespace, d) -> list[str]:
    argv = [ns.action, str(d)]
    if ns.action == "suggest":
        return argv + ns.text
    if ns.action == "answer":
        P.opt(argv, "--from", ns.origin)
        P.opt(argv, "--quote", ns.quote)
        for f in FACTS:
            P.opt(argv, "--" + f.replace("_", "-"), getattr(ns, f))
        if ns.issue:
            argv += ["--issue", *ns.issue]
        P.opt(argv, "--price-repair", ns.price_repair)
    return argv


def _run(ns: argparse.Namespace) -> Result:
    if ns.text and ns.action != "suggest":
        raise UsageError(
            "bad_usage", f"{ns.action} takes no text: {' '.join(ns.text)}", "See `autodiag previsit --help`."
        )
    d = P.car_dir(ns.car, write=ns.action != "suggest")
    run = P.run(
        previsit,
        _argv(ns, d),
        "previsit",
        vdir=d,
        error="previsit_" + ns.action,
        record="suggest" if ns.action == "suggest" else None,
        fix="Check the arguments (`autodiag previsit --help`); `answer` needs --from and at least one fact.",
    )
    data = {"action": ns.action, "car": str(d), **P.scorecard_data(d)}
    sc = previsit.S.load(d)
    data["previsit"] = {
        "seller_message": sc.get("seller_message"),
        "history_checks": sc.get("history_checks"),
        "suggested": run.data,
    }
    return Result(data=data, text=run.text, files=run.files)


COMMAND = Command(
    name="previsit",
    summary="Before the visit: seller message, history-report checklist, and recording the seller's answers.",
    run=_run,
    result_keys=("action", "car", "grade", "checks", "previsit"),
    add_arguments=_add_arguments,
    example_argv=("draft", "kestrel"),
    error_argv=("draft", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
