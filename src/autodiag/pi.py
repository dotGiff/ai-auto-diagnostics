"""The Raspberry Pi side of autodiag: systemd user units, the boot session, updates and power.

`autodiag pi install` writes systemd user units from the templates in `autodiag/templates/pi/`:

- `autodiag-agent.service` runs `autodiag pi boot` once at boot: wait up to 3 minutes for internet, upgrade autodiag
  with `uv tool upgrade --no-cache ai-auto-diagnostics` when `[pi] update` is on, start the agent command (`[agent]
  pi_command`) in the tmux session `autodiag`, and say it is ready.
- `autodiag-drive.service` runs the key-on watcher for one vehicle, restarting it if it stops.
- `autodiag-serve.service`, only when `[pi] serve` is on, runs `autodiag serve` for a phone app, below the drive log's
  priority. Install takes it away again when the setting is off.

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
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from string import Template

from autodiag import config, voice
from autodiag import home as home_mod
from autodiag.contract import DataError, ExitCode, UsageError, UserError
from autodiag.drive import auto

AGENT_UNIT = "autodiag-agent.service"
DRIVE_UNIT = "autodiag-drive.service"
SERVE_UNIT = "autodiag-serve.service"
UNITS = (AGENT_UNIT, DRIVE_UNIT, SERVE_UNIT)
SESSION = "autodiag"  # the tmux session the agent runs in: `tmux attach -t autodiag`
PACKAGE = "ai-auto-diagnostics"
POLKIT_RULE = Path("/etc/polkit-1/rules.d/50-autodiag-power.rules")
WANTS = "default.target.wants"

ONLINE_HOST = "pypi.org"  # any lookup that works means internet; `uv tool upgrade` needs this one anyway
ONLINE_WAIT = 180.0  # seconds boot waits for internet (no battery clock, maybe no hotspot yet)
ONLINE_TRY = 5.0  # one lookup's limit, so a hanging DNS can't stretch the wait
ONLINE_PAUSE = 2.0
CLOCK_WAIT = 90.0  # seconds boot waits, once online, for the clock to sync: an agent started on a stale clock can
# have its login rejected (Claude Code's remote control said "Claude.ai login was rejected", 2026-12-20)
CLOCK_PAUSE = 2.0
WATCH_SETTLE = 2.0  # seconds install waits before checking the watcher it started is still running
SERVE_SETTLE = 5.0  # the same for the phone server: longer, since it starts beside the watcher at a lower priority
SETTLE = 5.0  # seconds after the session starts before saying "ready" (remote control connects)
UPGRADE_TIMEOUT = 600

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


def log_path() -> Path:
    """The boot log: one line per boot step (online or not, the upgrade, the session)."""
    return cache_dir() / "pi-boot.log"


def installed_paths() -> list[str]:
    """Every path install, boot and power-setup can create, for the owner's install-then-uninstall check."""
    units = unit_dir()
    return [
        str(units / AGENT_UNIT),
        str(units / DRIVE_UNIT),
        f"{units / SERVE_UNIT} ([pi] serve = true only)",
        f"{units / WANTS / AGENT_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS / DRIVE_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS / SERVE_UNIT} (link, made by systemctl enable)",
        f"{units / WANTS}/, {units}/, {units.parent}/, {units.parent.parent}/ (each if new)",
        str(log_path()),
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


def _run(argv: list[str], timeout: float = 30, **kw) -> subprocess.CompletedProcess[str]:
    """Run argv, never raising for a non-zero exit. A missing program or a timeout reads as exit 127 or 124."""
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, env=_path_env(), stdin=subprocess.DEVNULL, **kw
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(argv, 127, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", f"{argv[0]}: timed out after {timeout:g} s")


def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    exe = which("systemctl")
    if exe is None:
        return subprocess.CompletedProcess(["systemctl"], 127, "", "systemctl: not found")
    return _run([exe, "--user", *args])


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
    """How a unit runs autodiag: the `autodiag` on PATH (~/.local/bin after `uv tool install`), else this Python."""
    found = which("autodiag")
    if found:
        return _systemd_word(found)
    return f"{_systemd_word(sys.executable)} -m autodiag"


def render_unit(name: str, *, home: Path, vehicle: str | None = None) -> str:
    template = resources.files("autodiag").joinpath("templates", "pi", name).read_text(encoding="utf-8")
    tmux = which("tmux") or "/usr/bin/tmux"
    checks = (("data home", str(home)), ("autodiag", which("autodiag") or sys.executable), ("tmux", tmux))
    for what, value in (*checks, ("vehicle", vehicle or "")):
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
        "tmux": _systemd_word(tmux),
        "vehicle": vehicle or "",
    }
    return Template(template).substitute(values)


def drive_vehicle() -> str | None:
    """The vehicle the installed key-on unit watches, or None."""
    try:
        text = (unit_dir() / DRIVE_UNIT).read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"^ExecStart=.* drive auto run --vehicle (\S+)\s*$", text, re.M)
    return m.group(1) if m else None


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


