"""`autodiag pi`: set up a Raspberry Pi to start the agent at boot and log drives at key on.

    install      write and enable the systemd user units: the agent session at boot ([agent] pi_command, in tmux
                 session `autodiag`) and the key-on watcher (--no-drive for none). The watcher takes no car: it
                 follows the adapter, and each drive is filed under the car whose VIN it read (`autodiag car file`
                 lists those that need you to say which car it was).
                 With `update = true` under [pi] in config.toml, also a service that looks for a new version once
                 after each boot, when the network connects, and installs it when no drive runs; without it, install
                 takes that one away.
                 With `serve = true` under [pi] in config.toml, also `autodiag serve`, the phone app's server;
                 without it, install takes that one away. Run again any time: it rewrites the units and picks up a
                 changed setting.
    uninstall    disable and remove the units, the boot log and folders install made that are now empty
    status       units, why the key-on watcher can't reach the adapter (if it can't), the version, updates (the last
                 look, whether it waits for the network to connect, a version that waits for a drive to end, the
                 last failure and its fix), phone server, agent session, linger, power rule, last log line
    boot         what the agent unit runs at boot: wait for internet, start the agent
    update       update now, whatever [pi] update says: download the newest version, switch to it, and restart the
                 watcher and the phone server. While a drive runs it only downloads; the next boot switches, or
                 `update` once the drive has ended
    update --check
                 only compare the installed version with the newest and give the command to update: changes nothing,
                 and works on any machine. Agents: when the user asks whether there is an update, run this and tell
                 them. Run `update` only when they ask for the update itself
    off, reboot  power off or reboot (say it first), without a password once power-setup has run
    power-setup  once, with sudo: let this user power off and reboot without a password (a polkit rule)
    power-remove undo power-setup

Linux with systemd only. Attach to the agent: tmux attach -t autodiag (leave it running: Ctrl-b, then d).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag import home, pi, pi_update
from autodiag.commands._common import live_output, text_of
from autodiag.contract import Command, ExitCode, Result, UsageError, UserError
from autodiag.drive import control, unfiled

ACTIONS = ("install", "uninstall", "status", "boot", "update", "off", "reboot", "power-setup", "power-remove")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=ACTIONS, help="what to do; `autodiag pi --help` describes each")
    parser.add_argument(
        "--vehicle",
        metavar="NAME",
        help="install: not used any more, the key-on watcher follows the adapter",
    )
    parser.add_argument("--no-drive", action="store_true", help="install: no key-on watcher, only the agent session")
    parser.add_argument(
        "--check",
        action="store_true",
        help="update: only say whether there is a newer version and how to update; changes nothing",
    )


def _stop_drive() -> list[str]:
    """`drive stop` if a drive is running, so the logger closes its captures and writes its summary before systemd ends
    it. Without a data home there is no drive to stop. Returns the name of its car, or of the drive when its car isn't
    known, if it stopped."""
    try:
        h = home.require_home()
    except UserError:
        return []
    name = "the car"
    try:
        st = control.load(h)
        if not (st and control.is_live(st)):
            return []
        car = unfiled.known(h, st["log"]) if control.car_folder(st) else None
        name = home.car_name(car) if car else name
        print(f"A drive is running for {name}: stopping it first.")
        details = control.stop(h)
        waits = bool(details.get("waiting"))
        name = Path(st["log"]).stem if waits else details.get("car") or name
    except (UserError, OSError) as ex:  # the power still goes: say what was not stopped cleanly
        print(f"Couldn't stop the drive for {name} first ({getattr(ex, 'error', type(ex).__name__)}).")
        return []
    if waits:
        if details.get("car"):  # its car is known, but a file is in the way
            print(f"Run `autodiag car file` after the restart to file the drive {name}.")
        else:
            print(f"Run `autodiag car file <name> {name}` after the restart to say which car it was.")
    elif details.get("memo"):
        run = home.command("drive", "notes", "run", details["memo"], "--log", details["log"], "--vehicle", name)
        print(f"Run `{run}` after the restart for its voice notes.")
    return [name]


def _run(ns: argparse.Namespace) -> Result:
    if ns.action != "install" and (ns.vehicle or ns.no_drive):
        raise UsageError("bad_usage", f"--vehicle and --no-drive are for install, not {ns.action}.", "Leave them off.")
    if ns.check and ns.action != "update":
        raise UsageError("bad_usage", f"--check is for update, not {ns.action}.", "Run `autodiag pi update --check`.")
    # Only these read the data home; uninstall, update and power must work after it is gone or moved.
    h = home.require_home() if ns.action in ("install", "status", "boot") else None
    if ns.action == "install":
        rep = pi.install(h, drive=not ns.no_drive)
        if ns.vehicle:
            rep.lines.append(f"--vehicle {ns.vehicle} is not used: the key-on watcher follows the adapter.")
    elif ns.action == "uninstall":
        rep = pi.uninstall()
    elif ns.action == "status":
        rep = pi.status(h)
    elif ns.action == "boot":
        rep = pi.boot(h)
    elif ns.action == "update":
        rep = pi_update.check_now() if ns.check else pi_update.update_now()
    elif ns.action in ("off", "reboot"):
        pi.check_systemd()  # before a drive is stopped: no systemd, no power off
        with live_output() as tee:
            stopped = _stop_drive()  # a running drive gets its clean ending before the power goes (audit C-9)
        try:
            rep = pi.power(ns.action)
        except UserError as err:  # the drive was stopped all the same: say so
            if stopped:
                err.cause = f"{err.cause} The drive was stopped first for: {', '.join(stopped)}."
                err.args = (err.cause,)
            raise
        rep.data["drives_stopped"] = stopped
        said = text_of(tee)
        rep.lines[:0] = [said] if said else []
    elif ns.action == "power-setup":
        rep = pi.power_setup()
    else:
        rep = pi.power_remove()
    return Result(data={"action": ns.action, "details": rep.data}, text="\n".join(rep.lines), files=rep.files)


COMMAND = Command(
    name="pi",
    summary="Set up a Raspberry Pi: agent session at boot, drive log at key on, updates, power off and reboot.",
    run=_run,
    result_keys=("action", "details"),
    add_arguments=_add_arguments,
    example_argv=("status",),
    error_argv=("status", "--no-drive"),
    error_exit=ExitCode.USAGE,
    needs_home=False,  # install, status and boot check it themselves
    description=__doc__.split("\n", 1)[1].strip(),
)
