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
    _, rec, md, _ = run(SHOP_CAR, tmp_path, 7)  # ATRV, 0100, ATDP, ATH1, 0902, 0904, 0906, 0100: the codes' roster
    assert rec["not_read"] == sd.SCAN_SECTIONS[1:] and rec["vin"] and rec["calibration"]["cvn"]
    assert "couldn't read: stopped (Ctrl-C) while reading the trouble codes. What was read is saved" in md
    assert "the codes above still stand" not in md
    assert rec["dtc_undecoded"] == ["03", "07", "0A"] and rec["raw_dtc"] == {}


def test_a_stop_before_the_ecu_answered_saves_an_all_unread_scan(tmp_path):
    _, rec, md, _ = run(SHOP_CAR, tmp_path, 0)  # ATRV
    assert rec["not_read"] == sd.SCAN_SECTIONS and rec["battery_v"] is None and rec["protocol"] is None
    assert "couldn't read: stopped (Ctrl-C) while reading the battery voltage and protocol." in md
    for label in ("Battery", "Protocol", "VIN", "Calibration ID", "CVN"):
        assert f"\n{label}: {sd.NOT_READ}\n" in md


@pytest.mark.parametrize("at", [0, 1, 2], ids=["ATRV", "0100", "ATDP"])
def test_a_stop_before_mode_09_names_the_battery_and_protocol(tmp_path, at):
    _, rec, md, raised = run(SHOP_CAR, tmp_path, at, lambda: OSError("device gone"))
    assert "couldn't read: the read stopped (device gone) while reading the battery voltage and protocol." in md
    assert raised.reading == "the battery voltage and protocol" and rec["not_read"] == sd.SCAN_SECTIONS


def test_a_stop_at_the_last_command_says_everything_was_read(tmp_path):
    full_fake, full, _, _ = run(SHOP_CAR, tmp_path / "full")
    _, rec, md, raised = run(SHOP_CAR, tmp_path, full_fake.calls - 1, lambda: OSError("device gone"))  # the last ATH0
    assert "not_read" not in rec and raised.not_read == []
    assert "couldn't read: the read stopped (device gone) at its last adapter command, after every section was " in md
    assert "Everything was read and is saved." in md and "the rest was not read" not in md
    assert sd.NOT_READ not in md


@pytest.mark.parametrize(
    "req, label, rest",
    [
        ("ATH1", "Readiness monitors", False),  # decoded_sections' first command: no readiness line said yet
        ("0102", "Freeze frame", False),  # only the freeze frame heading said
        ("020C00", "Freeze frame", True),  # its DTC line said
    ],
)
def test_the_rest_only_when_part_of_the_section_was_said(tmp_path, req, label, rest):
    full_fake, *_ = run(SHOP_CAR, tmp_path / "full")
    w = full_fake.written
    n = w.index("ATH1", w.index("0A")) if req == "ATH1" else w.index(req)  # ATH1: readiness's, not Mode 09's
    _, rec, md, _ = run(SHOP_CAR, tmp_path, n)
    assert f"  {label} (the rest): {sd.NOT_READ}" in md if rest else f"  {label}: {sd.NOT_READ}" in md
    assert (f"  {label} (the rest)" in md) == rest


def test_an_error_with_no_message_is_named_by_its_type(tmp_path):
    _, _, md, raised = run(SHOP_CAR, tmp_path, 4, OSError)  # 0902, OSError()
    assert "the read stopped (OSError) while reading the VIN" in md and "()" not in md.split("couldn't read")[1][:40]
    assert "(OSError)" in str(raised)


