"""Ticket 33: `autodiag pi` against a temp HOME, a temp data home and fake `systemctl`, `loginctl`, `tmux`, `uv`,
`sudo` and `timedatectl` on PATH. Nothing here runs a real systemctl or touches a real ~/.config/systemd.

Updates are in tests/test_pi_update.py, with this file's fake Pi."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest

from autodiag import pi, pi_wait
from autodiag.cli import main

REAL_WHICH = pi.which  # taken at import, before conftest's no_real_system_tools swaps it out

# systemctl --user: enable/disable make and remove the link in default.target.wants like the real one; start,
# restart and stop keep an "active" marker; stopping an inactive unit whose file is gone fails "not loaded"; every
# call is logged. start and restart first run the unit's ExecStartPre, as systemd does, while the unit isn't active.
FAKE_SYSTEMCTL = r"""#!/bin/sh
echo "systemctl $*" >> "$FAKE_LOG"
if [ -n "$FAKE_SYSTEMCTL_FAIL" ] && [ "$FAKE_SYSTEMCTL_FAIL" = "$2" ]; then
  echo "Failed to connect to bus" >&2; exit 1
fi
[ "$1" = "--user" ] || { [ "$1" = poweroff ] || [ "$1" = reboot ]; exit $FAKE_POWER_RC; }
shift
units="$HOME/.config/systemd/user"
state="$FAKE_STATE"
mkdir -p "$state"
cmd="$1"; shift
now=no
[ "$1" = "--now" ] && { now=yes; shift; }
[ "$1" = "--no-block" ] && shift
wants="$units/default.target.wants"
case "$1" in *.timer) wants="$units/timers.target.wants" ;; esac
case "$cmd" in
  daemon-reload) ;;
  enable)
    [ -f "$units/$1" ] || { echo "Unit file $1 does not exist." >&2; exit 1; }
    mkdir -p "$wants"; ln -sf "$units/$1" "$wants/$1"
    if [ $now = yes ]; then touch "$state/$1"; fi ;;
  disable)
    rm -f "$wants/$1"; if [ $now = yes ]; then rm -f "$state/$1"; fi ;;
  start|restart)
    pre=$(sed -n 's/^ExecStartPre=-//p' "$units/$1" | sed 's/\$\$/$/g; s/%%/%/g')
    if [ -n "$pre" ]; then rm -f "$state/$1"; eval "$pre" >> "$FAKE_LOG" 2>&1; fi
    if [ -n "$FAKE_SERVER_REFUSED" ] && [ "$1" = autodiag-serve.service ]; then echo "Unit is masked." >&2; exit 1; fi
    if [ -n "$FAKE_SERVER_DIES" ] && [ "$1" = autodiag-serve.service ]; then touch "$state/$1.failed"
    else touch "$state/$1"; fi ;;
  reset-failed) rm -f "$state/$1.failed" ;;
  try-restart) if [ -f "$state/$1" ]; then exec "$0" --user restart "$1"; fi ;;
  stop)
    # like systemd: an inactive unit whose file is gone (after a daemon-reload) is no longer loaded
    if [ ! -f "$state/$1" ] && [ ! -f "$units/$1" ]; then
      echo "Failed to stop $1: Unit $1 not loaded." >&2; exit 5
    fi
    rm -f "$state/$1" ;;
  is-enabled)
    if [ -L "$wants/$1" ]; then echo enabled; elif [ -f "$units/$1" ]; then echo disabled; exit 1
    else echo not-found; exit 1; fi ;;
  is-active)
    if [ -n "$FAKE_WATCHER_DIES" ] && [ "$1" = autodiag-drive.service ]; then echo failed; exit 3; fi
    # like systemd: failed is remembered, even once the unit file is gone, until reset-failed
    if [ -f "$state/$1.failed" ]; then echo failed; exit 3; fi
    if [ -n "$FAKE_SERVER_LOOPS" ] && [ "$1" = autodiag-serve.service ]; then echo activating; exit 3; fi
    if [ -n "$FAKE_WATCHER_LOOPS" ] && [ "$1" = autodiag-drive.service ]; then echo activating; exit 3; fi
    if [ -n "$FAKE_AGENT_FAILED" ] && [ "$1" = autodiag-agent.service ]; then echo failed; exit 3; fi
    if [ -f "$state/$1" ]; then echo active; else echo inactive; exit 3; fi ;;
  show)
    # $state/UNIT.show: what a test wants it to say
    if [ -f "$state/$1.show" ]; then cat "$state/$1.show"; exit 0; fi
    active=$("$0" --user is-active "$1")
    sub=running; [ "$active" = activating ] && sub=auto-restart
    printf 'ActiveState=%s\nSubState=%s\nNRestarts=0\nActiveEnterTimestampMonotonic=1\n' "$active" "$sub" ;;
  *) echo "fake systemctl: unknown $cmd" >&2; exit 1 ;;
esac
"""

FAKE_LOGINCTL = """#!/bin/sh
echo "loginctl $*" >> "$FAKE_LOG"
echo "${FAKE_LINGER:-no}"
"""

FAKE_TMUX = r"""#!/bin/sh
echo "tmux $*" >> "$FAKE_LOG"
case "$1" in
  has-session) [ -f "$FAKE_STATE/tmux" ] ;;
  new-session) mkdir -p "$FAKE_STATE"; touch "$FAKE_STATE/tmux" ;;
  kill-session) rm -f "$FAKE_STATE/tmux" ;;
