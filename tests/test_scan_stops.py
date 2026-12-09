"""Ticket 4d: a scan that stops early (Ctrl-C or the adapter going away) saves what it read. Fake adapter only
(tests/fake_car.py and tests/fake_adapter.py); synthetic cars and VINs."""

from __future__ import annotations

import contextlib
import io
import json

import pytest

from autodiag import obd_values as ov
from autodiag import scan_data as sd
from autodiag.adapter import session
from autodiag.capture import clear
from autodiag.capture import scan as scan_mod
from autodiag.contract import GuardRefusal
from fake_car import FakeCar
from golden_cars import ISO9141
from test_clear import CAR_OFF
from test_scan_all_values import SHOP_CAR, STAMP

CARS = {"shopping_can": SHOP_CAR, "iso9141": ISO9141}  # the shopping car, and one non-CAN car
OBD = ("01", "02", "06", "09")


class StopsAt(FakeCar):
    """The car, with a stop (Ctrl-C or the adapter gone) at the n-th command written (0 = the first)."""

    def __init__(self, car, n, stop):
        super().__init__(car)
        self.n, self.stop, self.calls = n, stop, 0

    def write(self, data):
        self.calls += 1
        if self.calls - 1 == self.n:
            raise self.stop()
        return super().write(data)


def run(car, tmp_path, n=None, stop=KeyboardInterrupt):
    """scan() on `car`, stopped at command n (None: no stop) -> (fake, record, md text, raised exception or None)."""
    fake = StopsAt(car, -1 if n is None else n, stop)
    raised = None
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, stamp=STAMP)
        except (KeyboardInterrupt, scan_mod.ScanStopped) as ex:
            raised = ex
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    return fake, rec, md, raised


def comparable(rec):
    """A record as from_markdown can rebuild it: no source, unit/scaling IDs or CAN 29-bit / non-CAN headers."""
    rec = json.loads(json.dumps(rec))
    rec.pop("source")
    for r in rec["mode06"]:
        r.pop("uas", None), r.pop("signed", None)
    for ecu in rec["ecus"].values():
        ecu.pop("header")
    return rec


def unread_lines_never_say_none(md, rec):
    nr = set(rec.get("not_read") or [])
    assert "Flags: none" not in md
    shopping = md.split("## Car shopping")[1].split("##")[0]
    assert ov.NOT_SUPPORTED not in shopping and "supported, but no answer" not in shopping
    for label in ("Mode 01 PIDs", "Mode 06 MIDs", "Mode 09 info types"):
        assert f"Supported {label}: none" not in md
    for mode, name in scan_mod.DTC_READS:
        if mode not in rec["raw_dtc"]:
            assert mode in rec["dtc_undecoded"]
            assert f"{name:20s} {sd.NOT_READ}" in md
    for key, label in scan_mod.HEAD_LINES:
        if f"{label}: {sd.NOT_READ}" in md:
            assert "mode09" in nr or key in ("battery", "protocol")
    for sec, (_, label) in scan_mod.NOT_READ_LABELS.items():
        assert (sec in nr) == any(f"  {label}{x}: {sd.NOT_READ}" in md for x in ("", " (the rest)"))


def holds_everything_read(fake, rec, full):
    """Everything sent before the stop is in the partial scan, and every value in it is the full scan's value."""
    sent = list(fake.written)
    later = sent[sent.index("0100") + 1 :] if "0100" in sent else []  # the first 0100 only checks the ECU answers
    assert {c for c in later if c[:2] in OBD} == set(rec["raw_replies"])
    for req, lines in rec["raw_replies"].items():
        assert full["raw_replies"][req] == lines
    for mode in ("03", "07", "0A"):
        assert (mode in sent) == (mode in rec["raw_dtc"])
    for kind, codes in rec["codes"].items():
        assert codes == full["codes"][kind][: len(codes)]
    if "ATRV" in sent:
        assert rec["battery_v"] == full["battery_v"]
    if "ATDP" in sent:
        assert rec["protocol"] == full["protocol"]
    assert rec["vin"] == (full["vin"] if "0902" in sent else None)
    for part in ("calid", "cvn"):
        assert rec["calibration"][part] in ({}, full["calibration"][part])
    full_rows = {(r["request"], r["ecu"]): r for r in full["values"]}
    assert all(full_rows[(r["request"], r["ecu"])] == r for r in rec["values"])
    assert rec["readiness"] in ({}, full["readiness"])
    assert all(full["pids"][k] == v for k, v in rec["pids"].items())
    assert rec["mode06"] == full["mode06"][: len(rec["mode06"])]
    assert all(f in full["flags"] for f in rec["flags"])


