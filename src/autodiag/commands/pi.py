"""`autodiag pi`: set up a Raspberry Pi to start the agent at boot and log drives at key on.

    install      write and enable the systemd user units: the agent session at boot ([agent] pi_command, in tmux
                 session `autodiag`) and the key-on watcher for one vehicle (--vehicle, else [defaults] vehicle;
                 --no-drive for none). With `serve = true` under [pi] in config.toml, also `autodiag serve`, the
                 phone app's server; without it, install takes that one away. Run again any time: it rewrites the
                 units and picks up a new vehicle or setting.
    uninstall    disable and remove the units, the boot log and folders install made that are now empty
    status       units, vehicle, why the key-on watcher can't reach the adapter (if it can't), boot updates,
                 phone server, agent session, linger, power rule, last boot log line
    boot         what the agent unit runs at boot: wait for internet, upgrade if [pi] update is on, start the agent
    update       upgrade now: uv tool upgrade --no-cache ai-auto-diagnostics
    off, reboot  power off or reboot (say it first), without a password once power-setup has run
    power-setup  once, with sudo: let this user power off and reboot without a password (a polkit rule)
    power-remove undo power-setup

Linux with systemd only. Attach to the agent: tmux attach -t autodiag (leave it running: Ctrl-b, then d).
"""

from __future__ import annotations

import argparse

from autodiag import config, home, pi
from autodiag.commands._common import live_output, text_of
from autodiag.contract import Command, ExitCode, Result, UsageError, UserError
from autodiag.drive import control

ACTIONS = ("install", "uninstall", "status", "boot", "update", "off", "reboot", "power-setup", "power-remove")


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("action", choices=ACTIONS, help="what to do; `autodiag pi --help` describes each")
    parser.add_argument(
        "--vehicle",
        metavar="NAME",
        help="install: the car or listing the key-on watcher logs (default: [defaults] vehicle)",
    )
    parser.add_argument("--no-drive", action="store_true", help="install: no key-on watcher, only the agent session")


def _vehicle(ns: argparse.Namespace, h) -> str | None:
    if ns.no_drive:
        if ns.vehicle:
            raise UsageError("bad_usage", "--vehicle and --no-drive both given.", "Pass one of them, not both.")
        return None
    name = config.get("defaults.vehicle", ns.vehicle, h)
    if not name:
        raise UsageError(
            "no_vehicle",
            "No vehicle for the key-on watcher, and config.toml sets no default vehicle.",
            "Pass --vehicle NAME (or set [defaults] vehicle), or --no-drive to install the agent session only.",
        )
    return home.resolve_vehicle(h, name, listings=True).name  # `drive auto run` takes a listing too


def _stop_drives() -> list[str]:
    """`drive stop` for every car with a drive still running, so the logger closes its captures and writes its
    summary before systemd ends it. Without a data home there is no drive to stop. Returns the cars' names."""
    try:
        h = home.require_home()
    except UserError:
        return []
    stopped = []
    for folder in (home.vehicles_dir(h), home.listings_dir(h)):
        for vdir in sorted(p for p in folder.glob("*") if p.is_dir()) if folder.is_dir() else ():
            if not control.state_path(vdir).is_file():
                continue
            try:
                st = control.load(vdir)
                if not (st and any(control.running(st).values())):
                    continue
                print(f"A drive is running for {vdir.name}: stopping it first.")
                control.stop(vdir)
            except (UserError, OSError) as ex:  # the power still goes: say what was not stopped cleanly
                print(f"Couldn't stop the drive for {vdir.name} first ({getattr(ex, 'error', type(ex).__name__)}).")
                continue
            stopped.append(vdir.name)
    return stopped


def _run(ns: argparse.Namespace) -> Result:
    if ns.action != "install" and (ns.vehicle or ns.no_drive):
        raise UsageError("bad_usage", f"--vehicle and --no-drive are for install, not {ns.action}.", "Leave them off.")
    # Only these read the data home; uninstall, update and power must work after it is gone or moved.
    h = home.require_home() if ns.action in ("install", "status", "boot") else None
    if ns.action == "install":
        rep = pi.install(h, _vehicle(ns, h))
    elif ns.action == "uninstall":
        rep = pi.uninstall()
    elif ns.action == "status":
        rep = pi.status(h)
    elif ns.action == "boot":
        rep = pi.boot(h)
    elif ns.action == "update":
        rep = pi.update_now()
    elif ns.action in ("off", "reboot"):
        pi.check_systemd()  # before any drive is stopped: no systemd, no power off
        with live_output() as tee:
            stopped = _stop_drives()  # a running drive gets its clean ending before the power goes (audit C-9)
        try:
            rep = pi.power(ns.action)
        except UserError as err:  # the drives were stopped all the same: say so
            if stopped:
                err.cause = f"{err.cause} The drive was stopped first for: {', '.join(stopped)}."
                err.args = (err.cause,)
            raise
        rep.data["drives_stopped"] = stopped
        said = text_of(tee)
        rep.lines[:0] = [
            *([said] if said else []),
            *(f"Run `autodiag drive notes --vehicle {name}` after the restart for its notes." for name in stopped),
        ]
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
    error_argv=("install", "--vehicle", "no-such-car"),
    error_exit=ExitCode.DATA,
    needs_home=False,  # install, status and boot check it themselves
    description=__doc__.split("\n", 1)[1].strip(),
)
