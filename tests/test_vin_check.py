"""The car's VIN against the car folder's profile.md (audit C-3), and scan showing only the last 6 (audit B-4).
Made-up VINs only, split so the personal-data check doesn't read them as one."""

import json

import pytest

from autodiag import vin_check
from autodiag.adapter.session import Elm
from autodiag.capture import clear
from autodiag.capture import scan as scan_mod
from autodiag.cli import main
from autodiag.contract import ExitCode
from fake_adapter import FakeSerial, install
from test_clear import CAR_OFF
from test_scan import ELM, SYNTH_VIN, FakeElm, run_fake_scan

OTHER_VIN = "1ZZZZ" + "ZZZZ0" + "0654321"  # ends 654321
VIN_REPLY = {"0902": ["49 02 01 " + " ".join(f"{ord(c):02X}" for c in SYNTH_VIN)]}  # ends 123456


def profile(vdir, text):
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "profile.md").write_text(text, encoding="utf-8")
    return vdir


@pytest.mark.parametrize(
    "text, ending",
    [
        ("# Car\n- VIN ending: 123456\n", "123456"),
        ("# Car\n- vin ending: ABC123\n", "ABC123"),
        ("Check the VIN ending listed above.\n", None),
        ("- VIN ending: abc123\n", "ABC123"),
        ("# Car\n- VIN ending: not set\n", None),
        ("Made-up test car. VIN ending 123456.\n", "123456"),
        ("- **VIN `3FA**************`** (verified)\n", None),
        ("- VIN: " + "*" * 11 + "654321\n", "654321"),
        ("# Car\n- Make: Ford\n", None),
    ],
)
def test_profile_ending(tmp_path, text, ending):
    assert vin_check.profile_ending(profile(tmp_path / "car", text)) == ending


def test_check_notes_and_mismatch(tmp_path):
    car = profile(tmp_path / "car", "- VIN ending: 123456\n")
    assert "ends 123456, as profile.md says" in vin_check.check(car, SYNTH_VIN)
    assert "did not give its VIN" in vin_check.check(car, None)
    with pytest.raises(vin_check.VinMismatch) as cm:
        vin_check.check(car, OTHER_VIN)
    err = cm.value
    assert err.error == "vin_mismatch" and "654321" in err.cause and "123456" in err.cause
    assert "--vehicle" in err.fix and OTHER_VIN not in err.cause + err.fix
    bare = profile(tmp_path / "bare", "- VIN ending: not set\n")
    assert "skipped" in vin_check.check(bare, SYNTH_VIN) and "VIN ending" in vin_check.check(bare, SYNTH_VIN)


def test_scan_of_another_car_saves_nothing(tmp_path):
    car = profile(tmp_path / "car", "- VIN ending: 654321\n")
    with pytest.raises(vin_check.VinMismatch):
        run_fake_scan(car)
    assert not list((car / "scans").glob("scan_*"))


def test_scan_of_this_car_says_so_and_prints_only_the_last_6(tmp_path, capsys):
    car = profile(tmp_path / "car", "- VIN ending: 123456\n")
    md, js = scan_mod.scan(FakeElm(), car)
    printed = capsys.readouterr().out
    assert "VIN check: the VIN ends 123456" in printed
    assert SYNTH_VIN not in printed and "VIN: " + "*" * 11 + "123456" in printed
    # the saved files keep it whole: readers and the scorecard's vin_match read it back
    assert "VIN: " + SYNTH_VIN in md.read_text(encoding="utf-8")
    assert json.loads(js.read_text(encoding="utf-8"))["vin"] == SYNTH_VIN


def test_scan_with_no_vin_on_file_still_saves_and_says_so(tmp_path, capsys):
    md, js = scan_mod.scan(FakeElm(), profile(tmp_path / "car", "# Car\n- Make: Ford\n"))
    printed = capsys.readouterr().out
    assert "VIN check: skipped, car/profile.md has no VIN ending" in printed
    note = next(ln for ln in printed.splitlines() if ln.startswith("VIN check:"))
    assert str(tmp_path) not in note  # the car's name, never the home's path
    assert md.is_file() and js.is_file()


