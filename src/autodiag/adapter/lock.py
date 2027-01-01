"""One process owns the OBD adapter's serial port.

Two processes talking to one ELM/STN adapter garble both conversations. Every session takes this lock (a file in the
data home) before it opens the port and keeps it until it closes; a second process gets a clear `port_busy` error
instead of sharing. The OS drops the lock when the process ends, so a crash never leaves the port locked. The serial
port itself is also opened exclusive, which covers another data home or another program on POSIX.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import IO

from autodiag.contract import AdapterError

if sys.platform == "win32":  # pragma: no cover (Windows CI is informational)
    import msvcrt

    def _try_lock(f: IO[str]) -> bool:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def _unlock(f: IO[str]) -> None:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(f: IO[str]) -> bool:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def _unlock(f: IO[str]) -> None:
        fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def is_held(path: Path) -> bool:
    """Whether a process holds the lock in this file now. Only reads: a missing file stays missing. It has the lock
    itself for a moment, so whoever takes it meanwhile should wait a little."""
    try:
        f = open(path, encoding="utf-8")
    except OSError:
        return False
    with f:
        for pause in (0.1, 0):  # twice: the other one may be looking too
            if _try_lock(f):
                _unlock(f)
                return False
            time.sleep(pause)
    return True


class PortLock:
    """Held from `acquire()` to `release()`. Use as a context manager, or keep it on the session."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._f: IO[str] | None = None

    @property
    def held(self) -> bool:
        return self._f is not None

    def acquire(self) -> PortLock:
        if self._f is not None:
            return self
        try:
            f = open(self.path, "a+", encoding="utf-8")
        except OSError as exc:
            raise AdapterError(
                "port_lock_unavailable",
                f"Could not open the adapter lock file {self.path}: {exc.strerror or exc}.",
                "Check the data home's permissions.",
            ) from exc
        if not _try_lock(f):
            try:
                f.seek(0)
                holder = f.read().strip() or "unknown"
            except OSError:  # Windows: the holder's locked byte can't be read
                holder = "unknown"
            f.close()
            raise AdapterError(
                "port_busy",
                f"Another autodiag process (pid {holder}) is using the OBD adapter.",
                "Wait for it to finish, or stop it, then retry. One process owns the port at a time.",
            )
        f.seek(0)
        f.truncate()
        f.write(str(os.getpid()))
        f.flush()
        self._f = f
        return self

    def release(self) -> None:
        f, self._f = self._f, None
        if f is None:
            return
        try:
            f.seek(0)
            f.truncate()
            _unlock(f)
        finally:
            f.close()

    def __enter__(self) -> PortLock:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()
