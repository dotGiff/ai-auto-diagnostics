# Laptop runbooks

Step-by-step runbooks for using autodiag from a laptop (0.1): at home or plugged into a car. Pi and drive
runbooks: see [raspberry-pi.md](raspberry-pi.md) and `autodiag drive --help`. Run commands from `~/autodiag` with the venv active:

    source ~/personal/ai-auto-diagnostics/.venv/bin/activate

Every command takes `--help` and `--json`. Where a step says **agent**, you can type the quoted sentence to
Claude (started with `claude --plugin-dir ~/personal/ai-auto-diagnostics` from `~/autodiag`) and the matching
skill runs the commands and asks for each physical step. Read-only throughout: nothing here clears codes, except a
saved `clear` step the owner types "yes" to in `autodiag go continue`.

A command that reads the car saves under the car whose VIN it is, whatever your default vehicle is. When it isn't sure,
it says so and keeps what it read in `unfiled/`: answer with `autodiag car file` before the next command, which only
judges what is saved under its car. Commands on saved files use your default vehicle unless you add `--vehicle`.

---

## 1. A used car: is it worth a test drive, then the test drive

Run it: `autodiag go buy`

### A. Worth a visit? (at home, no car needed)
1. **Agent:** "Here's a listing: <URL or pasted text>" (skill `car-intake`). It makes the car, checks recalls and
   model problems, fills market value and drafts the seller message. By hand:
   - `autodiag scorecard init <name> --year Y --make M --model N --price P --mileage K` (add `--vin`, `--url`)
   - `autodiag nhtsa decode <VIN>` (does the VIN match the listing?)
   - `autodiag nhtsa recalls <make> <model> <year>` and `autodiag nhtsa complaints <make> <model> <year>`
2. Send the seller the drafted message: `autodiag previsit draft <name>`. It also lists what to check on a history
   report. Ask for the VIN and title status if the listing hides them.
3. Paste the seller's reply: **agent** "the seller said: ..." or `autodiag previsit suggest <name> "<reply>"`, then
   `autodiag previsit answer <name> ...` with the lines it suggests.
4. `autodiag scorecard grade <name>` and `autodiag scorecard status <name>`: the grade at the asking price and what
   is still unknown.
5. **Go or no-go.** Skip the drive for: salvage or rebuilt title, VIN mismatch, "check light is on, just needs a
   sensor", a price far below market, a seller who won't give the VIN. Otherwise book the drive, ideally a cold
   engine (nobody starts it before you arrive).

### B. At the car
Bring what `autodiag brief test-drive` lists (adapter, cable, laptop charged, phone, flashlight, paper towel).
**Agent:** "at the car, starting the test drive <name>" (skill `test-drive`). The order it follows:
1. **Before you start:** ask whether the car was started today. Warmed up by the seller is a mild yellow flag.
2. Adapter into the port under the dash, key off. `autodiag ports`, then `autodiag probe` (battery about 12.4 to
   12.7 V off).
3. **Key ON, engine off. `autodiag scan`.** Then
   `autodiag scorecard fill-obd <name>` and `autodiag clear-check <name>`. If it says codes were cleared recently,
   that is your first red flag. VIN must match the listing.
4. **Cold start** (if cold): the agent starts the logger, waits for its cue, then you crank. Verdict:
   `autodiag cold`.
5. **Drive** (logger runs, laptop untouched, passenger or nobody on it): idle 30 s, one firm acceleration to about
   45 mph, 5+ minutes steady at 45 to 65, a couple of stops and a full-lock turn, park, idle 2 minutes.
6. **Hot scan** after parking: `autodiag scan`, then `fill-obd` again.
7. **Photo walkthrough:** `autodiag inspection plan <name>`, then `autodiag inspection next <name>` and
   `autodiag inspection record <name> <step> --result pass|concern|fail --photo <file>`. Add what you felt and
   heard (shifts, brakes, pulling, clunks).
