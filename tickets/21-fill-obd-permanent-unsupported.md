id: 21
title: fill-obd must not pass "No permanent codes" when the car has no Mode 0A
release: 0.1
status: todo
depends_on: none

## Scope
Found on a 2009 Nissan Pathfinder test drive (2026-12-12). The scan says `permanent codes not supported (no ECU
answered Mode 0A; cars before about 2010 don't have it)` (`capture/scan.py`, `NOT_SUPPORTED_0A`), but
`scorecard fill-obd` falls through to the last branch in `purchase/scorecard.py` (about line 583) and sets
`permanent_codes` to pass, "none". A hand fix to n/a is overwritten on the next `fill-obd`. Unknown is never "none".

Set `permanent_codes` to `na` ("not supported on this car: no Mode 0A") when the scan records Mode 0A as
unsupported, and keep it there on later fills.

## Done when
A fixture scan with no Mode 0A reply fills `permanent_codes` as `na` with that detail, on the first fill and on a
second fill from another such scan; a car that answers 0A with no codes still passes.
