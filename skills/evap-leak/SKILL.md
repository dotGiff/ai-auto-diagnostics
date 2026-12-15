---
name: evap-leak
description: Find an EVAP (fuel vapour) leak: read the evap codes, Mode 06 leak-test results, readiness and tank pressure during purge with `autodiag evap`, decide between cap or filler, purge valve, vent valve, or a hose, canister or filler neck, then guide the cheapest physical check first and confirm the fix through the evap monitor. Use for P0455, P0456, P0442, P0457, P0440, P0446, "evap leak", "smell gas", "check engine after fueling", "gas cap code", or "evap monitor not ready".
---

# evap-leak: code, data, cheapest check, monitor pass

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first.
Arguments: `autodiag evap --help`. A worked case (unresolved, still useful) is in `reference.md` beside this file.
`autodiag evap` never opens the adapter, so it's safe while a logger runs.

## Saved next step: first and last
- **First:** run `autodiag next show --json` for the car. When it holds a plan, tell the owner what was planned,
  how old it is (`stale`: over 30 days, may be out of date) and what it `needs`, and offer to run it. Each step by
  its `confirm`: `none`, run it (stop for the owner at each `pause`); `yes-in-chat`, ask the owner first, showing
  its `reason` and exact `command`, never the step's own text; `go-only` (clearing codes), never run it: say the
  plan has a clear step and the owner runs `autodiag go continue`. Every step ran: `autodiag next done` with the
  plan's `saved` stamp. Partway: leave the plan as it is.
- **Where:** run plan steps from the data home, the `run_from` folder in `next show --json`, so a bare file name
  in a step can't pick up a file from the folder you happen to be in.
- **Last:** only when this session decided a next test, save it with `autodiag next set` (`--help` for its
  arguments) and tell the owner it is saved. No plan after a finished repair or when nothing was decided.

## Rules for this whole skill
- **Read-only.** Standard OBD can't run the evap test or command the purge or vent valves. Those are maker-software
  steps, the owner's own; never this skill's. Never clear codes or write to the car.
- **No parts until the data and a physical check point to one part.** Evap fittings are often **dealer-only or
  discontinued**: say so plainly before anyone drives to a store.
- `autodiag leak-hunt` and carb cleaner find **intake** vacuum leaks, not evap leaks. Don't use them to clear an
  evap suspect.
- **Unknown is never "none".** A Mode 06 test that reads all zeros was not run; it is not a pass.
- Messages: phone-readable, one next action, then one "after that" line. Pressures in Pa and inH₂O (249 Pa ≈ 1
  inH₂O).
- Hands-on steps (pinch a hose, cap on and off): speak the cue with `autodiag cue` as well as writing it; it can
  wait on a running log first when timing matters.

## 1. What the code means
| Code | Meaning | Mode 06 test |
|---|---|---|
| P0455 | Gross leak (about 0.090"+) or no vacuum reached in the test | 0x3A (0.090") |
| P0442 | Small leak (about 0.040") | 0x3B (0.040") |
| P0456 | Very small leak (about 0.020"); often a cap seal or a tiny crack | 0x3C (0.020") |
| P0457 | Leak found, **cap or filler loose or off** (often right after fuelling) | 0x3A |
| P0440 / P0446 | System or **vent** circuit/performance | 0x3A, 0x3D |
Purge flow is 0x3D. Permanent codes survive a clear and are the best history.

## 2. Ask first (one message, up to 4 questions)
- Fuelled recently? Did the code or a gas smell show up right after? Does the cap click, or the capless flap close
  fully?
- Codes cleared since last time (by whom, how many miles ago)? Any evap parts replaced?
- Fuel level now (about ¼, ½, ¾)? Odometer (never guess it).
- Smell where: at the filler, under the rear, at the engine? A strong raw-fuel smell is a liquid leak: stop, §5.
Then send what to bring: `autodiag brief evap`.

