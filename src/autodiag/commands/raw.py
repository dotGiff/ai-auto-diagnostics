"""`autodiag raw`: send read-only OBD requests and adapter commands, print the raw replies.

Ported from the old repo's `obd_tool raw`. Every command passes the guard (`adapter/guard.py`) before the adapter is
opened; one refused command refuses the whole batch and nothing is sent.

Key off (UNABLE TO CONNECT): one key-off line, the remaining OBD requests skipped (AT/ST commands still run) and
`stopped` is "key off"; `--wait S` first re-asks that request every KEY_OFF_POLL_S seconds until S seconds (wall
clock) have passed for the key to come on. A reply with nothing in it (SEARCHING... only, STOPPED, empty) is read on
and asked once more (session.ask); still nothing = a no-answer line, the remaining OBD requests skipped, `stopped` is
"no answer" (not key off). Key-off detection relies on ATSP0 (auto protocol search, the session default): after an
explicit ATSP6 in the batch the adapter answers a key-off car with CAN ERROR / NO DATA, shown as replies.
"""

from __future__ import annotations

import argparse
import time

from autodiag.adapter import add_port_argument, guard, port_setting
from autodiag.adapter.session import ask, key_off_reply, no_reply, open_adapter
from autodiag.contract import Command, ExitCode, GuardRefusal, Result, UsageError

KEY_OFF = "key off"
NO_ANSWER = "no answer"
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

    def empty(x):
        return key_off_reply(x) or no_reply(x)

    for c in cmds:
        n = guard.normalize(c)
        obd = not n.startswith(("AT", "ST"))
        if obd and stop:
            skipped.append(c)
            continue
        r = ask(e, n) if obd else e.cmd(n, wait=ADAPTER_WAIT_S)
        if obd and empty(r) and wait > 0:
            out.append(f"No ECU answered {c} (key off?): waited up to {wait:.0f} s for the key to come on.")
            deadline = time.monotonic() + wait  # a real deadline: each re-ask can itself take 10-30 s
            while empty(r) and time.monotonic() < deadline:
                time.sleep(max(0.0, min(KEY_OFF_POLL_S, deadline - time.monotonic())))
                if time.monotonic() >= deadline:
                    break
                r = ask(e, n)
        if obd and key_off_reply(r):
            stop = KEY_OFF
            out.append(
                f"{KEY_OFF_MARK} no ECU answered {c} (adapter: {' / '.join(r)}). Turn the key on (engine off is "
                "fine), then retry. If the key is on, no engine computer is answering on this port."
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


def _run(ns: argparse.Namespace) -> Result:
    if ns.wait < 0:
        raise UsageError("bad_wait", f"--wait {ns.wait:g} is negative.", "Pass seconds, e.g. --wait 120.")
    bad = [(c, why) for c in ns.commands if (why := guard.blocked(c))]
    if bad:  # refuse before touching the adapter
        raise _refuse(bad)
    setting, lock_path = port_setting(ns)
    with open_adapter(setting, lock_path) as e:
        replies, out, stop, skipped = send(e, ns.commands, ns.wait)
    return Result(data={"replies": replies, "stopped": stop, "skipped": skipped}, text="\n".join(out))


COMMAND = Command(
    name="raw",
    summary="Send read-only OBD requests and adapter commands; print the raw replies.",
    run=_run,
    result_keys=("replies", "stopped", "skipped"),
    add_arguments=_add_arguments,
    example_argv=("ATRV", "0100"),
    error_argv=("04",),
    error_exit=ExitCode.GUARD,
    description=(
        "Send each command and print its raw reply. Only read-only OBD modes (01, 02, 03, 05, 06, 07, 09, 0A) and "
        "informational AT/ST commands pass the guard; anything else (04, 22, UDS, ATSH, ATCAF0, STPX...) refuses the "
        'whole batch with exit 5 before the adapter opens. Key off: `stopped` is "key off" and the remaining OBD '
        "requests are listed in `skipped`; --wait S keeps asking for up to S seconds first. An adapter that sends "
        'nothing: `stopped` is "no answer".'
    ),
)