8. **Grade:** **agent** "grade it" (skill `car-grade`), or `autodiag scorecard grade <name>`, `render`, `sheet`
   (offer numbers for the seller talk) and `handoff` (one page for a shop inspection, no price on it).
   Two cars: `autodiag compare <name1> <name2>`.

Never: clear codes on their car, or leave the laptop running while you drive.

---

## 2. Continue last night's tests on your car, this morning

Run it: `autodiag go continue`

Overnight is useful: a cold engine and an evap soak are exactly what a few tests want.

**Guided:** `autodiag go continue` runs this runbook for you: it asks which car, runs each command, pauses for the
key, offers the next test, and ends by saving a prompt for an agent (`runs/` in the vehicle folder) and offering to
open one. `autodiag go continue --plan` prints the steps without running anything.

1. **Where did I leave off?** `autodiag report` then read `reports/car-file.md` in the vehicle folder: status line,
   open codes, last scan, open repair items. Check `logs/` and `scans/` for last night's files.
2. **Did the last log finish?** Look at the newest file in `logs/`. If it stopped early, rerun it under a new name
   (`autodiag log` refuses to overwrite a file).
3. **Before the engine starts: key ON, engine off, `autodiag scan`.** The morning-after scan is the one that
   settles things: monitors that ran overnight, pending codes, permanent codes, since-clear counters.
4. **Judge what last night set up:**
   - A repair or clear last night: `autodiag fix-check status` (add `--apply` to save the verdict). It says per
     code: held, waiting on a monitor (and what is missing), or didn't hold.
   - Evap: `autodiag evap monitor`, then `autodiag evap scan`.
   - Moving numbers: `autodiag trend`.
   - Codes: `autodiag triage` for the order to chase them.
5. **Run the next test** that fits (list: `autodiag brief list`; show one: `autodiag brief <test>`):
   - Cold start this morning: `autodiag log cold_start 600 --wait --cue "Logging. Start the engine."` first, then
     key on, then crank on the cue. Afterwards `autodiag cold`.
   - Charging (best after an hour parked): `autodiag charging log 300`, then `autodiag charging check`.
   - Warm idle at 2,500 or the cruise drive for fuel trims: `autodiag brief idle-2500` or `autodiag brief cruise`.
   - Whatever the car file lists under open items.
6. **Close out:** `autodiag report` to rewrite the car file. Record the odometer from the car, not from memory.

**The saved next step.** When a session decides the next test, the agent saves it with `autodiag next set`; a test
picked from this menu that didn't finish is saved too (with what it needs, like a cold engine). Next time
`autodiag go continue` asks "Last time you planned: ... Run it now?" before the menu (over 30 days old, the default
is no). A step that changes the car's records asks y/N; `clear` asks for a typed "yes". Each shows the exact command
and why it asks. Every step ran: the plan is cleared; a quit or skip keeps it whole. `autodiag next show` prints it,
`autodiag next drop` deletes it, and the car file's **Next** line shows it.

**Agent:** "continue yesterday's tests on my car" (skill `check-engine`, `fix-check` or the family skill the
car file points to). Every skill starts with `autodiag next show --json` and offers the saved plan; it never runs a
`clear` step (that is `autodiag go continue`, the owner at the terminal).

---

## 3. Show a friend the tool on his car

Run it: `autodiag go friend`

Do this with his say-so, and tell him what gets saved on your laptop: a folder for his car with year, make, model
and his scans. The scans hold the full VIN the car reports; the saved answers and the agent prompt hold only the last
6 characters. Nothing leaves your machine except an optional VIN lookup to NHTSA. Delete his folder when done if he
wants it gone (see Leave out).

### Setup (5 minutes)
1. `autodiag car new <friend-car> --year Y --make M --model N --vin-ending XXXXXX`
   (no `--set-default`, so your own car stays the default for commands on saved files; add `--vehicle <friend-car>` to every
   command below.)