def install(home: Path, vehicle: str | None) -> Report:
    """Write and enable the units. `vehicle`: the key-on unit's car; None installs no key-on unit and takes away one
    an earlier install wrote. `[pi] serve` decides the phone server's unit the same way; a value that can't be read
    leaves it as it is."""
    check_systemd()
    _need("tmux", "Install it: sudo apt install tmux")
    units = unit_dir()
    wanted = {AGENT_UNIT: render_unit(AGENT_UNIT, home=home)}
    if vehicle:
        wanted[DRIVE_UNIT] = render_unit(DRIVE_UNIT, home=home, vehicle=vehicle)
    serve, bad_serve = serve_setting(home)
    if serve:
        wanted[SERVE_UNIT] = render_unit(SERVE_UNIT, home=home)
    rep = Report()
    units.mkdir(parents=True, exist_ok=True)
    for name, text in wanted.items():
        path = units / name
        try:
            old = path.read_text(encoding="utf-8")
        except OSError:
            old = None
        if old != text:
            path.write_text(text, encoding="utf-8")
            rep.files.append(str(path))
    removed = {}  # path: why
    for name, gone, what, why in (
        (DRIVE_UNIT, not vehicle, "the watcher", "no vehicle this time"),
        (SERVE_UNIT, serve is False, "the phone server", "[pi] serve is off"),
    ):
        if gone and (units / name).exists():
            if _systemctl("disable", "--now", name).returncode != 0:
                rep.lines.append(f"Could not stop {what}; stop it by hand: systemctl --user stop {name}")
            if name == SERVE_UNIT:
                _forget_failure(name)
            (units / name).unlink()
            removed[str(units / name)] = why
    steps = [("daemon-reload",), ("enable", AGENT_UNIT)]
    if vehicle:
        # the watcher starts now; a rewritten unit (another car) needs a restart, an unchanged one only a start
        changed = str(units / DRIVE_UNIT) in rep.files
        steps += [("enable", DRIVE_UNIT), ("restart" if changed else "start", DRIVE_UNIT)]
    for step in steps:
        r = _systemctl(*step)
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
        for step in (("enable", SERVE_UNIT), ("restart", SERVE_UNIT)):
            r = _systemctl(*step)
            if r.returncode != 0:
                why = _first_line(r.stderr) or f"exit {r.returncode}"
                problem = f"`systemctl --user {' '.join(step)}` failed: {why}"
                break
    watcher = server = None
    if vehicle or serve:
        # a watcher that can't run (bad usage, no data home) exits within a second or two
        time.sleep(SERVE_SETTLE if serve else WATCH_SETTLE)
    if vehicle:
        watcher = _first_line(_systemctl("is-active", DRIVE_UNIT).stdout) or "unknown"
    if serve:
        server = _first_line(_systemctl("is-active", SERVE_UNIT).stdout) or "unknown"
        if server != "active" and problem is None:  # `activating` too: it stopped, and systemd is about to try again
            problem = f"it isn't running ({server})"
    lingers = linger()
    rep.data = {
        "watcher": watcher,
        "phone_server": server,
        "phone_server_problem": problem,
        "units": list(wanted),
        "vehicle": vehicle,
        "removed": list(removed),
        "linger": lingers,
        "next_steps": [] if lingers == "yes" else [linger_step()],
        "installed_paths": installed_paths(),
    }
    rep.lines.append(f"Installed {AGENT_UNIT}: the agent starts in tmux session '{SESSION}' at the next boot.")
    rep.lines.append(f"  start it now: systemctl --user start {AGENT_UNIT}")
    if vehicle:
        rep.lines.append(f"Installed and started {DRIVE_UNIT}: the drive log starts at key on for {vehicle}.")
        if watcher not in ("active", "activating"):
            rep.lines.append(f"  but the watcher is {watcher}; see why: journalctl --user -u {DRIVE_UNIT} -n 20")
    else:
        rep.lines.append("No key-on watcher (--no-drive).")
    if serve:
        rep.lines.append(f"Installed {SERVE_UNIT}: it answers a phone app's requests for live gauges.")
        if problem:
            rep.lines.append(f"  but {problem}; see why: {SERVE_WHY}")
    elif problem:
        rep.lines.append(f"Phone server left as it is: {problem}")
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
    check_systemd()
    units = unit_dir()
    rep = Report()
    present = [u for u in UNITS if (units / u).exists()]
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
    for u in UNITS:
        for path in (units / WANTS / u, units / u):
            if path.is_symlink() or path.exists():
                path.unlink()
                removed.append(str(path))
    if log_path().exists():
        log_path().unlink()
        removed.append(str(log_path()))
    # from the deepest folder down: the wants folder may never have been made (enable failed at install)
    config_root, cache_root = units.parent.parent, cache_dir().parent
    for start, root in ((units / WANTS, config_root), (units, config_root), (cache_dir(), cache_root)):
        removed += _prune(start, root)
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
        installed = [u for u in (DRIVE_UNIT, SERVE_UNIT, AGENT_UNIT) if u in present]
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


