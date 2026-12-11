# catalyst reference

Supports `SKILL.md`. The weak and failing thresholds, the cruise window, the crossing count and the gate rules live
in `autodiag catalyst` (and the shared gate in `autodiag parts`). This file says how to read them.

## Reading it
- **Mode 06 catalyst test:** one per bank, lower is better, FAIL over the limit. A pass close to the limit is
  "weak". Zeros right after a clear mean not run yet, not a pass. The trend (`autodiag trend`) shows every reading
  with its date and whether it is getting worse, steady or better.
- **O2 switching at steady cruise:** a healthy converter stores oxygen and smooths the upstream swings, so the
  downstream sensor sits fairly steady at 0.6 to 0.8 V. A worn one passes the swings through: the downstream sensor
  starts switching like the upstream one. The ratio is downstream crossings over upstream crossings: ok (storing),
  weak, or not storing.
- **Stuck low:** the downstream sensor sitting near 0 V for most of the cruise is the sensor, or an exhaust leak
  ahead of it. Not a converter verdict.
- **Banks compared:** one bank's downstream sensor switching much more than the other's is named.
- **Mode 06 and O2 disagree** (O2 says not storing while Mode 06 passes): weak, drive and re-scan.
- **No upstream column** (an older log): banks compared only.

## Converter location
From `profile.md`: the bank line (which bank is front or rear) and an engine-facts line that puts the converter
somewhere (manifold, underbody, downpipe, front pipe, Y-pipe). A profile line that says "dealer" or "aftermarket"
wins over the generic note.
- **Manifold converter:** the part is the manifold. OEM usually dealer-only; aftermarket direct-fit often exists.
  Studs and heat shields seize: often a shop job.
- **Underbody:** aftermarket direct-fit is common at parts stores; OEM usually dealer-only.
- EPA-approved in most states; CARB-approved in CARB states.

## Worked lesson: a failing bank behind a vacuum leak
- P0430 stored, pending and permanent. Bank 2's catalyst test at 122% of its limit and getting worse over five
  weeks; bank 1 at 27%, steady.
- At steady cruise, bank 1's O2 ratio was ok and bank 2's was not storing; bank 2's downstream sensor switched
  several times as often as bank 1's, on two separate drives.
- Gate: misfires ruled out (0 counts, monitor complete), but test B said vacuum leak (idle about +24/+30%, 2,500
  about +2%).
- Verdict: **converter NOT YET.** Fix the vacuum leak first (lean-vacuum found two intake leaks). Once the gate
  clears and bank 2 fails twice more, its converter is built into the front exhaust manifold, so the part is that
  manifold.