2. Adapter in, key ON, engine off. `autodiag ports`, `autodiag probe` (shows battery volts).
3. `autodiag scan --vehicle <friend-car>`. Add `--modules` for the deeper read once the adapter is stable.

### The show, quickest and most visual first
1. **The scan.** Read it out: codes, readiness monitors, freeze frame, and the odd extras the car reports
   (odometer, engine run time). `autodiag clear-check --vehicle <friend-car> --for owner` answers "have the codes
   been cleared lately".
2. **Recalls for his exact car** (needs internet): `autodiag nhtsa recalls <make> <model> <year>`.
3. **Live data on the laptop:** start the engine, `autodiag live --vehicle <friend-car>` prints coolant, RPM and
   fuel trims each second. Rev it a little. Hot-idle trims are a good talking point.
4. **Battery and alternator, 5 minutes:** `autodiag charging guide --vehicle <friend-car>` talks you through it;
   `autodiag charging check` gives the verdict.
5. **Cold start**, only if the engine has sat 6+ hours (arrange to show up first thing):
   `autodiag log cold_start 600 --wait --cue "Logging. Start the engine." --vehicle <friend-car>`,
   crank on the cue, then `autodiag cold`.
6. **A short drive log** (20 minutes, someone else on the laptop or nobody): `autodiag log cruise 1200`, then
   `autodiag trend`.
7. **Wrap up:** `autodiag triage <newest scan_*.json>` if there are codes, and `autodiag report <friend-car>`
   for his car file to look at on screen.

**Agent:** "I'm showing a friend his car, name it <friend-car>" (skills `check-engine`, `cold-start`, `charging`).

### Leave out
- `autodiag clear`, anything that writes to the car, and any test needing parts or tools (smoke machine, evap
  testing, spraying for leaks) unless he asks and you have the kit.
- His full VIN, plate, name or address in any file, message or screenshot you share.
- Delete his car when done if he wants it gone: remove `~/autodiag/vehicles/<friend-car>`.

---

## 4. A car you just bought: the first day

Run it: `autodiag go new-car`

Goal: a baseline you can compare against for years.
1. `autodiag car new <name> --year Y --make M --model N --vin-ending XXXXXX --set-default`
2. Adapter in, key ON, engine off: `autodiag probe`, then `autodiag scan` (add `--modules` once the adapter is
   stable; it is for your own car only). The VIN must match the profile.
3. `autodiag clear-check --for owner`: were the codes cleared just before the sale? Unready monitors are the clue.
4. `autodiag nhtsa recalls <make> <model> <year>`: open recalls are free to fix at a dealer.
5. Service schedule: `autodiag maintenance due --odometer <miles from the dash>`, then
   `autodiag maintenance log <item> --odometer <miles>` for anything the seller has receipts for.
6. Baselines while the car is healthy: a cold start (engine off 6+ hours, `autodiag log cold_start 600 --wait
   --cue "Logging. Start the engine."`, then `autodiag cold`), then `autodiag charging guide` and
   `autodiag charging check`.
7. `autodiag report`: your car file. Re-run after each later test.

**Agent:** "I just bought this car, set it up" (skills `car-intake`, `cold-start`, `charging`).

## 5. The check engine light came on

Run it: `autodiag go light`

1. Do not clear it. Key ON, engine off: `autodiag scan`. Note whether the light is steady or flashing: flashing
   means a misfire that can damage the catalyst, so drive gently or not at all.
2. `autodiag triage`: each code, the usual causes, the first test, and the safety stops. Start at the lowest rank.
3. One test at a time, matched to the code (use `autodiag brief list`, then `autodiag brief <test>` for what to bring):
   - Lean or fuel trim codes: `lean`. Misfire codes: `misfire`. Evap codes: `evap`. Charging or low volts: `charging`.
     Catalyst codes: `catalyst`.
