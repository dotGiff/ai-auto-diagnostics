id: 4b
title: Own OBD decoders (drop python-OBD)
release: 0.1
status: done (qa passed 2026-12-08)
depends_on: 4

## Scope
- Replace the python-OBD bridge in `autodiag scan` with our own decoders on the guarded session: readiness (01 01),
  live values and freeze frame (reuse `capture/log.py`'s PID table), Mode 06 test, unit and scaling tables.
- Golden fixtures first: record python-OBD's decoded output on the existing fake replies, match ours field by field,
  then delete `adapter/obd_bridge.py`, `adapter/protocol_autodiag.py`, the `obd` extra and the port reopen in `clear`.
- Generic code titles: OBDex (github.com/foerbsnavi/OBDex, data CC0-1.0), `code` and English `title` only, no
  descriptions or repair text (owner, 2026-12-08). Pin the OBDex commit; add a NOTICE naming the source, its CC0
  licence and that titles follow SAE J2012. Small script to rebuild the bundled file from a pinned OBDex release.
- License reason: python-OBD is GPL-2.0; this project is MIT (owner, 2026-12-08).

- Clear and scan: take the ECU roster from who answered 0100 and treat 03/07 as unknown unless every ECU on it
  answered (today one answering ECU is enough; qa 2026-12-08).

## Done when
`scan` output matches the golden fixtures with python-OBD uninstalled, and nothing in the repo imports `obd`.
