---
name: test-drive
description: Run a used-car test drive at the car: a key-on scan for cleared codes and hidden history, a cold start, a logged drive, a hot re-scan and a photo walkthrough of what a scan can't see, all written into the car's scorecard. Use when the owner says "at the car", "starting the test drive", "plugged in" at a seller's, "I'm with the seller", or "watch this drive".
---

# test-drive: at the car

Work in the autodiag data home (`AGENTS.md`). The car is a name under `listings/` (usually made by car-intake; then
hand off to car-grade). Arguments: `autodiag <command> --help`. The photo walkthrough is in `inspection.md` beside
this file.
No scorecard yet (intake skipped)? Ask year, make, model and price, run `autodiag scorecard init`, and do the
research later in car-grade.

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
- **Handshake every physical step.** Ask the owner to do one thing and say "done" or "ready". Never assume a step
  happened; confirm from the data where you can (volts, RPM).
- **One command owns the adapter.** While `autodiag log` runs, no probe, scan or raw read. Answer from the log file.
- **Nobody touches the laptop while driving.** Start everything before the car moves; a passenger or nobody handles
  the laptop.
- **Read-only.** Never clear codes on a car the owner doesn't own. Never command a part or write to the car.
- **Unknown is never "none".** A module or check that wasn't read stays unknown or pending, never clean.
- Messages: short, phone-readable, one next action. Plain units (°C and °F, mph, %).

## 1. Arrive and connect
1. Not at the car yet? Send `autodiag brief test-drive`.
2. Ask: "Has the car been started today?" A cold engine (sat 6+ h) is the best test. Seller warmed it: note it in
   the scorecard's notes and the cold-start detail; a mild yellow flag on its own.
3. Adapter into the port under the dash (key off), USB into the laptop. `autodiag ports` (never opens a port).
   Wait a few seconds and recheck before calling it a failure.
4. `autodiag probe`. Volts tell the state: about 12.4 to 12.7 V off; under 12.2 V a weak battery (note it); 13.5
   to 14.5 V means the engine is running (it was warmed up).

## 2. Key-on scan (the hidden-history check), BEFORE the engine starts
1. "Turn the key to ON, engine off (push-button: press twice without the brake). Say ready."
2. `autodiag scan`, plain. No module read on a seller's car: it switches the adapter, and a failed restore can lose
   the readiness and since-clear counters this scan exists for.
3. At once: `autodiag scorecard fill-obd` from that scan (no drive log yet), then `autodiag clear-check` for a buyer
   (it can speak the verdict). Its first line is the first line of your report.
4. Report in 5 lines or fewer:
   - **The clear-check line first.**
   - **VIN** vs the listing and scorecard. Mismatch: stop and say so plainly (a dealbreaker).
   - Light, stored, pending and permanent codes, each in plain words. Permanent codes survive a clear and are the
     strongest evidence.
   - Calibration ID: flag only if it looks non-stock or the listing mentions a tune.
5. Compare with the seller's claims ("no check engine light").

## 3. Cold start (only if the engine is cold)
Follow the cold-start skill §3 to §6 with these purchase settings; don't improvise the timing:
1. The key-on scan above is its scan; the key stays on. The logger runs the 3-minute minimum, waits for the car and
   speaks the start cue; **CRANK NOW** only once the first row is saved (`autodiag cold` then confirms "Start
   captured").
2. Ask its first-seconds questions and set the cold-start check with `autodiag scorecard set` from its
   observations table (a brief chain rattle that stops in 1 to 2 s: warn; blue smoke: fail; thick sweet white
   smoke: fail, and check the oil carefully later). Add the start, closed-loop and trim lines to the detail.
3. Seller warmed it (coolant 60 °C+ at key-on, or already running at row 1)? Not a cold start: say so, note it, and
   skip to §4.
4. Let the logger finish (or stop it cleanly) before starting the drive logger.

## 4. The drive
1. Start the drive logger BEFORE the owner drives: `autodiag log` with the test name `test_drive`, long enough for
   the whole drive, in the background.
2. There is no live drive watcher yet. Ask the driver to watch the dash: pull over safely if the temperature gauge
   climbs or a warning light comes on. Ask them to remember what they feel and hear (shifts, clunks, brakes,
   pulling) and say it after parking.
3. Send the route once, before they leave:
   - Idle 30 s with the A/C on, then off.
   - One firm acceleration from a stop to about 45 mph (feel every shift; listen for clunks).
   - **5+ minutes steady at 45 to 65 mph** (this fills the cruise trims, λ and catalyst data).
   - A few stops: brake firmly once (pulling? pulsing?), a slow full-lock turn in a lot (clicks?).
   - Park, leave it idling 2 minutes, then say "parked".
   - Plus the top 2 or 3 watchlist items, worded as things to feel or hear.
   - "Don't touch the laptop while driving. I'll stay quiet until you're parked."
4. While driving, stay quiet unless the owner messages.

## 5. After parking ("parked", "back")
1. Stop the logger cleanly.
2. Engine still running: "Turn it off, then key ON, engine off, say ready." Hot scan: `autodiag scan`. (A scan with
   the engine running fills Mode 06 too.)
3. `autodiag scorecard fill-obd` from the hot scan and the drive log. Tell the owner the 3 most important results in
   plain words: trims idle vs cruise, misfires, catalysts, cooling, charging, any new pending codes (new pending
   codes after a drive are a red flag). Then ask what they felt and heard, and record it on the closest check.
4. **Photo walkthrough (preferred):** send `autodiag brief inspection`, then follow `inspection.md`. Then only the
   items it doesn't cover: transmission shifts, steering and suspension, brakes (pedal feel, pulsing, pulling; a
   rotor photo can't pass it), electrics and A/C (the dash photo can't pass it), and the listing's claims.
   Without photos: one item at a time, handshake each, `autodiag scorecard set` after each answer: shifts, brakes,
   steering; the oil dipstick on a paper towel (milky or tan: fail, head gasket; look under the oil cap too);
   coolant **only cold, or by looking at the overflow tank, never a hot radiator cap**; leaks under the engine and
   transmission after idling; tyres (even wear, date code), rust (subframe, rockers, brake lines), accident signs
   (paint mismatch, panel gaps, overspray), electrics and A/C; each listing claim confirmed, not, or couldn't check.
   Accept "skip": it stays pending and shows as unchecked.
5. "Done. Grading now." Then the car-grade skill.

## Owned car instead of a listing
The same flow on a car under `vehicles/`. Clearing codes is the owner's call, in so many words, and only after the
hot scan has saved the history: explain once what a clear erases (monitors, freeze frame; permanent codes stay),
then they run `autodiag clear` (it checks key on, engine off and saves a scan first).
