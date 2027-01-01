"""Ticket 59: the Pi updates itself. On test_pi.py's fake Pi, with a fake uv that keeps real tool folders and a fake
PyPI. The fake systemctl runs the services' ExecStartPre line, so the switch and the finish run as they do on the Pi:
as programs of their own, from the downloaded and from the new version's folder. No network anywhere."""

from __future__ import annotations

import io
import json
import shlex
import subprocess
import sys
import threading
import urllib.error
from pathlib import Path

import pytest

from autodiag import __version__, pi, pi_update
from autodiag.cli import main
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
pi.WATCH_SETTLE = pi.SERVE_SETTLE = 0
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


def setup(box, capsys, config=ON, *argv):  # noqa: F811
    set_config(box, config)
    assert run(capsys, "install", *argv)[0] == 0
    (box.tmp / "calls.log").unlink()


def look(capsys) -> str:
    """One run of the timer's service."""
    assert pi_update.main(["look"]) == 0
    return capsys.readouterr().out.strip()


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
    for unit in (pi.DRIVE_UNIT, pi.SERVE_UNIT, pi.AGENT_UNIT):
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


def test_only_the_first_look_of_a_boot_waits_for_internet(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    waits = []
    monkeypatch.setattr(pi, "wait_online", lambda: waits.append("online") or True)
    monkeypatch.setattr(pi, "wait_clock", lambda: waits.append("clock"))
    look(capsys)
    look(capsys)
    assert waits == ["online", "clock"]
    (car_pi.state / "boot").write_text("boot-2")
    look(capsys)
    assert len(waits) == 4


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
def test_during_a_drive_it_only_downloads_and_switches_at_a_later_look(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    assert look(capsys) == f"{NEW} is downloaded and waits: a drive is running."
    assert installed(car_pi) == __version__
    assert not any("restart" in c or "--offline" in c for c in calls(car_pi))
    assert told(capsys)["waiting"] == {"version": NEW, "why": "a drive is running."}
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
    assert failed["fix"] == "Install it again: uv tool install --force 'ai-auto-diagnostics[voice]'"
    assert installed(car_pi) == __version__


def test_pypi_shows_a_release_before_uv_can_get_it(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    assert "uv can't get it yet" in look(capsys)
    assert told(capsys)["failed"] is None and log_lines() == []
    (car_pi.state / "uv-gets").write_text(NEW)
    assert look(capsys) == f"updated to {NEW}"


def test_a_download_that_fails_is_tried_at_the_next_look(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    monkeypatch.setenv("FAKE_UV_FAIL", "connection lost")
    assert "couldn't be downloaded: error: connection lost" in look(capsys)
    monkeypatch.delenv("FAKE_UV_FAIL")
    assert look(capsys) == f"updated to {NEW}"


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
    assert f"The switch to {NEW} failed: error: disk full" in look(capsys)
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


def test_a_release_uv_never_takes_becomes_a_failure(car_pi, capsys):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    (car_pi.state / "uv-gets").write_text(__version__)
    look(capsys)
    look(capsys)
    assert told(capsys)["failed"] is None
    assert "may need a newer Python" in look(capsys)
    assert told(capsys)["failed"]["version"] == NEW
    n = len(calls(car_pi))
    look(capsys)
    assert not any(c.startswith("uv ") for c in calls(car_pi)[n:])


def test_a_failed_switch_to_an_older_pick_is_not_repeated_at_every_look(car_pi, capsys, monkeypatch):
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
    assert "the phone server is failed" in text and "set up and running" not in text
    failed = told(capsys)["failed"]
    assert pi.SERVE_UNIT in failed["fix"]
    monkeypatch.delenv("FAKE_SERVER_DIES")
    run(capsys, "install")
    assert told(capsys)["failed"] is None  # the fix clears it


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
            m.setattr(pi_update, "_finish_as_new", lambda env: (car_pi.units / pi.UPDATE_TIMER).unlink() or cut())
        with pytest.raises(PowerCut):
            pi_update.look()
    assert installed(car_pi) == (__version__ if when in ("download", "before_ready", "before_switch") else NEW)
    details = boot(car_pi, capsys)
    assert details["started"] is True
    look(capsys)
    assert installed(car_pi) == NEW
    assert (car_pi.units / pi.UPDATE_TIMER).exists()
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
    assert (car_pi.units / pi.UPDATE_TIMER).exists()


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


def test_a_unit_changed_by_hand_stays_until_the_next_version(car_pi, capsys):
    setup(car_pi, capsys)
    look(capsys)
    unit = car_pi.units / pi.DRIVE_UNIT
    unit.write_text(unit.read_text() + "# mine\n")
    look(capsys)
    boot(car_pi, capsys)
    assert unit.read_text().endswith("# mine\n")


def test_install_adds_the_timer_only_when_updates_are_on(car_pi, capsys):
    run(capsys, "install")
    assert not (car_pi.units / pi.UPDATE_TIMER).exists()
    set_config(car_pi, ON)
    main(["pi", "status"])
    assert "not applied yet: autodiag pi install" in capsys.readouterr().out
    out = run(capsys, "install")[1]
    assert out["details"]["updates"] is True and out["details"]["updates_problem"] is None
    assert (car_pi.units / "timers.target.wants" / pi.UPDATE_TIMER).is_symlink()
    assert "OnUnitInactiveSec=30min" in (car_pi.units / pi.UPDATE_TIMER).read_text()
    service = (car_pi.units / pi.UPDATE_UNIT).read_text()
    assert "-P -m autodiag.pi_update look\n" in service and f'"AUTODIAG_HOME={car_pi.data}"' in service
    assert "After=autodiag-drive.service" in service
    assert "Nice=19" in service and "ExecStartPre" not in service


def test_turned_off_again(car_pi, capsys, drive):
    setup(car_pi, capsys)
    car_pi.pypi = NEW
    drive()
    look(capsys)
    drive.end()
    set_config(car_pi, "[pi]\nupdate = false\n")
    assert look(capsys) == "updates are off"  # before install too
    out = run(capsys, "install")[1]
    assert str(car_pi.units / pi.UPDATE_TIMER) in out["details"]["removed"]
    assert not list(car_pi.units.glob("**/autodiag-update*"))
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
    assert "can't read [pi] update" in out["updates_problem"] and (car_pi.units / pi.UPDATE_TIMER).exists()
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
    stop = log.index(f"systemctl --user stop {pi.UPDATE_UNIT}")
    assert stop < log.index(f"systemctl --user disable --now {pi.DRIVE_UNIT}")


# --- by hand -------------------------------------------------------------------------------------------------------
def test_by_hand_with_the_setting_off(car_pi, capsys):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    rc, out = run(capsys, "update")
    assert rc == 0 and installed(car_pi) == NEW
    d = out["details"]
    assert d["version"] == NEW and d["upgraded"] is True and d["waiting"] is None and d["said"] == f"updated to {NEW}"
    assert f"systemctl --user restart {pi.DRIVE_UNIT}" in calls(car_pi)
    assert not (car_pi.units / pi.UPDATE_TIMER).exists()


def test_by_hand_during_a_drive(car_pi, capsys, drive):
    setup(car_pi, capsys, "")
    car_pi.pypi = NEW
    drive()
    assert main(["pi", "update"]) == 0
    text = capsys.readouterr().out
    assert f"{NEW} is downloaded and waits: a drive is running." in text and "the next boot switches to it" in text
    assert installed(car_pi) == __version__
    drive.end()
    car_pi.pypi = urllib.error.URLError("offline")  # what is downloaded is enough
    assert main(["pi", "update"]) == 0
    assert "Updated to 99.1.0" in capsys.readouterr().out and installed(car_pi) == NEW


def test_by_hand_nothing_newer_and_offline(car_pi, capsys):
    rc, out = run(capsys, "update")
    assert rc == 0 and out["details"]["upgraded"] is False and out["details"]["said"] == "up to date"
    car_pi.pypi = urllib.error.URLError("offline")
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "update_failed" and "internet" in err["fix"]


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
    assert "uv tool install" in told(capsys)["failed"]["fix"]
    (car_pi.bin / "systemctl").unlink()  # a Mac
    assert main(["pi", "update", "--json"]) == 2
    err = json.loads(capsys.readouterr().out)
    assert err["error"] == "no_systemd" and "uv tool upgrade ai-auto-diagnostics" in err["fix"]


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
    assert (car_pi.units / "timers.target.wants" / pi.UPDATE_TIMER).is_symlink()
    assert boot(car_pi, capsys)["upgraded"] is None  # once


def test_the_agent_starts_whatever_the_update_does(car_pi, capsys, monkeypatch):
    setup(car_pi, capsys)
    (car_pi.units / pi.UPDATE_TIMER).unlink()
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
