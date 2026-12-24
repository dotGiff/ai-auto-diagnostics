"""Run one GM Class 2 active test ($AE device control, ticket 41): make a module move a part for a few seconds.

Every step is here, in code, in this order:
1. Read speed, RPM, battery voltage and the module's OS ID from the car. Refuse on anything the test doesn't allow.
2. Show what will happen, the readings and the disclaimer. The person types yes, for this run only. Park is not read
   from the car: the person confirms it.
3. Read the OS ID and the state again, then build the permit (guard.active_permit).
4. Send the test's bytes, read the state again, and send the bytes again every RESEND_EVERY seconds (never more than
   guard.ACTIVE_RESEND_S apart) until the test's time is up. A refusal, a lost reply, a changed or unreadable state,
   or a stop signal ends it early.
5. Send $20 (return to normal) on every way out, up to HAND_BACK_TRIES times until the module confirms it. If it
   never does, say loudly to turn the key off.

From the first $AE until the module is handed back, stop signals (Ctrl-C, SIGTERM, SIGHUP, Ctrl-Z, Ctrl-\\) are only
recorded, so none can land between the test and its $20; they take effect right after. A killed process (SIGKILL) or a
computer that loses power can't send $20: then the module drops the test by itself about 2 s after the last $AE."""

from __future__ import annotations

import contextlib
import signal
import time

from autodiag.adapter import guard
from autodiag.adapter.link import LinkError, ModuleLink
from autodiag.contract import AdapterError, StopSignal

RESEND_EVERY = 1.5  # seconds from one $AE to the next
REPLY_WAIT = 1.0  # longest wait for one reply while the test runs
CHECK_NEEDS = 1.0  # seconds left that a state check needs: none starts later than this before the end
SLICE = 0.1  # how often a stop signal is looked for while waiting
HAND_BACK_TRIES = 3
SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT", "SIGTSTP")

PARK_NOT_READ = "confirmed by the person, not read from the car"
KEY_OFF_FIX = (
    "Turn the key OFF now and wait 30 seconds: that ends the test. Before driving, check that the part works normally."
)


class _Stops:
    """While inside, stop signals are recorded in `first` and nothing else happens. One already ignored stays so."""

    def __init__(self):
        self.first, self._old = None, {}

    def _record(self, signum, frame):
        if self.first is None:
            self.first = signum

    def __enter__(self):
        for name in SIGNALS:
            sig = getattr(signal, name, None)
            # ValueError: not the main thread, where no handler can be set and no signal lands
            with contextlib.suppress(ValueError):
                if sig is not None and signal.getsignal(sig) is not signal.SIG_IGN:
                    self._old[sig] = signal.signal(sig, self._record)
        return self

    def __exit__(self, *exc):
        for sig, handler in self._old.items():
            signal.signal(sig, handler)

    def error(self):
        """The exception the recorded signal stands for, else None."""
        if self.first is None:
            return None
        if self.first == signal.SIGINT:
            return KeyboardInterrupt()
        return StopSignal(signal.Signals(self.first).name, self.first)


def _stopped(error, cause, fix="The module was told to return to normal. Fix the cause, then run the test again."):
    return AdapterError(error, cause, fix)


def _read_os_id(link, mod):
    r = link.probe(mod.request_id, "3C0A")
    os_id = "".join(f"{b:02X}" for b in r.data)
    if r.status != "ok" or not os_id:
        raise AdapterError(
            "active_os_not_read",
            f"{mod.name} did not give its OS ID (3C 0A: {r.status}), so the test's bytes can't be matched to it.",
            "Key on, then check the module answers with `autodiag module discover`.",
        )
    return os_id


def _readings(s):
    return f"speed {s.speed:g} km/h, RPM {s.rpm:g}, battery {s.volts:g} V"


def _notice(test, mod, variant, state):
    lines = [
        f"ACTIVE TEST: {test.name}",
        f"  What happens: {mod.name} {test.what}, for up to {test.seconds:g} seconds.",
        f"  Read from the car: {_readings(state)}; {mod.name} OS ID {guard.norm(variant.os_id)}.",
        "  Park was NOT read from the car. Check it yourself: in Park, parking brake set, wheels blocked.",
        f"  Needs the key on and the engine {test.engine}. Keep people, hands and tools clear of moving parts.",
        "  Ctrl-C stops the test and hands control back.",
        "  This commands a real part. Any harm to the car or to people is your responsibility.",
    ]
    if not variant.confirmed:
        lines.insert(
            1,
            "  NOT CONFIRMED: nobody has confirmed this test on a real truck with this OS ID. "
            f"Its bytes come from: {variant.source}.",
        )
    return "\n".join(lines)


