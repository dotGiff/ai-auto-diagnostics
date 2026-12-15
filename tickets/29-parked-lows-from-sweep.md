---
id: 29
title: Low findings parked from the 2026-12-14 bug sweep (15, 21-24, 16, 17, 28)
release: 0.1
status: todo
depends_on: 16 17 22 24
---
## Scope
All low. None turns unknown into none or a pass. Pick up after 0.1 tickets, or fold into slice 11 testing.

**Wording (ticket 16 readers)**
- Scorecard: stored complete and empty, pending silent, says "codes unknown" for stored too. Should say stored none, pending unknown.
- Report car file: "Stored: not read (unknown)" when the stored reply partly decoded; triage and scorecard show the codes read (also on main).
- Clear-check evidence: "permanent codes with no stored code can't be checked" when only pending is unknown (also on main).
- cue --stats: "Stored codes unreadable" when no ECU answered; others say "no ECU answered".
- Garbled PCM reply plus silent TCM names only the garbled reply (`code_gaps` gives one cause per list).
- converter_gate, misfire, cat_check, evap_check, fix_check still say "couldn't decode" for a silent module; pass the scan record to `unreadable_text`.
- Scan record keeps `ecus.<silent>.stored = []` for a module that did not answer (data-format change).

**Command-name guard (ticket 17)**
Not caught: commands without backticks, `"".join([...])`, `+=` across statements, single-quoted spans, an f-string whose command name is `{}`, and backtick spans wrapped across two markdown lines. All current hints are valid.

**Purchase (tickets 22, 24)**
- History checklist writes "Records: <area>" for a symptom issue; reads oddly.
- Year check runs only on a scan VIN or `scorecard vin`, not on `init --vin`.
- Scorecard `--json` and fill-obd text show the full scanned VIN in `vin_match.value` (existing behaviour). Decide before public: last 6 only?
- Scan-copy warning compares only the newest scan.

**Other**
- fill-obd auto-picks only `scan_*.md`; the shipped demo car (.json only) gets "scan: none".
- `inspection plan` on the demo car has 0 photo steps.
- Personal-data block list: terms split across a path separator, Unicode look-alikes, whitespace-only terms, duplicate terms not flagged; a duplicate TOML table named after a term echoes it in the parse error.

## Done when
Each item fixed with a test, or closed with a reason in this file.
