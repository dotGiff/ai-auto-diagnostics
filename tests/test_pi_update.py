"""Ticket 59: the Pi updates itself. On test_pi.py's fake Pi, with a fake uv that keeps real tool folders and a fake
PyPI. The fake systemctl runs the services' ExecStartPre line, so the switch and the finish run as they do on the Pi:
as programs of their own, from the downloaded and from the new version's folder. No network anywhere."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import shlex
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from autodiag import __version__, pi, pi_update, pi_wait
from autodiag.cli import main
from autodiag.commands.pi import COMMAND
from autodiag.drive import control, unfiled
from test_pi import SERVE_ON, _write_exe, box, calls, listed_paths, run, set_config, tree  # noqa: F401

SRC = Path(pi.__file__).resolve().parents[1]
NEW = "99.1.0"
RECEIPT = """[tool]
requirements = [{{ name = "ai-auto-diagnostics", extras = ["voice"]{pin} }}]
entrypoints = [
    {{ name = "autodiag", install-path = "{link}", from = "ai-auto-diagnostics" }},
]
"""
ON = "[pi]\nupdate = true\n"

# A tool folder is bin/python, bin/autodiag (which says its version) and the receipt. `tool upgrade` installs the
# version in $FAKE_STATE/uv-gets, or offline the one in the cache. $FAKE_UV_HOOK: a script run in the middle of the
# switch, once the old version is gone.
FAKE_UV = r"""#!/bin/sh
echo "uv $*" >> "$FAKE_LOG"
if [ -n "$FAKE_UV_FAIL" ]; then echo "error: $FAKE_UV_FAIL" >&2; exit 2; fi
case "$1 $2" in
  "cache clean") exit 0 ;;
  "venv --no-project") mkdir -p "$5/bin"; ln -s "$4" "$5/bin/python"; exit 0 ;;
  "tool upgrade") ;;
  *) echo "fake uv: unknown $*" >&2; exit 2 ;;
esac
env="$UV_TOOL_DIR/ai-auto-diagnostics"
[ -s "$env/uv-receipt.toml" ] || { echo "error: missing a valid receipt" >&2; exit 1; }
if [ "$3" = --offline ]; then
  if [ -n "$FAKE_UV_FAIL_SWITCH" ]; then echo "error: $FAKE_UV_FAIL_SWITCH" >&2; exit 2; fi
  version=$(cat "$UV_CACHE_DIR/got") || { echo "error: not in the cache" >&2; exit 1; }
  if [ -n "$FAKE_UV_HOOK" ]; then rm -f "$env/bin/autodiag" "$UV_TOOL_BIN_DIR/autodiag"; . "$FAKE_UV_HOOK"; fi
else
  version=$(cat "$FAKE_STATE/uv-gets")
  mkdir -p "$UV_CACHE_DIR"; echo "$version" > "$UV_CACHE_DIR/got"
fi
# Where a test put a site-packages: the old versions go file by file as their RECORD says, and the new ones come. Like
# the real uv, a version of autodiag without a whole RECORD stops it, and one of another package just stays.
for site in "$env"/lib/python*/site-packages; do
  [ -d "$site" ] || continue
  for info in "$site"/*.dist-info; do
    whole=
    if [ -f "$info/RECORD" ]; then
      while read -r line || [ -n "$line" ]; do
        case "$line" in *,*,*) whole=yes ;; *) whole=; break ;; esac
      done < "$info/RECORD"
    fi
    if [ "$whole" ]; then rm -r "$info"; continue; fi
    case "$info" in */ai_auto*) echo "error: failed to open file \`$info/RECORD\`: No such file" >&2; exit 2 ;; esac
  done
  for name in ai_auto_diagnostics madeup_dep; do
    mkdir -p "$site/$name-$version.dist-info"; echo "$name,," > "$site/$name-$version.dist-info/RECORD"
  done
done
rm -f "$env/bin/autodiag"
{ echo '#!/bin/sh'
  if [ -f "$FAKE_STATE/broken" ]; then echo 'echo "ImportError: no such thing" >&2; exit 1'
  else echo "echo autodiag $version"; fi; } > "$env/bin/autodiag"
chmod +x "$env/bin/autodiag"
mkdir -p "$UV_TOOL_BIN_DIR"; ln -sf "$env/bin/autodiag" "$UV_TOOL_BIN_DIR/autodiag"
if [ "$3" = --offline ] && [ -f "$FAKE_STATE/half" ]; then echo "error: rich isn't there" >&2; exit 2; fi
echo "Updated ai-auto-diagnostics" >&2
"""

# bin/python of the fake tool folders: the real one on this checkout, without the waits.
SHIM = """import pathlib, os, sys
from autodiag import pi, pi_update
from autodiag.drive import control
pi.SERVICE_SETTLE = 0
pi_update.START_WAIT = 0.3
control.boot_id = lambda: pathlib.Path(os.environ["FAKE_STATE"], "boot").read_text()
at = sys.argv.index("autodiag.pi_update")
sys.exit(pi_update.main(sys.argv[at + 1:]))
"""


@pytest.fixture
def car_pi(box, monkeypatch):  # noqa: F811
    """The fake Pi with autodiag installed by uv, voice extra and all, and nothing newer on PyPI."""
    state = box.tmp / "state"
    state.mkdir(exist_ok=True)
    (state / "boot").write_text("boot-1")
    (state / "uv-gets").write_text(NEW)
    _write_exe(box.bin / "uv", FAKE_UV)
    (box.tmp / "shim.py").write_text(SHIM)
    python = box.tmp / "python"
    words = " ".join(shlex.quote(str(w)) for w in (sys.executable, box.tmp / "shim.py"))
    _write_exe(python, f'#!/bin/sh\nPYTHONPATH={shlex.quote(str(SRC))} exec {words} "$@"\n')
    box.state = state
    box.env = box.home / ".local/share/uv/tools/ai-auto-diagnostics"
    box.link = box.home / ".local/bin/autodiag"
    (box.env / "bin").mkdir(parents=True)
    box.link.parent.mkdir(parents=True)
    (box.env / "bin/python").symlink_to(python)
    _write_exe(box.env / "bin/autodiag", f"#!/bin/sh\necho autodiag {__version__}\n")
    box.link.symlink_to(box.env / "bin/autodiag")
    receipt(box)
    box.pypi, box.asked = __version__, []

    def urlopen(request, timeout=None):
        box.asked.append(request)
        if isinstance(box.pypi, Exception):
            raise box.pypi
        return io.BytesIO(json.dumps({"info": {"version": box.pypi}}).encode())

    monkeypatch.setattr(pi_update.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(pi_update, "installed_env", lambda: box.env)
    monkeypatch.setattr(control, "boot_id", lambda: (state / "boot").read_text())
    monkeypatch.setattr(pi, "say", lambda text: None)

    def start_over(env):  # the installed version goes on, in this process
        monkeypatch.setattr(pi_update, "__version__", installed(box))

    monkeypatch.setattr(pi_update, "_start_over", start_over)
    return box


def receipt(box, pin=""):  # noqa: F811
    (box.env / "uv-receipt.toml").write_text(RECEIPT.format(link=box.link, pin=pin))


def installed_by_hand(box):  # noqa: F811
    """`uv tool install --force` makes the whole environment anew."""
    (box.env / "pyvenv.cfg").unlink(missing_ok=True)
    (box.env / "pyvenv.cfg").write_text("home = /usr/bin\n")
    receipt(box)


def setup(box, capsys, config=ON, *argv):  # noqa: F811
    set_config(box, config)
    assert run(capsys, "install", *argv)[0] == 0
    (box.tmp / "calls.log").unlink()


def look(capsys) -> str:
    """One look of the update service, in the same boot."""
    assert pi_update.main(["look"]) == 0
    return capsys.readouterr().out.strip()


def next_boots_look(box, capsys) -> str:  # noqa: F811
    """The look of a later boot, without that boot's services."""
    (box.state / "boot").write_text((box.state / "boot").read_text() + "+")
    return look(capsys)


def forced(box, services=True) -> str:  # noqa: F811
    """The command that puts the newest over a uv install that uv would keep."""
    command = "uv tool install --force --refresh-package ai-auto-diagnostics 'ai-auto-diagnostics[voice]'"
    if services:  # by its path, and `pi install` leaves a watcher that runs on the old code
        command += f" && {box.env}/bin/autodiag pi install && systemctl --user restart {pi.DRIVE_UNIT}"
    return command


def installed(box) -> str | None:  # noqa: F811
    """What the user's `autodiag` says it is; None when it doesn't run."""
    if not box.link.exists():
        return None
    r = subprocess.run([str(box.link), "--version"], capture_output=True, text=True)
    return r.stdout.split()[-1] if r.returncode == 0 else None


def boot(box, capsys):  # noqa: F811
    """A reboot: nothing runs any more, then systemd starts the services."""
    (box.state / "boot").write_text((box.state / "boot").read_text() + "+")
    for f in [*box.state.glob("autodiag-*"), *box.state.glob("tmux")]:
        f.unlink()
    for unit in (pi.DRIVE_UNIT, pi.SERVE_UNIT, pi.AGENT_UNIT, pi.UPDATE_UNIT):
        if (box.units / unit).exists():
            pi._systemctl("start", unit)
    return run(capsys, "boot")[1]["details"]


def told(capsys) -> dict:
    return run(capsys, "status")[1]["details"]["updates"]


def log_lines() -> list[str]:
    return pi.log_path().read_text().splitlines() if pi.log_path().exists() else []


@pytest.fixture
def drive(car_pi):
    """drive(): a drive runs from now on; drive.end() ends it."""
    running = []

    def start():
        argv = [sys.executable, "-c", "import time; time.sleep(120)", "autodiag", "log", "test_drive_0800"]
        p = subprocess.Popen(argv)
        running.append(p)
        log = str(car_pi.data / "unfiled" / "x" / "logs" / "x.csv")
        st = {"started": "2026-01-01 08:00:00", "log_pid": p.pid, "log": log, "boot_id": control.boot_id()}
        control.save(car_pi.data, st)

    def end():
        for p in running:
            p.kill()
            p.wait()

    start.end = end
    yield start
    end()


# --- look --------------------------------------------------------------------------------------------------------
def test_nothing_newer(car_pi, capsys):
    setup(car_pi, capsys)
    assert look(capsys) == "up to date"
    assert not any(c.startswith("uv ") for c in calls(car_pi))
    got = told(capsys)
    assert got["version"] == __version__ and got["result"] == "up to date" and got["looked"]
    assert got["waiting"] is None and got["failed"] is None
    assert log_lines() == []


def test_the_question_to_pypi_says_nothing_about_anyone(car_pi, capsys):
    setup(car_pi, capsys)
    look(capsys)
    (asked,) = car_pi.asked
    assert asked.full_url == "https://pypi.org/pypi/ai-auto-diagnostics/json" and asked.data is None
    assert dict(asked.header_items()) == {"User-agent": "autodiag", "Accept": "application/json"}


@pytest.mark.parametrize("error", [urllib.error.URLError("no route"), TimeoutError(), ValueError("not JSON")])
def test_offline_is_normal(car_pi, capsys, error):
    setup(car_pi, capsys)
    car_pi.pypi = error
    assert look(capsys) == "offline, or PyPI didn't answer."
    got = told(capsys)
    assert got["failed"] is None and "offline" in got["result"]
    car_pi.pypi = NEW
    assert look(capsys) == f"updated to {NEW}"


