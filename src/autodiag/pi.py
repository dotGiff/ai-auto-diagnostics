"""The Raspberry Pi side of autodiag: systemd user units, the boot session, updates and power.

`autodiag pi install` writes systemd user units from the templates in `autodiag/templates/pi/`:

- `autodiag-agent.service` runs `autodiag pi boot` once at boot: wait up to 3 minutes for internet, start the agent
  command (`[agent] pi_command`) in the tmux session `autodiag`, and say it is ready.
- `autodiag-drive.service` runs the key-on watcher for the adapter, whichever car it is in, restarting it if it stops.
- `autodiag-serve.service`, only when `[pi] serve` is on, runs `autodiag serve` for a phone app, below the drive log's
  priority. Install takes it away again when the setting is off.
- `autodiag-update.service`, only when `[pi] update` is on, waits at boot for the network to connect and then looks for
  a new version once (`autodiag.pi_wait`, `autodiag.pi_update`). Install takes it away again when the setting is off.

The first three also switch to a downloaded version before they start (`switch_line`).

`autodiag pi uninstall` disables and removes them, the boot log and any folder install made that is now empty.
`autodiag pi power-setup` (needs sudo once) lets this user power off and reboot without a password, so the agent can
do it from a phone; `power-remove` undoes it. Every file any of these writes is in `installed_paths()`.

External programs (`systemctl`, `loginctl`, `tmux`, `uv`, `sudo`, `timedatectl`) are found on PATH, so tests put fakes
there.
"""

from __future__ import annotations

import contextlib
import getpass
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from string import Template

from autodiag import __version__, config, pi_update, voice
from autodiag.contract import DataError, ExitCode, UsageError, UserError
from autodiag.drive import auto

AGENT_UNIT = "autodiag-agent.service"
DRIVE_UNIT = "autodiag-drive.service"
SERVE_UNIT = "autodiag-serve.service"
UPDATE_UNIT = "autodiag-update.service"
UNITS = (AGENT_UNIT, DRIVE_UNIT, SERVE_UNIT, UPDATE_UNIT)
OLD_TIMER = "autodiag-update.timer"  # 0.8.0 started the update service with it; install and uninstall take it away
SESSION = "autodiag"  # the tmux session the agent runs in: `tmux attach -t autodiag`
PACKAGE = "ai-auto-diagnostics"
POLKIT_RULE = Path("/etc/polkit-1/rules.d/50-autodiag-power.rules")
WANTS = "default.target.wants"
TIMER_WANTS = "timers.target.wants"
CGROUP = Path("/proc/self/cgroup")

ONLINE_HOST = "pypi.org"  # any lookup that works means internet; an update needs this one anyway
ONLINE_WAIT = 180.0  # seconds boot waits for internet (no battery clock, maybe no hotspot yet)
ONLINE_TRY = 5.0  # one lookup's limit, so a hanging DNS can't stretch the wait
ONLINE_PAUSE = 2.0
CLOCK_WAIT = 90.0  # seconds boot waits, once online, for the clock to sync: an agent started on a stale clock can
# have its login rejected (Claude Code's remote control said "Claude.ai login was rejected", 2026-12-20)
CLOCK_PAUSE = 2.0
SERVICE_SETTLE = 5.0  # seconds install waits before it checks that the services it started still run
RECENT = 300  # a service started again after a crash this many seconds ago or less is in trouble, not fine again
SETTLE = 5.0  # seconds after the session starts before saying "ready" (remote control connects)

ENABLE = ("enable", "restart")
STOPPED = ("inactive", "failed")
WATCH_WHY = f"journalctl --user -u {DRIVE_UNIT} -n 20"
SERVE_WHY = f"journalctl --user -u {SERVE_UNIT} -n 20"
NOT_SYSTEMD_FIX = "Run `autodiag pi` on the Pi (Raspberry Pi OS, or any Linux with systemd user services)."


# --- where things go ---------------------------------------------------------------------------------------------
def _xdg(var: str, default: str) -> Path:
    raw = os.environ.get(var, "").strip()
    return Path(raw) if raw and Path(raw).is_absolute() else Path.home() / default


def unit_dir() -> Path:
    """systemd's per-user unit folder: `$XDG_CONFIG_HOME/systemd/user`, by default `~/.config/systemd/user`."""
    return _xdg("XDG_CONFIG_HOME", ".config") / "systemd" / "user"


def cache_dir() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache") / "autodiag"


def _cache_setting() -> str | None:
    """XDG_CACHE_HOME, when it is set: the services need it too, to use the same folder as the user's shell."""
    return str(cache_dir().parent) if os.environ.get("XDG_CACHE_HOME", "").strip() else None


def log_path() -> Path:
    """The boot log: one line per boot step (online or not, the session) and per update."""
    return cache_dir() / "pi-boot.log"


def installed_paths() -> list[str]:
    """Every path install, boot and power-setup can create, for the owner's install-then-uninstall check."""
    units = unit_dir()
    return [
        str(units / AGENT_UNIT),
        str(units / DRIVE_UNIT),
        f"{units / SERVE_UNIT} ([pi] serve = true only)",
        f"{units / UPDATE_UNIT} ([pi] update = true only)",
        f"{units / WANTS / AGENT_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS / DRIVE_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS / SERVE_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS / UPDATE_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS}/, {units}/, {units.parent}/, {units.parent.parent}/ (each if new)",
        str(log_path()),
        f"{pi_update.folder()}/ (updates: the version downloaded, uv's downloads, what the last look found)",
        f"{cache_dir()}/, {cache_dir().parent}/ (each if new)",
        f"{POLKIT_RULE} (power-setup only, with sudo)",
    ]


