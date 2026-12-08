id: 9b
title: autodiag triage <scan>
release: 0.1
status: todo
depends_on: 2

## Scope
- `autodiag triage <scan>`: DTC families and safety stops from the check-engine skill's reference table, moved into
  package data.

## Done when
Every code in the old reference table maps to the same family and safety level; skill calls the command instead of
the table.
