"""`autodiag active-test list|run`: make a module move a part for a few seconds (GM Class 2 trucks only).

`list` shows the tests in this car's make profile, each with the OS IDs it has bytes for and whether it is confirmed
on a real truck. It does not open the adapter.

`run NAME` runs one test, with a person at the terminal. It reads speed, RPM, battery voltage and the module's OS ID
(the software version its bytes depend on) from the car, and refuses if any is wrong for the test. It shows what will
happen and asks for the word yes, every time. No option, pipe or config setting stands for that yes, and an agent must
not type it. Park is not read from the car: you confirm it. While the test runs, the bytes are sent again at least
every 2 seconds and the readings are checked again; the test ends at its time limit, or at once if a reading changes,
a reply is lost or you press Ctrl-C. On every way out the module is told to return to normal; if it doesn't confirm
that, the command says to turn the key off.

A test nobody has confirmed on a real truck is refused unless you add `--try-unconfirmed`. That skips no step above.

Any harm to the car or to people is your responsibility."""

from __future__ import annotations

import argparse
import contextlib
import sys

from autodiag import makes
from autodiag.adapter import add_port_argument, guard, port_setting
from autodiag.adapter.session import open_adapter
from autodiag.capture import active_test
from autodiag.capture.discover import restored_line
from autodiag.commands import _which
from autodiag.commands._common import ADAPTER_FIX, old_exits, vehicle_dir
from autodiag.commands.module import check_car
from autodiag.contract import Command, ExitCode, GuardRefusal, Result, UsageError


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=("list", "run"), help="list this car's tests, or run one")
    parser.add_argument("name", nargs="?", help="the test to run (from `active-test list`)")
    parser.add_argument(
        "--try-unconfirmed",
        action="store_true",
        help="run a test nobody has confirmed on a real truck yet; every safety step still runs",
    )
    parser.add_argument(
        "--vehicle",
        metavar="NAME",
        help="the car's folder name (run: default the saved car whose VIN the car gives; list: [defaults] vehicle in "
        "config.toml)",
    )
    add_port_argument(parser)


def need_terminal() -> None:
    """The yes comes from a person: the keyboard and the screen the question shows on must both be a terminal."""
    if not (sys.stdin and sys.stdin.isatty() and sys.stderr and sys.stderr.isatty()):
        raise GuardRefusal(
            "active_needs_terminal",
            "An active test needs a person at a terminal to type yes; this one is a pipe, a file or an agent.",
            "Run the same command yourself in a terminal window.",
        )


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _ask(prompt: str) -> str | None:
    """What the person types after the question shows. Keys pressed before it are thrown away; end of input is None."""
    print(prompt, end="", file=sys.stderr, flush=True)
    with contextlib.suppress(ImportError, OSError, ValueError):
        import termios

        termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    return sys.stdin.readline() or None


def _describe(t: guard.ActiveTest) -> dict:
    return {
        "name": t.name,
        "module": t.module,
        "what": t.what,
        "engine": t.engine,
        "seconds": t.seconds,
        "ready": any(v.confirmed for v in t.variants),
        "variants": [{"os_id": guard.norm(v.os_id), "confirmed": v.confirmed, "source": v.source} for v in t.variants],
    }


def _list_text(make: str | None, how: str, tests: list[dict]) -> str:
    if make is None:
        return f"No make profile for this car ({how}), so no active tests."
    if not tests:
        return f"The {make} profile has no active tests. To add one: CONTRIBUTING.md, Active tests."
    lines = [f"Active tests in the {make} profile:"]
    for t in tests:
        lines.append(f"  {t['name']}: {t['module']} {t['what']} (engine {t['engine']}, up to {t['seconds']:g} s)")
        for v in t["variants"]:
            mark = "confirmed on a real truck" if v["confirmed"] else "NOT CONFIRMED, needs --try-unconfirmed"
            lines.append(f"    OS ID {v['os_id']}: {mark}. Source: {v['source']}")
    return "\n".join(lines)


def _profile(vdir):
    """(the car's make profile or None, how it was chosen, its make, its tests as the result lists them)."""
    profile, how = makes.for_vehicle(vdir)
    return (
        profile,
        how,
        profile.make if profile else None,
        [_describe(t) for t in profile.active_tests] if profile else [],
    )


def _checked(ns: argparse.Namespace, vdir):
    """The test named, once the car's profile has it and it may run (guard.active_precheck)."""
    profile, _, _, tests = _profile(vdir)
    test = next((t for t in profile.active_tests if t.name == ns.name), None) if profile else None
    if test is None:
        names = ", ".join(t["name"] for t in tests) or "none"
        raise UsageError(
            "active_unknown_test",
            f"This car's make profile has no active test named {ns.name!r}. It has: {names}."
            if ns.name
            else f"Name the test to run. This car's make profile has: {names}.",
            "Run `autodiag active-test list` to see each one.",
        )
    guard.active_precheck(test, ns.try_unconfirmed)
    return test


def _run(ns: argparse.Namespace) -> Result:
    if ns.action == "list":
        _, how, make, tests = _profile(vehicle_dir(ns))
        if ns.name or ns.try_unconfirmed:
            raise UsageError(
                "active_list_takes_no_test",
                "`active-test list` takes no test name and no --try-unconfirmed.",
                "Run `autodiag active-test list`, or `autodiag active-test run NAME`.",
            )
        return Result(
            data={"action": "list", "make": make, "tests": tests, "result": None}, text=_list_text(make, how, tests)
        )
    h, typed = _which.typed_car(ns, listings=False)
    if typed:  # the car is named: refuse before the port is even opened
        _checked(ns, typed)
    need_terminal()
    setting, lock_path = port_setting(ns)
    with (
        contextlib.redirect_stdout(sys.stderr),
        old_exits("active_test_failed", ADAPTER_FIX),
        open_adapter(setting, lock_path) as e,
    ):
        e.start_session()
        car = _which.settle(e, h, typed, ns)

        def run_test(vdir):
            test = _checked(ns, vdir)  # again: what it may do comes from the profile of the car that is plugged in
            profile, _, make, tests = _profile(vdir)
            _say(check_car(e, vdir, car.seen))
            out = active_test.run(
                e,
                profile,
                test,
                ask=_ask,
                say=_say,
                try_unconfirmed=ns.try_unconfirmed,
                check_car=lambda: check_car(e, vdir, car.seen),  # the question for the yes can stay open for minutes
            )
            return test, make, tests, out

        test, make, tests, out = car.act(e, run_test)
    text = (
        f"{out['test']}: ran for {out['seconds']:g} s, sent {out['times_sent']} times, "
        f"{out['module']} confirmed it is back to normal.\n"
        + restored_line(out["adapter_restored"], out["restore_problems"])
    )
    if not out["confirmed"]:
        text += (
            f"\nDid the part do what the test says ({test.what})? If so, set confirmed=True for OS ID {out['os_id']} "
            "in the make profile (CONTRIBUTING.md, Active tests)."
        )
    return Result(data={"action": "run", "make": make, "tests": tests, "result": out}, text=text)


COMMAND = Command(
    name="active-test",
    summary="List or run a make's active tests (GM Class 2): a person types yes, every exit sends the hand-back.",
    run=_run,
    result_keys=("action", "make", "tests", "result"),
    add_arguments=_add_arguments,
    example_argv=("list", "--vehicle", "demo-car"),
    error_argv=("run", "gauge-sweep", "--vehicle", "demo-car"),
    error_exit=ExitCode.USAGE,
    description=__doc__,
)
