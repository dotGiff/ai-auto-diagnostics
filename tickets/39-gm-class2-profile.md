---
id: 39
title: GM Class 2 make profile (reads) for GMT800 trucks
release: 0.3
status: built; real truck scan done 2026-12-24 with faults; 38 and 44 are built, repeat the scan
depends_on: 38
---
## Why
For a used GM truck the most useful checks are hidden codes in other modules (ABS, airbag, body, cluster) and
transmission health. None of that is in the generic scan.

## Scope
1. `makes/gm.py` with a Class 2 profile, picked by VIN (GM WMIs) plus protocol J1850 VPW. Modules: PCM 10, EBCM 28
   (try 29 too), SDM 58, BCM 40, IPC 60, HVAC 99. Addresses that don't answer are reported "no answer", not an error.
2. `scan --modules`: `$19 D2 FF 00` per module, codes with status (lamp, history, pending, failing now).
3. Named reads, each labelled `reported` until a real truck confirms it: trans temp `22 1940`, TCC `22 1110`,
   oil life `$3C 6D`, IDs `$3C 01-03, 04, 08, 0A`.
4. GM Class 2 Mode `$06`: decode the scan's Mode 06 on J1850 using GM's free definitions PDF (today Mode 06 is
   skipped off CAN). Cite the PDF.
5. Scorecard and purchase report rows for GMT800 patterns: 4L60E P1870/P0757, ABS C0265 and wheel-speed codes
   (recall 05V-379 note for 2000-2002), transfer case C0306/C0321/C0327, knock P0327/P0332, EVAP P0446/P0455.

## Rules
As ticket 38. No full VIN anywhere. Fixtures made up.

## Done when
- A fake GMT800 truck gives an all-module code list, the named reads and Mode 06 results in `scan` and the scorecard.
- The owner runs `scan --modules` on a real 2000-2005 GM truck; what answered is recorded (ticket 40) and the
  `reported` labels that held become `confirmed`.

## As built (2026-12-17)
- Named reads and Mode 06 records are shown raw (hex), labelled `reported`. GM's Class 2 Mode 06 PDF gives monitor
  names (used) but scaling per component with no general rule, so values and limits are not graded: ticket 42.
- The transfer case row stays pending unless a code is seen: its module address is unknown (ticket 40).
- The GM profile is also picked by make name; truck pattern rows need a truck WMI plus J1850 VPW.

## Real truck, 2026-12-24
Run with protocol 2 forced (ticket 44); 0.4.0 as released could not connect for `scan --modules`.
- **Answered:** PCM 10, EBCM 29, BCM 40, SDM 58, IPC 60. **Silent:** EBCM 28, HVAC 99. So 29 is right for this truck.
  Keep trying both 28 and 29: one truck doesn't rule 28 out.
- **Can become `confirmed`:** addresses 10, 29, 40, 58 and 60; `$3C 01-03`, `04`, `08`, `0A` on the PCM.
- **Answered, meaning still `reported`:** `22 1940`, `22 1110`, `$3C 6D`. See ticket 42.
- Code lists from four modules were dropped: ticket 38. VIN check and other scan gaps: ticket 45.

**Left:** change those labels in `makes/gm.py`, then repeat the scan on a real truck once 38 and 44 are in.
