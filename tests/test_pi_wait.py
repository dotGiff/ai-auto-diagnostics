"""Ticket 61: the update service waits for the network to connect, then has `pi_update` look. The routes are made-up
files, `nmcli monitor` is a fake that repeats what a test writes to it, and the looks' answers are made up too."""

from __future__ import annotations

import ast
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from autodiag import pi_wait
from autodiag.pi_wait import BUSY, CLOCK_WRONG, NOT_ANSWERED

HEAD = "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
LOCAL = "wlan0\t0002A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0\n"
DEFAULT = "wlan0\t00000000\t0102A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0\n"
REFUSED = "*\t00000000\t00000000\t0200\t0\t0\t600\t00000000\t0\t0\t0\n"
ZERO = "0" * 32
# one of lo that refuses everything is always there
V6_NONE = f"{ZERO} 00 {ZERO} 00 {ZERO} ffffffff 00000001 00000000 00200200       lo\n"
V6_DEFAULT = f"{ZERO} 00 {ZERO} 00 fe80{'0' * 27}1 00000258 00000001 00000000 00000003    wlan0\n"
V6_LOCAL = f"fe80{'0' * 28} 40 {ZERO} 00 {ZERO} 00000100 00000001 00000000 00000001 tailscale0\n"

FAKE_NMCLI = """#!/bin/sh
echo "$LC_ALL $*" >> "$FAKE_NMCLI_LOG"
[ -n "$FAKE_NMCLI_ENDS" ] && exit 8
exec /bin/cat "$FAKE_NMCLI_SAYS"
"""
CONNECTED = "wlan0: connected\n'phone' is now the primary connection\nNetworkManager is now in the 'connected' state\n"


class Net:
    """The made-up network, and what became of the looks."""

    def __init__(self, tmp: Path) -> None:
        self.route, self.fifo, self.log = tmp / "route", tmp / "says", tmp / "nmcli.log"
        os.mkfifo(self.fifo)
        self.pipe = None
        self.down()
        self.steps: list[str] = []
        self.first = 0  # the first step's exit code
        self.answers: list = []  # an exit code for each look, or (code, what happens during it)
        self.before_check: list = []  # what happens before each reading of the routes
        self.checks = 0
        self.lookups: list[bool] = []  # what each name lookup finds

    def up(self) -> None:
        self.route.write_text(HEAD + DEFAULT + LOCAL)

    def down(self) -> None:
        self.route.write_text(HEAD)

    def up_after_starts(self, n: int) -> None:
        """Connect once nmcli was started that often."""

        def look() -> None:
            if self.log.exists() and len(self.log.read_text().splitlines()) >= n:
                self.up()
            else:
                self.before_check.insert(0, look)

        self.before_check.append(look)

    def say(self, text: str) -> None:
        """A message of NetworkManager. The pipe is opened for both ways, so this never waits for a reader."""
        if self.pipe is None:
            self.pipe = os.open(self.fifo, os.O_RDWR)
        os.write(self.pipe, text.encode())

    def run(self, step: str) -> int:
        self.steps.append(step)
        if step != "look":
            return self.first
        answer = self.answers.pop(0)
        if isinstance(answer, tuple):
            answer[1]()
            answer = answer[0]
        return answer

    @property
    def looks(self) -> int:
        return self.steps.count("look")


@pytest.fixture
def net(tmp_path, monkeypatch):
    net = Net(tmp_path)
    monkeypatch.setattr(pi_wait, "ROUTES", str(net.route))
    monkeypatch.setattr(pi_wait, "ROUTES6", str(tmp_path / "route6"))
    monkeypatch.setattr(pi_wait, "CHECK", 0.002)
    monkeypatch.setattr(pi_wait, "SETTLE", 0)
    monkeypatch.setattr(pi_wait, "BUSY_WAIT", 0)
    monkeypatch.setattr(pi_wait, "run", net.run)
    monkeypatch.setattr(pi_wait, "clock_set", lambda: True)
    monkeypatch.setattr(pi_wait, "online", lambda: net.lookups.pop(0))
    read = pi_wait.connected

    def connected() -> bool:
        net.checks += 1
        assert net.checks < 2000, "it waits for ever"
        if net.before_check:
            net.before_check.pop(0)()
        return read()

    monkeypatch.setattr(pi_wait, "connected", connected)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "nmcli").write_text(FAKE_NMCLI)
    (bin_ / "nmcli").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_))
    monkeypatch.setenv("FAKE_NMCLI_SAYS", str(net.fifo))
    monkeypatch.setenv("FAKE_NMCLI_LOG", str(net.log))
    monkeypatch.delenv("FAKE_NMCLI_ENDS", raising=False)
    made = []
    start = pi_wait.Monitor._start

    def started(self) -> None:
        start(self)
        if self.nmcli and self.nmcli not in made:
            made.append(self.nmcli)

    monkeypatch.setattr(pi_wait.Monitor, "_start", started)
    net.say("")  # somebody writes: the fake doesn't end
    yield net
    os.close(net.pipe)
    for p in made:
        p.kill()
        p.wait()


