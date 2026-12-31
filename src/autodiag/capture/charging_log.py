"""Charging system logger: battery volts at the OBD port (ATRV) every loop, plus RPM (0x0C) and control module
volts (0x42) whenever the engine computer answers. About 5-10 rows a second, fast enough to catch the cranking dip.
Read-only: ATRV and Mode 01. Writes <vehicle>/logs/YYYY-MM-DD_charging.csv (adds _HHMM if it exists): t_s, wall,
batt_V, module_V, rpm. The verdicts from the log are autodiag.analysis.charging.

Moved from the old repo's tools/charging.py (`charging log`), logic unchanged; the adapter is opened by the
command (autodiag.adapter.session) and passed in.
"""

import csv
import datetime as dt
import time
from pathlib import Path

from autodiag.adapter.session import connect, hint_folder, parse_volts, remembered_protocol
from autodiag.home import open_new

RETRY_S = 5.0  # key off: seconds between two tries to reach the engine computer


def run(e, vehicle_dir, secs=600, out=None):
    """Log for `secs` on an open adapter; the caller opens it (waiting for it with --wait) and closes it.
    Returns (log path, rows written). out: the CSV, instead of <vehicle_dir>/logs/<date>_charging.csv."""
    e.cmd("ATH1")
    path = Path(out) if out else Path(vehicle_dir) / "logs" / f"{dt.date.today()}_charging.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    if not out and path.exists():  # never overwrite an earlier run (open_new adds _2, _3 ... on a same-minute restart)
        path = path.with_name(f"{dt.datetime.now():%Y-%m-%d_%H%M}_charging.csv")
    f, path = open_new(path, newline="")
    print(f"Logging battery volts to {path} for {secs:.0f}s (Ctrl-C stops)", flush=True)

    single = [False]  # True once the multi-PID request fails but single PIDs work (most non-CAN cars)

    def ecu():
        """{'rpm': .., 'module_V': ..} or {} when the computer doesn't answer. Tries 01 0C 42 in one request
        (CAN), then 010C and 0142 one at a time (K-line / J1850 / cars that refuse multi-PID requests)."""
        if not single[0]:
            got = parse_mode01(e.cmd("010C42", wait=1.0))
            if got:
                return got
        got = {**parse_mode01(e.cmd("010C", wait=1.0)), **parse_mode01(e.cmd("0142", wait=1.0))}
        if got:
            single[0] = True
        return got

    # Key off: the search and protocol 2 are asked one per row, so battery volts are read between them. The one asked
    # second goes right after that reading; the next pair starts RETRY_S later, less the time the reading took, so
    # neither is asked any less often than when one connect() did both. The second one is a voltage reading
    # later, and a log shorter than one search can end before it.
    second, class2, first_done = False, False, 0.0  # is the pair's second due, which one is asked, when the first ended
    t0, n, online, next_try, warned = time.time(), 0, False, 0.0, False
    with f:
        w = csv.DictWriter(f, fieldnames=["t_s", "wall", "batt_V", "module_V", "rpm"])
        w.writeheader()
        try:
            while time.time() - t0 < secs:
                row = {"batt_V": parse_volts(e.cmd("ATRV", wait=1.0))}
                if online or time.time() >= next_try:
                    answered, other, spent = None, False, 0.0
                    if not online:
                        if second:
                            class2, spent = not class2, time.time() - first_done
                        else:  # protocol 2 first when the session is on it or the car is remembered on it
                            class2 = getattr(e, "class2", False) or remembered_protocol(hint_folder(e)) is not None
                        reply = connect(e, wait=8, tries=1, class2_first=class2)
                        answered = mode01_answered(reply)
                        # key off = "UNABLE TO CONNECT" from the search; only then is protocol 2 worth asking
                        missed = class2 or any("UNABLE TO CONNECT" in ln.upper() for ln in reply)
                        other = missed and not answered and not second
                    got = ecu() if online or answered else {}  # key off: no extra requests (each can search)
                    if answered and not got and not warned:
                        print(
                            "\nThe engine computer answers but not with RPM or volts on this car's protocol: "
                            "only battery volts (ATRV) will be logged. The guide can't see key-on or the start; "
                            "mark the steps by hand (see /charging).",
                            flush=True,
                        )
                        warned = True
                    if got and not online:
                        print("\nEngine computer answered (key on).", flush=True)
                    online = bool(got)
                    second = other
                    if not online:
                        first_done = time.time()
                        next_try = first_done if other else first_done + RETRY_S - spent
                    row.update(got)
                row.update(t_s=round(time.time() - t0, 2), wall=dt.datetime.now().strftime("%H:%M:%S"))
                w.writerow(row)
                f.flush()
                n += 1
                if n == 1:
                    print(f"First row saved {row['wall']}.", flush=True)
                print(
                    f"  {row['t_s']:6.0f}s  battery {row.get('batt_V') or '?'} V  module "
                    f"{row.get('module_V', '-')} V  rpm {row.get('rpm', '-')}   ",
                    end="\r",
                    flush=True,
                )
        except KeyboardInterrupt:
            pass
    el = time.time() - t0
    print(f"\nSaved {path}: {n} rows in {el:.0f}s ({n / max(el, 1e-6):.1f} Hz)")
    return path, n


def _reply_bytes(line):
    """Hex bytes of one ELM reply line (ATS1 spaces), or None for status text. An 11-bit CAN header ("7E8")
    is dropped; 29-bit CAN ("18 DA F1 10") and non-CAN ("48 6B 10") headers stay as bytes (skipped by the
    0x41 search in parse_mode01)."""
    toks = line.replace(":", " ").split()
    if not toks or any(
        w in line.upper() for w in ("SEARCHING", "NO DATA", "ERROR", "STOPPED", "UNABLE", "BUS INIT", "CAN ERROR", "?")
    ):
        return None
    if len(toks[0]) == 3:
        toks = toks[1:]
    try:
        out = [int(x, 16) for x in toks if len(x) == 2]
    except ValueError:
        return None
    return out if len(out) == len([x for x in toks if x]) else None


def parse_mode01(
    lines,
    pids={0x0C: ("rpm", lambda a, b: (256 * a + b) / 4), 0x42: ("module_V", lambda a, b: (256 * a + b) / 1000)},  # noqa: B006
):
    """{'rpm', 'module_V'} from Mode 01 reply lines in any of the ELM formats: CAN 11-bit with headers
    (`7E8 06 41 0C 0B B8 42 37 DC`), CAN 29-bit (`18 DA F1 10 06 41 0C ...`), non-CAN with header and checksum
    (`48 6B 10 41 0C 0B B8 C4`) or no headers (`41 0C 0B B8`). Every line is searched for 0x41 followed by
    known PIDs and their two data bytes; the first ECU that answers a PID wins."""
    out = {}
    for line in lines:
        b = _reply_bytes(line)
        if not b:
            continue
        for i in range(len(b) - 3):
            if b[i] != 0x41 or b[i + 1] not in pids:
                continue
            j = i + 1
            while j + 2 < len(b) and b[j] in pids:
                name, dec = pids[b[j]]
                out.setdefault(name, dec(b[j + 1], b[j + 2]))
                j += 3
            break
    return out


def mode01_answered(lines):
    """True when any ECU gave a positive Mode 01 reply (0x41) to 0100, in any reply format."""
    return any(
        b and any(b[i] == 0x41 and b[i + 1] == 0x00 for i in range(len(b) - 1))
        for b in (_reply_bytes(l) for l in lines)  # noqa: E741
    )
