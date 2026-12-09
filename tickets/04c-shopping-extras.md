id: 4c
title: Car shopping extras
release: 0.1
status: done (qa passed 2026-12-08)
depends_on: 4b

## Scope (owner, 2026-12-08: "I don't want to miss any information, it can all be useful at some point")
- Read everything the car offers: walk the support bitmaps and read every supported Mode 01 value, every supported
  Mode 09 item and every supported Mode 06 test, not a fixed list. Save the raw reply bytes for each, so anything we
  can't decode yet can be decoded later from the saved scan without the car.
- Decode all standard Mode 01 values (SAE J1979 table) and Mode 09 items; undecoded ones show as raw, never dropped.
- Monitor run counts (Mode 09 IUPR, 0908 and 090B) with a plain flag when counts are low for the car's age (counters reset: reflash, replaced
  computer or power loss; clearing codes does not reset them).
- ECU name (090A); CVN shown per ECU so a reflash can be spotted later.
- Odometer (01 A6, newer cars), total engine run time (01 7F), time run with the light on (01 4D), this-drive monitor
  status (01 41), fuel type (01 51), OBD standard (01 1C).
- The list of everything the car says it supports, saved with the scan.
- All read-only through the guard; values missing on older cars say "not supported", never an error.

## Done when
`autodiag scan` on the fake adapter reads and saves every supported value (raw plus decoded), shows each new item, and the purchase scorecard (slice 6) can read them.
