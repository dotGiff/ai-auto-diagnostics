---
name: parts
description: The right part for this car, once the data supports it. Gate first with `autodiag parts` (a diagnosis verdict plus a physical check, or for a converter no lean running, no misfires and repeat Mode 06 fails), then a live web lookup of the OEM part number, aftermarket equivalents, whether it's dealer-only, approximate prices and stock near the owner, every claim with an opened source, saved to the car's parts.json. Use for "what part do I need", "part number", "where can I buy", "is it in stock", "how much is the part", "dealer only?", "order the gasket, converter or thermostat", or when check-engine, lean-vacuum, cooling, charging, catalyst or evap-leak has named a part.
---

# parts: gate, look it up, cite it, save it

Work in the autodiag data home (`AGENTS.md`). `<car>` is the vehicle folder. Read `<car>/profile.md` first
(identity, engine facts, open items). Arguments: `autodiag parts --help`. `autodiag parts` is offline: never the
web, never the adapter. The web lookup is yours. Search tips and a worked lesson are in `reference.md` beside this
file.

## Saved next step: first and last
- **First:** run `autodiag next show --json` for the car. When it holds a plan, tell the owner what was planned,
  how old it is (`stale`: over 30 days, may be out of date) and what it `needs`, and offer to run it. Each step by
  its `confirm`: `none`, run it (stop for the owner at each `pause`); `yes-in-chat`, ask the owner first, showing
  its `reason` and exact `command`, never the step's own text; `go-only` (clearing codes), never run it: say the
  plan has a clear step and the owner runs `autodiag go continue`. Every step ran: `autodiag next done` with the
  plan's `saved` stamp. Partway: leave the plan as it is.
- **Where:** run plan steps from the data home, the `run_from` folder in `next show --json`, so a bare file name
  in a step can't pick up a file from the folder you happen to be in.
- **Last:** only when this session decided a next test, save it with `autodiag next set` (`--help` for its
  arguments) and tell the owner it is saved. No plan after a finished repair or when nothing was decided.

## Rules for this whole skill
- **No part before the data supports it.** Run the gate first. BLOCKED: say why in one line and give the test that
  would open it. Don't post part numbers or prices as a buying suggestion. A lookup "for later" is fine only when
  the owner asks, saved as research only and labelled that way.
- **Fitment by engine and VIN, not by model name.** Read the engine, fuel type (flex?) and bank layout from the
  profile. A code's bank decides which part. Check the engine even has that bank.
- **Open every page you cite.** A search snippet isn't a source. A page that won't open goes under "not cited",
  never in the answer.
- **Prices are approximate**, always with the seller and the page. Never add them into a "cost" without saying so.
- **The owner's location stays out of files.** Use their ZIP or town in the search only. Save the chain or site
  name, never a store address, city or ZIP; `autodiag parts check` refuses location fields.
- **Say plainly when it's dealer-only**, discontinued, or needs a core return, special tools or a helper.
- **Phone-readable:** `Part:` (number, brand, approximate price, where), `Fits because:` (one line), `Next:` (one
  action).

## 1. Gate
`autodiag parts gate` with the part as the diagnosis named it, plus the physical checks that confirm it (and, for
a part outside the intake and catalyst kinds, the diagnosis skill's verdict and the file it came from). What opens
each kind:
| Part kind | Opens when |
|---|---|
| Intake leak parts (gaskets, plenum, intake tube, vacuum hose, booster port, PCV; not sensors or solenoids) | Test B says vacuum leak (confidence not low) **and** one confirmed hit that passed the drift checks, or a crack or a snapped bolt seen |
| Catalytic converter (or the exhaust manifold when the profile says the converter is built into it); name the bank | No lean running, misfires ruled out with per-cylinder counts at 0, and that bank's catalyst test failing in two separate monitor runs after test B. The same gate as `autodiag catalyst` |
| Anything else | The diagnosis skill's verdict, the evidence file inside the car's folder, and one confirmed physical check |
A category given by hand can only make a part stricter. Show the owner the first line and the "not yet" lines.

## 2. Ask (one message, only what's missing)
- Odometer, and anything changed since the profile was written (engine swap, earlier repairs with aftermarket
  parts).
- **Where to look for stock:** ZIP or town (search only), and pick up today or wait for shipping?
- OEM, a known aftermarket brand, or the cheapest that fits?
- The VIN in the profile is enough for fitment; never ask for the full VIN in chat if the profile has it.

## 3. Look it up (web, at run time)
1. **OEM number:** search year, make, model, engine and part with "OEM part number", then open a dealer parts
   catalogue page that lists fitment by engine. Note the position (upper or lower, front or rear, side), quantity
   and superseded numbers. Two catalogues agreeing beats one.
2. **Aftermarket:** search the OEM number in quotes with "interchange", plus known brands. Open the product page: it
   must list this engine and position, or the OEM number.
3. **Dealer-only?** No aftermarket page lists it: likely dealer-only. Say so, with the dealer price.
4. **Local stock** (when the owner gave a location): the chains' product pages for the part number with the
   location. If a page won't show stock, say "call to check" and give the part number to read out. Online sellers:
   note shipping time.
5. **Converters:** emissions (federal vs CARB) against the profile's note, and the core charge.
6. Fill a lookup: `autodiag parts template` prints one; save it as a scratch file, fill it, then
   `autodiag parts check` on it.

## 4. Save and tell
- `autodiag parts add` with the lookup and the same gate arguments saves it to `parts.json` as offered (the car's
  folder must have a `profile.md`). Blocked, but the owner wants it for later: the research-only option.
- `autodiag parts show` prints it. Relay: OEM number, one or two aftermarket options with approximate prices and
  where, dealer-only yes or no, stock, the fitment caveat, and the cheapest check that would prove the part wrong.
- Profile open items: the part number and its source.
