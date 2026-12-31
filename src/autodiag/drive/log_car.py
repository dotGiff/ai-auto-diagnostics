"""Which car a running drive is of: the logger's side. It reads the VIN before the first row, for at most READ_S, and
writes what it found in `<drive>_car.json`. The log never waits for more than that, and never stops for a car that
gives no VIN.

- No VIN at the start: asked once more after RETRY_S, the plain request only. A car that refused isn't asked again.
- The car stops answering for GAP_S and then answers: the adapter may have moved, so the VIN is read again before the
  next row. Another VIN ends the log. No VIN where there was one: read once more after RETRY_S; until a read gives the
  same VIN again it isn't sure whose drive this is.

Whole VINs are compared in memory; only the last 6 characters are written or printed."""

from __future__ import annotations

from pathlib import Path

from autodiag import home as homes
from autodiag.adapter import session
from autodiag.capture import which_car
from autodiag.capture.log import OTHER_CAR
from autodiag.contract import AdapterError
from autodiag.drive import control, unfiled

READ_S = 5.0
RETRY_S = 60.0
GAP_S = 10.0
AGAIN, OTHER = "again", OTHER_CAR  # what heard() and due() answer besides None


class LogCar:
    """`held`: the drive's folder in unfiled/. `read`: the VIN read just now, for a caller that has asked already.
    Times are the logger's own steady seconds."""

    def __init__(self, e, home: Path, held: Path, read: which_car.VinRead | None = None) -> None:
        self.e, self.home, self.read = e, Path(home).absolute(), read
        self.log = Path(held) / "logs" / f"{Path(held).name}.csv"
        self.facts = unfiled.read_facts(self.log)
        self.vin = None  # whole: never printed or written
        self.refused = False  # the car said no to the plain request
        self.retry_at = None
        self.gap = False  # the car stopped answering for a while during this drive
        self.late = False  # its first VIN was read only after such a gap
        self.last_heard = None
        self.quiet = 0.0  # the longest wait for an answer since heard()
        self.unsure = False  # the adapter hasn't confirmed the logger's settings since a read
        self.told = None

    @property
    def folder(self) -> Path | None:
        """The car's folder, None while it isn't sure."""
        return unfiled.known(self.home, self.log)

    def first(self, now) -> None:
        """Before the first row."""
        got = self.read or self._read()
        self.refused = self.refused or got.refused
        if got.vin:
            self._found(got.vin)
        else:
            self.facts.update(vin=which_car.NO_VIN)
            self.retry_at = None if got.refused else now() + RETRY_S
        self._save(say=self.read is None)  # the caller that read it has said it
        self.last_heard = now()

    def due(self, now) -> str | None:
        """Between two rows: the second try, when it is time and the car still answers. OTHER: another car's VIN."""
        self._steady()
        if self.retry_at is None or now() < self.retry_at or now() - self.last_heard >= GAP_S:
            return None
        self.retry_at = None
        got = self._read(plain_only=self.vin is None)
        self.last_heard = now()
        return self._judge(got) if got.vin else None

    def answered(self, now) -> None:
        """After each request the car answered. A row can take longer than GAP_S on a slow car: that is no gap."""
        t = now()
        self.quiet, self.last_heard = max(self.quiet, t - self.last_heard), t

    def heard(self, now) -> str | None:
        """After each row's requests. AGAIN: the VIN was read again, so ask for the row afresh. OTHER: another car's."""
        quiet, self.quiet = self.quiet, 0.0
        if quiet < GAP_S:
            return None
        self.gap, self.retry_at, had_refused = True, None, self.refused
        got = self._read()
        self.last_heard = now()
        if got.vin:
            return self._judge(got) or AGAIN
        if self.vin:
            self.facts["unsure"] = unfiled.LOST
            self._save()
        # a car that refuses isn't asked again, unless it is one that refused before and gave its VIN another way
        if not got.refused or (self.vin and had_refused):
            self.retry_at = now() + RETRY_S
        return AGAIN

    def _judge(self, got) -> str | None:
        if self.vin and got.vin != self.vin:
            self.facts["ended"] = unfiled.OTHER_CAR
            self._save()
            print(f"\nThe adapter is in another car now (its VIN ends {got.vin[-6:]}): this log ends here.", flush=True)
            return OTHER
        if self.vin is None:
            self._found(got.vin)
            self.late = self.gap
        # the same car as before; how it was before its first VIN stays unknown
        self.facts.pop("unsure", None)
        if self.late:
            self.facts["unsure"] = unfiled.AFTER_GAP
        self._save()
        return None

    def _found(self, vin: str) -> None:
        self.vin = vin
        self.facts.update(unfiled.facts_of(self.home, vin))

    def _read(self, plain_only=False):
        got = which_car.read_vin(self.e, seconds=READ_S, running=True, plain_only=plain_only)
        self.refused = self.refused or got.refused
        if not got.restored:
            self.unsure = True
            self._steady()
        return got

    def _steady(self) -> None:
        """The adapter back in the logger's settings when a read couldn't confirm it. Tried again before each row."""
        if not self.unsure:
            return
        try:
            session.known_state(self.e)
        except AdapterError:
            return
        self.unsure = not any(ln.strip().upper() == "OK" for ln in self.e.cmd("ATH1"))

    def _save(self, say: bool = True) -> None:
        """What is known now, in `<drive>_car.json`. The log goes on when it can't be written."""
        verdict = unfiled.decide(self.home, self.facts)
        self.facts.update(car=verdict.folder.name if verdict.folder else None, known_by=verdict.known_by)
        try:
            control.write_state(unfiled.car_json(self.log), self.facts)
        except OSError as ex:
            print(f"\nCouldn't write which car this is: {ex}", flush=True)
        ending = self.facts.get("vin_ending")
        car = homes.car_name(verdict.folder) if verdict.folder else None
        line = f"This drive is of {car}" if car else "It isn't sure which car this is"
        line += f" (the car's VIN ends {ending})." if ending else " (no VIN from the car)."
        if say and line != self.told:
            print(f"\n{line}", flush=True)
        self.told = line
