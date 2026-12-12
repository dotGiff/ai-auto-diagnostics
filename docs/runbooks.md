# Laptop runbooks

Step-by-step runbooks for using autodiag from a laptop (0.1): at home or plugged into a car. Pi and drive
runbooks come with 0.2. Run commands from `~/autodiag` with the venv active:

    source ~/personal/ai-auto-diagnostics/.venv/bin/activate

Every command takes `--help` and `--json`. Where a step says **agent**, you can type the quoted sentence to
Claude (started with `claude --plugin-dir ~/personal/ai-auto-diagnostics` from `~/autodiag`) and the matching
skill runs the commands and asks for each physical step. Read-only throughout: nothing here clears codes.

---

## 1. A used car: is it worth a test drive, then the test drive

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
3. **Key ON, engine off. `autodiag scan`.** Plain scan only: no `--modules` on a car you don't own. Then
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

Never: clear codes on their car, scan modules, or leave the laptop running while you drive.

---

## 2. Continue last night's tests on your car, this morning

Overnight is useful: a cold engine and an evap soak are exactly what a few tests want.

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

**Agent:** "continue yesterday's tests on my car" (skill `check-engine`, `fix-check` or the family skill the
car file points to).

---

## 3. Show a friend the tool on his car

Do this with his say-so, and tell him what gets saved on your laptop: a folder with year, make, model and the
last 6 VIN characters only. Nothing leaves your machine except an optional VIN lookup to NHTSA.

### Setup (5 minutes)
1. `autodiag car new <friend-car> --year Y --make M --model N --vin-ending XXXXXX`
   (no `--set-default`, so your own car stays the default; add `--vehicle <friend-car>` to every command below.)
2. Adapter in, key ON, engine off. `autodiag ports`, `autodiag probe` (shows battery volts).
3. `autodiag scan --vehicle <friend-car>`. Skip `--modules` unless he is fine with it and the adapter is stable.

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
7. **Wrap up:** `autodiag triage --vehicle <friend-car>` if there are codes, and `autodiag report <friend-car>`
   for his car file to look at on screen.

**Agent:** "I'm showing a friend his car, name it <friend-car>" (skills `check-engine`, `cold-start`, `charging`).

### Leave out
- `autodiag clear`, anything that writes to the car, and any test needing parts or tools (smoke machine, evap
  testing, spraying for leaks) unless he asks and you have the kit.
- His full VIN, plate, name or address in any file, message or screenshot you share.
- Delete his car when done if he wants it gone: remove `~/autodiag/vehicles/<friend-car>`.
