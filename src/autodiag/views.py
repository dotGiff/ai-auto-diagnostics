"""Terminal views (ticket 30): Rich renderables some commands hand to `autodiag.term` through `Result.view`.

Each function reads only what the command already put in its result data (plus a few lines of its plain text), and
is called only on a terminal, so Rich is imported inside the functions. `--json` and the plain text never see these.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from autodiag import class2_mode06, code_titles, term
from autodiag import scan_data as sd

GRADE_STYLE = {"A": "bold green", "B": "green", "C": "yellow", "D": "bold red", "F": "bold red"}
READINESS = {"complete": ("complete", "green"), "incomplete": ("incomplete", "bold red")}
CODE_KINDS = (("stored", "Stored"), ("pending", "Pending"), ("permanent", "Permanent"))


def _table(*columns: str, title: str | None = None) -> Any:
    from rich import box
    from rich.table import Table

    table = Table(title=title, title_justify="left", title_style="bold", box=box.SIMPLE_HEAD, pad_edge=False)
    for name in columns:
        table.add_column(name, header_style="bold")
    return table


def _yes_no(on: bool | None, bad_when_on: bool = True) -> Any:
    from rich.text import Text

    if on is None:
        return Text("not read", style="yellow")
    style = "bold red" if on == bad_when_on else "green"
    return Text("on" if on else "off", style=style)


# ---- scan ----


def scan(rec: Mapping[str, Any], text: str) -> Any:
    """A scan at a glance: the car's state, the codes with their titles, the freeze frame, readiness, failed Mode 6
    tests, the car-shopping lines and flags. `text` is the scan's plain text, for the lines it shares with the view.
    The full read stays in the saved scan; `--plain` prints all of it."""
    from rich.console import Group
    from rich.panel import Panel
    from rich.text import Text

    from autodiag import report

    head = Text.assemble(
        ("Check engine light ", "bold"),
        _yes_no(rec.get("mil")),
        ("   Battery ", "bold"),
        (f"{rec['battery_v']} V" if rec.get("battery_v") is not None else "not read", "cyan"),
        ("   Protocol ", "bold"),
        (str(rec.get("protocol") or "?"), ""),
    )
    if rec.get("vin_last6"):
        head.append_text(Text.assemble(("   VIN ending ", "bold"), (str(rec["vin_last6"]), "")))
    lines = text.split("\n")
    ids = [ln for ln in lines if ln.startswith(("Calibration ID:", "CVN:"))]
    parts: list[Any] = [head]
    if rec.get("dtc_count") is not None:
        count_style = "bold red" if rec["dtc_count"] else "green"
        parts.append(Text.assemble(("DTC count ", "bold"), (str(rec["dtc_count"]), count_style)))
    parts += [term.styled(ln) for ln in ids]
    parts += [Text.assemble(("Since codes cleared: ", "bold"), report._since_clear(dict(rec))), Text()]
    parts += [_codes_table(rec), Text()]
    frame = rec.get("freeze_frame") or {}
    if frame.get("dtc"):
        bits = [
            f"{name.replace('_', ' ').lower()} {v.get('value')}{_unit(v.get('units'))}"
            for name, v in (frame.get("pids") or {}).items()
            if isinstance(v, dict) and v.get("value") is not None
        ]
        line = Text.assemble(("Freeze frame ", "bold"), (str(frame["dtc"]), "bold yellow"))
        if bits:
            line.append(": " + ", ".join(bits))
        parts += [line, Text()]
    modules = _module_lines(lines)
    if modules:
        parts += [Text("Other modules", style="bold"), *(term.styled(ln) for ln in modules), Text()]
    elif rec.get("module_codes"):
        parts += [Text("Other modules' codes (--modules): in the saved scan.", style="yellow")]
    warnings = [ln for ln in lines if ln.startswith(WARNING_LINES) and ln not in modules]
    parts += [Text(ln, style="bold yellow") for ln in warnings]
    not_read = [k for k in rec.get("not_read") or [] if k != "codes"]
    if not_read:
        parts += [Text(f"Not read: {', '.join(not_read)} (see the saved scan).", style="yellow")]
    readiness = rec.get("readiness") or {}
    if not readiness and "readiness" not in not_read:
        parts.append(Text("Readiness: not read", style="yellow"))
    if readiness:
        table = _table("Monitor", "Status", title="Readiness")
        for name, status in readiness.items():
            label, style = READINESS.get(status, (str(status).replace("_", " "), "dim"))
            table.add_row(_monitor(name), Text(label, style=style))
        parts.append(table)
    failed = [t for t in sd.mode06_tests(dict(rec)) if t.get("status") == "FAIL"]  # evap split pairs merged
    if failed:
        table = _table("Test", "Value", "Limits", title="Mode 6 tests outside their limits")
        for m in failed:
            name = m.get("mid_name") or f"MID {m.get('mid')}"
            limits = f"{m.get('min')} to {m.get('max')} {m.get('units') or ''}".rstrip()
            value = Text(f"{m.get('value')} {m.get('units') or ''}".rstrip(), style="bold red")
            table.add_row(Text(str(name)), value, Text(limits))
        parts.append(table)
    class2 = class2_mode06.results(dict(rec))
    if class2 or class2_mode06.lost(dict(rec)):
        parts.append(Text(f"GM Class 2 Mode 06: {class2_mode06.summary(dict(rec))}."))
    failed = [r for r in class2 if r["status"] == "FAIL"]
    if failed:
        table = _table("Test", "Value", "Limit", title="GM Class 2 Mode 6 tests outside their limits")
        for r in failed:
            value = Text(f"{r['value']:.7g} {r['unit']}", style="bold red")
            table.add_row(Text(class2_mode06.label(r)), value, Text(class2_mode06.limit_text(r)))
        parts.append(table)
    shopping = _section(lines, "## Car shopping")
    if shopping:
        parts += [Text("Car shopping", style="bold"), *(term.styled(ln) for ln in shopping)]
    parts += [Text(), Text("Everything read is in the saved scan; add --plain to print it all here.", style="dim")]
    title = f"[bold]Scan {_escape(str(rec.get('file') or ''))}[/]"
    return Panel(Group(*parts), title=title, title_align="left", expand=False)


# Lines of the scan text that warn about the read itself; the view shows each one as printed.
WARNING_LINES = ("couldn't read:", "WARNING:", "ECU did not answer")


def _module_lines(lines: Sequence[str]) -> list[str]:
    """`scan --modules`: its "Module codes (...)" line, every module line under it, and its warning, as printed."""
    out: list[str] = []
    for ln in lines:
        if ln.startswith("Module codes ("):
            out.append(ln)
        elif out and (ln.startswith("  ") or ln.startswith("WARNING: couldn't confirm the adapter")):
            out.append(ln)
        elif out:
            break
    return out


def _section(lines: Sequence[str], heading: str) -> list[str]:
    """The lines under a `## heading` of the scan text, up to the next blank line, heading or raw-replies line."""
    if heading not in lines:
        return []
    out = []
    for ln in lines[lines.index(heading) + 1 :]:
        if not ln.strip() or ln.startswith(("## ", "(Raw replies")):
            break
        out.append(ln)
    return out


def _unit(units: Any) -> str:
    short = {"degree_Celsius": " °C", "percent": " %", "rpm": " rpm", "revolutions_per_minute": " rpm", "volt": " V"}
    return short.get(str(units), f" {units}" if units else "")


def _monitor(name: str) -> str:
    """MISFIRE_MONITORING -> Misfire, EGR_VVT_SYSTEM_MONITORING -> EGR VVT system."""
    words = name.removesuffix("_MONITORING").split("_")
    words = [w if w in ("EGR", "VVT", "NMHC", "NOX", "PM") else w.lower() for w in words]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def _codes_table(rec: Mapping[str, Any]) -> Any:
    from rich.text import Text

    ecus = rec.get("ecus") or {}
    rows = [
        (ecu, label, code) for ecu, lists in ecus.items() for key, label in CODE_KINDS for code in lists.get(key) or []
    ]
    gaps = sd.code_gaps(rec)  # code lists that are unknown, never "no codes"
    if "codes" in (rec.get("not_read") or []):
        gaps = {k: gaps.get(k, "the scan stopped before it was read") for k, _ in CODE_KINDS} | gaps
    if not rows and not gaps:
        count = rec.get("dtc_count") or 0
        if count or rec.get("mil"):  # the car says it has codes the lists don't hold: never "no trouble codes"
            why = (
                f"the car reports {count} code{'s' if count != 1 else ''}" if count else "the check engine light is on"
            )
            return Text(f"Trouble codes: {why}, but none were read. See the saved scan.", style="bold yellow")
        return Text("No trouble codes.", style="green")
    table = _table("Module", "Kind", "Code", "What it means", title="Trouble codes")
    for ecu, label, code in rows:
        style = "bold red" if label != "Pending" else "yellow"
        title = code_titles.title(code) or ""
        table.add_row(Text(ecu), Text(label, style=style), Text(code, style="bold yellow"), Text(title))
    for key, label in CODE_KINDS:
        if key in gaps:
            table.add_row(
                "", Text(label, style="yellow"), Text("unknown", style="yellow"), Text(f"not read: {gaps[key]}")
            )
    return table


# ---- triage ----


def triage(data: Mapping[str, Any], headline: str, gap_lines: Sequence[str]) -> Any:
    """The codes in triage order as a table, safety rows first in red, then what wasn't read and the safety stops."""
    from rich.console import Group
    from rich.panel import Panel
    from rich.text import Text

    parts: list[Any] = [term.styled(headline)]
    codes = data.get("codes") or []
    stops = {s["id"]: s for s in data.get("safety_stops") or []}
    for entry in codes:
        if entry.get("safety"):
            stop = stops.get(entry.get("safety_stop"), {})
            body = Text.assemble(
                ("Check: ", "bold"), stop.get("sign", ""), ("\nIf so: ", "bold"), stop.get("action", "")
            )
            parts.append(Panel(body, title=f"[bold red]SAFETY {entry['code']}[/]", border_style="red", expand=False))
    if codes:
        table = _table("Code", "Rank", "What it is", "First move")
        for entry in codes:
            row, family = entry.get("triage"), entry.get("family")
            what = Text(row["name"] if row else "no triage row", style="bold")
            if family:
                what.append(f"\n{family['meaning']}. Usual causes: {family['causes']}.", style="")
                if row:
                    what.append(f" First test: {family['first_test']}.", style="")
            elif entry.get("note"):
                what.append(f"\n{entry['note']}", style="")
            move = (row or {}).get("first_move") or (family or {}).get("first_test") or ""
            code = Text(entry["code"], style="bold red" if entry.get("safety") else "bold yellow")
            code.append(f"\n{', '.join(entry.get('found_in') or [])}", style="dim")
            table.add_row(code, str(row["rank"]) if row else "-", what, term.styled(move))
        parts.append(table)
    if gap_lines:
        title = "Not read" if data.get("unread") else "Not fully read"
        parts.append(Panel(term.styled("\n".join(gap_lines)), title=title, border_style="yellow", expand=False))
    elif data.get("unread"):
        parts.append(Text(f"Not read: {', '.join(data['unread'])}.", style="yellow"))
    elif not codes and data.get("no_codes"):
        parts.append(term.styled(str(data["no_codes"])))
    if stops:
        lines = Text()
        for i, s in enumerate(stops.values()):
            lines.append(f"{s['sign']}", style="bold")
            lines.append(f": {s['action']}.")
            if i < len(stops) - 1:
                lines.append("\n")
        parts.append(Panel(lines, title="Before any test, stop if", border_style="red", title_align="left"))
    return Group(*parts)


