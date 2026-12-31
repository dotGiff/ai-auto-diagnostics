"""Spoken cues for hands-on steps: "Spray the purge hose now", "Hold 2,500", "Let go". `autodiag cue`.

Ported from the old repo's `tools/cue.py`. A top-level module, not part of `capture/`: analysis (charging,
misfire) speaks cues without touching the car. Globs are relative to the vehicle folder. A plain TEXT cue needs no
vehicle; only --when and --stats read the vehicle folder.

Wait first (all optional, in this order):
  --when GLOB          wait until a file matching GLOB exists (newest wins, never *_annotated.csv)
  --active             ...and was written in the last 15 s (a logger is running)
  --until COND         ...and its last row meets COND, e.g. 't_s>=120', 'event!=fan-cycle'
                       (repeatable; word form t_s:ge:120)
  --timeout S          give up after S seconds (exit 1, says nothing)
  --delay S            then wait S more seconds
Then say TEXT, and optionally:
  --for S              count down S seconds out loud (30, 10, 5..1), then say --then (default "Done")
  --confirm COND       repeat TEXT every --repeat S (default 10) until the newest --when file's last row
                       meets COND, then say --then if given (e.g. confirm 'rpm>=2300' after "Raise to 2,500")
Or, instead of TEXT:
  --stats              say a short summary of the newest scan, or of that day's newest key-on scan (RPM 0):
                       light, stored/pending/permanent codes, monitors not ready, battery volts. Files only, no adapter.
Prints `CUE HH:MM:SS <text>` for every cue, before speaking (also when voice is off or speech fails), so the
session can write the same words in chat: the owner may be out of earshot.
Speech follows `[voice] enabled` in config.toml (or AUTODIAG_VOICE=0/1); when off, cues are printed only.
"""

from __future__ import annotations

import datetime as dt
import glob as globmod
import os
import re
import sys
import time
from pathlib import Path

from autodiag import scan_data as sd
from autodiag import voice as pu
from autodiag.contract import UsageError


def _bad(msg):
    raise UsageError("bad_cue", msg + ".", "See `autodiag cue --help`.")


# ------------------------------------------------------------------------------------- file helpers
# Ported from the old repo's diag.py (matches, last_row, parse_cond, cond_ok).
def matches(vdir, pattern):
    """Files matching pattern under vdir, newest first, never *_annotated.csv or a drive's *_capture_*.json. vdir: a
    folder, or a list of folders as glob patterns (for_car.running_logs)."""
    roots = vdir if isinstance(vdir, list) else [str(vdir)]
    hits = dict.fromkeys(Path(p) for r in roots for p in globmod.glob(os.path.join(r, pattern), recursive=True))
    hits = [
        p
        for p in hits
        if p.is_file()
        and not p.name.endswith("_annotated.csv")
        and not ("_capture_" in p.name and p.name.endswith(".json"))
    ]
    return sorted(hits, key=_written, reverse=True)


def _written(path):
    try:
        return path.stat().st_mtime
    except OSError:  # a log is moved to its car's folder when it ends
        return 0.0


def last_row(path):
    """(header, last complete data row) of a CSV as two lists of strings, or (header, None)."""
    with open(path, "rb") as f:
        header = f.readline().decode("utf-8", "replace").rstrip("\r\n").split(",")
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - 65536))
        tail = f.read().decode("utf-8", "replace")
    lines = tail.split("\n")[:-1]  # drop a partly written last line
    lines = [ln.rstrip("\r") for ln in lines if ln.strip()]
    if not lines or lines[-1].split(",") == header:
        return header, None
    return header, lines[-1].split(",")


COND = re.compile(r"^\s*([^<>=!]+?)\s*(>=|<=|!=|=|>|<)\s*(.*?)\s*$")
WORD_COND = re.compile(r"^\s*([^:]+):(ge|le|gt|lt|eq|ne):(.*?)\s*$")
WORD_OPS = {"ge": ">=", "le": "<=", "gt": ">", "lt": "<", "eq": "=", "ne": "!="}


