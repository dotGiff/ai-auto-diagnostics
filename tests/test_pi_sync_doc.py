"""Ticket 34: the "Sync your data with a private git repo" steps in docs/raspberry-pi.md, run as written against a
bare remote and two clones ("pi" and "mac") in a temp folder. No network, no real data home, no systemctl or
launchctl: the unit files and the launchd job are only read.

The doc's blocks run with `~/` pointed at a temp folder per machine and the example remote URL swapped for the
bare repo's path. Git reads no global or system config, so the owner's own settings never leak in."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

DOC = Path(__file__).resolve().parents[1] / "docs" / "raspberry-pi.md"
SECTION = "## Sync your data with a private git repo"
EXAMPLE_REMOTE = "git@github.com:you/autodiag-data.git"
CAR = "vehicles/2015-example-demo-wagon"

pytestmark = pytest.mark.skipif(not shutil.which("git") or not shutil.which("sh"), reason="needs git and sh")


def section() -> str:
    text = DOC.read_text(encoding="utf-8")
    assert SECTION in text, f"{DOC.name} has no {SECTION!r} section"
    body = text.split(SECTION, 1)[1]
    return re.split(r"^## ", body, maxsplit=1, flags=re.M)[0]


def blocks() -> list[str]:
    return re.findall(r"^```[a-z]*\n(.*?)^```", section(), flags=re.M | re.S)


def block(marker: str) -> str:
    found = [b for b in blocks() if marker in b]
    assert len(found) == 1, f"expected one block holding {marker!r}, found {len(found)}"
    return found[0]


def heredoc(target: str) -> str:
    """The body of the doc's `cat > <target> <<'EOF'` heredoc."""
    m = re.search(rf"cat > {re.escape(target)} <<'EOF'\n(.*?)^EOF$", section(), flags=re.M | re.S)
    assert m, f"no heredoc writing {target}"
    return m.group(1)


def git_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        # no name or email made up from the host: each machine's identity must come from the doc's own steps
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="user.useConfigOnly",
        GIT_CONFIG_VALUE_0="true",
        AUTODIAG_HOME=str(home / "autodiag"),
        PATH=f"{home / '.local/bin'}{os.pathsep}{os.environ.get('PATH', '')}",
    )
    return env


def run_block(text: str, home: Path, remote: Path) -> subprocess.CompletedProcess:
    script = text.replace(EXAMPLE_REMOTE, str(remote)).replace("~/", f"{home}/")
    script = script.replace("autodiag init", f'"{sys.executable}" -m autodiag init')
    return subprocess.run(
        ["sh", "-ec", script], cwd=home, env=git_env(home), capture_output=True, text=True, check=False
    )


def sync(home: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(home / ".local/bin/autodiag-sync")], env=git_env(home), capture_output=True, text=True, check=False
    )


def git(home: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(home / "autodiag"), *args], env=git_env(home), capture_output=True, text=True, check=False
    )


def write(path: Path, text: str, fresh: bool = False) -> None:
    """Write a file dated 10 minutes ago (finished), or now with `fresh` (a drive still writing it)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if not fresh:
        old = time.time() - 600
        os.utime(path, (old, old))


def age_all(root: Path) -> None:
    for f in root.rglob("*"):
        if f.is_file() and ".git" not in f.parts:
            os.utime(f, (time.time() - 600, time.time() - 600))


@pytest.fixture
def machines(tmp_path):
    """A bare remote, a Pi data home set up with the doc's steps, and a Mac clone. Both have the sync script."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, env=git_env(tmp_path))
    pi, mac = tmp_path / "pi", tmp_path / "mac"
    for home in (pi, mac):
        home.mkdir()
    # the Pi's data home: `autodiag init`, a mic setting of its own, and a made-up car
    r = run_block("autodiag init", pi, remote)
    assert r.returncode == 0, r.stderr
    with (pi / "autodiag/config.toml").open("a", encoding="utf-8") as f:
        f.write("# pi only\n")
    write(pi / f"autodiag/{CAR}/profile.md", "# Demo Wagon\n")
    age_all(pi / "autodiag")
    install = block("cat > ~/.local/bin/autodiag-sync")
    for home in (pi, mac):
        r = run_block(install, home, remote)
        assert r.returncode == 0, r.stderr
    r = run_block(block("git init -b main"), pi, remote)
    assert r.returncode == 0, r.stderr
    r = run_block(block("git clone"), mac, remote)
    assert r.returncode == 0, r.stderr
    age_all(mac / "autodiag")
    return pi, mac, remote


