"""Ticket 43: fixes from a real-car test run. Every scan and log here is made up: a fictional Acme Roadster, no VIN,
no real car's numbers."""

import contextlib
import copy
import io
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autodiag import obd_values as ov
from autodiag import scan_data
from autodiag.adapter import session
from autodiag.capture import scan as scan_mod
from autodiag.cli import build_parser, main
from fake_car import FakeCar
from golden_cars import CAN11_SPARK

TESTS = Path(__file__).resolve().parent

SCAN_HEAD = """# Scan 2026-12-10_1000
Battery: 14.4V
Protocol: AUTO, ISO 15765-4 (CAN 11/500)
VIN: n/a
Stored (confirmed)   PCM: {stored}
Pending              PCM: {pending}
Permanent            PCM: {permanent}

## Readiness monitors & live snapshot
MIL (check engine light): OFF   DTC count: 0
  MISFIRE_MONITORING               complete
  FUEL_SYSTEM_MONITORING           complete
  COMPONENT_MONITORING             complete
  CATALYST_MONITORING              complete
  {evap_line}
  OXYGEN_SENSOR_MONITORING         complete
  Distance traveled since codes cleared 300.0 kilometer
  Number of warm-ups since codes cleared 40.0 count

## Mode 6 (on-board test results) — FAIL = value outside limits, (not run) = all zeros
"""


def m6(name, val, lo, hi, unit="ratio"):
    """One Mode 06 line as `autodiag scan` writes it in the .md."""
    mark = "(not run)" if val == lo == hi == 0 else ("<-- FAIL" if not lo <= val <= hi else "")
    return f"  {name:<38s} {'Unknown':<34s} val={val} {unit} min={lo} {unit} max={hi} {unit}   {mark}".rstrip() + "\n"


def run(capsys, *argv):
    code = main([*argv, "--json"])
    return code, json.loads(capsys.readouterr().out)


def car(data_home, capsys):
    code, _ = run(capsys, "scorecard", "init", "roadster", "--year", "2015", "--make", "Acme", "--model", "Roadster")
    assert code == 0
    return data_home / "listings" / "roadster"


def write_scan(d, rows, stored="none", pending="none", permanent="none", evap="complete"):
    evap_line = f"EVAPORATIVE_SYSTEM_MONITORING    {evap}" if evap else ""
    text = SCAN_HEAD.format(stored=stored, pending=pending, permanent=permanent, evap_line=evap_line)
    (d / "scans" / "scan_2026-12-10_1000.md").write_text(text + "".join(rows), encoding="utf-8")


def fill(capsys, d):
    code, out = run(capsys, "scorecard", "fill-obd", d.name)
    assert code == 0, out
    return {c["id"]: c for c in out["checks"]}


GOOD_CATS = [m6("Catalyst Monitor Bank 1", 0.1, 0.0, 0.45), m6("Catalyst Monitor Bank 2", 0.12, 0.0, 0.45)]
PURGE_ONLY = [
    m6('EVAP Monitor (0.020")', 0.0, 0.0, 0.0, "pascal"),
    m6('EVAP Monitor (0.090")', 0.0, 0.0, 0.0, "pascal"),
    m6("Purge Flow Monitor", 12.0, 5.0, 100.0, "percent"),
]


# ----------------------------------------------------------------------------- 1. catalyst codes
def test_a_permanent_bank_2_catalyst_code_fails_the_row_despite_good_ratios(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, GOOD_CATS, permanent="P0430")
    c = fill(capsys, d)
    assert c["catalyst_b2"]["status"] == "fail"
    assert "P0430" in c["catalyst_b2"]["value"] and "P0430" in c["catalyst_b2"]["detail"]
    assert "0.120" in c["catalyst_b2"]["detail"]  # the ratio is still shown
    assert c["catalyst_b1"]["status"] == "pass"  # a bank 2 code says nothing about bank 1


