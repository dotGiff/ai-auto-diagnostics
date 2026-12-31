"""`autodiag cue`: speak a cue for a hands-on step, optionally after waiting on a log file. See autodiag.cue."""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys

from autodiag import cue as cue_mod
from autodiag.commands import _which
from autodiag.commands._common import live_output, text_of, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UserError
from autodiag.drive.for_car import running_logs

CUE_LINE = re.compile(r"^CUE (\d\d:\d\d:\d\d) (.*)$")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    ap = parser
    ap.add_argument("text", nargs="?", help="what to say")
    ap.add_argument("--stats", action="store_true", help="say a summary of the newest (key-on) scan (read-only)")
    ap.add_argument("--when", metavar="GLOB", help="wait until a file matching GLOB (in a car's folder) exists")
    ap.add_argument("--active", action="store_true", help="...and was written in the last 15 s")
    ap.add_argument("--until", action="append", default=[], metavar="COND", help="...and its last row meets COND")
    ap.add_argument("--timeout", type=float, default=0, metavar="S", help="give up after S seconds")
    ap.add_argument("--delay", type=float, default=0, metavar="S", help="then wait S more seconds")
    ap.add_argument("--for", dest="hold", type=float, default=0, metavar="S", help="count down S seconds")
    ap.add_argument("--then", help="say this at the end")
    ap.add_argument("--confirm", action="append", default=[], metavar="COND", help="repeat TEXT until COND")
    ap.add_argument("--repeat", type=float, default=10, metavar="S", help="seconds between repeats (--confirm)")
    ap.add_argument("--poll", type=float, default=0.5, metavar="S", help="seconds between file checks")
    ap.add_argument(
        "--vehicle",
        metavar="NAME",
        help="the car's folder name (--when: default every car, and logs whose car isn't sure yet; --stats: default "
        "[defaults] vehicle in config.toml)",
    )


def _run(ns: argparse.Namespace) -> Result:
    # Only --stats and --when (which --until, --active and --confirm need) read the vehicle folder; a plain cue
    # just speaks, so it needs no vehicle or data home.
    vdir = vehicle_dir(ns) if ns.stats else None
    logs = running_logs(*_which.typed_car(ns, write=False)) if ns.when else None
    # The CUE lines go to stderr as they happen; the module's own failure line is held back for the error.
    with live_output() as tee, contextlib.redirect_stderr(io.StringIO()) as err:
        rc = cue_mod.run(ns, vdir, logs)
    text = text_of(tee)
    if not rc:
        sys.stderr.write(err.getvalue())  # e.g. "(not spoken: ...)"
    if rc:
        if ns.stats:
            raise UserError(
                "no_scan", f"No saved scan in {vdir / 'scans'}.", "Run `autodiag scan` first.", exit_code=ExitCode.DATA
            )
        said = err.getvalue().strip().removeprefix("cue: ") or "timed out"
        raise UserError(
            "timed_out",
            f"Gave up ({said}); the last cue was not said.",
            "Check the log is being written (--when), or raise --timeout.",
            exit_code=ExitCode.USAGE,
        )
    cues = [{"at": m.group(1), "text": m.group(2)} for ln in text.splitlines() if (m := CUE_LINE.match(ln))]
    return Result(data={"cues": cues}, text=text)


COMMAND = Command(
    name="cue",
    summary="Speak a cue for a hands-on step (and print it as a CUE line), optionally after waiting on a log.",
    run=_run,
    result_keys=("cues",),
    add_arguments=_add_arguments,
    needs_home=False,  # a plain cue needs none; --stats and --when check it through the vehicle folder
    example_argv=("Let go", "--vehicle", "demo-car"),
    error_argv=("--stats", "--vehicle", "demo-car"),
    error_exit=ExitCode.DATA,
    description=cue_mod.__doc__.split("\n", 1)[1].strip(),
)
