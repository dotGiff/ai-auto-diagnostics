# Contributing

Read `SAFETY.md` first. autodiag is read-only by design, and every change keeps it that way.

## Dev setup

Python 3.11 or newer, macOS or Linux.

```
git clone <this repo> && cd ai-auto-diagnostics
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[dev]'
```

Tests never open a real serial port: they use a fake adapter (`tests/fake_adapter.py`, `tests/fake_car.py`). They
never touch your own data home either; each test gets a temporary one. To try a command by hand without your own
cars, point `AUTODIAG_HOME` at a scratch folder and run `autodiag init` there.

Tests never start a real app either. The `autodiag pi` tests run fake `systemctl`, `tmux`, `uv` and `sudo` on a
PATH with nothing else on it. The few page tests that need headless Chrome skip unless you opt in with
`AUTODIAG_TEST_REAL_CHROME=1` (a throwaway profile and a mock keychain; see `tests/real_chrome.py`).

## Checks

CI runs all of these on every push. Run them before you commit:

```
pytest                                         # full suite
ruff check . && ruff format --check .          # lint and format
python -m autodiag.docs_gen --check            # docs/commands.md and llms.txt match the commands
python scripts/check_personal_data.py          # no VINs, emails or locations in the tree
python scripts/check_harness_words.py          # skills and the AGENTS.md template name no one harness
```

`docs/commands.md` and `llms.txt` are generated from the commands. After changing a command's arguments, summary or
description, run `python -m autodiag.docs_gen` and commit the result. Don't edit those two files by hand.

## Personal data

Car data is personal. The repo holds logic and config only; a user's cars live in their data home, outside it.

- No real VINs. Show the last 6 characters only (`***********123456`). Test fixtures use fake VINs with a valid
  check digit: `scripts/sanitize_fixtures.py` makes them from a captured file and adds them to
  `scripts/personal-data-allowlist.toml`. Only fake values go on that list.
- No locations (latitude and longitude), names or email addresses, in code, fixtures, docs or commit messages.
  Commit with your GitHub noreply address.
- `scripts/check_personal_data.py` fails CI on a full VIN not on the allow-list, an email outside it, or a lat/long
  pair. `--history` checks every commit, not just the tree. A regex is not proof, so read your own diff too.
- Your own cars' year, make and model stay out too: fixtures and examples use made-up cars. A public repo can't
  list those words without publishing them, so keep them in a local block list: `personal-data-blocklist.local.toml`
  at the repo root (gitignored, never committed). When it exists, the check fails on any of its `terms` (case
  and Unicode look-alikes such as full-width letters, soft hyphens and zero-width characters ignored) in the tree and with `--history`, and prints only the
  term's number. `allow` lists longer phrases
  that may hold a term, such as a cited source's URL. Without the file that part is skipped, as in CI.
  `--blocklist PATH` reads a list kept elsewhere. Printed paths and commits show a term as "term N". A list that
  isn't valid TOML (the error names only the line), a key that isn't a list of strings, a blank term, or an
  `allow` entry that covers a whole term stops the check with exit 2 (findings exit 1). A repeated term only warns.

  ```toml
  terms = ["your model", "your-year-make-model"]
  allow = ["github.com/someone/data-repo-named-after-it"]
  ```

Why it matters: a VIN identifies one car and, through it, its owner. Once a value is in a public commit it is in
every clone, and rewriting history doesn't take it back.

## The demo car and the README walk

`examples/demo-car` is a made-up car for the README's "Try it on the demo car" walk. `examples/make_demo_car.py`
writes it, and `examples/demo-car-file.md` is the car file `autodiag report` must make from it.
`tests/test_demo_car.py` checks the folder matches the script and runs the README's walk block as written, so a
change to the report, the data format or the README that breaks the walk fails CI.

- To change the demo car, edit `examples/make_demo_car.py` and run `python examples/make_demo_car.py`.
- When the car file changes on purpose, copy the new report over `examples/demo-car-file.md` and read the diff.
- The demo car uses an invented make and model and an allow-listed fake VIN. Never base it on a real car.

