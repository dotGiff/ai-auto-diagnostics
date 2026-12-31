"""Which car a command that reads a car is for, at the command line (not a command: the registry skips modules starting
with `_`). drive.for_car decides; this asks the person at the terminal and puts the answer in the result."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from autodiag import home, menus, term, vin_check
from autodiag.adapter.session import connect, hexbytes, known_state, no_ecu_text
from autodiag.capture import which_car
from autodiag.commands._common import live_output, text_of
from autodiag.contract import AdapterError, DataError, Result, StopSignal, UsageError
from autodiag.drive import notes, unfiled
from autodiag.drive.for_car import ForCar, log_file

VEHICLE_HELP = "the car's folder name (default: the saved car whose VIN the car gives; the setting is never used)"
CAR_KEYS = ("car", "car_question")  # in the --json result of every command that saves what it reads


def add_car_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--vehicle", metavar="NAME", help=VEHICLE_HELP)


def typed_car(ns: argparse.Namespace, listings: bool = True, write: bool = True) -> tuple[Path, Path | None]:
    """(the data home, the folder of the car named with `--vehicle` on this command or None). No setting counts.
    listings: a listing's name works too. write: the command saves something."""
    h = home.require_home(write=write)
    return h, home.resolve_vehicle(h, ns.vehicle, listings=listings) if ns.vehicle else None


# ---------------------------------------------------------------------------------------------- asking
def can_ask(ns: argparse.Namespace) -> bool:
    """Whether a person can answer: `--json` never waits, both the keyboard and the screen must be a terminal, and
    nothing asked this command to stop (a `kill` ends a log, and must not end in a question)."""
    return not ns.json and not StopSignal.came and all(s is not None and s.isatty() for s in (sys.stdin, sys.stderr))


