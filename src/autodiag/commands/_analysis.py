"""Helpers shared by the analysis commands (not a command: the registry skips modules starting with `_`).

The analysis modules were ported from the old repo with their own `main(argv)` intact: it picks the files, runs the
verdict and prints the report. A command builds that argv from its own arguments and runs `main` once through
`run_old`, which keeps what it printed as the result's text, records what the module's verdict function returned
as the result's data, lists the files it changed in the vehicle folder, and turns `sys.exit("message")` or a failing
exit status into a UserError that names the fix.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import io
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

from autodiag import term
from autodiag.commands._common import _Tee, add_vehicle_argument, text_of, vehicle_dir
from autodiag.contract import DataError, Result
from autodiag.scan_data import UnreadableFile

__all__ = ["OldRun", "add_vehicle_argument", "jsonable", "run_old", "vehicle_dir"]


@dataclass
class OldRun:
    status: int | None
    text: str
    data: Any = None
    files: list[str] = field(default_factory=list)


def jsonable(value: Any) -> Any:
    """`value` as plain JSON types (paths, dates and tuples become strings and lists), the way the old `--json` wrote
    it."""
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    out: dict[str, tuple[int, int]] = {}
    if not root.is_dir():
        return out
    for dirpath, _, names in os.walk(root):
        for name in names:
            p = os.path.join(dirpath, name)
            with contextlib.suppress(OSError):
                st = os.stat(p)
                out[p] = (st.st_mtime_ns, st.st_size)
    return out


UNREADABLE_FIX = (
    "A file this command reads is corrupt or not the kind it expects (a scan, a log.csv, the car's JSON files). "
    "Pass the right file, or move the bad one out of the vehicle folder."
)


def _check_json_shapes(argv: list[str]) -> None:
    """Every JSON file the module may read (a .json argument, the vehicle folder's *.json and scans/*.json) holds a
    JSON object. A valid file of the wrong shape (a list, null) would otherwise crash deep in the ported code."""
    paths: list[Path] = []
    for a in argv:
        p = Path(a)
        if p.suffix == ".json" and p.is_file():
            paths.append(p)
        elif p.is_dir() and (p / "profile.md").is_file():
            paths += [*p.glob("*.json"), *(p / "scans").glob("*.json")]
    for p in paths:
        try:
            value = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue  # unreadable files are reported where the module reads them
        if not isinstance(value, dict):
            raise DataError(
                "unreadable_file", f"{p} holds a JSON {type(value).__name__}, not an object.", UNREADABLE_FIX
            )


@contextlib.contextmanager
def _record(module: ModuleType, name: str | None, box: list) -> Iterator[None]:
    """While active, every outermost call of module.<name> stores its return value in box (the last one wins)."""
    if name is None:
        yield
        return
    real = getattr(module, name)
    depth = [0]

    def wrapper(*a, **kw):
        depth[0] += 1
        try:
            got = real(*a, **kw)
        finally:
            depth[0] -= 1
        if depth[0] == 0:
            box[:] = [got]
        return got

    with mock.patch.object(module, name, wrapper):
        yield


def run_old(
    module: ModuleType,
    argv: list[str],
    *,
    error: str,
    fix: str,
    record: str | None = None,
    vdir: Path | None = None,
    ok: tuple[int | None, ...] = (0, None),
    cwd: Path | None = None,
    live: bool = False,
) -> OldRun:
    """Run module.main(argv) once. `record`: the name of the module function whose return value is the data.
    `vdir`: the vehicle folder whose changed files are listed. `ok`: exit statuses that are a result, not an error
    (parts gate returns 2 when the gate is closed). `cwd`: run from there (tools that read the current folder).
    `live`: also show what it prints on stderr as it happens (a guide that runs for minutes)."""
    out, err, box = (_Tee(sys.stderr) if live else io.StringIO()), io.StringIO(), []
    _check_json_shapes(argv)
    before = _snapshot(vdir) if vdir else {}
    status: int | None
    with contextlib.ExitStack() as stack:
        if live:
            stack.enter_context(term.progress(out))
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        stack.enter_context(_record(module, record, box))
        if cwd is not None:
            stack.enter_context(contextlib.chdir(cwd))
        try:
            status = module.main(argv)
        except SystemExit as ex:
            if ex.code not in (None, 0) and not isinstance(ex.code, int):
                raise DataError(error, str(ex.code), fix) from None
            status = ex.code
        except UnreadableFile as ex:  # names the file and what is wrong with it
            raise DataError("unreadable_file", str(ex), UNREADABLE_FIX) from ex
        except (json.JSONDecodeError, UnicodeDecodeError, csv.Error, FileNotFoundError, IsADirectoryError) as ex:
            # A file the module read is corrupt, binary or missing. The old tools crashed with a traceback here.
            # Anything else (a bug) goes on to the cli's internal-error handler.
            raise DataError("unreadable_file", f"{type(ex).__name__}: {ex}", UNREADABLE_FIX) from ex
        if live and (status if isinstance(status, int) or status is None else 0) not in ok:
            out.keep = True  # it ends in an error: the live panel leaves its lines on screen (term.progress)
    returned = status if not isinstance(status, int) else None
    status = status if isinstance(status, int) or status is None else 0
    printed = text_of(out) if live else out.getvalue().rstrip()
    text = "\n".join(x for x in (printed, err.getvalue().rstrip()) if x)
    if status not in ok:
        raise DataError(error, " ".join(text.split()) or f"stopped with exit status {status}", fix)
    after = _snapshot(vdir) if vdir else {}
    files = sorted(p for p, t in after.items() if before.get(p) != t)
    data = box[0] if box else returned
    return OldRun(status, text, None if data is None else jsonable(data), files)


def result(run: OldRun, **data: Any) -> Result:
    return Result(data=data, text=run.text, files=run.files)


def add_file_argument(parser: argparse.ArgumentParser, what: str) -> None:
    parser.add_argument("file", nargs="?", help=f"{what} (default: the newest one in the vehicle folder)")


def existing(path: str | None, vdir: Path, sub: str) -> str | None:
    """A file argument as the old tools took it: as given, else under the vehicle's <sub>/ folder."""
    if path is None:
        return None
    p = Path(path).expanduser()
    if not p.exists() and (vdir / sub / p.name).exists():
        p = vdir / sub / p.name
    if not p.exists():
        raise DataError("file_not_found", f"No file at {path}.", f"Pass a file in {vdir / sub}, or leave it out.")
    return str(p)


Runner = Callable[[argparse.Namespace], Result]
