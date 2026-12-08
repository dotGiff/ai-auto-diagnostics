"""Find the OBD adapter's serial port. Never opens a port.

Ported from the old repo's `platform_util.py`. The port setting (`adapter.port` in config.toml, `AUTODIAG_PORT`, or a
command's `--port`) wins outright when it is not `auto`; otherwise USB serial ports are ranked by how likely they are
an OBD adapter.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")

AUTO = "auto"

# USB VID -> chip family. FTDI first: the OBDLink EX is an FTDI FT231X/STN2232 (0403:6015).
KNOWN_VIDS = {0x0403: "FTDI", 0x1A86: "CH340/CH341", 0x10C4: "CP210x", 0x067B: "Prolific PL2303"}
NAME_HINTS = ("obdlink", "stn", "elm327", "scantool", "obd")  # in device name, description, product


def _hint_text(p) -> str:
    return " ".join(str(x or "") for x in (p.device, p.description, p.product, p.manufacturer)).lower()


def _score(p) -> int | None:
    """Higher = more likely an OBD adapter. None = not a candidate (debug consoles, Bluetooth stubs, ttyS)."""
    hint = any(h in _hint_text(p) for h in NAME_HINTS)
    if p.vid is None and not hint:
        return None
    score = 0
    if hint:
        score += 100
    if p.vid == 0x0403:
        score += 50
        if p.pid == 0x6015:  # FT231X / FT-X series, what the OBDLink EX uses
            score += 10
    elif p.vid in KNOWN_VIDS:
        score += 30
    elif p.vid is not None:
        score += 10  # some other USB serial device
    return score


def comports() -> list:
    """Every serial port pyserial sees, or [] if pyserial is missing."""
    try:
        from serial.tools import list_ports
    except ImportError:
        return []
    return list(list_ports.comports())


def find_ports(setting: str = AUTO) -> list[str]:
    """Candidate ports, most likely OBD adapter first. Never opens a port.

    A port setting other than `auto` wins outright. On macOS only /dev/cu.* is used (a /dev/tty.* open blocks
    waiting for carrier detect)."""
    forced = (setting or AUTO).strip()
    if forced and forced != AUTO:
        return [forced]
    ports = comports()
    devs = {p.device for p in ports}
    scored = []
    for p in ports:
        if IS_MAC and p.device.startswith("/dev/tty.") and p.device.replace("/dev/tty.", "/dev/cu.", 1) in devs:
            continue  # same device, the cu.* node is the right one
        s = _score(p)
        if s is not None:
            scored.append((-s, p.device))
    return [d for _, d in sorted(scored)]


@dataclass(frozen=True)
class PortRow:
    device: str
    vid_pid: str | None
    chip: str
    description: str
    candidate: bool


def port_rows(setting: str = AUTO) -> list[PortRow]:
    """Every serial port, marking the candidates find_ports() would try. A forced port is listed too."""
    cand = set(find_ports(setting))
    rows = []
    for p in sorted(comports(), key=lambda p: p.device):
        vid_pid = f"{p.vid:04X}:{p.pid:04X}" if p.vid is not None else None
        rows.append(PortRow(p.device, vid_pid, KNOWN_VIDS.get(p.vid, ""), p.description or "", p.device in cand))
    forced = (setting or AUTO).strip()
    if forced != AUTO and forced not in {r.device for r in rows}:
        rows.append(PortRow(forced, None, "", "from the port setting", True))
    return rows


def no_port_help() -> str:
    if IS_WIN:
        return (
            "Is the adapter plugged in? Check Device Manager > Ports (COM & LPT) for a 'USB Serial Port (COMn)'. "
            "If it shows under 'Other devices' instead, install the FTDI VCP driver (ftdichip.com). Then retry, or "
            "pass --port COMn."
        )
    if IS_LINUX:
        return (
            "Is the adapter plugged in? Look for /dev/ttyUSB* or /dev/ttyACM* (`ls /dev/ttyUSB* /dev/ttyACM*`, "
            "`dmesg | tail`). If it exists but can't be opened, add yourself to the dialout group: sudo usermod -aG "
            "dialout $USER, then log out and in. Or pass --port."
        )
    return (
        "Is the adapter plugged in? The port can take a few seconds to appear (look for /dev/cu.usbserial-*: "
        "`ls /dev/cu.*`). Or pass --port /dev/cu.<name>."
    )


def open_error_help(port: str, ex: Exception) -> tuple[str, str, bool]:
    """(cause, fix, waiting_can_help) for a port that exists but won't open."""
    txt = str(ex)
    denied = getattr(ex, "errno", None) == 13 or "Permission denied" in txt
    if denied and not IS_WIN:  # (on Windows "Access is denied" usually means another program has the port)
        fix = (
            "Add yourself to the dialout group: sudo usermod -aG dialout $USER, then log out and in."
            if IS_LINUX
            else "Give this user permission to open the port."
        )
        return f"{port}: can't open ({txt}): permission denied.", fix, False
    return (
        f"{port}: can't open ({txt}).",
        "Another program may hold the port (a logger, a scan, or another app): one process owns the port. Close it, "
        "then retry.",
        True,
    )
