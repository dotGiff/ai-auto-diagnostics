---
id: 27
title: Save the planned next step per car, and offer it first next time
release: 0.1
status: todo (2026-12-14), design settled by architect (D16, D17, D18) 2026-12-14
depends_on: 19, 20
---
## Why
Scott, 2026-12-14: at the end of a session the data and the car's state are saved, but not what we decided to run
next. Next time the car is connected he doesn't always remember which tests were planned. `autodiag go continue`
(ticket 19) works out where things stand from the car file, newest scan and newest log, but it can't know the
decision made in the last chat.

## Scope

### The file: `runs/next.json` in the car's folder
Next to `answers.toml`, where `go`'s state already lives. JSON (agents write it, `--json` prints it, no TOML writer).
One plan per car.
```json
{"version": 1,
 "reason": "one line",
 "needs": ["engine cold since last night"],
 "steps": [{"kind": "run", "text": "...", "command": "cold --vehicle {vehicle}"},
           {"kind": "pause", "text": "..."}],
 "saved": "2026-12-14T21:05",
 "saved_by": "agent",
 "source": null}
```
- `saved_by` is `agent` or `runbook:<name>`. `source` is `{"runbook": "continue", "option": "Cold start"}` or null.
- Steps reuse the runbook step format as is, but only kinds `run` and `pause`. Parse through the same code: expose
  `runbooks.parse_steps(raw, name, allowed=("run", "pause"))` around `_steps`.
- Placeholders: only `{vehicle}` and `{newest_scan}` stay in the file and are filled when it runs. Any `ask` answer
  is filled in at save. A step with any other placeholder is refused at save.
- Car folder: `next` uses `go`'s `_car_dir` rules, so it works for listings too (car-grade and car-intake work on
  listings).

### Commands: `autodiag next set | show | done | drop`
`drop`, not `clear`, so it can't be mixed up with `autodiag clear`. All take `--vehicle` and `--json`; errors name
the fix. Harness agnostic: no agent-specific code.
- `next set --reason TEXT [--needs TEXT ...] --step "run: cold --vehicle {vehicle}" --step "pause: Key off, wait"`.
  `--step` is one repeatable flag so order is kept. Or `next set --from FILE|-` with the JSON above.
  It replaces any saved plan, and its output (text and `--json`) shows the plan it replaced so the agent can tell
  the person.
- `next show`: the saved plan with its age; a plan that fails the checks is shown marked refused, with why.
  `--json` (D18): top level `saved`, `age_days`, `stale` (over 30 days) and any refused steps with why. Per step:
  `class`, `reason`, `confirm` (`none`, `yes-in-chat`, `go-only`), the command filled in for this car, and the exact
  command to run after a yes (with `--apply` added where it applies).
- `next done --saved STAMP`: marks the saved plan done and clears it, for an agent that ran the steps itself
  (Scott, 2026-12-14; architect D18). Trusts the caller (it only clears a note), with two guards:
  - refuses if the live plan's `saved` differs from `--saved` (taken from `next show --json`), so a plan replaced
    in the meantime is never cleared
  - refuses a plan that holds a `CAR_WRITES` step (those finish only through `go`); the error names
    `go continue` and `next drop`
  `--json` shows the plan it cleared.
- `next drop`: deletes the saved plan.

### Agents running the plan (architect D18)
An agent can't drive `go` (it needs a terminal). It runs the plan itself:
- At session start it runs `autodiag next show --json` and tells the person what was planned, how old it is and
  what setup it needs.
- `confirm: none` (`READ_ONLY`): runs directly, pausing for the person on `pause` steps.
- `confirm: yes-in-chat` (`DATA_HOME_WRITES`): asks the person in chat, showing `reason` and the exact command from
  `next show --json`, never the step's free text; then the harness's own permission prompt applies.
- `confirm: go-only` (`CAR_WRITES`, so `clear`): an agent never runs it. It says the plan has a clear step and tells
  the person to run `autodiag go continue` (or `autodiag clear --yes` by hand). Agents may still save a clear step
  (D17). SAFETY.md: clearing is the owner's call, never the tool's or an agent's.
- When every step ran: `autodiag next done --saved STAMP`. Partway: leave the plan as it is.

### Safety (architect D17, 2026-12-14, supersedes D16's read-only rule)
Scott, 2026-12-14: a plan doesn't have to be read-only; anything beyond read-only needs the user's confirmation.
- **Three classes in a shared allow-list table**, each entry with a plain-words reason:
  - `READ_ONLY`: runs without asking.
  - `DATA_HOME_WRITES`: asks y/N.
  - `CAR_WRITES`: asks for a typed "yes", default no. In 0.1 only `clear`. Active tests join here after 0.1, one
    entry each.
  - Anything else is refused at set and at load. `raw` and `module` stay refused (they send bytes no confirm line
    can describe).
