# Adapters

autodiag talks to an ELM327-compatible OBD-II adapter over a serial port, through pyserial. It needs nothing else
from the adapter: no vendor app, no driver beyond the OS's USB serial driver.

## What works

| Adapter | Status |
|---|---|
| OBDLink EX (USB, FTDI, STN2232) | Built and tested with it, including the Ford MS-CAN bus switch. |
| Other OBDLink / STN adapters on USB | Should work. The STN commands autodiag sends (`STI`, `STDI`, `STP 33`, `STP 53`, `STPR`) are standard STN. |
| ELM327 and clones on USB | Generic OBD-II should work: `probe`, `raw`, `scan`, `live`, `log`, `clear`. Clones answer `?` to STN commands, so `probe` shows `?` for the STN firmware and a make profile's extra bus (Ford MS-CAN) is reported as not available on this adapter. |
| Bluetooth Classic adapters | Untested. One paired as a serial port may work with `--port`. |
| Bluetooth LE and Wi-Fi adapters | Not supported. They don't show up as a serial port, so autodiag can't open them. |

Port detection ranks USB serial ports: a port whose name or description says OBDLink, STN, ELM327, ScanTool or OBD
comes first, then FTDI chips, then CH340/CH341, CP210x and Prolific PL2303 (these three tie). When it opens a port it tries 115200,
38400, 9600, 230400, 500000 and 57600 baud until the adapter answers `ATI` with ELM or STN in the reply.

## macOS

- An FTDI adapter shows up as `/dev/cu.usbserial-<serial>`. The built-in FTDI driver works; no install needed.
- The port can take a few seconds to appear after you plug in the adapter. `autodiag log --wait` waits for it.
- Only `/dev/cu.*` ports are used. Opening the matching `/dev/tty.*` blocks waiting for carrier detect.

## Linux

- A USB adapter shows up as `/dev/ttyUSB0` (FTDI, CH340, CP210x, PL2303) or `/dev/ttyACM0`. `dmesg | tail` after
  plugging it in shows which.
- Opening the port needs the `dialout` group: `sudo usermod -aG dialout $USER`, then log out and back in. Without
  it the command stops with "permission denied" and says this.

## Pick and check the port

```
autodiag ports    # list serial ports; * marks the ones autodiag would try, in order. Never opens a port.
autodiag probe    # open the adapter: ELM id, STN firmware, device name, battery voltage at the OBD port
```

`probe` talks to the adapter only, so the key can be off. When there is more than one candidate, or detection
misses yours, set the port once:

- `--port /dev/cu.usbserial-XXXX` on any command that uses the adapter, or
- `AUTODIAG_PORT=/dev/ttyUSB0`, or
- `port = "/dev/ttyUSB0"` under `[adapter]` in `config.toml`.

The flag wins over the environment variable, which wins over the config file. A setting other than `auto` is used
as given, with no search.

## When it doesn't connect

| Error | What it means |
|---|---|
| `no_port` | No candidate port. Check the adapter is plugged in, wait a few seconds, run `autodiag ports`. |
| `port_unavailable` | The port exists but won't open: permission denied (Linux: `dialout`), or another program holds it. |
| `port_busy` | Another autodiag process holds the adapter. One process owns the port at a time (see `SAFETY.md`). |
| `no_answer` | The port opened but nothing answered `ATI` at any baud rate. Check the adapter's plug is in the car's OBD port, or unplug and replug it. |
| `no_reply` | From `raw`: the adapter answered but the car sent nothing back for that request. Check the key is on and retry. |
| `key_off` | From `raw`: the adapter answered but no ECU did (`UNABLE TO CONNECT`). Turn the ignition to ON. |

All of these exit with code 3.

## No adapter yet

Commands that read saved files (`report`, `trend`, `clear-check`, `fix-check`, `scorecard`) need no adapter. The
README's demo car walk shows them on a made-up car. The tests use a fake adapter (`tests/fake_adapter.py`) and never
open a real port.