esac
"""

FAKE_UV = """#!/bin/sh
echo "uv $*" >> "$FAKE_LOG"
exit 2
"""

# GNU timeout, which a Mac doesn't have: `timeout -k 10 SECONDS command ...`, without the limit.
FAKE_TIMEOUT = """#!/bin/sh
shift 3
exec "$@"
"""

# sudo runs the command as is; the tests point pi.POLKIT_RULE into a temp root, so tee makes its folder first.
FAKE_SUDO = r"""#!/bin/sh
echo "sudo $*" >> "$FAKE_LOG"
[ -n "$FAKE_SUDO_FAIL" ] && exit 1
[ "$1" = tee ] && mkdir -p "$(dirname "$2")"
exec "$@"
"""

FAKE_TIMEDATECTL = """#!/bin/sh
echo "${FAKE_NTP:-yes}"
"""


# What the fakes run besides shell builtins (sudo runs tee, chmod and rm). Nothing that can reach the system.
PLAIN_TOOLS = ("mkdir", "ln", "rm", "touch", "dirname", "tee", "chmod", "sed", "cat", "ps")
# Never found outside the fake bin in these tests: each one acts on the real machine.
REAL_SYSTEM_TOOLS = (
    "systemctl",
    "loginctl",
    "tmux",
    "uv",
    "sudo",
    "shutdown",
    "reboot",
    "poweroff",
    "halt",
    "timedatectl",
    "journalctl",
)


def _write_exe(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def box(tmp_path, data_home, monkeypatch):
    """A fake Pi: its own HOME, one made-up car, and a PATH of only two folders: the fakes, and links to the few
    plain tools the fakes use. No folder of real programs is on it, so a test that takes a fake away (no systemd,
    no tmux) finds nothing, never the real one (a Linux CI box or a Pi has them in /usr/bin)."""
    fhome = tmp_path / "pihome"
    fhome.mkdir()
    fbin = tmp_path / "bin"
    fbin.mkdir()
    for name, text in {
        "systemctl": FAKE_SYSTEMCTL,
        "loginctl": FAKE_LOGINCTL,
        "tmux": FAKE_TMUX,
        "uv": FAKE_UV,
        "sudo": FAKE_SUDO,
        "timeout": FAKE_TIMEOUT,
        "timedatectl": FAKE_TIMEDATECTL,
        "agent-x": "#!/bin/sh\nexit 0\n",
    }.items():
        _write_exe(fbin / name, text)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in PLAIN_TOOLS:
        real = shutil.which(name, path="/usr/bin:/bin")
        assert real, f"{name} not found in /usr/bin or /bin"
        (tools / name).symlink_to(real)
    root = tmp_path / "root"
    monkeypatch.setenv("HOME", str(fhome))
    monkeypatch.setenv("PATH", f"{fbin}:{tools}")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.log"))
    monkeypatch.setenv("FAKE_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("FAKE_POWER_RC", "0")
    monkeypatch.setenv("AUTODIAG_PI_AGENT", "agent-x --remote demo")  # the default agent isn't on the fake PATH
    for var in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME", "AUTODIAG_PI_UPDATE", "AUTODIAG_PI_SERVE", "FAKE_LINGER"):
        monkeypatch.delenv(var, raising=False)
    (root / "etc" / "polkit-1").mkdir(parents=True)
    monkeypatch.setattr(pi, "POLKIT_RULE", root / "etc/polkit-1/rules.d/50-autodiag-power.rules")
    monkeypatch.setattr(pi, "online", lambda *a, **k: True)
    monkeypatch.setattr(pi, "SETTLE", 0)
    monkeypatch.setattr(pi, "CLOCK_WAIT", 0)
    monkeypatch.setattr(pi, "CLOCK_PAUSE", 0)
    monkeypatch.setattr(pi, "SERVICE_SETTLE", 0)
    monkeypatch.setattr(pi, "which", REAL_WHICH)  # safe here: PATH holds only the fakes
    (data_home / "vehicles" / "demo-wagon").mkdir(parents=True)
    (data_home / "vehicles" / "demo-wagon" / "profile.md").write_text("# Demo wagon\n")
    (data_home / "vehicles" / "test-hatch").mkdir()
    box = type("Box", (), {})()
    box.home, box.data, box.root, box.tmp, box.bin = fhome, data_home, root, tmp_path, fbin
    box.units = fhome / ".config" / "systemd" / "user"
    return box


def _resolves_outside(box) -> dict[str, str]:
    """Each real-system tool that the code (pi.which, with ~/.local/bin) or a shell would find outside the fakes."""
    found = {}
    for name in REAL_SYSTEM_TOOLS:
        for hit in (pi.which(name), shutil.which(name)):
            if hit and Path(hit).parent != box.bin:
                found[name] = hit
    return found


def test_guard_no_real_system_tool_is_reachable(box):
    assert _resolves_outside(box) == {}
    for name in ("systemctl", "tmux", "loginctl", "uv", "sudo", "timedatectl"):
        (box.bin / name).unlink()
    assert _resolves_outside(box) == {}  # with the fakes gone there is nothing at all, never a real one
    for name in REAL_SYSTEM_TOOLS:
        assert pi.which(name) is None


def run(capsys, *argv):
    rc = main(["pi", *argv, "--json"])
    out = capsys.readouterr().out
    return rc, json.loads(out)


def calls(box) -> list[str]:
    path = box.tmp / "calls.log"
    return path.read_text().splitlines() if path.exists() else []


def tree(path: Path) -> set[str]:
    return {str(p.relative_to(path)) for p in path.rglob("*")} if path.exists() else set()


def set_config(box, text: str) -> None:
    (box.data / "config.toml").write_text(text)


# --- install ---------------------------------------------------------------------------------------------------
def test_install_writes_enables_and_reports(box, capsys):
    rc, out = run(capsys, "install")
    assert rc == 0
    agent = box.units / pi.AGENT_UNIT
    drive = box.units / pi.DRIVE_UNIT
    assert sorted(out["files"]) == sorted([str(agent), str(drive)])
    assert out["details"]["units"] == [pi.AGENT_UNIT, pi.DRIVE_UNIT]
    assert "vehicle" not in out["details"]
    text = agent.read_text()
    assert f'Environment="AUTODIAG_HOME={box.data}"' in text
    assert " pi boot\n" in text
    assert "kill-session -t autodiag" in text
    assert "${" not in text and "${" not in drive.read_text()
    assert " drive auto run\n" in drive.read_text()
    assert "KillMode=process" in drive.read_text()
    log = calls(box)
    assert "systemctl --user daemon-reload" in log
    assert "systemctl --user enable autodiag-agent.service" in log
    assert "systemctl --user enable autodiag-drive.service" in log
    assert "systemctl --user restart autodiag-drive.service" in log  # a new unit file
    assert not any("start autodiag-agent" in c for c in log)  # the agent waits for the next boot
    assert (box.units / "default.target.wants" / pi.AGENT_UNIT).is_symlink()


def test_install_reports_a_watcher_that_died(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_WATCHER_DIES", "1")
    rc, out = run(capsys, "install")
    assert rc == 0 and out["details"]["watcher"] == "failed"
    main(["pi", "install", "--vehicle", "demo-wagon"])
    assert "journalctl --user -u autodiag-drive.service" in capsys.readouterr().out


def shows(box, unit, active, sub, restarts=0, up=0.0):
    """systemd says this of the unit from now on. up: seconds since it last started."""
    (box.tmp / "state").mkdir(exist_ok=True)
    (box.tmp / "state" / f"{unit}.show").write_text(
        f"ActiveState={active}\nSubState={sub}\nNRestarts={restarts}\n"
        f"ActiveEnterTimestampMonotonic={int((time.monotonic() - up) * 1e6)}\n"
    )


BOTH = [(pi.DRIVE_UNIT, "watcher_problem"), ("autodiag-serve.service", "phone_server_problem")]


@pytest.mark.parametrize(("unit", "key"), BOTH)
@pytest.mark.parametrize(
    ("state", "said"),
    [
        (("activating", "auto-restart"), "stopped by itself and starts again in a few seconds"),
        (("activating", "auto-restart-queued", 7), "(started again 7 times so far)"),
        (("activating", "start-pre", 7), "stopped by itself"),  # its next start, after a crash
        (("active", "running", 7, 20), "stopped by itself"),  # it runs for a few seconds each time
        (("failed", "failed"), "isn't running (failed)"),
    ],
)
def test_a_service_that_keeps_stopping_shows_in_install_and_status(box, capsys, unit, key, state, said):
    set_config(box, SERVE_ON)
    shows(box, unit, *state)
    why = f"journalctl --user -u {unit} -n 20"
    for action in ("install", "status"):
        assert said in run(capsys, action)[1]["details"][key]
        assert main(["pi", action]) == 0
        text = capsys.readouterr().out
        assert said in text and why in text
        assert f"Installed and started {unit}" not in text


@pytest.mark.parametrize(("unit", "key"), BOTH)
@pytest.mark.parametrize(
    "state",
    [
        ("active", "running"),
        ("active", "running", 0, 3),
        ("active", "running", 1, 86400),  # one crash long ago
        ("activating", "start-pre"),  # the switch to a new version runs first
    ],
)
def test_a_service_that_is_fine_is_never_called_broken(box, capsys, unit, key, state):
    set_config(box, SERVE_ON)
    shows(box, unit, *state)
    for action in ("install", "status"):
        assert run(capsys, action)[1]["details"][key] is None
        main(["pi", action])
        assert "journalctl" not in capsys.readouterr().out


def test_install_forgets_old_crashes_before_it_starts_the_watcher(box, capsys):
    run(capsys, "install")
    log = calls(box)
    reset = log.index(f"systemctl --user reset-failed {pi.DRIVE_UNIT}")
    assert reset < log.index(f"systemctl --user restart {pi.DRIVE_UNIT}")


def test_a_watcher_the_user_turned_off_is_no_trouble_in_status(box, capsys):
    run(capsys, "install")
    pi._systemctl("disable", "--now", pi.DRIVE_UNIT)
    assert run(capsys, "status")[1]["details"]["watcher_problem"] is None
    (box.tmp / "state" / f"{pi.DRIVE_UNIT}.failed").touch()  # systemd remembers that from before
    assert run(capsys, "status")[1]["details"]["watcher_problem"] is None


def test_install_restarts_a_watcher_that_waits_for_its_next_try(box, capsys):
    """A plain start would wait for that try, which then counts as one more crash."""
    run(capsys, "install")
    (box.tmp / "calls.log").unlink()
    shows(box, pi.DRIVE_UNIT, "activating", "auto-restart", 3)
    run(capsys, "install")
    log = calls(box)
    at = log.index(f"systemctl --user restart {pi.DRIVE_UNIT}")
    assert log[at - 1] == f"systemctl --user reset-failed {pi.DRIVE_UNIT}"


def test_install_never_cuts_a_switch_short(box, capsys):
    """The watcher's ExecStartPre may be replacing autodiag's files: a restart would kill it."""
    run(capsys, "install")
    (box.tmp / "calls.log").unlink()
    shows(box, pi.DRIVE_UNIT, "activating", "start-pre")
    run(capsys, "install")
    assert f"systemctl --user start {pi.DRIVE_UNIT}" in calls(box)
    assert f"systemctl --user restart {pi.DRIVE_UNIT}" not in calls(box)


def test_a_boot_log_that_cannot_be_written_stops_nothing(box, monkeypatch):
    pi.log_path().mkdir(parents=True)
    assert pi.log("hello").endswith(" hello")


def test_exec_lines_quote_spaces_and_escape_percent(box, capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "none"))
    odd = tmp_path / "my bin 50%"
    odd.mkdir()
    (odd / "autodiag").symlink_to(Path(pi.sys.executable))
    monkeypatch.setenv("PATH", f"{odd}:{os.environ['PATH']}")
    run(capsys, "install")
    drive = (box.units / pi.DRIVE_UNIT).read_text()
    assert f'ExecStart="{odd.parent}/my bin 50%%/autodiag" drive auto run\n' in drive
    assert pi._systemd_word("a$b") == "a$$b"
    assert pi._systemd_word('a "b"') == '"a \\"b\\""'


def test_install_says_how_to_turn_on_linger(box, capsys, monkeypatch):
    rc, out = run(capsys, "install", "--no-drive")
    assert rc == 0
    assert out["details"]["linger"] == "no"
    assert out["details"]["next_steps"] == [pi.linger_step()]
    monkeypatch.setenv("FAKE_LINGER", "yes")
    rc, out = run(capsys, "install", "--no-drive")
    assert out["details"]["next_steps"] == []


def test_install_lists_every_path_it_can_write(box, capsys):
    rc, out = run(capsys, "install")
    assert out["details"]["installed_paths"] == pi.installed_paths()
    assert {str(box.home / rel) for rel in tree(box.home)} <= listed_paths()


def test_install_needs_no_car_for_the_drives(box, capsys):
    assert main(["pi", "install"]) == 0
    text = capsys.readouterr().out
    assert "the drive log starts at key on" in text and "no car is set" not in text and "[defaults]" not in text
    assert "no_drive_why" not in run(capsys, "status")[1]["details"]


@pytest.mark.parametrize("name", ["demo-wagon", "no-such-car"])
def test_a_vehicle_from_an_old_habit_is_accepted_and_not_used(box, capsys, name):
    """`pi install --vehicle NAME` was how 0.6 chose the watched car: still runs, says it isn't used."""
    assert main(["pi", "install", "--vehicle", name]) == 0
    assert f"--vehicle {name} is not used" in capsys.readouterr().out
    assert name not in (box.units / pi.DRIVE_UNIT).read_text()
    assert main(["pi", "status", "--vehicle", "demo-wagon"]) == 2