@pytest.mark.parametrize("stop", [KeyboardInterrupt, lambda: OSError("device gone")], ids=["ctrl_c", "adapter_gone"])
@pytest.mark.parametrize("name", sorted(CARS))
def test_a_stop_at_every_request_saves_what_was_read(name, stop, tmp_path):
    car = CARS[name]
    full_fake, full, _, raised = run(car, tmp_path / "full")
    assert raised is None and "not_read" not in full
    count = full_fake.calls
    assert count > 30  # the whole scan: adapter commands and every OBD request
    for n in range(count):
        fake, rec, md, raised = run(car, tmp_path / str(n), n, stop)
        why = f"stop at command {n} ({full_fake.written[n]})"
        if stop is KeyboardInterrupt:
            assert isinstance(raised, KeyboardInterrupt), why
        else:
            assert isinstance(raised, scan_mod.ScanStopped) and isinstance(raised.cause, OSError), why
            assert raised.not_read == rec.get("not_read", []), why
        nr = rec.get("not_read")
        if n < count - 1:  # every stop but one at the last ATH0 leaves sections unread
            assert nr and nr == sd.SCAN_SECTIONS[sd.SCAN_SECTIONS.index(nr[0]) :], why
            assert sd.NOT_READ_LINE + ", ".join(nr) + "." in md, why
        else:
            assert nr is None, why
        assert "couldn't read" in md, why
        holds_everything_read(fake, rec, full)
        if nr:
            unread_lines_never_say_none(md, rec)
        if nr and "mode09" in nr:
            assert rec["flags"] == [], why
        assert comparable(sd.from_markdown(md)) == comparable(rec), why  # the .md alone keeps all of it


def test_the_stop_message_names_the_section(tmp_path):
    _, rec, md, _ = run(SHOP_CAR, tmp_path, 7)  # ATRV, 0100, ATDP, ATH1, 0902, 0904, 0906, ATH0: the codes' ATH0
    assert rec["not_read"] == sd.SCAN_SECTIONS[1:] and rec["vin"] and rec["calibration"]["cvn"]
    assert "couldn't read: stopped (Ctrl-C) while reading the trouble codes. What was read is saved" in md
    assert "the codes above still stand" not in md
    assert rec["dtc_undecoded"] == ["03", "07", "0A"] and rec["raw_dtc"] == {}


def test_a_stop_before_the_ecu_answered_saves_an_all_unread_scan(tmp_path):
    _, rec, md, _ = run(SHOP_CAR, tmp_path, 0)  # ATRV
    assert rec["not_read"] == sd.SCAN_SECTIONS and rec["battery_v"] is None and rec["protocol"] is None
    for label in ("Battery", "Protocol", "VIN", "Calibration ID", "CVN"):
        assert f"\n{label}: {sd.NOT_READ}\n" in md


def test_ctrl_c_during_the_module_read_stops_the_scan(tmp_path, monkeypatch):
    from autodiag.capture import module_codes

    def interrupted(*a, **kw):  # module_codes keeps the Ctrl-C itself and says so
        return {"read": False, "reason": "stopped (Ctrl-C)", "interrupted": True, "restored": True}

    monkeypatch.setattr(module_codes, "for_scan", interrupted)
    fake = FakeCar(SHOP_CAR)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, modules=True, stamp=STAMP)
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    assert rec["not_read"] == sd.OBD_SECTIONS and rec["codes"]["stored"]
    assert "0101" not in fake.written  # nothing after the module read


def test_a_stop_before_the_module_read_says_its_codes_were_not_read(tmp_path):
    fake = StopsAt(SHOP_CAR, 4, KeyboardInterrupt)  # 0902
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, modules=True, stamp=STAMP)
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    assert rec["module_codes"] == {"read": False, "reason": "the scan stopped before they were read"}
    assert "Module codes: not read (the scan stopped before they were read)" in md


