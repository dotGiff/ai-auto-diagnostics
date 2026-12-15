---
name: check-engine
description: Entry-point triage when the check engine light is on or a car runs badly. Intake (what changed, odometer, steady or flashing light, symptoms), a key-on scan, the codes sorted by safety and root cause with `autodiag triage`, then the easiest test that separates the suspects (warm idle to 2,500, cruise, cold start, leak hunt, Mode 06, raw reads) until the data names a likely cause, a specialized skill or a shop. Use for "check engine light", "CEL", "MIL on", "diagnose my car", "what's wrong with my car", "plugged in" with no purchase involved, rough idle, stalling or hesitation with no codes, or any P-code no more specific skill covers. Routes to evap-leak, lean-vacuum, misfire, catalyst, charging, cooling, cold-start, fix-check, parts and test-drive.
---

# check-engine: start broad, then one test at a time

Work in the autodiag data home (its `AGENTS.md` says what is where). `<car>` is the vehicle folder name. Each
command's arguments come from `autodiag <command> --help`; add `--json` when you want the numbers. Test recipes,
the freeze-frame reading, symptom paths and escalation are in `reference.md` beside this file.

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
- **Read-only.** autodiag only sends reads. Never clear codes, command a part or write to a module. Clearing is
  the owner's call, through `autodiag clear` and its own checks, after a repair (§7).
- **One command owns the adapter.** While `autodiag log` or `autodiag leak-hunt` runs, don't start a scan, probe or
  raw read: answer from the log file and the analysis commands, which only read files.
- **Safety.** Nobody touches the laptop while driving: start logs parked. Engine runs outdoors or with the door
  open. Carb cleaner in short bursts, away from exhaust manifolds and belts.
- **Handshake every physical step** ("say ready") and confirm it from the data (RPM, volts). Timed steps get a
  spoken cue from `autodiag cue` (it can wait on a running log first), and the same words in chat: voice may be
  off in `config.toml`.
- **Unknown is never "none".** A module or test that wasn't read is "not read" or "not run yet", never clean.
- **No parts until the data points to one part** (the parts skill).
- **Phone-readable messages:** `Found:` (2 lines or less, real units, plain words), `Next:` (one action),
  `After that:` (one line). Trims as "% extra fuel the computer adds", temperatures in °C and °F, speeds in mph.

## 1. Intake (one message, up to 5 questions)
- **Which car?** The folders under `vehicles/`. Read `<car>/profile.md` and `reports/car-file.md` (current status,
  open items, baselines). A new car needs its folder and a `profile.md` first: `autodiag car new` makes both
  (`--help` for its arguments).
- **What changed since last time?** Parts, repairs, codes cleared (by whom, how many miles ago), recent fueling.
  Odometer from the owner; never guess it.
- **Steady or flashing light?** Flashing is an active misfire that is damaging the converter. **Don't drive it,
  except gently to a safe spot.** Go straight to the misfire skill.
- **Symptoms:** rough idle, stalling, hesitation, hard start, a smell (raw fuel, sweet coolant, rotten egg,
  burning oil), noise, gauge high, battery light, poor mpg. When did it start? Right after fueling or a repair?
- **Stop now if** the gauge is high or there's steam, the oil-pressure light is on, the battery light is on with
  dimming lights, or there's a strong raw-fuel smell. Engine off; deal with that first (`autodiag triage` lists the
  safety stops).

## 2. Connect and snapshot (key on, engine off)
1. `autodiag probe`. A healthy battery rests at 12.4 to 12.7 V. Below 12.2 V, charge it before trusting anything:
   low voltage sets random codes.
2. `autodiag scan` saves a scan. The module read is opt-in: use it only on the owner's own car, because a failed
   adapter restore after it can lose this key-on scan's readiness and since-clear counters. A module marked
   "couldn't read" has unknown codes, not none. **The VIN must match the profile.** If it doesn't, stop and ask.
3. **Freeze frame** tells you *when* the fault happens (cold idle, hot cruise) and so which test to run
   (reference §Freeze frame).
4. **Diff** against the last scan or the car file: new codes, gone codes, codes that changed type (pending to
   confirmed, or only permanent left). Small since-clear counters with incomplete monitors mean a recent clear.
   `autodiag clear-check` gives that verdict; its default wording is a buyer's, so ask for the owner wording
   (`--for owner`, see `--help`). Lead with it when it says recently cleared.
5. Tell the owner in 5 lines or fewer: the codes in plain words, the light, anything urgent, the first test.

## 3. Triage: which family first
`autodiag triage` sorts the scan's codes into families with a rank, the usual causes and the first test, and lists
the safety stops. Work the lowest rank first; fix root causes before symptoms. Codes it can't place (maker codes
P1xxx, P3xxx): look them up for this make in a service-info source, not a forum guess, and map them to the nearest
family. Where a family has its own skill, hand over:

