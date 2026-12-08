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

## Layout
- `config.toml`: settings. A command flag wins over an `AUTODIAG_*` env var, which wins over this file.
- `.autodiag-format`: the data format version. Do not edit it.
- `vehicles/<year-make-model>/`: one folder per car.
  - `profile.md`: what the car is.
  - `scans/`, `logs/`, `reports/`, `docs/`, `photos/`: captures and write-ups, newest by file name.
  - `repair-log.csv`, `maintenance.json`, `parts.json`, `fixes.json`, `scorecard.json`, `history.csv`.
  - `reports/car-file.md`: the car's current state, rewritten by `autodiag report`.
- `listings/`: cars being considered for purchase.

The full file contract is `docs/data-format.md` in the ai-auto-diagnostics project.

## Notes from the owner
Add anything agents should know about these cars below this line. `autodiag init` never rewrites this file.
