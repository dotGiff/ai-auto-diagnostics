"""`autodiag ports`: list serial ports and which ones look like an OBD adapter. Never opens a port."""

from __future__ import annotations

import argparse
from dataclasses import asdict

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.ports import find_ports, no_port_help, port_rows
from autodiag.contract import Command, ExitCode, Result


def _run(ns: argparse.Namespace) -> Result:
    setting, _ = port_setting(ns)
    candidates = find_ports(setting)
    rows = port_rows(setting)
    lines = [f"Serial ports (* = OBD adapter candidate, tried in this order: {', '.join(candidates) or 'none'}):"]
    lines += [
        f" {'*' if r.candidate else ' '} {r.device:32s} {r.vid_pid or '----:----'}  {r.chip:16s} {r.description}"
        for r in rows
    ] or ["  none"]
    if not candidates:
        lines.append("No OBD adapter port found. " + no_port_help())
    return Result(
        data={"port_setting": setting, "candidates": candidates, "ports": [asdict(r) for r in rows]},
        text="\n".join(lines),
    )


COMMAND = Command(
    name="ports",
    summary="List serial ports and which look like an OBD adapter. Never opens a port.",
    run=_run,
    result_keys=("port_setting", "candidates", "ports"),
    add_arguments=add_port_argument,
    example_argv=(),
    error_argv=("--port",),
    error_exit=ExitCode.USAGE,
    description=(
        "List every serial port, marking the candidates in the order `probe`, `raw` and the capture commands try "
        "them. The port setting (--port, AUTODIAG_PORT, adapter.port in config.toml) wins outright when it is not "
        "`auto`. Never opens a port, so it is safe while another process uses the adapter."
    ),
)
