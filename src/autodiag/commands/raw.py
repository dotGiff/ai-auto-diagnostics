"""`autodiag raw`: send read-only OBD requests and adapter commands, print the raw replies.

Ported from the old repo's `obd_tool raw`. Every command passes the guard (`adapter/guard.py`) before the adapter is
opened; one refused command refuses the whole batch and nothing is sent.

Key off (UNABLE TO CONNECT): the remaining OBD requests are skipped (AT/ST commands still run), the replies so far go
to stderr and the command fails with AdapterError `key_off` (exit 3) whose fix says to turn the key on; `--wait S`
first re-asks that request every KEY_OFF_POLL_S seconds until S seconds (wall clock) have passed for the key to come
on. A reply with nothing in it (SEARCHING... only, STOPPED, empty) is read on and asked once more (session.ask);
still nothing = AdapterError `no_reply` (exit 3, not key off) whose fix says to check the adapter. Key-off detection
relies on ATSP0 (auto protocol search, the session default): after an explicit ATSP6 in the batch the adapter answers
a key-off car with CAN ERROR / NO DATA, shown as replies. A request the search finds no car for is tried on protocol
2 (GM Class 2) too (session.connect), unless the batch itself picked a protocol.
"""

from __future__ import annotations

import argparse
import sys
import time

from autodiag.adapter import add_port_argument, guard, port_setting
from autodiag.adapter.session import AUTO_SEARCH, ask, connect, key_off_reply, no_reply, open_adapter, tried_text
from autodiag.contract import AdapterError, Command, ExitCode, GuardRefusal, Result, UsageError

KEY_OFF = "key off"
NO_ANSWER = "no answer"
KEY_OFF_ERROR = "key_off"
NO_ANSWER_ERROR = "no_reply"
KEY_OFF_MARK = "KEY OFF:"
NO_ANSWER_MARK = "NO ANSWER:"
KEY_OFF_POLL_S = 2.0
ADAPTER_WAIT_S = 10


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "commands", nargs="+", metavar="command", help="an OBD request (modes 01 02 03 05 06 07 09 0A) or AT/ST command"
    )
    parser.add_argument("--wait", type=float, default=0.0, metavar="S", help="key off: keep asking for up to S seconds")
    add_port_argument(parser)


def _refuse(bad: list[tuple[str, str]]) -> GuardRefusal:
    cause = " ".join(f"Refused {c!r}: {why}." for c, why in bad) + " `raw` is read-only; nothing was sent."
    fix = (
        "Send only modes " + ", ".join(sorted(guard.READ_MODES)) + " and informational AT/ST commands. "
        "Clearing codes is its own command and needs the owner's approval."
    )
    return GuardRefusal("refused", cause, fix)


def send(e, cmds: list[str], wait: float) -> tuple[list[dict], list[str], str | None, list[str]]:
    """Send `cmds` on an open session. Returns (replies, text lines, stopped, skipped)."""
    replies: list[dict] = []
    out: list[str] = []
    stop, skipped = None, []

    picked = False  # the batch named its own protocol (ATSP6...): ask on that one only

    def empty(x):
        return key_off_reply(x) or no_reply(x)

    def request(n):
        return ask(e, n) if picked else connect(e, n, ADAPTER_WAIT_S, send=lambda c, w: ask(e, c, w))

    for c in cmds:
        n = guard.normalize(c)
        obd = not n.startswith(("AT", "ST"))
        if obd and stop:
            skipped.append(c)
            continue
        r = request(n) if obd else e.cmd(n, wait=ADAPTER_WAIT_S)
        if n.startswith(("ATSP", "ATTP")):
            picked = n != AUTO_SEARCH
            if n.startswith("ATSP") and "OK" in r:  # saved as the adapter's default, as asked: closing leaves it alone
                e.class2 = False
        if obd and empty(r) and wait > 0:
            out.append(f"No ECU answered {c} (key off?): waited up to {wait:.0f} s for the key to come on.")
            deadline = time.monotonic() + wait  # a real deadline: each re-ask can itself take 10-30 s
            while empty(r) and time.monotonic() < deadline:
                time.sleep(max(0.0, min(KEY_OFF_POLL_S, deadline - time.monotonic())))
                if time.monotonic() >= deadline:
                    break
                r = request(n)
        if obd and key_off_reply(r):
            stop = KEY_OFF
            tried = "the protocol this batch set" if picked else tried_text(e)
            out.append(
                f"{KEY_OFF_MARK} no ECU answered {c} (adapter: {' / '.join(r)}; tried {tried}). Turn the key on "
                "(engine off is fine), then retry. If the key is on, check the adapter is seated, or unplug and "
                "replug it: its search may have missed the car."
            )
            continue
        if obd and no_reply(r):
            stop = NO_ANSWER
            out.append(
                f"{NO_ANSWER_MARK} the adapter didn't answer {c} ({' / '.join(r) or 'no reply'}, asked twice). "
                "Not a key-off reply: check the adapter is seated and powered, or unplug and replug it, then retry."
            )
            continue
        replies.append({"command": c, "reply": r})
        out.append(f"{c}: {r}")
    if stop and skipped:
        out.append(f"Skipped ({stop}): " + " ".join(skipped))
    return replies, out, stop, skipped