# --- running programs --------------------------------------------------------------------------------------------
def _path_env() -> dict[str, str]:
    """The environment with ~/.local/bin first on PATH: systemd user services start without it, and `uv tool
    install` puts autodiag, uv and most agents there."""
    env = dict(os.environ)
    local = str(Path.home() / ".local" / "bin")
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    if local not in parts:
        parts.insert(0, local)
    env["PATH"] = os.pathsep.join(parts)
    return env


def which(exe: str) -> str | None:
    return shutil.which(exe, path=_path_env()["PATH"])


def _run(argv: list[str], timeout: float = 30, env: dict[str, str] | None = None, **kw):
    """Run argv, never raising for a non-zero exit. One that can't run or a timeout reads as exit 127 or 124. env:
    added to this process's own."""
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env={**_path_env(), **(env or {})},
            stdin=subprocess.DEVNULL,
            **kw,
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: not found")
    except OSError as exc:  # a file cut short by a power cut, or not executable
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: {exc.strerror or exc}")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{argv[0]}: timed out after {timeout:g} s")


def _systemctl(*args: str, timeout: float = 30) -> subprocess.CompletedProcess[str]:
    exe = which("systemctl")
    if exe is None:
        return subprocess.CompletedProcess(["systemctl"], 127, "", "systemctl: not found")
    return _run([exe, "--user", *args], timeout=timeout)


def _need(exe: str, fix: str) -> str:
    found = which(exe)
    if found is None:
        raise UsageError("not_found", f"`{exe}` was not found on PATH.", fix)
    return found


def _first_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if ln.strip()), "")


def linger() -> str:
    """`yes` when this user's services start at boot without a login, `no`, or `unknown`."""
    exe = which("loginctl")
    if exe is None:
        return "unknown"
    r = _run([exe, "show-user", getpass.getuser(), "-p", "Linger", "--value"])
    return _first_line(r.stdout) if r.returncode == 0 and _first_line(r.stdout) else "unknown"


def linger_step() -> str:
    return f"sudo loginctl enable-linger {getpass.getuser()}"


# --- unit files --------------------------------------------------------------------------------------------------
def _systemd_word(value: str) -> str:
    """One value for an Exec line: `%` and `$` escaped (systemd expands them), quoted if it has a space."""
    value = value.replace("%", "%%").replace("$", "$$")
    if re.search(r"[\s\"'\\]", value):
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def _env_value(value: str) -> str:
    """A value inside `Environment="NAME=..."`."""
    return value.replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')


def autodiag_exec() -> str:
    """How a unit runs autodiag: the `autodiag` on PATH (~/.local/bin after `uv tool install`), else this Python. Not
    another autodiag that is on PATH while this one runs from a virtual environment that isn't activated."""
    found, own = which("autodiag"), Path(sys.prefix) / "bin" / "autodiag"
    if own.exists() and not (found and Path(found).resolve() == own.resolve()):
        found = str(own)
    if found:
        return _systemd_word(found)
    return f"{_systemd_word(sys.executable)} -m autodiag"


def python_exec() -> str:
    """The Python this autodiag runs on, by the same name whichever way it was started (the `autodiag` script or
    `python -m`), so a unit rendered twice is the same."""
    own = Path(sys.prefix) / "bin" / "python"
    return str(own) if own.exists() else sys.executable


def switch_line() -> str:
    """The line that switches to a downloaded version before a service starts. It runs the downloaded version, not the
    installed one, so it still works when a power cut left the installed one in pieces. The leading `-` and the time
    limit: whatever happens there, the service starts."""
    script = f'test ! -e "$1" || exec timeout -k 10 {pi_update.PRE_LIMIT} "$2" -P -m autodiag.pi_update switch'
    ready, python = str(pi_update.ready_path()), str(pi_update.stage_env() / "bin" / "python")
    return f"ExecStartPre=-/bin/sh -c '{script.replace('$', '$$')}' sh {_systemd_word(ready)} {_systemd_word(python)}"


def render_unit(name: str, *, home: Path) -> str:
    template = resources.files("autodiag").joinpath("templates", "pi", name).read_text(encoding="utf-8")
    tmux = which("tmux") or "/usr/bin/tmux"
    checks = (
        ("data home", str(home)),
        ("autodiag", which("autodiag") or sys.executable),
        ("tmux", tmux),
        ("Python", python_exec()),
        ("cache", str(cache_dir())),
    )
    for what, value in checks:
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            # a newline would start a new line in the unit file: another setting, or another command
            raise UsageError(
                "bad_path",
                f"The {what} path {value!r} has a control character (such as a line break) in it.",
                f"Move or rename it to a path without one{' (or set AUTODIAG_HOME)' if what == 'data home' else ''}, "
                "then run `autodiag pi install` again.",
            )
    values = {
        "autodiag": autodiag_exec(),
        "home": _env_value(str(home)),
        "cache": f'\nEnvironment="XDG_CACHE_HOME={_env_value(cache)}"' if (cache := _cache_setting()) else "",
        "tmux": _systemd_word(tmux),
        "python": _systemd_word(python_exec()),
        "switch": switch_line(),
    }
    return Template(template).substitute(values)


@dataclass
class Report:
    data: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


def check_systemd() -> None:
    if which("systemctl") is None:
        raise UsageError("no_systemd", "`systemctl` was not found: this machine has no systemd.", NOT_SYSTEMD_FIX)


def _forget_failure(name: str) -> None:
    """systemd lists a failed service as failed even after its file is gone. No matter if it hadn't failed."""
    _systemctl("reset-failed", name)