def run(elm, profile, test, *, ask, say, try_unconfirmed=False, now=None, sleep=None):
    """Run `test` once on the open adapter. `ask(prompt)` returns what the person typed (None: nothing). -> the result
    dict; raises GuardRefusal (nothing was sent), AdapterError, or the stop signal's exception after the hand-back."""
    now, sleep = now or time.monotonic, sleep or time.sleep
    mod = profile.module(test.module)
    guard.active_precheck(test, try_unconfirmed)
    link = ModuleLink(elm, profile, wait=REPLY_WAIT)
    try:
        with link:
            state = link.car_state(REPLY_WAIT * 3)
            guard.active_check_state(test, state)
            variant = guard.active_variant(test, _read_os_id(link, mod))
            guard.active_precheck(test, try_unconfirmed, variant)
            say(_notice(test, mod, variant, state))
            typed = ask(f"In Park, parking brake set, and you accept that? Type yes to run {test.name}: ")
            os_id = _read_os_id(link, mod)
            state = link.car_state(REPLY_WAIT * 3)
            permit = guard.active_permit(profile, test, os_id, typed, state, try_unconfirmed)
            sent, seconds = _drive(link, permit, say, now, sleep)
    except LinkError as ex:
        raise AdapterError("active_link", f"The adapter could not be set up: {ex}.", "Replug it and retry.") from None
    say(f"{test.name} finished: {mod.name} confirmed it is back to normal.")
    return {
        "test": test.name,
        "module": mod.name,
        "os_id": permit.os_id,
        "confirmed": permit.confirmed,
        "source": variant.source,
        "speed": state.speed,
        "rpm": state.rpm,
        "volts": state.volts,
        "park": PARK_NOT_READ,
        "times_sent": sent,
        "seconds": round(seconds, 1),
        "handed_back": True,
        "adapter_restored": bool(link.restored),
        "restore_problems": list(link.restore_problems),
    }


def _drive(link, permit, say, now, sleep):
    """Send the test and always hand back. -> (times sent, seconds from the first $AE to the hand-back's start)."""
    link.aim_active(permit)  # nothing sent to the module yet: a failure here needs no hand-back
    with _Stops() as stops:
        run_ = _Run(link, permit, stops, now, sleep)
        stop = None
        try:
            run_.loop()
        except BaseException as ex:  # noqa: BLE001 - every exit hands back first
            stop = ex
        seconds = now() - run_.start if run_.sent else 0.0
        ok, why, late = _hand_back(link, permit, after_error=stop is not None) if run_.sent else (True, "", None)
    stop = stop or late or stops.error()
    if not ok:
        reason = f" The test had already stopped: {_words(stop)}." if stop else ""
        with contextlib.suppress(OSError, ValueError):  # the error below says it too
            say(f"!!! TURN THE KEY OFF NOW !!!\n{permit.test.module} did not confirm it is back to normal ({why}).")
        raise AdapterError(
            "active_not_handed_back",
            f"{permit.test.module} did not confirm return to normal after {permit.test.name} ({why}).{reason}",
            KEY_OFF_FIX,
        ) from stop
    if stop:
        raise stop
    return run_.sent, seconds


def _words(ex):
    return (getattr(ex, "cause", None) or str(ex) or type(ex).__name__).rstrip(".")


def _hand_back(link, permit, after_error):
    """$20 until the module confirms it. -> (confirmed, why not, an exception that arrived meanwhile)."""
    why, late = "", None
    for n in range(HAND_BACK_TRIES):
        try:
            if n or after_error:
                link.forget_aim()
            r = link.active(permit, guard.RETURN_TO_NORMAL, wait=REPLY_WAIT)
            if r.status == "ok":
                return True, "", late
            why = f"20: {r.status}"
        except BaseException as ex:  # noqa: BLE001 - try again whatever it was
            why, late = f"20: {_words(ex)}", late or ex
    return False, why, late


class _Run:
    """The sending loop. `sent`: how many times the $AE bytes went out (counted before the write)."""

    def __init__(self, link, permit, stops, now, sleep):
        self.link, self.permit, self.stops, self.now, self.sleep = link, permit, stops, now, sleep
        self.sent, self.start = 0, now()

    def loop(self):
        self.start = self.now()
        end = self.start + self.permit.test.seconds
        while self.stops.first is None:
            last = self.now()
            self._send(end)
            if self.stops.first is None and end - self.now() >= CHECK_NEEDS:
                due = min(last + guard.ACTIVE_RESEND_S, end)
                self._check_state(lambda due=due: due - self.now())
            self._wait_until(min(last + RESEND_EVERY, end))
            if self.stops.first is not None or self.now() >= end:
                return
            if self.now() - last > guard.ACTIVE_RESEND_S:
                raise _stopped(
                    "active_too_slow",
                    f"The adapter took {self.now() - last:.1f} s between two sends; the module needs one at least "
                    f"every {guard.ACTIVE_RESEND_S:g} s, so the test was stopped.",
                )

    def _wait_until(self, t):
        while self.stops.first is None and (left := t - self.now()) > 0:
            self.sleep(min(SLICE, left))

    def _send(self, end):
        self.sent += 1
        r = self.link.active(self.permit, self.permit.request, wait=min(REPLY_WAIT, max(SLICE, end - self.now())))
        if r.status != "ok":
            raise _stopped(
                "active_refused",
                f"{self.permit.test.module} refused {self.permit.test.name} or its answer was lost ({r.status}), "
                "so the test was stopped.",
            )

    def _check_state(self, left):
        """Read the state again and point the link back at the module. `left()`: seconds until that must be done."""
        why = guard.active_state_blocked(self.permit.test, self.link.car_state(REPLY_WAIT, left))
        if why:
            raise _stopped("active_state_changed", f"{self.permit.test.name} was stopped: {why}.")
        self.link.wait = min(REPLY_WAIT, max(SLICE, left()))
        try:
            self.link.aim_active(self.permit)
        finally:
            self.link.wait = REPLY_WAIT
