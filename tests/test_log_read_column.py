"""Ticket 47: the drive log's last column, `read`, marks which values were really read from the car in each row, and
every command that reads a log gives the same result with and without it. All cars, logs and values are made up."""

from __future__ import annotations

import csv
import dataclasses
import datetime as dt
import io
import json
import os
import re
import shutil
from pathlib import Path

import pytest

import test_enhanced_log as te
import test_golden_output as tg
from autodiag import cue, readers
from autodiag.analysis import charging, cold_check, evap_check, lean_check
from autodiag.capture import log as log_mod
from autodiag.capture import triggers
from autodiag.cli import main
from autodiag.drive import auto, clock, control, watch
from autodiag.drive import notes as dn
from autodiag.makes import ford
from autodiag.purchase import scorecard
from test_capture import SEDAN, SIX_BOTH
from test_capture import Clock as FakeClock
from test_class2_log import REQUEST_S, folder, log, pid_truck  # noqa: F401 (fixtures)
from test_golden_output import golden_home  # noqa: F401 (fixture)

FIX = Path(__file__).resolve().parent / "fixtures"
FORD = ford.PROFILE


# ------------------------------------------------------------------------------------------ what the logger marks
def marked(path):
    """(columns after `wall`, rows, per row the set of columns its `read` cell marks) of a log, decoded as
    docs/data-format.md describes it."""
    with open(path, encoding="utf-8", newline="") as f:
        rd = csv.DictReader(f)
        rows, head = list(rd), rd.fieldnames
    assert head[:2] == ["t_s", "wall"] and head[-1] == "read" and head.count("read") == 1
    cols, out = head[2:-1], []
    for r in rows:
        assert r["read"][0] == "x" and r["read"] == r["read"].lower()
        with pytest.raises(ValueError):
            float(r["read"])
        bits = int(r["read"][1:], 16)
        assert bits < 1 << len(cols)
        out.append({c for i, c in enumerate(cols) if bits >> i & 1})
    return cols, rows, out


def row_now(logs):
    """The number of the row the logger is on (it flushes each one), so a request can be put to its row."""
    return max([0, *(p.read_bytes().count(b"\n") - 1 for p in Path(logs).glob("*.csv"))])


def answered(path, reads):
    """(rows, marked columns per row, columns the car answered per row). reads: [(row number, {columns})] as the
    fake car saw them, so this never looks at the logger's own idea of what it read."""
    cols, rows, marks = marked(path)
    want = [set() for _ in rows]
    for n, cs in reads:
        if n < len(want):  # a last row cut off by the end of the log
            want[n] |= cs & set(cols)
    return rows, marks, want


class Car(te.PcmCar):
    """PcmCar that notes which log columns it answered in which row. silent(t): from then on no module answers."""

    def __init__(self, logs, supported=SEDAN, silent=lambda t: False, **kw):
        super().__init__(FakeClock(), lambda t: {}, supported, **kw)
        self.logs, self.silent, self.reads = logs, silent, []

    def cmd(self, c, wait=5.0):
        if self.silent(self.clock.t - self.t0) and not c.startswith("AT"):
            self.sent.append(c)
            self.clock.t += 0.12
            return ["NO DATA"]
        r = super().cmd(c, wait)
        cols = set()
        if c.startswith("01") and c not in ("0100", "0120", "0140"):
            asked = [int(c[i : i + 2], 16) for i in range(2, len(c), 2)]
            cols = set(log_mod.columns([p for p in asked if p in self.supported]))
        elif c.startswith("22") and r != ["NO DATA"]:
            cols = {FORD.did(c.replace(" ", "")[2:]).column}
        self.reads.append((row_now(self.logs), cols))
        return r


def can_log(d, name="warm_idle", secs=30, enhanced=False, car=None, **kw):
    car = car or Car(d / "logs", **kw)
    path, car, _, err = te.run(d, name=name, secs=secs, enhanced=enhanced, car=car)
    assert err is None
    return answered(path, car.reads)


@pytest.mark.parametrize("name", ["warm_idle", "test_drive_1200"])
def test_values_read_every_4th_row_are_marked_only_on_that_row(tmp_path, name):
    rows, marks, want = can_log(tmp_path, name)
    assert marks == want and len(rows) > 20
    for n, (row, m) in enumerate(zip(rows, marks, strict=True)):
        assert {"rpm", "maf_gps", "stft1_pct", "coolant_C"} <= m
        assert ("module_V" in m) == ("iat_C" in m) == (n % 4 == 0)
        assert row["module_V"] and row["iat_C"]  # carried into the rows between, as before