## 3. Data
1. `autodiag probe`, then key on, engine off: `autodiag scan`. Verify the VIN against the profile.
2. `autodiag evap scan`: evap codes with meanings, evap readiness, every Mode 06 evap test judged, and a one-line
   reading. Relay it in 5 lines or fewer, plus the freeze frame (fuel, coolant, load). How to read the tests:
   - A value far short of its limit ("reached 26% of the vacuum it needs") means the system **never sealed or
     pulled down**: a big leak, an open cap or filler, or a vent that isn't closing.
   - Just short of the limit points to a small leak (seal, cracked hose end).
3. Drive log: `autodiag log` with a `drive` test name (e.g. `evap_drive`) in the background, 15+ min including warm
   cruise. Keep the fuel between ¼ and ¾. Then `autodiag evap log`: purge windows and tank pressure, and a pattern:
   | Data | Points to |
   |---|---|
   | Code after fuelling, P0457, or cap or flap doesn't seal | **Cap or capless filler** |
   | Purge commanded but tank pressure stays near 0 | **Purge valve not flowing**, or the line off between valve and canister |
   | Big vacuum or rich trims (idle stall) with purge at 0% | **Purge valve stuck open** |
   | Tank pressure positive and climbing while purging, or P0446 | **Vent valve blocked or stuck** (or a clogged canister or filter) |
   | Purge pulls some vacuum but the 0.090" test fails hard | **Big leak downstream**: filler neck, canister, vent stuck open, tank-side hose |
   | Fuel outside ¼ to ¾ during the drive | The monitor won't run; numbers are stale, not proof |
4. Monitor stuck incomplete? `autodiag evap monitor`: readiness and the 0.090" values across scans, clears, the
   last fuel level, the soak before each logged drive (an estimate from file times), and what blocks it. A
   repair-log row that mentions a clear without clearly saying it was done is shown as "possible clear, check".

## 4. Pinpoint, cheapest first (say tools, helper or shop up front)
1. **Cap or capless filler** (free, 2 min, no tools). Cap: tighten to clicks, check the seal for cracks; a new cap
   only if the seal is visibly bad. Capless: insert the maker's funnel about 10 times, wipe the flap, **no
   lubricant**, confirm it snaps shut.
2. **Visual, engine side** (flashlight). Purge valve hose ends, quick-connects (locking clips present?), connector
   latched.
3. **Visual, tank side** (ramps or stands plus a helper; or a shop lift). Canister, vent valve and its filter,
   lines to the tank, filler neck (rust at the neck seam is common on older cars). Look up this car's layout first.
4. **Smoke test** (shop, about $100 to 150). The definitive step. Combine it with any intake smoke test in one
   visit. DIY: an evap-rated smoke machine at low pressure only; never shop air.
5. **Vent and purge valve tests:** maker software, the owner's own.
Recommend a part only after one of steps 1 to 4 shows it.

## 5. Safety
- Fuel vapour ignites easily: outdoors, engine off and cool for tank-side work, no smoking, sparks or drop lights
  near the filler or canister.
- Never pressurise the tank with shop air; evap systems are rated for a few inH₂O. Don't open fuel lines.
- Liquid fuel dripping or a strong raw-fuel smell in the cabin: don't drive it; fix or tow first.

Part named: the parts skill (`autodiag parts` gates it first).

## 6. Confirm the fix
1. Clearing codes is the owner's call, and only after a repair: they run `autodiag clear`, which saves a scan first.
   A clear without a repair just restarts the wait.
2. Monitor enable (typical; varies by maker): **6 to 8 h cold soak**, tank **¼ to ¾**, mild weather (about 4 to 35
   °C / 40 to 95 °F), then a normal drive with some steady cruise. Some makers run it with the key off after
   parking.
3. Re-scan the next morning or after the drive, then `autodiag evap scan` and `autodiag evap monitor`: readiness
   complete? The Mode 06 value now past its limit? A code back as pending means not fixed. A permanent code erases
   itself once the monitor passes.
4. The fix-check skill tracks this across scans.

## 7. Write it down
A dated report in `<car>/reports/`: codes, Mode 06 evap values vs limits, the purge and pressure pattern, the likely
cause with confidence, one next action. A `repair-log.csv` row when work was done (odometer from the owner).
Profile current status and open items: the evap line, the monitor state, and what's still untested. Then
`autodiag report`.