def test_ctrl_c_during_the_module_read_stops_the_scan(tmp_path, monkeypatch):
    from autodiag.capture import module_codes

    def interrupted(*a, **kw):  # module_codes keeps the Ctrl-C itself and says so
        return {"read": False, "reason": "stopped (Ctrl-C)", "interrupted": True, "restored": True}

    monkeypatch.setattr(module_codes, "for_scan", interrupted)
    fake = FakeCar(SHOP_CAR)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, modules=True, stamp=STAMP)
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    assert rec["not_read"] == sd.OBD_SECTIONS and rec["codes"]["stored"]
    assert "0101" not in fake.written  # nothing after the module read
    assert "couldn't read: stopped (Ctrl-C) while reading the module codes (--modules)." in md
    assert f"  Readiness monitors: {sd.NOT_READ}" in md and "(the rest)" not in md


class GoneFrom(StopsAt):
    """The car, with every command from the n-th on failing (the adapter unplugged for good)."""

    def write(self, data):
        self.calls += 1
        if self.calls - 1 >= self.n:
            raise self.stop()
        return super(StopsAt, self).write(data)


@pytest.mark.parametrize("cls", [StopsAt, GoneFrom], ids=["one_shot", "persistent"])
def test_an_adapter_error_during_the_module_read_stops_the_scan(tmp_path, cls):
    (tmp_path / "profile.md").write_text("- Make: Ford\n")
    full = StopsAt(SHOP_CAR, -1, KeyboardInterrupt)
    with contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(full, full.port, 38400), tmp_path / "full", modules=True, stamp=STAMP)
    fake = cls(SHOP_CAR, full.written.index("ATDPN"), lambda: OSError("device gone"))  # the module read's first write
    with pytest.raises(scan_mod.ScanStopped) as cm, contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, modules=True, stamp=STAMP)
    md = (tmp_path / "scans" / f"scan_{STAMP}.md").read_text(encoding="utf-8")
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    assert isinstance(cm.value.cause, OSError) and cm.value.paths[0].name == f"scan_{STAMP}.md"
    assert rec["not_read"] == cm.value.not_read == sd.OBD_SECTIONS and rec["codes"]["stored"]
    assert rec["module_codes"]["read"] and rec["module_codes"]["error"] == "device gone"
    assert "adapter_error" not in rec["module_codes"]
    assert "while reading the module codes (--modules)." in md and cm.value.reading == "the module codes (--modules)"
    assert "0101" not in fake.written  # nothing after the module read


def test_an_adapter_error_the_module_read_raises_stops_the_scan(tmp_path, monkeypatch):
    from autodiag.capture import module_codes

    def gone(*a, **kw):
        raise OSError("device gone")

    monkeypatch.setattr(module_codes, "for_scan", gone)
    fake = FakeCar(SHOP_CAR)
    with pytest.raises(scan_mod.ScanStopped) as cm, contextlib.redirect_stdout(io.StringIO()):
        scan_mod.scan(session.Elm(fake, fake.port, 38400), tmp_path, modules=True, stamp=STAMP)
    rec = json.loads((tmp_path / "scans" / f"scan_{STAMP}.json").read_text(encoding="utf-8"))
    assert rec["not_read"] == sd.OBD_SECTIONS and rec["module_codes"]["reason"] == "stopped: device gone"
    assert isinstance(cm.value.cause, OSError) and cm.value.reading == "the module codes (--modules)"
    assert "0101" not in fake.written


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


@pytest.mark.parametrize("kind", ["bug", "refused"])
def test_a_stop_that_is_not_the_adapter_names_the_saved_scan(data_home, monkeypatch, capsys, kind):
    import fake_adapter
    from autodiag.adapter import guard
    from autodiag.cli import main
    from autodiag.contract import ExitCode

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    real_cmd = session.Elm.cmd

    def broken(self, c, wait=5.0):
        if c == "0101":
            raise ValueError("decode bug") if kind == "bug" else guard.Refused("not on the list")
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", broken)
    monkeypatch.delenv("AUTODIAG_DEBUG", raising=False)
    code = main(["scan", "--vehicle", "demo-car", "--json"])
    out = json.loads(capsys.readouterr().out)
    (md,) = (car / "scans").glob("scan_*.md")
    if kind == "bug":
        assert code == ExitCode.INTERNAL and out["error"] == "internal"
        assert out["cause"].startswith("Unexpected ValueError: decode bug. What was read is saved: ")
    else:
        assert code == ExitCode.GUARD and out["error"] == "refused"
        assert out["cause"].startswith("not on the list. What was read is saved: ")
    assert md.name in out["cause"] and "Not read: readiness, pids, freeze_frame, mode06, all_values." in out["cause"]


