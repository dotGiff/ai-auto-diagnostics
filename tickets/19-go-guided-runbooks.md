# 19. `autodiag go`: guided runbooks (first cut: continue yesterday's tests)

status: done (2026-12-12)

Today a runbook (`docs/runbooks.md`) is a page to read, and every command needs its flags typed from memory. Add one
easy command that asks for what it needs, runs the steps in order, pauses for the physical ones, and ends by opening
an agent with the skills loaded and a prompt already filled in.

First cut: one runbook, runbook 2 in `docs/runbooks.md`, "Continue last night's tests on your car, this morning".
Design is this ticket's own (an architect review comes after, before more runbooks are added), so keep the shape
simple and easy to change.

## The command
`autodiag go [runbook] [--vehicle NAME] [--plan] [--no-agent] [--json]`
- `autodiag go` with no runbook: a numbered list of runbooks (one today), pick by number. `autodiag go continue`
  jumps straight in.
- **Car:** use `--vehicle`, else `[defaults] vehicle`, and say which car it picked. With neither, list the cars in
  `vehicles/` and ask. No cars: the error names `autodiag car new`.
- **Interactive and for people only.** Needs a real terminal (stdin is a TTY). Without one, or with `--json`, exit 2
  and the error names `autodiag go <runbook> --plan --json`. `--plan` prints the steps with no prompts and runs
  nothing (with `--json`, a list of steps with their kind, text and command).
- Every other command keeps working exactly as it does.

## Runbooks are data
- One file per runbook in the package (TOML, read with `tomllib`), e.g. `src/autodiag/runbooks/continue.toml`:
  name, title, one-line summary, and an ordered list of steps.
- Step kinds:
  - `run`: an `autodiag` command line, run as a child process (`sys.executable -m autodiag ...`) with the chosen
    `--vehicle`, its output shown as is. On a nonzero exit, show the error and ask retry, skip or quit.
  - `pause`: a physical step in plain words ("Key ON, engine off. Enter when ready"), Enter continues, `s` skips,
    `q` quits.
  - `choose`: a short menu of next steps (each a list of `run` and `pause` steps), plus "none, hand off to the agent".
  - `when`: run a step only if a file exists in the vehicle folder (for example `fixes.json` before `fix-check status`).
  - `agent`: the hand-off (below).
- **Read-only.** A runbook step may only call read-only commands. Keep an allow-list in code; `clear`, `raw` and any
  write to the car are refused when the runbook loads, with a test that every packaged runbook passes it.

## The continue runbook (from `docs/runbooks.md` runbook 2)
1. `report`, then show the car file's status line and open items (codes, repair items).
2. Show the newest file in `logs/` and `scans/` with their times. Say to rerun a log under a new name if it stopped early.
3. Pause: key ON, engine off (do not start it). Then `scan`.
4. When `fixes.json` exists: `fix-check status`. Then `trend`, then `triage`.
5. Choose the next test: cold start (`log cold_start 600 --wait --cue "Logging. Start the engine."`, then `cold`),
   charging (`charging guide`, then `charging check`), warm idle (`brief idle-2500`), cruise (`brief cruise`), or
   none.
6. `report` to close out. Remind: record the odometer from the car, not from memory.
7. Agent hand-off.

## Agent hand-off
- Build a prompt from what this run saw: the runbook, the car name, today's scan file, open codes, fix-check verdicts,
  which steps ran or were skipped, and "pick up from here". Never a full VIN or anything personal (last 6 VIN
  characters at most).
- Always print the prompt and save it to the vehicle folder (`runs/<date>-<runbook>-prompt.md`) so it can be pasted
  into any agent.
- Then ask "Open the agent now? [Y/n]". The launcher comes from `config.toml`: `[agent] command` (default `claude`)
  with the plugin directory and the prompt passed so the skills load, started in the data home. Harness agnostic:
  only the config names Claude. Command not found: print the fix (install it or set `[agent] command`) and exit 0;
  the saved prompt still works. `--no-agent` skips the question.

Done when:
- Tests cover: the picker, `go continue` end to end on the fake adapter with scripted answers (fake TTY), skip and
  quit, a failing step (retry, skip), the `when` step with and without `fixes.json`, no TTY and `--json` (exit 2,
  names `--plan`), `--plan --json`, the allow-list refusing `clear` and `raw`, the prompt has no full VIN, and the
  launcher (stubbed) gets the plugin directory, the prompt and the data home as its working directory.
- `docs/commands.md` regenerated (`docs_gen`); README and `docs/runbooks.md` runbook 2 say `autodiag go continue`
  runs it; `AGENTS.md` template says `go` is for people, agents call the plain commands.
- Full pytest, ruff check and format, personal-data check (`--history`), harness-word check all pass.

Not in this cut: the other nine runbooks, generating `docs/runbooks.md` from the runbook files, remembering answers
between runs.
