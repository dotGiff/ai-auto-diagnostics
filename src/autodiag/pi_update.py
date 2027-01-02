"""Updates on the Pi: look for a new version, download it, switch to it when no drive runs, then set up its services.

At boot, once the network connects, `autodiag-update.service` (`autodiag.pi_wait`) runs `look` when `[pi] update` is
on. `autodiag pi update` does the same at once, and `autodiag pi update --check` only compares versions.

1. Look: ask PyPI for the newest version. The request says nothing about the car or the user.
2. Download: install the new version into `stage/`, a uv tool folder of its own with a copy of the installed one's
   receipt (extras, Python version, a pinned version), so uv fetches just what the real switch needs into `uv/`, a
   cache of its own. The new version has to answer `--version` there. Then `ready.json` is written.
3. Switch: `uv tool upgrade --offline` from that cache, in seconds. The downloaded copy does this, not the installed
   one, whose files are being replaced. It is started by the services themselves before they start (`pi.switch_line`),
   so the key-on watcher isn't running then and can't begin a drive; at boot that is the first thing they do. A switch
   that a power cut stopped is done again, with every package, at the next start of a service.
4. Finish: the new version writes its own services and restarts the watcher and the phone server.

An older version runs steps 3 and 4 of a newer one: keep `python -m autodiag.pi_update switch` and `finish`, and what
`ready.json` and `state.json` hold, working for versions already out.
"""

from __future__ import annotations

import contextlib
import csv
import errno
import http.client
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import ssl
import subprocess
import sys
import time
import tomllib
import urllib.request
from collections.abc import Iterator
from pathlib import Path

from autodiag import __version__, home, pi, pi_wait, term
from autodiag.adapter.lock import PortLock, is_held
from autodiag.contract import DataError, ExitCode, UsageError, UserError
from autodiag.drive import control, unfiled

PYPI = "https://pypi.org/pypi/ai-auto-diagnostics/json"
RECEIPT = "uv-receipt.toml"  # what uv knows about an installed tool
LOOK_LIMIT = 30  # seconds, each
VERSION_LIMIT = 120  # a first start on a slow card compiles everything
DOWNLOAD_LIMIT = 1800
UV_LIMIT = 100  # a small uv job
SWITCH_LIMIT = 200  # a whole switch, which takes seconds
SWITCH_WAIT = 240  # for another service's switch to end
PRE_LIMIT = 300  # a service's whole wait for the switch (`pi.switch_line`)
RESTART_LIMIT = 400
PIPX = "pipx_metadata.json"  # in the folder pipx installed it in
# uv and pip believe their own list of versions for 10 minutes, and could put the old version back. These ask again.
UV_FRESH = "--refresh-package ai-auto-diagnostics"
PIPX_FRESH = "PIP_NO_CACHE_DIR=1"  # not --pip-args: pipx keeps those for every later upgrade
DOWNLOAD_TRIES = 5  # in one boot, when the internet fails: one that always does must not use up a phone's data
SWITCH_TRIES = 3  # in one boot: a service that restarts every 10 seconds must not repeat a hopeless one for ever
FINISH_LIMIT = 300
START_WAIT = 5.0  # for a drive that is being started or filed

DRIVE_RUNS = "a drive is running."
AFTER_DRIVE = "Once the drive has ended: "
AGAIN = "Install it again: "
UP_TO_DATE = "up to date"
OFFLINE = "offline, or PyPI didn't answer"
CUT = "The Pi has no internet, or it is too slow or dropped out"
CLOCK = "The Pi's clock being wrong is a usual cause."
CLOCK_FIX = "Check the time with `date` (the Pi sets it from the internet), then run `autodiag pi update`."
FULL = "The Pi's disk is full"
FULL_FIX = "Free some space (`df -h ~` shows how much is left), then run `autodiag pi update`."
FULL_NOW = "the Pi's disk is full now, so nothing can be saved, drive logs included. `df -h ~` shows how much is left."
FULL_BYTES = 5_000_000  # with less than this left it is full


class NotUpdated(UserError):
    """Why there was no update. failed: False for what sorts itself out."""

    version: str | None = None  # which one it was about
    services = False  # `pi install` mends it
    again = 0  # what tells `pi_wait` that the internet failed, so this look doesn't count

    def __init__(self, cause: str, fix: str, *, failed: bool = True, error="update_failed") -> None:
        super().__init__(error, cause, fix, exit_code=ExitCode.USAGE)
        self.failed = failed


# --- files -------------------------------------------------------------------------------------------------------
def folder() -> Path:
    """Everything updates keep, in one folder that uninstall removes."""
    return pi.cache_dir() / "update"


def ready_path() -> Path:
    """{version, asked, env, bin, receipt} of a version that is downloaded and starts. There until it is switched to.
    asked: the newest on PyPI then; uv may have picked an older one that suits this Pi."""
    return folder() / "ready.json"


def state_path() -> Path:
    """{looked, result, failed, waiting, switching, tries, cuts, ended, switched, set_up, downloading}, each only while
    it means something. cuts: how often the internet failed during a version's download in this boot. switching: the
    version before a switch that hasn't ended. ended: that switch failed (it wasn't cut short), with what `_made` said
    of the installed one then. switched: the version whose services aren't set up yet. set_up: the last one whose are."""
    return folder() / "state.json"


def stage() -> Path:
    return folder() / "stage"


def stage_env() -> Path:
    return stage() / "tools" / pi.PACKAGE


def _read(path: Path) -> dict:
    try:
        got = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _ready() -> dict:
    got = _read(ready_path())
    return got if all(isinstance(got.get(k), str) for k in ("version", "env", "bin", "receipt")) else {}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    control.write_state(path, data)


def _remember(**changes: object) -> None:
    """Change these in the state; None takes one away."""
    with _lock("state.lock", 5):
        _write(state_path(), {k: v for k, v in {**_read(state_path()), **changes}.items() if v is not None})


def _then(version: str, drive: bool, half: bool) -> str:
    """What switches to a waiting version, or finishes that."""
    when = "once the drive has ended" if drive else "now"
    off = pi.disabled_units()
    at_boot = [u for u in pi.UNITS if u not in off and pi._read_unit(u) is not None]
    if at_boot:
        does = "finishes the switch" if half else "switches"
        connects = ", once its network connects" if at_boot == [pi.UPDATE_UNIT] else ""
        return f"The next boot {does} to {version}{connects}, or `autodiag pi update` {when}."
    return f"{'Finish the switch' if half else 'Switch'} to {version} with `autodiag pi update` {when}."


def disk_full() -> bool:
    """Whether the disk updates are kept on is full, right now."""
    at = folder()
    while not at.exists() and at != at.parent:
        at = at.parent
    try:
        return shutil.disk_usage(at).free < FULL_BYTES
    except OSError:
        return False


def _made(env: Path) -> list[int]:
    """When uv made this environment, and when it last finished something in it."""
    with contextlib.suppress(OSError):
        return [(env / f).stat().st_mtime_ns for f in ("pyvenv.cfg", RECEIPT)]
    return []