# ---- scorecard, report ----


def graded_panel(text: str, letter: str | None) -> Any:
    """Text in a panel whose border and title carry the grade colour (scorecard status and grade)."""
    from rich.panel import Panel

    head, _, body = text.partition("\n")
    style = GRADE_STYLE.get((letter or "")[:1], "cyan")
    title = f"[{style}]{_escape(head)}[/]"
    return Panel(term.styled(body) if body else "", title=title, title_align="left", border_style=style, expand=False)


def report(data: Mapping[str, Any], text: str) -> Any:
    """The car file's status line in a panel: red when the car has any stored, pending or permanent code, yellow
    when a code list is unknown (not read, or no scan yet), otherwise neutral: the status line is the verdict, and
    the frame never says all clear (the light, a recent clear or the grade can still be bad)."""
    from rich.panel import Panel

    codes = data.get("codes") or {}
    lists = [codes.get(k) for k, _ in CODE_KINDS]
    style = "red" if any(lists) else "yellow" if any(v is None for v in lists) else "cyan"
    body = term.styled(text.replace("**Status:** ", "Status: ", 1))
    return Panel(body, title=f"[bold]{_escape(str(data.get('vehicle')))}[/]", title_align="left", border_style=style)


# ---- next ----


def next_plan(lines: Sequence[str], steps: Sequence[Mapping[str, Any]]) -> Any:
    """`next show` and `next set`: the plan's head lines, then its steps as a table."""
    from rich.console import Group
    from rich.text import Text

    asks = {"none": ("runs", "green"), "yes-in-chat": ("asks y/N", "yellow"), "go-only": ("typed yes in go", "red")}
    head = [
        ln for ln in lines if not ln.startswith(" ") and not ln.startswith(("Saved stamp:", "It replaced", "There was"))
    ]
    tail = [ln for ln in lines if ln.startswith(("Saved stamp:", "It replaced", "There was"))]
    table = _table("#", "Step", "Asks", "Why")
    for s in steps:
        if s.get("kind") == "pause":
            table.add_row(str(s.get("step")), Text(f"pause: {s.get('text')}", style="magenta"), "", "")
            continue
        command = s.get("command") or f"autodiag {s.get('saved_command')} ({s.get('missing')})"
        label, style = asks.get(str(s.get("confirm")), (str(s.get("confirm")), ""))
        reason = Text(str(s.get("reason") or ""))
        table.add_row(str(s.get("step")), Text(command, style="cyan"), Text(label, style=style), reason)
    return Group(*(term.styled(ln) for ln in head), table, *(term.styled(ln) for ln in tail))


def _escape(text: str) -> str:
    from rich.markup import escape

    return escape(text)