def _write_unit(path: Path, text: str) -> None:
    """Whole or not at all: a power cut never leaves half a unit file."""
    tmp = _unit_tmp(path)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _link_unit(name: str) -> None:
    """The link `systemctl enable` makes, before a new unit's file is there: a power cut between the two never leaves
    one that looks like the user disabled it."""
    link = unit_dir() / WANTS / name
    if not link.is_symlink():
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(unit_dir() / name)


def _old_timer() -> list[Path]:
    """What is there of 0.8.0's timer: its file and its link."""
    return [p for p in (unit_dir() / OLD_TIMER, unit_dir() / TIMER_WANTS / OLD_TIMER) if p.is_symlink() or p.exists()]


def _remove_old_timer() -> None:
    """Stopped but not disabled, the file first: a power cut on the way never leaves one that looks like the user
    disabled it."""
    if there := _old_timer():
        _systemctl("stop", OLD_TIMER)
        for path in there:
            path.unlink()
        _prune(unit_dir() / TIMER_WANTS, unit_dir().parent.parent)


def _in_update_service() -> bool:
    """Whether this process belongs to the update service, which would end it when that is stopped."""
    try:
        return f"/{UPDATE_UNIT}" in CGROUP.read_text(encoding="utf-8")
    except OSError:
        return False


def _unit_tmp(path: Path) -> Path:
    return path.with_name(f".{path.name}.tmp")


def _read_unit(name: str) -> str | None:
    try:
        return (unit_dir() / name).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def installed_home() -> Path | None:
    """The data home written into the installed services, or None. An update by hand keeps it, whatever
    AUTODIAG_HOME is in that shell."""
    for name in (AGENT_UNIT, DRIVE_UNIT):
        found = re.search(r'^Environment="AUTODIAG_HOME=(.*)"$', _read_unit(name) or "", re.M)
        if found:
            return Path(re.sub(r'%%|\\([\\"])', lambda m: m[1] or "%", found[1]))
    return None


def units_differ(home: Path) -> bool:
    """Whether an installed unit isn't what this version writes, `[pi] update` is on and its service isn't there, or an
    older version's timer is: `pi install` hasn't run since this version came."""
    texts = {u: _read_unit(u) for u in UNITS}
    if texts[AGENT_UNIT] is None:
        return False  # not installed: nothing to bring up to date
    if _old_timer() or (update_setting(home)[0] and texts[UPDATE_UNIT] is None):
        return True
    return any(text is not None and text != render_unit(u, home=home) for u, text in texts.items())


