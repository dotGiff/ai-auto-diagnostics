---
id: 30
title: Make the command line output modern and fun to use
release: after 0.1
status: todo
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