def adapter_problem(home: Path, vehicle: str | None) -> dict | None:
    """Why the key-on watcher can't reach the adapter ({"since", "why"}), or None. Only ask while its unit runs."""
    if vehicle is None:
        return None
    try:
        return auto.adapter_problem(home_mod.resolve_vehicle(home, vehicle, listings=True))
    except UserError:  # the car's folder is gone or renamed
        return None


def status(home: Path) -> Report:
    units = {u: _unit_state(u) for u in UNITS}
    vehicle = drive_vehicle()
    problem = adapter_problem(home, vehicle) if units[DRIVE_UNIT]["active"] == "active" else None
    update, bad = update_setting(home)
    serve, bad_serve = serve_setting(home)
    rep = Report()
    rep.data = {
        "systemd": which("systemctl") is not None,
        "units": units,
        "vehicle": vehicle,
        "adapter_problem": problem,
        "update": update,
        "serve": serve,
        "agent_command": _agent_command_or_none(home),
        "session": session_running(),
        "linger": linger(),
        "power_rule": power_rule_state(),
        "last_boot": last_log_line(),
    }
    if not rep.data["systemd"]:
        rep.lines.append("systemd: not found on this machine (`autodiag pi` is for the Pi)")
    for u, s in units.items():
        word = s["enabled"] if s["installed"] else "not installed"
        rep.lines.append(f"{u}: {word}, {s['active']}")
    rep.lines.append(f"vehicle: {rep.data['vehicle'] or 'none'}")
    if problem:
        rep.lines.append(f"key-on watcher: {auto.problem_text(problem)}")
    rep.lines.append(
        "boot updates: "
        + ("on" if update else "off" if update is False else f"unreadable ({bad})")
        + " (change: `update = true` or `false` under [pi] in config.toml)"
    )
    rep.lines.append(
        "phone server: "
        + ("on" if serve else "off" if serve is False else f"unreadable ({bad_serve})")
        + " (change: `serve = true` or `false` under [pi] in config.toml, then autodiag pi install)"
    )
    server = units[SERVE_UNIT]
    if serve is not None and serve != server["installed"]:
        rep.lines.append("  not applied yet: autodiag pi install")
    if server["installed"] and server["active"] not in ("active", "unknown"):
        rep.lines.append(f"  it isn't running ({server['active']}); see why: {SERVE_WHY}")
    rep.lines.append(f"agent: {rep.data['agent_command'] or 'unreadable [agent] pi_command'}")
    rep.lines.append(f"tmux '{SESSION}': {'running' if rep.data['session'] else 'not running'}")
    rep.lines.append(f"linger: {rep.data['linger']}")
    rule = {True: "yes", False: "no (autodiag pi power-setup)", None: "unknown (only root can look)"}
    rep.lines.append(f"password-free power: {rule[rep.data['power_rule']]}")
    rep.lines.append(f"last boot: {rep.data['last_boot'] or 'none'}")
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
    """Add a stamped line to the boot log and return it."""
    out = f"{_stamp()} {line}"
    path = log_path()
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


