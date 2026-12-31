"""`autodiag drive notes ...` (autodiag.drive.notes) as `drive`'s `notes` action, and the voice notes `drive stop`
makes from the cabin recording."""

from __future__ import annotations

import argparse
from pathlib import Path

from autodiag import home
from autodiag.commands._common import live_output, text_of, vehicle_dir
from autodiag.contract import Result, UsageError, UserError
from autodiag.drive import notes, unfiled

SUBS = ("run", "transcribe", "analyze", "pending", "decide")
HELP = "Run `autodiag drive notes run|transcribe|analyze|pending|decide` (see `autodiag drive --help`)."
# dest: (flag, the `drive notes` subs that take it; "stop" = `drive stop`)
FLAGS = {
    "out": ("--out", ("transcribe",)),
    "start_at": ("--start", ("transcribe", "run")),
    "model": ("--model", ("transcribe", "run", "stop")),
    "notes": ("--notes", ("analyze",)),
    "log": ("--log", ("analyze", "run")),
    "align": ("--align", ("analyze", "run")),
    "apply": ("--apply", ("analyze", "run", "stop")),
    "at": ("--at", ("decide",)),
    "check": ("--check", ("decide",)),
    "as_": ("--as", ("decide",)),
    "quote": ("--quote", ("decide",)),
    "reason": ("--reason", ("decide",)),
    "supersede": ("--supersede", ("decide",)),
    "no_notes": ("--no-notes", ("stop",)),
}
REQUIRED = {"transcribe": ("out",), "analyze": ("notes",), "decide": ("at", "check", "as_", "quote")}
AUDIO = ("transcribe", "run")  # the subs that take the recording as an argument


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--out", metavar="CSV", help="notes transcribe: where to write the remarks")
    parser.add_argument(
        "--start",
        dest="start_at",
        metavar="HH:MM:SS",
        help="notes transcribe/run: when the recording started (default: the file's own time)",
    )
    parser.add_argument(
        "--model", help="notes transcribe/run, stop: the speech model (default: small.en; a Pi base.en)"
    )
    parser.add_argument("--notes", metavar="CSV", help="notes analyze: the remarks `notes transcribe` wrote")
    parser.add_argument("--log", metavar="CSV", help="notes analyze/run: the drive log (default: the newest)")
    parser.add_argument(
        "--align", choices=("auto", "none"), help="notes analyze/run: line the remarks up with the data (default auto)"
    )
    parser.add_argument(
        "--apply", action="store_true", help="notes analyze/run, stop: save the remarks into scorecard.json"
    )
    parser.add_argument("--at", metavar="HH:MM:SS", help="notes decide: the remark's time, as `pending` shows it")
    parser.add_argument("--check", metavar="ID", help="notes decide: a scorecard check id")
    parser.add_argument("--as", dest="as_", choices=("warn", "ok", "neutral"), help="notes decide: the reading")
    parser.add_argument("--quote", metavar="TEXT", help="notes decide: the remark's own words that show the reading")
    parser.add_argument("--reason", metavar="TEXT", help="notes decide: why, in a few words")
    parser.add_argument(
        "--supersede",
        metavar="WHY",
        help="notes decide: make an earlier warn milder after someone else wrote the check",
    )
    parser.add_argument("--no-notes", action="store_true", help="stop: don't transcribe the cabin recording")


def _given(ns: argparse.Namespace, dest: str) -> bool:
    v = getattr(ns, dest)
    return v is not None and v is not False


def check_flags(ns: argparse.Namespace) -> None:
    """A notes flag on an action or sub that doesn't take it is an error, never silently ignored."""
    if ns.action == "stop" and ns.no_notes and (ns.apply or ns.model):
        raise UsageError(
            "bad_flag",
            "--no-notes skips the voice notes, so --apply and --model do nothing.",
            "Drop --no-notes, or drop --apply and --model.",
        )
    where = ns.args[0] if ns.action == "notes" and ns.args else ns.action
    for dest, (flag, subs) in FLAGS.items():
        if _given(ns, dest) and where not in subs:
            takes = ", ".join(("`drive stop`" if s == "stop" else f"`drive notes {s}`") for s in subs)
            here = f"drive notes {where}" if ns.action == "notes" and ns.args else f"drive {ns.action}"
            raise UsageError("bad_flag", f"{flag} is for {takes}, not `{here}`.", f"Run it without {flag}.")


