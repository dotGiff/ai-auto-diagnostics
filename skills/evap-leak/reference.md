# evap-leak reference

## Two-row tests
Some cars send one Mode 06 test as two rows: the same value, with limits that meet at one number (for example
−1,992.5 Pa). Read raw, one row always "fails". `autodiag evap scan` shows the pair as one test that passes at or
below that number: −2,400 Pa passes, −519 Pa fails.

## Worked case: P0455 / P0457 on a V6 with a capless filler (unresolved)
This case shows how the data was read and what is still untested, not a solved fix.

**History.** Bought with an evap leak, stalling, and codes cleared by the seller. The purge valve was stuck open
(rich, low-RPM stalling): replaced, and the stalling stopped. The purge quick-connect and the purge valve connector
were missing their locking clips: repaired. The fitting was dealer-only and a related hose discontinued, which cost
two wasted trips to parts stores. Since then P0457 confirmed and pending, P0455 and P0457 permanent, and evap the
only incomplete monitor.

| Item | Value | Reading |
|---|---|---|
| 0.090" test (0x3A) | about −520 Pa on two scans; must reach −1,992.5 Pa | Pulled only about a quarter of the vacuum it needs: a big leak, or not sealing (vent or filler) |
| 0.020" test (0x3C) | all zeros | Not run; not a pass |
| Purge commanded | 0 to 97% | Purge commanded normally |
| Tank pressure during purge | about −380 to −460 Pa | The purge valve flows; some vacuum reaches the tank side |
| Fuel level | 78 to 86% on one drive (too full), 36 to 46% on the next | The first drive couldn't count for the monitor |
`autodiag evap` on this data: `scan` says 0.090" FAIL, "reached 26% of the vacuum it needs"; `log` finds a dozen
purge windows over half an hour and says "big leak downstream"; `monitor` says incomplete, cleared after the last
scan, and the 0.090" test re-ran between scans and failed again.

**What was done, and what it proved.**
- Spray and wiggle at the purge quick-connect and the purge valve hose ends: the hits were spray drift onto the
  brake booster port, an **intake** leak. This tested nothing on the evap side. Lesson: a leak hunt doesn't find
  evap leaks.
- Codes cleared at the owner's request **without a repair**. The permanent codes stay until the evap monitor
  passes; the clear only restarted the wait.

**Planned order (untested).**
1. Capless filler cleaning (free, 2 min). Ask first whether it was ever done.
2. Let the monitor re-run: 6+ h cold soak, tank ¼ to ¾, a normal drive; re-scan the 0.090" and 0.020" tests and
   look for pending P0455/P0457.
3. Still failing: a shop smoke test (about $100 to 150), intake and evap in one visit. Alternative: a capless filler
   neck (about $70 to 200).
4. Never checked: the purge line between the purge valve and the canister; the canister, vent valve and lines at
   the tank (needs ramps or stands). The vent valve is a common suspect on this make in general, **not verified on
   this car**.
