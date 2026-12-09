# Golden fixtures: python-OBD's decoded output

Recorded on 2026-12-08 with python-OBD 0.7.3 (GPL-2.0, the old optional `[obd]` extra) by `make_golden.py`, before
ticket 4b replaced it with autodiag's own decoders. The script is in the git history at the commit that added these
files; it was deleted with python-OBD.

| File | What python-OBD produced |
|---|---|
| `decoders.json` | The decoded value (printed text and the scan `.json` value and units) for sample bytes: every unit/scaling ID, every PID `autodiag scan` reads live and in the freeze frame, readiness (01 01), fuel system status, the freeze-frame code and Mode 06 records. |
| `scan_<car>.md`, `scan_<car>.json` | `autodiag scan` (the python-OBD version) on each synthetic car in `tests/golden_cars.py`. |
| `python_obd_sent.json` | Every command python-OBD sent during those scans, for reference. |

`tests/test_obd_decode.py` holds autodiag's decoders to these field by field. Where autodiag deliberately differs,
the test says so by name (for example, freeze-frame code titles now come from OBDex). Never re-record to make a
failing comparison pass.

All data is synthetic: the VIN is a made-up example, and no value comes from a real car.
