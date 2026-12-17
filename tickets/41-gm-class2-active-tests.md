---
id: 41
title: GM Class 2 active tests ($AE device control)
release: after 0.3
status: todo (owner, 2026-12-16: active tests in scope)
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
