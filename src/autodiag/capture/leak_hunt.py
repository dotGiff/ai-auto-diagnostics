"""Vacuum-leak hunt: watch short-term fuel trims at idle and speak when they drop sharply (carb cleaner drawn into
a leak makes the engine go rich, so STFT falls). Ported from the old repo's leak_hunt.py; `autodiag leak-hunt` runs it.

Logs every sample and event to <vehicle>/logs/YYYY-MM-DD_HHMM_leak_hunt.csv. Read-only (Mode 01 only). Speaks through
voice.say_cue; with no voice it prints a `CUE` line with a terminal bell.
"""

import csv
import datetime as dt
import statistics as st
import sys
import time
from collections import deque
from pathlib import Path

from autodiag import home
from autodiag.adapter.session import connect, hexbytes, no_ecu_text
from autodiag.capture.log import chunks, flatten, pids_per_request, query, supported
from autodiag.voice import say_cue

DROP = 8.0  # % below rolling baseline that counts as a hit
LDROP = 0.035  # lambda drop below baseline that counts as a hit (works even when STFT is pinned)
COOLDOWN = 5.0  # s between announcements


def say(msg):
    say_cue(msg)  # prints `CUE HH:MM:SS msg`, then speaks it when voice is on (#103)


def run(e, vehicle_dir, minutes=30.0, place=None, opened=None):
    """Hunt for `minutes` on an open adapter; the caller closes it. Returns (log path, rows written, hits). place():
    (the folder, the file or None for the usual name), asked once the car is known to have what this needs. opened(the
    log): told once it is there."""
    e.cmd("ATH1")
    first = connect(e)
    need = [0x0C, 0x10, 0x06, 0x08, 0x34, 0x38]  # rpm, MAF, STFT B1/B2, wideband λ B1/B2
    missing = [f"{p:02X}" for p in need if p not in supported(e)]
    if missing and not hexbytes(first):
        sys.exit(f"{' '.join(no_ecu_text(e))} Last reply: {first}.")
    if missing:  # without these it could never call a hit: say so instead of logging nothing (#39)
        sys.exit(
            f"leak hunt needs PIDs {' '.join(f'{p:02X}' for p in need)}; this car doesn't report "
            f"{' '.join(missing)}. Run `autodiag log` instead and read STFT around each spray."
        )
    per = pids_per_request(e.cmd("0100", wait=2))  # 1 on J1850 / ISO 9141 / KWP, 6 on CAN
    vehicle_dir, out = place() if place else (vehicle_dir, None)
    out = out or Path(vehicle_dir) / "logs" / f"{dt.datetime.now():%Y-%m-%d_%H%M}_leak_hunt.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    f, path = home.open_new(out, newline="")  # _2, _3 ... on a same-minute restart: never overwrite
    if opened:
        opened(path)
    rows = hits = 0
    hist1, hist2, histm, hl1, hl2 = (deque(maxlen=40) for _ in range(5))  # ~10 s of baseline
    last_alert, low1, low2, quiet_until = 0, 0, 0, 0
    say("Leak detector ready")
    print(f"Logging to {path}")
    t0 = time.time()
    with f:
        w = csv.writer(f)
        w.writerow(["t_s", "wall", "rpm", "maf_gps", "stft1", "lam1", "stft2", "lam2", "base1", "base2", "event"])
        while time.time() - t0 < minutes * 60:
            r = flatten({k: v for c in chunks(need, per) for k, v in query(e, c).items()})
            s1, s2 = r.get("stft1_pct"), r.get("stft2_pct")
            l1, l2 = r.get("b1s1_lambda"), r.get("b2s1_lambda")
            if None in (s1, s2, l1, l2):
                continue
            bl1 = st.median(hl1) if len(hl1) >= 12 else None
            bl2 = st.median(hl2) if len(hl2) >= 12 else None
            b1 = st.median(hist1) if len(hist1) >= 12 else None
            b2 = st.median(hist2) if len(hist2) >= 12 else None
            m = r.get("maf_gps") or 0
            bm = st.median(histm) if len(histm) >= 12 else None
            histm.append(m)
            # airflow jump (fan/idle-up cycle, throttle opening) -> not a leak signal; ignore and don't learn
            if bm is not None and abs(m - bm) > 0.25 * bm:
                quiet_until = time.time() + 8  # trims take a few seconds to recover after the cycle
            quiet = time.time() < quiet_until
            hit1 = not quiet and ((b1 is not None and s1 < b1 - DROP) or (bl1 is not None and l1 < bl1 - LDROP))
            hit2 = not quiet and ((b2 is not None and s2 < b2 - DROP) or (bl2 is not None and l2 < bl2 - LDROP))
            low1 = low1 + 1 if hit1 else 0
            low2 = low2 + 1 if hit2 else 0
            event = ""
            if (low1 >= 2 or low2 >= 2) and time.time() - last_alert > COOLDOWN:
                banks = " and ".join(b for b, lo in (("bank 1", low1), ("bank 2", low2)) if lo >= 2)
                event = f"HIT {banks} stft {s1}/{s2} (base {b1}/{b2}) lambda {l1}/{l2} (base {bl1}/{bl2})"
                say(f"Hit. {banks}")
                hits += 1
                last_alert = time.time()
            # only feed baseline when not in a hit, so a sustained leak response doesn't become the new normal
            if not low1 and not quiet:
                hist1.append(s1)
                hl1.append(l1)
            if not low2 and not quiet:
                hist2.append(s2)
                hl2.append(l2)
            if quiet:
                event = event or "fan-cycle"
            w.writerow(
                [
                    f"{time.time() - t0:.1f}",
                    dt.datetime.now().strftime("%H:%M:%S"),
                    r.get("rpm"),
                    r.get("maf_gps"),
                    s1,
                    l1,
                    s2,
                    l2,
                    b1 if b1 is None else round(b1, 1),
                    b2 if b2 is None else round(b2, 1),
                    event,
                ]
            )
            f.flush()
            rows += 1
            if event:
                print(dt.datetime.now().strftime("%H:%M:%S"), event)
    say("Leak detector stopped")
    return path, rows, hits
