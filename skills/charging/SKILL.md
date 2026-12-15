---
name: charging
description: Battery and alternator test with spoken steps: key-off resting volts, cranking dip, idle, idle with loads on, 2,000 RPM, each logged and labelled by `autodiag charging`, then a battery, alternator, overcharging and wiring verdict. Also an optional parasitic-drain check with a multimeter. Use for "battery light", "dead battery", "won't crank", "slow crank", "battery keeps dying", "dim or flickering lights", "alternator", "charging", "is my battery bad", P0560 to P0563, P0620 to P0626, P2503/P2504, U-codes with low voltage, or when check-engine or a cold start shows running volts under 13.2 or over 15.
---

# charging: battery, alternator, wiring, one guided run

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Arguments: `autodiag charging --help`.
The drain test, the wiring test, codes and safety are in `reference.md` beside this file.
The whole test takes about 5 minutes with no tools. **The optional drain check (§6) needs a digital multimeter with
a 10 A range:** say so up front.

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
- **Read-only.** The logger reads adapter volts and RPM and module volts only. Never clear codes, command a part
  or write to the car.
- **One command owns the adapter.** Order: probe, (scan), then the charging logger in the background. While it
  runs, no probe, scan or raw read. The guide and the check only read files.
- **Safety:** outdoors or the door wide open, parking brake on, in Park (manual: neutral). Hands, hair and sleeves
  away from the belt and fan. **Battery light with dimming lights, a hot or swollen battery, a rotten-egg smell,
  or over 15.5 V:** engine off, don't drive far (reference §Safety).
- **Cues are spoken and written.** The guide speaks each step (voice follows `config.toml`). Post the whole step
  list in chat before it starts so the owner can follow with voice off.
- **Phone-readable:** `Found:` (2 lines or less, volts in plain words), `Next:` (one action), `After that:` (one
  line).
- **No parts from one reading.** A battery verdict wants a full charge and a free load test at a parts store first;
  an alternator verdict wants the belt and cables checked first.

## 1. Intake (one message)
- **Which car?** Read `<car>/profile.md`. **Odometer** from the owner. **What changed?**
- **Symptom:** battery light, slow or no crank, dies overnight, dim or flickering lights, a whine or squeal, a jump
  start lately?
- **When was it last driven or charged?** Under about an hour: surface charge, resting volts read high. Best:
  parked 1+ hour. Otherwise headlights on for 1 minute, then off, before the test.
- **Battery age** (date sticker) and any new battery lately.
- Doors shut, everything off; hood open is fine.
- **Bring this:** send `autodiag brief charging` before §2 (and `autodiag brief charging-drain` if the battery dies
  overnight).

## 2. Connect (key off)
1. Adapter in, USB in. `autodiag probe`: its battery line is a first resting reading.
2. A light or a charging code: key on, engine off, `autodiag scan` (it exits and frees the port). VIN must match
   the profile. Then **key off** again.
3. Won't crank at all? Under 12.0 V: charge or jump it first (reference §No crank), then come back.

## 3. Run the guided test
1. Key off. In the background: `autodiag charging log`. It reads adapter volts several times a second even with the
   key off, and RPM and module volts once the engine computer answers.
   **Older cars** (roughly pre-2008, non-CAN) may not answer RPM or volts on their protocol; it says so. Then skip
   the guide, cue each step in chat yourself and write the step marks by hand (`--help` says the format). Battery
   volts still log on every car.
2. In the background, `autodiag cue` waiting on that charging log until its first row is saved. When it returns,
   post the steps in chat:
   **Charging test (about 5 min). Follow the voice:**
   1. Key off, everything off, hands off 30 s.
   2. Key on, engine off.
   3. Start the engine.
   4. Idle 60 s, lights, fan and A/C off.
   5. Headlights on high beam, blower on full, rear defrost on (60 s).
   6. Keep them on, hold 2,000 RPM 30 s.
   7. Let go, everything off.
3. In the background: `autodiag charging guide`. It speaks each step, waits for the car where it must (key on,
   engine started, 2,000 RPM held) and writes the step marks beside the log. If it prints STOPPED, ask what
   happened (no start is the finding: §5; stopped at 2,000 RPM means it couldn't hold 1,800+ or the logger stopped).
4. When the guide says "Test done", stop the logger cleanly (Ctrl-C or its own process id; never a pattern kill).

## 4. Read it
`autodiag charging check` (newest charging log and its marks). One line each:
- **Battery:** resting volts and the cranking dip. Bad on the dip with fine resting volts: clean and tighten both
  terminals first.
- **Alternator:** idle, loaded idle, 2,000 RPM with loads; NOT CHARGING when running volts are no higher than
  resting.
- **Overcharging:** any running step too high.
- **Wiring:** OBD-port volts vs computer volts, when both were read.
Send `Found / Next / After that`. Any other `autodiag log` file works too, but its volts come too slowly for the
crank dip: the check says "not measured" rather than guess.

## 5. What it points to (cheapest first)
| Verdict | Next |
|---|---|
| Battery check or bad, resting low | Charge it fully (charger or a 30+ min drive), rest 1 h, rerun. Still low, or a crank dip under 9.6 V: free load test at a parts store; then a battery (check group size and terminal layout) |
| Battery bad on the crank only, resting fine | Clean and tighten both terminals and the ground strap, rerun. Then the load test. Slow crank with good volts: starter or cables (voltage-drop test, reference §Wiring, or a shop) |
| Battery keeps dying, test all ok | Parasitic drain (§6), or short trips that never recharge it |
| Alternator bad or not charging | Belt: present, tight, not glazed, no squeal with loads on. The alternator fuse or fusible link and its plug. Then a free on-car alternator test at a parts store |
| Loaded idle check only, 2,000 RPM fine | Often normal for a small alternator at idle with every load on. Note it; worry only if the battery runs down |
| Low idle, but loaded idle or 2,000 RPM healthy | "Smart charging": many newer cars lower the target when the battery is full. Check, not bad |
| Overcharging bad | Regulator (inside the alternator on most cars). Short drives only until fixed; load-test the battery, it may already be damaged |
| Wiring check | Voltage-drop test with a multimeter (reference §Wiring), or a shop |
Charging codes with a clean test: intermittent. Recheck with a long drive log and look at the alternator plug and
grounds.

Part named: the parts skill (`autodiag parts` gates it first).

## 6. Optional: parasitic drain (needs a multimeter with a 10 A range)
Send `autodiag brief charging-drain` first if you haven't. For "battery dies after a day or two" with a healthy
test. Follow reference §Drain step by step: modules must fall asleep first (20 to 60 min), and opening a door or
turning the key with the meter on 10 A can blow the meter's fuse. Under 50 mA is normal; over 100 mA is a drain:
pull fuses one at a time to find the circuit.

## 7. After a repair
Rerun the same test (§3 to §4) and compare with the first. Clearing codes is the owner's call (`autodiag clear`).
A new battery may need a battery-monitor reset or registration on some cars: maker software or a shop.

## 8. Write-up
Owned car: a dated report in `<car>/reports/` (symptom, battery age, the four verdict lines, next action). Profile
baselines: resting volts, crank dip, idle, loaded and 2,000 RPM volts. `repair-log.csv` only if work was done
(odometer from the owner). Then `autodiag report`.
