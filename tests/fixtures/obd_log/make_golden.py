"""Record what the logger sends and writes on the fake car (tests/test_capture.py's FakeCar), to compare later
versions against. Pinned in the old car-diag repo before its issue #82 (enhanced columns) and carried over
unchanged: the ported logger must send and write exactly this. To re-pin (only on purpose), from the repo root:

  AUTODIAG_VOICE=0 PYTHONPATH=src:tests python tests/fixtures/obd_log/make_golden.py

Writes golden_off.json: per scenario, every command sent (AT and OBD) and the CSV with the wall column blanked
(it is the real clock) and without the `read` column, which ticket 47 added: the rest must stay as pinned. Never run
it to "fix" a failing comparison: that would hide a change.
"""

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
import test_capture as tc  # noqa: E402

SCENARIOS = {
    "warm_idle_sedan": dict(name="warm_idle", secs=30, supported=tc.SEDAN, sc=lambda t: {}),
    "warm_idle_narrowband": dict(name="warm_idle", secs=30, supported=tc.NARROWBAND, sc=lambda t: {}),
    "drive_sedan_codes": dict(
        name="test_drive_1200",
        secs=150,
        supported=tc.SEDAN,
        sc=lambda t: (
            {"mil": True, "count": 1, "stored": ["P0301"], "pending": ["P0301", "7E9:U0100"]} if t >= 60 else {}
        ),
    ),
    "drive_six_both": dict(name="test_drive_1200", secs=45, supported=tc.SIX_BOTH, sc=lambda t: {}),
}


def blank_wall(text):
    lines = text.splitlines()
    assert lines[0].endswith(",read"), "`read` is the last column"
    lines = [ln.rpartition(",")[0] for ln in lines]
    head = lines[0].split(",")
    i = head.index("wall")
    out = [lines[0]]
    for ln in lines[1:]:
        c = ln.split(",")
        c[i] = ""
        out.append(",".join(c))
    return out


def record(s):
    """(sent, csv lines with wall blanked, capture new_codes) for one scenario."""
    with tempfile.TemporaryDirectory() as d:
        log, car = tc.run_drive(d, s["sc"], secs=s["secs"], name=s["name"], supported=s["supported"])
        caps = [c.get("new_codes") for c in tc.caps(log)]
        return car.sent, blank_wall(log.read_text(encoding="utf-8")), caps


if __name__ == "__main__":
    out = {}
    for k, s in SCENARIOS.items():
        sent, rows, caps = record(s)
        out[k] = {"sent": sent, "csv": rows, "captures": caps}
    (HERE / "golden_off.json").write_text(json.dumps(out, separators=(",", ":")) + "\n", encoding="utf-8")
    print({k: (len(v["sent"]), len(v["csv"])) for k, v in out.items()})