def test_a_car_that_stops_answering_marks_nothing(tmp_path):
    rows, marks, want = can_log(tmp_path, silent=lambda t: t > 15)
    dead = [(r, m) for r, m in zip(rows, marks, strict=True) if float(r["t_s"]) > 16]
    assert len(dead) > 5 and all(r["read"] == "x0" and not m for r, m in dead)
    assert all(r["module_V"] and r["rpm"] == "" for r, _ in dead)  # the old voltage still shows: the point of `read`
    assert marks == want and marks[0]


def test_a_value_the_car_stops_answering_is_not_marked(tmp_path):
    car = Car(tmp_path / "logs")
    real = car.cmd

    def cmd(c, wait=5.0):
        if car.clock.t - car.t0 > 12:
            car.supported.discard(0x0F)
        return real(c, wait)

    car.cmd = cmd
    rows, marks, want = can_log(tmp_path, car=car)
    assert marks == want
    late = [(r, m) for r, m in zip(rows, marks, strict=True) if float(r["t_s"]) > 14]
    assert all(r["iat_C"] and "iat_C" not in m for r, m in late) and any("module_V" in m for _, m in late)


def test_the_check_engine_light_is_marked_only_when_asked(tmp_path):
    """PID 01 rides in a request with room, or goes out alone when the code watch needs it."""
    for supported in (SEDAN, SIX_BOTH):
        d = tmp_path / str(len(supported))
        d.mkdir()
        rows, marks, want = can_log(d, "test_drive_1200", secs=60, supported=supported)
        assert marks == want
        assert any("dtc_mil" in m for m in marks) and all(r["dtc_mil"] for r in rows)
    assert not all("dtc_mil" in m for m in marks)


def test_an_enhanced_log_marks_each_identifier_on_the_rows_that_read_it(tmp_path):
    te.ford_dir(tmp_path, supported=FORD.log_dids)
    slow = lambda t, d: "nodata" if d == "1E1C" and 20 < t < 40 else te.OBDB.get(d, [0] * FORD.did(d).nbytes)  # noqa: E731
    rows, marks, want = can_log(tmp_path, secs=90, enhanced=True, dids=slow)
    assert marks == want
    enh = {FORD.did(x).column for x in FORD.log_dids}
    per_row = [m & enh for m in marks]
    assert not any(m for n, m in enumerate(per_row) if n % 4) and max(map(len, per_row)) == log_mod.PER_ROW
    assert set().union(*per_row) == enh
    assert any(r["knock1"] and "knock1" not in m for r, m in zip(rows, marks, strict=True))  # a carried one
    assert any(r["tft_C"] == "" for r in rows)
    assert all(r[c] != "" for r, m in zip(rows, marks, strict=True) for c in m)  # a blank is never marked


def test_an_enhanced_column_can_not_be_named_read(tmp_path, monkeypatch, capsys):
    te.ford_dir(tmp_path, supported=("0382", "1E1C"))
    dids = tuple(dataclasses.replace(d, column="read") if d.did == "1E1C" else d for d in FORD.dids)
    monkeypatch.setattr(te.makes, "profiles", lambda: [dataclasses.replace(FORD, dids=dids)])
    path, _, out, _ = te.run(tmp_path, secs=10)
    assert "skipping 1E1C (read)" in out
    cols, _, marks = marked(path)
    assert cols[-1] == "misf_c1" and "misf_c1" in marks[0]


def test_an_enhanced_car_that_stops_answering_marks_nothing(tmp_path):
    te.ford_dir(tmp_path, supported=FORD.log_dids)
    rows, marks, want = can_log(tmp_path, secs=60, enhanced=True, silent=lambda t: t > 44)
    assert marks == want
    dead = [(r, m) for r, m in zip(rows, marks, strict=True) if float(r["t_s"]) > 46]
    assert dead and not any(m for _, m in dead) and any(r["knock1"] for r, _ in dead)


@pytest.mark.parametrize("test", ["test_drive", "warm_idle"])
def test_values_read_in_turns_and_the_adapters_voltage(log, folder, test):  # noqa: F811
    """One PID per request: a drive log takes turns, and module_V is the adapter's own reading."""
    reads = []

    def hook(c, t):
        if t > 150 and c[:2] in ("01", "03", "07"):
            return ["NO DATA"]
        if t > 60 and c == "0110":  # the MAF stops answering
            return ["NO DATA"]
        if c == "ATRV":
            reads.append((row_now(folder / "logs"), {"module_V"}))
        elif c.startswith("01") and c not in ("0100", "0120", "0140"):
            reads.append((row_now(folder / "logs"), set(log_mod.columns([int(c[2:], 16)]))))
        return None

    r = log(pid_truck(), test=test, hook=hook)
    rows, marks, want = answered(r.path, reads)
    assert marks == want
    assert rows[-1]["read"] == "x0"
    for n, (row, m) in enumerate(zip(rows, marks, strict=True)):
        assert ("module_V" in m) == (row["module_V"] != "") and (n % 4 == 0 or "module_V" not in m)
    assert sum("module_V" in m for m in marks) == r.sent.count("ATRV") > 5
    if test == "test_drive":
        assert any(row["fuel_sys"] and "fuel_sys" not in m for row, m in zip(rows, marks, strict=True))


