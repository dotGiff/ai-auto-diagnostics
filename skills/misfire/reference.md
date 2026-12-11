# misfire reference

Supports `SKILL.md`. The count floors, the share rule and the swap verdict rules live in `autodiag misfire`.

## What Mode 06 can and can't show
- Per-cylinder counts update once per drive: scan after the drive, key on, engine off. A clear zeroes them.
- Limits are 0 to 65535 on most cars, so PASS/FAIL means nothing here: read the counts.
- No per-cylinder rows: the car doesn't report them. Codes are then the only standard evidence. Live per-cylinder
  data needs a make profile that lists it (`autodiag module` says) or maker software.

## Codes
| Code | Meaning | First move |
|---|---|---|
| P0300 | Random or multiple misfire | `autodiag misfire check`: spread goes to lean-vacuum; one cylinder hiding behind it gets a swap |
| P0301 to P0312 | Misfire, cylinder n | Swap test on n |
| P0313 | Misfire with low fuel | Fill the tank, re-check |
| P0314 | Single-cylinder misfire, cylinder not named | `autodiag misfire check` names it |
| P0316 | Misfire on startup | The cold-start skill |

## Which part, cheapest check first
1. **Coil** (coil-on-plug): swap. Look for a cracked boot or carbon tracking.
2. **Plug:** swap; read it. Oily: rings or valve seals. Fuel-wet: not firing or flooding. White or blistered: lean
   or too hot. Cracked insulator.
3. **Injector:** swap if it's on top of the engine. Under the intake: a mechanic's stethoscope (or a long
   screwdriver to the ear) at idle, compared with its neighbours; a noid light (loaner) checks the driver signal. A
   clogged injector often shows its bank's trims leaner.
4. **Compression** (below).
Waste-spark packs fire two companion cylinders from one coil (1/4 and 2/3 on many 4-cylinders): two misfiring
companions point to the pack.

## Compression
1. Engine warm, then off. Fuel pump fuse (or relay) and the coil connectors out.
2. All plugs out. Gauge in cylinder 1. Throttle pedal to the floor.
3. Crank 4 to 5 compression strokes; write the reading down. Repeat for every cylinder.
4. Healthy: all within about 10 to 15% of each other (most engines 130 to 190 psi; the spread matters more than the
   spec).
5. One low: a teaspoon of oil in that cylinder, retest. Rises: rings. Stays: valve or head gasket (leak-down at a
   shop). Two neighbours low: head gasket.

## Worked lesson: a misfire that ignored the swap
A V6 had P0300/P0316 with one rear-bank cylinder suspected. Its plug went to one front cylinder and its coil to
another (easy reach). The misfire followed neither: plug and coil ruled out. The real cause was a shared vacuum leak
(about +44% trim at idle, then two intake leaks). Once fixed, Mode 06 read 0 on all six cylinders and
`autodiag misfire check` said none, ruled out. Lesson: on a lean engine, a misfire that ignores the swap is often
the mixture, so check trims before the injector and compression steps.
