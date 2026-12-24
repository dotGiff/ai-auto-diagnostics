---
id: 37
title: Arrow-key menus for questions with options
release: after 0.2
status: in progress (built 2026-12-24; the owner still has to try it in `go`)
depends_on: 30
---
## Why
The owner (2026-12-16): where there's a multiple-choice question, move between the options with the up and down
arrows instead of typing the letter or number next to the option. Ticket 30 changed colour and layout only and kept
typed answers.

## Scope
1. Every question with a fixed list of options (`go` runbook steps, `Answer (...)` keys, the pickers in analysis and
   capture) shows a menu: up and down arrows move, Enter picks, the current option is highlighted.
2. Typing the option's number or letter still works in the menu.
3. Built on the standard library's terminal handling (termios, tty), no new dependency, so the Pi install stays small.
   prompt_toolkit or questionary only if that proves unworkable; say why.

## Rules
- Safety confirms stay typed: anything that acts on the car, and every confirm that needs a typed "yes" today, keeps
  the typed "yes". A stray Enter never approves one.
- Not a terminal (piped, an agent), NO_COLOR, TERM=dumb or `--plain`: today's typed answers, unchanged.
- The terminal is always restored on exit, Ctrl-C and errors.
- `--json` and exit codes unchanged. macOS and Linux; Python 3.11+.

## Done when
- Each option question answers by arrows plus Enter and by typing, with tests driving the menu through a fake terminal.
- The typed fallback is tested when not a terminal.
- A test shows a safety confirm still needs typed "yes".
- The owner tries it in `go` and likes it.

## Notes
- 2026-12-24: built in `src/autodiag/menus.py` on termios, no new dependency. The pickers in analysis and capture choose
  in code and never ask, so they needed no change. After a failed step, Retry is highlighted, so Enter retries; a step
  that writes to the car keeps the typed r, s or q. Tested on macOS only, not on Linux or the Pi.