def run(ns: argparse.Namespace) -> Result:
    sub, rest = (ns.args[0], ns.args[1:]) if ns.args else (None, [])
    if sub not in SUBS:
        raise UsageError("bad_usage", f"`drive notes` takes {', '.join(SUBS)}, not {sub or 'nothing'}.", HELP)
    want = 1 if sub in AUDIO else 0
    if len(rest) != want:
        msg = "takes the recording's path" if want else "takes no extra arguments"
        raise UsageError("bad_usage", f"`drive notes {sub}` {msg}.", HELP)
    missing = [FLAGS[k][0] for k in REQUIRED.get(sub, ()) if getattr(ns, k) is None]
    if missing:
        raise UsageError("bad_usage", f"`drive notes {sub}` needs {' '.join(missing)}.", HELP)
    if sub == "transcribe" and ns.vehicle:
        raise UsageError(
            "bad_flag",
            "--vehicle is not for `drive notes transcribe` (it writes only --out).",
            "Run it without --vehicle.",
        )
    model = ns.model or notes.default_model()
    align = ns.align or "auto"
    written: list[str] = []
    with live_output() as tee:
        if sub == "transcribe":
            out = notes.transcribe(rest[0], ns.out, ns.start_at, model)
            details = {"notes": str(out)}
            written.append(str(out))
        elif sub == "pending":
            vdir = vehicle_dir(ns, listings=True)
            remarks, rows = notes.pending(vdir)
            notes.print_pending(vdir, remarks, rows)
            details = {"remarks": remarks, "pending": rows}
        elif sub == "decide":
            vdir = vehicle_dir(ns, write=True, listings=True)
            entry = notes.decide(
                vdir, ns.at, ns.check, ns.as_, ns.quote, ns.reason, supersede=ns.supersede, written=written
            )
            details = {"check": ns.check, "decision": entry}
        else:
            vdir = vehicle_dir(ns, write=True, listings=True)
            if sub == "run":
                try:
                    path, results = notes.run(vdir, rest[0], ns.start_at, ns.log, model, align, ns.apply, written)
                except UserError as err:
                    if written:  # transcribed, then analyze refused: the remarks are kept
                        err.fix += (
                            f" The remarks were kept in {written[0]}: rerun `drive notes analyze --notes` on it, "
                            "with --log for the drive's CSV."
                        )
                    raise
            else:
                path, results = ns.notes, notes.analyze(vdir, ns.notes, ns.log, align, ns.apply, written)
            applied = any(Path(f).name == "scorecard.json" for f in written)  # analyze skips --apply with no scorecard
            details = {"notes": str(path), "applied": applied, "remarks": _remarks(results)}
    return Result(data={"action": "notes", "details": {"sub": sub, **details}}, text=text_of(tee), files=written)


def _remarks(results: list[dict]) -> list[dict]:
    keys = ("wall", "text", "label", "kind", "in_log", "suggested", "flags", "data")
    return [{k: r.get(k) for k in keys} for r in results]


def _held(h: Path, held: Path, details: dict, ns: argparse.Namespace, model: str, written: list[str]) -> dict | None:
    """The recording of a drive that waits for its car: only turned into text, since the report and the scorecard are a
    car's. None when the user named the car meanwhile: `details` and `written` then say where the files are now."""
    memo = Path(details["memo"])
    out = held / "logs" / f"{memo.stem}_notes.csv"
    with unfiled.using(held):
        notes.transcribe(memo, out, details.get("recording_started"), model)
    written.append(str(out))
    got = unfiled.file_drive(h, held.name)
    if got.state == "filed":
        details.update(unfiled.moved_paths(details, held, got.folder), waiting=False)
        details.update(unfiled.about(h, details["log"])[0])
        written[:] = unfiled.moved_paths({"files": written}, held, got.folder)["files"]
        for line in unfiled.outcome_lines(h, got):
            print(f"  {line}")
        return None
    again = "`autodiag car file` finishes the notes when you say which car it is"
    if ns.apply:
        again += "; --apply was not used: run `autodiag drive notes analyze --notes <that file> --apply` after that"
    print(f"  Your remarks are in {out}. {again}.")
    return {"status": "held", "notes": str(out), "applied": False, "files": [str(out)]}


