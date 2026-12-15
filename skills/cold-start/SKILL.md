---
name: cold-start
description: Run and read a cold-start test without missing the start: soak and car checks, a key-on scan, then a logger that waits for the car and speaks "start the engine" once it is recording, the owner's first-seconds observations (rattle, smoke, long crank, rough idle), and an `autodiag cold` verdict on warm-up, thermostat, time to closed loop, cold-idle trims and λ per bank, idle flare and charging volts. Use for "cold start", "watch the cold start", "it's been sitting overnight", "hard start when cold", "rough when cold", "rattle on startup", "smoke on startup", P0128/P0125 (slow warm-up), P0316 (misfire on startup), or when check-engine or test-drive calls for test A.
---

# cold-start: everything recording BEFORE the crank

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder (or a car under `listings/`).
Arguments: `autodiag <command> --help`. Why the order is fixed, the first-seconds table and the reading table are in
`reference.md` beside this file.
Why this skill exists: once an agent hand-wrote an adapter wait loop that never ended, the owner started the engine
anyway, and the log began about 30 s after the start. The commands now do the waiting (`autodiag log` waits for the
car and speaks the cue). **Never improvise shell wait loops or sleep loops, and never kill processes by pattern.**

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
- **The engine starts only after the logger is recording.** The owner cranks on the spoken cue ("Logging. Start the
  engine.") or your chat **CRANK NOW**, never before. If it started early, say so plainly (§7); don't call it a
  cold start.
- **One command owns the adapter.** The order is fixed: probe, key-on scan (it exits and frees the port), logger.
  While the logger runs, no probe, scan or raw read; answer from `autodiag cold` or the log file.
- **Read-only.** Never clear codes, command a part or write to the car.
- **Safety:** outdoors or the door wide open, parking brake on, in Park (manual: neutral, clutch in), nobody in
  front, hands and hair away from belts and fan. Thick sweet white smoke, a knock that doesn't fade, the oil or
  battery light staying on, or the gauge climbing fast: **engine off**.
- **Cues are spoken and written.** The logger speaks its own cue; write it in chat too. Voice off in `config.toml`
  (or no speaker): the chat message is the only cue, so the owner keeps this chat open on the phone.
- **Phone-readable:** `Found:` (2 lines or less, °C and °F, "% extra fuel the computer adds"), `Next:` (one
  action), `After that:` (one line). Handshake every physical step ("say ready") and confirm it from the data.
- **No parts from one cold start.** It names a direction (thermostat, leak, fuelling); a follow-up test confirms.
- **Stop things cleanly:** stop the logger with Ctrl-C or by its own process id. Never a pattern kill.

## 1. Intake (one message, before anything is plugged in)
- **Which car?** Read `<car>/profile.md` (baselines, current status, open items). Buying it? The test-drive skill
  uses §3 to §6 here.
- **When was it last driven?** **6+ h** (ideally overnight) is a real cold start. Under 6 h: offer to wait, or log
  it as "partly warm" and say so in the write-up.
- **What changed?** Parts, codes cleared, fuelling. **Odometer** from the owner (never guess).
- **Symptom when cold?** Hard or long crank, rattle, smoke, rough or stalling idle, a smell, a light.
- **Outdoors or door open? Speaker on?** (respect the owner's voice setting).
- **Bring this:** once it's a go, send `autodiag brief cold-start`.

## 2. Connect and key-on scan (key on, engine off), BEFORE the logger
1. Adapter into the port (key off), USB into the laptop. `autodiag ports`. Not listed? Have them reseat it, wait a
   few seconds, run it again. Don't loop in the shell.
2. `autodiag probe`: 12.4 to 12.7 V at rest. Under 12.2 V a weak battery cranks slowly and spoils the crank test;
   note it.
3. "Key to ON, engine OFF (push-button: press twice without the brake). **Don't start it yet.** Say ready."
4. `autodiag scan` in the foreground (it exits and frees the port). Check the **VIN** (mismatch: stop and ask),
   **coolant** at key-on (within about 8 °C of outside is cold; **60 °C / 140 °F or more is not a cold start**,
   §7), and codes, light, readiness and since-clear counters: the "before" picture.
5. One line to the owner: codes and coolant in plain words. Keep the key ON.

## 3. Start the logger, then cue the crank
1. In the background, key still on: `autodiag log` with the test name `cold_start`, set to wait for the car and to
   speak "Logging. Start the engine." once the first row is saved. 15 min shows the warm-up and thermostat; 3 min
   is the minimum (trims, flare, closed loop) and what test-drive uses. Note the log path it prints.
2. In the background, `autodiag cue` waiting on that log until its first row is saved (only a log that is being
   written right now counts, not an older one from the same day).
3. When it returns, write at once: **CRANK NOW.** "Start the engine; foot off the gas. Listen for the first 2
   seconds and look at the tailpipe." Then `autodiag cold` on the log: its first line must say no start yet or
   "Start captured". "START NOT CAPTURED" means the engine was running before the logger: §7.
4. Confirm the start: another background `autodiag cue` waiting on the log for RPM 400+, with a time limit. Timed
   out: ask "Did it crank? Did it start?" A crank with no start is the finding (check-engine, with the scan).

## 4. The first seconds: ask, then record (one message right after the start)
"What did you hear and see? (1) any rattle, and did it stop within 1 to 2 s? (2) smoke colour, and is it clearing?
(3) did it crank long? (4) idle smooth or shaking? (5) any warning lights still on?" Read the answers against
reference §Observations. Let it idle; no revving, no driving unless you agreed on a thermostat drive (reference
§Thermostat).

## 5. While it warms up (quiet unless something's wrong)
- At about 3 min: `autodiag cold` (reads the file only; safe while logging). One `Found / Next / After that` with:
  start captured?, time to closed loop, cold-idle trims per bank, volts.
- After that, message only on a stall, coolant past 105 °C (221 °F), or the owner asking.
- The logger stops itself at the set time. Owner says "done" earlier: stop it cleanly (Rules).

## 6. Read it, then re-scan
1. `autodiag cold` again, given the latest warm-idle log if one exists for the cold vs warm comparison. It says, in
   order: start captured, soak, crank time, flare and settle, coolant curve and thermostat, time to closed loop,
   cold vs warm trims and λ per bank, charging.
2. Logger stopped: `autodiag scan` again. New pending codes (P0316/P030x misfire, P0128 thermostat, P0171/P0174
   lean, O2 heater codes), Mode 06 misfire counts. Diff against §2.
3. Branch (reference §Reading has the full table):
   - **Slow warm-up, levelled low, too hot:** the cooling skill (thermostat, fan, sensor, load).
   - **Lean cold AND at warm idle:** vacuum leak, the lean-vacuum skill. **Lean only cold:** a leak that seals when
     warm, or cold fuelling; repeat on the next soak.
   - **Rich cold:** leaking injector, coolant sensor reading cold, purge stuck open (evap-leak if purge looks wrong).
   - **Slow to closed loop** (over 2 min): O2 heater circuit or coolant sensor; check the scan's codes.
   - **Long crank, misfire or roughness only cold:** the misfire skill; fuel pressure bleed-down (gauge or shop).
   - **Charging** under 13.2 V or over 15 V: the charging skill.

## 7. When it isn't a clean cold start
- **Engine already running when the logger started:** say "the start wasn't captured" plainly. Keep logging; the
  warm-up curve and trims still count. Redo after the next 6+ h soak.
- **Coolant 60 °C+ at key-on:** not a cold start. Offer test B (warm idle, 2,500) or come back after a soak. On a
  purchase, a seller-warmed engine is a mild yellow flag: note it.
- **Partly warm** (coolant more than about 8 °C above intake air): run it, label it "partly warm" everywhere.

## 8. Write-up
- Owned car: a dated report in `<car>/reports/` (what changed, soak hours, start captured?, observations, the
  `autodiag cold` lines, re-scan diff, likely direction with confidence, one next action). Profile baselines: cold
  idle trims and λ per bank, time to closed loop, warm-up rate, where coolant levelled. Then `autodiag report`.
- Purchase: test-drive sets the scorecard's cold-start check from §4 and §6.