## Adding a command

One module per command. `src/autodiag/commands/<name>.py` defines `COMMAND = Command(...)` (`autodiag.contract`);
the registry finds it, with no list to edit. Use hyphens in the command name and underscores in the module name
(`leak-hunt` lives in `leak_hunt.py`).

- `run` returns a `Result` and never prints or calls `sys.exit`. A user error raises a `UserError` subclass with a
  cause and a fix that says what to do.
- Set `result_keys`, `example_argv` (must succeed) and `error_argv` with `error_exit` (must fail with that exit
  code). `tests/test_command_contract.py` then checks the command for free: `--help` works, `--json` parses and has
  the listed keys, the forced error returns `{error, cause, fix}` with a non-empty fix.
- Anything that talks to the car goes through `adapter.session` (`open_adapter`), never pyserial directly.
- Add tests for the command's own behaviour next to the contract tests, then regenerate the docs.

## Adding a make profile

A make profile adds a manufacturer's modules and read-only identifiers. It can't add a mode or a write.

- Write `src/autodiag/makes/<make>.py` with `PROFILE = MakeProfile(...)` and add the make to `MAKES` in
  `src/autodiag/makes/__init__.py`.
- Cite a source, with its licence, for every table (modules, identifiers, scaling).
- An identifier is read with service 22 (4 hex digits, the default) or, with `service="21"`, service 21 (2 hex
  digits, and `"21"` in `services`). When a 21 reply's length or scaling isn't known, use `nbytes=0` and
  `unit="raw"`: the bytes are shown as hex, never as a made-up number.
- On 29-bit CAN, set the default bus's protocol to `"7"` (500k) or `"9"` (250k) and give every module its full IDs:
  `request_id="18DA10F1"`, `response_id="18DAF110"` for target 10. One profile can't mix 11-bit and 29-bit modules.
- Services come only from `guard.ENABLEABLE`. `guard.validate` refuses the whole profile at load time if it names
  anything else; a profile is never half-loaded.
- Add tests with recorded replies (VINs sanitized), including the profile passing `validate`.

## Active tests

An active test (GM Class 2 only, service AE) is data in the make profile: an `ActiveTest` in `active_tests`, with one
`ActiveBytes` per operating system ID (OS ID), because the bytes differ by OS. Made-up example:

```python
ActiveTest(
    name="example-sweep",
    module="IPC",
    what="sweeps every gauge needle",
    engine="off",
    seconds=5,
    variants=(
        ActiveBytes("11223344", "AE01020304050607", confirmed=False, source="who published the bytes, for which OS"),
    ),
)
```

- **Bytes come from a named source, whole.** Never guess, complete or shorten them, and never copy them from another OS
  ID because it looks close. No source, no test.
- **To add an OS ID,** run the test: the refusal names the ID the module reported (`autodiag module discover` lists it
  too). Add an `ActiveBytes` with that ID, the bytes a source gives for it, and `confirmed=False`.
- **To confirm it,** the owner runs it on their own truck with `--try-unconfirmed`, sees the part do what `what` says,
  and sees it return to normal at the end. Then set `confirmed=True` for that OS ID only.
- `seconds` is the hard end of the test, 1 or more (the wait for one reply).
- Safety steps live in `adapter/guard.py` and `capture/active_test.py`, never in the profile.

An actuator command on any other bus or service needs its own ticket and its own path through the guard.

## Changing the guard

`src/autodiag/adapter/guard.py` decides what reaches the car. A change to it, or to how `adapter/session.py` uses
it, lands with the test first:

1. Write the test that shows the new allow or refuse, and see it fail.
2. Make the change.
3. Keep every existing refusal test passing. A change that only ever narrows what is sent is easier to accept than
   one that widens it; a widening needs a written reason and a source for why the command can't write.

Never add a write, clear, session, security-access or programming service. `SAFETY.md` must match the
code: update it in the same change.