@pytest.mark.parametrize("command", ["scan", "clear"])
def test_debug_shows_the_traceback_of_a_bug_that_stopped_a_scan(data_home, monkeypatch, command):
    """AUTODIAG_DEBUG=1, as the fix text says: the bug is raised with its traceback, after the scan was saved."""
    import fake_adapter
    from autodiag.cli import main

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)
    real_cmd = session.Elm.cmd

    def broken(self, c, wait=5.0):
        if c == "0101":
            raise ValueError("decode bug")
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", broken)
    monkeypatch.setenv("AUTODIAG_DEBUG", "1")
    argv = [command, "--vehicle", "demo-car"] + (["--yes"] if command == "clear" else [])
    with pytest.raises(Exception) as cm, contextlib.redirect_stdout(io.StringIO()):
        main(argv)
    root = cm.value
    while root.__cause__ is not None:
        root = root.__cause__
    assert isinstance(root, ValueError) and str(root) == "decode bug"
    assert len(list((car / "scans").glob("scan_*.json"))) == 1


@pytest.mark.parametrize("kind", ["adapter", "refused"])
def test_debug_leaves_adapter_errors_and_refusals_as_they_are(data_home, monkeypatch, capsys, kind):
    import fake_adapter
    from autodiag.adapter import guard
    from autodiag.cli import main

    (data_home / "vehicles" / "demo-car").mkdir()
    fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    real_cmd = session.Elm.cmd

    def broken(self, c, wait=5.0):
        if c == "0101":
            raise OSError("device gone") if kind == "adapter" else guard.Refused("no")
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", broken)
    monkeypatch.setenv("AUTODIAG_DEBUG", "1")
    assert main(["scan", "--vehicle", "demo-car", "--json"]) in (3, 5)
    assert json.loads(capsys.readouterr().out)["error"] in ("scan_stopped", "refused")


def test_an_adapter_error_with_no_message_says_its_type(data_home, monkeypatch, capsys):
    import fake_adapter
    from autodiag.cli import main

    (data_home / "vehicles" / "demo-car").mkdir()
    fake_adapter.install(monkeypatch, CAR_OFF, can_headers=True)
    real_cmd = session.Elm.cmd

    def gone(self, c, wait=5.0):
        if c == "03":
            raise OSError
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", gone)
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == 3
    out = json.loads(capsys.readouterr().out)
    assert "while the scan read the trouble codes (OSError)." in out["cause"]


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


@pytest.mark.parametrize("at", ["0902", "0906", "03", "07", "0A", "0101", "0105", "020C00"])
def test_clear_refuses_when_its_scan_stopped(tmp_path, no_sleep, at):
    """Before or after the codes: a stopped scan never saved the freeze frame, readiness or Mode 06 a clear erases."""
    s = clear_car(at, lambda: OSError("device gone"))
    with pytest.raises(GuardRefusal) as cm, contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_scan_stopped" and cm.value.exit_code == 5 and "(device gone)" in cm.value.cause
    assert "04" not in s.written
    (js,) = (tmp_path / "scans").glob("scan_*.json")
    nr = json.loads(js.read_text(encoding="utf-8"))["not_read"]
    assert js.stem in cm.value.fix and nr and f"({', '.join(nr)} not read)" in cm.value.cause