def parse_cond(s):
    m = WORD_COND.match(s)
    if m:
        return m.group(1), WORD_OPS[m.group(2)], m.group(3)
    m = COND.match(s)
    if not m:
        raise UsageError(
            "bad_condition",
            f"{s!r} is not a condition.",
            "Use 'COL>=VALUE' (ops >= <= > < = !=) or COL:ge:VALUE (ge le gt lt eq ne).",
        )
    return m.groups()


def cond_ok(header, row, cond):
    col, op, want = cond
    if row is None or col not in header:
        return False
    i = header.index(col)
    have = row[i] if i < len(row) else ""
    try:
        a, b = float(have), float(want)
    except ValueError:
        if op in ("=", "!="):
            return (have == want) == (op == "=")
        return False
    return {">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b, "=": a == b, "!=": a != b}[op]


COUNT_MARKS = (60, 30, 20, 10, 5, 4, 3, 2, 1)


def cue(text):
    """Print `CUE HH:MM:SS text` (always, first, so the session can write it in chat), then speak it."""
    pu.say_cue(text, wait=True, stamp=f"{dt.datetime.now():%H:%M:%S}")  # when voice is off, the CUE line is all


def _n(n, word):
    return f"{n} {word}" + ("" if n == 1 else "s")


def stats_text(vdir):
    """Short spoken summary of a saved scan (scans/scan_*): the newest key-on scan (pids read, RPM exactly 0) from
    the same day as the newest scan, else the newest scan. Says which: "Key-on scan <date time>" or "Scan <date
    time>". Check engine light, codes, monitors not ready, battery volts. Read-only: files only, never the adapter.
    None when there's no scan."""
    files = sd.scan_files(vdir)
    if not files:
        return None

    def key_on(r):
        if "pids" in sd.not_read(r):
            return False
        rpm = ((r.get("pids") or {}).get("RPM") or {}).get("value")
        return isinstance(rpm, (int, float)) and not isinstance(rpm, bool) and rpm == 0

    newest = sd.load_scan(files[-1]) or {}
    day = str(newest.get("taken_at") or "")[:10]
    rec = newest
    for p in reversed(files):
        r = newest if p == files[-1] else (sd.load_scan(p) or {})
        if str(r.get("taken_at") or "")[:10] != day:
            break  # older days: fall back to the newest scan
        if key_on(r):
            rec = r
            break
    taken = str(rec.get("taken_at") or "")
    label = "Key-on scan" if key_on(rec) else "Scan"
    parts = [f"{label} {taken[5:10].replace('-', '/')} at {taken[11:16]}." if len(taken) >= 16 else f"{label}."]
    nr, bad = sd.not_read(rec), sd.unreadable(rec)
    mil = rec.get("mil")
    parts.append(
        "Check engine light unknown."
        if mil is None or "readiness" in nr
        else f"Check engine light {'on' if mil else 'off'}."
    )
    codes = rec.get("codes") or {}
    raw = rec.get("raw_dtc") or {}
    stopped = {sd.DTC_MODES[m] for m in sd.DTC_MODES if m not in raw} if "codes" in nr else set()  # never asked
    gaps = sd.code_gaps(rec)
    silent = sd.not_read_from(gaps)  # modules that didn't answer: the others' codes are real (ticket 16)
    garbled = {k for k, why in gaps.items() if why.startswith(sd.DECODE_GAP)}  # a bad reply too: unreadable
    for kind in ("stored", "pending", "permanent"):
        got = codes.get(kind) or []
        if kind in silent and kind not in garbled and not got:
            parts.append(f"No {kind} codes from the modules that answered.")
        elif kind in silent and kind not in garbled:
            parts.append(
                f"{_n(len(got), kind + ' code')}: {', '.join(got[:3])}" + (" and more." if len(got) > 3 else ".")
            )
        elif kind in bad and kind in stopped:
            parts.append(f"{kind.capitalize()} codes not read (the scan stopped).")
        elif kind in bad and gaps.get(kind) == "no ECU answered":
            parts.append(f"{kind.capitalize()} codes unknown: no ECU answered.")
        elif kind in bad:
            parts.append(f"{kind.capitalize()} codes unreadable.")
        elif got:
            parts.append(
                f"{_n(len(got), kind + ' code')}: {', '.join(got[:3])}" + (" and more." if len(got) > 3 else ".")
            )
        else:
            parts.append(f"No {kind} codes.")
    by_ecus = {}
    for kind, ecus in silent.items():
        by_ecus.setdefault(" and ".join(ecus), []).append(kind)
    for ecus, kinds in by_ecus.items():
        parts.append(f"{' and '.join(kinds).capitalize()} codes: no answer from {ecus}.")
    ready = rec.get("readiness") or {}
    if "readiness" in nr or not ready:
        parts.append("Monitors not read.")
    else:
        inc = sum(1 for v in ready.values() if v == "incomplete")
        parts.append("All monitors ready." if not inc else f"{_n(inc, 'monitor')} not ready.")
    v = rec.get("battery_v")
    if isinstance(v, (int, float)):
        parts.append(f"Battery {v:.1f} volts.")
    return " ".join(parts)


def newest_ok(vdir, glob, conds, active=False):
    """Path of the newest match under vdir whose last row meets all conds (and is fresh if active), else None."""
    hits = matches(vdir, glob)
    if not hits:
        return None
    p = hits[0]
    if active and time.time() - _written(p) > 15:
        return None
    if conds:
        try:
            header, row = last_row(p)
        except FileNotFoundError:  # moved since
            return None
        if not all(cond_ok(header, row, c) for c in conds):
            return None
    return p


def wait_for(vdir, glob, conds, active, deadline, poll):
    while True:
        if newest_ok(vdir, glob, conds, active):
            return True
        if deadline and time.time() > deadline:
            return False
        time.sleep(poll)


def countdown(secs, then):
    start = time.monotonic()
    for mark in COUNT_MARKS:
        if mark >= secs:
            continue
        left = secs - (time.monotonic() - start)
        if left > mark:
            time.sleep(left - mark)
        cue(f"{mark} seconds" if mark >= 10 else str(mark))
    left = secs - (time.monotonic() - start)
    if left > 0:
        time.sleep(left)
    cue(then or "Done")


def run(a, vdir, logs=None):
    """Run one cue (the parsed arguments of `autodiag cue`) against vehicle folder `vdir`. Prints every cue as
    `CUE HH:MM:SS text`; returns 0, or 1 on a timeout or (--stats) when there is no scan. Raises UsageError for
    arguments that don't fit together. logs: where --when looks, instead of vdir (matches)."""
    if a.stats:
        if a.text:
            _bad("--stats takes no TEXT")
        a.text = stats_text(vdir)
        if a.text is None:
            print(f"cue --stats: no scans/scan_* in {Path(vdir) / 'scans'}; run `autodiag scan` first", file=sys.stderr)
            return 1
    elif not a.text:
        _bad("TEXT is required (or --stats)")
    if (a.until or a.active or a.confirm) and not a.when:
        _bad("--until/--active/--confirm need --when GLOB (the log to read)")
    if a.hold and a.confirm:
        _bad("use --for or --confirm, not both")

    vdir = logs or vdir
    deadline = time.time() + a.timeout if a.timeout else None
    if a.when:
        conds = [parse_cond(c) for c in a.until]
        if not wait_for(vdir, a.when, conds, a.active, deadline, a.poll):
            print(f"cue: timed out after {a.timeout:g} s waiting for {a.when}", file=sys.stderr)
            return 1
    if a.delay:
        time.sleep(a.delay)

    cue(a.text)
    if a.hold:
        countdown(a.hold, a.then)
    elif a.confirm:
        conds = [parse_cond(c) for c in a.confirm]
        last = time.time()
        while not newest_ok(vdir, a.when, conds):
            if deadline and time.time() > deadline:
                print(f"cue: timed out before {' and '.join(a.confirm)}", file=sys.stderr)
                return 1
            if time.time() - last >= a.repeat:
                cue(a.text)
                last = time.time()
            time.sleep(a.poll)
        if a.then:
            cue(a.then)
    elif a.then:
        cue(a.then)
    return 0