def install(home: Path, drive: bool = True, restart: bool = False, off: Collection[str] = ()) -> Report:
    """Write and enable the units. `drive`: the key-on watcher's too; False installs none and takes away one an earlier
    install wrote. `[pi] serve` decides the phone server's unit the same way, and `[pi] update` the update service's; a
    value that can't be read leaves them as they are. `restart`: the watcher too, even with its unit unchanged (an
    update: it runs the old version until then). off: units the user disabled, which stay so; one that runs all the
    same is restarted."""
    check_systemd()
    _need("tmux", "Install it: sudo apt install tmux")
    units = unit_dir()
    wanted = {AGENT_UNIT: render_unit(AGENT_UNIT, home=home)}
    if drive:
        wanted[DRIVE_UNIT] = render_unit(DRIVE_UNIT, home=home)
    serve, bad_serve = serve_setting(home)
    if serve:
        wanted[SERVE_UNIT] = render_unit(SERVE_UNIT, home=home)
    update, bad_update = update_setting(home)
    if update:
        wanted[UPDATE_UNIT] = render_unit(UPDATE_UNIT, home=home)
    from_timer = update and (units / OLD_TIMER).exists()
    if from_timer and UPDATE_UNIT in disabled_units():  # the command that 0.8.0 gives for pipx relies on this
        off = {*off, UPDATE_UNIT}
    rep = Report()
    units.mkdir(parents=True, exist_ok=True)
    for name, text in wanted.items():
        path = units / name
        if _read_unit(name) is None:
            _link_unit(name)
        if _read_unit(name) != text:
            _write_unit(path, text)
            rep.files.append(str(path))
    removed = {}  # path: why
    for name, gone, what, why in (
        (DRIVE_UNIT, not drive, "the watcher", "--no-drive"),
        (SERVE_UNIT, serve is False, "the phone server", "[pi] serve is off"),
        (UPDATE_UNIT, update is False, "the update service", "[pi] update is off"),
    ):
        if gone and (units / name).exists():
            # (a switch under way ends first; and an update that runs this itself ends by itself)
            with pi_update.no_switch("Install goes on") if name == UPDATE_UNIT else contextlib.nullcontext():
                now = [] if name == UPDATE_UNIT and _in_update_service() else ["--now"]
                if _systemctl("disable", *now, name).returncode != 0:
                    rep.lines.append(f"Could not stop {what}; stop it by hand: systemctl --user stop {name}")
            if name in (SERVE_UNIT, UPDATE_UNIT):
                _forget_failure(name)
            if name == UPDATE_UNIT:
                # else it would still be switched to at the next boot
                pi_update.forget_download(cache=True, said="updates were turned off")
            (units / name).unlink()
            removed[str(units / name)] = why
    if from_timer and UPDATE_UNIT not in off:
        # only once the new file is on the card: 0.8.0's comes after services that come after default.target, so at a
        # boot with that one linked there systemd would leave some of them out
        os.sync()
        _link_unit(UPDATE_UNIT)
    if update is not None:
        _remove_old_timer()
    steps = [("daemon-reload",), *([] if AGENT_UNIT in off else [("enable", AGENT_UNIT)])]
    if drive:
        # the watcher starts now; a rewritten unit needs a restart, an unchanged one only a start. One that waits for
        # its next try after a crash: a restart too, else that try counts as one more crash
        waits = _show(DRIVE_UNIT).get("SubState", "").startswith("auto-restart")
        changed = restart or waits or str(units / DRIVE_UNIT) in rep.files
        if DRIVE_UNIT in off:
            steps += [("try-restart", DRIVE_UNIT)]
        else:
            steps += [("enable", DRIVE_UNIT), ("restart" if changed else "start", DRIVE_UNIT)]
    for step in steps:
        if step[0] in ("start", "restart", "try-restart"):
            _forget_failure(step[1])  # crashes from before this don't count
        r = _systemctl(*step, timeout=pi_update.RESTART_LIMIT)  # a start may switch to a new version first
        if r.returncode != 0:
            raise UserError(
                "systemctl_failed",
                f"`systemctl --user {' '.join(step)}` failed: {_first_line(r.stderr) or f'exit {r.returncode}'}.",
                "Check `systemctl --user status` works for this user (log in on the Pi, not with sudo), then run "
                "`autodiag pi install` again.",
                exit_code=ExitCode.USAGE,
            )
    problem = f"can't read [pi] serve: {bad_serve}" if bad_serve else None
    if serve:
        # Last, and its trouble is only told, so it never holds up the drive log. Always a restart: it has nothing to
        # lose, and it reads [serve] port only when it starts.
        for step in [("try-restart", SERVE_UNIT)] if SERVE_UNIT in off else [(s, SERVE_UNIT) for s in ENABLE]:
            if step[0] != "enable":
                _forget_failure(SERVE_UNIT)
            r = _systemctl(*step, timeout=pi_update.RESTART_LIMIT)
            if r.returncode != 0:
                why = _first_line(r.stderr) or f"exit {r.returncode}"
                problem = f"`systemctl --user {' '.join(step)}` failed: {why}"
                break
    update_problem = f"can't read [pi] update: {bad_update}" if bad_update else None
    if update and UPDATE_UNIT not in off:  # its trouble is only told too
        r = _systemctl("enable", UPDATE_UNIT)  # not started: this boot had its look, or the user can ask for one
        if r.returncode != 0:
            why = _first_line(r.stderr) or f"exit {r.returncode}"
            update_problem = f"`systemctl --user enable {UPDATE_UNIT}` failed: {why}"
    watcher = watcher_problem = server = None
    if drive or serve:
        # a watcher that can't run (bad usage, no data home) exits within a second or two
        time.sleep(SERVICE_SETTLE)
    if drive:
        watcher = _first_line(_systemctl("is-active", DRIVE_UNIT).stdout) or "unknown"
        watcher_problem = None if DRIVE_UNIT in off and watcher in STOPPED else service_trouble(DRIVE_UNIT)
    if serve:
        server = _first_line(_systemctl("is-active", SERVE_UNIT).stdout) or "unknown"
        if problem is None and not (SERVE_UNIT in off and server in STOPPED):
            problem = service_trouble(SERVE_UNIT)
    lingers = linger()
    rep.data = {
        "watcher": watcher,
        "watcher_problem": watcher_problem,
        "phone_server": server,
        "phone_server_problem": problem,
        "updates": update,
        "updates_problem": update_problem,
        "units": list(wanted),
        "removed": list(removed),
        "linger": lingers,
        "next_steps": [] if lingers == "yes" else [linger_step()],
        "installed_paths": installed_paths(),
    }
    pi_update.services_set_up()
    rep.lines.append(f"Installed {AGENT_UNIT}: the agent starts in tmux session '{SESSION}' at the next boot.")
    rep.lines.append(f"  start it now: systemctl --user start {AGENT_UNIT}")
    if drive:
        how = "Installed" if watcher_problem or DRIVE_UNIT in off else "Installed and started"
        rep.lines.append(f"{how} {DRIVE_UNIT}: the drive log starts at key on.")
        if watcher_problem:
            rep.lines.append(f"  but {watcher_problem}; see why: {WATCH_WHY}")
    else:
        rep.lines.append("No key-on watcher (--no-drive).")
    if serve:
        rep.lines.append(f"Installed {SERVE_UNIT}: it answers a phone app's requests for live gauges.")
        if problem:
            rep.lines.append(f"  but {problem}; see why: {SERVE_WHY}")
    elif problem:
        rep.lines.append(f"Phone server left as it is: {problem}")
    if update:
        rep.lines.append(f"Installed {UPDATE_UNIT}: it looks for a new version once after each boot, when the Pi is")
        rep.lines.append("  connected to a network.")
        rep.lines.append("  look now: autodiag pi update --check")
        if update_problem:
            rep.lines.append(f"  but {update_problem}; see why: journalctl --user -u {UPDATE_UNIT} -n 20")
    rep.lines += [f"{u} is disabled and stays off." for u in wanted if u in off]
    if not update and update_problem:
        rep.lines.append(f"Updates left as they are: {update_problem}")
    rep.lines += [f"Removed {p} ({why})." for p, why in removed.items()]
    if lingers != "yes":
        rep.lines += ["", "One more step (needs your password): let your services start at boot without a login:"]
        rep.lines.append(f"  {linger_step()}")
    rep.lines.append("Check it: autodiag pi status")
    return rep


def _prune(path: Path, root: Path) -> list[str]:
    """Remove `path` and then each parent, while they are empty folders, stopping at HOME, or at `root` (an
    `$XDG_*_HOME` outside HOME, or a link inside HOME to a folder outside it: the user's own). Returns what went."""
    # ".." is folded away first and the real paths are compared too, so a link or an XDG value like
    # `~/../elsewhere` can never take pruning above HOME or the XDG root. A link is never removed (rmdir can't).
    home, root, path = (Path(os.path.normpath(p)) for p in (Path.home(), root, path))
    real_home, real_root = home.resolve(), root.resolve()

    def under(p: Path, top: Path) -> bool:
        return p == top or top in p.parents

    stop = home if under(root, home) and under(real_root, real_home) else root
    real_stop = stop.resolve()

    def inside(p: Path) -> bool:
        return stop in p.parents and real_stop in p.resolve().parents

    gone = []
    while path.is_dir() and not path.is_symlink() and inside(path):
        try:
            path.rmdir()
        except OSError:
            break
        gone.append(f"{path}/")
        path = path.parent
    return gone