def test_the_requests_and_rows_are_the_pinned_ones(tmp_path):
    """tests/fixtures/obd_log/golden_off.json holds every request and row (with its t_s) from before the column."""
    for key, s in te.make_golden.SCENARIOS.items():
        sent, rows, caps = te.make_golden.record(s)
        assert {"sent": sent, "csv": rows, "captures": caps} == te.GOLDEN[key], key


def test_a_capture_keeps_the_marks_with_its_rows(tmp_path):
    codes = {"mil": True, "count": 1, "stored": ["P0301"], "pending": ["P0301"]}
    path, _, _, _ = te.run(
        tmp_path, lambda t: codes if t >= 40 else {}, secs=120, name="test_drive_1200", enhanced=False
    )
    (cap,) = [json.loads(p.read_text(encoding="utf-8")) for p in triggers.captures_for(path)]
    lines = path.read_text(encoding="utf-8").splitlines()
    assert cap["columns"][-1] == "read" and all(",".join(r) in lines for r in cap["rows"])


# ------------------------------------------------------------------------------- the readers of the log
def with_read(text):
    """A log's text with a `read` column: a value that differs from the row before counts as read, as does each on
    every 4th row."""
    rows = list(csv.reader(io.StringIO(text)))
    out, prev = [[*rows[0], "read"]], []
    for n, r in enumerate(rows[1:]):
        got = {i for i, v in enumerate(r[2:]) if v and (n % 4 == 0 or r[2:] != prev and v != (prev or r)[i])}
        out.append([*r, log_mod.read_mark(range(len(r) - 2), got)])
        prev = r[2:]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(out)
    return buf.getvalue()


def add_read(path):
    """Put the column in the log at `path`, keeping its file time (it can decide which log is newest)."""
    st = path.stat()
    path.write_text(with_read(path.read_text(encoding="utf-8")), encoding="utf-8")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


LOGS = {  # made-up logs from the fixtures' generators, under the names the commands look for
    "2026-11-01_cold_start.csv": "cooling/healthy_cold_fan_synthetic.csv",
    "2026-11-02_warm_idle_2500.csv": "lean_check/bank1_leak.csv",
    "2026-11-03_spray_hunt.csv": "lean_check/2026-01-01_spray_hunt_inline4.csv",
    "2026-11-04_charging.csv": "charging/synthetic_weak_alternator.csv",
    "2026-11-05_test_drive_0800.csv": None,
}


def drive_text():
    """A made-up 15-minute drive: warm-up, idle, cruise with switching O2 sensors and purge, a stop at the end."""
    cols = (
        "t_s,wall,rpm,maf_gps,stft1_pct,ltft1_pct,stft2_pct,ltft2_pct,b1s1_lambda,o2_b1s2_V,o2_b2s2_V,coolant_C,"
        "map_kPa,speed_kph,throttle_pct,fuel_sys,run_s,load_pct,iat_C,purge_cmd_pct,fuel_level_pct,evap_Pa,cat_b1_C,"
        "cat_b2_C,module_V"
    )
    out = [cols]
    for i in range(1800):
        t, go = i / 2, 300 <= i < 1700
        purge = go and i % 80 < 40
        speed = 90 + i % 3 if go else 0
        slow = i - i % 4
        out.append(
            f"{t:.2f},08:{int(t) // 60:02d}:{int(t) % 60:02d},{2100 + i % 40 if go else 720 + i % 9},"
            f"{18 if go else 3.1},{i % 5 - 2:.1f},{6.2 if go else 14.1},{i % 7 - 3:.1f},1.6,{0.99 + i % 3 / 100:.3f},"
            f"{0.62 + i % 6 / 50:.3f},{0.15 + i % 8 / 10:.3f},{min(20 + i // 6, 92)},{45 if go else 33},{speed},"
            f"{22 if go else 14},2,{slow // 2},{48 if go else 24},{21 + slow % 3},{30 if purge else 0},"
            f"{61 - slow // 400},{-120 if purge else 5},{520 + slow % 9},{533 + slow % 7},{12.9 + slow % 5 / 10}"
        )
    return "\n".join(out) + "\n"


