---
name: lean-vacuum
description: Lean running and vacuum leaks, from the code to the leaking joint. Runs test B (warm idle, 2,500, idle) and has `autodiag lean` classify it (vacuum leak, fuel or MAF, one bank, rich, normal), then a guided carb-cleaner spray test: the spoken leak detector on cars with wideband sensors on both banks, or a plain log plus marked sprays read from short-term trim on other cars. Confirms each hit against spray drift (repeat, aim away, press or wiggle, tape and re-spray) before naming a part. Use for P0171, P0174, "system too lean", high or positive fuel trims at idle, "vacuum leak", hissing at idle, rough or hunting idle with lean trims, P2195/P2197 that trims confirm, lean misfire spread across cylinders, or when check-engine, cold-start or catalyst sends a lean result here.
---

# lean-vacuum: pattern first, then the joint, then prove it

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first
(baselines, open items). Arguments: `autodiag <command> --help`. The spray map, drift checks, the no-wideband path
and a worked lesson are in `reference.md` beside this file.
`autodiag lean` reads saved logs only, never the adapter, so it's safe while a logger runs.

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
- **Read-only.** Never clear codes, command a part or write to the car. Clearing is the owner's call (§6).
- **One command owns the adapter.** While `autodiag log` or `autodiag leak-hunt` runs, no scan, probe or raw read.
- **The pattern decides the path, not the code.** P0171/P0174 says "lean", not why. Test B separates a leak from
  fuel or MAF.
- **No parts until a hit survives the drift checks (§4).** A hit names a joint, not a part.
- **Carb cleaner is flammable and the engine is hot.** Read §5 out before the first spray, every session.
- **Cues are spoken and written.** Every SPRAY, PRESS and LET GO goes through `autodiag cue` and into chat. Voice
  off in `config.toml`: chat is the only cue.
- **Phone-readable:** `Found:` (2 lines or less, "% extra fuel the computer adds", λ in plain words), `Next:` (one
  action), `After that:` (one line).

## 1. What the codes mean
| Code | Meaning | Note |
|---|---|---|
| P0171 / P0174 | System lean, bank 1 / bank 2 | Both banks: a shared cause. One bank: that side of the engine |
| P2195 / P2197 | Upstream O2 stuck lean, bank 1 / 2 | Believe it only once trims agree; otherwise it's the sensor (check-engine, sensor circuits) |
| P0300 + lean trims | Misfire spread across cylinders | Lean mixture first, coils later |
| P0172 / P0175 (rich) | The opposite problem | `autodiag lean` says rich; purge stuck open: evap-leak |
Bank 1 is the side with cylinder 1. Look up this engine's layout and write it in the profile.

## 2. Ask first (one message, up to 4 questions)
- What changed: parts, intake work (gasket, plenum, throttle body off and on?), codes cleared, fuel added?
- Odometer (never guess it). Light steady or flashing? Flashing: the misfire skill first.
- Symptoms: rough or hunting idle, stall at stops, hiss, whistle, hesitation under load?
- Is there carb or throttle-body cleaner, a fire extinguisher, and someone to spray while you watch the data?
Then send what to bring: `autodiag brief idle-2500 leak-hunt`.

## 3. Data: test B, then read it
1. `autodiag probe`, then key on: `autodiag scan`. Check the VIN against the profile. Note lean codes (stored,
   pending, permanent), the freeze frame (idle at 0 mph looks like a leak; load at speed looks like fuel) and the
   Mode 06 misfire rows.