| Family | Skill |
|---|---|
| Flashing light, P0300 to P0316 | misfire (spread across 3+ cylinders: lean-vacuum) |
| Lean P0171/P0174, lean P2195/P2197, high idle trims | lean-vacuum |
| Catalyst P0420/P0430 (last, after misfire and lean) | catalyst |
| Evap P0440 to P0457 (independent, can run alongside) | evap-leak |
| Cooling P0128/P0125/P0116/P0117/P0118/P0217, gauge high or dropping, no heat | cooling |
| Charging P0560 to P0563, P0620 to P0626, P2503/P2504, battery light, slow crank | charging |
| Cold-only problems (hard start, rough when cold, startup rattle or smoke, P0316) | cold-start |
| After a repair or a clear | fix-check |
| A part is named | parts |
| The car is being bought, not owned | test-drive |

Sensor-circuit codes ("circuit low/high/open", heater circuits, crank/cam sensors) have no skill yet: they are
electrical, not mechanical. Read that sensor's value raw for an impossible number, then check the connector and
wiring. A bad sensor spoils every test after it.

## 4. Narrow it down, easiest test first
Tests (reference §Tests): **B** warm idle to 2,500 and back, **C** cruise, **A** cold start (the cold-start
skill), **LH** leak hunt with carb cleaner, **M6** re-scan after a drive, **RAW** extra read-only values.
Before a hands-on test, send what to bring (one message, before the first step): `autodiag brief idle-2500` (B),
`autodiag brief cruise` (C), `autodiag brief leak-hunt` (LH), `autodiag brief misfire-swap` (swap test).
- **B: lean at warm idle, near normal at 2,500** means a vacuum leak: LH, run through the lean-vacuum skill
  (`autodiag lean` judges test B). Both banks equal: a shared cause. One bank leaner: that bank.
- **B/C: lean at idle and at 2,500, or worse under load** means fuel delivery or the MAF under-reading
  (reference §MAF). Fuel pressure needs a gauge on most cars (loaner tool or shop).
- **Short-term trim pinned near +50%** can't move further: judge by λ instead (above 1.05 is really lean).
- **Rich** (total trim below −10%, λ below 0.97): purge stuck open (evap-leak), a leaking injector, the coolant
  sensor reading cold, or the MAF over-reading.
- **LH hit** with MAF steady and no fan cycle: spray again, then rule out drift before naming a part. **No hit at
  any reachable joint:** shop smoke test (intake and evap in one visit).
- **M6 misfire on one cylinder:** the misfire skill (swap test). **Spread:** the lean path. **Only cold:** test A.
- **C, catalyst:** the catalyst skill and its gate.
- **A, coolant** should reach about 85 to 95 °C (185 to 203 °F) and hold. Stalls in the 70s °C or drops at cruise:
  thermostat stuck open (cooling skill). Still rising past 105 °C (221 °F): stop.
- **Charging:** 13.5 to 14.5 V running is good. Under 13.0 V at idle with loads on, over 15 V, or under 12.4 V
  after a night: the charging skill.

After every test, post `Found / Next / After that`, then run the one test the result points to. Never run two
tests "just to see".

## 5. Stop and escalate
- **A likely cause is named** when two independent pieces of evidence agree (a trim pattern plus a confirmed spray
  hit; a misfire that follows the swap) or a physical check shows it. Say your confidence (high, medium, low).
- **Needs a shop or a scope:** compression or leak-down, fuel pressure with no gauge, smoke tests, crank/cam
  waveforms, intermittent wiring, internal transmission faults, airbags (never probe SRS wiring).
- **Needs maker software** (reference §Escalation): codes in modules autodiag couldn't read or doesn't list, maker
  data the car's make profile doesn't declare (`autodiag module` says what it has), relearns after a part swap.
  Ask the owner to export that tool's report and read it. Actuator tests are the owner's own, never this skill's.

## 6. Before any part
Use the parts skill: `autodiag parts` refuses a part the data doesn't support yet, then the exact part for this VIN
and engine, fitment, stock, and whether it's dealer-only. Give the cheapest check that would prove the part wrong.

## 7. After a repair
Re-run **the same test** that found the fault and compare with that baseline. If the owner wants the codes
cleared, that is their call: tell them what a clear erases (monitors, freeze frame; permanent codes stay) and let
them run `autodiag clear` (it saves a scan first and checks key on, engine off). Then the fix-check skill: did the
monitor run, and did the code stay away, even as pending?

## 8. Write-up
A dated report in `<car>/reports/` (what changed, codes, findings, likely causes with confidence, one next action,
shop-only items). A `repair-log.csv` row when work was done (odometer from the owner). Update `profile.md`
(current status, open items, baselines), then `autodiag report` to rewrite the car file.