@pytest.fixture
def car(data_home, capsys):
    """A made-up car with one log per kind of command, a scan pair, a repair log and a drive that just stopped."""
    d = data_home / "vehicles" / "demo-car"
    shutil.copytree(FIX.parent.parent / "examples" / "demo-car", d)
    (d / "logs").mkdir()
    for n, (name, src) in enumerate(LOGS.items()):
        p = d / "logs" / name
        p.write_text((FIX / src).read_text(encoding="utf-8") if src else drive_text(), encoding="utf-8")
        os.utime(p, (1_800_000_000 + n, 1_800_000_000 + n))
    shutil.copy(FIX / "lean_check" / "2026-01-01_spray_marks.txt", d / "logs" / "marks.txt")
    (d / "logs" / "drive_notes.csv").write_text(
        "wall,text,kind,label,polarity,checks\n08:05:00,Highway now and smooth.,remark,,neutral,\n", encoding="utf-8"
    )
    st = {"started": "2026-11-05 08:00:00", "stopped": "2026-11-05 08:15:00"}
    control.save(d.parents[1], {**st, "log": str(d / "logs" / "2026-11-05_test_drive_0800.csv")})
    return d


V = ("--vehicle", "demo-car")
COMMANDS = {
    "catalyst": ("catalyst", "logs/2026-11-05_test_drive_0800.csv", *V),
    "charging": ("charging", "check", *V),
    "charging, a drive log": ("charging", "check", "logs/2026-11-05_test_drive_0800.csv", *V),
    "cold": ("cold", *V, "--warm", "logs/2026-11-02_warm_idle_2500.csv"),
    "cooling": ("cooling", "logs/2026-11-01_cold_start.csv", *V),
    "cooling, a drive log": ("cooling", "logs/2026-11-05_test_drive_0800.csv", *V),
    "drive status": ("drive", "status", *V),
    "evap log": ("evap", "log", *V),
    "evap monitor": ("evap", "monitor", *V),
    "fix-check": ("fix-check", "status", *V),
    "lean spray": ("lean", "spray", "logs/2026-11-03_spray_hunt.csv", "--marks", "logs/marks.txt", *V),
    "lean trims": ("lean", "trims", *V),
    "misfire": ("misfire", "check", *V),
    "next": ("next", "show", *V),
    "parts gate": ("parts", "gate", "--part", "bank 1 catalytic converter", *V),
    "report": ("report", "demo-car"),
    "scorecard": ("scorecard", "fill-obd", "demo-car", "--log", "logs/2026-11-05_test_drive_0800.csv"),
    "trend": ("trend", "--all", "--chart", "reports/t.svg", *V),
}


STAMP = re.compile(rb"T\d\d:\d\d:\d\d")  # when a check was saved


def saved(d):
    """Every file of the car except its logs, without the time of day it was saved."""
    skip = lambda p: p.suffix == ".csv" and p.parent.name == "logs"  # noqa: E731
    return {
        p.relative_to(d).as_posix(): STAMP.sub(b"", p.read_bytes())
        for p in sorted(d.rglob("*"))
        if p.is_file() and not skip(p)
    }


@pytest.mark.parametrize("name", COMMANDS)
def test_a_command_gives_the_same_result_with_and_without_the_column(name, car, capsys, tmp_path, monkeypatch):
    monkeypatch.chdir(car)
    report, now = evap_check.monitor_report, dt.datetime(2026, 12, 1, 12)  # it says how many hours ago: one clock
    monkeypatch.setattr(evap_check, "monitor_report", lambda d: report(d, now))
    shutil.copytree(car, tmp_path / "as-was")
    got = []
    for column in (False, True):
        for flags in ((), ("--json",)):
            shutil.rmtree(car)
            shutil.copytree(tmp_path / "as-was", car)
            os.chdir(car)
            if column:
                for log_name in LOGS:
                    add_read(car / "logs" / log_name)
            code = main([*COMMANDS[name], *flags])
            out = capsys.readouterr()
            assert code == 0, out
            got.append((STAMP.sub(b"", out.out.encode()), out.err, saved(car)))
    assert got[:2] == got[2:]
    assert b'"read"' not in got[3][0]


@pytest.mark.parametrize("kind", ["json", "text"])
@pytest.mark.parametrize("name", sorted(tg.ARGV))
def test_the_saved_outputs_hold_with_the_column(name, kind, golden_home, capsys):  # noqa: F811
    """Every command's pinned output (tests/golden/), on the same log with the column."""
    add_read(golden_home[0] / "vehicles" / "demo-car" / "logs" / tg.LOG)
    flags = ["--json"] if kind == "json" else []
    code, out, err = tg.run([name, *tg.ARGV[name], *flags], capsys, golden_home)
    assert tg.pinned(code, out, err) == (tg.GOLDEN / f"{name}.{kind}.txt").read_text(encoding="utf-8")