def test_a_stored_or_pending_bank_1_catalyst_code_fails_bank_1(data_home, capsys):
    d = car(data_home, capsys)
    for kind in ("stored", "pending"):
        write_scan(d, GOOD_CATS, **{kind: "P0420"})
        c = fill(capsys, d)
        assert c["catalyst_b1"]["status"] == "fail", kind
        assert c["catalyst_b2"]["status"] == "pass", kind


def test_a_catalyst_code_fails_the_row_when_mode06_has_no_result(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Misfire Cylinder 1", 0.0, 0.0, 65535.0, "count")], stored="P0420")
    assert fill(capsys, d)["catalyst_b1"]["status"] == "fail"


# ----------------------------------------------------------------------------- 2. evap codes and leak tests
def test_a_permanent_evap_leak_code_with_no_leak_test_run_is_a_fail(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, PURGE_ONLY, permanent="P0455, P0457")
    c = fill(capsys, d)["evap"]
    assert c["status"] == "fail"
    assert "P0455" in c["value"] and "P0457" in c["detail"]


def test_no_code_and_no_leak_test_run_is_pending_not_a_pass(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, PURGE_ONLY)  # purge flow ran and passed, both leak tests NOT RUN, evap monitor complete
    c = fill(capsys, d)["evap"]
    assert c["status"] == "pending"
    assert "leak" in c["detail"].lower()


def test_a_pending_evap_code_fails_even_when_a_leak_test_passed(data_home, capsys):
    d = car(data_home, capsys)
    rows = [m6('EVAP Monitor (0.020")', -900.0, -1000.0, 0.0, "pascal")]
    write_scan(d, rows, pending="P0456")
    assert fill(capsys, d)["evap"]["status"] == "fail"


def test_a_leak_test_that_ran_and_passed_with_no_code_still_passes(data_home, capsys):
    d = car(data_home, capsys)
    rows = [*PURGE_ONLY[1:], m6('EVAP Monitor (0.020")', -900.0, -1000.0, 0.0, "pascal")]
    write_scan(d, rows)
    assert fill(capsys, d)["evap"]["status"] == "pass"


def test_purge_flow_alone_with_no_monitor_line_is_pending_not_a_pass(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Purge Flow Monitor", 12.0, 5.0, 100.0, "percent")], evap=None)
    c = fill(capsys, d)["evap"]
    assert c["status"] == "pending" and "purge" in c["detail"]


def test_fill_obd_run_again_says_the_codes_once(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Catalyst Monitor Bank 1", 0.1, 0.0, 0.45)], permanent="P0455", evap=None)
    for _ in range(3):
        c = fill(capsys, d)["evap"]
    assert c["status"] == "fail" and c["detail"].count("P0455") == 1


def test_a_bank_2_code_beats_a_one_bank_count_saved_earlier(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Catalyst Monitor Bank 1", 0.1, 0.0, 0.45)])
    assert fill(capsys, d)["catalyst_b2"]["status"] == "na"  # this scan shows one bank, and that is saved
    write_scan(d, [m6("Catalyst Monitor Bank 1", 0.1, 0.0, 0.45)], permanent="P0430")
    c = fill(capsys, d)["catalyst_b2"]
    assert c["status"] == "fail" and "P0430" in c["value"]


def test_an_evap_listed_code_outside_the_leak_family_does_not_fail_evap(data_home, capsys):
    d = car(data_home, capsys)
    rows = [m6('EVAP Monitor (0.020")', -900.0, -1000.0, 0.0, "pascal")]
    write_scan(d, rows, stored="P2196")  # an O2 sensor code evap_check also explains: not a leak code
    assert fill(capsys, d)["evap"]["status"] == "pass"


def test_a_bank_2_code_counts_bank_2_when_mode06_was_not_read(data_home, capsys):
    d = car(data_home, capsys)
    stopped = (
        "  Mode 6 results: not read (the scan stopped before it was read)\nNot read in this scan: mode06, all_values.\n"
    )
    write_scan(d, [stopped], permanent="P0430")
    c = fill(capsys, d)
    assert c["catalyst_b2"]["status"] == "fail" and "P0430" in c["catalyst_b2"]["value"]


# ----------------------------------------------------------------------------- bank count (a V8 taken for one bank)
O2_ROW = {"request": "0113", "mode": "01", "id": "13", "ecu": "PCM", "name": "Oxygen sensors present (2 banks)"}


def write_values(d, sensors):
    """The scan's .json twin with its Oxygen sensors present row (PID 13)."""
    f = d / "scans" / "scan_2026-12-10_1000.json"
    rec = scan_data.load_scan(f.with_suffix(".md"))
    rec["values"] = [{**O2_ROW, "decoded": True, "value": sensors, "units": None, "raw": ["00"]}]
    f.write_text(json.dumps(rec), encoding="utf-8")


def write_log(d, bank2):
    """A made-up steady 60 mph drive, with bank 2 columns or without."""
    cols = ["t_s", "rpm", "speed_kph", "coolant_C", "stft1_pct", "ltft1_pct", *bank2]
    rows = [[i, 1800, 97, 90, 1.0, 2.0, *bank2.values()] for i in range(60)]
    text = "\n".join(",".join(map(str, r)) for r in [cols, *rows]) + "\n"
    (d / "logs" / "2026-12-10_test_drive_1100.csv").write_text(text, encoding="utf-8")


def saved(d):
    return json.loads((d / "scorecard.json").read_text(encoding="utf-8"))


def test_a_scan_with_no_bank_data_saves_no_count_and_never_says_single_bank(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [])  # Mode 06 was read and is empty, as on a pre-CAN car
    c = fill(capsys, d)["catalyst_b2"]
    assert c["status"] == "pending" and "Single-bank" not in (c["detail"] or "")
    assert "banks" not in saved(d)["vehicle"]


def test_an_unread_mode06_saves_no_bank_count(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(
        d, ["  Mode 6 results: not read (the scan stopped before it was read)\nNot read in this scan: mode06.\n"]
    )
    assert fill(capsys, d)["catalyst_b2"]["status"] == "pending"
    assert "banks" not in saved(d)["vehicle"]


def test_the_scans_oxygen_sensor_list_gives_the_bank_count(data_home, capsys):
    d = car(data_home, capsys)
    for sensors, banks, status in (("B1S1 B1S2", 1, "na"), ("B1S1 B2S1", 2, "pending")):  # 2 beats the saved 1
        write_scan(d, [])
        write_values(d, sensors)
        assert fill(capsys, d)["catalyst_b2"]["status"] == status
        assert saved(d)["vehicle"]["banks"] == banks


@pytest.mark.parametrize("bank2", [{"stft2_pct": -1.0, "ltft2_pct": -2.0}, {"o2_b2s1_V": 0.7}])
def test_bank_2_in_the_drive_log_beats_a_one_bank_count_saved_earlier(data_home, capsys, bank2):
    d = car(data_home, capsys)
    card = saved(d)
    card["vehicle"]["banks"] = 1  # as fill-obd saved it from a scan that couldn't tell
    (d / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
    write_scan(d, [])
    write_log(d, bank2)
    assert fill(capsys, d)["catalyst_b2"]["status"] == "pending"
    assert saved(d)["vehicle"]["banks"] == 2
    assert saved(d)["drive"]["trims"]["cruise"] == {"b1": 3.0, "b2": -3.0 if "stft2_pct" in bank2 else None}


def test_a_log_with_bank_1_only_is_one_bank_unless_the_engine_is_a_v(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [])
    write_log(d, {})
    for engine, banks in (("8.0L V8", 2), ("2.0L I4", 1), (None, 1)):
        card = saved(d)
        card["vehicle"].pop("banks", None)
        card["vehicle"]["engine"] = engine
        (d / "scorecard.json").write_text(json.dumps(card), encoding="utf-8")
        assert fill(capsys, d)["catalyst_b2"]["status"] == ("na" if banks == 1 else "pending"), engine
        assert saved(d)["vehicle"]["banks"] == banks, engine


# ----------------------------------------------------------------------------- 3. evap scan on a corrupt .md
def cut_after(marker, extra=""):
    """A made-up scan .md cut right after its line starting with `marker` (plus `extra`, a half-written line)."""
    text = SCAN_HEAD.format(stored="none", pending="none", permanent="P0455", evap_line="") + "".join(GOOD_CATS)
    head = text[: text.index(marker)]
    return (head + text[len(head) :].split("\n", 1)[0] + "\n" + extra).encode()


CORRUPT_SCANS = [
    b"\xff\xfe\x00\x01 not text",
    b"this is not a scan\nat all\n",
    b"hello",
    b"",
    b"# Scan 2026-12-10_1000\nBattery: 14.4V\nVIN: n/a\n",  # cut off before its code lines
    cut_after("Stored"),  # cut after the stored line: pending and permanent would read as none
    cut_after("Pending"),  # the permanent P0455 lost
    cut_after("  Catalyst Monitor Bank 1", "  Catalyst Monitor Bank 2   Unknown   val=0.12 ratio mi"),
    cut_after("Pending", "Permanent            PCM: P04"),  # a code line cut part-way
]


def test_a_whole_scan_and_a_stopped_scan_pass_the_reader_check(tmp_path):
    from autodiag.readers import check_scan_md

    whole = tmp_path / "scan_2026-12-10_1000.md"
    whole.write_text(SCAN_HEAD.format(stored="none", pending="none", permanent="none", evap_line="") + GOOD_CATS[0])
    check_scan_md(whole)
    stopped = tmp_path / "scan_2026-12-11_1000.md"
    lines = ["# Scan 2026-12-11_1000", "Battery: 12.4V", "VIN: not read (the scan stopped before it was read)"]
    lines += [
        f"{n:20s} not read (the scan stopped before it was read)"
        for n in ("Stored (confirmed)", "Pending", "Permanent")
    ]
    stopped.write_text("\n".join(lines) + "\n")
    check_scan_md(stopped)


def test_fill_obd_on_a_corrupt_md_exits_4_naming_the_file(data_home, capsys):
    d = car(data_home, capsys)
    for raw in CORRUPT_SCANS:
        f = d / "scans" / "scan_2026-12-10_1000.md"
        f.write_bytes(raw)
        code, out = run(capsys, "scorecard", "fill-obd", d.name)
        assert code == 4, (raw[:60], out)
        assert out["error"] == "unreadable_file" and f.name in out["cause"]


def test_purge_flow_alone_with_the_monitor_complete_passes_without_claiming_leak_tests(data_home, capsys):
    d = car(data_home, capsys)
    write_scan(d, [m6("Purge Flow Monitor", 12.0, 5.0, 100.0, "percent")])
    c = fill(capsys, d)["evap"]
    assert c["status"] == "pass"
    assert c["detail"] == "Evap monitor complete; Mode 06 lists no leak test (only purge flow has a result)"


def test_evap_scan_on_a_corrupt_md_exits_4_naming_the_file(data_home, capsys):
    d = data_home / "vehicles" / "roadster" / "scans"
    d.mkdir(parents=True)
    for i, raw in enumerate(CORRUPT_SCANS):
        f = d / f"scan_2026-12-1{i}_1000.md"
        f.write_bytes(raw)
        code, out = run(capsys, "evap", "scan", f.name, "--vehicle", "roadster")
        assert code == 4, out
        assert out["error"] == "unreadable_file" and f.name in out["cause"]


def test_evap_scan_still_reads_a_good_md(data_home, capsys):
    d = data_home / "vehicles" / "roadster" / "scans"
    d.mkdir(parents=True)
    text = SCAN_HEAD.format(stored="none", pending="P0456", permanent="none", evap_line="") + "".join(PURGE_ONLY)
    (d / "scan_2026-12-10_1000.md").write_text(text, encoding="utf-8")
    code, out = run(capsys, "evap", "scan", "scan_2026-12-10_1000.md", "--vehicle", "roadster")
    assert code == 0, out
    assert out["details"]["codes"]["pending"] == ["P0456"]


# ----------------------------------------------------------------------------- 4. Mode 09 response pending
class PendingCar(FakeCar):
    """Answers some requests with 7F <sid> 78 (response pending) and a prompt, then the real reply a moment later."""

    def __init__(self, car, pending):
        super().__init__(car)
        self.pending, self._late = pending, []

    def answer(self, c):
        if c in self.pending:
            real = super().answer(c)
            busy = self.car["replies"][c]
            self.car["replies"][c] = {ecu: f"7F {c[:2]} 78" for ecu in busy}
            first = super().answer(c)
            self.car["replies"][c] = busy
            self._late.append((time.time() + self.pending[c], ("\r".join(real) + "\r\r>").encode()))
            return first
        return super().answer(c)

    def read(self, n=1):
        if not self._out and self._late and self._late[0][0] <= time.time():
            self._out += self._late.pop(0)[1]
        return super().read(n)

    def reset_input_buffer(self):
        self._late = []  # what wasn't read before the next request is lost, as on a real adapter
        super().reset_input_buffer()


def test_a_response_pending_cvn_reply_is_waited_for_not_shown_as_refused(tmp_path):
    car = copy.deepcopy(CAN11_SPARK)
    car["replies"]["0906"] = {"7E8": "49 06 01 1A 2B 3C 4D"}
    fake = PendingCar(car, {"0906": 0.3})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        md, js = scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp="2026-12-10_1000")
    text = md.read_text(encoding="utf-8")
    rec = json.loads(js.read_text(encoding="utf-8"))
    assert "CVN: PCM: 1A2B3C4D" in text
    assert "code 78" not in text
    assert rec["raw_replies"]["0906"][0].endswith("7F 09 78")  # the busy answer is kept with the real one


def test_a_response_pending_reply_that_never_comes_is_not_called_refused():
    row = {"decoded": False, "raw": ["7F 09 78"], "mode": "09", "id": "06"}
    txt = ov._text(row)
    assert "refused" not in txt and "response pending" in txt


# ----------------------------------------------------------------------------- 5. log stopped with SIGINT
def test_log_stopped_with_sigint_exits_130_before_logging_and_0_once_saved(data_home, tmp_path):
    """Exit 1 not reproduced: a plain SIGINT before the first row is an interrupted command (130); once rows are
    being saved, Ctrl-C is how a log is ended, so it saves the file and exits 0. Neither is 1 (an internal error)."""
    env = dict(
        os.environ,
        AUTODIAG_HOME=str(data_home),
        AUTODIAG_VOICE="0",
        AUTODIAG_PORT="/dev/autodiag-fake-obd",
        PYTHONPATH=os.pathsep.join(p for p in (str(TESTS.parent / "src"), os.environ.get("PYTHONPATH")) if p),
    )
    assert main(["car", "new", "roadster", "--year", "2015", "--make", "Acme", "--model", "Roadster", "--json"]) == 0
    results = {}
    for name, extra, marker in (
        ("waiting", ["--wait", "30", "--port", "/dev/autodiag-nothing"], "Waiting..."),  # before any row
        ("logging", [], "First row saved"),
    ):
        proc = subprocess.Popen(
            [sys.executable, str(TESTS / "fake_autodiag.py"), "log", f"sig_{name}", "60", "--vehicle", "roadster"]
            + extra,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),  # a plain SIGINT, as a shell sends
        )
        try:
            seen, deadline = "", time.monotonic() + 20
            while marker not in seen:
                assert time.monotonic() < deadline and proc.poll() is None, seen
                seen += proc.stdout.readline()
            proc.send_signal(signal.SIGINT)
            seen += proc.communicate(timeout=20)[0]
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
        results[name] = (proc.returncode, seen)
    assert results["waiting"][0] == 130, results["waiting"][1]
    assert results["logging"][0] == 0, results["logging"][1]
    assert "Saved " in results["logging"][1] and "Traceback" not in results["logging"][1]


# ----------------------------------------------------------------------------- 6. lows
def test_trend_says_a_ctrl_c_scan_was_stopped_not_a_read_failure(data_home, capsys):
    d = data_home / "vehicles" / "roadster" / "scans"
    d.mkdir(parents=True)
    head = SCAN_HEAD.format(stored="none", pending="none", permanent="none", evap_line="")
    (d / "scan_2026-12-09_1000.md").write_text(head + "".join(GOOD_CATS), encoding="utf-8")
    stopped = head + (
        "couldn't read: stopped (Ctrl-C) while reading Mode 06. What was read is saved; the rest was not read in "
        "this scan, and the codes above still stand.\n  Mode 6 results: not read (the scan stopped before it was "
        "read)\nNot read in this scan: mode06, all_values.\n"
    )
    (d / "scan_2026-12-10_1000.md").write_text(stopped, encoding="utf-8")
    assert main(["trend", "--vehicle", "roadster"]) == 0
    out = capsys.readouterr().out
    line = next(ln for ln in out.splitlines() if ln.startswith("Skipped scan_2026-12-10_1000"))
    assert "stopped (Ctrl-C)" in line and "adapter/read failure" not in line


def test_monitor_run_counts_use_readable_names_on_their_own_lines():
    iupr = [40, 50] + [7, 9] * 13
    payload = "49 08 1C " + " ".join(f"{v >> 8:02X} {v & 0xFF:02X}" for v in iupr)
    rec = {"raw_replies": {"0908": [f"7E8 10 {len(payload.split()):02X} " + " ".join(payload.split()[:6])]}}
    rest, seq = payload.split()[6:], 1
    while rest:
        rec["raw_replies"]["0908"].append(f"7E8 {0x20 | seq:02X} " + " ".join(rest[:7]))
        rest, seq = rest[7:], seq + 1
    ov.derive(rec)
    lines = ov.markdown(rec)
    i = next(n for n, ln in enumerate(lines) if ln.strip().startswith("Monitor run counts"))
    block = lines[i : i + 14]  # the counters, then 13 monitors
    text = "\n".join(block)
    assert "_" not in text, text  # no snake_case names
    assert "50 ignition cycles" in lines[i]
    assert any(ln.strip() == "Catalyst bank 1: completed 7, conditions met 9" for ln in block), text
    assert any(ln.strip().startswith("EGR/VVT: ") for ln in block), text
    assert max(len(ln) for ln in block) < 100, text


def test_log_help_is_broken_into_paragraphs(monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    helptext = build_parser()._subparsers._group_actions[0].choices["log"].format_help()
    assert "\n\n  autodiag log warm_idle_2500 300\n" in helptext  # the examples keep their own lines
    assert "\n      --wait [S]" in helptext
    assert helptext.count("\n\n") >= 5
    assert max(len(ln) for ln in helptext.splitlines()) <= 120


def test_every_commands_description_fits_80_columns(monkeypatch):
    monkeypatch.setenv("COLUMNS", "80")
    for styled in (False, True):
        for name, p in build_parser(styled=styled)._subparsers._group_actions[0].choices.items():
            text = p.format_help().split("\n\n", 1)[-1]  # the description: argparse lays out usage and options
            text = text.split("\npositional arguments:")[0].split("\noptions:")[0].split("\nPositional Arguments:")[0]
            long = [ln for ln in text.split("\nOptions:")[0].splitlines() if len(ln) > 80]
            assert all(" " not in ln.strip() for ln in long), (name, long)  # only a word too long to cut


def test_help_keeps_a_term_with_its_hanging_indent(monkeypatch):
    monkeypatch.setenv("COLUMNS", "100")
    text = "Intro line one\nand two.\n\nstart  Begins it, and keeps\n       going on this line.\nauto   The watcher.\n"
    helptext = build_parser()._subparsers._group_actions[0].choices["log"]
    helptext.description = text
    out = helptext.format_help()
    assert (
        "\n\nIntro line one and two.\n\nstart  Begins it, and keeps going on this line.\nauto   The watcher.\n" in out
    )