def test_a_drive_log_written_on_the_pi_shows_up_on_the_mac(machines):
    pi, mac, _ = machines
    logs = pi / "autodiag" / CAR / "logs"
    write(logs / "2026-01-02_test_drive_0930.csv", "t_s,wall,RPM\n0.0,09:30:00,800\n")
    write(logs / "2026-01-02_test_drive_0930_memo_notes.csv", "t_s,remark\n12.0,idle feels rough\n")
    write(logs / "2026-01-02_test_drive_0930_memo.mka", "made-up audio bytes")
    write(logs / ".drive.json", '{"running": true}')
    write(logs / ".auto_drive.json", "{}")
    write(logs / "auto_drive.log", "watching\n")
    write(pi / "autodiag/.adapter.lock", "")
    here = (
        ".drive.json",
        ".auto_drive.json",
        "auto_drive.log",
        ".protocol.json",
        ".leak_hunt.json",
    )  # where they are now
    for name in here:
        write(pi / "autodiag" / name, "{}")

    r = sync(pi)
    assert r.returncode == 0, r.stderr
    r = sync(mac)
    assert r.returncode == 0, r.stderr

    got = mac / "autodiag" / CAR / "logs"
    assert (got / "2026-01-02_test_drive_0930.csv").read_text() == "t_s,wall,RPM\n0.0,09:30:00,800\n"
    assert (got / "2026-01-02_test_drive_0930_memo_notes.csv").exists()
    for left_out in ("2026-01-02_test_drive_0930_memo.mka", ".drive.json", ".auto_drive.json", "auto_drive.log"):
        assert not (got / left_out).exists(), left_out
    assert not any((mac / "autodiag" / name).exists() for name in here)
    # the Mac keeps the config.toml its own `autodiag init` wrote
    assert "# pi only" not in (mac / "autodiag/config.toml").read_text()
    assert git(mac, "ls-files", "config.toml").stdout == ""
    assert not (mac / "autodiag/.adapter.lock").exists()
    assert (mac / "autodiag/.gitignore").exists()


def test_the_mac_sends_its_own_files_back(machines):
    pi, mac, _ = machines
    write(mac / "autodiag" / CAR / "scans/scan_2026-01-03_1000.md", "# made-up scan\n")
    assert sync(mac).returncode == 0
    assert sync(pi).returncode == 0
    assert (pi / "autodiag" / CAR / "scans/scan_2026-01-03_1000.md").exists()


def test_a_conflict_stops_without_losing_anything_and_the_doc_steps_fix_it(machines):
    pi, mac, _ = machines
    card = f"{CAR}/scorecard.json"
    write(pi / "autodiag" / card, '{"note": "base"}\n')
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0

    write(pi / "autodiag" / card, '{"note": "from the pi"}\n')
    assert sync(pi).returncode == 0
    write(mac / "autodiag" / card, '{"note": "from the mac"}\n')
    write(mac / "autodiag" / CAR / "scans/scan_2026-01-04_0800.md", "# made-up scan\n")
    r = sync(mac)
    assert r.returncode == 1
    assert "same file" in r.stderr
    # the rebase was undone: no rebase in progress, the Mac's commit and its new scan are still there
    assert not (mac / "autodiag/.git/rebase-merge").exists()
    assert not (mac / "autodiag/.git/rebase-apply").exists()
    assert (mac / "autodiag" / card).read_text() == '{"note": "from the mac"}\n'
    assert git(mac, "status", "--porcelain").stdout == ""
    assert "scan_2026-01-04_0800.md" in git(mac, "show", "--stat", "HEAD").stdout

    # a second run before the fix fails the same way, still losing nothing
    assert sync(mac).returncode == 1

    # the doc's fix, as written, keeping this machine's copy
    r = run_block(block("git pull --rebase --autostash\ngit status"), mac, Path("unused"))
    assert r.returncode != 0
    assert "both modified" in git(mac, "status").stdout
    keep_mine = re.search(r"keep this machine's: `([^`]+)`", section()).group(1).replace("<file>", card)
    r = subprocess.run(
        ["sh", "-ec", keep_mine], cwd=mac / "autodiag", env=git_env(mac), capture_output=True, text=True, check=False
    )
    assert r.returncode == 0, r.stderr
    r = run_block(
        block("git add <file>").replace("<file>", card).replace("git add", "cd ~/autodiag\ngit add"),
        mac,
        Path("unused"),
    )
    assert r.returncode == 0, r.stderr
    assert sync(pi).returncode == 0
    assert (pi / "autodiag" / card).read_text() == '{"note": "from the mac"}\n'
    assert (pi / "autodiag" / CAR / "scans/scan_2026-01-04_0800.md").exists()


