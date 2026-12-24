---
id: 41
title: GM Class 2 active tests ($AE device control)
release: after 0.3
status: mechanism built (2026-12-24), no test ships yet (owner, 2026-12-16: active tests in scope)
depends_on: 38, 40
---
## Why
Some GMT800 faults show only when a part is commanded: cluster stepper motors (gauge sweep), fuel pump, EVAP vent for a
smoke test, fans. `$AE` bytes differ by PCM operating system, and almost none are public.

## Scope
1. `$AE` through its own path: test named in the profile, keyed by module plus OS ID (`$3C 0A`); unknown OS = refused.
2. First tests: IPC gauge sweep (`6C 60 F1 AE 20 FF FF ...`, reported on a 2006 cluster), PCM fuel pump (about 3 s),
   each confirmed on a real truck before it ships enabled.
3. Every step in code: car state checked first (park, speed 0, key on, engine off or running as the test needs),
   resent at least every 2 s while running, `$20` return to normal on every exit, a timer, the person types yes at
   the terminal. Disclaimer as in VISION.

## Done when
- Fake-car tests for each safety step and the hand-back on Ctrl-C and errors.
- Gauge sweep confirmed on a real GMT800 cluster.

## Notes, 2026-12-24
Scope 1 and 3 are built and tested on the fake car only. Park is not read from the car: the person confirms it.
Scope 2 is open, since neither test has everything it needs from a source:
- Gauge sweep: the bytes are reported for a 2006 cluster (`AE20FFFF00000000`), with no OS ID.
- Fuel pump: no bytes, no OS ID.

To finish: read the module's OS ID with `autodiag module discover`, find a source with the bytes for that OS ID, add
an `ActiveBytes` with `confirmed=False` (CONTRIBUTING.md, Active tests), then run it on the truck with
`--try-unconfirmed`. Set `confirmed=True` for that OS ID once the part moves and returns to normal.

Reported, not proven: a module drops the test about 2 s after the last send. A killed process, lost power or a pulled
adapter can't send the hand-back; the answer then is key off.
