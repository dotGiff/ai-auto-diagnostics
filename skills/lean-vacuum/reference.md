# lean-vacuum reference

Supports `SKILL.md`. The thresholds (lean, rich, borderline, one bank, pinned, spray hit, masked) live in
`autodiag lean`; its verdict says which one applied. This file keeps where to spray and how to prove a hit.

## Where to spray (closest to the scope first)
Look up this engine's layout before the test and list the spots in the profile. Typical order:
| Scope | Spots |
|---|---|
| Both banks, or a one-bank engine | Intake boot between MAF and throttle body (cracks, clamps) · throttle body gasket · upper intake (plenum) gasket seams and bolts · PCV valve, hose and grommet · brake booster hose, check valve and its port on the intake · MAP sensor seal and bolt · purge line at the intake · small vacuum lines · EGR valve gasket · oil filler cap and dipstick seal |
| One bank | That bank's lower intake (runner) gasket · injector O-rings on that bank · vacuum ports on that side · then an **exhaust** leak ahead of that bank's upstream O2 (below) |
Spots under the plenum (the PCV on many V6s) can't be sprayed: list them as "not tested" and inspect them when the
intake comes off.

## Not a vacuum leak
- **Exhaust leak ahead of the upstream O2:** outside air is pulled in on exhaust pulses, the sensor reads lean and
  the computer adds fuel. Spray won't find it. Look for soot at the manifold joints, a tick on a cold start that
  fades as it warms, or a cracked manifold. Usually one bank.
- **Fuel delivery:** lean at 2,500 and worse under load. Fuel pressure needs a gauge (parts-store loaner) or a
  shop. Some cars report rail pressure; the scan shows it when they do.
- **MAF under-reading:** lean everywhere, MAF g/s low for the engine (check-engine reference §MAF). MAF cleaner (not
  carb cleaner) on the sensor wire, key off, let it dry fully.

## Spray drift (why one hit isn't proof)
Cleaner vapour spreads and gets pulled toward the nearest leak. A hit at one spot can come from a joint a few
inches away.
1. **Repeat:** same spot, same burst. No second hit: a fluke or a fan cycle.
2. **Aim away:** neighbours within a hand's width, one at a time, nozzle pointed away from the suspect. The
   strongest response wins.
3. **Press or wiggle:** no spray. Press the joint or wiggle the hose for 15 to 20 s while logging; the trims drop
   if pressing seals it. A hand often can't seal a gasket.
4. **Tape or cap and re-spray:** tape seals a hose joint from outside. Still hits: the air gets in somewhere the
   tape doesn't cover (a cracked port, or the gasket under it).
5. **Distance:** two hits more than about 25 cm (10 in) apart are two leaks, not drift.
Write each check in the spray table with its result.

## No wideband (no leak hunt)
`autodiag leak-hunt` needs wideband λ and short-term trim on both banks. Everything else:
1. In the background, `autodiag log` with the test name `spray_hunt`, long enough for the session (it reads
   short-term trim, MAF and RPM every row).
2. For each spot: `autodiag cue` "Spray <spot> now", then `autodiag lean mark` with the spot's name right after.
3. 10 to 15 s later, `autodiag lean spray` on the log `lean mark` named. It lines each mark up with the log: HIT (grade, trim before and after),
   no response, or MASKED (an airflow jump covered the window: spray again).
4. A pinned short-term trim (near +50%) can't rise and barely falls: a real hit may show only on the other bank,
   or not at all. Dips right after a fan cycle are the trim climbing back and are skipped. Repeat a spot whose
   mark shows no response, and wait out fan cycles; on a slowly hunting trim wait about 20 s between sprays.
Hand-written marks may be late: a hit up to 30 s before a mark still counts, flagged "mark written late?". Marking
right after each cue avoids that.

## Worked lesson: a V6 with two intake leaks
- Test B: vacuum leak, both banks, high confidence. Idle about +24% and +30%, 2,500 about +2% each; λ 1.00; one
  bank's short-term trim near its ceiling at idle.
- Leak hunt: the MAP sensor and the front and back plenum seams gave no response. A corner of the upper intake
  with a snapped bolt hit (one hit came right after a fan cycle, so the live detector missed it; the log read
  afterwards found it).
- The brake booster hose's bottom joint hit strongly, twice. Reseating the hose: still a hit. Taping the joint:
  the first spray was masked by a fan cycle, the second still hit. So the air got in through the plastic port or
  the manifold around it, not past the hose. The two spots were 25 to 35 cm apart: two leaks, not drift.
- Result: don't buy a hose; take the upper intake off, inspect the booster port and PCV, fix the bolt, new gasket,
  then repeat test B.
- Lessons: a restart once overwrote a log (autodiag now never replaces a file), and hand-written marks were up to
  26 s late (mark right after each cue).
