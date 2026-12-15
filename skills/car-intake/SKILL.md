---
name: car-intake
description: Before a used-car test drive, turn a marketplace listing (URL, pasted text or screenshots) into a car under listings/ with a partly filled scorecard: model problems, recalls, market value, seller questions, a drafted seller message and a pre-drive price ladder. Use when the owner says "here's a listing", "check this car before I go see it", "is this a good deal", "I'm looking at a <year make model>", or pastes the seller's reply.
---

# car-intake: listing to scorecard (before the test drive)

Work in the autodiag data home (`AGENTS.md`). A car being considered lives in `listings/<name>/`; the purchase
commands take its name. Arguments: `autodiag scorecard --help`, `autodiag previsit --help`, `autodiag nhtsa
--help`. The scorecard's fields are in `docs/data-format.md` of the ai-auto-diagnostics project. Next steps after
this skill: test-drive at the car, then car-grade.
Name the car `<year>-<make>-<model>` in lowercase with hyphens (add a date or trim if two listings collide).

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

## 1. Get the listing
- **URL:** open the page. Some marketplaces block automated page loads: ask for a screenshot or pasted text instead
  of retrying.
- **Screenshots:** the owner copies them from the phone. Convert iPhone HEIC files with `autodiag photo` before
  reading them (it also strips the location data).
- **Pasted text:** use it as given.
- Ask only for what's missing and matters: asking price, mileage, VIN (ask the seller if it isn't shown; that's
  normal), title status.

## 2. Create the car
`autodiag scorecard init` with what the listing gives (year, make, model, trim, engine, transmission, drivetrain,
VIN, mileage, price, URL, source, title status). It refuses to overwrite: if the car exists, this is a repeat
visit, so read its scorecard and update it instead.
Save the listing to `listing/listing.md` in the car's folder: URL, capture date, the full pasted text verbatim, and
the converted screenshots beside it. Never save the seller's name, phone number or the car's location beyond what
the scorecard asks for.

## 3. Extract from the listing
Price, mileage, trim, engine, transmission, drivetrain, title status, seller type (private or dealer), VIN.
Every checkable seller statement ("new tires", "no CEL", "timing belt done at 90k", "one owner") becomes a claim to
verify at the car. Note red-flag phrasing: "needs a sensor", "just needs a recharge", "runs great, check light on",
"rebuilt", "no title", "mechanic special", a price far below market.

## 4. Research (VIN and model)
- VIN known: `autodiag nhtsa decode`. Confirm year, engine and trim match the listing; a mismatch is a seller
  question (and maybe a red flag). The VIN goes to NHTSA and nowhere else.
- `autodiag nhtsa recalls` for the make, model and year. Open or closed status needs the VIN on the NHTSA or maker
  site: do that lookup if you have the VIN, else make it a seller question. An open safety recall is a free fix,
  not a dealbreaker.
- `autodiag nhtsa complaints` for the top problem areas.
- Web search this model, year and engine's known problems (owner forums, service bulletins, consumer sites).
  **Open every page you cite**; never cite a search snippet. Check the problem applies to *this* engine and
  transmission.
- Write 3 to 8 model issues into the scorecard, most expensive first: area (a short plain name), problem, signs,
  "not checked" for this car, what to watch for on the drive (in the data or by feel), and the source. No names,
  phone numbers or prices in issue text (prices go in repairs). Set `kind` to `symptom` when the area is something
  the driver notices rather than a part ("vibration when accelerating"): the seller message asks about it on its own
  instead of asking for its service records. Optional per issue: one seller question, keywords,
  a rough repair cost, and an inspect block for a weak spot you can see in a photo (or "not visual"), so the photo
  walkthrough gets a step for it.
- Engine facts the drive needs: number of banks (an inline engine has no bank 2), whether the car reports wideband
  λ, timing belt or chain and its interval.

## 5. Market value
Pricing guides have no open API. Search, open the pages and read the numbers off them: a rough trade-in range, fair
and good private-party ranges for this trim and mileage, and comparable dealer asking prices nearby. Write the
sources (pages actually opened), the date, and mark them approximate. For exact values, ask the owner to run a
pricing guide themselves and type the numbers in. A dealer seller: say the ladder is graded against private-party
"good", so dealer prices look high.