def test_the_readers_leave_the_column_out(tmp_path):
    old, new = tmp_path / "2026-11-05_old.csv", tmp_path / "2026-11-05_new.csv"
    old.write_text(drive_text(), encoding="utf-8")
    new.write_text(with_read(drive_text()), encoding="utf-8")
    assert new.read_text(encoding="utf-8").splitlines()[1].split(",")[-1] == "x7fffff"
    for read in (
        readers.load_log,
        readers.load_log_reads,
        cold_check.load_rows,
        evap_check.load_rows,
        lean_check.load,
        dn.read_drive_log,
        clock_values,
        control.csv_stats,
        scorecard.analyze_log,
    ):
        assert read(new) == read(old), read.__name__
    assert charging.load(new)[1] == charging.load(old)[1]


def clock_values(path):
    return {k: v for k, v in clock.clock(path).items() if k != "tracker"}


def test_the_watcher_says_the_same(tmp_path, capsys):
    said = []
    for text in (drive_text(), with_read(drive_text())):
        p = tmp_path / "2026-11-05_test_drive_0800.csv"
        p.unlink(missing_ok=True)
        tail = watch.Tail(str(p))
        p.write_text(text, encoding="utf-8")
        w = watch.Watch({**watch.DEFAULTS, "coolant_max": 85.0}, evap=True)
        for row in tail.rows():
            w.add(row)
        assert "read" not in w.win[-1]
        w.summary(300)
        said.append((capsys.readouterr().out, w.ended(0, stopped=True), w.tot, w.alerts))
    assert said[0] == said[1] and said[0][3]


def test_a_cue_condition_reads_the_same_newest_row(car):
    name = "logs/2026-11-05_test_drive_0800.csv"
    for _ in range(2):
        for cond, met in (("rpm<900", True), ("rpm>2000", False), ("module_V>12", True), ("speed_kph>5", False)):
            assert bool(cue.newest_ok(car, name, [cue.parse_cond(cond)])) is met, cond
        add_read(car / name)


def test_the_auto_drive_watcher_reads_the_same(car):
    seen = []
    for _ in range(2):
        seen.append((auto.DriveControl(car.parents[1]).latest_row(), auto.alternator_advice(car / "logs")))
        add_read(car / "logs" / "2026-11-05_test_drive_0800.csv")
    assert seen[0] == seen[1] and seen[0][0]["rpm"] and seen[0][1]


def test_the_status_of_a_running_drive_is_the_same(car, capsys, monkeypatch):
    """`latest` holds every column of the newest row: `read` isn't one of them."""
    monkeypatch.setattr(control, "alive", lambda pid: True)
    control.save(
        car.parents[1], {**{k: v for k, v in control.load(car.parents[1]).items() if k != "stopped"}, "log_pid": 4242}
    )
    said = []
    for _ in range(2):
        for flags in ([], ["--json"]):
            assert main(["drive", "status", *V, *flags]) == 0
            said.append(capsys.readouterr().out)
        add_read(car / "logs" / "2026-11-05_test_drive_0800.csv")
    assert said[:2] == said[2:] and json.loads(said[1])["details"]["latest"]["rpm"]


def test_drive_stop_and_notes_give_the_same(car, capsys, monkeypatch):
    monkeypatch.setattr(control, "say_cue", lambda *a, **k: None)
    log_csv = car / "logs" / "2026-11-05_test_drive_0800.csv"
    state = control.load(car.parents[1])
    got = []
    for _ in range(2):
        control.save(car.parents[1], {k: v for k, v in state.items() if k != "stopped"})
        d = control.stop(car.parents[1])
        d.pop("stopped_at")
        assert main(["drive", "notes", "analyze", *V, "--notes", str(car / "logs" / "drive_notes.csv"), "--json"]) == 0
        out = capsys.readouterr().out
        note = [r["note"] for r in csv.DictReader(io.StringIO(annotated(log_csv)))]
        got.append((d, out, (car / "reports" / "2026-11-05_drive-notes.md").read_bytes(), note))
        add_read(log_csv)
    assert got[0] == got[1] and any(got[0][3])
    assert annotated(log_csv).splitlines()[0].endswith(",read,note")


def annotated(log_csv):
    return log_csv.with_name(log_csv.stem + "_annotated.csv").read_text(encoding="utf-8")
