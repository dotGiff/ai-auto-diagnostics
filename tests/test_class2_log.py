"""Ticket 45: `autodiag log` on a GM Class 2 truck (J1850 VPW), which takes one PID per request. A drive log reads rpm,
speed and throttle every row and takes turns with the rest; the voltage comes from the adapter when the truck has no
PID 42. The readers of the log must not take a carried value for a new reading. The truck and its values are made up."""

from __future__ import annotations

import csv
import itertools
from types import SimpleNamespace

import pytest

from autodiag import readers
from autodiag.adapter import session
from autodiag.analysis import cat_check, cooling_check, evap_check, lean_check, trend
from autodiag.capture import log as log_mod
from autodiag.capture import triggers
from autodiag.cli import main
from autodiag.drive import control, watch
from autodiag.makes import gm
from autodiag.purchase import scorecard
from class2_adapter import Adapter, install
from golden_cars import sup
from test_class2_connect import NAME, truck

PIDS = {
    0x01: "00 07 65 00",
    0x03: "02 00",
    0x04: "33",
    0x05: "7B",
    0x06: "82",
    0x07: "84",
    0x08: "80",
    0x09: "82",
    0x0B: "40",
    0x0C: "1F 40",
    0x0D: "50",
    0x0E: "90",
    0x0F: "46",
    0x10: "05 DC",
    0x11: "30",
    0x14: "5A 80",
    0x15: "82 FF",
    0x18: "5A 80",
    0x19: "82 FF",
}  # 18 logged PIDs and 01
REQUEST_S = 0.23  # one request on the bus: about 15 of them a row took 3.5 s
SECS = 240
BEFORE = 69  # rpm and speed reads in SECS with every priority PID on each row (measured on this car at 244fed2)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


def pid_truck(**more):
    car = truck()
    pids = {**PIDS, **{int(k[1:], 16): v for k, v in more.items() if v}}
    pids = {p: v for p, v in pids.items() if more.get(f"x{p:02X}", 1)}
    for base in (0x00, 0x20, 0x40):
        car["replies"][f"01{base:02X}"] = {
            "10": sup(1, base, [p for p in pids if base < p <= base + 0x20] + [base + 0x20])
        }
    for p, v in pids.items():
        car["replies"][f"01{p:02X}"] = {"10": f"41 {p:02X} {v}"}
    car["replies"]["03"] = {"10": "43 00 00 00 00 00 00"}
    car["volts"] = "14.1V"
    return car


@pytest.fixture
def folder(data_home):
    d = data_home / "vehicles" / NAME
    d.mkdir(parents=True)
    (d / "profile.md").write_text("# Demo truck\n- Make: Chevrolet\n", encoding="utf-8")
    return d