def test_install_rewrites_a_0_6_unit_that_names_a_car(box, capsys):
    run(capsys, "install")
    unit = box.units / pi.DRIVE_UNIT
    new = unit.read_text()
    unit.write_text(new.replace("drive auto run", "drive auto run --vehicle demo-wagon"))
    rc, out = run(capsys, "install")
    assert rc == 0 and out["files"] == [str(unit)] and unit.read_text() == new
    assert "systemctl --user restart autodiag-drive.service" in calls(box)


def test_no_systemd_says_so_and_writes_nothing(box, capsys, monkeypatch):
    (box.tmp / "bin" / "systemctl").unlink()
    rc = main(["pi", "install", "--no-drive", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and err["error"] == "no_systemd"
    assert not box.units.exists()


def test_no_tmux_names_the_fix(box, capsys):
    (box.tmp / "bin" / "tmux").unlink()
    rc = main(["pi", "install", "--no-drive", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and "apt install tmux" in err["fix"]


def test_systemctl_failure_names_the_fix(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "daemon-reload")
    rc = main(["pi", "install", "--no-drive", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and err["error"] == "systemctl_failed"
    assert "autodiag pi install" in err["fix"]


def test_second_install_is_clean(box, capsys):
    run(capsys, "install")
    before = tree(box.home)
    rc, out = run(capsys, "install")
    assert rc == 0
    assert out["files"] == []  # nothing changed, nothing rewritten
    assert tree(box.home) == before
    assert calls(box)[-1] != "systemctl --user restart autodiag-drive.service"  # unchanged: a start, no restart
    assert "systemctl --user start autodiag-drive.service" in calls(box)
    rc, out = run(capsys, "install", "--no-drive")  # the key-on unit goes
    assert out["details"]["removed"] == [str(box.units / pi.DRIVE_UNIT)]
    assert not (box.units / pi.DRIVE_UNIT).exists()
    assert not (box.units / "default.target.wants" / pi.DRIVE_UNIT).exists()
    assert "systemctl --user disable --now autodiag-drive.service" in calls(box)


def test_paths_with_spaces_and_percent_are_escaped(box, capsys, monkeypatch, tmp_path):
    odd = tmp_path / "my data 100%"
    odd.mkdir()
    monkeypatch.setenv("AUTODIAG_HOME", str(odd))
    assert main(["init"]) == 0
    capsys.readouterr()
    rc, _ = run(capsys, "install", "--no-drive")
    assert rc == 0
    assert f'Environment="AUTODIAG_HOME={tmp_path}/my data 100%%"' in (box.units / pi.AGENT_UNIT).read_text()


def test_a_line_break_in_the_data_home_is_refused(box, capsys, monkeypatch, tmp_path):
    odd = tmp_path / "home\nExecStartPre=false"
    odd.mkdir()
    monkeypatch.setenv("AUTODIAG_HOME", str(odd))
    assert main(["init"]) == 0
    capsys.readouterr()
    rc = main(["pi", "install", "--no-drive", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and err["error"] == "bad_path"
    assert "without one" in err["fix"] and "AUTODIAG_HOME" in err["fix"]
    assert not (box.units / pi.AGENT_UNIT).exists()


def test_prune_never_climbs_out_through_dot_dot(box, capsys, monkeypatch, tmp_path):
    """XDG_CONFIG_HOME=~/../xdg: the XDG root is outside HOME, so pruning stops there, and never goes above."""
    above = tmp_path / "above"
    (above / "xdg").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", f"{box.home}/../above/xdg")
    run(capsys, "install", "--no-drive")
    assert (above / "xdg" / "systemd" / "user" / pi.AGENT_UNIT).exists()
    run(capsys, "uninstall")
    assert not (above / "xdg" / "systemd").exists()
    assert (above / "xdg").is_dir() and above.is_dir() and box.home.is_dir()


def test_prune_stops_at_home_even_through_a_link(box, tmp_path):
    outside = tmp_path / "outside" / "deep"
    outside.mkdir(parents=True)
    (box.home / "link").symlink_to(tmp_path / "outside")
    gone = pi._prune(box.home / "link" / "deep", box.home)
    assert gone == [] and outside.is_dir()


def test_xdg_config_home_is_used(box, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert pi.unit_dir() == tmp_path / "cfg" / "systemd" / "user"


# --- uninstall ---------------------------------------------------------------------------------------------------
def test_install_then_uninstall_leaves_nothing(box, capsys):
    before = tree(box.home)
    run(capsys, "install")
    run(capsys, "boot")  # writes the boot log under ~/.cache/autodiag
    assert (box.home / ".cache" / "autodiag" / "pi-boot.log").exists()
    pi._systemctl("start", pi.AGENT_UNIT)  # the agent is running: uninstall must stop it
    rc, out = run(capsys, "uninstall")
    assert rc == 0
    assert out["details"]["units"] == [pi.AGENT_UNIT, pi.DRIVE_UNIT]
    assert tree(box.home) == before
    log = [c for c in calls(box) if c.startswith("systemctl")]
    assert "systemctl --user disable --now autodiag-drive.service" in log
    assert "systemctl --user disable autodiag-agent.service" in log
    # the agent session may be running uninstall: it is stopped last, after every file is gone
    assert log[-1] == "systemctl --user stop --no-block autodiag-agent.service"
    assert log[-2] == "systemctl --user daemon-reload"  # while the unit file was still there (keeps ExecStop)
    assert out["details"]["systemctl_failed"] == []
    assert not (box.tmp / "state" / pi.AGENT_UNIT).exists()


def test_uninstall_of_an_enabled_but_never_started_agent(box, capsys):
    """The case seen on a real Pi: install --no-drive, the agent enabled but never started. After disable, reload
    and file removal systemd drops the inactive unit, so a stop would fail "not loaded". Nothing ran: no failure."""
    run(capsys, "install", "--no-drive")
    assert pi._unit_state(pi.AGENT_UNIT)["active"] == "inactive"
    rc, out = run(capsys, "uninstall")
    assert rc == 0 and not box.units.exists()
    assert out["details"]["systemctl_failed"] == []
    assert out["details"]["units"] == [pi.AGENT_UNIT]
    assert "systemctl --user stop --no-block autodiag-agent.service" not in calls(box)
    main(["pi", "install", "--no-drive"])
    capsys.readouterr()
    assert main(["pi", "uninstall"]) == 0
    text = capsys.readouterr().out
    assert "Failed" not in text and "stop them by hand" not in text
    assert "A drive the watcher started" not in text  # no drive service was installed


def test_uninstall_treats_a_not_loaded_agent_as_stopped(box, capsys, monkeypatch):
    """If is-active cannot say (it fails), the agent is stopped anyway; a "not loaded" answer then means nothing
    was running, which is fine."""
    run(capsys, "install", "--no-drive")
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "is-active")
    rc, out = run(capsys, "uninstall")
    assert rc == 0
    assert calls(box)[-1] == "systemctl --user stop --no-block autodiag-agent.service"
    assert out["details"]["systemctl_failed"] == []


def test_uninstall_does_not_stop_a_failed_agent(box, capsys, monkeypatch):
    run(capsys, "install", "--no-drive")
    monkeypatch.setenv("FAKE_AGENT_FAILED", "1")
    rc, out = run(capsys, "uninstall")
    assert rc == 0 and out["details"]["systemctl_failed"] == []
    assert "systemctl --user stop --no-block autodiag-agent.service" not in calls(box)


def test_uninstall_names_the_drive_only_when_its_service_was_installed(box, capsys):
    main(["pi", "install", "--vehicle", "demo-wagon"])
    capsys.readouterr()
    main(["pi", "uninstall"])
    assert "A drive the watcher started keeps logging until you stop it." in capsys.readouterr().out


def test_uninstall_after_a_failed_enable_leaves_nothing(box, capsys, monkeypatch):
    before = tree(box.home)
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "enable")
    assert main(["pi", "install", "--no-drive"]) == 2
    assert (box.units / pi.AGENT_UNIT).exists()
    monkeypatch.delenv("FAKE_SYSTEMCTL_FAIL")
    assert main(["pi", "uninstall"]) == 0
    assert tree(box.home) == before


def test_uninstall_under_xdg_folders(box, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    run(capsys, "install", "--no-drive")
    run(capsys, "boot")
    assert (tmp_path / "xdg-config" / "systemd" / "user" / pi.AGENT_UNIT).exists()
    assert (tmp_path / "xdg-cache" / "autodiag" / "pi-boot.log").exists()
    run(capsys, "uninstall")
    assert not (tmp_path / "xdg-cache" / "autodiag").exists()
    assert not (tmp_path / "xdg-config" / "systemd").exists()


def test_uninstall_under_xdg_links_inside_home_to_folders_outside(box, capsys, monkeypatch, tmp_path):
    """Each XDG folder a link inside HOME to a folder outside it: the empty folders install made go; the links,
    their targets, and a folder holding something else stay."""
    for name in ("cfg", "cache"):
        (tmp_path / "elsewhere" / name).mkdir(parents=True)
        (box.home / name).symlink_to(tmp_path / "elsewhere" / name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(box.home / "cfg"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(box.home / "cache"))
    run(capsys, "install", "--no-drive")
    run(capsys, "boot")
    real_cfg, real_cache = tmp_path / "elsewhere" / "cfg", tmp_path / "elsewhere" / "cache"
    assert (real_cfg / "systemd" / "user" / pi.AGENT_UNIT).exists()
    assert (real_cache / "autodiag" / "pi-boot.log").exists()
    rc, out = run(capsys, "uninstall")
    assert rc == 0
    assert not (real_cfg / "systemd").exists() and not (real_cache / "autodiag").exists()
    assert (box.home / "cfg").is_symlink() and (box.home / "cache").is_symlink()
    assert real_cfg.is_dir() and real_cache.is_dir()
    removed = out["details"]["removed"]
    assert f"{box.home / 'cfg' / 'systemd'}/" in removed and f"{box.home / 'cache' / 'autodiag'}/" in removed
    assert not any(r.rstrip("/") in (str(box.home / "cfg"), str(box.home / "cache")) for r in removed)

    # a folder holding something else stays, and so does everything above it
    run(capsys, "install", "--no-drive")
    (real_cfg / "systemd" / "user" / "other.service").write_text("[Unit]\n")
    run(capsys, "uninstall")
    assert (real_cfg / "systemd" / "user" / "other.service").exists()
    assert not (real_cfg / "systemd" / "user" / pi.AGENT_UNIT).exists()
    assert not (real_cfg / "systemd" / "user" / "default.target.wants").exists()


def test_prune_never_removes_an_xdg_link_inside_home(box, tmp_path):
    (tmp_path / "elsewhere" / "deep").mkdir(parents=True)
    (box.home / "cfg").symlink_to(tmp_path / "elsewhere")
    gone = pi._prune(box.home / "cfg" / "deep", box.home / "cfg")
    assert gone == [f"{box.home / 'cfg' / 'deep'}/"]
    assert (box.home / "cfg").is_symlink() and (tmp_path / "elsewhere").is_dir()


def test_uninstall_with_only_the_drive_unit(box, capsys):
    run(capsys, "install")
    (box.units / pi.AGENT_UNIT).unlink()
    before_units = tree(box.units)
    assert str(pi.AGENT_UNIT) not in before_units
    rc, out = run(capsys, "uninstall")
    assert rc == 0 and out["details"]["units"] == [pi.DRIVE_UNIT]
    assert not box.units.exists()


def test_uninstall_still_removes_files_when_systemctl_fails(box, capsys, monkeypatch):
    run(capsys, "install", "--no-drive")
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "disable")
    rc, out = run(capsys, "uninstall")
    assert rc == 0
    assert not box.units.exists()
    assert out["details"]["systemctl_failed"] == [
        "systemctl --user disable autodiag-agent.service: Failed to connect to bus"
    ]
    main(["pi", "uninstall"])  # nothing installed now: nothing to fail
    out = capsys.readouterr().out
    assert "stop them by hand" not in out
    run(capsys, "install", "--no-drive")
    main(["pi", "uninstall"])
    out = capsys.readouterr().out
    assert (
        "service may still run until a reboot; stop it by hand: systemctl --user stop autodiag-agent.service\n" in out
    )  # only what was installed
    assert "autodiag-drive.service" not in out
    run(capsys, "install")
    main(["pi", "uninstall"])
    assert "stop them by hand: systemctl --user stop autodiag-drive.service autodiag-agent.service" in (
        capsys.readouterr().out
    )


def test_uninstall_works_without_a_data_home(box, capsys, monkeypatch, tmp_path):
    run(capsys, "install", "--no-drive")
    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path / "moved-away"))
    rc, _ = run(capsys, "uninstall")
    assert rc == 0 and not box.units.exists()
    assert main(["pi", "status"]) == 4  # status reads the data home: it says to run init


def test_uninstall_keeps_other_units_and_folders(box, capsys):
    box.units.mkdir(parents=True)
    (box.units / "other.service").write_text("[Unit]\n")
    (box.home / ".cache").mkdir()
    (box.home / ".cache" / "else.txt").write_text("x")
    run(capsys, "install", "--no-drive")
    run(capsys, "uninstall")
    assert (box.units / "other.service").exists()
    assert (box.home / ".cache" / "else.txt").exists()


def test_uninstall_when_not_installed(box, capsys):
    rc, out = run(capsys, "uninstall")
    assert rc == 0
    assert out["details"]["removed"] == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root can look into any folder")
def test_a_power_rule_the_user_cannot_see(box, capsys, monkeypatch, tmp_path):
    """rules.d is often root-only: status says unknown, uninstall points at power-remove, which still runs sudo."""
    locked = tmp_path / "polkit-1" / "rules.d"
    locked.mkdir(parents=True)
    monkeypatch.setattr(pi, "POLKIT_RULE", locked / "50-autodiag-power.rules")
    locked.chmod(0)
    try:
        rc, out = run(capsys, "status")
        assert rc == 0 and out["details"]["power_rule"] is None
        main(["pi", "status"])
        assert "password-free power: unknown" in capsys.readouterr().out
        main(["pi", "uninstall"])
        assert "autodiag pi power-remove" in capsys.readouterr().out
        main(["pi", "power-remove"])  # the fake sudo isn't root, so rm fails here; what matters is that it ran
        assert f"sudo rm -f {pi.POLKIT_RULE}" in calls(box)
    finally:
        locked.chmod(0o755)


def test_power_setup_without_polkit_names_the_fix(box, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(pi, "POLKIT_RULE", tmp_path / "nope" / "rules.d" / "x.rules")
    rc = main(["pi", "power-setup", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and err["error"] == "no_polkit"


def test_uninstall_points_at_a_left_power_rule(box, capsys):
    run(capsys, "power-setup")
    main(["pi", "uninstall"])
    assert "autodiag pi power-remove" in capsys.readouterr().out


# --- status ----------------------------------------------------------------------------------------------------
def test_status_before_and_after_install(box, capsys):
    rc, out = run(capsys, "status")
    assert rc == 0
    d = out["details"]
    assert d["units"][pi.AGENT_UNIT] == {"installed": False, "enabled": "not-found", "active": "inactive"}
    assert "vehicle" not in d and d["session"] is False and d["update"] is False
    assert d["agent_command"] == "agent-x --remote demo"
    run(capsys, "install")
    rc, out = run(capsys, "status")
    d = out["details"]
    assert d["units"][pi.AGENT_UNIT] == {"installed": True, "enabled": "enabled", "active": "inactive"}
    assert d["units"][pi.DRIVE_UNIT] == {"installed": True, "enabled": "enabled", "active": "active"}
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert "autodiag-drive.service: enabled, active" in text
    assert "updates: off" in text


def test_status_says_when_the_running_watcher_cannot_reach_the_adapter(box, capsys):
    run(capsys, "install")
    why = "The adapter port is in use by another program: not touching it."
    problem = {"since": "2099-01-01 08:00:00", "why": why}
    state = box.data / ".auto_drive.json"
    state.write_text(json.dumps({"state": "parked", "adapter_problem": problem}))
    assert run(capsys, "status")[1]["details"]["adapter_problem"] == problem
    main(["pi", "status"])
    line = f"key-on watcher: couldn't reach the adapter at its last check (since 2099-01-01 08:00:00): {why}"
    assert line in capsys.readouterr().out
    state.write_text(json.dumps({"state": "parked", "adapter_problem": None}))
    assert run(capsys, "status")[1]["details"]["adapter_problem"] is None


def test_status_leaves_out_a_stopped_watchers_old_reason(box, capsys):
    run(capsys, "install")
    state = box.data / ".auto_drive.json"
    state.write_text(json.dumps({"adapter_problem": {"since": "2099-01-01 08:00:00", "why": "made-up"}}))
    pi._systemctl("disable", "--now", pi.DRIVE_UNIT)
    assert pi._unit_state(pi.DRIVE_UNIT)["active"] != "active"
    assert run(capsys, "status")[1]["details"]["adapter_problem"] is None


def test_status_shows_the_last_boot_line(box, capsys):
    run(capsys, "boot")
    rc, out = run(capsys, "status")
    assert "started tmux session 'autodiag'" in out["details"]["last_boot"]
    assert out["details"]["session"] is True


def test_status_on_a_machine_without_systemd(box, capsys):
    (box.tmp / "bin" / "systemctl").unlink()
    rc, out = run(capsys, "status")
    assert rc == 0 and out["details"]["systemd"] is False


def test_status_shows_an_unreadable_update_setting(box, capsys, monkeypatch):
    monkeypatch.setenv("AUTODIAG_PI_UPDATE", "nightly")
    main(["pi", "status"])
    assert "updates: unreadable (AUTODIAG_PI_UPDATE='nightly' is not valid" in capsys.readouterr().out


# --- the phone server (ticket 52) -----------------------------------------------------------------------------------
SERVE = "autodiag-serve.service"
SERVE_ON = "[pi]\nserve = true\n"


def serve_calls(box) -> list[str]:
    return [c for c in calls(box) if SERVE in c]


@pytest.mark.parametrize("text", ["", "[pi]\nserve = false\n"])
def test_no_phone_server_unless_asked_for(box, capsys, text):
    set_config(box, text)
    rc, out = run(capsys, "install")
    assert rc == 0 and out["details"]["units"] == [pi.AGENT_UNIT, pi.DRIVE_UNIT]
    assert out["details"]["phone_server"] is None and out["details"]["removed"] == []
    assert not (box.units / SERVE).exists()
    assert serve_calls(box) == []  # systemd is never asked about it
    main(["pi", "install", "--vehicle", "demo-wagon"])
    assert "phone" not in capsys.readouterr().out


@pytest.mark.parametrize("car", [[], ["--no-drive"]])
def test_serve_true_adds_the_phone_server_and_a_second_install_keeps_it(box, capsys, car):
    set_config(box, SERVE_ON)
    rc, out = run(capsys, "install", *car)
    assert rc == 0 and SERVE in out["details"]["units"] and out["details"]["phone_server"] == "active"
    assert str(box.units / SERVE) in out["files"]
    assert (box.units / "default.target.wants" / SERVE).is_symlink()
    before = tree(box.home)
    rc, out = run(capsys, "install", *car)
    assert rc == 0 and out["files"] == [] and out["details"]["removed"] == []
    assert SERVE in out["details"]["units"] and tree(box.home) == before
    # restarted each time: a new [serve] port is only read when it starts, and it has nothing to lose
    assert serve_calls(box).count(f"systemctl --user restart {SERVE}") == 2


def test_the_choice_is_kept_with_and_without_the_watcher(box, capsys):
    set_config(box, SERVE_ON)
    for car in ([], ["--no-drive"], []):
        rc, out = run(capsys, "install", *car)
        assert rc == 0 and SERVE in out["details"]["units"] and (box.units / SERVE).exists()


def test_the_phone_server_unit(box, capsys):
    set_config(box, SERVE_ON)
    run(capsys, "install")
    lines = (box.units / SERVE).read_text().splitlines()
    assert f'Environment="AUTODIAG_HOME={box.data}"' in lines
    assert [ln for ln in lines if ln.startswith("ExecStart=")][0].endswith(" serve")
    assert "Restart=always" in lines and "RestartPreventExitStatus=2 4" in lines
    assert not any("${" in ln for ln in lines)
    # below the logger: the watcher and the drive it starts run at systemd's defaults (nice 0, weight 100)
    nice = next(int(ln.split("=")[1]) for ln in lines if ln.startswith("Nice="))
    weight = next(int(ln.split("=")[1]) for ln in lines if ln.startswith("CPUWeight="))
    assert nice > 0 and weight < 100
    for other in (pi.AGENT_UNIT, pi.DRIVE_UNIT):
        assert "Nice=" not in (box.units / other).read_text() and "CPUWeight=" not in (box.units / other).read_text()


@pytest.mark.parametrize("off", ["", "[pi]\nserve = false\n"])
@pytest.mark.parametrize("car", [[], ["--no-drive"]])
def test_turning_it_off_takes_the_phone_server_away(box, capsys, car, off):
    run(capsys, "install", *car)
    without = tree(box.home)
    set_config(box, SERVE_ON)
    run(capsys, "install", *car)
    set_config(box, off)
    rc, out = run(capsys, "install", *car)
    assert rc == 0 and out["details"]["removed"] == [str(box.units / SERVE)]
    assert SERVE not in out["details"]["units"] and out["details"]["phone_server"] is None
    assert out["details"]["phone_server_problem"] is None
    assert f"systemctl --user disable --now {SERVE}" in calls(box)
    assert tree(box.home) == without
    assert not (box.tmp / "state" / SERVE).exists()


def test_install_says_when_it_could_not_stop_the_phone_server(box, capsys, monkeypatch):
    set_config(box, SERVE_ON)
    run(capsys, "install", "--no-drive")
    set_config(box, "")
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "disable")
    assert main(["pi", "install", "--no-drive"]) == 0
    assert f"systemctl --user stop {SERVE}" in capsys.readouterr().out


@pytest.mark.parametrize("bad", ['serve = "sometimes"', None])
def test_a_bad_serve_value_does_not_stop_install_and_changes_nothing(box, capsys, monkeypatch, bad):
    """As a bad `[pi] update` at boot: the rest goes on, and it says what is wrong."""
    set_config(box, SERVE_ON)
    run(capsys, "install")
    unit = (box.units / SERVE).read_text()
    if bad:
        set_config(box, f"[pi]\n{bad}\n")
    else:
        monkeypatch.setenv("AUTODIAG_PI_SERVE", "sometimes")
    before = len(serve_calls(box))
    rc, out = run(capsys, "install")
    assert rc == 0 and (box.units / pi.DRIVE_UNIT).exists()
    assert (box.units / SERVE).read_text() == unit and out["details"]["removed"] == []
    assert not any("disable" in c or "start" in c for c in serve_calls(box)[before:])
    assert main(["pi", "install", "--vehicle", "test-hatch"]) == 0
    text = capsys.readouterr().out
    assert "can't read [pi] serve" in text and "sometimes" in text
    assert main(["pi", "status"]) == 0
    assert "phone server: unreadable (" in capsys.readouterr().out
    assert run(capsys, "status")[1]["details"]["serve"] is None


def test_a_bad_serve_value_on_a_fresh_install_adds_no_server(box, capsys):
    set_config(box, "[pi]\nserve = 1\n")
    rc, out = run(capsys, "install")
    assert rc == 0 and out["details"]["units"] == [pi.AGENT_UNIT, pi.DRIVE_UNIT]
    assert not (box.units / SERVE).exists()
    assert "can't read [pi] serve" in out["details"]["phone_server_problem"]


def test_serve_env_wins(box, capsys, monkeypatch):
    monkeypatch.setenv("AUTODIAG_PI_SERVE", "on")
    set_config(box, "[pi]\nserve = false\n")
    assert SERVE in run(capsys, "install", "--no-drive")[1]["details"]["units"]


def test_a_phone_server_that_cannot_start_shows_and_the_watcher_runs_on(box, capsys, monkeypatch):
    set_config(box, SERVE_ON)
    monkeypatch.setenv("FAKE_SERVER_DIES", "1")
    rc, out = run(capsys, "install")
    assert rc == 0
    assert out["details"]["phone_server"] == "failed" and out["details"]["watcher"] == "active"
    why = f"journalctl --user -u {SERVE} -n 20"
    main(["pi", "install", "--vehicle", "demo-wagon"])
    assert why in capsys.readouterr().out
    units = run(capsys, "status")[1]["details"]["units"]
    assert units[SERVE]["active"] == "failed" and units[pi.DRIVE_UNIT]["active"] == "active"
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert f"{SERVE}: enabled, failed" in text and why in text


def test_a_phone_server_that_keeps_crashing_is_not_called_running(box, capsys, monkeypatch):
    """Restart=always: systemd says `activating` for the 10 s between two tries."""
    set_config(box, SERVE_ON)
    monkeypatch.setenv("FAKE_SERVER_LOOPS", "1")
    for action in (["install", "--no-drive"], ["status"]):
        assert main(["pi", *action]) == 0
        text = capsys.readouterr().out
        assert "stopped by itself" in text and f"journalctl --user -u {SERVE} -n 20" in text


def test_a_phone_server_systemd_refuses_does_not_fail_install(box, capsys, monkeypatch):
    set_config(box, SERVE_ON)
    monkeypatch.setenv("FAKE_SERVER_REFUSED", "1")
    rc, out = run(capsys, "install")
    assert rc == 0 and out["details"]["watcher"] == "active"
    assert out["details"]["next_steps"] == [pi.linger_step()]
    assert "Unit is masked." in out["details"]["phone_server_problem"]
    main(["pi", "install", "--vehicle", "demo-wagon"])
    text = capsys.readouterr().out
    assert "Unit is masked." in text and f"Installed and started {pi.DRIVE_UNIT}" in text


@pytest.mark.parametrize("gone_by", ["uninstall", "install"])
def test_a_failed_phone_server_is_forgotten_once_removed(box, capsys, monkeypatch, gone_by):
    set_config(box, SERVE_ON)
    monkeypatch.setenv("FAKE_SERVER_DIES", "1")
    run(capsys, "install", "--no-drive")
    set_config(box, "")
    run(capsys, gone_by, *(["--no-drive"] if gone_by == "install" else []))
    assert run(capsys, "status")[1]["details"]["units"][SERVE] == {
        "installed": False,
        "enabled": "not-found",
        "active": "inactive",
    }


def test_the_watcher_starts_before_the_phone_server(box, capsys, monkeypatch):
    """A server systemd won't take never holds up the drive log."""
    set_config(box, SERVE_ON)
    run(capsys, "install")
    log = calls(box)
    assert log.index(f"systemctl --user restart {pi.DRIVE_UNIT}") < log.index(f"systemctl --user enable {SERVE}")


def test_status_of_the_phone_server(box, capsys):
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert f"{SERVE}: not installed, inactive" in text and "phone server: off" in text
    assert "not applied" not in text
    set_config(box, SERVE_ON)
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert "phone server: on" in text and "not applied yet: autodiag pi install" in text
    run(capsys, "install", "--no-drive")
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert f"{SERVE}: enabled, active" in text and "not applied" not in text and "journalctl" not in text
    assert run(capsys, "status")[1]["details"]["serve"] is True
    set_config(box, "")
    main(["pi", "status"])
    assert "not applied yet: autodiag pi install" in capsys.readouterr().out


def test_uninstall_leaves_nothing_of_the_phone_server(box, capsys):
    before = tree(box.home)
    set_config(box, SERVE_ON)
    run(capsys, "install")
    assert {str(box.home / rel) for rel in tree(box.home)} <= listed_paths()
    pi._systemctl("start", pi.AGENT_UNIT)
    rc, out = run(capsys, "uninstall")
    assert rc == 0 and out["details"]["units"] == [pi.AGENT_UNIT, pi.DRIVE_UNIT, SERVE]
    assert out["details"]["systemctl_failed"] == []
    assert tree(box.home) == before and not (box.tmp / "state" / SERVE).exists()
    assert calls(box)[-1] == "systemctl --user stop --no-block autodiag-agent.service"


def test_uninstall_names_the_phone_server_when_it_may_still_run(box, capsys, monkeypatch):
    set_config(box, SERVE_ON)
    run(capsys, "install", "--no-drive")
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "disable")
    main(["pi", "uninstall"])
    assert f"stop them by hand: systemctl --user stop {SERVE} {pi.AGENT_UNIT}" in capsys.readouterr().out


# --- boot and the update setting (ported from the old update-mode tests) ----------------------------------------
def boot_calls(box, capsys):
    rc, out = run(capsys, "boot")
    assert rc == 0, out
    return out["details"], calls(box)


def test_default_is_off_and_touches_no_network(box, capsys):
    d, log = boot_calls(box, capsys)
    assert d["update"] is False and d["upgraded"] is None
    assert not any(c.startswith("uv ") for c in log)
    assert "updates are off; update now: autodiag pi update" in pi.log_path().read_text()


@pytest.mark.parametrize(
    ("env", "file", "want"),
    [
        (None, None, False),
        (None, "true", True),
        (None, "false", False),
        ("1", "false", True),  # env beats the file
        (" YES ", None, True),
        ("off", "true", False),
        ("0", "true", False),
        ("  ", "true", True),  # blank env = not set
    ],
)
def test_update_setting_order(box, capsys, monkeypatch, env, file, want):
    if env is not None:
        monkeypatch.setenv("AUTODIAG_PI_UPDATE", env)
    if file is not None:
        set_config(box, f"[pi]\nupdate = {file}\n")
    assert run(capsys, "install")[1]["details"]["updates"] is want
    assert (box.units / pi.UPDATE_UNIT).exists() is want
    d, log = boot_calls(box, capsys)
    assert d["update"] is want
    assert not any(c.startswith("uv ") for c in log)  # boot itself never updates


def test_boot_starts_the_agent_command_from_config(box, capsys, monkeypatch):
    monkeypatch.delenv("AUTODIAG_PI_AGENT")
    set_config(box, '[agent]\npi_command = "agent-x --remote mycar"\n')
    d, log = boot_calls(box, capsys)
    started = next(c for c in log if c.startswith("tmux new-session"))
    assert f"-s autodiag -c {box.data} agent-x --remote mycar; echo;" in started
    assert started.endswith("exec bash -l")


def test_boot_without_the_agent_names_the_fix(box, capsys, monkeypatch):
    monkeypatch.delenv("AUTODIAG_PI_AGENT")
    said = []
    monkeypatch.setattr(pi, "say", said.append)
    rc = main(["pi", "boot", "--json"])  # the default, claude, isn't on the fake PATH
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and "pi_command" in err["fix"]
    # nobody watches a Pi's screen: the failure is in the boot log (and so in status) and said out loud
    assert pi.last_log_line().split(" ", 2)[2].startswith("FAILED: The agent `claude`")
    assert said == ["autodiag failed to start. See autodiag pi status."]


def test_boot_finds_the_agent_in_local_bin(box, capsys, monkeypatch):
    monkeypatch.delenv("AUTODIAG_PI_AGENT")
    local = box.home / ".local" / "bin"
    local.mkdir(parents=True)
    _write_exe(local / "claude", "#!/bin/sh\n")
    d, _ = boot_calls(box, capsys)
    assert d["started"] is True


def test_second_boot_leaves_a_running_session(box, capsys):
    boot_calls(box, capsys)
    d, log = boot_calls(box, capsys)
    assert d["started"] is False
    assert sum(c.startswith("tmux new-session") for c in log) == 1


def test_boot_offline_starts_anyway_and_says_so(box, capsys, monkeypatch):
    monkeypatch.setattr(pi, "online", lambda *a, **k: False)
    monkeypatch.setattr(pi, "ONLINE_WAIT", 0)
    said = []
    monkeypatch.setattr(pi, "say", said.append)
    d, _ = boot_calls(box, capsys)
    assert d["started"] is True and d["online"] is False
    assert said == ["autodiag ready, but no internet. Turn on the hotspot."]


def test_log_marks_an_unsynced_clock(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_NTP", "no")
    boot_calls(box, capsys)
    assert "(clock not synced) online" in pi.log_path().read_text()


def test_boot_waits_for_the_clock_before_the_agent_starts(box, capsys, monkeypatch):
    """A stale clock can get the agent's login rejected, so boot starts it only once NTP has synced."""
    answers = iter(["no", "no", "yes"])
    asked = []
    real = pi.clock_synced

    def synced():
        asked.append(1)
        monkeypatch.setenv("FAKE_NTP", next(answers, "yes"))
        return real()

    monkeypatch.setattr(pi, "clock_synced", synced)
    monkeypatch.setattr(pi, "CLOCK_WAIT", 60)
    monkeypatch.setattr(pi, "time", _NoSleepTime())
    d, log = boot_calls(box, capsys)
    assert d["clock_synced"] is True
    text = pi.log_path().read_text()
    assert text.index("clock synced") < text.index("started tmux session")


def test_boot_starts_anyway_when_the_clock_never_syncs(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_NTP", "no")
    d, log = boot_calls(box, capsys)
    assert d["started"] is True and d["clock_synced"] is False
    text = pi.log_path().read_text()
    assert "clock not synced after 0 s; starting anyway" in text
    assert f"systemctl --user restart {pi.AGENT_UNIT}" in text
    assert any(c.startswith("tmux new-session") for c in log)


def test_boot_offline_does_not_wait_for_the_clock(box, capsys, monkeypatch):
    monkeypatch.setattr(pi, "online", lambda *a, **k: False)
    monkeypatch.setattr(pi, "ONLINE_WAIT", 0)
    monkeypatch.setattr(pi, "say", lambda *_: None)
    monkeypatch.setattr(pi, "wait_clock", lambda: pytest.fail("waited for the clock while offline"))
    d, _ = boot_calls(box, capsys)
    assert d["started"] is True and d["clock_synced"] is None


def test_boot_without_timedatectl_does_not_wait(box, capsys):
    (box.tmp / "bin" / "timedatectl").unlink()
    d, _ = boot_calls(box, capsys)
    assert d["started"] is True and d["clock_synced"] is None


class _NoSleepTime:
    """time for pi, with sleep a no-op and monotonic moving 1 s per call, so a wait loop runs without waiting."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        self.now += 1
        return self.now

    def sleep(self, _):
        pass

    def strftime(self, fmt):
        import time as real

        return real.strftime(fmt)


# --- power -------------------------------------------------------------------------------------------------------
def test_off_and_reboot(box, capsys, monkeypatch):
    said = []
    monkeypatch.setattr(pi, "say", said.append)
    assert run(capsys, "off")[0] == 0
    assert run(capsys, "reboot")[0] == 0
    log = calls(box)
    assert "systemctl poweroff --no-ask-password" in log
    assert "systemctl reboot --no-ask-password" in log
    assert said == ["Shutting down. Unplug when the green light stops blinking.", "Rebooting."]


def test_off_and_reboot_stop_a_running_drive_first(box, capsys, monkeypatch):
    """Audit C-9: a running drive gets `drive stop` (its clean ending) before systemctl powers off."""
    from autodiag.drive import control

    order = []
    log = str(box.data / "vehicles" / "demo-wagon" / "logs" / "a.csv")
    control.save(box.data, {"started": "2026-01-01 08:00:00", "log_pid": 4242, "log": log})
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    monkeypatch.setattr(control, "stop", lambda home: order.append(("drive stop", home)) or {})
    monkeypatch.setattr(pi, "say", lambda text: order.append(("power", text)))
    for action in ("off", "reboot"):
        order.clear()
        rc, out = run(capsys, action)
        assert rc == 0 and out["details"]["drives_stopped"] == ["demo-wagon"]
        assert order[0] == ("drive stop", box.data) and order[1][0] == "power"
        assert len(order) == 2
    control.save(box.data, {"started": "2026-01-01 08:00:00", "stopped": "x", "log": log})  # nothing running
    order.clear()
    assert run(capsys, "off")[1]["details"]["drives_stopped"] == [] and [k for k, _ in order] == ["power"]


def test_a_refused_power_off_still_says_the_drive_was_stopped(box, capsys, monkeypatch):
    from autodiag.drive import control

    log = str(box.data / "vehicles" / "demo-wagon" / "logs" / "a.csv")
    control.save(box.data, {"started": "2026-01-01 08:00:00", "log_pid": 4242, "log": log})
    monkeypatch.setattr(control, "ours", lambda st, k: bool(st.get(k + "_pid")))
    monkeypatch.setattr(control, "stop", lambda home: {})
    monkeypatch.setenv("FAKE_POWER_RC", "1")
    assert main(["pi", "off", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "power_refused" and "demo-wagon" in err["cause"]


def test_off_without_systemd_stops_no_drive(box, capsys, monkeypatch):
    from autodiag.drive import control

    (box.bin / "systemctl").unlink()
    monkeypatch.setattr(control, "stop", lambda vdir: pytest.fail("a drive was stopped, but there is no power off"))
    assert main(["pi", "off", "--json"]) == 2


def test_sigterm_unwinds_like_ctrl_c(data_home, monkeypatch, capsys):
    """Audit C-9: systemd ends a command with SIGTERM; it unwinds as KeyboardInterrupt (exit 130), so `finally`
    blocks run, and the handler is put back after."""
    import os
    import signal

    import fake_adapter
    from autodiag.adapter import session
    from autodiag.cli import INTERRUPTED

    ignore = lambda *a: None  # noqa: E731  (if main sets no handler, the kill is ignored and the test fails cleanly)
    old = signal.signal(signal.SIGTERM, ignore)
    try:
        opened = fake_adapter.install(monkeypatch)
        real_cmd = session.Elm.cmd

        def killed(self, c, wait=5.0):
            if c == "0100":
                os.kill(os.getpid(), signal.SIGTERM)
            return real_cmd(self, c, wait)

        monkeypatch.setattr(session.Elm, "cmd", killed)
        assert main(["raw", "ATRV", "0100"]) == INTERRUPTED
        assert opened and opened[-1].closed
        assert signal.getsignal(signal.SIGTERM) is ignore
    finally:
        signal.signal(signal.SIGTERM, old)


def test_online_gives_up_on_a_hung_lookup(monkeypatch):
    import threading

    stuck = threading.Event()
    monkeypatch.setattr(pi_wait.socket, "getaddrinfo", lambda *a: stuck.wait(30))
    assert pi.online(limit=0.05) is False
    stuck.set()
    monkeypatch.setattr(pi_wait.socket, "getaddrinfo", lambda *a: [])
    assert pi.online(limit=5) is True


def test_refused_power_off_names_power_setup(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_POWER_RC", "1")
    rc = main(["pi", "off", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and "autodiag pi power-setup" in err["fix"]


def test_power_setup_and_remove(box, capsys):
    rc, out = run(capsys, "power-setup")
    assert rc == 0
    rule = pi.POLKIT_RULE
    assert out["files"] == [str(rule)]
    text = rule.read_text()
    assert f'subject.user == "{pi.getpass.getuser()}"' in text
    assert "power-off|reboot" in text
    assert oct(rule.stat().st_mode & 0o777) == "0o644"
    rc, out = run(capsys, "status")
    assert out["details"]["power_rule"] is True
    rc, out = run(capsys, "power-remove")
    assert rc == 0 and not rule.exists()


def test_power_setup_when_sudo_fails(box, capsys, monkeypatch):
    monkeypatch.setenv("FAKE_SUDO_FAIL", "1")
    rc = main(["pi", "power-setup", "--json"])
    err = json.loads(capsys.readouterr().out)
    assert rc == 2 and err["error"] == "sudo_failed"
    assert not pi.POLKIT_RULE.exists()


def test_every_written_path_is_listed(box, capsys):
    """The owner's spare-card check: install, boot and power-setup write only what installed_paths() lists."""
    run(capsys, "install")
    run(capsys, "boot")
    run(capsys, "power-setup")
    assert {str(box.home / rel) for rel in tree(box.home)} <= listed_paths()
    assert str(pi.POLKIT_RULE) in listed_paths()


def listed_paths() -> set[str]:
    """Each exact path named in installed_paths() (one entry can name several, with notes after them)."""
    out = set()
    for entry in pi.installed_paths():
        for word in entry.replace(",", " ").split():
            if word.startswith("/"):
                out.add(word.rstrip("/"))
    return out


def test_the_units_run_this_autodiag_not_another_one_on_path(box, monkeypatch, tmp_path):
    own = tmp_path / "venv/bin/autodiag"
    own.parent.mkdir(parents=True)
    own.touch()
    other = box.bin / "autodiag"
    other.unlink(missing_ok=True)
    other.touch(0o755)
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    assert pi.autodiag_exec() == str(own)
    other.unlink()
    assert pi.autodiag_exec() == str(own)
    own.chmod(0o755)
    other.symlink_to(own)  # as uv and pipx do: the name on PATH stays the same over updates
    assert pi.autodiag_exec() == str(other)