def after_stop(h: Path, details: dict, ns: argparse.Namespace, written: list[str]) -> dict | None:
    """What `drive stop` does with the cabin recording: transcribe it and line it up with the log (the old
    `drive stop` behaviour; --no-notes skips it, --apply saves the remarks, --model picks the speech model).
    The drive is already stopped, so a failure here is reported in the result, not raised."""
    memo = details.get("memo")
    if not memo:
        if ns.apply or ns.model:
            print("  No recording kept, so --apply and --model were not used.")
            return {"status": "no_recording"}
        return None
    if ns.no_notes:
        print(f"  Recording {memo}: skipped (--no-notes)")
        return {"status": "skipped"}
    if not details.get("rows"):
        print("  Recording kept, but the log is empty, so there's nothing to line it up with.")
        return {"status": "no_log"}
    if details.get("waiting") and not unfiled.held_folder(h, details["log"]):  # it is still under the car it leaves
        print("  The notes wait until the drive is moved: `autodiag car file` then gives the command that makes them.")
        return {"status": "held", "notes": None, "applied": False, "files": []}
    model = ns.model or notes.default_model()
    print(f"  Transcribing {memo} ({model}; a few minutes on a Pi)…")
    before = len(written)
    made = None  # the remarks, when they are already in text
    try:
        if details.get("waiting"):
            res = _held(h, unfiled.held_folder(h, details["log"]), details, ns, model, written)
            if res:
                return res
            made = Path(written[-1])
        vdir = Path(details["log"]).parent.parent
        if made:
            path = made
            notes.analyze(vdir, made, details["log"], "auto", ns.apply, written)
        else:
            path, _ = notes.run(
                vdir, memo, details.get("recording_started"), details["log"], model, "auto", ns.apply, written
            )
    except Exception as ex:  # noqa: BLE001  (the drive is stopped: report it, never lose the stop's result)
        memo, vdir = details["memo"], unfiled.known(h, details["log"])
        car = ("--vehicle", home.car_name(vdir)) if vdir else ()
        kept = written[before] if len(written) > before else None  # transcribed, then analyze failed
        if isinstance(ex, UserError):
            error, cause, fix = ex.error, ex.cause, ex.fix
        else:
            error, cause = "internal", f"{type(ex).__name__}: {ex}"
            fix = "If it fails again, file an issue."
        if held := unfiled.held_folder(h, details["log"]):  # its files move once it is filed, and the notes are a car's
            file = "`autodiag car file`" if vdir else f"`{home.command('car', 'file', '<name>', held.name)}`"
            fix = f"{fix.removesuffix(', then retry.').rstrip('.')}. The recording stays with the drive: {file} files "
            fix += "it and " + ("finishes the notes." if kept else "prints the command that makes the notes.")
            fix += " Add --apply to that command." if ns.apply and not kept else ""
        elif kept:
            retry = f"`{home.command('drive', 'notes', 'analyze', '--notes', kept, '--log', details['log'], *car)}`"
            fix += f" The remarks were kept in {kept}: retry with {retry}."
        else:  # the drive is stopped, so retrying `drive stop` can't help: name the notes command to run
            start = details.get("recording_started")
            more = [*(("--start", start) if start else ()), *(("--apply",) if ns.apply else ())]
            retry = f"`{home.command('drive', 'notes', 'run', memo, *car, '--log', details['log'], *more)}`"
            if error == "internal":
                fix = f"Retry with {retry}; if it fails again, file an issue."
            else:
                fix = f"{fix.removesuffix(', then retry.').rstrip('.')}, then run {retry}."
        print(f"  Voice notes not made: {cause}\n  fix: {fix}")
        res = {"status": "failed", "error": error, "cause": cause, "fix": fix}
        return {**res, "notes": kept} if kept else res
    applied = any(Path(f).name == "scorecard.json" for f in written[before:])
    return {"status": "done", "notes": str(path), "applied": applied, "files": written[before:]}