def test_a_deletion_syncs_and_a_modify_delete_clash_follows_the_doc(machines):
    pi, mac, _ = machines
    gone = pi / "autodiag" / CAR / "profile.md"
    gone.unlink()
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    assert not (mac / "autodiag" / CAR / "profile.md").exists()

    card = f"{CAR}/scorecard.json"
    write(pi / "autodiag" / card, "{}\n")
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    (pi / "autodiag" / card).unlink()
    assert sync(pi).returncode == 0
    write(mac / "autodiag" / card, '{"note": "from the mac"}\n')
    assert sync(mac).returncode == 1
    r = run_block(block("git pull --rebase --autostash\ngit status"), mac, Path("unused"))
    assert r.returncode != 0
    assert "deleted by" in git(mac, "status").stdout
    keep_deletion = re.search(r"keep a deletion: `([^`]+)`", section()).group(1).replace("<file>", card)
    r = run_block(block("git add <file>").replace("git add <file>", f"cd ~/autodiag\n{keep_deletion}"), mac, Path("x"))
    assert r.returncode == 0, r.stderr
    assert sync(pi).returncode == 0
    assert not (pi / "autodiag" / card).exists()
    assert not (mac / "autodiag" / card).exists()


def test_it_stops_while_a_rebase_is_in_progress(machines):
    pi, _, _ = machines
    (pi / "autodiag/.git/rebase-merge").mkdir()
    write(pi / "autodiag" / CAR / "logs/2026-01-08_test_drive_0800.csv", "t_s\n0\n")
    head = git(pi, "rev-parse", "HEAD").stdout
    r = sync(pi)
    assert r.returncode == 1
    assert "rebase is in progress" in r.stderr
    assert git(pi, "rev-parse", "HEAD").stdout == head


