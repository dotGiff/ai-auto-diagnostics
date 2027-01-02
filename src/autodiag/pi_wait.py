"""What `autodiag-update.service` runs from boot on: wait until the Pi's network connects, have `pi_update` look for a
new version, and end with the first look that PyPI answered.

The network often comes late in a car (a phone's hotspot), so this may wait for hours, also during a drive. It sends
nothing until there is one. Connected means a default route, which is read from the kernel every 10 seconds.
`nmcli monitor` (NetworkManager) is listened to as well, where it is there: it tells at once, and it tells what the
route can't, as when the hotspot dropped for a moment or, where NetworkManager checks for that, its internet came back.

A new connection is tried at once. On one that stays after a look without an answer (a phone that lost its signal keeps
its hotspot up), it asks for PyPI's address 2 minutes later, then after 5, then every 10, and looks again when it gets
one. One answer ends all of it until the next boot.

This is a small program of its own. It imports nothing of autodiag and starts the look as another one: an update by hand
can replace autodiag's files while this waits, and the look then is the new version's.
"""

from __future__ import annotations

import contextlib
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import threading
import time

ROUTES, ROUTES6 = "/proc/net/route", "/proc/net/ipv6_route"
VPN = ("lo", "tailscale", "wg", "tun")
CHECK = 10.0  # seconds between two readings of the routes
SETTLE = 2.0  # a connection comes with several messages, and its name server a moment later
MONITOR_AGAIN = 600.0  # before nmcli is started again when it ended
AGAIN = (120.0, 300.0, 600.0)  # on a connection that stays: the waits before another try, the last one repeated
LOOKUP = 5.0  # one name lookup's limit
BUSY_WAIT = 60.0  # before the next try, when another update runs
LOOK_LIMIT = 3600  # a slow download on a phone's hotspot has 30 minutes of it

CODES = "AUTODIAG_LOOK_CODES"  # set for the look: it ends with one of these when there should be another
NOT_ANSWERED, CLOCK_WRONG, BUSY = 75, 76, 77
OFF = 78  # of the first step: updates were turned off

NEWS = re.compile(rb"now the primary connection|now in the 'connected' state|Connectivity is now 'full'")


def connected() -> bool:
    """Whether a network that leads to others is up: a default route, IPv4 or IPv6, that isn't a refusal. A
    VPN's doesn't count: IPv6 lists those of every routing table, with the network down too."""
    for path, is_default, flags in (
        (ROUTES, lambda f: f[1] == f[7] == "00000000", 3),
        (ROUTES6, lambda f: f[1] == "00" and not f[9].startswith(VPN), 8),
    ):
        try:
            with open(path, encoding="ascii", errors="replace") as f:
                lines = [ln.split() for ln in f]
        except OSError:
            continue
        for words in lines:
            if len(words) >= 10 and words[0] != "Iface" and is_default(words) and int(words[flags], 16) & 0x201 == 1:
                return True  # up (1), not a refusal (0x200)
    return False


def online(host: str = "pypi.org", limit: float = LOOKUP) -> bool:
    """One name lookup, cut off after `limit` seconds. A daemon thread, so a hung lookup never holds up exit."""
    found = threading.Event()

    def lookup() -> None:
        with contextlib.suppress(OSError, UnicodeError):
            socket.getaddrinfo(host, 443)
            found.set()

    threading.Thread(target=lookup, daemon=True).start()
    return found.wait(limit)


def clock_set() -> bool:
    """False while the clock isn't set from the internet yet; True when that can't be seen."""
    try:
        argv = ["timedatectl", "show", "-p", "NTPSynchronized", "--value"]
        return subprocess.run(argv, capture_output=True, text=True, timeout=5).stdout.strip() != "no"
    except (OSError, subprocess.SubprocessError):
        return True


class Monitor:
    """`nmcli monitor`, started again now and then when it ends. Without it `news` only waits."""

    def __init__(self) -> None:
        self.nmcli: subprocess.Popen[bytes] | None = None
        self.start_at, self.rest, self.said = 0.0, b"", ""

    def _start(self) -> None:
        if self.nmcli or time.monotonic() < self.start_at:
            return
        exe = shutil.which("nmcli")
        if exe:
            env = {**os.environ, "LC_ALL": "C"}  # NEWS is in English
            try:
                self.nmcli = subprocess.Popen(
                    [exe, "monitor"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, env=env
                )
            except OSError:
                exe = None
        self.start_at = time.monotonic() + MONITOR_AGAIN
        self._say("listening to NetworkManager" if exe else "nmcli isn't here: only reading the routes")

    def _say(self, how: str) -> None:
        if how != self.said:
            print(f"waiting for a network connection ({how})", flush=True)
            self.said = how

    def news(self, wait: float) -> bool:
        """Wait up to this long for messages. Whether one says that the network, or the internet behind it, came."""
        self._start()
        if self.nmcli is None:
            time.sleep(wait)
            return False
        pipe = self.nmcli.stdout
        if not select.select([pipe], [], [], wait)[0]:
            return False
        got = os.read(pipe.fileno(), 65536)
        if not got:
            pipe.close()
            self.nmcli.wait()
            self.nmcli, self.rest = None, b""
            self._say("nmcli ended: only reading the routes")
            return False
        *lines, self.rest = (self.rest + got).split(b"\n")
        return any(map(NEWS.search, lines))

    def drop_news(self) -> None:
        """Forget what came up to now."""
        while self.nmcli and select.select([self.nmcli.stdout], [], [], 0)[0]:
            self.news(0)


def run(step: str) -> int:
    """A step of `pi_update`, by the version that is installed by now. Returns its exit code."""
    argv = [sys.executable, "-P", "-m", "autodiag.pi_update", step]
    try:
        return subprocess.run(argv, env={**os.environ, CODES: "1"}, timeout=LOOK_LIMIT).returncode
    except subprocess.TimeoutExpired:
        print("it took too long; the next boot tries again", flush=True)
        return 0


def main() -> int:
    """Returns when a look was answered: 0, or what the look ended with when it went wrong."""
    # needs no network: a boot that switched to another version, and no agent service to do this
    if run("after_boot") == OFF:
        return 0
    monitor = Monitor()
    tried = clock_wrong = False  # for this connection
    misses, again_at = 0, 0.0

    def missed() -> None:
        nonlocal misses, again_at
        again_at = time.monotonic() + AGAIN[min(misses, len(AGAIN) - 1)]
        misses += 1

    while True:
        if monitor.news(0 if not tried and connected() else CHECK):
            tried = False
        if not connected():
            tried = clock_wrong = False
            continue
        if not tried:
            misses = 0
        elif not (clock_wrong and clock_set()):
            if time.monotonic() < again_at:
                continue
            if not online():
                missed()
                continue
        time.sleep(SETTLE)
        monitor.drop_news()  # one look for all of them; what comes during it counts
        unset = not clock_set()
        print("connected; looking for a new version", flush=True)
        code = run("look")
        if code == BUSY:
            time.sleep(BUSY_WAIT)
            continue
        if code not in (NOT_ANSWERED, CLOCK_WRONG):
            return code
        tried, clock_wrong = True, code == CLOCK_WRONG and unset
        missed()
        print("no answer; trying again at the next connection, or in some minutes on this one", flush=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
