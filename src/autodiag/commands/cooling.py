"""`autodiag cooling`: cooling-system verdict from a saved log: the coolant sensor, thermostat, fan and temperature
under load. Best input: one log from key-on after a 6+ hour soak, warming up, 10+ minutes of driving, then 10
minutes parked at idle. No adapter. See autodiag.analysis.cooling_check."""

from __future__ import annotations

import argparse

from autodiag.analysis import cooling_check
from autodiag.commands._analysis import add_file_argument, add_vehicle_argument, existing, result, run_old, vehicle_dir
from autodiag.contract import Command, ExitCode, Result


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    add_file_argument(parser, "a log.csv (default: the newest *cool*, *cold*, *drive* or *warm* log)")
    parser.add_argument("--soak-hours", type=float, metavar="H", help="hours the car sat before key-on (owner)")
    parser.add_argument("--ambient", type=float, metavar="C", help="outside air in °C: names the sensor that's off")
    add_vehicle_argument(parser)


def _run(ns: argparse.Namespace) -> Result:
    vdir = vehicle_dir(ns)
    argv = [str(vdir), *([existing(ns.file, vdir, "logs")] if ns.file else [])]
    for flag, value in (("--soak-hours", ns.soak_hours), ("--ambient", ns.ambient)):
        if value is not None:
            argv += [flag, str(value)]
    fix = "Log a cooling drive first (`autodiag log`, see the cooling skill), or pass the log's path."
    run = run_old(cooling_check, argv, error="no_log", fix=fix, record="analyse")
    return result(run, details=run.data)


COMMAND = Command(
    name="cooling",
    summary="Cooling-system verdict from a saved log: sensor, thermostat, fan, temperature under load.",
    run=_run,
    result_keys=("details",),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "kestrel"),
    error_argv=("--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    description=__doc__,
)