# ------------------------------------------------------------------------------------------------ the commands
@pytest.mark.parametrize("at", ["0902", "03", "0101", "020C00", "0900"])
def test_ctrl_c_exits_130_saves_and_frees_the_adapter(data_home, monkeypatch, capsys, at):
    import fake_adapter
    from autodiag.adapter import lock
    from autodiag.cli import INTERRUPTED, main

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    opened = fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    real_cmd = session.Elm.cmd

    def interrupted(self, c, wait=5.0):
        if c == at:
            raise KeyboardInterrupt
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", interrupted)
    assert main(["scan", "--vehicle", "demo-car"]) == INTERRUPTED
    assert "Ctrl-C" in capsys.readouterr().err
    (js,) = (car / "scans").glob("scan_*.json")
    assert json.loads(js.read_text(encoding="utf-8"))["not_read"]
    assert opened and opened[-1].closed
    with lock.PortLock(data_home / ".adapter.lock"):  # free again
        pass


@pytest.mark.parametrize("at", ["0902", "07", "0105"])
def test_an_adapter_error_exits_3_after_saving(data_home, monkeypatch, capsys, at):
    import fake_adapter
    from autodiag.adapter import lock
    from autodiag.cli import main

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    opened = fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    real_cmd = session.Elm.cmd

    def gone(self, c, wait=5.0):
        if c == at:
            raise OSError("device gone")
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", gone)
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == 3
    out = json.loads(capsys.readouterr().out)
    (md,) = (car / "scans").glob("scan_*.md")
    assert out["error"] == "scan_stopped" and md.name in out["cause"] and "device gone" in out["cause"]
    assert opened and opened[-1].closed
    with lock.PortLock(data_home / ".adapter.lock"):
        pass


# --------------------------------------------------------------------------------------------- clear's own scan
@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)


def clear_car(at, stop):
    from fake_adapter import FakeSerial

    class Stops(FakeSerial):
        def write(self, data):
            if data == f"{at}\r".encode() and not getattr(self, "stopped", False):
                self.stopped = True
                raise stop()
            return super().write(data)

    return Stops(CAR_OFF, can_headers=True)


@pytest.mark.parametrize("at", ["0902", "0906", "03", "07", "0A"])
def test_clear_refuses_when_its_scan_stopped_before_the_codes(tmp_path, no_sleep, at):
    s = clear_car(at, lambda: OSError("device gone"))
    with pytest.raises(GuardRefusal) as cm, contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_scan_stopped" and cm.value.exit_code == 5
    assert "04" not in s.written
    (js,) = (tmp_path / "scans").glob("scan_*.json")
    assert js.stem in cm.value.fix and "codes" in json.loads(js.read_text(encoding="utf-8"))["not_read"]


@pytest.mark.parametrize("at", ["0902", "07", "0105"])
def test_ctrl_c_during_clears_scan_never_clears(tmp_path, no_sleep, at):
    s = clear_car(at, KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert "04" not in s.written
    assert len(list((tmp_path / "scans").glob("scan_*"))) == 2  # saved with what was read


# ------------------------------------------------------------------------------------------------ model year
LIGHT = "1FTFW1EF" + "2EF123456"  # a light truck WMI: position 7 (F) is a letter, so 2014 not 1984
HEAVY = "1XKAD49X" + "5EJ123456"  # Kenworth (heavy truck): position 7 (9) says nothing, E is 1984 or 2014
BIKE = "1HD1KB41" + "7EB123456"  # Harley-Davidson
SMALL = "1Z9AB12C" + "3EX123456"  # position 3 is 9: a small maker, the VIN alone doesn't say what it is


def test_position_7_rule_only_for_cars_and_light_trucks():
    assert ov.light_vehicle(LIGHT) and ov.model_year(LIGHT, 2026) == 2014
    assert ov.model_year(LIGHT, 1990) == 2014  # the rule holds whatever year the scan says
    for vin in (HEAVY, BIKE, SMALL):
        assert not ov.light_vehicle(vin)
        assert ov.model_year(vin, 2026) == 2014  # the existing rule: the latest E not after next year
        assert ov.model_year(vin, 1990) == 1984  # ...so position 7 can't push it to 2014 on an old scan
    assert ov.model_year("1XKAD4A" + "95EJ123456", 1990) == 1984  # a letter at 7 doesn't move a heavy truck either
