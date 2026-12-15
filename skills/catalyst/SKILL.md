---
name: catalyst
description: Catalytic converter diagnosis for P0420/P0430 (catalyst efficiency below threshold, bank 1 / bank 2). `autodiag catalyst` reads the Mode 06 catalyst test per bank and its trend with the headroom to its limit, counts downstream vs upstream O2 switching at steady cruise, and gates: no converter while misfires or lean running remain, naming which to fix first. Once the gate is clear and a bank has failed twice, it says where that engine's converter sits and whether the part is usually dealer-only. Use for P0420, P0421, P0430, P0431, "catalytic converter", "cat code", "do I need a new cat", "rotten egg smell" with a cat code, "failed emissions on the catalyst", Mode 06 catalyst tests near or over the limit, or when check-engine sends a catalyst or O2 performance code here.
---

# catalyst: is the converter really failing, and is it safe to replace yet?

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first (bank
layout, converter location, baselines, open items). Arguments: `autodiag catalyst --help`. How to read its lines
and a worked lesson are in `reference.md` beside this file. `autodiag catalyst` reads saved scans and logs only,
so it's safe while a logger runs.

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
- **Read-only.** Never clear codes, command a part or write to the car.
- **The converter is the last suspect, not the first.** Misfires dump raw fuel into it, and a leak or a bad
  mixture makes a good one fail its test. **No converter recommendation until `autodiag catalyst` says the gate is
  clear.** No exceptions for "it's obviously the cat".
- **No parts until the data supports it:** a failing bank, a clear gate, and a fail in two separate monitor runs
  after the fixes. Then the parts skill.
- **One command owns the adapter.** While `autodiag log` runs, no scan, probe or raw read.
- **Safety:** nobody touches the laptop while driving; start the logger parked. Converters run at 400 to 800 °C
  (750 to 1,500 °F): no hands near one for an hour after driving. A red-glowing converter, or a rotten-egg smell
  with a flashing light: stop driving, it's a misfire (misfire skill).
- Messages: phone-readable `Found:` (2 lines or less) / `Next:` (one action) / `After that:` (one line). Mode 06 as
  "X vs limit Y (Z% of the limit)".

## 1. What the codes mean
| Code | Meaning | Note |
|---|---|---|
| P0420 / P0421 | Catalyst efficiency below threshold, bank 1 (warm-up cat: P0421) | The bank with cylinder 1 |
| P0430 / P0431 | Same, bank 2 | |
| P0300 to P0316 | Misfire | Fix first (misfire skill): a misfire can melt a converter |
| P0171/P0174, high idle trims | Lean | Fix first (lean-vacuum) |
| Downstream O2 circuit or slow codes | The sensor that judges the converter | Fix first (check-engine, sensor circuits) |
The profile's bank line says which bank is front or rear.

## 2. Ask first (one message, up to 4 questions)
- What changed: exhaust work, O2 sensors, intake or misfire repairs, codes cleared (how many miles ago)?
- Odometer (never guess it). Light steady or flashing? Flashing: the misfire skill now.
- A rattle under the car (broken core), rotten-egg smell, loss of power at speed (clogged), a tick near the
  manifold (exhaust leak)?
- Emissions test coming up? Which state (CARB or not, for the part later)?

## 3. Data
1. `autodiag probe`, then key on: `autodiag scan`. VIN must match the profile. The catalyst and O2 monitors should
   read complete (a clear resets them; the fix-check skill has the drive).
2. No cruise log with downstream O2 yet? Run test C. Send what to bring first: `autodiag brief cruise`. Then,
   parked, start `autodiag log` with a `drive` test name (e.g. `cruise_drive`) in the background: 10+ min with 5+
   min steady at 45 to 65 mph. Stop the logger after parking.
3. `autodiag catalyst`. Relay one line per bank: the Mode 06 value vs its limit with the trend, the O2 switching
   ratio, and the bank verdict (failing, weak, ok or unknown). Reference §Reading it says what each part means.
   - If it says the two catalyst temperatures look identical and unchecked, run `autodiag cat-temp` at warm idle;
     they are a computer model, never evidence for or against a bank.

## 4. The gate: fix root causes first
`autodiag catalyst` runs the same gate `autodiag parts` uses, so the two never disagree. When it says NOT clear,
hand over and stop here:
- **Misfires** not ruled out (or no per-cylinder counts at all, or any count above 0): the misfire skill. A recent
  clear shows as a caution: re-scan after a few more drives.
- **Lean running** (test B not normal, borderline, cold, undated or missing, or a lean code on the newest scan):
  lean-vacuum. Rich, or a rich code: check-engine's rich branch (a rich mixture overheats a converter).
- **Order:** misfires first (raw fuel cooks the converter fastest), then lean. Spread misfire is the lean path:
  lean-vacuum first.
- Tell the owner why in one line: "the leak can fail the catalyst test on a good converter, and it would ruin a new
  one."
After the fix: re-run test B or `autodiag misfire check`, drive 2 to 4 warm drives with 5+ min at 40 to 60 mph,
re-scan, re-run `autodiag catalyst`. A converter that passes now was never the problem.

## 5. Cheapest checks before a converter (gate clear, bank still failing)
1. **Exhaust leak ahead of the downstream sensor** (tick at a cold start, soot at a flange, a cracked manifold):
   outside air makes the sensor read lean and switch. Look and listen cold; a shop smoke test finds it.
2. **The downstream sensor itself:** it should swing to 0.8 to 0.9 V on a throttle snap and drop under 0.2 V on a
   lift. Lazy or stuck: the sensor, not the converter (cheaper).
3. **Rattle tap:** knock on the converter with a rubber mallet, cold. A rattle is a broken core; it has to go.

## 6. Converter location and the part
**Repeat fail first:** the bank's catalyst test must fail in two separate monitor runs after the test B that proved
the mixture right. `autodiag catalyst` decides what counts as a new run; fewer says NOT YET: 2+ warm drives on
separate days, re-scan each time, re-run it.
With the gate clear and two fails, it names where that bank's converter sits (from the profile's engine facts) and
whether the part is usually dealer-only. Not in the profile: look it up and add it under engine facts first.
**Built into the exhaust manifold** (many transverse V6s): the part is the whole manifold; OEM usually
dealer-only, aftermarket direct-fit often exists; studs often break, so it may be a shop job. Legal part: EPA in
most states, CARB-approved in CARB states. Part lookup: the parts skill.

## 7. Confirm the fix
After a converter or the root-cause fix: the fix-check skill with the catalyst code. The catalyst monitor needs a
warm engine and 5+ min steady at 40 to 60 mph, usually 2 to 4 drives, after the O2 monitor. The Mode 06 value should
drop well under the limit; `autodiag trend` shows it.

## 8. Write-up
A dated report in `<car>/reports/`: Mode 06 per bank with its trend, O2 ratios, the gate and what blocks it, the
next action. Profile baselines get the Mode 06 line and the O2 ratios; open items get the gate. `repair-log.csv`
when a part changed (odometer from the owner). Then `autodiag report`.
