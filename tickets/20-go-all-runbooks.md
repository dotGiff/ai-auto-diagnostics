# 20. `autodiag go`: the other nine runbooks, plus fixes from the first real run

status: done (2026-12-12, merged locally as 8f7c5b6 after 2 qa rounds)

Ticket 19 shipped `autodiag go` with one runbook (`continue`). Add the other nine from `docs/runbooks.md` as runbook
files, and fix what the owner hit on the first real run. Architect has not reviewed the design yet (owner's call,
2026-12-12); keep changes to the engine small and in the same style.

## Fixes from the first real run
1. **A wrong answer re-asks with no reason.** At a pause, typing `3` re-printed the same question. Say what is
   allowed: "Press Enter (nothing typed) when done, s to skip, q to quit." Same for every prompt: name the valid
   answers on a wrong one.
2. **Make pauses obvious.** Step numbers like `[4]` read like menu choices. Make physical steps stand out (for
   example a `DO THIS:` line) and say "press Enter".
3. **File times are copy times.** `show newest` printed 22:56 for a log from 12-05: the files were copied, so
   `st_mtime` is wrong. Use the date and time in the file name when it has one (`scan_YYYY-MM-DD_HHMM`,
   `YYYY-MM-DD_<test>_HHMM`, `enhanced_YYYY-MM-DD_HHMM`), else the file time marked "(file time)". Same for picking
   the newest scan (`_newest`, `_newest_scan`): order by the name's timestamp first.
4. **`show newest` for scans** should show the newest `scan_*.json` (what the steps use), and list an enhanced
   report separately if newer.

## New step kind: `ask`
Runbooks need answers (a listing URL, year, make, model, price, odometer, a code, a friend's car name). Add `ask`:
`key`, prompt text, optional `default`, optional check (`int`, `vin-ending` (6 characters), `name` (vehicle name
rule), `code` (a DTC), `text`), optional `optional = true` (Enter leaves it unknown, never "none"). Answers fill
`{key}` placeholders in later steps, after the command is split (one answer stays one argument, as today). A step
whose placeholder was left unknown is skipped with a reason. `--plan` shows asks as asks and runs nothing.

Remember answers per car in the vehicle folder (`runs/answers.toml`) and offer the last one as the default, except
odometer and price (always ask). Never store a full VIN: `vin-ending` only.

`car` step: for runbooks that start with a new car (new car, friend's car, used car), a step that runs `car new` or
`scorecard init` from the asks, then makes that car the chosen car for the rest of the run.

## The allow-list
The rule stays: **nothing a runbook runs may write to the car.** `clear`, `raw`, `module` writes and anything that
talks to the adapter except reading stay refused. Writes to the data home are now needed (car new, scorecard,
previsit answer, maintenance log, fix-check start), so split the list in two:
- commands that only read (today's list), and
- data-home writes allowed by command and action, each named in the list with a one-line reason.
`--apply` on `fix-check status` is allowed only in runbook steps that ask first ("Save this verdict? [y/N]").
Keep the existing bypass tests; add tests for each new allowed write and that `clear` stays refused everywhere.

## The nine runbooks (source: `docs/runbooks.md`)
Short names for `autodiag go <name>`: `buy` (1, used car: part A at home, part B at the car, a `choose` between
them), `friend` (3), `new-car` (4), `light` (5, check engine), `after-repair` (6), `compare` (7), `sell` (8),
`shop` (9), `drain` (10). Order the picker as the doc does, `continue` second. Follow the doc's steps; where a step
is a skill-only action (for example drafting a seller message), make it the agent hand-off's job and say so.
Every runbook ends with the agent hand-off, with a prompt built from that run.
- `drain`: show `brief charging-drain`, the 10 A meter safety line as a pause, and never run a step while the meter
  is in series.
- `friend`: `car new` without `--set-default`; the prompt and any shared text never hold the friend's full VIN.
- `sell`, `shop`: remind before showing the car file that it may hold details to remove before sharing.

Done when:
- All ten runbooks load, pass the allow-list, and have a `--plan --json` test; each has one scripted end-to-end
  test on the fake adapter (fake TTY) covering its asks.
- The four fixes above have tests (wrong answer names valid answers, file-name times beat file times, newest scan by
  name).
- `ask` covers: each check, optional left unknown and the dependent step skipped, remembered default, no odometer
  or price remembered, no full VIN stored.
- `docs/runbooks.md` says `autodiag go <name>` at the top of each runbook; `docs/commands.md` regenerated.
- Full pytest, ruff check and format, personal-data check (`--history`), harness-word check, docs_gen check pass.
  No em or en dashes.

Not in this ticket: generating `docs/runbooks.md` from the runbook files.