2. Engine warm (coolant 85 °C / 185 °F or more), accessories off. Run test B: `autodiag log` named
   `warm_idle_2500` in the background, with the PRESS and LET GO cues from `autodiag cue` waiting on that log
   (timing in the check-engine skill's reference, §Tests B).
3. `autodiag lean` on that log. Relay the first line and the two trim lines, then:
   | Pattern / scope | Means | Next |
   |---|---|---|
   | vacuum leak, both banks | Lean at idle, near normal at 2,500 | §4 spray test, shared spots first (plenum, PCV, booster, MAP, throttle body) |
   | vacuum leak, one bank | One side leaner | §4 on that bank: runner gasket, injector O-rings; exhaust leak ahead of its O2 (reference §Not a vacuum leak) |
   | fuel or MAF | Still lean at 2,500, as bad or worse | No spray test yet. MAF check (check-engine reference §MAF), then fuel pressure (gauge or shop) |
   | rich | Extra fuel, not air | evap-leak (purge stuck open), injector, coolant sensor; rich only at 2,500: also fuel pressure |
   | λ-only lean | Wideband λ above 1.05 while trims stay small | No spray test yet: exhaust leak ahead of that bank's upstream sensor, then the sensor; only then a lean bank |
   | borderline | Near the line, nothing past it | Not a verdict: re-test fully warm; spray-test only if idle passes the lean line |
   | normal | No lean running in this test | The lean code was intermittent: a cruise log (test C) and a cold start (cold-start skill) |
   | inconclusive | Not warm, no warm idle, or no hold | Redo test B warm, with the full hold |
   A short-term trim near +50% is pinned: judge by λ. Low confidence is said in the verdict; never round it up.
   A cruise or test-drive log also works as the load phase.

## 4. Pinpoint: spray test, cheapest first
Warm idle, Park, brake on, hood up, cleaner with the straw. **One spot per burst**, about 1 s, then wait about
10 s for the reading. Order: the spray map in reference §Where to spray, closest to the scope first.
- **Wideband on both banks** (the profile lists PIDs 34 and 38): `autodiag leak-hunt` in the background says "Hit,
  bank N" itself. Cue each spray after a fan or idle-up cycle ends (a background `autodiag cue` can wait for that
  row, plus about 3 s), then `autodiag lean mark` with the spot's name right away.
- **Other cars** (one bank, or narrowband O2): a plain `autodiag log` named `spray_hunt` in the background, cue
  each spray with `autodiag cue`, mark it at once, and about 10 to 15 s later read the marks with `autodiag lean spray`
  (a drop of 8+ points in short-term trim with MAF steady). Details: reference §No wideband.
- After each spray tell the owner HIT, no response, or MASKED ("a fan cycle covered it, spray again").
- **A hit isn't a leak until it passes the drift checks** (reference §Spray drift), cheapest first: repeat the
  same spot; aim away at the neighbours; press or wiggle the joint with no spray (cue "Press the joint now", then
  "Let go" after 20 s); tape or cap the joint and spray again. Two independent pieces of evidence (repeat hit plus
  tape stops it, or plus a visible crack) name the joint. One: "likely", keep going.
- **No hit at any reachable spot:** shop smoke test (about $100 to 150; intake and evap in one visit). Say so
  plainly; no guessing at parts.

## 5. Safety (say it before the first spray)
- **Fire:** carb cleaner and its vapour burn. Short bursts with the straw. **Never toward the exhaust manifolds,
  turbo, converter, alternator, coils or plug wires.** A fire extinguisher (class B) within reach. Flame or smoke:
  engine off, step back, extinguisher.
- **Moving parts:** the electric fan can start any time. Hands, sleeves, hair and the can away from the fan and
  belts. No loose clothing.
- **The car:** Park (manual: neutral), parking brake on, nobody in front. Outdoors or the door wide open.
- **You:** eye protection and gloves. Don't spray into the air intake or throttle bore (it tests nothing and can
  stall it). No propane or torch. A fuel smell or wet fuel anywhere: stop and find that first.

Part named: the parts skill (`autodiag parts` gates it first).

## 6. Confirm the fix
1. After the repair, re-run **the same test B** and compare it with the old one in `autodiag lean`. Success: idle
   total within ±10% on each bank, λ near 1.00.
2. Clearing codes is the owner's call after a repair: they run `autodiag clear`, which saves a scan first.
3. Drive normally a few days, then re-scan: no P0171/P0174, even pending; fuel system readiness complete. A
   permanent code erases itself once its monitor passes. The fix-check skill tracks this per code.
4. Long-term trim takes a few drives to relearn: long-term still high with short-term negative is the fix working.

## 7. Write-up
A dated report in `<car>/reports/`: codes, the test B verdict with idle vs 2,500 numbers per bank, the spray table
(time, spot, result, λ or trim before and after), drift checks done, the likely joint with confidence, one next
action. Profile: baselines (warm idle and 2,500 trims and λ per bank), current status, open items (spots not yet
sprayed, unreachable spots). `repair-log.csv` row when work was done (odometer from the owner). Then
`autodiag report`.

## For other skills
`autodiag lean` with `--json` gives the pattern, scope, a `lean` value of true, false or null, and a confidence.
Never read `lean` alone: check the pattern and confidence too. The catalyst and parts gates need normal, `lean`
false and confidence not low before blaming a converter; rich blocks too.