@pytest.fixture
def log(monkeypatch, folder):
    """log(car, test="test_drive", secs=SECS, hook=None) -> (rows as written, the commands sent while logging)."""
    monkeypatch.setattr(session, "LATE_WAIT", 0.01)

    def run(car, test="test_drive", secs=SECS, hook=None):
        clock = Clock()
        monkeypatch.setattr(log_mod, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
        hw = install(monkeypatch, Adapter(car, gm.PROFILE))

        def tick(c):
            clock.t += 0 if c.startswith("AT") else REQUEST_S
            return hook(c, clock.t - 1000) if hook else None

        hw.hook = tick
        path = folder / "logs" / f"{test}_{next(COUNT)}.csv"
        assert main(["log", test, str(secs), "--out", str(path), "--vehicle", NAME]) == 0
        with open(path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        return SimpleNamespace(path=path, rows=rows, sent=hw.log)

    return run


COUNT = itertools.count()


def test_a_drive_log_reads_rpm_and_speed_twice_as_often(log):
    r = log(pid_truck())
    assert r.sent.count("010C") >= 2 * BEFORE and r.sent.count("010D") >= 2 * BEFORE
    assert {(row["rpm"], row["speed_kph"], row["throttle_pct"]) for row in r.rows} == {("2000.0", "80", "18.8")}


def test_every_pid_still_comes_round(log):
    r = log(pid_truck())
    for p in PIDS:
        if p != 0x01:  # only when the code watch needs it
            assert r.sent.count(f"01{p:02X}") >= SECS / 20, f"PID {p:02X}"
    assert all(row["maf_gps"] and row["fuel_sys"] for row in r.rows)


def test_the_log_has_the_voltage_at_the_port(log, capsys):
    r = log(pid_truck())
    volts = [row["module_V"] for row in r.rows]
    assert volts[0] == "14.1" and set(volts) == {"14.1", ""}
    assert volts.count("14.1") == r.sent.count("ATRV") == -(-len(r.rows) // 4)  # blank on a row that did not read it
    assert "voltage at the OBD port" in capsys.readouterr().out
    assert log(pid_truck(), test="warm_idle").rows[0]["module_V"] == "14.1"


def test_pid_42_is_used_when_the_truck_has_it(log):
    r = log(pid_truck(x42="37 14"))
    assert "ATRV" not in r.sent and r.rows[0]["module_V"] == "14.1"


def test_other_logs_keep_their_rows(log):
    r = log(pid_truck(), test="warm_idle", secs=60)
    pri = [f"01{p:02X}" for p in log_mod.PRIORITY if p in PIDS]
    sec = [f"01{p:02X}" for p in log_mod.SECONDARY if p in PIDS]
    sent = [c for c in r.sent[r.sent.index("010C") :] if c != "ATRV"]
    row = pri + sec + pri * 3
    assert sent[: len(row) + 1] == [*row, pri[0]]


def test_a_pid_that_stops_answering_goes_blank(log):
    r = log(pid_truck(), hook=lambda c, t: ["NO DATA"] if t > 100 and c in ("0106", "0105", "ATRV") else None)
    for col in ("stft1_pct", "coolant_C", "module_V"):
        assert any(row[col] for row in r.rows if float(row["t_s"]) < 100)
        assert not any(row[col] for row in r.rows if float(row["t_s"]) > 110), col
    assert any(row["stft2_pct"] for row in r.rows[-8:]) and r.rows[-1]["rpm"]


def test_a_truck_that_stops_answering_leaves_no_old_values(log):
    r = log(pid_truck(), hook=lambda c, t: ["NO DATA"] if t > 100 and c[:2] in ("01", "03", "07") else None)
    last = {k for k, v in r.rows[-1].items() if v}
    assert last <= {"t_s", "wall", "dtc_mil", "dtc_count", "read"} and r.rows[-1]["read"] == "x0"


@pytest.mark.parametrize("rpm", ["0A F0", "1F 40"])  # 700 and 2,000
def test_a_key_turned_off_is_not_a_dead_alternator(log, capsys, rpm):
    """The computer goes silent with the key while the adapter still has the resting battery: 12.4 V, engine off."""
    car = pid_truck(x0C=rpm)

    def hook(c, t):
        if t > 100:
            car["volts"] = "12.4V"
            return ["NO DATA"] if c[:2] in ("01", "03", "07") else None
        return None

    r = log(car, hook=hook)
    assert {row["module_V"] for row in r.rows} == {"14.1", ""} and float(r.rows[-1]["t_s"]) > 200
    w = watch.Watch(dict(watch.DEFAULTS))
    capsys.readouterr()
    for row in r.rows:
        w.add(row)
    assert "alternator" not in capsys.readouterr().out
    assert scorecard.analyze_log(r.path)[0]["volts"] == [14.1, 14.1]


def test_a_can_car_logs_as_before(monkeypatch, tmp_path):
    """The same requests in the same order, and nothing read from the adapter or left blank."""
    import test_capture as tc

    clock = tc.Clock()
    car = tc.FakeCar(clock, lambda t: {}, [p for p in tc.SEDAN if p != 0x42])
    sent, cmd = [], car.cmd
    car.cmd = lambda c, **kw: (sent.append(c), cmd(c, **kw))[1]
    monkeypatch.setattr(log_mod, "time", SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    (tmp_path / "logs").mkdir()
    monkeypatch.setattr(log_mod, "Turns", None)  # never made for a CAN car
    path, n, _ = log_mod.run(car, tmp_path, "test_drive", 30, primed=True)
    head = path.read_text(encoding="utf-8").splitlines()[0]
    assert "ATRV" not in sent and "module_V" not in head
    pri = [p for p in log_mod.PRIORITY + [0x0D, 0x11] if p in car.supported] + [0x01]  # and the code watch's 01 01
    sec = [p for p in log_mod.SECONDARY if p in car.supported and p not in pri]
    fast = ["01" + "".join(f"{p:02X}" for p in c) for c in log_mod.chunks(pri)]
    slow = ["01" + "".join(f"{p:02X}" for p in c) for c in log_mod.chunks(sec)]
    reads = [c for c in sent if c in fast + slow]
    assert n > 40 and reads[: len(fast) * 5 + len(slow) * 2] == [*fast, *slow, *fast * 3, *fast, *slow]


# ------------------------------------------------------------------------------- the readers of the log
def test_the_analysis_counts_each_coolant_and_voltage_reading_once(log):
    r = log(pid_truck(), hook=lambda c, t: ["48 6B 10 41 05 FF 00"] if c == "0105" and 100 < t < 104 else None)
    _, rows, reads = readers.load_log_reads(r.path)
    assert sum("coolant_C" in x for x in reads) == r.sent.count("0105")
    assert sum("module_V" in x for x in reads) == r.sent.count("ATRV")
    assert all(row["coolant_C"] is not None and row["module_V"] == 14.1 for row in rows)
    trims = [row for row in lean_check.load(r.path)[1] if row["stft1"] is not None]
    assert len(trims) == r.sent.count("0106") < len(rows) and all(row["ltft1"] is not None for row in trims)


def test_values_judged_together_are_read_on_the_same_row(log):
    r = log(pid_truck(x2E="00", x32="00 00"))
    i = [k for k, c in enumerate(r.sent) if c in ("0106", "0108", "012E")][3:]
    pair = {"0106": "0107", "0108": "0109", "012E": "0132"}
    assert len(i) > 60 and all(r.sent[k + 1] == pair[r.sent[k]] for k in i)
    assert r.sent.count("010C") >= 2 * BEFORE


def test_a_purge_that_pulls_a_vacuum_is_not_a_stuck_valve(log, folder):
    """Purge on and off every 20 s, with a vacuum only while it is on."""

    def hook(c, t):
        on = int(t / 20) % 2
        if c == "012E":
            return [f"48 6B 10 41 2E {'80' if on else '00'} 00"]
        return [f"48 6B 10 41 32 {'F8 30' if on else '00 00'} 00"] if c == "0132" else None

    r = log(pid_truck(x2E="00", x32="00 00"), hook=hook)
    rep = evap_check.log_report(folder, r.path)
    assert rep["pattern"] == "pulls_vacuum" and rep["pressure_purge_off_Pa"]["min"] == 0


def test_a_carried_trim_or_lambda_is_not_another_reading(tmp_path):
    """45 rows of warm idle and 45 of cruise with a trim and λ on every fifth: 9 readings each, 8 once settled, too few
    to judge."""

    def run(every):
        p = tmp_path / f"2026-01-05_every_{every}.csv"
        lines = ["t_s,wall,rpm,speed_kph,coolant_C,throttle_pct,stft1_pct,ltft1_pct,b1s1_lambda"]
        for i in range(90):
            cells = "3,4,1.0" if i % every == 0 else ",,"
            lines.append(f"{i * 1.4:.1f},10:00:00,{'700,0' if i < 45 else '2000,90'},90,20,{cells}")
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return trend.window_stats([p]), scorecard.analyze_log(p)[0], lean_check.analyse_trims(p)

    stats, card, lean = run(1)
    assert {"idle_trim_b1", "cruise_trim_b1", "cruise_lambda_b1"} <= set(stats)
    assert card["trims"]["idle"]["b1"] == 7.0 and card["lambda_cruise"][0] == 1.0
    assert "Not enough" not in lean["verdict"]["summary"]
    stats, card, lean = run(5)
    assert not {"idle_trim_b1", "cruise_trim_b1", "cruise_lambda_b1"} & set(stats)
    assert card["trims"]["idle"]["b1"] is None and card["lambda_cruise"][0] is None
    assert "Not enough warm idle in this log (8 trim readings" in lean["verdict"]["summary"]


def test_a_lean_bank_at_speed_still_raises_its_alert(capsys):
    w = watch.Watch(dict(watch.DEFAULTS))
    for i in range(60):
        lam = "1.2" if i % 4 == 0 else ""
        w.add({"t_s": str(i * 1.4), "wall": "10:00:00", "rpm": "2000", "speed_kph": "100", "b1s1_lambda": lam})
    assert "B1 lean" in capsys.readouterr().out


def drive_csv(tmp_path, cool):
    """A log with rpm each 1.4 s and coolant on every fourth row; cool: those readings."""
    p = tmp_path / "2026-01-05_cold_drive.csv"
    lines = ["t_s,wall,rpm,speed_kph,coolant_C,module_V"]
    for i in range(len(cool) * 4):
        c = cool[i // 4] if i % 4 == 0 else ""
        lines.append(f"{i * 1.4:.1f},10:{i * 14 // 600:02d}:{i * 14 // 10 % 60:02d},1500,60,{c},{14.0 if c else ''}")
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


def test_two_coolant_readings_5_s_apart_are_not_a_jump(tmp_path):
    cool = [20 + min(70, i) for i in range(60)] + [90, 78, 78, 78]
    assert "jumps" not in cooling_check.analyse(drive_csv(tmp_path, cool))["sensor"]


def test_the_newest_row_shows_the_last_coolant_and_voltage(tmp_path):
    p = drive_csv(tmp_path, [80, 81])
    last = control.csv_stats(p)["last"]
    assert (last["rpm"], last["coolant_C"], last["module_V"]) == ("1500", "81", "14.0")
    gone = readers.newest_row(["rpm", "coolant_C"], [["900", "80"], ["", ""]])
    assert gone == {"rpm": "", "coolant_C": "80"}  # rpm blank stays blank: the car did not answer


def alerts(rows, capsys):
    w = watch.Watch(dict(watch.DEFAULTS))
    for i, (cool, volts) in enumerate(rows):
        w.add({"t_s": str(i * 1.4), "wall": "10:00:00", "rpm": "2000", "coolant_C": cool, "module_V": volts})
    return [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("ALERT")]


def test_one_bad_reading_raises_no_alert_and_two_do(capsys):
    ok, gap = [("90", "14.0")] + [("", "")] * 3, [("", "")] * 3
    bad = [("130", "11.0"), *gap]
    assert alerts(ok * 3 + bad + ok * 2, capsys) == []
    assert len(alerts(ok * 3 + bad * 2, capsys)) == 2


def test_a_capture_rule_waits_for_a_second_reading(tmp_path, monkeypatch):
    fired = []
    rec = triggers.Recorder(tmp_path / "x.csv", [])
    rec.triggers = [
        {"name": "dip", "condition": {"all": [{"column": "module_V", "op": "<", "value": 12.5}], "for_s": 3}}
    ]
    monkeypatch.setattr(rec, "start", lambda trig, row, reasons: fired.append(row["t_s"]))
    for i in range(6):
        rec.row({"t_s": i * 1.4, "module_V": 11.0}, () if i in (0, 5) else {"module_V"})
    assert fired == [7.0]


def test_a_capture_rule_on_two_columns_read_in_turn_still_fires(tmp_path, monkeypatch):
    """They are never read on the same row; the rule needs each read again after it became true."""
    fired = []
    rec = triggers.Recorder(tmp_path / "x.csv", [])
    both = [{"column": "coolant_C", "op": ">", "value": 100}, {"column": "stft1_pct", "op": ">", "value": 10}]
    rec.triggers = [{"name": "hot_lean", "condition": {"all": both, "for_s": 3}}]
    monkeypatch.setattr(rec, "start", lambda trig, row, reasons: fired.append(row["t_s"]))
    for i in range(12):
        old = {"coolant_C", "stft1_pct"} - ({"coolant_C"} if i % 6 == 0 else {"stft1_pct"} if i % 6 == 3 else set())
        rec.row({"t_s": i * 1.0, "coolant_C": 110, "stft1_pct": 20}, old)
    assert fired == [6.0]


@pytest.mark.parametrize("every, verdict", [(1, "weak"), (4, "too_slow")])
def test_o2_sensors_read_in_turn_give_no_converter_ratio(tmp_path, every, verdict):
    """Read on some rows only, the fast upstream sensor loses switches and a good converter would look worse."""
    lines = ["t_s,rpm,speed_kph,coolant_C,fuel_sys,o2_b1s1_V,o2_b1s2_V"]
    for i in range(600):
        up, down = (0.8 if i // 4 % 2 else 0.1), (0.8 if i // 8 % 2 else 0.2)
        lines.append(f"{i},2000,100,90,2," + (f"{up},{down}" if i % every == 0 else ","))
    path = tmp_path / "2026-01-05_test_drive.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    bank = cat_check.o2_switching(path)["banks"][0]
    assert bank["verdict"] == verdict and (bank["ratio"] is None) == (every > 1)


def test_the_o2_columns_hold_only_their_own_readings(log):
    r = log(pid_truck())
    assert sum(bool(row["o2_b1s2_V"]) for row in r.rows) == r.sent.count("0115")