def uninstall() -> Report:
    with pi_update.no_switch("Uninstall goes on"):
        return _uninstall()


def _uninstall() -> Report:
    check_systemd()
    units = unit_dir()
    rep = Report()
    present = [u for u in (*UNITS, OLD_TIMER) if (units / u).exists()]
    # The agent session may be the one running this (from the phone): stopping the agent unit kills it. So the
    # watcher and the phone server go first, then every file, and the agent is stopped last, without waiting for it.
    failed = []

    def step(*args: str) -> None:
        r = _systemctl(*args)
        # "not loaded" on the last stop means nothing was running: after disable, reload and file removal systemd
        # unloads an inactive unit
        if r.returncode != 0 and not (args[0] == "stop" and "not loaded" in r.stderr):
            failed.append(f"systemctl --user {' '.join(args)}: {_first_line(r.stderr) or f'exit {r.returncode}'}")

    # Asked before anything changes. An inactive or failed agent is not stopped at the end: nothing is running, and
    # after disable, reload and file removal systemd unloads an inactive unit, so the stop would fail "not loaded".
    # Any other answer, or none, still stops it.
    stop_agent = AGENT_UNIT in present and _first_line(_systemctl("is-active", AGENT_UNIT).stdout) not in (
        "inactive",
        "failed",
    )
    if OLD_TIMER in present:
        step("disable", "--now", OLD_TIMER)
    if UPDATE_UNIT in present:
        step("disable", "--now", UPDATE_UNIT)  # before the watcher goes: an update under way would start it again
        _forget_failure(UPDATE_UNIT)
    if DRIVE_UNIT in present:
        step("disable", "--now", DRIVE_UNIT)
    if SERVE_UNIT in present:
        step("disable", "--now", SERVE_UNIT)
        _forget_failure(SERVE_UNIT)
    if AGENT_UNIT in present:
        step("disable", AGENT_UNIT)
    if present:
        # Reload while the agent unit file is still there, so systemd keeps its ExecStop (tmux kill-session) for
        # the stop at the end; after the files go there is no second reload.
        step("daemon-reload")
    removed = []
    for u in (*UNITS, OLD_TIMER):
        for path in (units / WANTS / u, units / TIMER_WANTS / u, units / u, _unit_tmp(units / u)):
            if path.is_symlink() or path.exists():
                path.unlink()
                removed.append(str(path))
    if log_path().exists():
        log_path().unlink()
        removed.append(str(log_path()))
    if pi_update.folder().is_dir():
        shutil.rmtree(pi_update.folder(), ignore_errors=True)
        removed.append(f"{pi_update.folder()}/")
    # from the deepest folder down: the wants folders may never have been made (enable failed at install)
    config_root, cache_root = units.parent.parent, cache_dir().parent
    for start in (units / WANTS, units / TIMER_WANTS, units):
        removed += _prune(start, config_root)
    removed += _prune(cache_dir(), cache_root)
    rule = power_rule_state()
    rep.data = {"units": present, "removed": removed, "power_rule": rule, "systemctl_failed": failed}
    rep.lines.append("Removed: " + (", ".join(removed) if removed else "nothing (not installed)") + ".")
    if DRIVE_UNIT in present:
        rep.lines.append("A drive the watcher started keeps logging until you stop it.")
    rep.lines.append(f"Linger left as it is; undo it with: sudo loginctl disable-linger {getpass.getuser()}")
    if rule is not False:
        rep.lines.append(f"The power rule {POLKIT_RULE} may still be there; remove it: autodiag pi power-remove")
    if stop_agent:
        step("stop", "--no-block", AGENT_UNIT)  # last: this may end the session running uninstall
    if failed:
        rep.lines += [f"Failed: {f}" for f in failed]
        installed = [u for u in (UPDATE_UNIT, DRIVE_UNIT, SERVE_UNIT, AGENT_UNIT) if u in present]
        what = (
            "the services may still run until a reboot; stop them"
            if len(installed) > 1
            else "the service may still run until a reboot; stop it"
        )
        rep.lines.append(f"The files are gone, but {what} by hand: systemctl --user stop {' '.join(installed)}")
    return rep


def power_rule_state() -> bool | None:
    """Whether the power rule is there; None when this user can't look (rules.d is often root-only)."""
    # os.stat, not Path.exists: on Python 3.14 exists() turns "permission denied" into False
    try:
        os.stat(POLKIT_RULE)
    except FileNotFoundError:
        return False
    except OSError:
        return None
    return True


def _unit_state(name: str) -> dict:
    installed = (unit_dir() / name).exists()
    enabled = active = "unknown"
    if which("systemctl") is not None:
        enabled = _first_line(_systemctl("is-enabled", name).stdout) or ("disabled" if installed else "not-found")
        active = _first_line(_systemctl("is-active", name).stdout) or "inactive"
    return {"installed": installed, "enabled": enabled, "active": active}


def disabled_units() -> list[str]:
    """Installed ones that the user disabled. While 0.8.0's timer is there, that one says it for the update service."""
    timer = (unit_dir() / OLD_TIMER).exists()
    return [u for u in UNITS if _unit_state(OLD_TIMER if timer and u == UPDATE_UNIT else u)["enabled"] == "disabled"]


