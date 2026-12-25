---
id: 46
title: Drive auto's check budget on a real clock, and key-off cycles in the charging log
release: next
status: built 2026-12-24 on the fake truck; not tried on a real car
depends_on: 44
---
## Why
Found while building ticket 44, by reading the code. Neither has been seen on a car.

## Scope
1. **Paced checks use up the charger budget.** In `src/autodiag/drive/auto.py`, `_charger_checks` leaves the paced
   checks out by looking for the same time in `self.paced` and `self.confirms`. The two times come from separate
   `now()` calls, so on a real clock they never match, and every paced check counts against what a charger's new
   voltage levels may spend. This was there before ticket 44. Fix: record which confirms were paced, not two times
   to compare. A check can add more than one confirm (`g.asked`); all of them are paced. The saved state file must
   still load when it comes from an older version.
2. **Key-off cycles in the charging log are slow.** `src/autodiag/capture/charging_log.py` retries `connect()` 5 s
   after each failure. On a car that isn't known to be CAN, each retry now also tries protocol 2, which can hold up
   the battery voltage rows for about 7 s and sends `ATSP2` then `ATSP0` each time. Fix: find the key turning on
   without the full second try every cycle, and still connect to a truck the search misses.

## Done when
- A test with a clock that moves on every call shows paced checks left out of the charger budget; it fails on the old code.
- A test shows the longest gap between battery voltage rows with the key off, before and after.
- A fake truck the search misses still gets connected during a charging log once its key is on.
- Cars found by the search send the same requests as before.
