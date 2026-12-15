---
name: fix-check
description: Prove a repair worked. Record the repair with `autodiag fix-check` (date, odometer, the codes it should fix, a baseline scan), name the monitor each code needs and a plain drive recipe that runs it, then on every later scan say per code whether the fix held, is still waiting on its monitor (and what's missing), or didn't hold (code back as pending or stored, or its Mode 06 test failed). Tracks permanent codes until they erase, with the reason each is still there. Use after any repair or code clear, and for "did my fix work", "is it fixed", "the light came back", "monitors not ready", "when will the permanent code go away", "can I pass inspection yet", or when another skill reaches its "confirm the fix" step.
---

# fix-check: repair, baseline, monitor runs, verdict per code

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first.
Arguments: `autodiag fix-check --help`. Monitor and permanent-code background and a worked lesson are in
`reference.md` beside this file.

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
- **Read-only.** `autodiag fix-check` never opens the adapter; it reads saved scans. Only `autodiag scan` touches
  the car.
- **Odometer from the owner** every time; never guess it.
- **Clearing codes is the owner's call,** made in so many words, and only after the repair and the baseline scan.
  They run `autodiag clear`; you never do. A clear without a repair just restarts the wait.
- **A fix isn't proven by a missing light.** It's proven when the code's own monitor ran and passed and the code
  stayed away, even as pending. A monitor that hasn't run is "waiting", never "held".
- **Phone-readable:** `Found:` (one line per code), `Next:` (one action, usually the drive recipe), `After that:`
  (scan, then status).

## 1. Record the repair (right after it, before any clear)
Ask in one message: what was done, which codes it was meant to fix, odometer, parts cost, and whether codes were
already cleared. Show the brief for the test you'll rerun: `autodiag brief <test>` (for example `idle-2500` after
a vacuum-leak repair, `evap`, `cooling`, `misfire-swap`; `autodiag brief list` shows them all).
1. `autodiag probe`, then key on, engine off: `autodiag scan`. Verify the VIN against the profile. This is the
   **baseline**: codes, readiness, permanent codes and Mode 06 as they were after the repair.
2. `autodiag fix-check start` with the codes, the odometer, the work done (and parts cost, and whether codes were
   already cleared). It saves `fixes.json` and a `repair-log.csv` row, and prints each code's monitor and drive
   recipe.
3. If the owner then clears codes with `autodiag clear`, note it with `autodiag fix-check cleared`. Clears are also
   spotted later from the since-clear counters.
4. Tell the owner the recipe in plain words: **one** recipe per monitor, shortest first. `autodiag fix-check recipe`
   reprints it for any codes.

## 2. Each later scan
1. A key-on scan (`autodiag scan`), ideally the morning after a recipe drive.
2. `autodiag fix-check status`. Per code:
   - **Fix held:** the monitor ran since the clear (or the code's own Mode 06 test ran and passed fresh, or enough
     warm-up drives on a continuous monitor) and the code never came back.
   - **Waiting:** the monitor hasn't run. It says what's missing and repeats the recipe.
   - **Didn't hold:** back as pending or stored, or its Mode 06 test failed after the repair. Go back to the skill
     that found it (evap-leak, cooling, lean-vacuum, misfire, catalyst, charging, check-engine).
   - **Permanent codes:** each with why it's still there, and when one erased.
3. Not sure codes were cleared, or someone else cleared them? `autodiag clear-check` gives that verdict.
4. Fuel-trim repairs (vacuum leak, MAF): the code is only half of it. Re-run the same test B or cruise log and
   compare the trims with `autodiag lean` and `autodiag trend`.
5. Save it: `autodiag fix-check status` with its apply option and the odometer writes the check to `fixes.json`, a
   marked line in the profile's current status, and a `repair-log.csv` row when a code is newly decided. Run it
   every session you scan.

## 3. Stop and say so
- **Didn't hold:** say it plainly, with the scan date. No new parts until the original skill's data points to one.
- **Waiting more than 2 weeks of normal driving:** something blocks the monitor. Evap: `autodiag evap monitor`.
  Catalyst: is the O2 monitor complete? Any other code pending? A pending code in the same family stops most
  monitors.
- **Inspection soon:** most US states allow one incomplete monitor on 2001+ cars (evap is the usual one), but many
  fail a permanent code even with the light off. Check the state's rule before the owner goes.

## 4. Write-up
A dated report in `<car>/reports/`: the repair, the per-code verdict, permanent codes and why, one next action. The
apply step already updated `fixes.json`, the profile line and `repair-log.csv`; update open items by hand. Then
`autodiag report`.