4. After each test, `autodiag triage` again. Stop when one cause fits the evidence, or when the next step needs a
   shop; runbook 9 helps you brief them.
5. After you fix something, runbook 6.

**Agent:** "My check engine light is on" (skill `check-engine`; it picks the next test and asks for each step).

## 6. After a repair: did it work?

Run it: `autodiag go after-repair`

1. Before the work (or right after, with the old codes still known):
   `autodiag fix-check start <CODE...> --odometer <miles> --work "<what was done>" --parts-cost <amount>`. It
   records the baseline from the last scan.
2. `autodiag fix-check recipe <CODE...>`: which readiness monitor proves each code and the drive that runs it.
3. Clearing is the owner's call: `autodiag fix-check cleared`, after `autodiag clear` from a guarded session.
4. Drive the recipe over a few days. After each drive, key ON, `autodiag scan`.
5. `autodiag fix-check status`: per code, held, did not hold, or still waiting on a monitor. Add `--apply` to save
   the verdict into the repair log and car file.
6. Check permanent codes too: they clear only when the car itself passes its monitors, so no scan can fake it.
7. `autodiag report`. If inspection is coming up, the scan's readiness monitors show what inspection will check.

**Agent:** "I replaced <part>, did it work?" (skill `fix-check`).

## 7. Compare two or three used cars

Run it: `autodiag go compare`

1. Each car goes through runbook 1 part A, with its own name.
2. `autodiag scorecard grade <name>` for each, so the repair estimates are in.
3. `autodiag compare <name> <name> [<name>]`: ranks by true cost (price plus the shop repairs found).
4. Negotiate: `autodiag compare <names> --offer <name>=<price>` shows how an offer changes the ranking.
   `--out <file>` also writes a phone page to carry on the lot.
5. Drive the best one or two only. A car that ranks first only because of an unknown still needs its test drive.

**Agent:** "Compare <name> and <name>" (skill `car-grade`).

## 8. Preparing to sell

Run it: `autodiag go sell`

1. `autodiag scan` (key ON, engine off) and `autodiag clear-check --for buyer`. Buyers run the same check: a
   recent clear with unready monitors looks like hiding something. If you fix something, drive until the
   monitors are ready before you list.
2. `autodiag fix-check status --apply` for each recent repair, so the proof is saved.
3. `autodiag maintenance show` and `autodiag maintenance due --odometer <miles>`: log anything done but not recorded.
4. `autodiag report`: `reports/car-file.md` is the history to show a buyer. Check it for anything you would not
   want shared first, and edit what you send, not the file.
5. Do not clear codes right before showing the car.

## 9. Bring a car to a shop

Run it: `autodiag go shop`

1. `autodiag scan` and `autodiag triage` so you arrive knowing what the car reported.
2. `autodiag report`. Use the car file's open codes and repair items; the scan history shows what the tests
   already ruled out, so the shop does not start from nothing.
3. Tell them what you did not clear, and the symptom in your words: when it happens (cold, hot, load, speed).
4. After the work, runbook 6.

## 10. Battery drains overnight

Run it: `autodiag go drain`

Needs a digital multimeter with a 10 A range and a wrench for the negative clamp. `autodiag brief charging-drain`
lists the rest and the timing (about 1 hour, because modules take 20 to 60 minutes to sleep).
1. Rule out a weak battery first: `autodiag charging guide`, then `autodiag charging check`. A battery that fails
   its own test will drain no matter what.
2. Follow the drain test in the `charging` skill (`skills/charging/reference.md`, section Drain): meter in series on
   10 A, wait for the modules to sleep.
3. Safety: never open a door, turn the key or crank with the meter on 10 A (it can blow the meter's fuse).
4. Under 50 mA is normal. Over 100 mA is a drain: pull fuses one at a time until the reading drops; that circuit
   is the one to chase.
5. `autodiag report` records what you found.

**Agent:** "My battery dies overnight" (skill `charging`).