## 6. Checks the listing already settles
`autodiag scorecard set` for each:
- Title: clean passes; salvage or rebuilt fails (a dealbreaker; say so plainly); lien or unknown stays pending with
  a seller question.
- Mileage consistent: pass only with evidence (history report, inspection records). Unusually low for the age, or
  "TMU" or "exempt": warn and ask. Otherwise pending.
- Open recalls from step 4. A claim that settles a check ("check engine light on") sets it, with "per listing".
Leave the OBD and inspection checks pending: test-drive fills them. Unknown stays pending, never "none".

## 7. Seller message, watchlist, before you pay
- `autodiag previsit draft` writes the seller message and the history-report checklist and prints both. Send the
  owner the message as printed (it already asks when codes were last cleared, for records, known issues, the title,
  and not to start the car). Never add the owner's name, number or address to it.
- Watchlist: the "watch on the drive" items as short lines for the car.
- Before you pay: title in the seller's name and matching the VIN, no lien, open recalls, a history report if the
  owner wants one, and a shop pre-purchase inspection if the grade lands B− or worse.

## 8. Pre-drive grade
`autodiag scorecard grade`. Report it as a price ladder, not a verdict: "At the asking $X it's a B−. Under $Y is a
good deal; above $Z walk away or negotiate hard." Always say **provisional**: no OBD data yet. Optionally
`autodiag scorecard render` and share the HTML file as a preview the owner can open at the car.

## 9. Reply to the owner (phone-readable)
1. One line: what the car is, price vs market, provisional grade at the asking price.
2. **The 3 to 5 things that matter most** (top model problems, title, claims to verify).
3. **Ask the seller now:** the drafted message, ready to copy, plus **"Please don't start or warm up the car before
   I arrive."** A warmed engine hides rattles, smoke and hard starts.
4. **Bring:** laptop (charged, lid open), OBD adapter and USB cable, flashlight, paper towels (dipsticks), a phone
   for photos. Optional: a helper to drive while you watch the data.
5. "When you're at the car, say 'at the car' and I'll start the test drive."
Don't recommend buying parts or paying for anything yet.

## Seller answers (when the owner pastes them back)
**You read the reply; the command only takes facts.** Never paste the reply into a command to be applied.
1. Map each fact to one `autodiag previsit answer` field (title, accidents, days since codes were cleared, light on
   or off, price, an admitted model issue, records, odometer). `autodiag previsit draft` printed each issue's id.
   - A VIN the seller sends, or one off the title, goes in with `autodiag scorecard vin`, saying where it came
     from. The scan's VIN is compared with it; a VIN read only from the car is never a match.
   - A light that "came on" is light on, not a clear. Ask when codes were cleared if they don't say.
   - Price is only what the seller asks or will accept, never what a repair cost.
   - An admitted issue is "admitted, not priced yet". Price it from the issue's repair only when the seller's words
     name that fault. A past repair is records, not an admitted issue. A vaguer symptom stays unpriced: research a
     repair estimate, add it to the repairs (approximate), then grade again.
   - Hedged or mixed ("no accidents but bumper replaced"): minor, or unknown with a note. Never "none".
   - Unsure what a phrase means? Ask; don't pick the kinder reading.
   - Optional help: `autodiag previsit suggest` prints suggested lines per clause and changes nothing. Check every
     one.
2. Show the owner what you'll record (one line per fact, with their words), then run `autodiag previsit answer`
   with their words quoted.
3. Read the grade before and after. Salvage, rebuilt, flood, lemon, missing title or TMU mileage: F, said plainly.
   Codes cleared recently: "can't judge yet", a heavy red flag (provisional, every ladder rung holds back part of
   the value), not an F. The key-on scan settles it.
4. A history report (NMVTIS, Carfax, AutoCheck) uses the same fields, from the report. Only a report turns a history
   check ok, and only from pending. A seller's word never ticks a history check.
