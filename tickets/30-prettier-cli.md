---
id: 30
title: Make the command line output modern and fun to use
release: after 0.1
status: built, qa passed 2026-12-15; owner tries it on a real car
depends_on: 0.1 release
---
## Why
The owner (2026-12-15): the CLI is "ugly and not fun to use". Make it look and feel modern.

## Scope
1. Pick a library that fits. Today the only runtime dependency is pyserial.
   - Candidates: Rich (tables, colour, panels, progress, live views), Textual (full-screen apps), prompt_toolkit or questionary (prompts).
   - Weigh: install size, Python 3.11+, macOS and Linux, how it behaves when the output is piped, and whether `go`'s prompts and live views (scan, log, cue) benefit.
   - A short written comparison and a recommendation for the owner to choose.
2. Apply it command by command: scan results, triage, scorecard and status, report, `go` runbooks, `next`, errors with their fix line, progress during scans and logs.

## Rules
- `--json` output does not change at all; agents depend on it.
- Plain text when stdout is not a terminal, or when NO_COLOR or `--plain` is set. The plain text stays readable, and tests can check it.
- Errors still name the fix. Exit codes are unchanged.
- Read-only OBD safety and every confirm prompt behave the same (typed "yes" stays typed "yes").
- docs_gen and the help text stay in step.

## Done when
- The owner picks the library from the comparison.
- Every command's text output uses it, with the plain fallback tested.
- `--json` is byte-identical to before (golden tests).
- The owner tries it on a real car and likes it.

## Library comparison (research, 2026-12-15)
| Library | Gives us | Size / deps | Piped, NO_COLOR | Licence | Maintained |
|---|---|---|---|---|---|
| Rich 15.0 | colour, tables, panels, progress, live status, styled typed prompts | ~1.6 MB wheels, 3 deps (markdown-it-py, mdurl, pygments) | colour off when piped or NO_COLOR | MIT | active |
| rich-argparse 1.8 | coloured `--help`, drop-in for argparse | 25 KB, needs Rich | as Rich | MIT | active |
| Textual 8.2 | full-screen apps | heaviest; no piped form | n/a | MIT | active |
| prompt_toolkit 3.0 / questionary 2.1 | arrow-key menus, completion | ~1 MB with wcwidth | prompts only | BSD-3 / MIT | slow |

Recommendation: Rich plus rich-argparse. **Owner picked Rich plus rich-argparse (2026-12-15).** Keep `go`'s typed answers and typed "yes" (Rich `Prompt`); no arrow-key menus.

Notes for the build:
- `--plain`, non-TTY and NO_COLOR keep today's plain `render_text` path, not Rich with colour off (Rich still draws boxes when piped).
- Commands hand over structured rows or an optional renderable that `cli.py` uses only on a terminal; `--json` reads only `Result.data` and is untouched.
- `docs_gen` keeps the plain help formatter.
- Measure Rich's import time on the Pi; import it lazily on the terminal path if slow.
- Biggest gains: scan (spinner, codes table), log (live panel), triage, scorecard status and grade, errors (cause red, fix green), go runbook steps, next, help.
- Build after tickets 31 to 33 merge: it touches every command's output.
