---
id: 40
title: Class 2 probe: what a real GM truck answers
release: 0.3
status: built; truck run, labels and doc page done 2026-12-24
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

## As built (2026-12-17)
- `autodiag module discover` on a Class 2 profile runs the probe (no parallel command): `3F` to every node
  (header `6C FE F1`), then `3C 0A`, `04`, `08` per profile module (a silent one is asked once). A module that
  answers `3F` but is not in the profile is listed and never asked anything else; no address outside the table is
  addressed. Reply headers to `3F` other than `6C F1 <sender>` are kept as header bytes only (`other_headers`).
  No new module after 60 s. Saves `scans/class2_probe_<stamp>.md` + `.json` and merges `module_inventory.json`.
- `--sweep` (opt-in): `22 <id> 01` to the profile's `sweep_module` (PCM) only. Named first: misfire counts cyl 1-4
  `1205-1208` and cyl 5-8 `11EA-11ED` (reported, one forum list; current and history may be swapped), `1940`,
  `1110`, `1954`. Then `1100-11FF` or `--range`. Caps in code: 512 parameters, 180 s, 10 a second, stops after 8
  refusals / cut-short replies / adapter errors in a row (7F 31 and silence don't count), or after 24 silent
  answers in a row. A stop part-way (Ctrl-C, error) keeps what was asked.
- Guard: new `CLASS2_PROBE` allow-list (`3F` only to FE, `3C` ID blocks 04/08/0A only to profile modules, `22 .. 01`
  only to the sweep module), `class2_probe_blocked`, `Elm.probe_request`, `ModuleLink.probe`. `ATSH 6C FE F1` is the
  only new header, and only the probe's link may set it (`probe_link_blocked`; `link_blocked` still refuses it);
  `Elm.cmd` refuses generic reads while it is set. No profile can enable `3F`.
- Run time, oil life by `22` and odometer: no public PID found, so no named entry; the range is how a truck shows
  them. Probe file holds no VIN: VIN blocks never read, sweep replies that read as VIN text redacted (ID blocks only when they match the car's known VIN), raw adapter lines not saved.
- 2026-12-24: oil life by `22` does have a published PID, `119F` (ticket 42). It is now a named entry.
- Real truck only: whether modules answer `3F` with header `6C` (some tools use priority `8C`); which addresses
  answer; which PIDs answer and what the bytes mean; real timing per request.
- Doc page: `docs/class2-probe.md`.

## Real truck, 2026-12-24
- Probe: exit 0 in 11.6 s, adapter restored. With `--sweep`: exit 0 in 65 s, 262 of 262 asked, 87 answered, no early
  stop. The sweep needed protocol 2 forced (ticket 44).
- **`3F` to FE:** nobody answered, with any header. The `3C` reads are what found the modules, so an empty `3F` list
  must not be read as "no modules".
- **`3C` replies** came with header `6C F1 <addr>`; no `8C` seen. PCM, EBCM 29 and BCM gave ID blocks. SDM and IPC refused
  them (`7F .. 31`). EBCM 29 answered with filler (`FF FF FF FF FF FE`): show that as "no ID", not as an ID.
- **Misfire counts** `1205-1208`, `11EA-11ED` answered, all 00 with the engine off. Not proven to be misfire counts.
- `22 1954` (named entry) was refused (`7F .. 31`), as were the other 174 that didn't answer.
- Research notes are updated in the owner's workspace.

**Left:** the ticket 39 labels, and `docs/class2-probe.md`: `3F` may get no answer, `8C` was not seen, and what to do
when the truck won't connect (once ticket 44 settles it).