def _say(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def _read(prompt: str, options: list[menus.Option]) -> str:
    if menus.usable():
        return menus.pick(options, start=len(options) - 1, early_enter=False)
    for opt in options:
        if opt.answer:
            _say(f"  {opt.line}")
    if term.active():
        return term.ask(prompt)
    print(prompt, end="", file=sys.stderr, flush=True)
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line


def ask_car(h: Path, question: dict, enter: str, listings: bool = True) -> Path | None:
    """The saved car the person picks, those that fit the VIN first; None for Enter (`enter` says what that means) or
    the end of input."""
    cars = {k: p for k, p in unfiled.cars(h).items() if listings or p.parent == home.vehicles_dir(h)}
    fits = question["cars"]
    keys = sorted(cars, key=lambda k: home.car_name(cars[k]) not in fits)  # stable: name order otherwise
    _say(question["question"])
    if not keys:
        _say("There are no saved cars yet.")
        return None
    names = [home.car_name(cars[k]) for k in keys]
    options = [
        menus.Option(str(i), n + ("" if k.startswith(f"{home.VEHICLES_DIR}/") else " (listing)"), also=(n, k))
        for i, (k, n) in enumerate(zip(keys, names, strict=True), 1)
    ]
    options.append(menus.Option("", enter))
    while True:
        try:
            got = _read(f"Pick one [1-{len(keys)}], or Enter: {enter.lower()}. ", options).strip()
        except EOFError:
            return None
        if not got:
            return None
        if got.isdigit() and 1 <= int(got) <= len(keys):
            return cars[keys[int(got) - 1]]
        if got in names:
            return cars[keys[names.index(got)]]
        if got in cars:
            return cars[got]
        _say(f"{got!r} isn't an answer here. Type a number from 1 to {len(keys)}, or press Enter.")


# ---------------------------------------------------------------------------------------------- before acting
class AskAgain(Exception):
    """A VIN read after the car was settled asks for a person's answer. At a terminal only; `Settled.act` asks."""


class Settled:
    """The car, for a command that needs the right car's records before it acts (clear, active-test, module): `folder`.
    Every VIN such a command reads goes through `seen`, whenever it reads it, and counts as much as the first."""

    def __init__(self, h: Path, typed: Path | None, ns: argparse.Namespace) -> None:
        self.home, self.typed, self.ns = Path(h).absolute(), typed, ns
        self.car = ForCar(self.home, typed)
        self.asked = False  # a person was asked: a VIN alone never settles it from then on
        self.ending_saved = ""  # the line that says this command saved it: the folder had no VIN on file before

    @property
    def folder(self) -> Path:
        return self.car.verdict.folder

    def act(self, e, do: Callable[[Path], Any]) -> Any:
        """`do(folder)`, from its start again each time a VIN it read needed an answer first."""
        while True:
            try:
                return do(self.folder)
            except AskAgain:
                pass
            self.settle(e, self._ask())

    def seen(self, vin: str | None) -> str:
        """A VIN the command read later, as the car gave it: vin_check's note. No VIN, or the one that is known, changes
        nothing. Another one is judged as if it had come first; when that needs an answer, AskAgain, or without a
        terminal the error `settle` stops with."""
        new = vin_check.whole_vin(vin)
        if new and new != self.car.vin:
            if not self.asked:
                self._check(new)  # VinMismatch
            now = ForCar(self.home, self.typed)
            now.judge(new)
            others = [k for k in now.facts["cars"] if k != unfiled.key_of(self.home, self.folder)]
            if self.ending_saved and _by_car(self.home, others, new):  # not the folder's: it had none
                now.fits_only(others)
            if self.typed and not now.verdict.folder and _only_advertised(self.home, now, self.typed):
                now.answer(self.typed)
            same = now.verdict.folder == self.folder and not (self.asked and self.ending_saved)
            self.car = now
            if not same:
                if not can_ask(self.ns):
                    raise self._stopped()
                _say("The car gives another VIN now than when it was settled which car it is.")
                raise AskAgain
            self._known()
        return self._check(vin)

    def _check(self, vin: str | None) -> str:
        try:
            return vin_check.check(self.folder, vin)
        except vin_check.VinMismatch as ex:
            if self.ending_saved:
                ex.cause = ex.cause.replace(vin_check.NOTHING, self.ending_saved)
            raise

    def _question(self) -> dict:
        return self.car.question() or _other_car_now(self.car)

    def _stopped(self) -> UsageError | DataError:
        folder = self.car.verdict.folder
        if folder and folder.parent != home.vehicles_dir(self.home):
            ex = _is_listing(self.ns, self.home, folder, self.car.facts.get("vin_ending"))
        else:  # (the line to add by hand is there once the ending was saved)
            ex = _not_settled(self.ns, self._question(), None if self.ending_saved else self.car.typed)
        if self.ending_saved:
            ex.cause = ex.cause.replace("did nothing.", f"did nothing else. {self.ending_saved}")
        return ex

    def _ask(self) -> Path:
        self.asked = True
        q = self._question()
        picked = ask_car(self.home, q, "Stop, do nothing", listings=False) if can_ask(self.ns) else None
        if picked is None:
            raise self._stopped()
        return picked

    def settle(self, e, picked: Path | None = None) -> None:
        """Read the VIN and settle the car. Not sure: it asks; without a terminal it stops here. picked: the answer to
        a question about `car.vin`."""
        car = self.car
        while True:
            before = car.vin
            try:
                car.read(e, strict=True)
            finally:  # the wrong car is named whatever the adapter answers
                if self.typed and car.vin:
                    vin_check.check(self.typed, car.vin)  # VinMismatch
            no_answer = car.vin_read.reason == which_car.NO_ANSWER
            if not self.typed and no_answer and not hexbytes(connect(e)):  # no car, or key off
                cause, fix = no_ecu_text(e)
                raise AdapterError("no_ecu", cause, fix)
            if picked:
                # Once a person was asked, a VIN alone never settles it: only an answer about the VIN that is still
                # there, or one that names the car whose VIN it is now.
                same = car.vin == before
                if same:
                    car.answer(picked)
                    if car.verdict.folder:
                        break
                    _say(f"The folder {picked} isn't there any more.")
                car.typed = None  # --vehicle was about the car before too
                car.judge(car.vin)
                if not same:
                    if car.verdict.folder == picked:
                        break
                    _say("The car doesn't give the VIN it gave before you answered, so your answer isn't used.")
            else:
                if not car.verdict.folder and self.typed and _only_advertised(self.home, car, self.typed):
                    car.answer(self.typed)
                if car.verdict.folder:
                    break
            picked = self._ask()
            # The question can stay open for minutes: the VIN is read again, in case the adapter was moved meanwhile.
        if car.verdict.folder.parent != home.vehicles_dir(self.home):
            raise self._stopped()
        if self.asked:
            self.typed = None
        self._known()
        # The adapter back on its own header, as a new session has it: the VIN may have come from the engine computer's
        # own blocks (GM Class 2), and a clear refuses any other header.
        if e.header is not None or e.maybe_every_node:
            known_state(e)

    def _known(self) -> None:
        self.car.save_ending()
        _say(self.car.said())
        if self.car.ending_saved:
            self.ending_saved = _ending_line(self.car)
            _say(self.ending_saved)


def settle(e, h: Path, typed: Path | None, ns: argparse.Namespace) -> Settled:
    """The car plugged in, settled before the command does anything. These commands are for cars you own, not
    listings."""
    car = Settled(h, typed, ns)
    car.settle(e)
    return car


def _other_car_now(car: ForCar) -> dict:
    """The question about a car whose VIN says which it is, but that isn't the one the person was asked about."""
    name = home.car_name(car.verdict.folder)
    ending = car.facts["vin_ending"]
    return {
        "why": "other_car_now",
        "question": f"The car plugged in now has a VIN ending {ending}, and that is {name}. Which car is it?",
        "vin_ending": ending,
        "cars": [name],
        "saved_cars": [home.car_name(f) for f in unfiled.cars(car.home).values()],
        "new_car_command": None,
    }


def _only_advertised(h: Path, car: ForCar, typed: Path) -> bool:
    """The only thing against the car named with --vehicle is a VIN that others' adverts give. That never stops a
    command (ticket 53)."""

    against = car.facts["cars"]
    own = [s for s in vin_check.saved_vins(typed) if not s.advertised]
    return bool(car.vin and against) and not own and not _by_car(h, against, car.vin)


def _by_car(h: Path, keys: list[str], vin: str) -> bool:
    """Whether one of these cars has `vin` on file from more than an advert."""
    saved = unfiled.cars(h)
    vins = [s for k in keys if k in saved for s in vin_check.saved_vins(saved[k])]
    return any(not s.advertised and s.fits(vin) for s in vins)


def _is_listing(ns: argparse.Namespace, h: Path, folder: Path, ending: str | None) -> DataError:
    command, owned = ns._command.name, home.vehicles_dir(h) / folder.name
    fix = f"If it is your car now, move {folder} to {home.vehicles_dir(h)} and run this again."
    if owned.is_dir():  # looked at, then bought: it can't be moved there
        fix = (
            f"If it is your {folder.name}, put the line `- VIN ending: {ending}` in "
            f"{owned / vin_check.PROFILE} and run this again with `--vehicle {shlex.quote(folder.name)}`."
        )
    return DataError(
        "no_vehicle",
        f"This car's VIN is that of {home.car_name(folder)}, a listing, and `{command}` only works on a car under "
        f"{home.vehicles_dir(h)}. It did nothing.",
        fix,
    )


def _not_settled(ns: argparse.Namespace, q: dict, typed: Path | None) -> UsageError:
    command = ns._command.name
    fix = f"Pass the car: `autodiag {command} ... --vehicle <name>`."
    if typed and q["vin_ending"]:
        fix += (
            f" If it is {home.car_name(typed)}, put the line `- VIN ending: {q['vin_ending']}` in "
            f"{typed / 'profile.md'} and run it again."
        )
    if q["new_car_command"]:
        fix += f" For a car you haven't saved, first: `{q['new_car_command']}`."
    known = f" Saved cars: {', '.join(q['saved_cars'])}." if q["saved_cars"] else ""
    return UsageError("no_vehicle", f"{q['question']}{known} `{command}` did nothing.", fix)


# ---------------------------------------------------------------------------------------------- after saving
def _ending_line(car: ForCar) -> str:
    return f"Saved the VIN ending {car.ending_saved} in {car.verdict.folder / 'profile.md'}."


def _moved(value: Any, old: Path, new: Path) -> Any:
    """`value` with every path under `old` now under `new`."""
    if isinstance(value, dict):
        return {k: _moved(v, old, new) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_moved(v, old, new) for v in value]
    return value.replace(f"{old}{os.sep}", f"{new}{os.sep}") if isinstance(value, str) else value


def _without(value: Any, folder: Path) -> Any:
    """`value` with None for every path under `folder`."""
    if isinstance(value, dict):
        return {k: _without(v, folder) for k, v in value.items()}
    return None if isinstance(value, str) and value.startswith(f"{folder}{os.sep}") else value


def _filed_meanwhile(car: ForCar) -> unfiled.Outcome | None:
    """Where another command filed what `car` held, while the question was open; None when it still waits."""
    if car.held.is_dir():
        return None
    name = car.held.name
    for folder in unfiled.cars(car.home).values():
        if unfiled.car_json(folder / log_file(name)).is_file():
            return unfiled.Outcome(name, "filed", folder)
    return None


def result(
    ns: argparse.Namespace,
    car: ForCar,
    data: dict[str, Any],
    text: str,
    files: list[str],
    view: Callable[[str], Any] | None = None,
) -> Result:
    """The result of a command that has saved `files`, once the adapter is closed: what was held is filed when its car
    is known by now, else the person is asked, or the result says how to answer. `view(text)` draws it styled."""
    lines, question = [], None
    folder = car.verdict.folder
    if car.ending_saved:
        lines.append(_ending_line(car))
    if car.held and unfiled.empty(car.held):
        shutil.rmtree(car.held, ignore_errors=True)
        data = {**_without(data, car.held), "car": None, "car_question": None}
        return Result(data=data, text=f"{text}\nNothing was logged, so nothing is kept.", files=[])
    got = car.finish()
    if got is None and not (car.typed and folder):
        lines.insert(0, car.said())
    if got is not None:
        done = [got]
        car.release()  # it may wait for an answer: another command may give it meanwhile
        if got.state == "held" and can_ask(ns):
            picked = ask_car(car.home, unfiled.car_question(car.home, got.held), "Later")
            if filed := _filed_meanwhile(car):
                done = [filed]
                if picked and picked != filed.folder:
                    to, now = home.car_name(picked), home.car_name(filed.folder)
                    move = home.command("car", "file", to, got.drive, "--from", now)
                    lines.append(f"Another command filed it first. To move it to {to}: `{move}`.")
            elif picked:
                done = unfiled.answer(car.home, got.drive, picked)
        got, folder = done[0], done[0].folder
        if got.state == "held":
            question = unfiled.car_question(car.home, got.held)
        elif got.state == "filed":
            data, text, files = (_moved(v, car.held, folder) for v in (data, text, files))
        elif got.state == "stuck" and got.held:
            folder = got.held.verdict.folder
        lines += [line for one in done for line in unfiled.outcome_lines(car.home, one)]
        if others := [one for one in done[1:] if one.state == "filed"]:  # drives of the same car, filed by that answer
            files = [*files, *(f for one in others for f in one.files)]
            with live_output() as tee:
                wrong = [w for one in others if (w := notes.finish(one.folder, one.drive, files))]
            lines += [t for t in (text_of(tee), *wrong) if t]
    text = "\n".join(x for x in (text, *lines) if x)
    data = {**data, "car": home.car_name(folder) if folder else None, "car_question": question}
    return Result(data=data, text=text, files=files, view=(lambda: view(text)) if view else None)
