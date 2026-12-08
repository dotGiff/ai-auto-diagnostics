"""pyserial URL handler `autodiag://<port>`: the serial port python-OBD gets, with the read-only guard on every write.

python-OBD (the optional `[obd]` extra) opens its port itself with `serial.serial_for_url`. Handing it
`autodiag://<port>` instead of the bare port makes pyserial build this class (it looks up `protocol_<scheme>` in
`serial.protocol_handler_packages`, see `obd_bridge.connect`), so each CR-terminated command python-OBD writes is
checked with `guard.blocked` first. A refused command raises `guard.Refused` and nothing of it is written.
"""

from __future__ import annotations

import serial

from autodiag.adapter import guard

SCHEME = "autodiag://"


class Serial(serial.Serial):
    def __init__(self, *args, **kwargs) -> None:
        self._pending = b""
        super().__init__(*args, **kwargs)

    @serial.Serial.port.setter
    def port(self, value):
        if isinstance(value, str) and value.startswith(SCHEME):
            value = value[len(SCHEME) :]
        serial.Serial.port.__set__(self, value)

    def write(self, data) -> int:
        buf = self._pending + bytes(data)
        *commands, self._pending = buf.split(b"\r")
        for raw in commands:
            c = raw.decode("ascii", errors="replace")
            why = guard.blocked(c)
            if why:
                self._pending = b""
                raise guard.Refused(f"Refused {c!r} from python-OBD: {why}. Nothing was sent.")
        if commands:
            super().write(b"".join(c + b"\r" for c in commands))
        return len(data)