def nothing() -> None:
    pass


# --- the route ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("v4", "v6", "want"),
    [
        (HEAD + DEFAULT, None, True),
        (HEAD + LOCAL, V6_NONE + V6_LOCAL, False),
        (HEAD + REFUSED, V6_NONE, False),
        (HEAD, V6_NONE + V6_DEFAULT.replace("wlan0", "tailscale0"), False),
        (HEAD, V6_NONE + V6_DEFAULT, True),
        (None, V6_DEFAULT, True),
        (None, None, False),
        ("", "garbage\n", False),
    ],
)
def test_connected_means_a_default_route(tmp_path, monkeypatch, v4, v6, want):
    for name, text in (("ROUTES", v4), ("ROUTES6", v6)):
        path = tmp_path / name
        if text is not None:
            path.write_text(text)
        monkeypatch.setattr(pi_wait, name, str(path))
    assert pi_wait.connected() is want


# --- when it looks -----------------------------------------------------------------------------------------------
def test_connected_at_the_start(net):
    net.up()
    net.answers = [0]
    assert pi_wait.main() == 0
    assert net.steps == ["after_boot", "look"]


def test_connects_hours_later(net):
    net.before_check = [nothing] * 800 + [net.up]
    net.answers = [0]
    assert pi_wait.main() == 0 and net.looks == 1 and net.checks > 800


def test_the_message_wakes_it_at_once(net, monkeypatch):
    monkeypatch.setattr(pi_wait, "CHECK", 60)
    net.before_check = [lambda: net.say(CONNECTED), net.up]
    net.answers = [0]
    began = time.monotonic()
    assert pi_wait.main() == 0 and net.looks == 1
    assert time.monotonic() - began < 30


def test_what_came_before_nmcli_listened_isnt_missed(net):
    """Connected between the first reading and the start of nmcli: no message, but the routes are read again."""
    net.before_check = [nothing, net.up]
    net.answers = [0]
    assert pi_wait.main() == 0 and net.looks == 1


def test_drops_before_the_answer_and_connects_again(net):
    net.up()
    net.answers = [(NOT_ANSWERED, net.down), 0]
    net.before_check = [nothing] * 20 + [net.up]
    assert pi_wait.main() == 0 and net.looks == 2


@pytest.fixture
def clock(monkeypatch):
    """A clock that runs 10 seconds with each reading of the routes."""
    now = [0.0]
    read = pi_wait.connected

    def connected() -> bool:
        now[0] += 10
        return read()

    monkeypatch.setattr(pi_wait, "connected", connected)
    monkeypatch.setattr(pi_wait.time, "monotonic", lambda: now[0])
    return now


def test_internet_that_comes_back_on_a_connection_that_stayed(net, clock, monkeypatch):
    """After 2 minutes, 5, and then every 10 it asks for one address; only when that works it looks."""
    net.up()
    found, at = iter([False, False, False, True, True]), []
    monkeypatch.setattr(pi_wait, "online", lambda: at.append((clock[0], net.looks)) or next(found))
    net.answers = [NOT_ANSWERED, NOT_ANSWERED, 0]
    assert pi_wait.main() == 0 and net.looks == 3
    waits = [round(b - a, -1) for (a, _), (b, _) in zip([(20, 0), *at], at, strict=False)]
    assert waits == [120, 300, 600, 600, 600]
    assert [n for _, n in at] == [1, 1, 1, 1, 2]


