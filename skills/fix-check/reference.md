# fix-check reference

Supports `SKILL.md`. Which monitor proves which code, the drive recipes and the held, waiting and didn't-hold rules
live in `autodiag fix-check`. This file is the background to explain them to the owner.

## Monitors (generic; makers vary)
- **Non-continuous** monitors (catalyst, evap, O2, O2 heater, EGR/VVT, secondary air, heated catalyst) run at most
  once per drive cycle and only when their conditions are met. A clear resets them to incomplete.
- **Continuous** monitors (misfire, fuel system, components) read "complete" all the time, so they're judged by
  warm-up drives with no code.
- **Order matters:** most engine computers run the O2 monitor before the catalyst monitor. A pending code in the
  fuel, misfire or O2 family usually blocks the catalyst and evap monitors.
- **Evap** is the slowest: a cold soak (coolant about outside air), fuel ¼ to ¾, mild weather. Days, not hours.
- **Two-trip logic:** most emission faults set a pending code on the first failed trip and a stored code (light on)
  on the second. A pending code is the first sign a fix didn't hold: don't wait for the light.
- **Mode 06 staleness:** an unchanged failing row with no clear since may be the old result, not a new failure.
  Some rows read NOT RUN until their test runs; a partly run test is not a pass.

## Permanent codes (Mode 0A, 2010+ US cars)
- A clear (Mode 04, a battery disconnect, a scan tool) **never** erases them.
- They erase only when the monitor that set them runs and passes. Many cars need that on a full drive cycle and a
  key-off after it; some need 3 passing trips. "Monitor passed, permanent code still there" for a day or two is
  normal: re-scan after the next drive.
- They matter for inspection: many states fail a car with a permanent code even when the light is off.

## Worked lesson: cleared without a repair
- Baseline (hot, before the clear): P0430 and P0457 stored and pending; P0455, P0430 and P0457 permanent; every
  monitor complete except evap; the bank 2 catalyst test and the 0.090" evap test both failing.
- The owner cleared the codes with no repair. Recorded with `autodiag fix-check start` as "codes cleared, no
  repair", marked as already cleared.
- Status with no scan since: all three codes waiting, P0430 on the catalyst recipe, P0455/P0457 on the evap
  recipe; all three permanent codes stay.
- What to expect: nothing was fixed, so P0430 comes back as pending within a few warm drives (its Mode 06 test
  fails first), and P0457/P0455 once the evap monitor gets a cold soak with the tank ¼ to ¾. That's the honest
  result of a clear without a repair: "didn't hold", with the scan date.
