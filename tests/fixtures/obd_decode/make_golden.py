"""Record what python-OBD 0.7.3 decoded, so autodiag's own decoders can be held to it field by field.

Run once with python-OBD installed (it was the optional `[obd]` extra until ticket 4b removed it), from the repo
root:

  pip install obd==0.7.3
  AUTODIAG_VOICE=0 PYTHONPATH=src:tests python tests/fixtures/obd_decode/make_golden.py

Writes, next to this file:
  decoders.json   python-OBD's decoded value for sample bytes: every unit/scaling ID, every PID `autodiag scan`
                  reads (live and freeze frame), readiness (01 01), fuel system status, the freeze-frame code and
                  Mode 06 test records.
  scan_<car>.md / scan_<car>.json   `autodiag scan` (the python-OBD version) on each car in tests/golden_cars.py.

Never run it to "fix" a failing comparison: that would hide a change. This script is deleted with python-OBD; it
stays in the git history at the commit that added the fixtures.
"""

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

import obd  # noqa: E402
from obd.decoders import monitor  # noqa: E402
from obd.UnitsAndScaling import UAS_IDS  # noqa: E402

import golden_cars  # noqa: E402
from autodiag import scan_data as sd  # noqa: E402
from autodiag.adapter import session  # noqa: E402
from autodiag.capture import scan as scan_mod  # noqa: E402
from fake_car import FakeCar  # noqa: E402

STAMP = "2026-12-08_1200"


class Msg:
    def __init__(self, data):
        self.data = bytearray(data)


def qty(v):
    """str(value) (what the .md prints) and the .json's {"value", "units"}."""
    return {"str": str(v), **sd._qty(v)}


def decode(cmd, payload):
    """One python-OBD command's decoder on a reply payload, padded or cut to its size as python-OBD does."""
    d = list(payload)
    if cmd.bytes > 0:
        d = (d + [0] * cmd.bytes)[: cmd.bytes]
    return cmd.decode([Msg(d)])


ONE = [[0x00], [0x01], [0x28], [0x7F], [0x80], [0xC8], [0xFF]]
TWO = [[0, 0], [0, 1], [0, 7], [0x0A, 0x8A], [0x12, 0x34], [0x7F, 0xFF], [0x80, 0], [0xFD, 0xF6], [0xFF, 0xFF]]
LIVE = list(sd.PID_DESC)
FREEZE = list(sd.FREEZE_PIDS)
STATUS_SAMPLES = [
    "00 00 00 00",
    "83 27 E5 84",
    "00 0F EB 40",
    "81 07 65 21",
    "FF FF FF FF",
    "7F 77 FF FF",
    "80 08 FF 00",
    "01 70 00 FF",
]
FUEL_SAMPLES = ["00 00", "01 00", "02 04", "04 08", "08 10", "10 00", "20 00", "03 00", "00 02", "02 02", "40 80"]
DTC_SAMPLES = ["00 00", "04 20", "01 33", "C1 00", "41 23", "81 00", "D2 34", "07 00", "11 11"]
MONITOR_SAMPLES = [
    ["01 85 10 00 16 00 00 01 2C", "01 01 0A 0E 66 00 00 FF FF", "01 86 50 00 01 00 00 00 02", "00 00"],
    ["02 85 10 00 0A 00 00 01 2C", "02 05 10 00 30 00 00 00 C8", "02 85 10 00 14 00 00 01 2C"],
    ["3A 80 FE FD F6 F8 36 7F FF", "3A 81 FE 00 00 00 00 00 00", "3A 82 FE FD F6 80 00 F8 36"],
    ["A2 0C 24 00 03 00 00 FF FF", "A2 0B 24 00 00 00 00 FF FF", "A2 0A 01 00 01 00 00 00 02"],
    ["21 0D 24 00 01 00 00 00 02", "21 0C 24 00 02 00 00 00 03"],
]


def hexes(s):
    return [int(t, 16) for t in s.split()]


