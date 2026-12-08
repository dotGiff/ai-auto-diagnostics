id: 9b
title: autodiag triage <scan>
release: 0.1
status: done (qa passed 2026-12-08; CI waits on first push)
depends_on: 2

## Scope
- `autodiag triage <scan>`: DTC families and safety stops from the check-engine skill's reference table, moved into
  package data.

## Done when
Every code in the old reference table maps to the same family and safety level; skill calls the command instead of
the table.

## Notes
- Source tables: the old check-engine skill's reference file ("Safety stops", "Families") and the skill's "Triage:
  which family to work first" rows. Now `src/autodiag/data/triage.toml`.
- Old skill check-engine: calls the command instead of the table. When slice 9 ports it, its family table, safety
  stops and triage rows go; it runs `autodiag triage <scan>` and keeps the tests, symptoms and escalation text.
- Scan input: slice 4 isn't built, so `commands/triage.py` holds the smallest reader it needs (`codes`,
  `dtc_undecoded`, `mil`). Swap it for the shared scan loader when that lands.
- Rows match listed codes only. Old row 1's non-code signs and the wording-based matches ("circuit low/high/open",
  "excluding circuit codes") stay with the skill.
- Widened on purpose (PM, 2026-12-08), erring toward safety: every misfire code (P0300 to P0312, P0316) is the
  safety row with the flashing-MIL stop, not only the old literal `P030x`. Cylinders 10 to 12 and startup misfire
  carry the same risk.
- Codes from the old skill's routing text only, now mapped: P0626, P2503, P2504 to the charging family and safety
  row; P0117, P0118, P0480 to the cooling row (rank 7). P0480 has a new `cooling_fan` family row.
