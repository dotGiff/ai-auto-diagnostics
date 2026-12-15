---
id: 31
title: drive/ commands (start, stop, status, mics), watcher and drive clock
release: 0.2
status: done (qa passed 2026-12-15)
depends_on: 29
---
## Why
0.2 slice 1 (DEVELOPMENT_PLAN "0.2: drive and Pi"). The old repo's drive code moves into autodiag so the Pi can
leave car-diag. Port it with its tests; don't rewrite verdict or timing logic.

## Scope
1. `src/autodiag/drive/` from the old repo (`~/personal/car-diag`, read only):
   - `tools/drive.py` -> `autodiag drive start|stop|status|mics`
   - `tools/drive_watch.py` -> the watcher `drive start` runs in the background (spoken alerts)
   - `tools/drive_clock.py` -> moving time vs logging time
   - Tests: `tests/test_drive_clock.py`, and the drive and watcher parts of other old tests.
2. Logging goes through the existing `capture/log.py` (it already has the drive rows, new-code captures and the
   heartbeat), and every car read goes through the adapter guard. Nothing new reaches the car.
3. Watcher output (ARCHITECTURE "Drive watcher"): ALERT, WATCH, CUE and capture lines go to the agent stream;
   SUMMARY lines go only to `logs/<drive>.summary.txt`.
4. Settings move from environment variables to `config.toml` (`[drive]`: mic device, hours, drive cue, and so
   on). Open question 4: carry today's env vars one for one; list each old name and its new key in
   docs/data-format.md.
5. Drop the end-of-drive `cloud sync` push and anything else from `cloud.py`. No sync code (VISION non-goal).
6. `--mic` recording stays (ffmpeg); transcription is ticket 32. A drive without `--mic` needs no extra.
7. Every command: `--json`, errors that name the fix, help text, docs_gen, and the command-name guard.

## Rules
- Test fixtures are made up. Never copy a real drive log, scan, odometer, VIN or location from the old repo or
  `~/autodiag`, even renamed. Build drive CSVs with a fixture script, like `tests/fixtures/*/make_fixtures.py`.
- Never read or write `~/autodiag`. Tests use a temp data home.
- No car or adapter in tests (the existing fake adapter).

## Done when
- The old drive and clock tests pass on made-up fixtures.
- A replay of a made-up test drive through the watcher puts no SUMMARY line on the agent stream, and writes them
  to the summary file.
- `drive start`, `status` and `stop` run end to end against the fake adapter.
- Full suite, ruff, docs_gen, harness-word and personal-data checks pass.