def _show(name: str) -> dict[str, str]:
    said = _systemctl("show", name, "-p", "ActiveState,SubState,NRestarts,ActiveEnterTimestampMonotonic").stdout
    return dict(ln.partition("=")[::2] for ln in said.splitlines())


def service_trouble(name: str) -> str | None:
    """Why the watcher or the phone server isn't fine right now, or None. One that stops is started again by systemd
    after 10 seconds, so between two crashes it can look up, or about to be: the count of those starts shows it."""
    got = _show(name)
    active, sub = got.get("ActiveState", ""), got.get("SubState", "")
    n, since = (
        int(v) if v.isdigit() else 0 for v in (got.get("NRestarts", ""), got.get("ActiveEnterTimestampMonotonic", ""))
    )
    times = f" (started again {n} {'time' if n == 1 else 'times'} so far)" if n else ""
    if active == "activating" and sub.startswith("auto-restart"):
        return f"it stopped by itself and starts again in a few seconds{times}"
    if active == "activating" and n:
        return f"it stopped by itself and is being started again{times}"
    if active == "active" and n and (up := time.monotonic() - since / 1e6) < RECENT:
        return f"it stopped by itself and was started again {max(up, 0):.0f} seconds ago{times}"
    return f"it isn't running ({active})" if active in ("failed", "inactive") else None


def session_running() -> bool:
    exe = which("tmux")
    return exe is not None and _run([exe, "has-session", "-t", SESSION]).returncode == 0


def last_log_line() -> str | None:
    try:
        lines = log_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    return lines[-1] if lines else None


def _on_off(key: str, home: Path | None) -> tuple[bool | None, str | None]:
    """(the setting, None), or (None, why it can't be read)."""
    try:
        return bool(config.get(key, None, home)), None
    except UserError as exc:
        return None, f"{exc.cause} {exc.fix}"


def update_setting(home: Path | None) -> tuple[bool | None, str | None]:
    return _on_off("pi.update", home)


def serve_setting(home: Path | None) -> tuple[bool | None, str | None]:
    return _on_off("pi.serve", home)


def _trouble_now(name: str, units: dict[str, dict]) -> str | None:
    """service_trouble, but none for one that isn't installed, or that the user turned off."""
    s = units[name]
    if not s["installed"] or (s["enabled"] == "disabled" and s["active"] in STOPPED):
        return None
    return service_trouble(name)


def services_in_trouble() -> bool:
    return any(_trouble_now(u, {u: _unit_state(u)}) for u in (DRIVE_UNIT, SERVE_UNIT))


def status(home: Path) -> Report:
    units = {u: _unit_state(u) for u in UNITS}
    problem = auto.adapter_problem(home) if units[DRIVE_UNIT]["active"] == "active" else None
    update, bad = update_setting(home)
    serve, bad_serve = serve_setting(home)
    rep = Report()
    rep.data = {
        "systemd": which("systemctl") is not None,
        "units": units,
        "adapter_problem": problem,
        "watcher_problem": (watcher_problem := _trouble_now(DRIVE_UNIT, units)),
        "update": update,
        "updates": (updates := pi_update.told()),
        "updates_wait_for_network": (
            waits := units[UPDATE_UNIT]["active"] == "active" and not _old_timer() and not pi_update._running()
        ),
        "disk_full": (full := pi_update.disk_full()),
        "serve": serve,
        "phone_server_problem": (server_problem := _trouble_now(SERVE_UNIT, units)),
        "agent_command": _agent_command_or_none(home),
        "session": session_running(),
        "linger": linger(),
        "power_rule": power_rule_state(),
        "last_boot": last_log_line(),
    }
    if not rep.data["systemd"]:
        rep.lines.append("systemd: not found on this machine (`autodiag pi` is for the Pi)")
    rep.lines.append(f"autodiag: {__version__}")
    for u, s in units.items():
        word = s["enabled"] if s["installed"] else "not installed"
        once = (
            " (it runs once after each boot)"
            if u == UPDATE_UNIT and (word, s["active"]) == ("enabled", "inactive")
            else ""
        )
        rep.lines.append(f"{u}: {word}, {s['active']}{once}")
        if u == DRIVE_UNIT and watcher_problem:
            rep.lines.append(f"  {watcher_problem}; see why: {WATCH_WHY}")
    if problem:
        rep.lines.append(f"key-on watcher: {auto.problem_text(problem)}")
    rep.lines.append(
        "updates: "
        + ("on" if update else "off" if update is False else f"unreadable ({bad})")
        + " (change: `update = true` or `false` under [pi] in config.toml, then autodiag pi install)"
    )
    if update is not None and (update != units[UPDATE_UNIT]["installed"] or _old_timer()):
        rep.lines.append("  not applied yet: autodiag pi install")
    if waits and pi_update.CLOCK in (updates["result"] or "") and clock_synced() is False:
        rep.lines.append("  waiting for the Pi's clock to be set, then it looks for a new version")
    elif waits:
        rep.lines.append("  waiting for the next network connection, then it looks for a new version")
    elif units[UPDATE_UNIT]["active"] == "active":
        rep.lines.append("  looking for a new version now")
    if full:  # said now, and instead of the last look and failure: no newer ones could be kept
        rep.lines.append(f"  {pi_update.FULL_NOW}")
    elif updates["looked"]:
        rep.lines.append(f"  last look: {updates['looked']}: {updates['result']}")
    if updates["waiting"]:
        w = updates["waiting"]
        why = f"; {w['why']}" if w["why"] else "."
        rep.lines.append(f"  waiting: {w['version']} is downloaded{why} {w['next']}")
    if updates["failed"] and not full:
        rep.lines.append(f"  last failure: {updates['failed']['why']} Fix: {updates['failed']['fix']}")
    rep.lines.append(
        "phone server: "
        + ("on" if serve else "off" if serve is False else f"unreadable ({bad_serve})")
        + " (change: `serve = true` or `false` under [pi] in config.toml, then autodiag pi install)"
    )
    server = units[SERVE_UNIT]
    if serve is not None and serve != server["installed"]:
        rep.lines.append("  not applied yet: autodiag pi install")
    if server_problem:
        rep.lines.append(f"  {server_problem}; see why: {SERVE_WHY}")
    rep.lines.append(f"agent: {rep.data['agent_command'] or 'unreadable [agent] pi_command'}")
    rep.lines.append(f"tmux '{SESSION}': {'running' if rep.data['session'] else 'not running'}")
    rep.lines.append(f"linger: {rep.data['linger']}")
    rule = {True: "yes", False: "no (autodiag pi power-setup)", None: "unknown (only root can look)"}
    rep.lines.append(f"password-free power: {rule[rep.data['power_rule']]}")
    rep.lines.append(f"last log line: {rep.data['last_boot'] or 'none'}")
    return rep


