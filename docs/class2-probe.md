# Class 2 probe: what a GM truck answers, in two minutes (about five with `--sweep`)

For 2000-2005 GM full-size trucks and SUVs (GMT800: Silverado, Sierra, Tahoe, Yukon, Suburban, Avalanche,
Escalade). These talk GM Class 2 (SAE J1850 VPW). Some of the modules autodiag knows are confirmed on one real truck;
the rest, and most parameters, come from forum reports. A probe shows which modules this truck has and which
parameters its engine computer answers. Everything it sends is a read. It never clears codes, never starts a test, never writes anything.

## At the seller's truck

1. Park, engine **off**, key to **ON** (dash lights on). Plug the adapter in.
2. Make sure the car's `profile.md` says `- Make: Chevrolet` (or GMC, Cadillac), or that an earlier scan saved
   its VIN, so autodiag picks the GM profile.
3. Run:

   ```
   autodiag module discover --vehicle <car>
   ```

   Under a minute. It checks the key is on (0100) and the truck is on J1850 VPW (`ATDPN` = 2), then:
   - asks every node once (`3F`, tester present) and lists who answered. If nobody does, that does not mean
     the truck has no modules: the next step asks each one directly;
   - asks each module in the GM profile for its ID blocks (`3C 0A`, `04`, `08`: operating system, hardware and
     calibration numbers). A module that stays silent is asked once, not three times. "no ID" means the module
     answered with filler bytes only.
   A module that answers `3F` but is not in the profile is listed, never asked anything else.
   Reply headers other than `6C F1 <sender>` are listed by their header bytes only. Some tools say modules answer
   with priority `8C`; the one truck tried so far sent none. No new module is started after 60 seconds.

4. Optional, up to 3 minutes more (usually 1 to 2): add `--sweep`

   ```
   autodiag module discover --sweep --vehicle <car>
   ```

   It also reads parameters from the engine computer (`22 <id> 01`): the named ones first (misfire counts,
   transmission temperature, torque converter clutch; all "reported", not confirmed), then a range (1100-11FF by
   default, or `--range 1100-12EF`). Limits, fixed in code: at most 512 parameters, no new read after 180 seconds, at most
   10 a second, and it stops after 8 refusals in a row or 24 answers in a row with no reply. "Not supported"
   answers are normal and don't stop it.

5. Turn the key off. Ctrl-C at any point stops it; the adapter is always put back.

Add `--json` for an agent. A start that fails (key off, a CAN truck) says what to do and sends nothing to a module.

## If the truck won't connect

Some adapters' automatic protocol search can miss a Class 2 truck even with the key on. When the search finds nothing,
autodiag tries protocol 2 (GM Class 2) once by itself, and remembers it for the adapter (`.protocol.json` in the data
home) if the truck answers. The next connection then starts with protocol 2 and falls back to the search.

If it still says the engine computer did not answer, the message names what was tried. Check, in this order:

1. The key is fully ON (engine off is fine).
2. The adapter is pushed all the way into the OBD port.
3. Unplug the adapter, plug it back in and run the command again.

To see what the adapter says on protocol 2 alone, run `autodiag raw ATSP2 0100 ATDPN ATSP0`. A reply starting `41 00`
means the truck answers. The last command puts automatic search back.

## What it saves

In the car's folder:
- `scans/class2_probe_<stamp>.md` and `.json`: the probe file.
- `module_inventory.json`: which profile modules answered (later reads use it).

## Before you share the probe file

The project wants these files: they turn "reported" into "confirmed". **Check the file before sharing it.**
The probe never reads the VIN blocks, and a reply that reads as VIN text is saved as "redacted", but read the file
yourself first and remove anything that identifies the truck (a mileage you recognise, a VIN fragment). Share the
`.json`; the `.md` is the same data for people.

## What it can't tell

- Silence is not "absent": a module asleep, an option the truck doesn't have and a wrong address look the same.
- No answer to `3F` does not mean no modules. On the one truck tried so far nobody answered it, but modules answered
  the ID blocks. Go by the ID blocks.
- Parameter bytes are saved raw (hex). No scaling is known for most of them yet.
