"""Which car is this command for? One answer for every command that reads a car (ticket 56): the VIN the car gives, a
`--vehicle` typed on that command, or what the user answers. Never a setting.

A command that saves what it reads uses ForCar as a context manager:

    with ForCar(home, typed, "leak_hunt") as car:
        ... open the adapter ...
        car.read(e)                 # the VIN, and with it which car this is (unfiled.decide)
        folder, out = car.place()   # where to save: the car's folder, or `out` in unfiled/ while it isn't sure
        ...
        outcome = car.finish()      # files what was held, if its car is known by now

While the command runs, nobody else files what it holds. When the command fails, an empty folder goes away and
anything it saved waits in unfiled/ for `autodiag car file`."""

from __future__ import annotations

import datetime as dt
import glob
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

from autodiag import home as homes
from autodiag import vin_check
from autodiag.adapter import session
from autodiag.capture import which_car
from autodiag.contract import AdapterError
from autodiag.drive import control, unfiled

LOGGER_READ_S = 5.0  # the most a logger's first row waits for the VIN


def log_file(name: str) -> str:
    """Where a log named `name` goes in a car's folder."""
    return f"logs/{name}.csv"


class ForCar:
    """`typed`: the folder `--vehicle` named on this command, None without one. `what`: names what is held, as
    unfiled/<date>_<HHMM>_<what>/. `file(name)`: the file it saves, inside a car's folder."""

    def __init__(self, home: Path, typed: Path | None, what: str = "", file: Callable[[str], str] = log_file) -> None:
        self.home, self.typed, self.what, self.file = Path(home).absolute(), typed, what, file
        self.vin: str | None = None  # whole: never printed or written
        self.vin_read: which_car.VinRead | None = None
        self.facts: dict = {}
        self.verdict = unfiled.Verdict(why=which_car.NO_VIN)
        self.held: Path | None = None
        self.ending_saved: str | None = None
        self._using = None
        self._busy = None
        self.now = dt.datetime.now()  # the time in the name of what is held: when the car was asked

    def __enter__(self) -> ForCar:
        return self

    def __exit__(self, kind, ex, tb) -> None:
        if kind and self.held and unfiled.empty(self.held):
            shutil.rmtree(self.held, ignore_errors=True)
        elif kind and self.held and self.held.is_dir():  # stopped partway: what it saved is kept
            for line in unfiled.outcome_lines(self.home, self.finish()):
                print(line, file=sys.stderr)
        self.release()

    def release(self) -> None:
        """Let other commands file what this one holds."""
        if self._using:
            self._using.__exit__(None, None, None)
            self._using = None

    # ---------------------------------------------------------------------------------------- which car
    def read(self, e, seconds: float | None = None, running: bool = False, strict: bool = False) -> unfiled.Verdict:
        """Read the VIN on the open adapter `e` (which_car.read_vin's arguments) and decide. strict: AdapterError when
        the adapter can't be put back as it was; otherwise the command goes on, as it did before ticket 56."""
        self.now = dt.datetime.now()
        got = self.vin_read = which_car.read_vin(e, seconds=seconds, running=running)
        self.judge(got.vin)
        if not got.restored:
            try:
                session.known_state(e)
            except AdapterError as ex:
                if strict:
                    raise
                print(f"After the VIN was read: {ex.cause}", flush=True)
            if running:
                e.cmd("ATH1")
        return self.verdict

    def judge(self, vin: str | None) -> unfiled.Verdict:
        """Decide from `vin`, whole, as the car gave it; None: it gave none."""
        self.vin = vin_check.whole_vin(vin)
        facts = unfiled.facts_of(self.home, self.vin) if self.vin else {"vin": which_car.NO_VIN}
        self.facts = {"vin_ending": None, "cars": [], **facts}
        self.facts["typed"] = unfiled.key_of(self.home, self.typed) if self.typed else None
        self._decide()
        return self.verdict

    def fits_only(self, cars: list[str]) -> None:
        """The VIN is of one of `cars` (their keys), whatever another folder has on file."""
        self.facts.update(vin=which_car.MATCH if len(cars) == 1 else which_car.SEVERAL, cars=cars)
        self._decide()

    def answer(self, car: Path) -> None:
        """The user says it is `car`."""
        self._decide(unfiled.key_of(self.home, car))

    def _decide(self, answer: str | None = None) -> None:
        v = self.verdict = unfiled.decide(self.home, self.facts, answer)
        self.facts.update(car=v.folder.name if v.folder else None, known_by=v.known_by)
        if self.held:
            control.write_state(unfiled.car_json(self.log), self.facts)

    def save_ending(self) -> None:
        """The VIN ending in the profile.md of the car the user named, when it had no VIN on file."""
        if (
            self.verdict.folder
            and self.verdict.ending
            and vin_check.save_ending(self.verdict.folder, self.verdict.ending)
        ):
            self.ending_saved = self.verdict.ending

    def question(self) -> dict | None:
        """`car_question` for a car that isn't settled; None when it is."""
        if self.verdict.folder:
            return None
        name = self.held.name if self.held else ""
        return unfiled.car_question(self.home, unfiled.Drive(name, self.held or self.home, self.facts, self.verdict))

    def said(self) -> str:
        """One line: which car this is and how that is known, or that it isn't sure."""
        ending = self.facts.get("vin_ending")
        read = f"its VIN ends {ending}" if ending else "it gave no VIN"
        if self.verdict.folder is None:
            return f"It isn't sure which car this is ({read})."
        named = {unfiled.BY_TYPED: ", named with --vehicle", unfiled.BY_ANSWER: ", as you said"}
        return f"Car: {homes.car_name(self.verdict.folder)} ({read}{named.get(self.verdict.known_by, '')})."

    # ---------------------------------------------------------------------------------------- where to save
    @property
    def log(self) -> Path:
        return self.held / log_file(self.held.name)

    def place(self, hold: bool = False) -> tuple[Path, Path | None]:
        """(the car's folder, None), or (a new folder in unfiled/, the file to save there) while the car isn't settled.
        hold: the folder in unfiled/ either way, for a command that reads the VIN again at its end."""
        if self.verdict.folder and not hold:
            self.save_ending()
            return self.verdict.folder, None
        with unfiled.filing_lock(self.home):  # a `drive start` removes empty folders
            self.held = unfiled.create(self.home, self.now, self.typed, self.what, self.file)
            self._using = unfiled.using(self.held)
            self._busy = self._using.__enter__()
        file = self.file(self.held.name)
        if not file.startswith("logs/"):  # written first, so `car file --from` finds it whatever stops this command
            self.facts["files"] = [file, *([file[:-3] + ".json"] if file.endswith(".md") else [])]
        control.write_state(unfiled.car_json(self.log), self.facts)
        print(f"{self.said()} Saving in {self.held} for now.")
        return self.held, self.held / file

    def finish(self) -> unfiled.Outcome | None:
        """When the command is done, and the adapter closed: file what was held if its car is known now. None when it
        went straight to the car's folder."""
        if self.held is None:
            return None
        return unfiled.file_drive(self.home, self.held.name, busy=self._busy)


# -------------------------------------------------------------------------------------------- following a log
def running_logs(home: Path, typed: Path | None) -> list[str]:
    """Where a command that follows a running log looks for it: the car named with `--vehicle`, or without one every
    car, as the logger goes by the VIN; and unfiled/, where the log is while its car isn't sure. Glob patterns."""
    root = Path(glob.escape(str(Path(home).absolute())))
    if typed:
        return [glob.escape(str(typed)), str(homes.unfiled_dir(root) / "*")]
    return [str(d(root) / "*") for d in (homes.vehicles_dir, homes.listings_dir, homes.unfiled_dir)]
