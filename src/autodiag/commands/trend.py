"""`autodiag trend`: trends across a car's sessions, no adapter: every Mode 06 result over the saved scans, warm-idle
and cruise fuel trims from the logs, and history.csv readings from other tools. Flags what is moving toward its limit
or failing. `--chart` writes an .svg (for a report) or .html chart. See autodiag.analysis.trend."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag.analysis import trend
from autodiag.commands._analysis import add_vehicle_argument, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--all", action="store_true", help="show every Mode 06 result, not just moving or failing ones")
    parser.add_argument(
        "--measure",
        action="append",
        default=[],
        metavar="TEXT",
        help="only measures whose id or name contains TEXT (repeatable), e.g. catalyst, 0x22, idle",
    )
    parser.add_argument("--chart", metavar="OUT", help="write a chart: .svg or .html (relative to the vehicle folder)")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns, write=bool(ns.chart))
    argv = [str(vdir), *(["--all"] if ns.all else [])]
    for m in ns.measure:
        argv += ["--measure", m]
    if ns.chart:
        chart = (vdir / Path(ns.chart).expanduser()).resolve()
        if not chart.is_relative_to(vdir.resolve()) or chart.suffix.lower() not in (".svg", ".html"):
            raise UsageError(
                "bad_chart_path",
                f"--chart {ns.chart} must be an .svg or .html file inside the vehicle folder.",
                "Pass a path like reports/trend.svg (relative to the vehicle folder).",
            )
        argv += ["--chart", str(chart)]
    run = run_old(
        trend, argv, error="trend_failed", fix="Pass a vehicle with saved scans or logs.", record="build", vdir=vdir
    )
    return result(run, details=run.data)


COMMAND = Command(
    name="trend",
    summary="Trends across a car's scans and logs: Mode 06 results and fuel trims moving toward a limit.",
    run=_run,
    result_keys=("details",),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "kestrel"),
    error_argv=("--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