def _by_hand(st: dict, env: Path) -> bool:
    """Whether the user installed autodiag again after a switch that failed: uv made it anew and finished
    since. (`uv tool upgrade` only finishes, also when it changed nothing.)"""
    made, before = _made(env), st.get("ended")
    if not (st.get("switching") and isinstance(before, list) and made):
        return False
    return not before or all(now != then for now, then in zip(made, before, strict=False))


def _has(version: object, st: dict, ready: dict) -> bool:
    """Whether this version or a newer one is installed. One that runs can still lack a package it needs, when its
    switch is half done."""
    if not isinstance(version, str) or version != __version__:
        return isinstance(version, str) and newer(__version__, version)
    return not (st.get("switching") and ready) or _by_hand(st, Path(ready["env"]))


def _over(failed: dict, st: dict, ready: dict) -> bool:
    """Whether a kept failure is over: that version came another way, or the services that had trouble run again."""
    if failed.get("services"):
        return bool(failed.get("live")) and failed.get("version") == __version__ and not pi.services_in_trouble()
    version = failed.get("version")  # (the newest on PyPI then; uv may have picked an older one)
    return _has(version, st, ready) or (
        bool(ready) and version == ready.get("asked") and _has(ready["version"], st, ready)
    )


def _replaced(st: dict, ready: dict) -> bool:
    """Whether autodiag was installed again in other words since the download, as with a fixed version."""
    now = _text(Path(ready["env"]) / RECEIPT)
    if st.get("switching"):  # uv writes it again at the end of a switch, maybe in other words
        return _wanted(now) not in ({}, _wanted(ready["receipt"]))
    return now != ready["receipt"]


def told() -> dict:
    """What `autodiag pi status` says about updates."""
    st, ready = _read(state_path()), _ready()
    waiting = None
    if ready and not _has(ready["version"], st, ready) and not _replaced(st, ready):
        now, then = drive_running(data_home()), st.get("waiting")
        why = now or (None if then == DRIVE_RUNS else then)
        half = bool(st.get("switching"))
        then = _then(ready["version"], now == DRIVE_RUNS, half)
        waiting = {"version": ready["version"], "why": why, "unfinished": half, "next": then}
    failed, result = st.get("failed"), st.get("result")
    if isinstance(failed, dict) and _over(failed, st, ready):
        if result == failed.get("why"):
            result = f"{__version__} is installed"
        failed = None
    if isinstance(failed, dict) and AGAIN in str(failed.get("fix")):
        failed = {**failed, "fix": _again_now(failed["fix"], ready)}
    return {
        "version": __version__,
        "looked": st.get("looked"),
        "result": result,
        "waiting": waiting,
        "failed": {k: failed.get(k) for k in ("at", "version", "why", "fix")} if isinstance(failed, dict) else None,
    }


@contextlib.contextmanager
def _lock(name: str, wait: float = 0) -> Iterator[bool]:
    """Yields whether it is ours. It goes when this process does, however that ends."""
    folder().mkdir(parents=True, exist_ok=True)
    lock, end = PortLock(folder() / name), time.monotonic() + wait
    while not lock.held:
        try:
            lock.acquire()
        except UserError as ex:
            if ex.error != "port_busy":
                if _no_space(ex.__cause__):
                    raise ex.__cause__ from None
                raise DataError("cannot_write_updates", f"Could not write in {folder()}.", "Check its owner.") from ex
            if time.monotonic() >= end:
                break
            time.sleep(0.2)
    try:
        yield lock.held
    finally:
        lock.release()


def _updating():
    """Held for a whole look and download. It waits a moment: `--check` may just be looking whether it is free."""
    return _lock("update.lock", 1)


def _running() -> bool:
    """Whether an update is under way: a look, a download or a switch. Writes nothing."""
    if is_held(folder() / "update.lock"):
        return True
    # a service that starts switches without that one; a drive that starts holds this one too, and switches nothing
    return is_held(folder() / "switch.lock") and bool(_read(state_path()).get("switching"))


def _switching(wait: float = SWITCH_WAIT):
    """Held while `ready.json` and what it stands for are used or changed."""
    return _lock("switch.lock", wait)


def _drop_ready() -> None:
    """The downloaded version isn't wanted any more. Under `_switching`."""
    ready_path().unlink(missing_ok=True)
    _remember(waiting=None, switching=None, tries=None, ended=None)


def forget_download(cache: bool = False, said: str | None = None, half: bool = True) -> None:
    """cache: uv's downloads too. said: what `pi status` shows as the last look's result. half: also when a switch is
    half done, which is repaired from it."""

    def forget() -> None:
        if not half and _read(state_path()).get("switching"):
            return
        ready_path().unlink(missing_ok=True)
        for path in (stage(), *([folder() / "uv"] if cache else [])):
            shutil.rmtree(path, ignore_errors=True)
        with contextlib.suppress(UserError, OSError):  # a full disk: the files are what matters
            _drop_ready()
            if said and _read(state_path()).get("looked"):
                _result(said)

    try:
        with _switching() as ours:
            if ours:
                forget()
    except OSError as ex:
        if not _no_space(ex):
            raise
        forget()  # no room to write in the lock: it was free, and no switch can begin


def _make_room() -> NotUpdated | None:
    """On a full disk, or after a switch that had no space, take the download away: drive logs need the space. Returns
    the failure that is, when a version was waiting."""
    failed = _read(state_path()).get("failed")
    left = isinstance(failed, dict) and failed.get("fix") == FULL_FIX and stage().exists()
    if not disk_full() and not left:
        return None
    ready = _ready()
    forget_download(cache=True, half=False)
    if not ready or ready_path().exists():
        return None
    ex = NotUpdated(f"{FULL}, so {ready['version']} couldn't be installed.", FULL_FIX)
    ex.version = ready.get("asked", ready["version"])
    return ex


@contextlib.contextmanager
def no_switch(then: str) -> Iterator[None]:
    """Around the start of a drive: waits for a switch under way, so the drive's logger isn't started from half
    replaced files, and keeps the next one off until the drive is known. Around uninstall too, which takes away what
    repairs a switch cut short. Whatever goes wrong here, it goes on. then: what comes after, for the user."""
    with contextlib.ExitStack() as held:
        with contextlib.suppress(UserError, OSError):
            if (folder() / "switch.lock").exists() and not held.enter_context(_switching(0)):
                print(f"autodiag is being updated. {then} right after.", file=sys.stderr, flush=True)
                held.enter_context(_switching(PRE_LIMIT))
        yield


# --- versions ----------------------------------------------------------------------------------------------------
def _numbers(version: str) -> tuple[int, ...] | None:
    if not re.fullmatch(r"\d+(\.\d+)*", version):
        return None
    parts = [int(n) for n in version.split(".")]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def newer(a: str, b: str) -> bool:
    """Whether a is a newer release than b. False for one that is no plain release number."""
    x, y = _numbers(a), _numbers(b)
    return x is not None and y is not None and x > y


