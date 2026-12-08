"""python-OBD (optional `[obd]` extra, GPL-2.0) for decoded readiness, PIDs, freeze frame and Mode 06, through the
guard. `connect(e)` closes the session's serial port but keeps its port lock, then opens python-OBD on
`autodiag://<port>` (adapter.protocol_autodiag), so every command it sends passes `guard.blocked`."""

from __future__ import annotations

import serial

HANDLERS = "autodiag.adapter"


def available() -> bool:
    try:
        import obd  # noqa: F401
    except ImportError:
        return False
    return True


def connect(e, timeout: float = 5):
    """A python-OBD connection on the same adapter as the open session `e` (whose lock stays held)."""
    import obd

    if HANDLERS not in serial.protocol_handler_packages:
        serial.protocol_handler_packages.append(HANDLERS)
    close = getattr(e, "_close_port", None)
    if close:
        close()
    return obd.OBD(f"autodiag://{e.port}", baudrate=e.baud, fast=False, timeout=timeout)