def test_a_new_connection_is_tried_at_once_and_starts_the_waits_over(net, clock, monkeypatch):
    net.up()
    at = []
    monkeypatch.setattr(pi_wait, "online", lambda: at.append(clock[0]) or len(at) > 3)
    net.before_check = [nothing] * 50 + [net.down, lambda: (net.up(), at.append(clock[0]))]
    net.answers = [NOT_ANSWERED, NOT_ANSWERED, 0]
    assert pi_wait.main() == 0 and net.looks == 3
    assert at[0] < at[1] < at[2] < at[3] < at[2] + 150  # two lookups, the new connection, 2 minutes


def test_no_answer_on_a_connection_that_stays_isnt_repeated_at_once(net):
    """Only news of the connection makes it look again before the 2 minutes are over."""
    net.up()
    net.answers = [NOT_ANSWERED, 0]
    net.before_check = [nothing] * 500 + [lambda: net.say("tailscale0: connected (externally)\n")] + [nothing] * 20
    net.before_check.append(lambda: pytest.fail("looked again") if net.looks > 1 else net.say(CONNECTED))
    assert pi_wait.main() == 0 and net.looks == 2


@pytest.mark.parametrize(
    "text",
    ["Connectivity is now 'full'\n", "'phone' is now the primary connection\n"],
)
def test_what_tells_that_the_internet_came_back(net, text):
    net.up()
    net.answers = [NOT_ANSWERED, 0]
    net.before_check = [nothing] * 5 + [lambda: net.say(text)]
    assert pi_wait.main() == 0 and net.looks == 2


@pytest.mark.parametrize(
    "text",
    [
        "NetworkManager is now in the 'connected (local only)' state\n",
        "There's no primary connection\n",
        "Connectivity is now 'limited'\n",
        "tailscale0: connected (externally)\nlo: connected (externally)\n",
    ],
)
def test_what_does_not(net, text):
    net.say(text)
    monitor = pi_wait.Monitor()
    assert not any(monitor.news(0.2) for _ in range(3))


def test_a_message_in_two_parts(net):
    monitor = pi_wait.Monitor()
    net.say("'phone' is now the pri")
    assert monitor.news(5) is False
    net.say("mary connection\n")
    assert monitor.news(5) is True


def test_several_messages_close_together_are_one_look(net, monkeypatch):
    net.up()
    net.say(CONNECTED + CONNECTED)
    net.answers = [NOT_ANSWERED]
    monkeypatch.setattr(pi_wait, "SETTLE", 0.3)  # the messages are there by then

    def enough() -> None:
        raise InterruptedError

    net.before_check = [nothing] * 50 + [enough]
    with pytest.raises(InterruptedError):
        pi_wait.main()
    assert net.looks == 1


def test_a_connection_that_comes_during_a_look_counts(net):
    net.up()
    net.answers = [(NOT_ANSWERED, lambda: net.say(CONNECTED)), 0]
    assert pi_wait.main() == 0 and net.looks == 2


@pytest.mark.parametrize("how", ["found", "unknown", "hangs"])
def test_one_lookup(monkeypatch, how):
    stuck = threading.Event()

    def getaddrinfo(host, port):
        if how == "unknown":
            raise socket.gaierror("Temporary failure in name resolution")
        return stuck.wait(30) if how == "hangs" else []

    monkeypatch.setattr(pi_wait.socket, "getaddrinfo", getaddrinfo)
    assert pi_wait.online(limit=0.05 if how == "hangs" else 5 if how == "found" else 0.2) is (how == "found")
    stuck.set()


# --- the clock, another update, trouble --------------------------------------------------------------------------
def test_a_clock_that_isnt_set_is_waited_for(net, monkeypatch):
    net.up()
    asked = []

    def clock_set() -> bool:
        asked.append(net.looks)
        return len(asked) > 11

    monkeypatch.setattr(pi_wait, "clock_set", clock_set)
    net.answers = [CLOCK_WRONG, 0]
    assert pi_wait.main() == 0 and net.looks == 2 and asked == [0] + [1] * 12


def test_a_bad_certificate_with_a_clock_that_is_set_waits_for_the_next_connection(net):
    net.up()
    net.answers = [CLOCK_WRONG, 0]
    net.before_check = [nothing] * 30 + [net.down, net.up]
    assert pi_wait.main() == 0 and net.looks == 2 and net.checks > 30


def test_a_clock_that_was_set_just_after_the_look_counts(net, monkeypatch):
    net.up()
    was = iter([False])
    monkeypatch.setattr(pi_wait, "clock_set", lambda: next(was, True))
    net.answers = [CLOCK_WRONG, 0]
    assert pi_wait.main() == 0 and net.looks == 2


