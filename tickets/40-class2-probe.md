---
id: 40
title: Class 2 probe: what a real GM truck answers
release: 0.3
status: todo
depends_on: 38
---
## Why
Most GMT800 facts are forum reports: module addresses past the PCM, which `$22` PIDs answer (misfire counts, run
time, oil life), whether the cluster gives mileage. One short probe on a real truck settles them.

## Scope
1. `autodiag module discover` on Class 2: `$3F` to FE and list who answers, then `$3C` IDs per module. Key on, engine
   off, under a minute.
2. An opt-in PID sweep on the PCM (`$22` over a named list first: GM's Global A numbers for misfire, run time, oil
   life, odometer; then a bounded range), read only, rate-limited, stops on any negative answer storm. Saves a
   probe file in the car's folder that the owner can share with the project after removing the VIN.
3. A doc page: how to run it at a seller's truck in two minutes.

## Rules
Read only. Same guard as 38. Never `$23`, `$28` or 4x.

## Done when
- Fake-car tests; the owner runs it on one real truck and the result updates the research notes and ticket 39 labels.
