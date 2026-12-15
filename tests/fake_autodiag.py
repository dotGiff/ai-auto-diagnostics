"""`autodiag` against a fake car, for tests that start it as a child process (`autodiag drive start` runs the
logger that way). No real adapter or car is ever attached.

    python tests/fake_autodiag.py log test_drive_1000 60 --out <csv> --vehicle <name>

The fake answers at the serial level (tests/fake_car.py), so every command the logger sends still passes the
session's read-only guard, and the fake fails loudly on anything the guard refuses. It answers any Mode 01 request
for its few PIDs (a made-up car moving at a steady 40 km/h), and Modes 03/07 with no codes. Only the port named
FAKE_PORT opens.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import serial  # noqa: E402

from autodiag.adapter import session  # noqa: E402
from autodiag.cli import main  # noqa: E402
from autodiag.j1979 import PIDS  # noqa: E402
from fake_adapter import FAKE_PORT  # noqa: E402
from fake_car import FakeCar, render  # noqa: E402

SUPPORTED = (0x01, 0x05, 0x0C, 0x0D, 0x11)
VALUES = {0x01: [0, 0x07, 0xE5, 0x00], 0x05: [130], 0x0C: [0x0C, 0x80], 0x0D: [40], 0x11: [60]}


class MovingCar(FakeCar):
    def __init__(self):
        super().__init__({"protocol": "6", "volts": "14.1V", "replies": {}})

    def answer(self, c):
        if c in ("03", "07"):
            return render("6", "7E8", [0x43 if c == "03" else 0x47, 0], self.headers)
        if not c.startswith("01") or c.startswith("AT"):
            return super().answer(c)
        time.sleep(0.02)  # a few rows a second, not thousands
        body = [0x41]
        for i in range(2, len(c), 2):
            p = int(c[i : i + 2], 16)
            if p in (0x00, 0x20, 0x40):
                bits = sum(1 << (32 - (x - p)) for x in SUPPORTED if p < x <= p + 32)
                if p and not bits:
                    return ["NO DATA"]
                body += [p, *bits.to_bytes(4, "big")]
            elif p in VALUES:
                body += [p, *VALUES[p]]
            elif p in PIDS:
                return ["NO DATA"]
        return render("6", "7E8", body, self.headers)


def fake_open(port, baud):
    if port != FAKE_PORT:
        raise serial.SerialException(f"[Errno 2] could not open port {port}: No such file or directory")
    return MovingCar()


if __name__ == "__main__":
    session.open_serial = fake_open
    session.WAKE_S = 0
    sys.exit(main(sys.argv[1:]))
