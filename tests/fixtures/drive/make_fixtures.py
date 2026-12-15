#!/usr/bin/env python3
"""MADE-UP drive logs for the drive clock, watcher and `autodiag drive` tests (no real car's data).

Every row is generated: a made-up date (2099-01-01), wall clock 10:00:00 at t_s 0, round speeds and engine values.
The tests call these functions to write their CSVs into a temp folder; nothing is committed. To look at one:

    python tests/fixtures/drive/make_fixtures.py <out-dir>
"""

import csv
import sys
from pathlib import Path


def wall(t):
    hh, rem = divmod(int(36000 + t), 3600)
    return f"{hh:02d}:{rem // 60:02d}:{rem % 60:02d}"


def idle_then_drive(path, idle_s=1200, drive_s=600, park_s=0, rate=2.0, every=4, light=(300, 360), speed_col=True):
    """A drive log: idle_s parked at idle (speed 0), drive_s of driving with a stop at a light (`light`, seconds
    after the first move; a list for several), then park_s parked with the logger still running. Speed is read every
    `every`th row and blank between (the forward-fill case). Wall clock 10:00:00 at t_s 0."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["t_s", "wall", "rpm"] + (["speed_kph"] if speed_col else []))
        n = int((idle_s + drive_s + park_s) * rate) + 1
        lights = light if isinstance(light, list) else [light]
        for i in range(n):
            t = i / rate
            d = t - idle_s
            kph = 50 if drive_s > 0 and 0 <= d < drive_s and not any(a <= d < b for a, b in lights) else 0
            row = [f"{t:.2f}", wall(t), 750 if kph == 0 else 2000]
            if speed_col:
                row.append(kph if i % every == 0 else "")
            w.writerow(row)


REPLAY_COLUMNS = ["t_s", "wall", "rpm", "coolant_C", "speed_kph", "module_V"]


def replay_rows(start_t=0.0, secs=120, rate=2.0, hot_from=60):
    """Rows for a watcher replay: a made-up car driving at 50 km/h, coolant 90 C until `hot_from` s, then 115 C
    (an overheating ALERT). Returns lists in REPLAY_COLUMNS order."""
    out = []
    for i in range(int(secs * rate)):
        t = start_t + i / rate
        out.append([f"{t:.2f}", wall(t), 2000, 115 if t - start_t >= hot_from else 90, 50, 14.2])
    return out


def replay_drive(path, **kw):
    """A whole replay drive log (header and rows)."""
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REPLAY_COLUMNS)
        w.writerows(replay_rows(**kw))


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    out.mkdir(parents=True, exist_ok=True)
    idle_then_drive(out / "2099-01-01_test_drive_1000.csv")
    replay_drive(out / "2099-01-01_test_drive_1100.csv")
    print(f"wrote 2 made-up drive logs to {out}")
