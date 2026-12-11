# parts reference

Supports `SKILL.md`. Which part names fall in which kind, the gate rules and the record checks live in
`autodiag parts`.

## Search tips
- Dealer parts sites (brand dealer stores and their online parts sellers) list fitment by engine and position,
  with superseded numbers. Good for the OEM number. Their price is a dealer's online price, often under MSRP.
- Some big parts retailers refuse automated page loads. Don't cite them from a snippet; try the brand's own page
  or another seller.
- Search the OEM number in quotes to find interchanges. Check the interchange is the same position: the same base
  number (on Ford, the middle part of the number names the part type, so a manifold-with-catalyst and an underbody
  converter differ there).
- Gaskets: upper vs lower, and "set" vs single. Converters: position, federal vs CARB, core charge, gaskets and
  studs included or not.

## Worked lesson: one car, two parts
**Check the engine first.** The car was the less common V6, not the 4-cylinder most of that model year have, so
bank 2 existed (the front bank), and its converter was built into the exhaust manifold. Its flex-fuel version
mattered too: one catalogue listed the upper gasket under the flex engine only.

**Upper intake manifold gasket: OPEN, offered.** The gate opened on test B (vacuum leak, both banks, high
confidence) plus two confirmed checks: a repeat spray hit at the booster port that still hit with the joint taped,
and a snapped captive bolt the owner saw. Without a confirmed check it stays BLOCKED: the trim pattern alone says
"a leak somewhere", not "this gasket". The lookup found the OEM upper gasket on a dealer site and a parts-store
brand's upper plenum set, both with opened pages, so not dealer-only. Fitment traps caught: the earlier model
years use a different upper gasket number, the lower gasket isn't needed unless the lower intake comes off, and the
upper-and-lower set isn't needed. Three retailer pages wouldn't open and were left uncited.

**Bank 2 manifold converter: BLOCKED, research only.** Lean running wasn't ruled out (test B said vacuum leak), and
the bank 2 catalyst test had failed in only one run since test B. A fail from a key-on scan taken before test B
didn't count. The owner asked for numbers ahead of time, so the lookup was saved as research only: two OEM numbers
for the same driver-side manifold-and-catalyst assembly (the dealer's VIN lookup picks the current one) and an
aftermarket direct-fit with integrated manifold, CARB-legal though the state didn't need it. A search snippet
named an aftermarket converter for this car, but its interchange was the underbody converter: the wrong one for
bank 2. That's why the page and the interchange get checked.
