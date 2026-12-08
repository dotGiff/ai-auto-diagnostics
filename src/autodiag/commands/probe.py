"""`autodiag probe`: check the adapter answers. Firmware, device and battery voltage at the OBD port."""

from __future__ import annotations

import argparse

from autodiag.adapter import add_port_argument, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.contract import Command, ExitCode, Result

QUERIES = (
    ("ATI", "elm_id", "ELM id"),
    ("STI", "stn_firmware", "STN firmware"),
    ("STDI", "device", "Device"),
    ("ATRV", "battery", "Battery voltage at OBD port"),
)


def _run(ns: argparse.Namespace) -> Result:
    setting, lock_path = port_setting(ns)
    with open_adapter(setting, lock_path) as e:
        answers = {key: " | ".join(e.cmd(c)) for c, key, _ in QUERIES}
        port, baud = e.port, e.baud
    lines = [f"Adapter answered on {port} @ {baud}."]
    lines += [f"  {label:28s} {answers[key]}" for _, key, label in QUERIES]
    lines += ["", "Adapter OK. Turn the ignition to ON (engine off is fine) to read the car."]
    return Result(data={"port": port, "baud": baud, **answers}, text="\n".join(lines))


COMMAND = Command(
    name="probe",
    summary="Check the OBD adapter answers: firmware, device and battery voltage. Reads nothing from the car.",
    run=_run,
    result_keys=("port", "baud", *(key for _, key, _ in QUERIES)),
    add_arguments=add_port_argument,
    example_argv=(),
    error_argv=("--port", "/dev/autodiag-no-such-port"),
    error_exit=ExitCode.ADAPTER,
    description=(
        "Find the adapter, open it and ask its id, firmware, device name and the battery voltage at the OBD port. "
        "Talks to the adapter only, so the key can be off. Exit 3 names what to check when there is no adapter, "
        "the port won't open, or another process holds it."
    ),
)