def test_a_bad_certificate_on_a_connection_that_stays_is_tried_again_later(net, clock):
    net.up()
    net.lookups, net.answers = [True, True], [CLOCK_WRONG, BUSY, 0]
    assert pi_wait.main() == 0 and net.looks == 3 and clock[0] > 120


def test_updates_turned_off_since_ends_it(net):
    net.first = pi_wait.OFF
    assert pi_wait.main() == 0 and net.steps == ["after_boot"] and not net.log.exists()


def test_another_update_is_waited_for(net):
    net.up()
    net.answers = [BUSY, BUSY, 0]
    assert pi_wait.main() == 0 and net.looks == 3


def test_a_look_that_crashes_is_systemds_to_repeat(net):
    net.up()
    net.answers = [1]
    assert pi_wait.main() == 1


@pytest.mark.parametrize(("said", "want"), [("no", False), ("yes", True), ("", True), (None, True)])
def test_clock_set(tmp_path, monkeypatch, said, want):
    if said is not None:
        (tmp_path / "timedatectl").write_text(f"#!/bin/sh\necho {said}\n")
        (tmp_path / "timedatectl").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert pi_wait.clock_set() is want


# --- nmcli -------------------------------------------------------------------------------------------------------
def test_without_nmcli_the_routes_are_enough(net, tmp_path, monkeypatch, capsys):
    (tmp_path / "bin/nmcli").unlink()
    net.before_check = [nothing] * 20 + [net.up]
    net.answers = [NOT_ANSWERED, 0]
    net.before_check += [nothing] * 5 + [net.down, net.up]
    assert pi_wait.main() == 0 and net.looks == 2
    assert "nmcli isn't here: only reading the routes" in capsys.readouterr().out


def test_an_nmcli_that_ends_is_started_again_later(net, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_NMCLI_ENDS", "1")
    monkeypatch.setattr(pi_wait, "MONITOR_AGAIN", 0.1)
    net.up_after_starts(3)
    net.answers = [0]
    assert pi_wait.main() == 0
    assert net.checks > 10  # not started at each reading
    assert "nmcli ended: only reading the routes" in capsys.readouterr().out


def test_networkmanager_restarts(net):
    """nmcli stays and says so; the connection is made anew."""
    net.up()
    net.answers = [(NOT_ANSWERED, net.down), 0]
    net.before_check = [nothing] * 3 + [lambda: net.say("NetworkManager is stopped\nNetworkManager is running\n")]
    net.before_check += [nothing] * 3 + [lambda: (net.up(), net.say(CONNECTED))]
    assert pi_wait.main() == 0 and net.looks == 2


def test_nmcli_speaks_english(net):
    net.up_after_starts(1)
    net.answers = [0]
    pi_wait.main()
    assert net.log.read_text() == "C monitor\n"


# --- as a program ------------------------------------------------------------------------------------------------
def test_it_stays_small_and_survives_its_files_being_replaced():
    """It needs nothing but the standard library, and all of that at the start: its files can go while it waits."""
    tree = ast.parse(Path(pi_wait.__file__).read_text())
    found = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert all(n in tree.body for n in found)
    names = {a.name for n in found for a in n.names if isinstance(n, ast.Import)}
    assert names <= set(sys.stdlib_module_names)
    assert {n.module for n in found if isinstance(n, ast.ImportFrom)} == {"__future__"}


def test_a_step_runs_in_a_program_of_its_own(tmp_path, monkeypatch):
    said = tmp_path / "said"
    python = tmp_path / "python"
    python.write_text(f'#!/bin/sh\necho "$* $AUTODIAG_LOOK_CODES" > {said}\nexit 75\n')
    python.chmod(0o755)
    monkeypatch.setattr(pi_wait.sys, "executable", str(python))
    assert pi_wait.run("look") == NOT_ANSWERED
    assert said.read_text() == "-P -m autodiag.pi_update look 1\n"


def test_a_step_that_takes_too_long_is_given_up(monkeypatch, capsys):
    def run(argv, timeout, **kw):
        raise subprocess.TimeoutExpired(argv, timeout)

    monkeypatch.setattr(pi_wait.subprocess, "run", run)
    assert pi_wait.run("look") == 0 and "the next boot tries again" in capsys.readouterr().out
