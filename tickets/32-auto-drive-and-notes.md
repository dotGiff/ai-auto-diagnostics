---
id: 32
title: auto_drive (key-on watcher) and drive notes (voice)
release: 0.2
status: done (qa passed 2026-12-15)
depends_on: 31
---
## Why
0.2 slice 1, second half. The Pi starts a drive log by itself at key-on, and spoken notes from a drive are
transcribed and lined up with the log.

## Scope
1. `tools/auto_drive.py` -> `autodiag drive auto run|status|settings`. Same thresholds, caps and start reasons
   (key on, engine running, booted running, car on). Port reads (ATRV, 0100) go through the adapter guard; it
   opens the port exclusively and lets a manual scan take it between polls, as today. Thresholds live in
   `config.toml` (`[drive.auto]`), not `.car-diag.json`.
2. `tools/drive_notes.py` -> `autodiag drive notes ...` (transcribe, line up with the log, pending, decide,
   `--apply` into the scorecard). Transcription is the `[voice]` extra (faster-whisper, numpy); without it the
   command says how to install it.
3. Tests: `tests/test_auto_drive.py`, `tests/test_auto_drive_sim.py`, `tests/test_drive_notes.py`.

## Rules
Same as ticket 31: made-up fixtures only (made-up voltage traces, made-up transcripts), no `~/autodiag`, no car.

## Done when
- The old auto_drive (including the simulation) and drive_notes tests pass on made-up fixtures.
- `pip install 'ai-auto-diagnostics[voice]'` adds transcription; without it, `drive notes` names the fix.
- Full suite and all checks pass.
