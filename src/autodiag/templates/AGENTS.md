# autodiag data home

This folder is an autodiag data home: car data for read-only OBD-II diagnostics. The `autodiag` command reads and
writes it. Code lives elsewhere; nothing here is code.

## Ground rules for agents
- Run `autodiag commands --json` for the list of commands, their arguments and result keys. Pass `--json` to any
  command for one JSON object. On failure a command prints `{error, cause, fix}`; do what `fix` says.
- autodiag only reads from the car. Never try to clear trouble codes, reset adapters or write to a module unless
  the owner asks in so many words, and say what it will erase first.
- Never invent readings. Every number you report comes from a file here or from an `autodiag` result.
- Personal data stays here. When you quote a VIN, show only its last 6 characters. Never copy location, names or
  contact details out of this folder.
- Never delete or overwrite files here. autodiag writes new timestamped files; keep it that way.
- `autodiag go` is a guided runbook for a person at a terminal. Agents never run it: call the plain commands
  instead (`autodiag go <runbook> --plan --json` lists a runbook's steps). A prompt `go` saved for you is in the
  vehicle folder's `runs/`.
- autodiag never assumes which car it is plugged into, and neither do you. When a `--json` result has a
  `car_question` (`drive status` and `drive stop` in `details`, `brief`, `next show`, `scan`, `log`, `leak-hunt`,
  `charging log`, `cat-temp`), or a drive's alert stream has a `WATCH ... car not known` line, it isn't known which car
  a drive, a log or a scan is of. Once the car is parked (never while they drive: `drive status` shows whether any
  drive runs), ask the owner `question`, naming the `cars` that fit, else the `saved_cars`. Then run its `command` with their answer.
  For a car that isn't saved, ask its year, make and model and run `new_car_command` first. Never answer for them,
  from the default car or anything else. A null `car_question` means nothing is waiting.
- When the owner asks whether autodiag has an update, run `autodiag pi update --check --json` (on any machine; it
  changes nothing) and tell them. Update only when they ask for it, with the `command` it gives.
- Unknown is never "none". A code, module or test that wasn't read is "not read" or "not run yet", never clean.

## Skills
autodiag ships skills (open Agent Skills format): when and why to run each test, when to stop, when a shop is
needed. `autodiag commands --json` gives their folder as `skills_dir`. Start with `check-engine` for an owned car and `car-intake`
for a car you are thinking of buying. Load them the way your agent loads skills, or read the `SKILL.md` you need.
Each command's arguments come from `autodiag <command> --help`, never from a skill.

## Layout
- `config.toml`: settings. A command flag wins over an `AUTODIAG_*` env var, which wins over this file.
- `.autodiag-format`: the data format version. Do not edit it.
- `vehicles/<year-make-model>/`: one folder per car. Make a new one with `autodiag car new`, never by hand.
  - `profile.md`: what the car is.
  - `scans/`, `logs/`, `reports/`, `docs/`, `photos/`: captures and write-ups, newest by file name.
  - `repair-log.csv`, `maintenance.json`, `parts.json`, `fixes.json`, `scorecard.json`, `history.csv`.
  - `reports/car-file.md`: the car's current state, rewritten by `autodiag report`.
  - `runs/`: prompts `autodiag go` saved for an agent, one per run, and `next.json`, the car's saved next step:
    read it with `autodiag next show --json`, change it only with `autodiag next`.
- `listings/`: cars being considered for purchase.

The full file contract is `docs/data-format.md` in the ai-auto-diagnostics project.

## Notes from the owner
Add anything agents should know about these cars below this line. `autodiag init` never rewrites this file.