def test_autodiag_scan_refuses_another_car(data_home, capsys, monkeypatch):
    car = profile(data_home / "vehicles" / "demo-car", "- VIN ending: 654321\n")
    install(monkeypatch, replies={**ELM, "ATI": ["ELM327 v1.4b"]})
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == ExitCode.GUARD
    out = json.loads(capsys.readouterr().out)
    assert out["error"] == "vin_mismatch" and "demo-car" in out["cause"]
    assert not list((car / "scans").glob("scan_*"))


def test_autodiag_scan_prints_and_returns_only_the_last_6(data_home, capsys, monkeypatch):
    profile(data_home / "vehicles" / "demo-car", "- VIN ending: 123456\n")
    install(monkeypatch, replies={**ELM, "ATI": ["ELM327 v1.4b"]})
    assert main(["scan", "--vehicle", "demo-car", "--json"]) == 0
    out = capsys.readouterr()
    assert SYNTH_VIN not in out.out + out.err
    assert json.loads(out.out)["scan"]["vin"] == "*" * 11 + "123456"
    hexed = " ".join(f"{ord(c):02X}" for c in SYNTH_VIN[3:10])  # the VIN in hex, as a reply carries it
    assert hexed not in out.out
    assert main(["scan", "--vehicle", "demo-car"]) == 0
    out = capsys.readouterr()
    assert SYNTH_VIN not in out.out + out.err


def test_clear_on_another_car_saves_nothing_and_never_sends_04(tmp_path, monkeypatch):
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)
    car = profile(tmp_path / "car", "- VIN ending: 654321\n")
    s = FakeSerial({**CAR_OFF, **VIN_REPLY}, can_headers=True)
    with pytest.raises(vin_check.VinMismatch):
        clear.run(Elm(s, "fake", 38400), True, car)
    assert "04" not in s.written
    assert not list((car / "scans").glob("scan_*"))


def test_clear_on_this_car_still_clears(tmp_path, monkeypatch):
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)
    car = profile(tmp_path / "car", "- VIN ending: 123456\n")
    s = FakeSerial({**CAR_OFF, **VIN_REPLY}, can_headers=True)
    assert clear.run(Elm(s, "fake", 38400), True, car)["result"] == {"PCM": "ok"}
    assert "04" in s.written


def test_clear_refuses_a_car_that_gives_no_vin_when_one_is_on_file(tmp_path, monkeypatch):
    """QA, audit C-3: a clear never goes to a car it could not identify."""
    monkeypatch.setattr(clear.time, "sleep", lambda s: None)
    car = profile(tmp_path / "car", "- VIN ending: 123456\n")
    s = FakeSerial(dict(CAR_OFF), can_headers=True)  # no 0902 reply
    with pytest.raises(vin_check.VinMismatch) as ex:
        clear.run(Elm(s, "fake", 38400), True, car)
    assert ex.value.error == "vin_unread"
    assert "04" not in s.written
    assert not list((car / "scans").glob("scan_*"))


def test_scan_without_a_vin_still_only_notes_it(tmp_path):
    assert "skipped" in vin_check.check(profile(tmp_path / "c", "- VIN ending: 123456\n"), None)


class Recording:
    """An open adapter that answers 0902 with headers on and records every request."""

    def __init__(self):
        self.fake = FakeSerial(VIN_REPLY, can_headers=True)
        self.elm = Elm(self.fake, "fake", 38400)

    def __enter__(self):
        return self.elm

    def __exit__(self, *exc):
        return False


@pytest.mark.parametrize("action", ["read", "probe", "discover"])
def test_module_commands_refuse_another_car_before_any_module(data_home, capsys, monkeypatch, action):
    from autodiag.commands import module as module_command

    profile(data_home / "vehicles" / "demo-car", "- Make: Ford\n- VIN ending: 654321\n")
    adapters = []

    def fake_open(*a, **k):
        adapters.append(Recording())
        return adapters[-1]

    monkeypatch.setattr(module_command, "open_adapter", fake_open)
    assert main(["module", action, "--vehicle", "demo-car", "--json"]) == ExitCode.GUARD
    assert json.loads(capsys.readouterr().out)["error"] == "vin_mismatch"
    assert adapters[0].fake.written == ["ATH1", "0902", "ATH0"]  # nothing addressed a module
