# charging reference

Supports `SKILL.md`. The resting, crank, idle, loaded, 2,000 RPM, overcharging and wiring thresholds live in
`autodiag charging check`. Values are for a 12 V lead-acid or AGM battery at about 20 °C (68 °F). Cold weather
lowers resting and cranking volts a little and raises charging volts (up to about 14.8 V is normal on a cold
morning).
Rough state of charge from resting volts: 12.6+ ≈ 100%, 12.4 ≈ 75%, 12.2 ≈ 50%, 12.0 ≈ 25%, 11.8 or less ≈ flat.

## Codes
| Code | Meaning | First check |
|---|---|---|
| P0560 / P0562 / P0563 | System voltage / low / high | This test |
| P0620 to P0622, P0625, P0626 | Generator (alternator) control, lamp or field circuit | Alternator plug and wiring, then this test |
| P2503 / P2504 | Charging system voltage low / high | This test |
| U-codes with any of the above | Modules dropping off on low voltage | Battery and charging first, then maker software |
| Body-module battery-voltage B-codes | A body module saw high or low volts | Maker software to read; this test for the cause |

## Safety
- Battery light on and lights dimming: running on the battery alone. A short trip home or to a shop only.
- Hot, swollen or leaking battery, or a rotten-egg (sulphur) smell: engine off, don't charge it, ventilate,
  replace it.
- Over 15.5 V: the regulator has failed. It boils the battery and can damage electronics. Don't drive far.
- Jump-starting: red to red, black to bare metal on the dead car (not the dead battery's negative post), never with
  a frozen or cracked battery.

## No crank or slow crank
- Probe volts under 12.0 V: charge or jump, then run the test.
- Clicks with good volts (12.4+): terminals and ground strap first (clean, tight), then the starter (shop or a
  parts-store starter test).
- Lights dim hard while cranking with a good resting reading: high resistance in a cable or terminal (§Wiring).

## Wiring: voltage-drop test (needs a multimeter)
Measure on the metal posts, not the clamps. Each reading is the loss in that part of the wire.
| Condition | Meter between | Good |
|---|---|---|
| Engine running, loads on | Battery + post and the alternator output stud (B+) | Under 0.5 V (best under 0.2) |
| Engine running, loads on | Battery − post and the alternator case | Under 0.3 V |
| Cranking (a helper turns the key) | Battery + post and the starter's big terminal | Under 0.5 V |
| Cranking | Battery − post and the engine block | Under 0.5 V |
Over the limit: clean or replace that cable or ground strap.

## Drain: parasitic-draw test (needs a digital multimeter with a 10 A range)
For a battery that dies after sitting, with a healthy charging test.
1. Charge the battery fully. Everything off, key out (keyless fob 5+ m away), windows up. Latch the door latches
   closed with a screwdriver so the car thinks the doors are shut; note any hood light.
2. Meter: red lead in the **10 A** jack, dial on 10 A DC.
3. Loosen the negative clamp. Hold the meter leads between the negative post and the clamp (in series), then lift
   the clamp off the post. All current now goes through the meter.
4. **Don't open a door, turn the key or crank** while the meter is in series: it can blow the meter's fuse.
5. Wait for the modules to sleep: 20 to 60 min (watch the reading step down). The first seconds can read amps;
   that's normal.
6. Read it: **under 50 mA normal, 50 to 100 mA borderline, over 100 mA a drain.** (50 mA ≈ 1.2 Ah a day: a 60 Ah
   battery takes weeks to go flat; 300 mA flattens it in a few days.)
7. Find it: pull fuses one at a time (interior box, then under the hood), watch for the drop, put each back before
   the next. No-pull option: measure mV across each fuse's test points; any reading means current flows there.
8. Common causes: a glovebox, trunk or hood light staying on, an aftermarket radio or alarm, a stuck relay, a module
   that never sleeps, a leaking alternator diode (the drain disappears with the alternator's B+ wire off).

## Why a separate logger
`autodiag log` reads module volts only about every 2 s and needs the key on: fine for running volts, too slow for
the roughly 1 s cranking dip. `autodiag charging log` reads adapter volts (OBD pin 16, straight from the battery,
key off too) several times a second, plus RPM and module volts whenever the engine computer answers. Without step
marks, the check labels rest, crank and running from the volts themselves, and says when it can't tell.