def test_it_waits_while_a_drive_is_still_writing(machines):
    pi, mac, _ = machines
    head = git(pi, "rev-parse", "HEAD").stdout
    write(pi / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900.csv", "t_s\n0\n", fresh=True)
    r = sync(pi)
    assert r.returncode == 0
    assert "still being written" in r.stdout
    assert git(pi, "rev-parse", "HEAD").stdout == head
    # a fresh file the .gitignore leaves out (the memo audio, the watcher's log) doesn't hold the sync up
    write(pi / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900.csv", "t_s\n0\n1\n")
    write(pi / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900_memo.mka", "audio", fresh=True)
    write(pi / "autodiag" / CAR / "logs/auto_drive.log", "watching\n", fresh=True)
    assert sync(pi).returncode == 0
    # a tracked file still being rewritten holds it up too
    head = git(pi, "rev-parse", "HEAD").stdout
    write(pi / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900.csv", "t_s\n0\n1\n2\n", fresh=True)
    assert "still being written" in sync(pi).stdout
    assert git(pi, "rev-parse", "HEAD").stdout == head
    write(pi / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900.csv", "t_s\n0\n1\n")
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    assert (mac / "autodiag" / CAR / "logs/2026-01-07_test_drive_0900.csv").read_text() == "t_s\n0\n1\n"


def test_offline_keeps_the_commit_and_sends_it_next_time(machines):
    pi, mac, remote = machines
    away = remote.with_name("away.git")
    remote.rename(away)
    write(pi / "autodiag" / CAR / "logs/2026-01-05_test_drive_0700.csv", "t_s\n0\n")
    r = sync(pi)
    assert r.returncode == 1
    assert "offline" in r.stderr
    assert "2026-01-05_test_drive_0700.csv" in git(pi, "show", "--stat", "HEAD").stdout
    away.rename(remote)
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    assert (mac / "autodiag" / CAR / "logs/2026-01-05_test_drive_0700.csv").exists()


def test_it_never_forces(machines):
    assert "--force" not in block("cat > ~/.local/bin/autodiag-sync")
    assert "push -f" not in block("cat > ~/.local/bin/autodiag-sync")


def test_it_refuses_the_public_code_repo(machines):
    pi, _, _ = machines
    git(pi, "remote", "set-url", "origin", "git@github.com:someone/ai-auto-diagnostics.git")
    write(pi / "autodiag" / CAR / "logs/2026-01-06_test_drive_0800.csv", "t_s\n0\n")
    head = git(pi, "rev-parse", "HEAD").stdout
    r = sync(pi)
    assert r.returncode == 2
    assert "code repo" in r.stderr
    assert git(pi, "rev-parse", "HEAD").stdout == head


def test_the_unit_files_and_launchd_job_read_right():
    service = heredoc("~/.config/systemd/user/autodiag-sync.service")
    timer = heredoc("~/.config/systemd/user/autodiag-sync.timer")
    assert "Type=oneshot" in service
    assert "ExecStart=%h/.local/bin/autodiag-sync" in service
    assert "OnBootSec=" in timer and "OnUnitActiveSec=" in timer
    assert "WantedBy=timers.target" in timer
    job = plistlib.loads(heredoc("~/Library/LaunchAgents/local.autodiag-sync.plist").encode())
    assert job["Label"] == "local.autodiag-sync"
    assert job["StartInterval"] == 900
    assert "$HOME/.local/bin/autodiag-sync" in " ".join(job["ProgramArguments"])


@pytest.mark.skipif(not shutil.which("plutil"), reason="macOS only")
def test_the_launchd_job_passes_plutil(tmp_path):
    path = tmp_path / "job.plist"
    path.write_text(heredoc("~/Library/LaunchAgents/local.autodiag-sync.plist"), encoding="utf-8")
    r = subprocess.run(["plutil", "-lint", str(path)], capture_output=True, text=True, check=False)
    assert r.returncode == 0, r.stdout


def test_the_left_out_table_matches_the_gitignore():
    ignored = set(heredoc(".gitignore").split())
    table = section().split("What the `.gitignore` leaves out", 1)[1].split("\n\n", 2)[1]
    listed = {
        name.lstrip("/") for row in table.splitlines()[2:] for name in re.findall(r"`([^`]+)`", row.split("|")[1])
    }
    assert {name.lstrip("/") for name in ignored} == listed


def test_the_pi_never_waits_on_a_question_from_ssh():
    ssh = re.search(r'core.sshCommand "([^"]+)"', section()).group(1)
    for option in ("BatchMode=yes", "StrictHostKeyChecking=yes", "ConnectTimeout="):
        assert option in ssh, option


def test_it_stops_when_the_data_home_sits_inside_another_repo(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(outer)], check=True, env=git_env(outer))
    home = outer / "machine"
    home.mkdir()
    assert run_block(block("cat > ~/.local/bin/autodiag-sync"), home, Path("unused")).returncode == 0
    write(home / "autodiag" / CAR / "logs/2026-01-09_test_drive_0800.csv", "t_s\n0\n")
    r = sync(home)
    assert r.returncode == 2
    assert "not a git repo of its own" in r.stderr
    log = subprocess.run(["git", "-C", str(outer), "log"], env=git_env(outer), capture_output=True, text=True)
    assert log.returncode != 0  # still no commits in the outer repo


def test_it_stops_when_origin_has_unrelated_history(machines, tmp_path):
    pi, _, _ = machines
    other = tmp_path / "other.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(other)], check=True, env=git_env(tmp_path))
    seed = tmp_path / "seed"
    env = git_env(seed) | {"GIT_CONFIG_COUNT": "0"}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t")
    env.update(GIT_COMMITTER_EMAIL="t@example.com")
    subprocess.run(["git", "clone", "-q", str(other), str(seed)], check=True, env=env, capture_output=True)
    write(seed / "unrelated.txt", "x\n")
    for args in (["add", "-A"], ["commit", "-q", "-m", "unrelated"], ["push", "-q", "origin", "HEAD"]):
        subprocess.run(["git", "-C", str(seed), *args], check=True, env=env)

    git(pi, "remote", "set-url", "origin", str(other))
    before = sorted(str(f.relative_to(pi)) for f in (pi / "autodiag").rglob("*") if ".git" not in f.parts)
    write(pi / "autodiag" / CAR / "logs/2026-01-10_test_drive_0800.csv", "t_s\n0\n")
    r = sync(pi)
    assert r.returncode == 1
    assert "share no history" in r.stderr
    after = sorted(str(f.relative_to(pi)) for f in (pi / "autodiag").rglob("*") if ".git" not in f.parts)
    assert set(before) <= set(after)
    assert not (pi / "autodiag/unrelated.txt").exists()
    assert "--no-fork-point" in block("cat > ~/.local/bin/autodiag-sync")
    assert "Starting over" in section()


def test_moving_to_a_new_empty_repo_just_works(machines, tmp_path):
    pi, _, _ = machines
    fresh = tmp_path / "fresh.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(fresh)], check=True, env=git_env(tmp_path))
    git(pi, "remote", "set-url", "origin", str(fresh))
    r = sync(pi)
    assert r.returncode == 0, r.stderr
    assert "next run pushes everything there" in section()
    log = subprocess.run(["git", "-C", str(fresh), "log", "--oneline"], capture_output=True, text=True)
    assert "data home" in log.stdout


@pytest.mark.parametrize(
    "setup",
    [
        ["remote", "set-url", "origin", "git@github.com:Someone/AI-Auto-Diagnostics.git"],
        ["remote", "set-url", "--push", "origin", "git@github.com:someone/ai-auto-diagnostics.git"],
        ["remote", "set-url", "--add", "--push", "origin", "git@github.com:someone/ai-auto-diagnostics.git"],
    ],
    ids=["uppercase", "push-url", "second-push-url"],
)
def test_the_code_repo_guard_checks_every_url_in_any_case(machines, setup):
    pi, _, _ = machines
    git(pi, *setup)
    head = git(pi, "rev-parse", "HEAD").stdout
    write(pi / "autodiag" / CAR / "logs/2026-01-11_test_drive_0800.csv", "t_s\n0\n")
    r = sync(pi)
    assert r.returncode == 2, r.stderr
    assert git(pi, "rev-parse", "HEAD").stdout == head
    assert "can't tell whether a repo is private" in section()


def test_a_push_default_can_not_send_it_elsewhere(machines, tmp_path):
    pi, mac, _ = machines
    elsewhere = tmp_path / "elsewhere.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(elsewhere)], check=True, env=git_env(tmp_path))
    git(pi, "remote", "add", "elsewhere", str(elsewhere))
    git(pi, "config", "remote.pushDefault", "elsewhere")
    write(pi / "autodiag" / CAR / "logs/2026-01-12_test_drive_0800.csv", "t_s\n0\n")
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    assert (mac / "autodiag" / CAR / "logs/2026-01-12_test_drive_0800.csv").exists()
    refs = subprocess.run(["git", "-C", str(elsewhere), "show-ref"], capture_output=True, text=True)
    assert refs.stdout == ""


def test_the_mac_and_host_key_steps(machines):
    mac_ssh = re.search(r'git -C ~/autodiag config core.sshCommand "([^"]+)"', section())
    assert mac_ssh and "BatchMode=yes" in mac_ssh.group(1)
    assert "Host github.com" not in section()
    _, mac, _ = machines
    assert "BatchMode=yes" in git(mac, "config", "core.sshCommand").stdout
    assert "ssh-keygen -lf -" in section()
    assert ">> ~/.ssh/known_hosts" in section()
    assert "no deploy keys" in section()


def test_a_second_run_exits_quietly_while_one_is_going(machines):
    pi, _, _ = machines
    lock = pi / "autodiag/.git/autodiag-sync.lockdir"
    if shutil.which("flock"):
        pytest.skip("this machine has flock; the flock test covers it")
    lock.mkdir()
    write(pi / "autodiag" / CAR / "logs/2026-01-13_test_drive_0800.csv", "t_s\n0\n")
    head = git(pi, "rev-parse", "HEAD").stdout
    r = sync(pi)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
    assert git(pi, "rev-parse", "HEAD").stdout == head
    # a lock left by a power cut half an hour ago is cleared
    old = time.time() - 31 * 60
    os.utime(lock, (old, old))
    assert sync(pi).returncode == 0
    assert git(pi, "rev-parse", "HEAD").stdout != head
    assert not lock.exists()


@pytest.mark.skipif(not shutil.which("flock"), reason="needs flock (Linux)")
def test_a_second_run_exits_quietly_while_one_is_going_with_flock(machines):
    pi, _, _ = machines
    lock = pi / "autodiag/.git/autodiag-sync.lock"
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        time.sleep(0.5)
        head = git(pi, "rev-parse", "HEAD").stdout
        write(pi / "autodiag" / CAR / "logs/2026-01-13_test_drive_0800.csv", "t_s\n0\n")
        r = sync(pi)
        assert (r.returncode, r.stdout, r.stderr) == (0, "", "")
        assert git(pi, "rev-parse", "HEAD").stdout == head
    finally:
        holder.kill()
        holder.wait()
    assert sync(pi).returncode == 0


def test_half_written_temp_files_stay_behind(machines):
    pi, mac, _ = machines
    write(pi / "autodiag" / CAR / "logs/..drive.json.tmp", "{")
    write(pi / "autodiag" / CAR / "scans/.capture.json.tmp", "{")
    write(pi / "autodiag" / CAR / "logs/2026-01-14_test_drive_0800.csv", "t_s\n0\n")
    assert sync(pi).returncode == 0
    assert sync(mac).returncode == 0
    assert (mac / "autodiag" / CAR / "logs/2026-01-14_test_drive_0800.csv").exists()
    assert not (mac / "autodiag" / CAR / "logs/..drive.json.tmp").exists()
    assert not (mac / "autodiag" / CAR / "scans/.capture.json.tmp").exists()
