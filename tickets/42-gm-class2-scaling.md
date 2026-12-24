---
id: 42
title: GM Class 2 scaling: named reads and Mode 06 pass/fail
release: 0.3
status: in progress
depends_on: 39, 40
---
## Why
Ticket 39 shows trans temp, TCC, oil life and Class 2 Mode 06 as raw hex. A buyer needs degrees, percent and a pass
or fail per Mode 06 test.

## Scope
1. Scale `22 1940`, `22 1110`, `$3C 6D` from a real truck's values (ticket 40 probe) against what the dash or a
   known tool shows; cite the source of each formula.
2. Class 2 Mode 06: per component ID scaling, signedness and limit type from GM's free PDF, test by test; grade
   pass or fail only for the ones decoded with confidence, raw for the rest.

## Rules
As ticket 38. Fixtures made up.

## Done when
- Fake-truck tests for each decoded value; one real truck agrees.

## Notes
- 2026-12-24: item 2 is built from GM's document (rev3, no model years named). A 0 under a minimum gets no verdict,
  since the document doesn't say how a cleared result reads. A 0 under a maximum counts as a pass: check that on a
  real truck after a clear. Item 1 and the real truck check are still open.