def newest() -> str:
    """The newest release on PyPI. Raises NotUpdated when it can't be asked."""
    request = urllib.request.Request(PYPI, headers={"User-Agent": "autodiag", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=LOOK_LIMIT) as reply:
            return str(json.load(reply)["info"]["version"])
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as ex:
        print(f"PyPI: {type(ex).__name__}: {ex}", file=sys.stderr)
        if isinstance(getattr(ex, "reason", ex), ssl.SSLCertVerificationError):
            no = NotUpdated(f"Couldn't make a secure connection to PyPI. {CLOCK}", CLOCK_FIX, failed=False)
            no.again = pi_wait.CLOCK_WRONG
        else:
            no = NotUpdated(f"{OFFLINE}.", "Check the Pi's internet, then run `autodiag pi update`.", failed=False)
            no.again = pi_wait.NOT_ANSWERED
        raise no from ex


def installed_env() -> Path | None:
    """The folder uv installed this autodiag in; None when it wasn't `uv tool install`."""
    env = Path(sys.prefix)
    return env if (env / RECEIPT).is_file() else None


def version_of(env: Path, limit: float = VERSION_LIMIT, **kw: object) -> tuple[str | None, str]:
    """(the version the autodiag in `env` says it is, None if it doesn't start; what it said)."""
    r = pi._run([str(env / "bin" / "autodiag"), "--version"], timeout=limit, **kw)
    said = re.fullmatch(r"autodiag (\S+)", r.stdout.strip())
    if r.returncode == 0 and said:
        return said[1], ""
    lines = [ln.strip() for ln in (r.stderr or r.stdout).splitlines() if ln.strip()]
    return None, lines[-1] if lines else f"exit {r.returncode}"


# --- uv ----------------------------------------------------------------------------------------------------------
def _uv(*args: str, tools: Path, links: Path, limit: float, **kw) -> subprocess.CompletedProcess[str]:
    """uv with our cache. tools: the folder of tool folders. links: where their commands go."""
    exe = pi.which("uv")
    if exe is None:
        raise NotUpdated("uv was not found.", "Install it: https://docs.astral.sh/uv/")
    env = {
        "UV_CACHE_DIR": str(folder() / "uv"),
        "UV_TOOL_DIR": str(tools),
        "UV_TOOL_BIN_DIR": str(links),
        "UV_NO_PROGRESS": "1",
        "NO_COLOR": "1",
    }
    return pi._run([exe, *args], timeout=limit, env=env, **kw)


FOR_PROGRAMMERS = r"(?i)[:,]?\s*(?:see\s+)?https?://docs\.rs/\S*|\s*try increasing UV_HTTP_TIMEOUT(?:\s*\([^)]*\))?\.?"


def _said(r: subprocess.CompletedProcess[str]) -> str:
    """uv's error in one line: its `error:` line and the last cause, else its last line."""
    lines = [ln.strip() for ln in f"{r.stdout}\n{r.stderr}".splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith("error:")]
    causes = [ln for ln in lines if ln.lower().startswith(("cause:", "caused by:"))]
    said = " ".join([*errors[:1], *causes[-1:]]) or (lines[-1] if lines else f"uv exited {r.returncode}")
    return re.sub(FOR_PROGRAMMERS, "", said)


def _no_space(ex: BaseException | None) -> bool:
    return isinstance(ex, OSError) and ex.errno == errno.ENOSPC


def _plainly(r: subprocess.CompletedProcess[str] | str, could_not: str) -> tuple[str, str]:
    """(why uv failed, first in words for anyone and then in its own, a fix). could_not: "99.1.0 couldn't be ..."."""
    said, all_of_it = (r, r) if isinstance(r, str) else (_said(r), f"{r.stdout}\n{r.stderr}")
    if re.search(r"(?i)no space left|os error 28\b|quota exceeded", all_of_it) or disk_full():
        lead, fix = f"{FULL}, so {could_not}.", FULL_FIX
    elif re.search(r"timed out after [\d.]+ s$|^it took too long$", said):  # our own limit, or `_upgrade`'s
        lead, fix = f"It took too long, so {could_not}.", "Try again: autodiag pi update"
    elif re.search(r"(?i)certificate", all_of_it):
        lead, fix = f"The Pi couldn't make a secure connection, so {could_not}. {CLOCK}", CLOCK_FIX
    elif re.search(
        r"(?i)dns error|sending request|\(connect\)|connection|unreachable|time(?:d )?out|response body", all_of_it
    ):
        lead = f"{CUT}, so {could_not}."
        fix = "Check the Pi's internet, then run `autodiag pi update`."
    else:
        lead, fix = f"The new version {could_not}.", "Try again: autodiag pi update"
    return f"{lead} Details: {said.rstrip('.')}.", fix


def _low() -> None:
    """In a download's processes: the lowest priority, since a drive may be logging."""
    os.nice(19)


LINK = re.compile(r"""(?m)(\binstall-path\s*=\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*')""")


def _receipt_for_stage(text: str) -> str:
    """The installed one's receipt with its commands in the stage folder: uv replaces what it finds at those paths, and
    the user's own `autodiag` must stay as it is. Raises NotUpdated for one it can't change."""
    links = stage() / "bin"
    try:
        points = [Path(e["install-path"]) for e in tomllib.loads(text)["tool"]["entrypoints"]]
        todo = iter([json.dumps(str(links / p.name)) for p in points])
        out = LINK.sub(lambda m: m[1] + next(todo), text)
        if all(Path(e["install-path"]).parent == links for e in tomllib.loads(out)["tool"]["entrypoints"]):
            return out
    except (ValueError, KeyError, TypeError, StopIteration, RuntimeError):
        pass
    raise NotUpdated(
        f"uv's file about the installed autodiag ({RECEIPT}) can't be read.", _after_drive() + _reinstall(text)
    )


def _wanted(receipt: str) -> dict:
    """The receipt's line about autodiag itself: {name, extras, specifier ...}; {} if it can't be read."""
    with contextlib.suppress(ValueError, KeyError, TypeError, AttributeError):
        for need in tomllib.loads(receipt)["tool"]["requirements"]:
            if need.get("name") == pi.PACKAGE:
                return need
    return {}


def _reinstall(receipt: str, env: Path | None = None) -> str:
    """The fix that installs the newest one over it, with the same extras. env: when it isn't this autodiag."""
    return f"{AGAIN}{_install('uv', _wanted(receipt), env)}"


def _again_now(fix: str, ready: dict) -> str:
    """A kept fix with its command made anew: which services are on, and whether a drive runs, may have changed."""
    env = Path(ready["env"]) if ready else installed_env()
    receipt = ready["receipt"] if ready else _text(env / RECEIPT) if env else ""
    if not _wanted(receipt):  # its extras aren't known any more
        return fix
    return _after_drive() + fix.partition(AGAIN)[0].replace(AFTER_DRIVE, "") + _reinstall(receipt, env)


def _after_drive() -> str:
    return AFTER_DRIVE if drive_running(data_home()) == DRIVE_RUNS else ""


# --- download ----------------------------------------------------------------------------------------------------
def download(version: str, env: Path) -> str:
    """Put `version` in the stage folder, show that it starts, and mark it ready. Returns the version uv picked. The
    installed one is only read. Raises NotUpdated."""
    receipt = (env / RECEIPT).read_text(encoding="utf-8")
    staged = _receipt_for_stage(receipt)
    where = {"tools": stage() / "tools", "links": stage() / "bin", "preexec_fn": _low}
    with _switching() as ours:
        if not ours:
            raise NotUpdated("another update is switching versions.", "Try again in a few minutes.", failed=False)
        _drop_ready()  # from here on no service uses the stage folder
    if _read(state_path()).get("downloading"):  # the power went: its files may be there without what was in them
        shutil.rmtree(folder() / "uv", ignore_errors=True)
    _remember(downloading=True)
    os.sync()
    try:
        return _download(version, env, receipt, staged, where)
    except (NotUpdated, OSError) as ex:
        if not _no_space(ex) and getattr(ex, "fix", "") != FULL_FIX:
            raise
        for path in (stage(), folder() / "uv"):  # drive logs need the space
            shutil.rmtree(path, ignore_errors=True)
        raise NotUpdated(_why(ex), FULL_FIX) from ex
    finally:
        os.sync()  # everything uv fetched is on the card
        _remember(downloading=None)


def _cut_again(version: str) -> bool:
    """Count a download that the internet cut short. Whether to try it again in this boot."""
    was, boot = _read(state_path()).get("cuts"), control.boot_id()
    same = isinstance(was, dict) and was.get("version") == version and control.same_boot(was.get("boot"), boot)
    n = (was["n"] if same else 0) + 1
    _remember(cuts={"version": version, "boot": boot, "n": n})
    return n < DOWNLOAD_TRIES


def _download(version: str, env: Path, receipt: str, staged: str, where: dict) -> str:
    shutil.rmtree(stage(), ignore_errors=True)
    where["links"].mkdir(parents=True)
    # uv believes its own list of versions for 10 minutes. Without it, it asks again; the other packages stay.
    _uv("cache", "clean", pi.PACKAGE, **where, limit=UV_LIMIT)
    python = str(env / "bin" / "python")
    r = _uv("venv", "--no-project", "--python", python, str(stage_env()), **where, limit=UV_LIMIT)
    if r.returncode == 0:
        (stage_env() / RECEIPT).write_text(staged, encoding="utf-8")
        r = _uv("tool", "upgrade", pi.PACKAGE, **where, limit=DOWNLOAD_LIMIT)
    if r.returncode != 0:
        no = NotUpdated(*_plainly(r, f"{version} couldn't be downloaded"))
        if no.cause.startswith(CUT) and _cut_again(version):
            no.again = pi_wait.NOT_ANSWERED
        raise no
    got, said = version_of(stage_env(), preexec_fn=_low)
    if got is None:
        shutil.rmtree(folder() / "uv", ignore_errors=True)  # in case it is a damaged download: the next try is fresh
        raise NotUpdated(
            f"{version} doesn't start on this Pi ({said}), so {__version__} stays.",
            "Wait for the next version, or try this one again with `autodiag pi update`.",
        )
    if not newer(got, __version__):
        if set(_wanted(receipt)) - {"name", "extras"}:
            raise NotUpdated(
                f"{version} is out, but autodiag was installed as a fixed version or from another place, so uv keeps "
                f"{__version__}.",
                _after_drive() + _reinstall(receipt, env),
            )
        raise NotUpdated(
            f"{version} is out, but uv keeps {__version__}. Right after a release PyPI can take a few minutes. "
            "Otherwise the new one may need a newer Python, or a package that isn't made for this Pi.",
            "Run `autodiag pi update` again in a few minutes. If it says the same, see why (this installs nothing): "
            f"{_tool('uv')} pip install --dry-run {UV_FRESH} --python {shlex.quote(python)} "
            + shlex.quote(f"{_with_extras(_wanted(receipt))}=={version}"),
        )
    os.sync()  # everything it needs is on the card before anything says it is
    links = [Path(e["install-path"]) for e in tomllib.loads(receipt)["tool"]["entrypoints"]]
    at = next((p.parent for p in links if p.name == "autodiag"), links[0].parent)
    _remember(failed=None, downloading=None, cuts=None)
    _write(ready_path(), {"version": got, "asked": version, "env": str(env), "bin": str(at), "receipt": receipt})
    return got


# --- the drive ---------------------------------------------------------------------------------------------------
def data_home() -> Path | None:
    """The data home the services use, else the one in effect here; None if there is none."""
    where = pi.installed_home() or home.home_dir()
    return where if where.is_dir() else None


def drive_running(h: Path | None) -> str | None:
    """Why the switch has to wait for a drive, or None. Unsure counts as a drive."""
    if h is None:
        return None
    try:
        st = control.load(h)
    except DataError as ex:
        return ex.cause
    return DRIVE_RUNS if st and control.is_live(st) else None


@contextlib.contextmanager
def _no_drive(h: Path | None) -> Iterator[str | None]:
    """Yields why the switch has to wait, or None: then no drive runs, and one started meanwhile waits until this ends
    (`no_switch`, and `control.start` takes the same lock)."""
    with contextlib.ExitStack() as held:
        why = None
        if h is not None:
            try:
                ours = held.enter_context(unfiled.filing_lock(h, START_WAIT))
                why = drive_running(h) or (None if ours else "a drive is being started or filed.")
                if why is None:
                    PortLock(home.adapter_lock_path(h)).acquire().release()
            except UserError as ex:
                why = "another command is using the adapter." if ex.error == "port_busy" else ex.cause
            except OSError as ex:
                why = f"the data home can't be used ({ex.strerror or ex})."
        yield why


# --- switch ------------------------------------------------------------------------------------------------------
def switch() -> str:
    """Make the downloaded version the installed one, unless a drive runs. Run by the downloaded version itself, before
    a service starts or from `update`. Returns what happened in one line, "" for nothing to do."""
    last = time.monotonic() + PRE_LIMIT - 20
    with _switching() as ours:
        ready = _ready()
        if not ours or not ready:
            return ""
        version, env = ready["version"], Path(ready["env"])
        st = _read(state_path())
        begun = st.get("switching")  # one that was cut short, or that uv didn't finish
        tries = st.get("tries")
        same = isinstance(tries, dict) and control.same_boot(tries.get("boot"), control.boot_id())
        n = tries.get("n", 0) if same else 0
        if n >= SWITCH_TRIES:
            return ""
        end = min(last, time.monotonic() + SWITCH_LIMIT)
        has, _ = version_of(env)
        if has and pi._unit_state(pi.DRIVE_UNIT)["active"] == "active":
            return ""  # the watcher runs and could begin a drive: its own restart does the switch
        by_hand = _by_hand(st, env)
        if has and (newer(has, version) or (has == version and (by_hand or not begun))):
            _drop_ready()
            if by_hand:
                _remember(failed=None)
            return _result(f"{has} is installed already")
        if has and _replaced(st, ready):
            _drop_ready()
            return _result(f"autodiag was installed again since {version} was downloaded, so the download wasn't used")
        if has and not begun and disk_full():  # it could take the old one away and have no room for the new one
            return f"{version} waits: the Pi's disk is full"
        with _no_drive(data_home()) as why:
            if why and (has or why == DRIVE_RUNS):  # one that doesn't start can't get worse
                _remember(waiting=why)
                return f"{version} waits: {why}"
            _drop_leftovers(env)
            was, before = begun if isinstance(begun, str) else has or "?", _packages(env)
            tries = {"boot": control.boot_id(), "n": n + 1}
            _remember(switching=was, waiting=None, tries=tries, ended=None)
            try:
                wrong = _upgrade(ready, env, bool(begun) or not has, end)
            except NotUpdated as ex:
                wrong = ex.cause.rstrip(".")
            os.sync()
            if not wrong:
                line = pi.log(f"updated {was} -> {version}")
                _remember(switching=None, tries=None, ended=None, switched=version, failed=None)
                ready_path().unlink()
                _result(f"updated to {version}")
                return line
            whole = has and not begun and _packages(env) == before  # uv gave up before it replaced anything
            why, fix = _plainly(wrong, f"{version} couldn't be installed")
            if not whole:
                fix = f"{'Free some space. ' if fix == FULL_FIX else ''}{_reinstall(ready['receipt'], env)}"
            _fail(ready.get("asked", version), why, fix)
            _remember(ended=_made(env))
            if whole:  # else what was downloaded stays, to repair it at the next start of a service
                _drop_ready()
            return _result(why)


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return ""


def _drop_leftovers(env: Path) -> None:
    """Take away what is left of a package's old version when uv was stopped while removing it. uv deletes the version's
    `.dist-info` file by file, the list of its files (RECORD) among them, and stops at a folder without that list at
    every later switch; a power cut can also leave the list cut short. Only this folder, which says what was installed:
    never the package's own code, which uv writes over."""
    for info in env.glob("lib/python*/site-packages/*.dist-info"):
        with contextlib.suppress(OSError):
            if info.is_dir() and not info.is_symlink() and not _whole_record(info / "RECORD"):
                shutil.rmtree(info)


def _whole_record(path: Path) -> bool:
    """Whether uv can read it: lines of three fields."""
    try:
        with path.open(encoding="utf-8", newline="") as f:
            rows = [row for row in csv.reader(f) if row]
    except (FileNotFoundError, ValueError, csv.Error):
        return False
    return bool(rows) and all(len(row) == 3 for row in rows)


def _packages(env: Path) -> dict[str, int]:
    """The folders packages are in and their commands, each with when something was last added or taken away. (Python's
    own `__pycache__` goes a level deeper.)"""
    with contextlib.suppress(OSError):
        folders = [*env.glob("lib/python*/site-packages"), env / "bin"]
        return {str(p): p.stat().st_mtime_ns for f in folders for p in (f, *f.glob("*.dist-info"), *f.glob("autodiag"))}
    return {}


def _upgrade(ready: dict, env: Path, again: bool, end: float) -> str:
    """uv's switch from our cache, without the internet, by `end`; "" or what went wrong. again: every package anew,
    since a switch that was cut short can leave any of them half there while uv takes them for whole."""
    if again and not _wanted(_text(env / RECEIPT)):
        (env / RECEIPT).write_text(ready["receipt"], encoding="utf-8")
    wrong = ""
    for more in [["--reinstall"]] if again else [[], ["--reinstall"]]:
        left = end - time.monotonic()
        if left <= 0:
            return wrong or "it took too long"
        _drop_leftovers(env)  # the first try's too
        args = ("tool", "upgrade", "--offline", *more, pi.PACKAGE)
        r = _uv(*args, tools=env.parent, links=Path(ready["bin"]), limit=left)
        _link(env, Path(ready["bin"]))
        if r.returncode:  # even if the new autodiag answers: what it needs may not all be there
            wrong = _said(r)
            continue
        got, said = version_of(env, max(1.0, end - time.monotonic()))
        if got == ready["version"]:
            return ""
        wrong = f"uv kept {got}" if got else said
    return wrong


def _link(env: Path, links: Path) -> None:
    """uv takes the `autodiag` link away and puts it back; stopped in between, it doesn't make it again."""
    link = links / "autodiag"
    if not link.exists() and (env / "bin" / "autodiag").exists():
        with contextlib.suppress(OSError):
            links.mkdir(parents=True, exist_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(env / "bin" / "autodiag")


# --- finish ------------------------------------------------------------------------------------------------------
def finish() -> None:
    """The new version sets up its own services: its units, with or without the watcher as before, and a restart of
    the watcher and the phone server. The agent session is left alone, and what the user disabled stays off. Run again
    after a power cut; a second run changes nothing more."""
    h = data_home()
    if pi._read_unit(pi.AGENT_UNIT) is not None and h is not None:
        drive = pi._read_unit(pi.DRIVE_UNIT) is not None
        _tell(pi.install(h, drive=drive, restart=True, off=pi.disabled_units()).data)
    if not ready_path().exists():
        shutil.rmtree(stage(), ignore_errors=True)
    _remember(switched=None, set_up=__version__)


def _tell(installed: dict) -> None:
    """Keep what install only says: nobody reads it here."""
    found = {
        unit: f"{what}: {installed[key]}"
        for unit, what, key in (
            (pi.DRIVE_UNIT, "key-on watcher", "watcher_problem"),
            (pi.SERVE_UNIT, "phone server", "phone_server_problem"),
            (pi.UPDATE_UNIT, "updates", "updates_problem"),
        )
        if installed[key]
    }
    if found:
        why = f"{__version__} is installed, but not all of it works. {'; '.join(found.values())}."
        fix = f"See why: journalctl --user -u {next(iter(found))} -n 20"
        _fail(__version__, why, fix, services=True, live=pi.UPDATE_UNIT not in found)


def services_set_up() -> None:
    """`pi install` worked: nothing is left of an update to set up."""
    st = _read(state_path())
    if st and st.get("switched") in (None, __version__):  # else a restart just switched: the new one's are still to do
        failed = st.get("failed")
        fixed = {"failed": None} if isinstance(failed, dict) and failed.get("services") else {}
        with contextlib.suppress(UserError, OSError):  # a full disk: the services run all the same
            _remember(switched=None, set_up=__version__, **fixed)


def _catch_up() -> bool:
    """Finish an update that was switched to but not set up, or whose version came another way (`uv tool upgrade`, or
    the update at boot that versions up to 0.7 did). Whether there was one. Once for each version, so a unit the user
    changed by hand stays as it is until the next one."""
    h, st = data_home(), _read(state_path())
    if not st.get("switched"):
        if st.get("set_up") == __version__:
            return False
        if h is None or not pi.units_differ(h):
            _remember(set_up=__version__)
            return False
    finish()
    pi.log(f"services set up for {__version__}")
    return True


def after_boot() -> bool | None:
    """At boot, before the agent starts: True when the services were brought up to this version, None when there was
    nothing to do, False when that failed. Never raises: the agent starts whatever happens here."""
    try:
        on = pi.update_setting(data_home())[0]
        if not on and not _read(state_path()).get("switched"):
            return None
        with _updating() as ours:
            return (_catch_up() or None) if ours else None
    except Exception as ex:
        with contextlib.suppress(Exception):
            _fail(__version__, f"The services weren't set up: {_why(ex)}", "Run `autodiag pi install`.", services=True)
        return False


# --- the whole job -----------------------------------------------------------------------------------------------
def _why(ex: BaseException) -> str:
    if _no_space(ex):
        return f"{FULL}."
    return ex.cause if isinstance(ex, UserError) else f"Something went wrong: {type(ex).__name__}: {ex}."


def _fix(ex: BaseException) -> str:
    return FULL_FIX if _no_space(ex) else getattr(ex, "fix", "Run `autodiag pi update` to see it again.")


def _fail(
    version: str | None, why: str, fix: str, services: bool = False, live: bool = False, cut: bool = False
) -> None:
    """Keep the failure for `pi status`, and log it once. services: `pi install` is what mends it. live: it is over
    once the watcher and the phone server run. cut: the internet failed, so this boot may try again."""
    was = _read(state_path()).get("failed")
    if not isinstance(was, dict) or was.get("why") != why:
        pi.log(f"update FAILED: {why} Fix: {fix}")
    failed = {"at": pi._stamp(), "version": version, "why": why, "fix": fix, "boot": control.boot_id()}
    _remember(failed={**failed, "services": services, "live": live, "cut": cut})


def _skipped(version: str) -> bool:
    """Whether this version already failed in this boot, as when the services that started first couldn't switch. Not
    for a download that the internet cut short."""
    failed = _read(state_path()).get("failed")
    if not isinstance(failed, dict) or failed.get("version") != version or failed.get("cut"):
        return False
    return control.same_boot(failed.get("boot"), control.boot_id())


def _result(said: str) -> str:
    """Keep what happened, which `pi status` shows as the last look's; returns it."""
    _remember(looked=pi._stamp(), result=said)
    return said


def _start_over(env: Path) -> None:
    """Go on as the installed version: this process is an older one, whose files were replaced while it waited. The
    locks go with it."""
    python = str(env / "bin" / "python")
    os.execve(python, [python, "-P", "-m", "autodiag.pi_update", "look"], {**os.environ, "AUTODIAG_STARTED_OVER": "1"})


def _switch_now() -> None:
    """Switch to the downloaded version and finish, if no drive runs. The watcher's restart does the switch: systemd
    runs it while the watcher is stopped, and starts the watcher after it whatever becomes of this process."""
    why = drive_running(data_home())
    if why:
        _remember(waiting=why)
        return
    if pi._unit_state(pi.DRIVE_UNIT)["active"] == "active":
        pi._systemctl("restart", pi.DRIVE_UNIT, timeout=RESTART_LIMIT)
    else:
        python = stage_env() / "bin" / "python"
        pi._run([str(python), "-P", "-m", "autodiag.pi_update", "switch"], timeout=RESTART_LIMIT)


def _finish_as_new(env: Path) -> None:
    """The rest is the new version's: this process still is the old one, and its files are gone."""
    argv = [str(env / "bin" / "python"), "-P", "-m", "autodiag.pi_update", "finish"]
    r = pi._run(argv, timeout=FINISH_LIMIT)
    if r.returncode != 0:
        why = f"The new version is installed, but its services weren't set up: {_said(r)}"
        ex = NotUpdated(why, "Run `autodiag pi install`.")
        ex.services = True
        raise ex


def _source() -> dict:
    """What uv or pipx was told to install, like `_wanted`; {} when that isn't known."""
    if env := installed_env():
        return _wanted(_text(env / RECEIPT))
    with contextlib.suppress(ValueError, KeyError, TypeError):
        spec = json.loads(_text(Path(sys.prefix) / PIPX))["main_package"]["package_or_url"]
        said = re.fullmatch(rf"{pi.PACKAGE}(?:\[(.*)\])?\s*([<>=!~].*)?", spec.strip())
        if not said:
            return {"name": pi.PACKAGE, "url": spec}
        extras = {"extras": said[1].split(",")} if said[1] else {}
        return {"name": pi.PACKAGE, **extras, **({"specifier": said[2]} if said[2] else {})}
    return {}


def _fixed() -> str | None:
    """Why `uv tool upgrade` or `pipx upgrade` would keep the installed version whatever is out, or None."""
    need = _source()
    if set(need) - {"name", "extras", "specifier"}:
        return "it was installed from another place than PyPI"
    spec = str(need.get("specifier", ""))
    if "==" in spec and "*" not in spec:
        return f"it was installed as a fixed version ({spec})"
    return None


def _kept_out(latest: str) -> str | None:
    """The range it was installed with, when that doesn't take `latest`. An older release may still suit it."""
    spec = str(_source().get("specifier", ""))
    for op, version in re.findall(r"(<=|<|~=|==)\s*([\w.]+)", spec):
        if op in ("~=", "=="):  # ~=0.7.1 and ==0.7.* take 0.7.9, not 0.8
            part = version.strip(".").split(".")[: -1 if op == "~=" else None]
            version = version.strip(".")
            out = newer(latest, version) and latest.split(".")[: len(part)] != part
        else:
            out = newer(latest, version) or (op == "<" and not newer(version, latest))
        if out:
            return spec
    return None


def _and_services(env: Path | None = None) -> str:
    """The rest of a command that installs another version by hand: its units, and the watcher and the phone server on
    its code. What isn't there or is disabled now stays so. env: the folder it is installed in, when not this one's."""
    if pi._read_unit(pi.AGENT_UNIT) is None:
        return ""
    h = data_home()
    goes = {pi.SERVE_UNIT: pi.serve_setting(h)[0] is False, pi.UPDATE_UNIT: pi.update_setting(h)[0] is False}
    off = [u for u in pi.disabled_units() if not goes.get(u)]  # (`pi install` takes away what is turned off since)
    there = [u for u in (pi.DRIVE_UNIT, pi.SERVE_UNIT) if pi._read_unit(u) is not None and not goes.get(u)]
    script = (env or Path(sys.prefix)) / "bin" / "autodiag"  # by its path: PATH may have none, or another one
    ours = [str(script)] if env or script.exists() else [sys.executable, "-P", "-m", "autodiag"]
    step = f" && {shlex.join(ours)} pi install" + ("" if pi.DRIVE_UNIT in there else " --no-drive")
    if on := [u for u in there if u not in off]:
        step += f" && systemctl --user restart {' '.join(on)}"
    for unit in off:  # `pi install` enables it; one that runs now may be the session this command is typed in
        now = "--now " if pi._unit_state(unit)["active"] in ("inactive", "failed") else ""
        step += f" && systemctl --user disable {now}{unit}"
    return step


def _tool(name: str) -> str:
    """uv or pipx as a command to type: by its path when it is installed but not on this PATH."""
    return name if shutil.which(name) else shlex.quote(pi.which(name) or name)


def _install(how: str, need: dict, env: Path | None = None) -> str:
    """The command that installs the newest from PyPI over what uv or pipx keeps, with the same extras, and sets up
    its services."""
    package = shlex.quote(_with_extras(need))
    if how == "pipx":
        return f"{PIPX_FRESH} {_tool('pipx')} install --force {package}{_and_services(env or Path(sys.prefix))}"
    return f"{_tool('uv')} tool install --force {UV_FRESH} {package}{_and_services(env or installed_env())}"


def _with_extras(need: dict) -> str:
    return pi.PACKAGE + (f"[{','.join(map(str, need['extras']))}]" if need.get("extras") else "")


def _install_newest() -> str:
    return _install("uv" if installed_env() else "pipx", _source())


def _command(latest: str | None = None) -> tuple[str | None, str]:
    """(the command that updates this autodiag, "" or what to know about it). None: it can't be known, and the other
    says what to do."""
    env, pipx = installed_env(), (Path(sys.prefix) / PIPX).is_file()
    if env or pipx:
        if fixed := _fixed():
            return _install_newest(), f"{'uv' if env else 'pipx'} keeps the installed version: {fixed}."
        note = ""
        if latest and newer(latest, __version__) and (spec := _kept_out(latest)):
            note = f"It was installed to stay on versions {spec}, so an update won't be {latest}. "
            note += f"To get that one{', once the drive has ended' if _after_drive() else ''}: {_install_newest()}"
        if env:
            return (
                "autodiag pi update" if pi.which("systemctl") else f"{_tool('uv')} tool upgrade --no-cache {pi.PACKAGE}"
            ), note
        return f"{PIPX_FRESH} {_tool('pipx')} upgrade {pi.PACKAGE}{_and_services(Path(sys.prefix))}", note
    with contextlib.suppress(importlib.metadata.PackageNotFoundError, OSError, ValueError):
        dist = importlib.metadata.distribution(pi.PACKAGE)
        folder_info = json.loads(dist.read_text("direct_url.json") or "{}").get("dir_info")
        if folder_info is not None:
            again = "" if folder_info.get("editable") else ", then install it from there again"
            return None, f"It was installed from a folder with its source: update that folder{again}."
        ours = Path(str(dist.locate_file("autodiag"))).resolve() == Path(__file__).resolve().parent
        if ours and (dist.read_text("INSTALLER") or "").strip() == "pip":
            pip = shlex.join([sys.executable, "-m", "pip", "install", "--upgrade", "--no-cache-dir", pi.PACKAGE])
            return pip + _and_services(), ""
    return None, f"Update it the way you installed it, or install it with: uv tool install {pi.PACKAGE}"


def _check() -> Path:
    """The folder of the installed autodiag, or why this one can't be updated."""
    env = installed_env()
    if env is not None and pi.which("systemctl"):
        return env
    command, note = _command()
    fix = f"{_after_drive()}Update it yourself: {command}" if command else note
    if env is not None:
        why = "`autodiag pi update` is for the Pi, and this machine has no systemd, so nothing was updated."
        raise UsageError("no_systemd", why, fix)
    why = "This autodiag wasn't installed with `uv tool install`, so nothing was updated."
    raise UsageError("not_uv_tool", why, fix)


def check_now() -> pi.Report:
    """`autodiag pi update --check`: the installed version against the newest, on any machine. Only reads: it may
    run during a drive or another update."""
    running, st = _running(), told()
    waiting, h = st["waiting"], data_home()
    have = ""
    if waiting:
        but = ", but the switch to it didn't finish" if waiting["unfinished"] else ""
        have = f"{waiting['version']} is already downloaded{but}. {waiting['next']}"
    if running:
        have = "autodiag is looking for an update or installing one now. `autodiag pi status` says how it went."
    try:
        latest = newest()
    except NotUpdated as ex:
        clock = ex.fix == CLOCK_FIX
        why = "no secure connection, often because the clock is wrong" if clock else OFFLINE
        fix = "Check the time with `date`" if clock else "Check the internet connection"
        raise UserError(
            "no_answer",
            f"autodiag {__version__} is installed, but the newest version isn't known: {why}. {have}".strip(),
            f"{fix}, then run `autodiag pi update --check` again.",
            exit_code=ExitCode.ADAPTER,
        ) from ex
    fixed = _fixed()
    command, note = _command(latest)
    update = newer(latest, __version__)
    drive = drive_running(h)
    lines = [f"autodiag {__version__} is installed. The newest on PyPI is {latest}."]
    lines.append("There is an update." if update else "There is no update.")
    if have:
        lines.append(have)
    if drive == DRIVE_RUNS:
        after = ": the switch comes after it" if command == "autodiag pi update" else ": update after it"
        lines.append(f"A drive is running{after if update or waiting else ''}.")
    elif drive:
        lines.append(f"It can't be seen whether a drive is running: {drive}")
    if note and (fixed or ((update or waiting) and not running)):  # a range's note has a command in it
        lines.append(note)
    if command and (update or waiting) and not running:
        lines.append(f"Update: {command}")
    if st["failed"]:
        lines.append(f"The last try failed: {st['failed']['why']}")
    return pi.Report(
        data={
            "installed": __version__,
            "newest": latest,
            "update_available": update,
            "waiting": waiting,
            "update_running": running,
            "drive_running": True if drive == DRIVE_RUNS else None if drive else False,
            "fixed": fixed,
            "command": command,
            "note": note or None,
            "failed": st["failed"],
        },
        lines=lines,
    )


def _update(env: Path, by_hand: bool) -> str:
    """Look, download, switch, finish: as far as it gets now. Returns what happened."""
    trouble = None
    try:
        _catch_up()  # so the watcher's unit is this version's too, and its restart can switch
    except Exception as ex:  # a newer version may be what mends it, so go on
        trouble = NotUpdated(
            f"The services weren't set up: {_why(ex)}", getattr(ex, "fix", "Run `autodiag pi install`.")
        )
        trouble.version, trouble.services = __version__, True
        _keep(trouble)
    if by_hand:
        _remember(tries=None, cuts=None)
    half = _read(state_path()).get("switching")  # a switch didn't end: that is repaired before anything else
    if half and not _ready():
        _remember(switching=None, tries=None)
        half = None
    if (
        half
        and not newer(_ready()["version"], __version__)
        and (_by_hand(_read(state_path()), env) or newer(__version__, _ready()["version"]))
    ):  # it, or a newer one, was installed by hand
        half = None
        if told()["failed"] is None:
            _remember(failed=None)
    if not half and (ready := _ready()):
        if not newer(ready["version"], __version__) or _replaced(_read(state_path()), ready):
            forget_download()  # it, or a newer one, came another way; or how autodiag is installed changed
    # by hand, a version that waits for a drive to end stays: a new download could fail and leave none
    if not half and (not _ready() or (by_hand and not drive_running(data_home()))):
        try:
            version = newest()
        except NotUpdated as ex:
            if not _ready():
                if trouble:
                    trouble.again = ex.again
                raise (trouble or ex) from None
        else:
            waiting = _ready().get("version", __version__)
            if not newer(version, waiting):
                if waiting == __version__:
                    if trouble:
                        raise trouble
                    failed = _read(state_path()).get("failed") or {}
                    if failed.get("version") != __version__ or not pi.services_in_trouble():
                        _remember(failed=None)
                    return UP_TO_DATE
            elif not by_hand and _skipped(version):
                again = "the next boot tries again, or `autodiag pi update` now"
                return f"{version} is out, but it was tried in this boot; {again}"
            else:
                try:
                    version = download(version, env)
                except NotUpdated as ex:
                    ex.version = version
                    raise
                pi.log(f"downloaded {version}")
    ready = _ready()
    version, asked = ready["version"], ready.get("asked", ready["version"])
    if not by_hand and not pi.update_setting(data_home())[0]:
        forget_download(cache=True, said="updates were turned off")  # else the next boot would switch to it
        return "updates were turned off"
    _switch_now()
    if _read(state_path()).get("switched"):
        _finish_as_new(env)
        return f"updated to {version}"
    st = _read(state_path())
    if _ready() and not st.get("switching"):
        if full := _make_room():
            raise full
        return f"{version} is downloaded and waits: {st.get('waiting') or 'try again.'}"
    failed = st.get("failed")
    if isinstance(failed, dict) and failed.get("version") == asked:
        _make_room()
        ex = NotUpdated(failed["why"], failed["fix"])
        ex.version = asked
        raise ex
    raise NotUpdated(f"The switch to {version} didn't happen.", "Run `autodiag pi update` again.", failed=False)


def _keep(ex: Exception) -> str:
    """Record why there was no update; returns it."""
    why = _why(ex)
    with contextlib.suppress(UserError, OSError):  # a full disk: `pi status` looks for that itself
        if getattr(ex, "failed", True):
            version, cut = getattr(ex, "version", None), getattr(ex, "again", 0) == pi_wait.NOT_ANSWERED
            _fail(version, why, _fix(ex), getattr(ex, "services", False), cut=cut)
        _result(why)
    return why


def look() -> tuple[str, int]:
    """What `pi_wait` runs when the network connects. Nobody is watching: what goes wrong is kept for `pi status`, and
    the next boot tries again. Returns what happened, and the code that asks for another look in this boot, or 0."""
    on, bad = pi.update_setting(data_home())
    if not on:
        return _result(f"can't read [pi] update: {bad}" if bad else "updates are off"), 0
    full = None
    try:
        with _updating():
            pass
    except OSError as ex:
        if _no_space(ex):  # not even for the lock, so no other update runs
            full = _make_room()
    with _updating() as ours:
        if not ours:
            return "another update is running", pi_wait.BUSY
        if full := full or _make_room():
            return _keep(full), 0
        if pi.wait_online():
            pi.wait_clock()  # a clock that is far off can't check PyPI's certificate
        try:
            env = _check()
            if version_of(env)[0] not in (None, __version__) and "AUTODIAG_STARTED_OVER" not in os.environ:
                _start_over(env)  # a service switched meanwhile
            result = _update(env, by_hand=False)
        except Exception as ex:  # a bug too: `pi status` is the only place anyone would see it
            return _keep(ex), getattr(ex, "again", 0)
        return _result(result), 0


@contextlib.contextmanager
def _full_said() -> Iterator[None]:
    """Says a full disk in words instead of as an unexpected error."""
    try:
        yield
    except OSError as ex:
        if not _no_space(ex):
            raise
        raise NotUpdated(_why(ex), FULL_FIX) from ex


def update_now() -> pi.Report:
    """`autodiag pi update`: the whole job at once, whatever the setting."""
    env = _check()
    if term.active():
        term.console()  # Rich is loaded now, not from files that were replaced meanwhile
    with _full_said(), _updating() as ours:
        if not ours:
            fix = "Wait for it, and see `autodiag pi status`."
            raise NotUpdated("Another update is running.", fix, error="update_running")
        has = version_of(env)[0]
        if has not in (None, __version__):
            raise NotUpdated(f"autodiag was just updated to {has}.", "Run `autodiag pi update` again.", failed=False)
        st, ready = _read(state_path()), _ready()
        half = ready and not newer(__version__, ready["version"]) and not _by_hand(st, env)
        was = (half and st.get("switching")) or __version__  # a half-done switch's old one
        try:
            result = _update(env, by_hand=True)
        except (UserError, OSError) as ex:
            _keep(ex)
            told_it = __version__ in getattr(ex, "cause", "") or getattr(ex, "services", False)
            if isinstance(ex, NotUpdated) and not told_it and not _read(state_path()).get("switching"):
                ex.cause = f"{ex.cause} autodiag {version_of(env)[0] or __version__} stays installed."
                ex.args = (ex.cause,)
            raise
        _result(result)
    waiting = told()["waiting"]
    has = version_of(env)[0] or __version__
    done = not waiting and result != UP_TO_DATE
    if result == UP_TO_DATE:
        lines = [f"autodiag {__version__} is {UP_TO_DATE}."]
    elif done:
        lines = [f"Updated autodiag {f'to {has}' if was == '?' else f'from {was} to {has}'}."]
    else:
        lines = [result]
    services = pi._read_unit(pi.AGENT_UNIT) is not None
    if waiting:
        lines += [f"autodiag {has} is still the installed one.", waiting["next"]]
    elif told()["failed"]:
        failed = told()["failed"]
        lines.append(f"{failed['why']} {failed['fix']}")
    elif done and services:
        lines.append("Its services are set up and running. The agent session was left alone.")
    return pi.Report(
        data={
            "from": was,
            "version": has,
            "upgraded": done,
            "waiting": waiting,
            "failed": None if waiting else told()["failed"],
            "said": result,
        },
        lines=lines,
    )


def _wait_begins() -> tuple[str, int]:
    """`pi_wait`'s first step. The setting may be off without an install since."""
    after_boot()
    return "", pi_wait.OFF if pi.update_setting(data_home())[0] is False else 0


STEPS = {"look": look, "switch": switch, "finish": finish, "after_boot": _wait_begins}


def main(argv: list[str]) -> int:
    """`python -m autodiag.pi_update` with a step, for the services and an older version. What it prints is in the
    journal. `look` ends with a code of `pi_wait` only when that asks for it: to 0.8.0's service one is a failure."""
    if len(argv) != 1 or argv[0] not in STEPS:
        print(f"one of: {', '.join(STEPS)}", file=sys.stderr)
        return int(ExitCode.USAGE)
    try:
        said = STEPS[argv[0]]()
    except (UserError, OSError) as ex:
        print(f"error: {_why(ex)}", file=sys.stderr)
        return 1
    code = 0
    if isinstance(said, tuple):
        said, code = said
    if said and isinstance(said, str):
        print(said, flush=True)
    return code if pi_wait.CODES in os.environ else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
