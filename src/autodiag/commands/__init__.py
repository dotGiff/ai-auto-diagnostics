"""One module per `autodiag` command; `autodiag.registry` finds them. There is no shared list to edit.

To add a command:
1. Add `src/autodiag/commands/<name>.py` (hyphens in the command name become underscores) defining
   `COMMAND = Command(...)`: name, summary, run, result_keys, add_arguments, example_argv, error_argv, error_exit.
2. `run(ns)` returns a `Result` and raises a `UserError` subclass for anything the user can fix. It never prints.
3. Run `python -m autodiag.docs_gen` and commit `docs/commands.md` and `llms.txt`.
The contract tests in `tests/test_command_contract.py` then cover the new command with no edits.

Modules whose name starts with `_` are skipped (use them for shared helpers).
"""
