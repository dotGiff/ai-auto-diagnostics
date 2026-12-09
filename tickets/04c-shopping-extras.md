id: 4c
title: Car shopping extras
release: 0.1
status: todo
depends_on: 4b

## Scope (owner, 2026-12-08)
- Monitor run counts (Mode 09 IUPR, 0908 and 090B) with a plain flag when counts are low for the car's age (codes
  recently cleared).
- ECU name (090A); CVN shown per ECU so a reflash can be spotted later.
- Odometer (01 A6, newer cars), total engine run time (01 7F), time run with the light on (01 4D), this-drive monitor
  status (01 41), fuel type (01 51), OBD standard (01 1C).
- A list of every Mode 01 value the car says it supports, saved with the scan.
- All read-only through the guard; values missing on older cars say "not supported", never an error.

## Done when
`autodiag scan` on the fake adapter saves and shows each new item, and the purchase scorecard (slice 6) can read them.