# --- boot ----------------------------------------------------------------------------------------------------------
def clock_synced() -> bool | None:
    """True once NTP has set the clock, False before, None when timedatectl isn't there to ask."""
    exe = which("timedatectl")
    if exe is None:
        return None
    said = _first_line(_run([exe, "show", "-p", "NTPSynchronized", "--value"], timeout=5).stdout)
    return {"yes": True, "no": False}.get(said)


def _stamp() -> str:
    """Now, marked when NTP hasn't synced yet: with no battery clock the Pi starts at the last saved time."""
    s = time.strftime("%Y-%m-%d %H:%M:%S")
    if clock_synced() is False:
        s += " (clock not synced)"
    return s


def wait_clock() -> bool | None:
    """Wait up to CLOCK_WAIT for the clock to sync. True synced, False not in time, None can't tell (no timedatectl,
    or an answer that is neither yes nor no): never waits then."""
    end = time.monotonic() + CLOCK_WAIT
    while True:
        synced = clock_synced()
        if synced is not False:
            return synced
        if time.monotonic() + CLOCK_PAUSE >= end:
            return False
        time.sleep(CLOCK_PAUSE)


def log(line: str) -> str:
    """Add a stamped line to the boot log and return it. A full disk doesn't stop what it is about."""
    out = f"{_stamp()} {line}"
    path = log_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(out + "\n")
    return out


def online(host: str = ONLINE_HOST, limit: float = ONLINE_TRY) -> bool:
    """One name lookup, cut off after `limit` seconds. A daemon thread, so a hung lookup never holds up exit."""
    found = threading.Event()

    def lookup() -> None:
        with contextlib.suppress(OSError, UnicodeError):
            socket.getaddrinfo(host, 443)
            found.set()

    threading.Thread(target=lookup, daemon=True).start()
    return found.wait(limit)


def wait_online() -> bool:
    end = time.monotonic() + ONLINE_WAIT
    while True:
        if online():
            return True
        if time.monotonic() + ONLINE_PAUSE >= end:
            return False
        time.sleep(ONLINE_PAUSE)


def agent_command(home: Path | None) -> str:
    cmd = config.get("agent.pi_command", None, home)
    try:
        argv = shlex.split(cmd)
    except ValueError as exc:
        raise UsageError(
            "bad_setting", f"[agent] pi_command {cmd!r} can't be split into words: {exc}.", "Fix its quotes."
        ) from exc
    if not argv:
        raise UsageError(
            "bad_setting", "[agent] pi_command is empty.", "Set it, e.g. `claude --remote-control autodiag`."
        )
    return cmd


def _agent_command_or_none(home: Path) -> str | None:
    try:
        return agent_command(home)
    except UserError:
        return None


def say(text: str) -> None:
    """Speak (when voice is on and a speaker is there); the printed copy goes to stderr, never stdout."""
    with contextlib.redirect_stdout(sys.stderr), contextlib.suppress(Exception):
        voice.speak(text, wait=True)


def boot(home: Path) -> Report:
    """What `autodiag-agent.service` runs at boot. Starts the agent whatever an update does. A failure to start
    it is logged and said out loud before it is raised: nobody is watching the screen."""
    try:
        return _boot(home)
    except UserError as exc:
        log(f"FAILED: {exc.cause} Fix: {exc.fix}")
        say("autodiag failed to start. See autodiag pi status.")
        raise


