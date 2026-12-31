# ai-auto-diagnostics

Read-only OBD-II car diagnostics from the command line, for people and for any AI agent. Install name
`ai-auto-diagnostics`, command `autodiag`. MIT licensed.

Plug an ELM327 or OBDLink adapter into the car, and autodiag reads codes, readiness monitors, freeze frame, Mode 06
test results and live data, saves them as plain files in a folder of your own, and writes reports from them. It
only reads from the car (see [Safety](#safety)). Every command takes `--json`, so an agent can drive it. On a
terminal the output is in colour; `--plain` or `NO_COLOR=1` turns that off, and piped output is always plain.

## Install

You need macOS or Linux, git, and Python 3.11 or newer. A new Mac ships Python 3.9, which is too old. Check first:

```
python3 --version
```

If it prints less than 3.11, install a newer one from python.org or with `brew install python@3.13`, then type
`python3.13` wherever you see `python3` below.

```
pipx install ai-auto-diagnostics      # or: python3 -m pip install ai-auto-diagnostics, in a virtual environment
autodiag --version
```

No pipx? `brew install pipx` (macOS) or your Linux package manager, then `pipx ensurepath`. If your `python3` is
older than 3.11, add `--python python3.13` to the pipx line.

The demo car below lives in the repo, so for that part also clone it:

```
git clone https://github.com/dotGiff/ai-auto-diagnostics.git
cd ai-auto-diagnostics
```

To work on autodiag itself, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Set up your data home

```
autodiag init
```

This makes `~/autodiag/`, the folder for your cars, scans, logs and reports. It is plain files you own, kept apart
from the code. To keep it somewhere else, run `autodiag init <folder>` and add the `export AUTODIAG_HOME=...` line it
prints to your shell profile. Running `init` again changes nothing.

## Try it on the demo car

No car or adapter needed. `examples/demo-car` is a made-up car with two saved scans, a repair log and a purchase
scorecard. From the clone's folder:

<!-- tests/test_demo_car.py runs the next block as written. Keep it runnable. -->
```
autodiag init
cp -R examples/demo-car ~/autodiag/vehicles/
autodiag report demo-car
diff ~/autodiag/vehicles/demo-car/reports/car-file.md examples/demo-car-file.md && echo "Same as the expected car file."
```

`autodiag report` prints a one-line status and writes the car file, `~/autodiag/vehicles/demo-car/reports/car-file.md`:
open codes, the last scan, open repairs, Mode 06 results and trends, and the purchase grade. Anything that wasn't
read says "not read", never "none". The last line checks it against `examples/demo-car-file.md`. If you set
`AUTODIAG_HOME`, use that folder in place of `~/autodiag`.

More commands that read saved files only, with no adapter:

```
autodiag trend --vehicle demo-car              # Mode 06 results across scans
autodiag clear-check --vehicle demo-car        # were the codes cleared recently?
autodiag fix-check status --vehicle demo-car   # did the last repair work yet?
```

## Your own car

1. Make the car's folder and profile, with your car's year, make, model and the last 6 of its VIN (never the full
   VIN). `--set-default` makes it the car that commands on saved files use when you don't pass `--vehicle`. Commands
   that read a car go by its VIN.

   ```
   autodiag car new my-car --year 2015 --make Example --model "Demo Wagon" --vin-ending 100023 --set-default
   ```

   `scan`, `module` and `clear` check the car's VIN against that ending and stop on a mismatch. With more than one
   saved car, `autodiag car which` reads the VIN and says which one is plugged in.
2. Plug the adapter into the car and the laptop. `autodiag ports` lists serial ports; `autodiag probe` checks the
   adapter answers. [docs/adapters.md](docs/adapters.md) says which adapters work and what to do when one won't
   connect.
3. Ignition on, engine off: `autodiag scan --vehicle my-car`. It saves a scan under `scans/`.
4. `autodiag report my-car` writes the car file.

## Shopping for a used car

autodiag keeps a purchase scorecard per car you look at, and grades it at the asking price.

```
autodiag scorecard init blue-wagon --year 2016 --make Example --model "Demo Wagon" --price 9500 --mileage 98000
autodiag previsit draft blue-wagon             # message for the seller, and what to check on a history report
autodiag scorecard grade blue-wagon            # grade and repair estimate so far
```

At the car: `autodiag scan --vehicle blue-wagon`, then `autodiag scorecard fill-obd blue-wagon` and
`autodiag clear-check --vehicle blue-wagon` (were the codes cleared just before you arrived?).
`autodiag inspection next blue-wagon` walks the photo checks. `autodiag scorecard sheet blue-wagon` gives offer
numbers for the talk with the seller, and `autodiag compare blue-wagon red-hatch` ranks two or more cars by price
plus the repairs found. Never clear codes on a car you don't own.

## Guided runbooks

`autodiag go` asks for what it needs and walks a runbook step by step, pausing for the physical steps, then hands
off to an agent with a prompt filled in. `autodiag go` alone shows the menu: a used car (`go buy`), comparing cars,
picking up yesterday's tests (`go continue`, which offers the car's saved next step first), a new check engine
light, after a repair, and more. Each one is written out in [docs/runbooks.md](docs/runbooks.md). The agent it
opens comes from `[agent]` in `config.toml`.

Every command, its arguments and its `--json` keys: [docs/commands.md](docs/commands.md). The file formats:
[docs/data-format.md](docs/data-format.md). Live gauges for a phone app, from the running drive's log:
[docs/phone-server.md](docs/phone-server.md). Probing a 2000-2005 GM truck at a seller's:
[docs/class2-probe.md](docs/class2-probe.md).

## Safety

autodiag only reads. A guard checks every command before it reaches the adapter and refuses anything that could
write to the car, change a module or unlock it. The first exception is `autodiag clear --yes`, which clears trouble
codes. That is the owner's call: run it only on your own car, after a repair, knowing it erases the code history
and the readiness monitors.

Nobody works the laptop while driving: start a log before you drive, or let a passenger run it. Check the VIN
against the car's `profile.md` every session.

The second is `autodiag active-test run`, which moves a part for a few seconds on a GM Class 2 truck. You type yes at
the terminal for each run, and any harm to the car or to people is your responsibility. No test ships yet: the
command is ready, and a test joins once its bytes have a source. Read [SAFETY.md](SAFETY.md) for the full rules and
how the guard works.

## Skills

`skills/` holds the agent skills (open Agent Skills format): when and why to run each test, when to stop, and when
a car needs a shop. They are installed with the package; `autodiag commands` prints where.

In Claude Code, add them as a plugin:

```
/plugin marketplace add dotGiff/ai-auto-diagnostics
/plugin install autodiag@ai-auto-diagnostics
```

To try the skills without installing them, so they stay out of your other Claude Code sessions, start Claude Code in
your data home and load the plugin for that session only:

```
cd ~/autodiag && claude --plugin-dir /path/to/ai-auto-diagnostics
```

Any other agent: run `autodiag init`, start the agent in the data home it made (it reads `AGENTS.md` there), and
point it at the skills folder.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Car data is personal: never commit a full VIN, a location, a name or an
email address.