@pytest.mark.parametrize("kind", ["bug", "refused"])
def test_clear_refusal_fix_follows_what_stopped_its_scan(tmp_path, no_sleep, monkeypatch, kind):
    """A bug or a guard refusal isn't fixed by reseating the adapter: the refusal says what is."""
    from autodiag.adapter import guard

    real_cmd = session.Elm.cmd

    def broken(self, c, wait=5.0):
        if c == "0101":
            raise ValueError("decode bug") if kind == "bug" else guard.Refused("not on the list", "Do the other thing.")
        return real_cmd(self, c, wait)

    monkeypatch.setattr(session.Elm, "cmd", broken)
    s = clear_car("never", KeyboardInterrupt)
    with pytest.raises(GuardRefusal) as cm, contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_scan_stopped" and cm.value.exit_code == 5 and "04" not in s.written
    (md,) = (tmp_path / "scans").glob("scan_*.md")
    assert md.name in cm.value.fix and "adapter is seated" not in cm.value.fix
    if kind == "bug":
        assert "(ValueError: decode bug)" in cm.value.cause
        assert "This is a bug. Rerun with AUTODIAG_DEBUG=1" in cm.value.fix
    else:
        assert "(not on the list)" in cm.value.cause and cm.value.fix.endswith("Do the other thing.")


def test_clear_refuses_a_stop_after_everything_was_read_without_claiming_unread_data(tmp_path, no_sleep, monkeypatch):
    def stopped_last(e, vdir, taken_by=None, check=None):
        raise scan_mod.ScanStopped(OSError("device gone"), (tmp_path / "scan_x.md", tmp_path / "scan_x.json"), [], "x")

    monkeypatch.setattr(scan_mod, "scan", stopped_last)
    s = clear_car("never", KeyboardInterrupt)
    with pytest.raises(GuardRefusal) as cm, contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert cm.value.error == "clear_scan_stopped" and "04" not in s.written
    assert "after it read everything" in cm.value.cause and "not read" not in cm.value.cause


def test_clear_names_an_error_with_no_message_by_its_type(tmp_path, no_sleep):
    s = clear_car("0101", OSError)
    with pytest.raises(GuardRefusal) as cm, contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert "stopped (OSError)" in cm.value.cause and "04" not in s.written


@pytest.mark.parametrize("at", ["0902", "07", "0105"])
def test_ctrl_c_during_clears_scan_never_clears(tmp_path, no_sleep, at):
    s = clear_car(at, KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
        clear.run(session.Elm(s, "fake", 38400), True, tmp_path)
    assert "04" not in s.written
    assert len(list((tmp_path / "scans").glob("scan_*"))) == 2  # saved with what was read


# ------------------------------------------------------------------------------------------------ model year
LIGHT = "1FTFW1EF" + "2EF123456"  # a light truck WMI: position 7 (E) is a letter, so 2014 not 1984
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


def test_model_year_reads_a_lowercase_vin_as_uppercase():
    assert ov.model_year(LIGHT.lower(), 2026) == 2014
    assert ov.model_year(BIKE.lower(), 1990) == 1984  # the WMI is matched upper-cased too
    assert not ov.light_vehicle(BIKE.lower())


@pytest.mark.parametrize("vin", ["", None, "1F"])
def test_light_vehicle_is_false_without_a_wmi(vin):
    assert ov.light_vehicle(vin) is False


def test_no_flags_when_the_vin_was_not_read():
    """A stop before Mode 09: the car's age is unknown, so a low run count is not flagged (not "one year old")."""
    low = {"mode": "09", "id": "08", "ecu": "ECM", "parts": {"ignition_cycles": {"value": 5.0}}}
    rec = {"taken_at": "2026-01-01T00:00:00", "vin": None, "values": [low]}
    assert [f["flag"] for f in ov.flags(rec)] == ["iupr_low"]  # the same row on a scan that read Mode 09
    assert ov.flags(dict(rec, not_read=["mode09", "codes"])) == []