def _boot(home: Path) -> Report:
    rep = Report()
    tmux = _need("tmux", "Install it: sudo apt install tmux")
    upgraded = pi_update.after_boot()  # before anything can end this early: the services may need it
    if session_running():
        rep.data = {
            "started": False,
            "online": None,
            "clock_synced": None,
            "update": None,
            "upgraded": upgraded,
            "session": SESSION,
        }
        rep.lines.append(f"tmux session '{SESSION}' already running")
        return rep
    is_online = wait_online()
    rep.lines.append(log("online" if is_online else f"no internet after {ONLINE_WAIT:g} s; starting anyway"))
    clock: bool | None = None
    if is_online:  # offline, the clock can't sync: no point waiting
        clock = wait_clock()
        if clock is True:
            rep.lines.append(log("clock synced"))
        elif clock is False:
            rep.lines.append(
                log(
                    f"clock not synced after {CLOCK_WAIT:g} s; starting anyway. If remote control says its login"
                    f" was rejected, once the clock syncs: systemctl --user restart {AGENT_UNIT}"
                )
            )
    update, bad = update_setting(home)
    if bad:
        rep.lines.append(log(f"no updates: can't read [pi] update: {bad}"))
    elif not update:
        rep.lines.append(log("updates are off; update now: autodiag pi update"))
    cmd = agent_command(home)
    exe = shlex.split(cmd)[0]
    if which(exe) is None:
        raise UsageError(
            "not_found",
            f"The agent `{exe}` (from [agent] pi_command) was not found on PATH or in ~/.local/bin.",
            "Install it, or set `pi_command` under [agent] in config.toml to the agent you use.",
        )
    # When the agent exits the window drops to a shell instead of closing, so the session stays attachable.
    shell = f"{cmd}; echo; echo 'Agent exited. Start it again with:' {shlex.quote(cmd)}; exec bash -l"
    r = _run([tmux, "new-session", "-d", "-s", SESSION, "-c", str(home), shell])
    if r.returncode != 0:
        raise UserError(
            "tmux_failed",
            f"tmux could not start session '{SESSION}': {_first_line(r.stderr) or f'exit {r.returncode}'}.",
            f"Check the boot log {log_path()}, then: systemctl --user restart {AGENT_UNIT}",
            exit_code=ExitCode.USAGE,
        )
    rep.lines.append(log(f"started tmux session '{SESSION}': {cmd}"))
    time.sleep(SETTLE)
    say("autodiag ready." if is_online else "autodiag ready, but no internet. Turn on the hotspot.")
    rep.data = {
        "started": True,
        "online": is_online,
        "clock_synced": clock,
        "update": update,
        "upgraded": upgraded,
        "session": SESSION,
    }
    return rep


# --- power ---------------------------------------------------------------------------------------------------------
def power(action: str) -> Report:
    """`off` or `reboot`, without a password once power-setup has run."""
    check_systemd()
    if action == "off":
        say("Shutting down. Unplug when the green light stops blinking.")
        argv = ["poweroff", "--no-ask-password"]
    else:
        say("Rebooting.")
        argv = ["reboot", "--no-ask-password"]
    r = _run([which("systemctl") or "systemctl", *argv])
    if r.returncode != 0:
        say("Not allowed. Run power setup first.")
        raise UserError(
            "power_refused",
            f"`systemctl {argv[0]}` was refused: {_first_line(r.stderr) or f'exit {r.returncode}'}.",
            "Allow it once (needs your password): autodiag pi power-setup",
            exit_code=ExitCode.USAGE,
        )
    return Report(data={"power": action}, lines=["Shutting down." if action == "off" else "Rebooting."])


def polkit_rule(user: str) -> str:
    return (
        f"// autodiag: let {user} power off and reboot without a password (autodiag pi power-setup)\n"
        "polkit.addRule(function (action, subject) {\n"
        f'  if (subject.user == "{user}" &&\n'
        r"      /^org\.freedesktop\.login1\.(power-off|reboot)(-multiple-sessions|-ignore-inhibit)?$/"
        ".test(action.id)) {"
        "\n    return polkit.Result.YES;\n  }\n});\n"
    )


def power_setup() -> Report:
    check_systemd()
    sudo = _need("sudo", "Run `autodiag pi power-setup` as a user that can use sudo.")
    if not POLKIT_RULE.parent.parent.is_dir():
        raise UsageError(
            "no_polkit",
            f"{POLKIT_RULE.parent.parent} is missing: this system has no polkit with JavaScript rules.",
            "Use Raspberry Pi OS Bookworm or newer, or power off with sudo: sudo systemctl poweroff",
        )
    user = getpass.getuser()
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]*\$?", user):
        raise DataError("bad_user", f"The user name {user!r} can't go in a polkit rule.", "Run it as a normal user.")
    # sudo reads the password from the terminal itself, so piping the rule into tee's stdin is fine.
    steps = [
        ([sudo, "tee", str(POLKIT_RULE)], polkit_rule(user)),
        ([sudo, "chmod", "644", str(POLKIT_RULE)], None),
    ]
    for argv, text in steps:
        try:
            r = subprocess.run(argv, input=text, stdout=subprocess.DEVNULL, text=True, timeout=120, env=_path_env())
        except (OSError, subprocess.TimeoutExpired) as exc:
            r = subprocess.CompletedProcess(argv, 1, "", str(exc))
        if r.returncode != 0:
            raise UserError(
                "sudo_failed",
                f"`sudo {' '.join(argv[1:])}` failed (exit {r.returncode}).",
                "Run it again at the Pi's terminal and enter your password when sudo asks.",
                exit_code=ExitCode.USAGE,
            )
    return Report(
        data={"power_rule": str(POLKIT_RULE), "user": user},
        lines=[f"Done: {user} can now run `autodiag pi off` and `autodiag pi reboot` without a password."],
        files=[str(POLKIT_RULE)],
    )


def power_remove() -> Report:
    sudo = _need("sudo", "Remove the file as root: " + str(POLKIT_RULE))
    # always with sudo: a normal user often can't even see the file
    argv = [sudo, "rm", "-f", str(POLKIT_RULE)]
    try:
        r = subprocess.run(argv, stdout=subprocess.DEVNULL, timeout=120, env=_path_env())
    except (OSError, subprocess.TimeoutExpired) as exc:
        r = subprocess.CompletedProcess(argv, 1, "", str(exc))
    if r.returncode != 0:
        raise UserError(
            "sudo_failed",
            f"`sudo rm -f {POLKIT_RULE}` failed (exit {r.returncode}).",
            "Run it again at the Pi's terminal and enter your password when sudo asks.",
            exit_code=ExitCode.USAGE,
        )
    return Report(data={"removed": [str(POLKIT_RULE)]}, lines=["Removed. Power off and reboot need sudo again."])