- **The confirm is the approval.** A saved step may never contain `--yes` or `--apply` (refused at set and load).
  `go` adds them only after the person confirms at the terminal. An agent can save a step but never confirm it.
  Each command's own guards still run (clear: fresh scan, RPM 0, 9 to 13 V).
- **What the confirm shows:** the exact command and the allow-list's reason, never the step's free `text` (an agent
  writes that and could undersell the step). Declined: the step is "skipped: not confirmed" and the plan stays.
- **`--odometer` is refused** in saved plans (a reading saved days earlier is wrong when it runs).
- `check_argv` runs at set, at load, and again with placeholders filled, the same as runbook steps.
- **`--from` JSON** goes through the same parser and checks as `--step`, plus: unknown keys refused, `version` must
  be 1, at most 20 steps, no field can mark a step confirmed.
- `next show`, the car file's Next line and "Run it now?" list which steps will ask.
- Runbooks from tickets 19 and 20 keep their own rule (architect; Scott can ask for confirms there later, the table
  is shared).
- Free text (reason, needs, step text) is refused if `runbooks.has_full_vin` hits, the same as answers. No VIN or
  personal data in the file; the personal-data check covers any fixtures added.

### Runbooks save it
- Trigger: an option was picked from a `choose` menu and any of its `run` steps didn't end "ran" (quit, skip,
  Ctrl-C, or failed then skipped). Save the whole option, with `source` set.
- Add an optional `needs` field to `choose` options in the TOML so setup travels into the plan instead of sitting in
  the label. Fill it in for the `continue` options (for example cold start: "engine cold since last night").

### Clearing ("done")
No new history file; `runs/<date>-<runbook>-prompt.md` already records what ran. The plan is cleared only when:
- `go continue` runs the saved plan and every `run` step ends "ran", or
- the same runbook and option (matched on `source`) is picked from a `choose` menu and runs to the end.

A quit or skip partway keeps the whole plan unchanged, not the remainder (setup like a cold soak means starting
over). Agent-set plans (no `source`) clear only by running them through `go`, `next done`, or `next drop`.

### `go continue` offers it first
- Before the existing menu: "Last time you planned: <reason> (saved 2026-12-14, 3 days ago). Needs: <...>. Run it
  now? [Y/n]". Yes runs the steps through the existing runner; no falls through to the usual menu. No saved plan:
  nothing changes.
- Over 30 days old: the default flips to [y/N] and it says the plan may be out of date. Nothing is hidden or
  deleted automatically.
- A plan that fails the checks on load prints "Refused: <why>" and falls through to the usual menu, never a crash.
- The agent hand-off prompt includes the saved plan (reason, steps, age).

### Car file
`autodiag report` adds a "Next" line to `reports/car-file.md` (reason, saved date, needs).

### Skills
- The "Read-only" rule at the top of each skill is about the car and stays as it is.
- **Start:** every skill runs `autodiag next show --json` first and, when there is a plan, offers to run it (as in
  "Agents running the plan").
- **End:** a skill calls `autodiag next set` only when the session decided a next test, and tells the person it
  saved it. No plan after a finished repair or when nothing was decided. When it ran the whole plan, `next done --saved STAMP`.

## Done when
- `autodiag next set/show/done/drop` work with `--json`, through `--step` flags and through `--from`; `set` shows the
  plan it replaced.
- A `go continue` run on the demo car with a saved plan offers it first and runs it; a full run clears it; without
  a plan, behaviour is unchanged (existing tests pass).
- Quitting a runbook after picking a test saves that option, with its `needs`, as the plan.
- `reports/car-file.md` shows the "Next" line.
- Each skill starts with `next show` and offers the plan; each that ends with a decided next test calls
  `autodiag next set`, and `next done` after a full run; the hand-off prompt shows the plan.
- `next done --saved STAMP` clears the plan; a stale `--saved` is refused, and a plan with a `clear` step is refused
  with an error naming `go continue` and `next drop`.
- `next show --json` carries `class`, `reason` and `confirm` for each step, plus `saved`, `age_days`, `stale`.
- Tests, besides the above:
  - a hand-edited plan with a command outside the three classes is refused on load and falls through to the menu
  - a placeholder other than `{vehicle}` or `{newest_scan}` is refused at set
  - `--yes` or `--apply` in a saved step is refused at set and at load
  - `--odometer` is refused; `raw` and `module` are refused
  - `clear` saved, then declined at the confirm: plan kept, nothing sent to the car
  - a data-home write asks y/N; `clear` needs a typed "yes"
  - the confirm text comes from the allow-list reason, not the step text
  - `--from` with an unknown key, a wrong version or over 20 steps is refused
  - a full VIN in reason, needs or step text is refused
  - a plan over 30 days old flips the default to [y/N]
  - a partial run keeps the whole plan
  - `next` works on a listing folder

## Out of scope
The full architect review of tickets 19 and 20 (still open). This ticket only adds `parse_steps` and the `choose`
`needs` field to the engine.
