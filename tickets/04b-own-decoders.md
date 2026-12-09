id: 4b
title: Own OBD decoders (drop python-OBD)
release: 0.1
status: todo
depends_on: 4

## Scope
- Replace the python-OBD bridge in `autodiag scan` with our own decoders on the guarded session: readiness (01 01),
  live values and freeze frame (reuse `capture/log.py`'s PID table), Mode 06 test, unit and scaling tables.
- Golden fixtures first: record python-OBD's decoded output on the existing fake replies, match ours field by field,
  then delete `adapter/obd_bridge.py`, `adapter/protocol_autodiag.py`, the `obd` extra and the port reopen in `clear`.
- Generic code titles: from a source we may bundle (research 2026-12-08: OBDex titles, CC0, with a NOTICE, or our
  own titles for the common codes). Owner picks the source before this starts.
- License reason: python-OBD is GPL-2.0; this project is MIT (owner, 2026-12-08).

## Done when
`scan` output matches the golden fixtures with python-OBD uninstalled, and nothing in the repo imports `obd`.
