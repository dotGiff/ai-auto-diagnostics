---
id: 51
title: "fix-check, cold and catalyst say things the data doesn't support"
release: next
status: done 2026-12-30
depends_on: none
---
## Why
Three wrong or silent answers seen on a real car.

## Scope
1. `fix-check` judges an O2 sensor code by its own sensor. Today P2195 (bank 1 sensor 1) "didn't hold" because of failed
   tests on other sensors: the entry uses Mode 06 MIDs 0x01 to 0x10 for every O2 code. Same check for heater codes.
2. `cold` takes the crank time's precision from the log's real row spacing, not "within one sample (< 1 s crank)" from
   rows about 10 s apart. It doesn't call trims "within normal" while the fuel system reports closed loop with a fault,
   or a bank's front sensor reads nothing.
3. `catalyst` keeps its rule for steady cruise, and names a newer drive it passed over and why.

## Done when
- Each case has a test on made-up data that fails before the fix.
- Existing results for logs with normal row spacing and no fault are unchanged.