def _stopped(stop: str, out: list[str], skipped: list[str]) -> AdapterError:
    """The key-off or no-answer stop as an error: its line (and what was skipped) as the cause, the fix on its own."""
    mark, advice = (KEY_OFF_MARK, ". Turn the key on") if stop == KEY_OFF else (NO_ANSWER_MARK, ". Not a key-off")
    line = next(ln for ln in out if ln.startswith(mark))
    what = line[len(mark) :].split(advice, 1)[0].strip()
    cause = what[:1].upper() + what[1:] + "."
    if skipped:
        cause += f" Not sent: {' '.join(skipped)}."
    if stop == KEY_OFF:
        fix = (
            "Turn the key on (engine off is fine), then retry, or pass --wait S to keep asking. If the key is on, "
            "check the adapter is seated in the car's OBD port, or unplug and replug it: its search may have "
            "missed the car."
        )
        return AdapterError(KEY_OFF_ERROR, cause, fix)
    fix = "Check the adapter is seated in the car's OBD port and powered, or unplug and replug it, then retry."
    return AdapterError(NO_ANSWER_ERROR, cause, fix)


def _run(ns: argparse.Namespace) -> Result:
    if ns.wait < 0:
        raise UsageError("bad_wait", f"--wait {ns.wait:g} is negative.", "Pass seconds, e.g. --wait 120.")
    bad = [(c, why) for c in ns.commands if (why := guard.blocked(c))]
    if bad:  # refuse before touching the adapter
        raise _refuse(bad)
    setting, lock_path = port_setting(ns)
    with open_adapter(setting, lock_path) as e:
        replies, out, stop, skipped = send(e, ns.commands, ns.wait)
    if stop:
        said = [ln for ln in out if not ln.startswith((KEY_OFF_MARK, NO_ANSWER_MARK, "Skipped ("))]  # in the error
        if said:
            print("\n".join(said), file=sys.stderr)  # the replies before the stop are still worth seeing
        raise _stopped(stop, out, skipped)
    return Result(data={"replies": replies}, text="\n".join(out))


COMMAND = Command(
    name="raw",
    summary="Send read-only OBD requests and adapter commands; print the raw replies.",
    run=_run,
    result_keys=("replies",),
    add_arguments=_add_arguments,
    example_argv=("ATRV", "0100"),
    error_argv=("04",),
    error_exit=ExitCode.GUARD,
    description=(
        "Send each command and print its raw reply. Only read-only OBD modes (01, 02, 03, 05, 06, 07, 09, 0A) and "
        "informational AT/ST commands pass the guard; anything else (04, 22, UDS, ATSH, ATCAF0, STPX...) refuses the "
        "whole batch with exit 5 before the adapter opens. Key off: error `key_off` (exit 3), the remaining OBD "
        "requests are not sent and the fix says to turn the key on; --wait S keeps asking for up to S seconds first. "
        "A car or adapter that sends nothing: error `no_reply` (exit 3), the fix says to check the adapter."
    ),
)
