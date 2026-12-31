# Saved next step: first and last

Every autodiag skill follows this, at the start of the session and at its end. One copy for all the skills; each
`SKILL.md` points here.

- **First:** run `autodiag next show --json` for the car. When it holds a plan, tell the owner what was planned,
  how old it is (`stale`: over 30 days, may be out of date) and what it `needs`, and offer to run it. Each step by
  its `confirm`: `none`, run it (stop for the owner at each `pause`); `yes-in-chat`, ask the owner first, showing
  its `reason` and exact `command`, never the step's own text; `go-only` (clearing codes), never run it: say the
  plan has a clear step and the owner runs `autodiag go continue`. Every step ran: `autodiag next done` with the
  plan's `saved` stamp. Partway: leave the plan as it is.
- **Which car:** `next show --json`, `brief --json`, `drive status` and `drive stop --json` (in `details`), and the
  `--json` result of `scan`, `log`, `leak-hunt`, `charging log` and `cat-temp` have a `car_question` while a drive, a log
  or a scan waits until the owner says which car it was; a drive's `_watch.txt` then has a `WATCH ... car not known`
  line. Once they are parked (`drive status` shows whether any drive runs), ask them its `question`, then run its
  `command` with their answer (for a car that isn't saved, `new_car_command` first). Never pick the car yourself.
- **Where:** run plan steps from the data home, the `run_from` folder in `next show --json`, so a bare file name
  in a step can't pick up a file from the folder you happen to be in.
- **Last:** only when this session decided a next test, save it with `autodiag next set` (`--help` for its
  arguments) and tell the owner it is saved. No plan after a finished repair or when nothing was decided.