def test_the_look_waits_for_internet_and_the_clock(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    waits = []
    monkeypatch.setattr(pi, "wait_online", lambda: waits.append("online") or True)
    monkeypatch.setattr(pi, "wait_clock", lambda: waits.append("clock"))
    look(capsys)
    assert waits == ["online", "clock"]


@pytest.mark.parametrize(
    ("a", "b", "want"),
    [("0.10.0", "0.9.9", True), ("0.7.0", "0.7.0", False), ("0.7", "0.7.0", False), ("1.0rc1", "0.9", False)],
)
def test_newer(a, b, want):
    assert pi_update.newer(a, b) is want


# --- the whole way -----------------------------------------------------------------------------------------------
def test_a_new_version_reaches_the_pi_by_itself(car_pi, capsys):
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    before = (car_pi.env / "uv-receipt.toml").read_text()
    assert look(capsys) == f"updated to {NEW}"
    assert installed(car_pi) == NEW
    assert (car_pi.env / "uv-receipt.toml").read_text() == before  # the extras, among other things
    log = calls(car_pi)
    uv = [c for c in log if c.startswith("uv ")]
    assert uv[-1] == "uv tool upgrade --offline ai-auto-diagnostics"
    assert uv[-2] == "uv tool upgrade ai-auto-diagnostics"  # in the stage folder
    after = log[log.index(uv[-1]) :]
    assert f"systemctl --user restart {pi.DRIVE_UNIT}" in after and f"systemctl --user restart {pi.SERVE_UNIT}" in after
    assert not any(pi.AGENT_UNIT in c and ("restart" in c or "stop" in c) for c in log)
    assert not any(c.startswith("tmux") for c in log)
    done = [ln for ln in log_lines() if "updated" in ln]
    assert len(done) == 1 and f"updated {__version__} -> {NEW}" in done[0]
    assert not pi_update.stage().exists() and not pi_update.ready_path().exists()
    assert told(capsys)["result"] == f"updated to {NEW}"


def test_the_download_leaves_the_users_command_alone(car_pi, capsys, drive):
    """uv replaces the commands its receipt names: the copy must not name the real ones."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    assert installed(car_pi) == __version__ and car_pi.link.resolve() == (car_pi.env / "bin/autodiag").resolve()
    staged = (pi_update.stage_env() / "uv-receipt.toml").read_text()
    assert str(car_pi.link) not in staged and 'extras = ["voice"]' in staged


def test_a_receipt_it_cannot_change_stops_the_download(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.env / "uv-receipt.toml").write_text("[tool]\n")
    look(capsys)
    assert not any(c.startswith("uv ") for c in calls(car_pi))
    assert "uv tool install --force" in told(capsys)["failed"]["fix"]


# --- a drive -----------------------------------------------------------------------------------------------------
def test_during_a_drive_it_only_downloads_and_switches_after_it(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    assert look(capsys) == f"{NEW} is downloaded and waits: a drive is running."
    assert installed(car_pi) == __version__
    assert not any("restart" in c or "--offline" in c for c in calls(car_pi))
    assert told(capsys)["waiting"] == {
        "version": NEW,
        "why": "a drive is running.",
        "unfinished": False,
        "next": f"The next boot switches to {NEW}, or `autodiag pi update` once the drive has ended.",
    }
    main(["pi", "status"])
    assert f"waiting: {NEW} is downloaded; a drive is running." in capsys.readouterr().out
    downloads = sum(c == "uv tool upgrade ai-auto-diagnostics" for c in calls(car_pi))
    look(capsys)  # still driving: nothing is downloaded again
    assert sum(c == "uv tool upgrade ai-auto-diagnostics" for c in calls(car_pi)) == downloads == 1
    drive.end()
    assert look(capsys) == f"updated to {NEW}" and installed(car_pi) == NEW
    assert told(capsys)["waiting"] is None


def test_power_goes_with_the_drive_and_the_next_boot_switches_offline(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    (car_pi.tmp / "calls.log").unlink()
    details = boot(car_pi, capsys)
    assert details["started"] is True and details["upgraded"] is True
    assert told(capsys)["result"] == f"updated to {NEW}"  # not what the look before the boot said
    log = calls(car_pi)
    assert installed(car_pi) == NEW
    # before the watcher was up, which start marks after the ExecStartPre line
    assert log[0] == f"systemctl --user start {pi.DRIVE_UNIT}" and "uv tool upgrade --offline" in "\n".join(log)
    assert sum("--offline" in c for c in log) == 1
    assert (car_pi.state / pi.DRIVE_UNIT).exists()


def test_a_drive_that_starts_just_then_waits_for_the_switch(car_pi, capsys, monkeypatch):
    """`drive start` takes the lock the switch holds, so its logger starts from whole files."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    lock = car_pi.data / "unfiled" / unfiled.LOCK
    hook = car_pi.tmp / "hook"
    hook.write_text(f'cat "{lock}" > "{car_pi.state}/holder"\n')
    monkeypatch.setenv("FAKE_UV_HOOK", str(hook))
    assert look(capsys) == f"updated to {NEW}"
    assert (car_pi.state / "holder").read_text().isdigit()  # held, by the switch, while the files were being replaced
    with unfiled.filing_lock(car_pi.data, 0.3) as free:
        assert free


def test_drive_start_waits_for_a_switch_and_keeps_the_next_one_off(car_pi, capsys):
    setup(car_pi, capsys)
    look(capsys)
    pi_update.forget_download()  # (makes the lock)
    began = threading.Event()
    with pi_update._switching(0):

        def start():
            with pi_update.no_switch("The drive starts"):
                began.set()

        t = threading.Thread(target=start)
        t.start()
        assert not began.wait(0.6)
    assert began.wait(5)
    t.join()
    assert "The drive starts right after" in capsys.readouterr().err
    with pi_update.no_switch("The drive starts"), pi_update._switching(0) as ours:
        assert not ours


def test_drive_start_goes_on_where_updates_were_never_used(car_pi, capsys):
    with pi_update.no_switch("The drive starts"):
        assert not pi_update.folder().exists()


@pytest.mark.parametrize("what", ["starting", "adapter", "unreadable"])
def test_other_reasons_to_wait(car_pi, capsys, monkeypatch, what):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    if what == "unreadable":
        control.state_path(car_pi.data).write_text("{")
        assert "can't be read" in look(capsys)
    elif what == "starting":
        with unfiled.filing_lock(car_pi.data, 0.3):
            assert "a drive is being started or filed" in look(capsys)
    else:
        with pi_update.PortLock(pi_update.home.adapter_lock_path(car_pi.data)):
            assert "another command is using the adapter" in look(capsys)
    assert installed(car_pi) == __version__ and (car_pi.state / pi.DRIVE_UNIT).exists()


def test_the_phone_servers_restart_never_switches_under_a_running_watcher(car_pi, capsys, drive):
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    pi._systemctl("restart", pi.SERVE_UNIT)
    assert installed(car_pi) == __version__


# --- versions that can't be had --------------------------------------------------------------------------------
def test_a_release_that_does_not_start_is_never_switched_to(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "broken").touch()
    assert "doesn't start on this Pi (ImportError: no such thing)" in look(capsys)
    assert installed(car_pi) == __version__ and not pi_update.ready_path().exists()
    failed = told(capsys)["failed"]
    assert failed["version"] == NEW and failed["fix"]
    main(["pi", "status"])
    assert "last failure: 99.1.0 doesn't start" in capsys.readouterr().out
    n = len(calls(car_pi))
    assert "tried in this boot" in look(capsys)
    assert not any(c.startswith("uv ") for c in calls(car_pi)[n:])
    assert sum("FAILED" in ln for ln in log_lines()) == 1
    (car_pi.state / "broken").unlink()
    (car_pi.state / "boot").write_text("boot-2")
    assert look(capsys) == f"updated to {NEW}"
    assert told(capsys)["failed"] is None


def test_a_pinned_install_says_how_to_unpin_it(car_pi, capsys):
    receipt(car_pi, pin=f', specifier = "=={__version__}"')
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    assert "installed as a fixed version" in look(capsys)
    failed = told(capsys)["failed"]
    assert failed["fix"] == "Install it again: " + forced(car_pi)
    assert installed(car_pi) == __version__


def test_a_release_uv_does_not_take_says_both_reasons(car_pi, capsys):
    """PyPI shows a release some minutes before uv can get it, and some releases don't suit this Pi at all."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    said = look(capsys)
    assert "a few minutes" in said and "may need a newer Python" in said
    assert told(capsys)["failed"]["version"] == NEW
    (car_pi.state / "uv-gets").write_text(NEW)
    assert next_boots_look(car_pi, capsys) == f"updated to {NEW}"


def test_a_download_that_fails_is_tried_at_the_next_boot(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL", "connection lost")
    said = look(capsys)
    assert said.startswith(
        f"The Pi has no internet, or it is too slow or dropped out, so {NEW} couldn't be downloaded."
    )
    assert said.endswith("Details: error: connection lost.")
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert next_boots_look(car_pi, capsys) == f"updated to {NEW}"


NO_SPACE = "failed to write to file `x.whl`: No space left on device (os error 28)"


@pytest.mark.parametrize(
    ("uv", "lead", "fix"),
    [
        (NO_SPACE, "The Pi's disk is full, so", "Free some space"),
        ("dns error: failed to lookup address information", "The Pi has no internet, or it", "internet"),
        ("invalid peer certificate: Expired (error sending request)", "The Pi couldn't make a secure", "`date`"),
        ("Failed to download. Try increasing UV_HTTP_TIMEOUT (current value: 30s).", "The Pi has no inter", "internet"),
        ("request or response body error: error reading a body", "The Pi has no internet, or it", "internet"),
        ("HTTP status server error (503)", f"The new version {NEW} couldn't be downloaded.", "autodiag pi update"),
    ],
)
def test_a_failed_download_says_why_in_plain_words_first(car_pi, capsys, monkeypatch, uv, lead, fix):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL", uv)
    said = look(capsys)
    assert said.startswith(lead) and "UV_HTTP" not in said
    assert said.endswith(f"Details: error: {uv}.") or "UV_HTTP" in uv
    assert fix in told(capsys)["failed"]["fix"]


def test_details_leave_out_links_for_programmers(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    link = "https://docs.rs/rustls/latest/rustls/manual/_03_howto/index.html#unexpected-eof"
    monkeypatch.setenv("FAKE_UV_FAIL", f"peer closed connection without sending TLS close_notify: {link}")
    said = look(capsys)
    assert said.endswith("Details: error: peer closed connection without sending TLS close_notify.")


def test_a_download_that_fills_the_disk_is_taken_away(car_pi, capsys, monkeypatch):
    """A drive log needs the space. And it isn't fetched again in the same boot, only to fail again."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (pi_update.folder() / "uv").mkdir(parents=True)
    monkeypatch.setenv("FAKE_UV_FAIL", NO_SPACE)
    look(capsys)
    assert not pi_update.stage().exists() and not (pi_update.folder() / "uv").exists()
    assert "tried in this boot" in look(capsys)
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert run(capsys, "update")[0] == 0 and installed(car_pi) == NEW


def test_a_switch_that_takes_too_long_is_not_called_no_internet(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL_SWITCH", "/usr/bin/uv: timed out after 200 s")
    assert look(capsys).startswith(f"It took too long, so {NEW} couldn't be installed.")


def test_no_switch_begins_on_a_full_disk(car_pi, capsys, monkeypatch, drive):
    """It could take the old version away and have no room for the new one."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    monkeypatch.setattr(pi_update.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    (car_pi.state / pi.DRIVE_UNIT).unlink()
    n = len(calls(car_pi))
    assert "disk is full" in pi_update.switch()
    assert not any("--offline" in c for c in calls(car_pi)[n:]) and pi_update.ready_path().exists()


@pytest.fixture
def full(monkeypatch):
    """A disk without a byte left: no state can be written."""

    def no_room(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    def on():
        monkeypatch.setattr(pi_update.control, "write_state", no_room)
        monkeypatch.setattr(pi_update.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))

    return on


def test_a_full_disk_shows_in_status_now(car_pi, capsys, monkeypatch, full):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL", "connection lost")
    look(capsys)
    full()
    pi_update.main(["look"])
    assert "disk is full" in "".join(capsys.readouterr())
    assert run(capsys, "status")[1]["details"]["disk_full"] is True
    main(["pi", "status"])
    text = capsys.readouterr().out
    assert "the Pi's disk is full now" in text and "last failure" not in text and "last look" not in text


def test_by_hand_on_a_full_disk(car_pi, capsys, full):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    full()
    rc, err = run(capsys, "update")
    assert rc == 2 and err["error"] == "update_failed"
    assert err["cause"] == "The Pi's disk is full." and "Free some space" in err["fix"]


def test_a_disk_that_fills_up_after_the_download_is_why_it_was_not_installed(car_pi, capsys, monkeypatch, full):
    """No switch begins when its state can't be written. And drive logs need the room the download takes."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setattr(pi_update, "_switch_now", lambda: None)
    look(capsys)
    full()
    assert f"The Pi's disk is full, so {NEW} couldn't be installed." in look(capsys)
    assert installed(car_pi) == __version__ and not pi_update.ready_path().exists()
    assert not pi_update.stage().exists() and not (pi_update.folder() / "uv").exists()


def test_a_disk_without_room_for_a_lock_is_cleared_too(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    real, room = pi_update.PortLock.acquire, lambda: not pi_update.stage().exists()

    def acquire(self):
        if not room():
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self)

    monkeypatch.setattr(pi_update.PortLock, "acquire", acquire)
    monkeypatch.setattr(pi_update.shutil, "disk_usage", lambda p: SimpleNamespace(free=10**9 if room() else 0))
    assert f"The Pi's disk is full, so {NEW} couldn't be installed." in look(capsys)
    assert not pi_update.stage().exists() and not (pi_update.folder() / "uv").exists()
    assert "tried in this boot" in look(capsys)  # not fetched again and again


def test_a_switch_that_ran_out_of_space_leaves_no_download(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL_SWITCH", NO_SPACE)
    assert look(capsys).startswith(f"The Pi's disk is full, so {NEW} couldn't be installed.")
    assert not pi_update.stage().exists() and not (pi_update.folder() / "uv").exists()
    assert "disk is full" in told(capsys)["failed"]["why"]


def test_a_look_leaves_a_download_by_hand_alone_on_a_full_disk(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    pi_update.stage().mkdir(parents=True)
    monkeypatch.setattr(pi_update.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    with pi_update._updating() as ours:
        assert ours and look(capsys) == "another update is running"
    assert pi_update.stage().exists()


def test_a_half_done_switch_keeps_its_repair_on_a_full_disk(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    monkeypatch.setattr(pi_update.shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    look(capsys)
    assert pi_update.ready_path().exists() and pi_update.stage().exists()


def test_updates_can_be_turned_off_on_a_full_disk(car_pi, capsys, drive, full):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    full()
    set_config(car_pi, "")
    assert run(capsys, "install")[0] == 0
    assert not pi_update.stage().exists() and not (car_pi.units / pi.UPDATE_UNIT).exists()


def test_status_does_not_call_a_disk_with_room_full(car_pi, capsys):
    setup(car_pi, capsys)
    assert run(capsys, "status")[1]["details"]["disk_full"] is False


@pytest.mark.parametrize("wrapped", [True, False])
def test_a_certificate_failure_names_the_clock(car_pi, capsys, wrapped):
    setup(car_pi, capsys)
    bad = ssl.SSLCertVerificationError(1, "certificate verify failed: certificate is not yet valid")
    car_pi.pypi = urllib.error.URLError(bad) if wrapped else bad
    said = look(capsys)
    assert "secure connection" in said and "clock" in said and "offline" not in said
    assert told(capsys)["result"] == said
    err = run(capsys, "update")[1]
    assert "clock" in err["cause"] and "`date`" in err["fix"]


def test_no_uv(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.bin / "uv").unlink()
    assert look(capsys) == "uv was not found."
    assert "docs.astral.sh/uv" in told(capsys)["failed"]["fix"]


def test_a_switch_that_fails_leaves_the_old_version_and_the_watcher_running(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL_SWITCH", "disk full")
    assert f"{NEW} couldn't be installed. Details: error: disk full." in look(capsys)
    assert installed(car_pi) == __version__ and (car_pi.state / pi.DRIVE_UNIT).exists()
    assert not pi_update.ready_path().exists()  # not again at every start of a service
    assert "tried in this boot" in look(capsys)
    assert "disk full" in told(capsys)["failed"]["why"]


def test_a_switch_uv_did_not_finish_is_not_taken_for_done(car_pi, capsys):
    """The new autodiag answers, but uv failed after it: what it needs may be missing."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    assert "rich isn't there" in look(capsys)
    assert installed(car_pi) == NEW and (car_pi.state / pi.DRIVE_UNIT).exists()
    st = json.loads(pi_update.state_path().read_text())
    assert st["switching"] == __version__ and pi_update.ready_path().exists() and pi_update.stage().exists()
    assert "uv tool install --force" in told(capsys)["failed"]["fix"]
    for _ in range(4):  # the watcher that restarts every 10 seconds
        pi._systemctl("restart", pi.DRIVE_UNIT)
    assert sum("--offline" in c for c in calls(car_pi)) == 2 + 1 + 1  # plain and --reinstall, then two more tries
    (car_pi.state / "half").unlink()
    boot(car_pi, capsys)
    assert "switching" not in json.loads(pi_update.state_path().read_text())
    assert f"updated {__version__} -> {NEW}" in "\n".join(log_lines())


def test_a_half_done_switch_that_must_wait_keeps_its_repair(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    (car_pi.state / "half").unlink()
    drive()
    look(capsys)
    assert pi_update.ready_path().exists()
    drive.end()
    assert look(capsys) == f"updated to {NEW}"
    assert "switching" not in json.loads(pi_update.state_path().read_text())


INFO = ("INSTALLER", "METADATA", "RECORD", "WHEEL")  # the order uv takes them away in


def packages(box) -> Path:  # noqa: F811
    """The installed autodiag and a package it needs, as uv keeps them."""
    site = box.env / "lib/python3.13/site-packages"
    for name in ("ai_auto_diagnostics", "madeup_dep"):
        info = site / f"{name}-{__version__}.dist-info"
        info.mkdir(parents=True)
        for f in INFO:
            (info / f).write_text(f"{info.name}/RECORD,,\n")
    return site


@pytest.mark.parametrize("gone", [1, 2, 3, 4])
@pytest.mark.parametrize("package", ["ai_auto_diagnostics", "madeup_dep"])
@pytest.mark.parametrize("by", ["boot", "look", "update"])
def test_a_switch_stopped_while_an_old_version_goes_is_repaired(car_pi, capsys, drive, package, gone, by):
    """After its RECORD and before its folder is gone, uv can't take it away any more, and stops at it for ever."""
    setup(car_pi, capsys)
    site = packages(car_pi)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    for f in INFO[:gone]:
        (site / f"{package}-{__version__}.dist-info" / f).unlink()
    pi_update._remember(switching=__version__)
    if by == "boot":
        boot(car_pi, capsys)
    elif by == "look":
        look(capsys)
    else:
        assert run(capsys, "update")[0] == 0
    names = [f"ai_auto_diagnostics-{NEW}.dist-info", f"madeup_dep-{NEW}.dist-info"]
    assert installed(car_pi) == NEW and sorted(p.name for p in site.iterdir()) == names
    assert told(capsys)["waiting"] is None and told(capsys)["failed"] is None
    assert "switching" not in json.loads(pi_update.state_path().read_text())


@pytest.mark.parametrize("record", [None, b"", b"a/b.py,sha256=x,1\na/c.py,sha2", b"\0" * 20, b"\xff\xfe,,\n"])
def test_a_leftover_from_an_earlier_switch_does_not_stop_the_next_one(car_pi, capsys, record):
    """A power cut can also leave a RECORD empty, cut short or full of nothing."""
    setup(car_pi, capsys)
    site = packages(car_pi)
    for info in (site / "ai_auto_diagnostics-0.0.1.dist-info", site / "madeup_dep-0.0.1.dist-info"):
        info.mkdir()
        if record is not None:
            (info / "RECORD").write_bytes(record)
    car_pi.pypi = NEW
    assert look(capsys) == f"updated to {NEW}"
    assert not list(site.glob("*-0.0.1.dist-info"))


def test_uv_stopped_in_its_first_try_does_not_stop_the_second(car_pi, capsys, monkeypatch):
    """Only uv is stopped, and the switch goes on: what uv left of the old version must not fail its second try."""
    setup(car_pi, capsys)
    site = packages(car_pi)
    car_pi.pypi = NEW
    hook = car_pi.tmp / "hook"
    hook.write_text(
        'if [ ! -e "$FAKE_STATE/once" ]; then touch "$FAKE_STATE/once"; '
        'rm "$env"/lib/python*/site-packages/*.dist-info/RECORD; exit 137; fi\n'
    )
    monkeypatch.setenv("FAKE_UV_HOOK", str(hook))
    assert look(capsys) == f"updated to {NEW}"
    assert sorted(p.name for p in site.iterdir()) == [
        f"ai_auto_diagnostics-{NEW}.dist-info",
        f"madeup_dep-{NEW}.dist-info",
    ]
    assert told(capsys)["failed"] is None


def test_only_a_leftovers_own_folder_goes(car_pi, capsys, tmp_path):
    site = packages(car_pi)
    (site / "autodiag").mkdir()
    (tmp_path / "mine").mkdir()
    (site / "linked-1.0.dist-info").symlink_to(tmp_path / "mine")
    before = sorted(site.iterdir())
    pi_update._drop_leftovers(car_pi.env)
    assert sorted(site.iterdir()) == before and (tmp_path / "mine").exists()


def test_the_printed_fix_run_by_hand_clears_the_failure_at_once(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    got = told(capsys)
    assert got["waiting"] and got["failed"]
    monkeypatch.setattr(pi_update, "__version__", NEW)
    got = told(capsys)
    assert got["waiting"] and got["failed"]  # the new autodiag runs, but what it needs isn't all there
    installed_by_hand(car_pi)
    got = told(capsys)
    assert got["waiting"] is None and got["failed"] is None and "couldn't" not in got["result"]


def test_an_upgrade_by_hand_that_changes_nothing_leaves_the_repair(car_pi, capsys, monkeypatch):
    """`uv tool upgrade` writes its receipt again with "Nothing to upgrade", which mends nothing."""
    setup(car_pi, capsys)
    (car_pi.env / "pyvenv.cfg").write_text("home = /usr/bin\n")
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    receipt(car_pi)
    monkeypatch.setattr(pi_update, "__version__", NEW)
    assert told(capsys)["waiting"] and told(capsys)["failed"]
    (car_pi.state / "half").unlink()
    boot(car_pi, capsys)
    assert f"updated {__version__} -> {NEW}" in "\n".join(log_lines())


@pytest.mark.parametrize("by", ["boot", "look", "update in a drive"])
def test_the_printed_fix_lasts(car_pi, capsys, monkeypatch, drive, by):
    """What was downloaded may be what was wrong, so a version installed by hand isn't repaired from it."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    _write_exe(car_pi.env / "bin/autodiag", f"#!/bin/sh\necho autodiag {NEW}\n")
    installed_by_hand(car_pi)
    monkeypatch.setattr(pi_update, "__version__", NEW)
    monkeypatch.setenv("FAKE_UV_FAIL_SWITCH", "1")
    if by == "boot":
        boot(car_pi, capsys)
    elif by == "look":
        assert look(capsys) == "up to date"
    else:
        drive()
        assert run(capsys, "update")[0] == 0
    st = json.loads(pi_update.state_path().read_text())
    assert told(capsys)["waiting"] is None and told(capsys)["failed"] is None
    assert not st.get("switching") and not st.get("failed")


def test_an_even_newer_version_by_hand_ends_a_half_done_switch(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    _write_exe(car_pi.env / "bin/autodiag", "#!/bin/sh\necho autodiag 99.2.0\n")
    installed_by_hand(car_pi)
    monkeypatch.setattr(pi_update, "__version__", "99.2.0")
    assert told(capsys)["failed"] is None and told(capsys)["waiting"] is None
    rc, out = run(capsys, "update")
    assert rc == 0 and out["details"]["said"] == "up to date"
    assert "switching" not in json.loads(pi_update.state_path().read_text())


def test_a_failure_of_a_newer_version_stays(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = "99.2.0"
    monkeypatch.setenv("FAKE_UV_FAIL", "connection lost")
    look(capsys)
    monkeypatch.setattr(pi_update, "__version__", NEW)
    assert told(capsys)["failed"]["version"] == "99.2.0"


def test_the_users_own_install_after_a_cut_stays(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    (car_pi.state / "half").unlink()
    _write_exe(car_pi.env / "bin/autodiag", "#!/bin/sh\necho autodiag 99.2.0\n")
    boot(car_pi, capsys)
    assert installed(car_pi) == "99.2.0" and not pi_update.ready_path().exists()
    assert "switching" not in json.loads(pi_update.state_path().read_text())


def test_a_failed_switch_to_an_older_pick_is_not_repeated_in_the_same_boot(car_pi, capsys, monkeypatch):
    """PyPI has 99.2.0, but 99.1.0 is the newest that suits this Pi."""
    setup(car_pi, capsys)
    car_pi.pypi = "99.2.0"
    monkeypatch.setenv("FAKE_UV_FAIL_SWITCH", "disk full")
    look(capsys)
    n = len(calls(car_pi))
    assert "tried in this boot" in look(capsys)
    assert not any("uv " in c or "restart" in c for c in calls(car_pi)[n:])


def test_what_install_only_says_is_kept(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_SERVER_DIES", "1")
    assert main(["pi", "update"]) == 0
    text = capsys.readouterr().out
    assert "phone server: it isn't running (failed)" in text and "set up and running" not in text
    failed = told(capsys)["failed"]
    assert pi.SERVE_UNIT in failed["fix"]
    monkeypatch.delenv("FAKE_SERVER_DIES")
    run(capsys, "install")
    assert told(capsys)["failed"] is None  # the fix clears it


@pytest.mark.parametrize("unit", [pi.DRIVE_UNIT, pi.SERVE_UNIT])
def test_a_new_version_whose_service_keeps_stopping_is_no_good_update(car_pi, capsys, monkeypatch, unit):
    """It exits at once, and systemd starts it again every 10 seconds."""
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_WATCHER_LOOPS" if unit == pi.DRIVE_UNIT else "FAKE_SERVER_LOOPS", "1")
    assert main(["pi", "update"]) == 0
    text = capsys.readouterr().out
    assert (
        f"Updated autodiag from {__version__} to {NEW}." in text
        and "stopped by itself" in text
        and "set up and running" not in text
    )
    assert f"journalctl --user -u {unit} -n 20" in text
    assert "stopped by itself" in told(capsys)["failed"]["why"]


def test_trouble_found_while_catching_up_outlives_up_to_date(car_pi, capsys, monkeypatch):
    """The new version came by `uv tool upgrade`, or the boot did the switch: nothing newer is out."""
    setup(car_pi, capsys)
    pi_update._remember(switched=__version__)
    monkeypatch.setenv("FAKE_WATCHER_LOOPS", "1")
    assert main(["pi", "update"]) == 0
    text = capsys.readouterr().out
    assert "up to date" in text and "stopped by itself" in text and "journalctl" in text
    look(capsys)
    assert "stopped by itself" in told(capsys)["failed"]["why"]
    monkeypatch.delenv("FAKE_WATCHER_LOOPS")
    assert told(capsys)["failed"] is None  # it runs again: said at once, not after the next look
    look(capsys)
    assert told(capsys)["failed"] is None  # it runs again


def test_by_hand_the_json_says_what_failed_after_the_switch(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_WATCHER_LOOPS", "1")
    out = run(capsys, "update")[1]["details"]
    assert out["upgraded"] is True and "stopped by itself" in out["failed"]["why"]


def test_a_slow_answer_never_means_a_switch_during_a_drive(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    monkeypatch.setattr(pi_update, "version_of", lambda *a, **k: (None, "timed out"))
    assert "a drive is running" in pi_update.switch()
    assert installed(car_pi) == __version__


def test_a_receipt_uv_wrote_in_other_words_is_still_repaired(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "half").touch()
    look(capsys)
    (car_pi.state / "half").unlink()
    path = car_pi.env / "uv-receipt.toml"
    path.write_text("# another uv\n" + path.read_text())
    boot(car_pi, capsys)
    assert f"updated {__version__} -> {NEW}" in "\n".join(log_lines())


@pytest.mark.parametrize("error", [pi.UserError("systemctl_failed", "No bus.", "Check it."), KeyError("bug")])
def test_a_version_whose_services_fail_still_gets_the_next_one(car_pi, capsys, monkeypatch, error):
    setup(car_pi, capsys)
    pi_update._remember(switched=__version__)

    def install(*a, **k):
        raise error

    with monkeypatch.context() as m:
        m.setattr(pi, "install", install)
        assert "The services weren't set up" in look(capsys)  # nothing newer: it stays the failure
        assert "The services weren't set up" in told(capsys)["failed"]["why"]
        car_pi.pypi = NEW
        assert look(capsys) == f"updated to {NEW}"  # (the new version's install works)
    assert told(capsys)["failed"] is None


def test_the_fix_of_failed_services_clears_the_failure(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    pi_update._remember(switched=__version__)
    with monkeypatch.context() as m:
        m.setattr(pi_update, "finish", lambda: 1 / 0)
        look(capsys)
    run(capsys, "install")
    assert told(capsys)["failed"] is None


def test_an_install_whose_restart_switches_leaves_the_rest_to_the_new_version(car_pi, capsys, drive):
    setup(car_pi, capsys, "[pi]\nserve = true\n", "--no-drive")
    car_pi.pypi = NEW
    drive()
    run(capsys, "update")
    drive.end()
    run(capsys, "install", "--no-drive")
    assert installed(car_pi) == NEW
    assert json.loads(pi_update.state_path().read_text())["switched"] == NEW
    assert boot(car_pi, capsys)["upgraded"] is True


# --- power cuts ----------------------------------------------------------------------------------------------------
class PowerCut(BaseException):
    pass


@pytest.mark.parametrize("when", ["download", "before_ready", "before_switch", "before_finish", "in_install"])
def test_power_lost_between_steps(car_pi, capsys, monkeypatch, when):
    setup(car_pi, capsys)
    car_pi.pypi = NEW

    def cut(*a, **k):
        raise PowerCut

    with monkeypatch.context() as m:
        if when == "download":
            real = pi_update._uv
            m.setattr(pi_update, "_uv", lambda *a, **k: cut() if a[1] == "upgrade" else real(*a, **k))
        elif when == "before_ready":
            m.setattr(pi_update.os, "sync", cut)
        elif when == "before_switch":
            m.setattr(pi_update, "_switch_now", cut)
        elif when == "before_finish":
            m.setattr(pi_update, "_finish_as_new", cut)
        else:  # the new version's services are half written
            m.setattr(pi_update, "_finish_as_new", lambda env: (car_pi.units / pi.UPDATE_UNIT).unlink() or cut())
        with pytest.raises(PowerCut):
            pi_update.look()
    assert installed(car_pi) == (__version__ if when in ("download", "before_ready", "before_switch") else NEW)
    details = boot(car_pi, capsys)
    assert details["started"] is True
    look(capsys)
    assert installed(car_pi) == NEW
    assert (car_pi.units / pi.UPDATE_UNIT).exists()
    st = json.loads(pi_update.state_path().read_text())
    assert "switched" not in st and "switching" not in st and not pi_update.ready_path().exists()


def test_downloads_cut_short_by_the_power_are_fetched_again(car_pi, capsys):
    setup(car_pi, capsys)
    half = pi_update.folder() / "uv" / "rich-half-written"
    half.parent.mkdir(parents=True)
    half.touch()
    pi_update._remember(downloading=True)
    car_pi.pypi = NEW
    assert look(capsys) == f"updated to {NEW}" and not half.exists()
    assert "downloading" not in json.loads(pi_update.state_path().read_text())


@pytest.mark.parametrize("config", [ON + "serve = true\n", "[pi]\nserve = true\n"])
def test_an_install_by_hand_that_a_cut_stopped_is_finished_at_boot(car_pi, capsys, monkeypatch, config):
    set_config(car_pi, config)
    real = pi._systemctl

    def systemctl(*a, **k):
        if a == ("enable", pi.SERVE_UNIT):
            raise PowerCut
        return real(*a, **k)

    with monkeypatch.context() as m:
        m.setattr(pi, "_systemctl", systemctl)
        with pytest.raises(PowerCut):
            run(capsys, "install")
    boot(car_pi, capsys)
    assert (car_pi.units / pi.WANTS / pi.SERVE_UNIT).is_symlink()
    assert (car_pi.units / pi.DRIVE_UNIT).exists()


def test_a_service_disabled_while_the_set_up_keeps_failing_stays_off(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    pi_update._remember(switched=__version__)
    monkeypatch.setenv("FAKE_SYSTEMCTL_FAIL", "daemon-reload")
    look(capsys)
    monkeypatch.delenv("FAKE_SYSTEMCTL_FAIL")
    pi._systemctl("disable", "--now", pi.DRIVE_UNIT)
    look(capsys)
    assert not (car_pi.units / pi.WANTS / pi.DRIVE_UNIT).exists()


def test_a_version_marked_ready_is_no_longer_downloading(car_pi, capsys, monkeypatch):
    """A cut right after it would make the next release fetch every package again."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    real, seen = pi_update._write, []

    def write(path, data):
        if path == pi_update.ready_path():
            seen.append(json.loads(pi_update.state_path().read_text()).get("downloading"))
        real(path, data)

    monkeypatch.setattr(pi_update, "_write", write)
    look(capsys)
    assert seen == [None]


def test_a_cut_between_a_new_unit_and_its_enabling_is_not_taken_for_the_users_choice(car_pi, capsys, monkeypatch):
    """The new version brings a service: written, not enabled yet, and the power goes."""
    setup(car_pi, capsys)
    set_config(car_pi, ON + "serve = true\n")
    pi._systemctl("disable", pi.AGENT_UNIT)
    pi_update._remember(set_up="0.0.1")
    real = pi._systemctl

    def systemctl(*a, **k):
        if a[0] == "daemon-reload":
            raise PowerCut
        return real(*a, **k)

    with monkeypatch.context() as m:
        m.setattr(pi, "_systemctl", systemctl)
        (car_pi.units / pi.UPDATE_UNIT).unlink()
        with pytest.raises(PowerCut):
            pi_update.look()
    assert (car_pi.units / pi.SERVE_UNIT).exists()
    boot(car_pi, capsys)
    wants = car_pi.units / pi.WANTS
    assert (wants / pi.SERVE_UNIT).is_symlink() and (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).exists()
    assert not (wants / pi.AGENT_UNIT).is_symlink()  # that was the user's


def test_power_lost_in_the_middle_of_the_switch_is_repaired_at_the_next_boot(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    hook = car_pi.tmp / "hook"
    hook.write_text(': > "$env/uv-receipt.toml"\nkill -9 $PPID\nexit 9\n')
    monkeypatch.setenv("FAKE_UV_HOOK", str(hook))
    pi._systemctl("restart", pi.DRIVE_UNIT)
    assert installed(car_pi) is None  # nothing left to run: only the downloaded copy can repair this
    monkeypatch.delenv("FAKE_UV_HOOK")
    details = boot(car_pi, capsys)
    assert details["started"] is True and installed(car_pi) == NEW
    assert "uv tool upgrade --offline --reinstall ai-auto-diagnostics" in calls(car_pi)
    assert 'extras = ["voice"]' in (car_pi.env / "uv-receipt.toml").read_text()
    assert f"updated {__version__} -> {NEW}" in "\n".join(log_lines())


def test_a_look_that_began_before_the_boot_switch_goes_on_as_the_new_version(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    (car_pi.state / "boot").write_text("boot-2")
    monkeypatch.setattr(pi, "wait_online", lambda: pi._systemctl("restart", pi.DRIVE_UNIT) and True)
    n = len(calls(car_pi))
    assert look(capsys) == "up to date"
    assert installed(car_pi) == NEW
    assert not any(c == "uv tool upgrade ai-auto-diagnostics" for c in calls(car_pi)[n:])


# --- two at once ---------------------------------------------------------------------------------------------------
def test_two_runs_at_once(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    with pi_update._updating():
        assert look(capsys) == "another update is running"
        assert main(["pi", "update", "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["error"] == "update_running"
    assert not any(c.startswith("uv ") for c in calls(car_pi))


def test_services_that_start_together_switch_once(car_pi, capsys, drive):
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    for f in car_pi.state.glob("autodiag-*"):
        f.unlink()
    units = (pi.DRIVE_UNIT, pi.SERVE_UNIT, pi.AGENT_UNIT)
    threads = [threading.Thread(target=pi._systemctl, args=("start", u)) for u in units]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert installed(car_pi) == NEW
    assert sum("--offline" in c for c in calls(car_pi)) == 1


# --- which services ------------------------------------------------------------------------------------------------
def test_no_drive_stays_no_drive(car_pi, capsys):
    setup(car_pi, capsys, ON, "--no-drive")
    car_pi.pypi = NEW
    assert look(capsys) == f"updated to {NEW}"
    assert installed(car_pi) == NEW
    assert not (car_pi.units / pi.DRIVE_UNIT).exists() and not (car_pi.units / pi.SERVE_UNIT).exists()
    assert (car_pi.units / pi.UPDATE_UNIT).exists()


def test_the_watcher_is_restarted_even_with_its_unit_unchanged(car_pi, capsys):
    setup(car_pi, capsys)
    pi_update.finish()
    assert f"systemctl --user restart {pi.DRIVE_UNIT}" in calls(car_pi)


def test_a_watcher_the_user_disabled_stays_off(car_pi, capsys):
    setup(car_pi, capsys)
    pi._systemctl("disable", "--now", pi.DRIVE_UNIT)
    pi._systemctl("disable", pi.AGENT_UNIT)
    car_pi.pypi = NEW
    assert look(capsys) == f"updated to {NEW}"
    assert (car_pi.units / pi.DRIVE_UNIT).exists() and not (car_pi.state / pi.DRIVE_UNIT).exists()
    assert not (car_pi.units / pi.WANTS / pi.DRIVE_UNIT).exists()
    assert not (car_pi.units / pi.WANTS / pi.AGENT_UNIT).exists()
    assert told(capsys)["failed"] is None


def test_a_phone_server_and_updates_the_user_disabled_stay_off(car_pi, capsys):
    setup(car_pi, capsys, ON + "serve = true\n")
    pi._systemctl("disable", "--now", pi.SERVE_UNIT)
    pi._systemctl("disable", "--now", pi.UPDATE_UNIT)
    car_pi.pypi = NEW
    assert main(["pi", "update"]) == 0
    assert "set up and running" in capsys.readouterr().out
    assert installed(car_pi) == NEW and not (car_pi.state / pi.SERVE_UNIT).exists()
    assert not (car_pi.units / pi.WANTS / pi.SERVE_UNIT).exists()
    assert not (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).exists()
    assert told(capsys)["failed"] is None
    main(["pi", "status"])
    assert "journalctl" not in capsys.readouterr().out
    run(capsys, "install")  # by hand turns them on again
    assert (car_pi.units / pi.WANTS / pi.SERVE_UNIT).exists()


@pytest.mark.parametrize("unit", [pi.DRIVE_UNIT, pi.SERVE_UNIT])
def test_a_disabled_service_that_runs_gets_the_new_version(car_pi, capsys, unit):
    """`disable` without `--now`: it stays disabled, but its old files are gone."""
    setup(car_pi, capsys, ON + "serve = true\n")
    pi._systemctl("disable", unit)
    car_pi.pypi = NEW
    look(capsys)
    assert f"systemctl --user try-restart {unit}" in calls(car_pi)
    assert (car_pi.state / unit).exists() and not (car_pi.units / pi.WANTS / unit).exists()


def test_a_version_that_waits_says_what_switches_to_it(car_pi, capsys, drive):
    """The same with the setting off: a service's start switches, not the look."""
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    drive()
    run(capsys, "update")
    drive.end()
    want = f"The next boot switches to {NEW}, or `autodiag pi update` now."
    assert told(capsys)["waiting"] == {"version": NEW, "why": None, "unfinished": False, "next": want}
    main(["pi", "status"])
    assert f"waiting: {NEW} is downloaded. {want}" in capsys.readouterr().out
    pi_update._remember(tries={"boot": control.boot_id(), "n": pi_update.SWITCH_TRIES})
    assert told(capsys)["waiting"]["next"] == want  # also when this boot's tries are used up


def test_a_unit_changed_by_hand_stays_until_the_next_version(car_pi, capsys):
    setup(car_pi, capsys)
    look(capsys)
    unit = car_pi.units / pi.DRIVE_UNIT
    unit.write_text(unit.read_text() + "# mine\n")
    look(capsys)
    boot(car_pi, capsys)
    assert unit.read_text().endswith("# mine\n")


def test_install_adds_the_update_service_only_when_updates_are_on(car_pi, capsys):
    run(capsys, "install")
    assert not (car_pi.units / pi.UPDATE_UNIT).exists()
    set_config(car_pi, ON)
    main(["pi", "status"])
    assert "not applied yet: autodiag pi install" in capsys.readouterr().out
    out = run(capsys, "install")[1]
    assert out["details"]["updates"] is True and out["details"]["updates_problem"] is None
    assert (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink()
    # only for the next boots: starting it would be a look now
    log = [c for c in calls(car_pi) if pi.UPDATE_UNIT in c and "is-" not in c and " show " not in c]
    assert log[-1] == f"systemctl --user enable {pi.UPDATE_UNIT}" and not any("start" in c for c in log)
    service = (car_pi.units / pi.UPDATE_UNIT).read_text()
    assert "-P -m autodiag.pi_wait\n" in service and f'"AUTODIAG_HOME={car_pi.data}"' in service
    # the agent's own start waits for the network too: this one doesn't wait for that, and nothing waits for this
    assert f"After=default.target {pi.DRIVE_UNIT} {pi.SERVE_UNIT}\n" in service
    assert not any(pi.UPDATE_UNIT in (car_pi.units / u).read_text() for u in (pi.AGENT_UNIT, pi.DRIVE_UNIT))
    assert "Nice=19" in service and "Type=simple" in service
    assert "ExecStartPre" not in service  # the agent's own switch would wait for one at this priority


# 0.8.0 had a timer and a service without [Install]
TIMER_080 = "[Timer]\nOnBootSec=1min\n\n[Install]\nWantedBy=timers.target\n"
SERVICE_080 = (
    f"[Unit]\nAfter={pi.DRIVE_UNIT} {pi.AGENT_UNIT}\n"
    "[Service]\nType=oneshot\nExecStart=python -P -m autodiag.pi_update look\n"
)


def as_080(box):  # noqa: F811
    """The update's units as 0.8.0 wrote them, its timer started."""
    (box.units / pi.WANTS / pi.UPDATE_UNIT).unlink()
    (box.units / pi.UPDATE_UNIT).write_text(SERVICE_080)
    (box.units / pi.OLD_TIMER).write_text(TIMER_080)
    pi._systemctl("enable", "--now", pi.OLD_TIMER)


def no_timer(box) -> bool:  # noqa: F811
    return not list(box.units.glob("**/*.timer")) and not (box.units / pi.TIMER_WANTS).exists()


@pytest.mark.parametrize("way", ["look", "boot", "install"])
@pytest.mark.parametrize("disabled", [False, True])
def test_the_timer_of_080_goes(car_pi, capsys, way, disabled):
    """Its choice stays: also by hand, since 0.8.0's own update command for pipx disables the timer only afterwards."""
    setup(car_pi, capsys)
    as_080(car_pi)
    if disabled:
        pi._systemctl("disable", "--now", pi.OLD_TIMER)
    main(["pi", "status"])
    assert "not applied yet: autodiag pi install" in capsys.readouterr().out
    if way == "look":
        car_pi.pypi = NEW
        assert look(capsys) == f"updated to {NEW}"
    elif way == "boot":
        pi_update._remember(switched=__version__)
        assert boot(car_pi, capsys)["upgraded"] is True
    else:
        assert run(capsys, "install")[0] == 0
    assert no_timer(car_pi) and not (car_pi.state / pi.OLD_TIMER).exists()
    assert (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink() is not disabled
    assert "autodiag.pi_wait" in (car_pi.units / pi.UPDATE_UNIT).read_text()
    assert (pi.UPDATE_UNIT in pi.disabled_units()) is disabled
    main(["pi", "status"])
    assert "not applied yet" not in capsys.readouterr().out
    run(capsys, "install")  # the next one by hand turns it on, as with the others
    assert (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink()


@pytest.mark.parametrize("disabled", [False, True])
def test_a_power_cut_while_the_timer_goes(car_pi, capsys, monkeypatch, disabled):
    """After any of install's steps, the next start ends with the timer gone and the user's choice kept."""
    setup(car_pi, capsys)
    real = {"unlink": Path.unlink, "write": pi._write_unit, "link": pi._link_unit, "ctl": pi._systemctl}
    n, reached = 0, []
    while not reached:  # until a run gets to the end of install's work on the files
        n += 1
        pi_update._remember(set_up=__version__)
        pi._systemctl("enable", pi.UPDATE_UNIT)
        as_080(car_pi)
        if disabled:
            pi._systemctl("disable", "--now", pi.OLD_TIMER)
        left = [n]

        def then_cut(do, left=left):
            def step(*a, **k):
                if left[0] == 0:
                    raise PowerCut
                left[0] -= 1
                if a[0] == "daemon-reload":
                    reached.append(True)
                return do(*a, **k)

            return step

        with monkeypatch.context() as m, contextlib.suppress(PowerCut):
            m.setattr(Path, "unlink", then_cut(real["unlink"]))
            m.setattr(pi, "_write_unit", then_cut(real["write"]))
            m.setattr(pi, "_link_unit", then_cut(real["link"]))
            m.setattr(pi, "_systemctl", then_cut(real["ctl"]))
            pi_update.finish()
        # linked from default.target, 0.8.0's service would be after units that are after that target: systemd then
        # leaves some of them out at boot
        linked = (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink()
        assert not linked or pi.AGENT_UNIT not in (car_pi.units / pi.UPDATE_UNIT).read_text(), n
        pi_update._remember(switched=__version__)
        assert pi_update.after_boot() is True
        assert no_timer(car_pi), n
        assert (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink() is not disabled, n
    assert n > 5


def test_uninstall_and_off_take_the_timer_of_080_too(car_pi, capsys):
    before = tree(car_pi.home)
    setup(car_pi, capsys)
    as_080(car_pi)
    set_config(car_pi, "")
    run(capsys, "install")
    assert no_timer(car_pi) and not (car_pi.units / pi.UPDATE_UNIT).exists()
    setup(car_pi, capsys)
    as_080(car_pi)
    assert run(capsys, "uninstall")[1]["details"]["systemctl_failed"] == []
    assert tree(car_pi.home) == before and not (car_pi.state / pi.OLD_TIMER).exists()


def test_status_says_when_it_waits_for_the_network(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)

    def said() -> str:
        assert main(["pi", "status"]) == 0
        return capsys.readouterr().out

    waiting = "waiting for the next network connection, then it looks for a new version"
    monkeypatch.setattr(pi_wait, "connected", lambda: False)
    assert f"{pi.UPDATE_UNIT}: enabled, inactive (it runs once after each boot)" in said()
    (car_pi.state / pi.UPDATE_UNIT).touch()
    assert waiting in said() and f"{pi.UPDATE_UNIT}: enabled, active\n" in said()
    assert run(capsys, "status")[1]["details"]["updates_wait_for_network"] is True
    with pi_update._updating():
        assert waiting not in said() and "  looking for a new version now\n" in said()
    monkeypatch.setattr(pi_wait, "connected", lambda: True)
    assert "  connected, but it couldn't look for a new version yet (no internet?)" in (now := said())
    assert waiting not in now
    monkeypatch.setattr(pi_wait, "connected", lambda: False)
    pi_update._result(f"Couldn't make a secure connection to PyPI. {pi_update.CLOCK}")
    assert waiting in said()
    monkeypatch.setenv("FAKE_NTP", "no")
    assert waiting in said()  # the clock can't set itself without a network
    monkeypatch.setattr(pi_wait, "connected", lambda: True)
    assert "waiting for the Pi's clock to be set" in said()
    (car_pi.state / pi.UPDATE_UNIT).unlink()
    assert waiting not in said()


@pytest.mark.parametrize("inside", [False, True])
def test_turned_off_ends_the_service_but_not_an_update_that_does_it(car_pi, capsys, monkeypatch, inside):
    """An update sets the services up from inside its own service: stopping that would end it half way."""
    setup(car_pi, capsys)
    (car_pi.state / pi.UPDATE_UNIT).touch()
    group = car_pi.tmp / "cgroup"
    unit = pi.UPDATE_UNIT if inside else pi.AGENT_UNIT
    group.write_text(f"0::/user.slice/app.slice/{unit}\n")
    monkeypatch.setattr(pi, "CGROUP", group)
    set_config(car_pi, "")
    run(capsys, "install")
    assert (car_pi.state / pi.UPDATE_UNIT).exists() is inside
    assert not list(car_pi.units.glob("**/autodiag-update*"))


def test_turned_off_while_it_switches_waits_for_the_switch(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    look(capsys)
    pi_update.forget_download()  # (makes the lock)
    set_config(car_pi, "")
    order, holds, real = [], threading.Event(), pi._systemctl

    def systemctl(*a, **k):
        if a[0] == "disable":
            order.append(("stopped", pi_update.is_held(pi_update.folder() / "switch.lock")))
        return real(*a, **k)

    def switch():
        with pi_update._switching(0):
            holds.set()
            time.sleep(0.5)
            order.append("switched")

    monkeypatch.setattr(pi, "_systemctl", systemctl)
    t = threading.Thread(target=switch)
    t.start()
    assert holds.wait(5)
    run(capsys, "install")
    t.join()
    assert order == ["switched", ("stopped", True)]  # and no switch begins while it is stopped


# --- what the waiting service is told ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("pypi", "code"),
    [
        (__version__, 0),
        (NEW, 0),
        (urllib.error.URLError("no route"), pi_wait.NOT_ANSWERED),
        (ValueError("a hotspot's login page"), pi_wait.NOT_ANSWERED),
        (urllib.error.URLError(ssl.SSLCertVerificationError("not yet valid")), pi_wait.CLOCK_WRONG),
    ],
)
def test_the_look_says_whether_it_counts(car_pi, capsys, monkeypatch, pypi, code):
    setup(car_pi, capsys)
    car_pi.pypi = pypi
    monkeypatch.setenv(pi_wait.CODES, "1")
    assert pi_update.main(["look"]) == code
    monkeypatch.delenv(pi_wait.CODES)
    assert pi_update.main(["look"]) == 0  # 0.8.0's service would call it failed


def test_a_download_without_internet_is_tried_again_in_the_same_boot(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv(pi_wait.CODES, "1")
    monkeypatch.setenv("FAKE_UV_FAIL", "dns error: failed to lookup address information")
    assert pi_update.main(["look"]) == pi_wait.NOT_ANSWERED
    capsys.readouterr()
    assert "no internet" in told(capsys)["failed"]["why"]
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert pi_update.main(["look"]) == 0
    capsys.readouterr()
    assert installed(car_pi) == NEW and told(capsys)["failed"] is None


@pytest.mark.parametrize("trouble", [False, True])
def test_a_download_that_never_gets_through_ends_until_the_next_boot(car_pi, capsys, monkeypatch, trouble):
    """Each try may use up some of a phone's data. Also when the services' trouble is kept in between."""
    setup(car_pi, capsys)
    if trouble:
        monkeypatch.setattr(pi_update, "_catch_up", lambda: 1 / 0)
    car_pi.pypi = NEW
    monkeypatch.setenv(pi_wait.CODES, "1")
    monkeypatch.setenv("FAKE_UV_FAIL", "connection lost")
    codes = [pi_update.main(["look"]) for _ in range(5)]
    assert codes == [pi_wait.NOT_ANSWERED] * 4 + [0]
    capsys.readouterr()
    assert "no internet" in told(capsys)["failed"]["why"]
    (car_pi.state / "boot").write_text("boot-2")
    assert pi_update.main(["look"]) == pi_wait.NOT_ANSWERED


@pytest.mark.parametrize("uv", [NO_SPACE, "HTTP status server error (503)", "/usr/bin/uv: timed out after 1800 s"])
def test_another_failed_download_isnt_repeated_in_the_same_boot(car_pi, capsys, monkeypatch, uv):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv(pi_wait.CODES, "1")
    monkeypatch.setenv("FAKE_UV_FAIL", uv)
    assert pi_update.main(["look"]) == 0
    capsys.readouterr()
    assert pi_update.main(["look"]) == 0 and "tried in this boot" in capsys.readouterr().out


def test_no_answer_is_no_answer_when_the_services_have_trouble_too(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    monkeypatch.setenv(pi_wait.CODES, "1")
    monkeypatch.setattr(pi_update, "_catch_up", lambda: 1 / 0)
    car_pi.pypi = urllib.error.URLError("no route")
    assert pi_update.main(["look"]) == pi_wait.NOT_ANSWERED
    capsys.readouterr()
    assert "weren't set up" in told(capsys)["failed"]["why"]
    car_pi.pypi = __version__
    assert pi_update.main(["look"]) == 0


def test_another_update_and_the_setting_off(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    monkeypatch.setenv(pi_wait.CODES, "1")
    with pi_update._updating():
        assert pi_update.main(["look"]) == pi_wait.BUSY
    set_config(car_pi, "")
    assert pi_update.main(["look"]) == 0


def test_the_waiting_service_sets_up_what_a_boot_switched_to(car_pi, capsys, monkeypatch):
    """Without the agent's service nothing else does, and the network may never come."""
    setup(car_pi, capsys)
    pi_update._remember(switched=__version__)
    assert pi_update.main(["after_boot"]) == 0
    assert "switched" not in pi_update._read(pi_update.state_path())
    assert car_pi.asked == []
    monkeypatch.setenv(pi_wait.CODES, "1")
    assert pi_update.main(["after_boot"]) == 0
    set_config(car_pi, "")
    assert pi_update.main(["after_boot"]) == pi_wait.OFF


def test_turned_off_again(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    set_config(car_pi, "[pi]\nupdate = false\n")
    assert look(capsys) == "updates are off"  # before install too
    assert told(capsys)["result"] == "updates are off"
    pi_update._result(f"{NEW} is downloaded and waits: a drive is running.")
    out = run(capsys, "install")[1]
    assert str(car_pi.units / pi.UPDATE_UNIT) in out["details"]["removed"]
    assert not list(car_pi.units.glob("**/autodiag-update*"))
    assert told(capsys)["result"] == "updates were turned off"
    boot(car_pi, capsys)
    assert installed(car_pi) == __version__  # what was waiting is not switched to any more


def test_turned_off_during_the_download(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    real = pi_update.download

    def download(*a):
        set_config(car_pi, "[pi]\nupdate = false\n")
        run(capsys, "install")
        return real(*a)

    monkeypatch.setattr(pi_update, "download", download)
    assert look(capsys).endswith("updates were turned off")
    boot(car_pi, capsys)
    assert installed(car_pi) == __version__


def test_a_bad_setting_changes_nothing(car_pi, capsys):
    setup(car_pi, capsys)
    set_config(car_pi, '[pi]\nupdate = "often"\n')
    out = run(capsys, "install")[1]["details"]
    assert "can't read [pi] update" in out["updates_problem"] and (car_pi.units / pi.UPDATE_UNIT).exists()
    assert "can't read [pi] update" in look(capsys)
    assert boot(car_pi, capsys)["started"] is True


def test_uninstall_leaves_nothing(car_pi, capsys, drive):
    before = tree(car_pi.home)
    setup(car_pi, capsys, ON + "serve = true\n")
    car_pi.pypi = NEW
    drive()
    look(capsys)
    run(capsys, "boot")
    assert {str(car_pi.home / rel) for rel in tree(car_pi.home) - before if "/update/" not in rel} <= listed_paths()
    (car_pi.units / f".{pi.DRIVE_UNIT}.tmp").touch()  # a power cut in an install
    rc, out = run(capsys, "uninstall")
    assert rc == 0 and out["details"]["systemctl_failed"] == []
    assert tree(car_pi.home) == before
    log = calls(car_pi)
    stop = log.index(f"systemctl --user disable --now {pi.UPDATE_UNIT}")
    assert stop < log.index(f"systemctl --user disable --now {pi.DRIVE_UNIT}")


# --- by hand -------------------------------------------------------------------------------------------------------
def test_by_hand_with_the_setting_off(car_pi, capsys):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    rc, out = run(capsys, "update")
    assert rc == 0 and installed(car_pi) == NEW
    d = out["details"]
    assert (
        d["from"] == __version__
        and d["version"] == NEW
        and d["upgraded"] is True
        and d["waiting"] is None
        and d["said"] == f"updated to {NEW}"
    )
    assert f"systemctl --user restart {pi.DRIVE_UNIT}" in calls(car_pi)
    assert not (car_pi.units / pi.UPDATE_UNIT).exists()


def test_by_hand_after_a_half_done_switch_was_replaced_by_hand(car_pi, capsys, monkeypatch):
    """What is replaced is what the user installed since, not what was there before that switch."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    hook = car_pi.tmp / "hook"
    hook.write_text("exit 1\n")
    monkeypatch.setenv("FAKE_UV_HOOK", str(hook))
    look(capsys)
    monkeypatch.delenv("FAKE_UV_HOOK")
    assert pi_update._read(pi_update.state_path())["switching"]
    pi_update._remember(switching="0.6.8")
    installed_by_hand(car_pi)
    d = run(capsys, "update")[1]["details"]
    assert d["from"] == __version__ and d["version"] == NEW


def test_by_hand_during_a_drive(car_pi, capsys, drive):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    drive()
    assert main(["pi", "update"]) == 0
    text = capsys.readouterr().out
    assert f"{NEW} is downloaded and waits: a drive is running." in text
    assert f"The next boot switches to {NEW}, or `autodiag pi update` once the drive has ended." in text
    assert f"autodiag {__version__} is still the installed one." in text
    assert installed(car_pi) == __version__
    drive.end()
    car_pi.pypi = urllib.error.URLError("offline")  # what is downloaded is enough
    assert main(["pi", "update"]) == 0
    assert f"Updated autodiag from {__version__} to {NEW}." in capsys.readouterr().out and installed(car_pi) == NEW


def test_by_hand_nothing_newer_and_offline(car_pi, capsys):
    rc, out = run(capsys, "update")
    assert rc == 0 and out["details"]["upgraded"] is False and out["details"]["said"] == "up to date"
    car_pi.pypi = urllib.error.URLError("offline")
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "update_failed" and "internet" in err["fix"]
    assert f"autodiag {__version__} stays installed" in err["cause"]


def test_by_hand_tries_a_failed_version_again(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "broken").touch()
    look(capsys)
    (car_pi.state / "broken").unlink()
    assert run(capsys, "update")[0] == 0 and installed(car_pi) == NEW


def test_by_hand_without_the_services_sets_none_up(car_pi, capsys):
    car_pi.pypi = NEW
    assert run(capsys, "update")[0] == 0
    assert installed(car_pi) == NEW and not car_pi.units.exists()


def test_by_hand_keeps_the_services_data_home(car_pi, capsys, monkeypatch, tmp_path):
    """`AUTODIAG_HOME=/x autodiag pi install`, then `autodiag pi update` in a shell without it."""
    setup(car_pi, capsys)
    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path / "elsewhere"))
    car_pi.pypi = NEW
    assert main(["pi", "update"]) == 0
    assert f'"AUTODIAG_HOME={car_pi.data}"' in (car_pi.units / pi.DRIVE_UNIT).read_text()


def test_the_data_home_reads_back_from_a_unit(box, capsys, monkeypatch, tmp_path):  # noqa: F811
    odd = tmp_path / 'my "cars" 50% \\ x'
    monkeypatch.setenv("AUTODIAG_HOME", str(odd))
    assert main(["init"]) == 0
    assert run(capsys, "install", "--no-drive")[0] == 0 if capsys.readouterr() else False
    assert pi.installed_home() == odd


def test_which_installs_are_uvs(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    assert pi_update.installed_env() is None
    (tmp_path / "uv-receipt.toml").touch()
    assert pi_update.installed_env() == tmp_path


def test_installs_it_cannot_update_say_why(car_pi, capsys, monkeypatch):
    monkeypatch.setattr(pi_update, "installed_env", lambda: None)
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "not_uv_tool" and "nothing was updated" in err["cause"]
    setup(car_pi, capsys)
    assert "wasn't installed with `uv tool install`" in look(capsys)
    assert told(capsys)["failed"]["fix"]
    (car_pi.bin / "systemctl").unlink()  # a Mac
    monkeypatch.setattr(pi_update, "installed_env", lambda: car_pi.env)
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "no_systemd" and "uv tool upgrade --no-cache ai-auto-diagnostics" in err["fix"]


# --- --check -----------------------------------------------------------------------------------------------------
def check(capsys) -> dict:
    rc, out = run(capsys, "update", "--check")
    assert rc == 0 and out["action"] == "update"
    return out["details"]


def check_text(capsys) -> str:
    assert main(["pi", "update", "--check"]) == 0
    return capsys.readouterr().out


def everything(box) -> dict:  # noqa: F811
    """Every file and folder, with what is in it and when it changed."""
    return {
        str(p): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        for top in (box.home, box.data, box.env)
        for p in [top, *top.rglob("*")]
    }


@pytest.mark.parametrize("config", [ON, ""])
def test_check_says_there_is_an_update_and_changes_nothing(car_pi, capsys, config):
    setup(car_pi, capsys, config)
    car_pi.pypi = NEW
    before = everything(car_pi)
    d = check(capsys)
    assert d == {
        "installed": __version__,
        "newest": NEW,
        "update_available": True,
        "waiting": None,
        "update_running": False,
        "drive_running": False,
        "fixed": None,
        "command": "autodiag pi update",
        "note": None,
        "failed": None,
    }
    text = check_text(capsys)
    assert f"autodiag {__version__} is installed. The newest on PyPI is {NEW}." in text
    assert "There is an update." in text and "Update: autodiag pi update\n" in text
    assert everything(car_pi) == before
    assert not any(c.startswith("uv ") or "start" in c for c in calls(car_pi))


def test_check_where_nothing_was_ever_set_up_makes_no_folder(car_pi, capsys):
    before = everything(car_pi)
    assert check(capsys)["update_available"] is False
    text = check_text(capsys)
    assert "There is no update." in text and "Update:" not in text
    assert everything(car_pi) == before and not pi_update.folder().exists()


def test_check_without_a_data_home(car_pi, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("AUTODIAG_HOME", str(tmp_path / "none"))
    car_pi.pypi = NEW
    assert check(capsys)["update_available"] is True


def test_check_during_a_drive_and_with_a_version_that_waits(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    car_pi.pypi = __version__
    assert "A drive is running.\n" in check_text(capsys)
    car_pi.pypi = NEW
    d = check(capsys)
    assert d["drive_running"] is True and d["waiting"] is None
    assert "A drive is running: the switch comes after it." in check_text(capsys)
    look(capsys)
    before = everything(car_pi)
    d = check(capsys)
    assert d["waiting"]["version"] == NEW and d["command"] == "autodiag pi update"
    assert f"{NEW} is already downloaded. The next boot switches to {NEW}" in check_text(capsys)
    assert everything(car_pi) == before


def test_a_download_is_not_promised_once_the_user_fixed_the_version(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    receipt(car_pi, f', specifier = "=={__version__}"')
    d = check(capsys)
    assert d["waiting"] is None and d["fixed"]
    main(["pi", "status"])
    assert "waiting:" not in capsys.readouterr().out
    (car_pi.state / "uv-gets").write_text(__version__)
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert "fixed version" in err["cause"] and "uv tool install --force" in err["fix"]


def test_check_during_another_update(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    with pi_update._updating() as ours, pi_update._switching() as switch:
        before = everything(car_pi)
        assert ours and switch
        d = check(capsys)
        assert d["update_available"] is True and d["update_running"] is True
        text = check_text(capsys)
        assert (
            "looking for an update or installing one now. `autodiag pi status` says how it went." in text
            and "Update:" not in text
        )
        car_pi.pypi = urllib.error.URLError("no route")
        assert main(["pi", "update", "--check", "--json"]) == 3
        assert "or installing one now." in json.loads(capsys.readouterr().out)["cause"]
        assert everything(car_pi) == before
    car_pi.pypi = NEW
    assert check(capsys)["update_running"] is False  # the files stay, without a lock


@pytest.mark.parametrize("name", ["update.lock", "switch.lock"])
def test_check_sees_the_lock_of_another_process(car_pi, capsys, name):
    setup(car_pi, capsys)
    pi_update.folder().mkdir(parents=True, exist_ok=True)
    code = (
        "import sys; from pathlib import Path; from autodiag.adapter.lock import PortLock\n"
        "with PortLock(Path(sys.argv[1])): print('held', flush=True); sys.stdin.read()"
    )
    argv = [sys.executable, "-c", code, str(pi_update.folder() / name)]
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True) as other:
        assert other.stdout.readline() == "held\n"
        if name == "switch.lock":  # a drive that starts holds it too
            assert check(capsys)["update_running"] is False
            pi_update._remember(switching="0.6.8")
        assert check(capsys)["update_running"] is True
        receipt(car_pi, ', specifier = "<0.9"')
        car_pi.pypi = NEW
        assert "uv tool install" not in check_text(capsys)
        other.stdin.close()
    assert check(capsys)["update_running"] is False


def test_a_check_at_the_same_moment_does_not_stop_an_update(car_pi, capsys):
    setup(car_pi, capsys)
    pi_update.folder().mkdir(parents=True, exist_ok=True)
    lock = pi_update.PortLock(pi_update.folder() / "update.lock").acquire()
    threading.Timer(0.3, lock.release).start()
    assert look(capsys) == "up to date"


@pytest.mark.parametrize("downloaded", [False, True])
def test_check_offline_still_says_what_is_installed(car_pi, capsys, drive, downloaded):
    setup(car_pi, capsys)
    if downloaded:
        car_pi.pypi = NEW
        drive()
        look(capsys)
        drive.end()
    car_pi.pypi = urllib.error.URLError("no route")
    before = everything(car_pi)
    assert main(["pi", "update", "--check", "--json"]) == 3
    err = json.loads(capsys.readouterr().out)
    assert set(err) == {"error", "cause", "fix"}
    assert f"autodiag {__version__} is installed" in err["cause"] and "offline" in err["cause"]
    assert (f"{NEW} is already downloaded" in err["cause"]) is downloaded
    assert "internet" in err["fix"] and "`autodiag pi update --check`" in err["fix"]
    assert everything(car_pi) == before


def test_check_with_a_wrong_clock(car_pi, capsys):
    car_pi.pypi = urllib.error.URLError(ssl.SSLCertVerificationError("not yet valid"))
    assert main(["pi", "update", "--check", "--json"]) == 3
    err = json.loads(capsys.readouterr().out)
    assert "clock" in err["cause"] and "`date`" in err["fix"]


@pytest.mark.parametrize("pin", [', specifier = "==0.7.0"', ', git = "https://example.com/x"'])
def test_check_says_a_fixed_version_is_fixed(car_pi, capsys, pin):
    setup(car_pi, capsys)
    receipt(car_pi, pin)
    car_pi.pypi = NEW
    d = check(capsys)
    assert d["fixed"] and d["update_available"] is True
    assert d["command"] == forced(car_pi)
    assert "uv keeps the installed version: it was installed" in check_text(capsys)
    car_pi.pypi = __version__
    text = check_text(capsys)
    assert "uv keeps the installed version: it was installed" in text and "Update:" not in text


@pytest.mark.parametrize("services", [True, False])
def test_update_and_check_give_the_same_command_for_a_fixed_version(car_pi, capsys, drive, services):
    if services:
        setup(car_pi, capsys)
    receipt(car_pi, f', specifier = "=={__version__}"')
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    assert main(["pi", "update", "--json"]) == 2
    fix = json.loads(capsys.readouterr().out)["fix"]
    assert fix == f"Install it again: {check(capsys)['command']}" == f"Install it again: {forced(car_pi, services)}"
    if services:
        drive()  # it restarts the watcher
        assert main(["pi", "update", "--json"]) == 2
        assert json.loads(capsys.readouterr().out)["fix"] == f"Once the drive has ended: {fix}"
        drive.end()
    assert told(capsys)["failed"]["fix"] == fix


def test_the_command_names_no_service_that_install_takes_away(car_pi, capsys):
    """It would fail there, and what the user disabled would stay enabled."""
    setup(car_pi, capsys, ON + "serve = true\n")
    pi._systemctl("disable", "--now", pi.AGENT_UNIT)
    pi._systemctl("disable", "--now", pi.UPDATE_UNIT)
    receipt(car_pi, ', specifier = "==0.7.0"')
    set_config(car_pi, "")
    assert check(capsys)["command"].endswith(
        f" pi install && systemctl --user restart {pi.DRIVE_UNIT} && systemctl --user disable --now {pi.AGENT_UNIT}"
    )


def test_the_kept_command_goes_by_the_services_as_they_are_now(car_pi, capsys):
    setup(car_pi, capsys, ON + "serve = true\n")
    receipt(car_pi, f', specifier = "=={__version__}"')
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    look(capsys)
    assert told(capsys)["failed"]["fix"].endswith(f"restart {pi.DRIVE_UNIT} {pi.SERVE_UNIT}")
    pi._systemctl("disable", "--now", pi.SERVE_UNIT)
    fix = told(capsys)["failed"]["fix"]
    assert fix == f"Install it again: {check(capsys)['command']}"
    assert fix.endswith(f"restart {pi.DRIVE_UNIT} && systemctl --user disable --now {pi.SERVE_UNIT}")


def test_how_to_see_why_uv_keeps_it_installs_nothing(car_pi, capsys):
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    assert main(["pi", "update", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["fix"].endswith(
        f"uv pip install --dry-run --refresh-package ai-auto-diagnostics --python {car_pi.env}/bin/python "
        f"'ai-auto-diagnostics[voice]=={NEW}'"
    )


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize("how", ["pipx", "pip"])
def test_the_command_sets_up_services_with_the_autodiag_it_updated(car_pi, capsys, monkeypatch, tmp_path, how, script):
    """In a virtual environment that isn't activated, `autodiag` is unknown or another one."""
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setattr(pi_update, "installed_env", lambda: None)
    prefix = tmp_path / "my env"
    (prefix / "bin").mkdir(parents=True)
    if script:
        (prefix / "bin" / "autodiag").touch()
    if how == "pipx":
        (prefix / "pipx_metadata.json").touch()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    dist = SimpleNamespace(read_text={"INSTALLER": "pip\n"}.get, locate_file=lambda p: SRC / p)
    monkeypatch.setattr(pi_update.importlib.metadata, "distribution", lambda name: dist)
    first, then, last = check(capsys)["command"].split(" && ")
    assert last == f"systemctl --user restart {pi.DRIVE_UNIT}"
    if script or how == "pipx":
        assert shlex.split(then) == [f"{prefix}/bin/autodiag", "pi", "install"]
    else:
        assert shlex.split(then) == [sys.executable, "-P", "-m", "autodiag", "pi", "install"]


def test_uv_is_named_by_its_path_when_it_is_not_on_path(car_pi, capsys, monkeypatch):
    receipt(car_pi, ', specifier = "==0.7.0"')
    car_pi.pypi = NEW
    where = car_pi.home / ".local/bin/uv"
    where.parent.mkdir(parents=True, exist_ok=True)
    (car_pi.bin / "uv").rename(where)
    monkeypatch.setattr(pi, "which", lambda exe: str(where) if exe == "uv" else None)
    assert check(capsys)["command"].startswith(f"{where} tool install --force ")


def test_the_command_for_a_fixed_version_keeps_the_services_as_they_are(car_pi, capsys):
    setup(car_pi, capsys, ON + "serve = true\n", "--no-drive")
    pi._systemctl("disable", "--now", pi.SERVE_UNIT)
    receipt(car_pi, ', specifier = "==0.7.0"')
    car_pi.pypi = NEW
    assert check(capsys)["command"].endswith(
        f" && {car_pi.env}/bin/autodiag pi install --no-drive && systemctl --user disable --now {pi.SERVE_UNIT}"
    )
    pi._systemctl("start", pi.AGENT_UNIT)
    pi._systemctl("disable", pi.AGENT_UNIT)  # it still runs, and an agent in it may run the command
    assert f"systemctl --user disable {pi.AGENT_UNIT}" in check(capsys)["command"]


def test_check_says_a_switch_did_not_finish(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    hook = car_pi.tmp / "hook"
    hook.write_text("exit 1\n")
    monkeypatch.setenv("FAKE_UV_HOOK", str(hook))
    look(capsys)
    assert check(capsys)["waiting"]["unfinished"] is True
    text = check_text(capsys)
    assert f"the switch to it didn't finish. The next boot finishes the switch to {NEW}, or" in text


def test_no_boot_is_promised_when_nothing_starts_at_boot(car_pi, capsys, drive):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    drive()
    run(capsys, "update")
    drive.end()
    for unit in (pi.AGENT_UNIT, pi.DRIVE_UNIT):
        pi._systemctl("disable", unit)
    assert check(capsys)["waiting"]["next"] == f"Switch to {NEW} with `autodiag pi update` now."


def test_a_boot_that_only_has_the_look_switches_when_the_network_connects(car_pi, capsys, drive):
    setup(car_pi, capsys)
    for unit in (pi.AGENT_UNIT, pi.DRIVE_UNIT):
        pi._systemctl("disable", unit)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    want = f"The next boot switches to {NEW}, once its network connects, or `autodiag pi update` now."
    assert check(capsys)["waiting"]["next"] == want


@pytest.mark.parametrize(
    ("spec", "latest", "stays"),
    [
        (">=0.7", NEW, False),
        ("<0.8", "0.8.0", True),
        ("<0.8", "0.7.9", False),
        ("<=0.8", "0.8.0", False),
        ("<=0.8", "0.8.1", True),
        ("~=0.7.1", "0.7.9", False),
        ("~=0.7.1", "0.8.0", True),
        (">=0.5,<1", "1.0", True),
        ("==0.7.*", "0.7.9", False),
        ("==0.7.*", "0.8.0", True),
    ],
)
def test_check_knows_when_a_range_keeps_the_new_one_out(car_pi, capsys, monkeypatch, spec, latest, stays):
    monkeypatch.setattr(pi_update, "__version__", "0.7.1")  # whatever this release is called
    receipt(car_pi, f', specifier = "{spec}"')
    car_pi.pypi = latest
    d = check(capsys)
    assert d["fixed"] is None and d["command"] == "autodiag pi update"  # it takes an older one that suits
    assert (f"to stay on versions {spec}, so" in (d["note"] or "")) is stays
    assert ("To get that one: uv tool install --force" in (d["note"] or "")) is stays


@pytest.mark.parametrize(
    ("spec", "fixed", "command"),
    [
        ("ai-auto-diagnostics[voice]", False, "PIP_NO_CACHE_DIR=1 pipx upgrade ai-auto-diagnostics"),
        (
            "ai-auto-diagnostics[voice]==0.7.0",
            True,
            "PIP_NO_CACHE_DIR=1 pipx install --force 'ai-auto-diagnostics[voice]'",
        ),
        ("git+https://example.com/x", True, "PIP_NO_CACHE_DIR=1 pipx install --force ai-auto-diagnostics"),
    ],
)
def test_check_with_pipx(car_pi, capsys, monkeypatch, spec, fixed, command):
    no_systemd(car_pi)
    car_pi.pypi = NEW
    monkeypatch.setattr(pi_update, "installed_env", lambda: None)
    (car_pi.env / "pipx_metadata.json").write_text(json.dumps({"main_package": {"package_or_url": spec}}))
    monkeypatch.setattr(sys, "prefix", str(car_pi.env))
    d = check(capsys)
    assert bool(d["fixed"]) is fixed and d["command"] == command


def test_a_command_to_run_by_hand_waits_for_the_drive(car_pi, capsys, monkeypatch, drive):
    setup(car_pi, capsys)
    receipt(car_pi, ', specifier = "<0.9"')
    car_pi.pypi = NEW
    assert "To get that one: uv" in check(capsys)["note"]
    drive()
    assert "To get that one, once the drive has ended: uv" in check(capsys)["note"]
    monkeypatch.setattr(pi_update, "installed_env", lambda: None)
    (car_pi.env / "pipx_metadata.json").touch()
    monkeypatch.setattr(sys, "prefix", str(car_pi.env))
    assert main(["pi", "update", "--json"]) == 2
    fix = json.loads(capsys.readouterr().out)["fix"]
    assert fix.startswith("Once the drive has ended: Update it yourself: PIP_NO_CACHE_DIR=1 pipx upgrade")


def test_check_when_the_installed_one_is_newer_than_pypi(car_pi, capsys):
    car_pi.pypi = "0.0.1"
    assert check(capsys)["update_available"] is False


def no_systemd(box):  # noqa: F811
    (box.bin / "systemctl").unlink()


def test_check_on_a_mac(car_pi, capsys):
    no_systemd(car_pi)
    car_pi.pypi = NEW
    d = check(capsys)
    assert d["command"] == "uv tool upgrade --no-cache ai-auto-diagnostics" and d["update_available"] is True


@pytest.mark.parametrize(
    ("how", "command"),
    [
        ("pipx", "PIP_NO_CACHE_DIR=1 pipx upgrade ai-auto-diagnostics"),
        ("pip", f"{shlex.quote(sys.executable)} -m pip install --upgrade --no-cache-dir ai-auto-diagnostics"),
        ("source", None),
        ("copy", None),
        ("uv", None),
        ("nothing", None),
    ],
)
def test_check_gives_the_command_of_the_install(car_pi, capsys, monkeypatch, tmp_path, how, command):
    no_systemd(car_pi)
    car_pi.pypi = NEW
    monkeypatch.setattr(pi_update, "installed_env", lambda: None)
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    monkeypatch.setattr(sys, "prefix", str(prefix))
    if how == "pipx":
        (prefix / "pipx_metadata.json").touch()
    files = {"INSTALLER": f"{how}\n"}
    if how in ("source", "copy"):
        folder_info = {"editable": True} if how == "source" else {}
        files["direct_url.json"] = json.dumps({"url": "file:///x", "dir_info": folder_info})

    def distribution(name):
        if how == "nothing":
            raise pi_update.importlib.metadata.PackageNotFoundError(name)
        return SimpleNamespace(read_text=files.get, locate_file=lambda p: SRC / p)

    monkeypatch.setattr(pi_update.importlib.metadata, "distribution", distribution)
    d = check(capsys)
    assert d["command"] == command and bool(d["note"]) is (command is None)
    assert (d["note"] or command) in check_text(capsys)
    assert ("install it from there again" in (d["note"] or "")) is (how == "copy")


def test_check_is_only_for_update(car_pi, capsys):
    assert main(["pi", "status", "--check", "--json"]) == 2
    assert "pi update --check" in json.loads(capsys.readouterr().out)["fix"]


def test_what_an_agent_reads_first_names_the_check():
    for text in ((SRC / "autodiag/templates/AGENTS.md").read_text(), COMMAND.description):
        assert "update --check" in text and "only when they ask for" in text


# --- from an older version, and at boot -----------------------------------------------------------------------------
def test_a_pi_updated_by_an_older_version_sets_itself_up_at_boot(car_pi, capsys):
    """0.7 and older upgraded at boot and left their own units: the first boot of this version writes the new ones."""
    run(capsys, "install")
    for unit in (pi.AGENT_UNIT, pi.DRIVE_UNIT):
        path = car_pi.units / unit
        old = [ln for ln in path.read_text().splitlines(True) if not ln.startswith(("ExecStartPre", "TimeoutStart"))]
        path.write_text("".join(old))
    set_config(car_pi, ON)
    details = boot(car_pi, capsys)
    assert details["started"] is True and details["upgraded"] is True
    assert "ExecStartPre=-" in (car_pi.units / pi.DRIVE_UNIT).read_text()
    assert (car_pi.units / pi.WANTS / pi.UPDATE_UNIT).is_symlink()
    assert boot(car_pi, capsys)["upgraded"] is None  # once


def test_the_agent_starts_whatever_the_update_does(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    (car_pi.units / pi.UPDATE_UNIT).unlink()
    monkeypatch.setattr(pi_update, "finish", lambda: 1 / 0)
    details = boot(car_pi, capsys)
    assert details["started"] is True and details["upgraded"] is False
    assert "ZeroDivisionError" in "\n".join(log_lines())


def test_a_boot_with_updates_off_touches_no_update_files(car_pi, capsys):
    setup(car_pi, capsys, "")
    boot(car_pi, capsys)
    assert not pi_update.folder().exists()


def test_the_switch_line_with_odd_paths(car_pi, capsys, monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "my cache 50% $HOME"))
    run(capsys, "install")
    line = next(ln for ln in (car_pi.units / pi.DRIVE_UNIT).read_text().splitlines() if ln.startswith("ExecStartPre"))
    assert line.startswith('ExecStartPre=-/bin/sh -c \'test ! -e "$$1" || exec timeout -k 10 300 ')
    assert f'"{tmp_path}/my cache 50%% $$HOME/autodiag/update/ready.json"' in line
    text = (car_pi.units / pi.DRIVE_UNIT).read_text()  # the services use that folder too
    assert f'Environment="XDG_CACHE_HOME={tmp_path}/my cache 50%% $HOME"' in text


def test_a_slow_switch_has_an_end():
    """The limits nest: each program inside gives up before what waits for it does."""
    assert pi_update.SWITCH_LIMIT < pi_update.SWITCH_WAIT < pi_update.PRE_LIMIT < pi_update.RESTART_LIMIT < 600
