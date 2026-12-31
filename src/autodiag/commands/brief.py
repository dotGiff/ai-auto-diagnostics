"""`autodiag brief`: what to bring for a hands-on test (tools, time, helper, safety), one or more test ids at once.
`list` shows every brief, `check` checks the briefs file and the skills that name them. See
autodiag.purchase.brief. While a drive waits for you to say which car it was, that is asked below the brief
(`car_question` with --json)."""

from __future__ import annotations

import argparse
import json

from autodiag import home
from autodiag.commands._analysis import run_old
from autodiag.contract import Command, ExitCode, Result, UsageError
from autodiag.drive import unfiled
from autodiag.purchase import brief


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("what", nargs="+", metavar="TEST", help="test id(s), or `list`, or `check`")


def _run(ns: argparse.Namespace) -> Result:
    known = brief.load().get("briefs") or {}
    subs = [w for w in ns.what if w in brief.SUBCOMMANDS]
    if subs and len(ns.what) > 1:
        raise UsageError("bad_usage", f"{subs[0]} takes no test ids.", "Run `autodiag brief list` or name test ids.")
    unknown = [w for w in ns.what if w not in known and not subs]
    if unknown:
        raise UsageError(
            "unknown_brief", f"No brief for: {', '.join(unknown)}.", "Run `autodiag brief list` for the known test ids."
        )
    fix = "Fix the briefs file the errors name (src/autodiag/data/briefs.json)."
    text = run_old(brief, list(ns.what), error="brief_failed", fix=fix, ok=(0, 1))
    raw = run_old(brief, [*ns.what, "--json"], error="brief_failed", fix=fix, ok=(0, 1))
    question = unfiled.open_question(home.require_home())
    ask = "".join(f"\n{line}" for line in unfiled.open_question_lines(question))
    return Result(
        data={"details": json.loads(raw.text), "car_question": question},
        text=text.text.rstrip("\n") + f"\n{ask}" if ask else text.text,
    )


COMMAND = Command(
    name="brief",
    summary="What to bring for a hands-on test: tools, time, a helper and the safety steps.",
    run=_run,
    result_keys=("details", "car_question"),
    add_arguments=_add_arguments,
    example_argv=("list",),
    error_argv=("no-such-test",),
    error_exit=ExitCode.USAGE,
    description=__doc__,
)
