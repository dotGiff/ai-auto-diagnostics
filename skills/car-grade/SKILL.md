---
name: car-grade
description: Grade a used car as a purchase from its scorecard: resolve pending checks, estimate repair costs for each red flag, compute the price-dependent grade and ladder with `autodiag scorecard grade`, and make the HTML purchase report, the phone offer sheet and the mechanic handoff. Ranks two or more cars by true cost with `autodiag compare`. Use after a test drive, or when the owner says "grade it", "should I buy it", "what's it worth", "make the report", "what if the price is $X", or "which car should I pick".
---

# car-grade: scorecard, grade, report

Work in the autodiag data home (`AGENTS.md`). The car is a name under `listings/` (or `vehicles/` for an owned
car). Arguments: `autodiag scorecard --help`, `autodiag compare --help`. Usually follows test-drive.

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

## 1. Status
`autodiag scorecard status`. For each **pending** item, high severity first:
- Can the data settle it? (e.g. fill the OBD checks again from the right scan and drive log.)
- Can the owner answer it in one line? Ask, batching up to 3 questions in one message.
- Otherwise leave it pending and tell the owner it stays unchecked. A high-severity pending item makes the grade
  **provisional**: say which items and what would settle them ("the evap monitor needs an overnight cold soak",
  "a shop pre-purchase inspection for rust").
Unchecked is never a pass. Also fill in any model issue the drive answered (no sign, or yes).
No market values yet (intake was skipped)? Do the market research from car-intake step 5 before grading.

## 2. Repairs for every red flag
For each fail or warn that costs money, add a repair to the scorecard: what it is, what it fixes, a DIY range and a
shop range, and the checks it covers.
- **Diagnose before pricing.** Idle-only lean trims point to a vacuum leak, not a MAF. Don't price a converter
  until misfires and lean running are fixed (the catalyst skill's gate). If the cause isn't pinned down, price the
  likely fix and say so.
- Research part prices (open the pages) and labour (book hours × about $120 to 180/h, or published repair-cost
  pages). DIY = parts + tools; shop = parts markup + labour. Ranges, labelled approximate. Say plainly when a part
  is likely dealer-only.
- One repair can cover several checks: map all of them, and don't double count. Name the codes it fixes (e.g.
  "P0420"): mapping a check alone doesn't price a code.
- When a repair fixes a model issue, link it to that issue.
- Free items (open recalls) aren't repairs; they go in "before you pay".
- **Dealbreaker fails** (salvage title, VIN mismatch, codes just cleared per the scan, milky oil, a slipping
  transmission, frame rust, overheating): no repair math; the grade is F.
- A recent clear that only the seller or a report admitted (no key-on scan yet): "can't judge yet", not F. A red
  flag listed first, provisional. Say so, and get the key-on scan; a seller's answer never lifts it.

## 3. Grade
`autodiag scorecard grade`: the letter at the price, the ladder, the as-is value, the repair share, red flags,
provisional or not. Sanity-check it: does the letter match what you'd tell a friend? If not, the inputs are wrong
(market ranges, repair ranges, a check's status): fix those, never the formula. Price: the asking price, else an
assumed price with a note why (say "assumed" to the owner).

## 4. Reports
1. `autodiag scorecard render`: the full HTML purchase report in the car's `reports/`.
2. `autodiag scorecard sheet`: the one-screen offer sheet for the seller talk (top red flags with repair costs,
   opening offer, target, walk-away; the same numbers as the report). Paste its printed text lines too, for no
   signal.
3. `autodiag scorecard handoff` when the owner books a pre-purchase inspection or asks what the mechanic should
   check: one printed page (what OBD already cleared with evidence, red flags to confirm on a lift, lift-only checks
   including the model's weak spots; no price, so it's safe to hand over in front of the seller).
Share each HTML file the way your setup allows (open it, attach it, or publish it as a page). Re-renders write a
new file; share the newest.

## 5. Reply (phone-readable)
```
<Year Make Model>, <mileage> mi: **<grade>** at $<price> (<label>)<, provisional>.
Ladder: ≤$A good deal · ≤$B fair · ≤$C only if you DIY the repairs · above that walk away.
Red flags:
1. <plain words + approximate shop cost>
2. ...
Report: <link or file>
Offer sheet: <link or file>
```
Weighing two or more cars? `autodiag compare` ranks them by true cost (price plus shop repairs; an offer price per
car if there is one). Paste its table and last line; never call a provisional car the pick unless the command does.
Then one line: "The grade depends on price: at $X it's a B−. Want me to redo it with a different price, or DIY
instead of shop costs?" Then one next action: the first "before you pay" item, or "walk away" for an F, said
plainly with the reason. Don't tell the owner to buy parts for a car they don't own yet. For a negotiation, give the
number and the evidence to show the seller (the scan, a Mode 06 result, repair quotes).

## 6. Adjustments
The owner changes an assumption ("he'll take $7,500", "I'll do the gasket myself", "the pricing guide says $X"):
update the price, the repairs or the market ranges (owner-typed values are not approximate), then grade, render
and sheet again. Reply with the new letter in one line.

## 7. Record keeping
- Add a note to the scorecard with the outcome when known (bought, passed, price paid).
- Bought it? Make `vehicles/<year-make-model>/` with a `profile.md` (`docs/data-format.md`), move or copy the
  car's scans, logs and scorecard there, seed the profile and `repair-log.csv` from the scorecard, then
  `autodiag report`.
- Owned car: update `profile.md` current status and `repair-log.csv` if anything changed.