def decoders():
    C = obd.commands
    out = {"python_obd": obd.__version__, "uas": {}, "pids": {}, "status": [], "fuel_status": [], "freeze_dtc": []}
    out["monitor"] = []
    for uid in sorted(UAS_IDS):
        out["uas"][f"{uid:02X}"] = [{"bytes": b, **qty(UAS_IDS[uid](bytearray(b)))} for b in ONE + TWO]
    for name in LIVE + ["DTC_" + n for n in FREEZE]:
        cmd = C[name]
        n = max(cmd.bytes - 2, 1)
        samples = ONE if n == 1 else TWO
        rows = []
        for b in samples:
            c = cmd.command.decode()
            payload = [int(c[:2], 16) + 0x40, int(c[2:], 16)] + b  # mode 02: python-OBD read no frame byte
            rows.append({"bytes": b, **qty(decode(cmd, payload))})
        out["pids"][name] = {"command": cmd.command.decode(), "desc": cmd.desc, "samples": rows}
    for s in STATUS_SAMPLES:
        st = decode(C.STATUS, [0x41, 0x01] + hexes(s))
        # python-OBD also keyed the reserved bit (byte C bit 4) as None; set, the scan crashed on it. Not recorded.
        reserved = st.__dict__.pop(None, None)
        rec = sd.new_scan(STAMP)
        sd.set_status(rec, st)
        lines = [f"MIL (check engine light): {'ON' if st.MIL else 'off'}   DTC count: {st.DTC_count}"]
        lines += [
            f"  {k:32s} {'complete' if t.complete else 'INCOMPLETE'}"
            for k, t in vars(st).items()
            if getattr(t, "available", False)
        ]
        out["status"].append(
            {
                "bytes": s,
                "reserved_bit": bool(getattr(reserved, "available", False)),
                "lines": lines,
                "mil": rec["mil"],
                "dtc_count": rec["dtc_count"],
                "ignition": rec["ignition"],
                "readiness": rec["readiness"],
            }
        )
    for s in FUEL_SAMPLES:
        out["fuel_status"].append({"bytes": s, **qty(decode(C.FUEL_STATUS, [0x41, 0x03] + hexes(s)))})
    for s in DTC_SAMPLES:
        v = decode(C.FREEZE_DTC, [0x41, 0x02] + hexes(s))
        out["freeze_dtc"].append({"bytes": s, "str": str(v), "code": v[0] if v else None})
    for recs in MONITOR_SAMPLES:
        raw = [0x46] + hexes(" ".join(recs))
        mon = monitor([Msg(raw)])
        out["monitor"].append(
            {
                "data": " ".join(recs),
                "uas": {f"{k:02X}": v for k, v in sd.mode06_uas(raw).items()},
                "tests": [
                    {"tid": t.tid, "desc": t.desc, "value": str(t.value), "min": str(t.min), "max": str(t.max)}
                    for t in mon.tests
                ],
            }
        )
    return out


def scan(name, car):
    fake = FakeCar(car)
    e = session.Elm(fake, fake.port, 38400)
    python_obd = []

    def port(*a, **k):
        p = FakeCar(car)
        python_obd.append(p)
        return p

    with (
        tempfile.TemporaryDirectory() as t,
        mock.patch("serial.serial_for_url", port),
        mock.patch("obd.elm327.time.sleep"),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        md, js = scan_mod.scan(e, Path(t), stamp=STAMP)
        (HERE / f"scan_{name}.md").write_text(md.read_text(encoding="utf-8"), encoding="utf-8")
        (HERE / f"scan_{name}.json").write_text(js.read_text(encoding="utf-8"), encoding="utf-8")
    return [c for p in python_obd for c in p.written]


def dump(obj, pad=""):
    """JSON with one sample (a dict or a list of dicts' rows) per line: readable diffs, small file."""
    if isinstance(obj, dict) and any(isinstance(v, (dict, list)) for v in obj.values()):
        items = [f"{pad} {json.dumps(k)}: {dump(v, pad + ' ')}" for k, v in obj.items()]
        return "{\n" + ",\n".join(items) + f"\n{pad}}}"
    if isinstance(obj, list) and any(isinstance(v, (dict, list)) for v in obj):
        return "[\n" + ",\n".join(f"{pad} {json.dumps(v, ensure_ascii=False)}" for v in obj) + f"\n{pad}]"
    return json.dumps(obj, ensure_ascii=False)


def main():
    (HERE / "decoders.json").write_text(dump(decoders()) + "\n", encoding="utf-8")
    sent = {name: scan(name, car) for name, car in golden_cars.SCENARIOS.items()}
    (HERE / "python_obd_sent.json").write_text(json.dumps(sent, indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {HERE}")


if __name__ == "__main__":
    main()