UPGRADE_ARGS = ("tool", "upgrade", "--no-cache", PACKAGE)


def upgrade() -> tuple[bool, str]:
    """`uv tool upgrade --no-cache ai-auto-diagnostics`: (worked, what happened in one line). --no-cache because
    uv's cached package list can predate a release made minutes ago, and then it says "Nothing to upgrade"
    (seen on a Pi, 2026-12-19). uv 0.13 refuses --refresh on `tool upgrade`, so --no-cache it is."""
    exe = which("uv")
    if exe is None:
        return False, "uv was not found (install it: https://docs.astral.sh/uv/)"
    r = _run([exe, *UPGRADE_ARGS], timeout=UPGRADE_TIMEOUT)
    said = _first_line(r.stderr) or _first_line(r.stdout)
    if r.returncode == 0:
        return True, said or "upgraded"
    return False, said or f"uv exited {r.returncode}"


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
    """What `autodiag-agent.service` runs at boot. Starts the agent even when the upgrade fails. A failure to start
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
    if session_running():
        rep.data = {
            "started": False,
            "online": None,
            "clock_synced": None,
            "update": None,
            "upgraded": None,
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
    upgraded: bool | None = None
    if bad:
        upgraded = False
        rep.lines.append(log(f"update FAILED: can't read [pi] update: {bad}"))
    elif update:
        upgraded, said = upgrade()
        rep.lines.append(log(f"update {'done' if upgraded else 'FAILED'}: {said}"))
    else:
        rep.lines.append(log("boot updates are off; update now: autodiag pi update"))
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
    if upgraded is False:
        say("Update failed. Using the old version.")
    rep.data = {
        "started": True,
        "online": is_online,
        "clock_synced": clock,
        "update": update,
        "upgraded": upgraded,
        "session": SESSION,
    }
    return rep


# --- update now ----------------------------------------------------------------------------------------------------
def update_now() -> Report:
    ok, said = upgrade()
    line = log(f"update {'done' if ok else 'FAILED'}: {said}")
    if not ok:
        raise UserError(
            "update_failed",
            f"`uv tool upgrade {PACKAGE}` failed: {said}.",
            "Check the Pi is online and autodiag was installed with `uv tool install`, then try again.",
            exit_code=ExitCode.USAGE,
        )
    return Report(
        data={"upgraded": True, "said": said},
        lines=[line, f"Restart to use it: {restart_command()}"],
    )


def restart_command() -> str:
    """The restart that puts a new version to use: the agent, and the key-on watcher and the phone server when
    their units are installed (they keep running the old code until they restart)."""
    units = [AGENT_UNIT] + [u for u in (DRIVE_UNIT, SERVE_UNIT) if (unit_dir() / u).exists()]
    return "systemctl --user restart " + " ".join(units)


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
