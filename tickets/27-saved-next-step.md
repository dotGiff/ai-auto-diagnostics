---
id: 27
title: Save the planned next step per car, and offer it first next time
release: 0.1
status: todo (2026-12-14), architect review before a coder starts
depends_on: 19, 20
---
## Why
Scott, 2026-12-14: at the end of a session the data and the car's state are saved, but not what we decided to run
next. Next time the car is connected he doesn't always remember which tests were planned. `autodiag go continue`
(ticket 19) works out where things stand from the car file, newest scan and newest log, but it can't know the
decision made in the last chat.

## Scope
- **One saved next step per car**, in the vehicle folder (proposed `next.json`; architect picks the name and
  schema). Holds:
  - the planned steps, as runbook-shaped steps: `run` (an `autodiag` command line) and `pause` (a physical step in
    plain words)
  - a one-line reason
  - setup it needs, in plain words (for example "engine cold since last night", "fuel under 1/4")
  - when it was saved and what saved it (a runbook name, or `agent`)
- **Write it with a command any agent can call:** `autodiag next set`, plus `autodiag next show` and
  `autodiag next clear` (clears the saved plan, not the car's codes; pick a name that can't be confused with
  `autodiag clear`). Each has `--json` and errors that name the fix. Harness agnostic: no agent-specific code.
- **Skills save it.** Every skill under `skills/` ends a session by calling `autodiag next set` with what was
  decided, and says so to the user. The `go` hand-off prompt asks the agent to do the same.
- **Runbooks save it.** When a `go` runbook reaches a `choose` step and the user picks a test but quits or skips
  before it runs, save that test as the next step. A test that ran to the end clears the matching plan
  (architect decides whether it clears it or marks it done).
- **`go continue` offers it first.** Before the existing menu: "Last time you planned: <reason> (saved <date>).
  Needs: <setup>. Run it now? [Y/n]". Yes runs those steps through the existing runner; no falls through to the
  usual menu. With no saved plan, nothing changes.
- **The car file shows it.** `autodiag report` adds a "Next" line to `reports/car-file.md` (reason, date, setup).
- **Read-only holds.** A saved plan may only name commands on the runbook allow-list
  (`src/autodiag/runbooks/__init__.py`). `next set` refuses anything else and `go` checks again when it loads the
  plan, so a hand-edited file can't queue `clear`, `raw` or any write to the car.
- **No personal data.** The reason and setup are free text in the data home, never in the repo. No VIN in the file;
  the personal-data check covers any fixtures added.

## Questions for architect
1. File name and schema, and whether it reuses the runbook step format as is.
2. One plan per car, or a short list (newest first)?
3. Clear on completion, or keep a history (for example `runs/`)?
4. Does a stale plan (older than N days) still get offered first, or only listed?

## Done when
- `autodiag next set/show/clear` work with `--json`; a command outside the allow-list is refused with an error
  that says why.
- A `go continue` run on the demo car with a saved plan offers it first and runs it; without one, behaviour is
  unchanged (existing tests pass).
- Quitting a runbook after picking a test leaves that test as the saved plan.
- `reports/car-file.md` shows the "Next" line.
- Every skill's closing section calls `autodiag next set`.
- Tests cover a hand-edited plan with `clear` in it (refused on load).
