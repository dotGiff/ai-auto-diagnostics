"""`autodiag cat-temp`: are the two catalyst temps (PIDs 3C and 3D) one shared PCM value, or does the logger mix
them up? At the car (warm engine, idling, no logger running) it sends a fixed list of read-only requests, saves only
the replies to <vehicle>/scans/<date>_cat_temp_capture.txt and prints a verdict. `--verdict FILE` reads a saved
capture with no adapter. See autodiag.capture.cat_temp for the decision rule."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import cat_temp
from autodiag.commands._common import ADAPTER_FIX, add_vehicle_argument, live_output, old_exits, text_of, vehicle_dir
from autodiag.contract import Command, DataError, ExitCode, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--rounds", type=int, default=3, help="rounds of 013C, 013D, 013C3D (default 3)")
    parser.add_argument("--verdict", metavar="FILE", help="read a saved capture instead (no adapter)")
    add_vehicle_argument(parser)
    add_port_argument(parser)


def _data(path: Path | None, r: dict) -> dict:
    return {
        "capture": str(path) if path else None,
        "verdict": r["verdict"],
        "rounds": r["rounds"],
        "paired": r["paired"],
        "singles": r["singles"],
        "reason": r["text"],
    }


def _run(ns: argparse.Namespace) -> Result:
    if ns.verdict:
        path = Path(ns.verdict)
        if not path.is_file():
            raise DataError("capture_not_found", f"No capture file at {path}.", "Pass the path of a saved capture.")
        r = cat_temp.verdict(cat_temp.load_capture(path))
        return Result(data=_data(path, r), text=cat_temp.render(r))
    if ns.rounds < 1:
        raise UsageError("bad_rounds", f"Rounds must be 1 or more, got {ns.rounds}.", "Pass e.g. --rounds 3.")
    vdir = vehicle_dir(ns, write=True)
    setting, lock_path = port_setting(ns)
    with live_output() as tee, old_exits("cat_temp_failed", ADAPTER_FIX), open_adapter(setting, lock_path) as e:
        path, r = cat_temp.run(e, vdir, ns.rounds)
    text = "\n".join(x for x in (text_of(tee), cat_temp.render(r)) if x)
    return Result(data=_data(path, r), text=text, files=[str(path)])


COMMAND = Command(
    name="cat-temp",
    summary="Check whether the two catalyst temps are one shared PCM value (read-only capture).",
    run=_run,
    result_keys=("capture", "verdict", "rounds", "paired", "singles", "reason"),
    add_arguments=_add_arguments,
    example_argv=("--vehicle", "demo-car", "--rounds", "3"),
    error_argv=("--vehicle", "demo-car", "--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=__doc__,
)
