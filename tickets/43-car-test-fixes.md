---
id: 43
title: Fixes from the 2026-12-18 real-car test (scorecard, evap scan, Mode 09 pending)
release: 0.3
status: done
depends_on: none
---
## Why
The first real-car run of the audit fixes (2026-12-18) passed adapter setup, the VIN check, Ctrl-C restore, colors and
the core drive rows, but found wrong results. Two are a scorecard passing what the car itself is failing.

## Scope
1. **Catalyst row ignores stored codes.** `catalyst_b<n>` passes on its sensor ratio while the catalyst code for that
   bank (P0420 bank 1, P0430 bank 2) is stored, pending or permanent. Fix: a code for that bank makes the row a fail.
2. **Evap row passes with no leak test run.** Evap shows pass when both leak tests (0.020", 0.090") are not run and
   only a purge-flow value exists, while P0455/P0457 are permanent. Fix: an evap leak code (P0440-P0457 family)
   stored, pending or permanent is a fail; no leak test run and no code is pending, never a pass.
3. **`evap scan` reads a corrupt scan as clean.** A scan .md it can't parse gives "no evap codes stored/pending",
   Mode 06 "none", exit 0. Fix: name the file as unreadable (UnreadableFile, exit 4), as `evap log` and `trend` do.
4. **Mode 09 NRC 0x78 shown as refused.** `7F 09 78` (response pending) is reported as "refused (negative reply 7F,
   code 78)". Fix: keep reading until the real reply or the timeout, as for other services.
5. **Check:** `log` stopped with SIGINT exited 1, not 130. It ran under `caffeinate`. Reproduce in a test with a
   plain SIGINT to the process; fix only if the code is wrong.
6. Lows: `trend` calls a Ctrl-C'd scan "couldn't read Mode 06 (adapter/read failure)", say it was stopped; the
   "Monitor run counts" row prints raw snake_case names on one long line, use readable names that wrap; `log --help`
   is one unbroken paragraph, break it up.

## Done when
- A made-up scan with P0430 permanent and good bank 2 ratios grades catalyst_b2 fail.
- A made-up scan with P0455 permanent and no leak test run grades evap fail; with no code and no leak test, pending.
- `evap scan` on a corrupt .md exits 4 naming the file.
- A fake adapter answering `7F 09 78` then the CVN gives the CVN.
- Test fixtures are made up; never a real car's scan or log.
