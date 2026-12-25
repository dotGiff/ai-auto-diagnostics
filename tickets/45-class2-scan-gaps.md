---
id: 45
title: Scan, VIN check, trend and log gaps on GM Class 2 trucks
release: next
status: built 2026-12-24 on the fake truck; real truck checks still to do
depends_on: 38, 44
---
## Why
Once connected to a real GMT800 truck (2026-12-24), a scan ran to the end, but these parts were wrong or missing.

## Scope
1. **The VIN check never runs.** The engine computer refuses Mode 09 (`7F 09 02 11`), so `vin_check.check` gets no VIN
   and skips. The same computer gives its VIN through `3C 01` to `3C 03`, which `scan --modules` reads later. Risk: a
   scan with the wrong `--vehicle` is saved in another car's folder, and `clear` goes ahead on a car it could
   not check. Fix: on protocol 2 with a GM profile, when Mode 09 gives no VIN, read `3C 01-03` from the
   PCM through the profile's named reads and check that, before anything is saved. Callers: `capture/scan.py` (the
   `0902` read), `commands/module.py` (`check_car`), and the clear path. The probe (`class2_probe.py`) must still never
   save VIN blocks.
2. **A full VIN is printed.** `scan --modules` and `module read` print `VIN, part 1` to `part 3` whole. The house rule
   is last 6 only. Mask parts 1 and 2 on screen (`makes/gm.py:73-75`,
   text rows), and check `--json` output too (not tried).
3. **"Stored: no ECU answered (codes unknown)" on a truck with no codes.** Mode 03 gave `NO DATA`; the same ECU answered
   07 with zero codes and `01 01` said 0 codes, lamp off. Check SAE J1979 on whether a non-CAN ECU may stay silent to 03
   with no codes. If so, say "none reported" only when `01 01` from that ECU says 0; otherwise keep "unknown".
4. **`trend` ignores the scan.** It said "0 scan dates" with a full scan saved. `analysis/trend.py` `collect_scans` reads
   only `mode06`, which is empty here; the results are in `mode06_class2`. Trend the graded ones by TID and CID, or say
   why the scan was not used.
5. **`trend` prints the same "Skipped scan ..." line twice** for one stopped scan.
6. **Drive log.** 18 PIDs took about 3.1 s a row (0.3 Hz), against 10.4 kbit/s and one PID a request. Read RPM, speed
   and throttle more often and slow ones (temperatures, codes) less. PID 42 is not supported, so battery voltage was
   blank all drive: consider `ATRV` every few rows.

## Rules
Read only. Fixtures are made up, never a real car's data. No full VIN in output, tests or tickets.

## Done when
- Fake Class 2 car, Mode 09 refused, `3C` VIN present: the right folder passes; the wrong folder ends in
  `vin_mismatch`, exit 5, nothing saved.
- No command prints more than the last 6 VIN characters.
- Tests cover 03 silent with a count of 0, and 03 silent with a count above 0 (still "unknown").
- `trend` uses a Class 2 scan, and names a skipped scan once.
- The log on a fake J1850 car reads RPM and speed at least twice as often as now, and has voltage.
