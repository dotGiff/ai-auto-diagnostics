---
id: 42
title: GM Class 2 scaling: named reads and Mode 06 pass/fail
release: 0.3
status: Mode 06 and two published formulas built 2026-12-24; scan-tool comparison on a real truck still to do
depends_on: 39, 40
---
## Why
Ticket 39 shows trans temp, TCC, oil life and Class 2 Mode 06 as raw hex. A buyer needs degrees, percent and a pass
or fail per Mode 06 test.

## Scope
1. Scale `22 1940`, `22 1110`, `$3C 6D` from a real truck's values (ticket 40 probe) against what the dash or a
   known tool shows; cite the source of each formula.
2. Class 2 Mode 06: per component ID scaling, signedness and limit type from GM's free PDF, test by test; grade
   pass or fail only for the ones decoded with confidence, raw for the rest.

## Rules
As ticket 38. Fixtures made up.

## Done when
- Fake-truck tests for each decoded value; one real truck agrees.

## Notes
- 2026-12-24: item 2 is built from GM's document (rev3, no model years named). A 0 under a minimum gets no verdict,
  since the document doesn't say how a cleared result reads. A 0 under a maximum counts as a pass: check that on a
  real truck after a clear. Item 1 and the real truck check are still open.

## Real truck, 2026-12-24
**Named reads (item 1, still open).** The dash has no transmission temperature or oil life, and there was no scan tool.

`22 1940` rises with engine heat, and raw minus 40 in C is plausible but not confirmed. `22 1110` was only read parked, so
it still needs a read at steady highway speed. `$3C 6D` barely moved. The truck's own frames, codes and readings stay out of this public repo.
Superseded the same day by the published formulas below: only the converter clutch and `$3C 6D` stay raw.

**Mode 06 (item 2).** Decoded on a real truck; some records got no verdict.
1. **TID 02 CID 31 (purge leak, vacuum) looks wrongly scaled.** A small positive raw value and limit are shown as
   about -3270 inH2O. `class2_mode06.py` has it unsigned; its neighbours CID 12, 20 and 26 are `signed=True`. Signed gives
   believable numbers. Check GM's document, then this row and the other unsigned `VACUUM`, `INDEX` and `DECAY`
   rows (52, 60, 66, 71). This result's verdict doesn't change, but the numbers shown are wrong.
2. **Wrong names in "Every supported value".** The same scan lists TID 02, 06, 07 and 0C as CAN oxygen sensor monitors
   ("O2 Sensor Monitor Bank 1 - Sensor 2"), because `obd_values.py` looks the TID up in `MID_NAMES`. On J1850 they are
   EVAP, oxygen sensor heater, EGR and catalyst. Use the Class 2 names there.
3. Not in GM's document, seen here: TID 02 CID 84, 90, 91, B0, C0, C6. TID 07 CID 0C and 0D: listed both as a maximum and
   as a minimum. Leave all without a verdict.
4. Not compared with another tool, and not checked after a clear.

## Left to do, one reading at a time
Each is done when its value is shown in real units, with the source or the comparison behind it named.
- [x] **Transmission temperature (`22 1940`), formula.** Raw minus 40 in C, one byte. ScanGauge's GM VPW page
  (scangauge.com/x-gauge-commands/gm-specific-vpw/) lists the request and the Fahrenheit form of it, and leaves out the
  Allison transmission. OBD2 Australia (obd2australia.com.au/auto-transmission-temperature-pids/) gives A-40.
- [x] **Oil life (`22 119F`), formula.** Raw x 100 / 255 in percent, one byte. ScanGauge's GM VPW page lists the request and
  a scale that works out to the same; a Torque forum post (torque-bhp.com, "ScanGauge 2 PID input for OLM") gives it directly.
- [ ] **Both, compared with a scan tool.** Transmission temperature cold and warm, oil life once. Until then the name
  says "not yet checked against a scan tool" everywhere the value is shown.
- [ ] **Converter clutch (`22 1110`).** Read it at steady highway speed, clutch locked and unlocked, next to a scan tool.
  No published length or formula found, so it stays raw.
- [ ] **Data block `3C 6D`.** Reported as oil life, but no source explains its number, and oil life is read by `22 119F`.
  Stays raw. Compare with a scan tool, or read it before and after an oil life reset.
