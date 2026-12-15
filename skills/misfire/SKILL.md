---
name: misfire
description: Misfire diagnosis: per-cylinder misfire counts from Mode 06 with `autodiag misfire`, the worst cylinder named, then a guided coil and plug swap with spoken steps, one drive and a re-scan that says whether the misfire followed the coil, the plug, or stayed put (then injector, then a compression test). Misfires spread across cylinders go to the lean mixture path instead. Use for P0300 to P0312, P0316, "misfire", "flashing check engine light", "engine shakes", "rough idle", "stumbles", "bucks under load", "lost power on one cylinder", or when check-engine or a scan shows misfire counts.
---

# misfire: counts, one cylinder, swap, re-scan, verdict

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first (bank
layout, coil type, past swaps). Arguments: `autodiag misfire --help`. Codes, which part to suspect, the compression
test and a worked lesson are in `reference.md` beside this file.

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
- **Read-only.** Mode 06 and codes from `autodiag scan`. No clears: Mode 06 already holds the last drive's count,
  so the swap needs none. No commanding parts, no writes.
- **Flashing check engine light = active misfire cooking the converter.** No driving except gently to a safe spot.
  Idle-only checks until it stops flashing.
- **Spread across 3+ cylinders is not a parts problem.** Go to lean-vacuum (mixture, vacuum leak, fuel, MAF).
- **Hands-on steps are spoken and written.** `autodiag misfire say` speaks one step of the saved plan and prints
  the same words; write them in chat too. Voice follows `config.toml`; never turn it on yourself.
- **Safety:** engine off and cooled (30 min) before pulling plugs: a hot aluminium head strips threads. Nobody
  touches the laptop while driving. Injector swaps open the fuel system: relieve pressure, new O-rings, no fuel
  smell afterwards, or leave it to a shop.
- **No parts until the misfire follows one.** Then the parts skill.
- **Unknown is never "none".** No Mode 06 answer, or a misfire monitor that hasn't completed, is not "no misfires".
  A car with no per-cylinder counts at all is ruled out on codes only, with low confidence: say so.
- Messages: phone-readable `Found:` (2 lines or less) / `Next:` (one action) / `After that:` (one line).

## 1. Intake (one message)
- What changed: plugs, coils, injectors, intake work, a clear, fuel? Odometer from the owner.
- Light steady or flashing? When does it misfire: cold only (cold-start skill), warm idle, under load, cruise?
- Past swaps? Check the profile history: don't repeat a swap that already ruled a part out.
- Plug age and type, and whether the coils are coil-on-plug, a waste-spark pack or a distributor.

## 2. Read the counts (key on, engine off, after a drive)
1. `autodiag probe`, then `autodiag scan`. VIN must match the profile.
2. `autodiag misfire check` prints the per-cylinder table (last drive, 10-drive average), the misfire codes and
   one verdict:
   | Verdict | Next |
   |---|---|
   | single | §3 swap on that cylinder |
   | few (two cylinders) | Waste-spark pack: do they share a coil? Side by side: think head gasket (compression, §5). Else swap the worst first |
   | spread | lean-vacuum. Stop here |
   | code only | A code but zero counts: drive the drive that sets it, re-scan. A P0301 to P0312 code names the cylinder, so the swap can start from it |
   | clearing | Only a permanent code with clean counts: it erases itself after more drives |
   | recently cleared | The counts and monitor haven't had time: drive a few days (several warm-ups, 200+ mi), re-scan |
   | monitor incomplete | Drive 10 to 15 min, re-scan |
   | unknown | Mode 06 didn't answer or the misfire monitor is missing: re-scan after a drive |
   | none / no data | Ruled out. Both need Mode 06 rows and the misfire monitor complete. "no data" (no per-cylinder counts on this car) rests on codes only, low confidence: say so |
3. Tell the owner the worst cylinder, where it sits (bank, front or rear, from the profile), and the plan.

## 3. Guided swap
Send what to bring first: `autodiag brief misfire-swap`.
1. `autodiag misfire swap` plans it from the newest scan: it moves the **coil to one** clean cylinder and the
   **plug to another**, so one drive tells them apart, saves the plan and prints numbered steps with their cue.
   - **Layout** comes from the profile's bank line. No line: it assumes one bank and says so. Look up the engine's
     numbering and add it to the profile (or give it the layout; see `--help`).
   - **Coil type first.** One coil per cylinder: coil plus plug (the default). **A waste-spark pack, coil rail or
     distributor fires several cylinders from one coil, so never swap coils:** tell it the coil type and it moves
     the plug and its wire instead, and refuses a coil swap. Write the type in the profile's engine facts.
   - Rear bank under the intake (transverse V6)? Move the parts to the front bank instead. Plugs hard to reach?
     Coil only. The help says how.
2. Post all the steps in chat. Then one at a time: speak it with `autodiag misfire say`, wait for "done", next.
3. Before the drive: start it and check the light isn't flashing. **Drive the drive that set the misfire**, 15 to
   20 min. Optionally log it with `autodiag log` (a name with `drive`) to see trims and load at the time.
4. Park, key on, engine off: `autodiag scan`, then `autodiag misfire verdict`.

## 4. Verdict ladder
| Verdict | Means | Next |
|---|---|---|
| coil | Moved to where the coil went | That coil. Plugs too if they're old |
| plug | Moved with the plug | Plugs (all of them if old), gapped and torqued to spec |
| wire | Moved with the plug wire | Plug wires, as a set if old |
| partly | Moved with one part, but the old cylinder still misfires some | Likely that part: drive the same route again and re-scan before buying |
| both moved | On both destinations | Both parts bad, or a shared cause (connector, wiring, that bank's trims): swap one back, drive, re-scan |
| stayed | Still on the same cylinder | **Injector** next (swap it if reachable, else stethoscope or noid light), then **compression** (§5) |
| injector | Moved with the injector | That injector (connector first, then clean, flow-test or replace) |
| gone | No misfires on the drive | Reseating fixed a connection, or the drive didn't trigger it: same route again, re-scan |
| mixed / other | On the old cylinder and a destination, or only on a cylinder no part went to | Recheck every connector and boot touched, drive again |
| spread | 3+ cylinders now | lean-vacuum |
Any part verdict that asks for a confirming drive (a small count after the swap): drive the same route once more
and re-scan before buying. A cylinder that misfired before and wasn't in the swap is listed as still misfiring:
it needs its own swap test. Some engine computers reset the last-drive count at a new key cycle, so confirm a
"gone" with a second drive.

## 5. Compression (when it stayed after coil, plug and injector)
Needs a screw-in compression gauge (a free loaner from most parts stores, or about $30 to 40), or a shop (about $100
to 150). Steps in reference §Compression. One cylinder low: a teaspoon of oil and retest. Rises: rings. Stays:
valve or head gasket, so a leak-down test at a shop.

## 6. Confirm the fix
After the repair: drive the same drive, re-scan, `autodiag misfire check`: that cylinder's last-drive count under
the floor and no pending code. Clearing is the owner's call (`autodiag clear`). A permanent code erases itself once
the misfire monitor passes. The fix-check skill tracks it across scans.

## 7. Write-up
A dated report in `<car>/reports/`: counts before and after, the swap (what moved where), the verdict, the part.
The profile history gets the swap line so it's never repeated. `repair-log.csv` when a part changed (odometer from
the owner). Then `autodiag report`.
