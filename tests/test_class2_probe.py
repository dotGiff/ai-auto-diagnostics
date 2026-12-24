"""Ticket 40: the Class 2 probe (`autodiag module discover` on a GM Class 2 truck, with the opt-in `--sweep`).

Guard first: the probe's own allow-list (3F to every node, ID blocks to profile modules, 22 to the sweep module)
and everything it must never send. Then discovery, the sweep's caps, the probe file and the command, on the
made-up GMT800 truck (tests/golden_cars.py). No real truck's data.
"""

import contextlib
import copy
import io
import json
import re
from pathlib import Path

import pytest

from autodiag.adapter import guard
from autodiag.adapter.session import Elm
from autodiag.capture import class2_probe as cp
from autodiag.contract import ExitCode, UserError
from autodiag.makes import ford, gm
from fake_car import FakeCar
from golden_cars import GMT800

GM = gm.PROFILE
SRC = Path(__file__).resolve().parents[1] / "src" / "autodiag"

NEVER = (
    "23 00 00 00",  # read memory by address
    "28 00",  # silence modules
    "AE 04 04 04 00 00 00 00",  # device control
    "3B 01 00",  # write block
    "27 01",  # security access
    "34 00",
    "35 00",
    "36 00",
    "37",  # programming
    "04",  # clear codes
    "14",  # clear diagnostic info
    "A0",
    "A1",
    "A2",
    "A3",
    "A4",
    "A5",  # GM mode switches (4x)
    "10 02",
    "11",
    "2A 01",
    "2C 00",
    "40",
    "41 00",
    "4F",  # any 0x4x service
)


class TestGuard:
    def test_probe_allow_list_is_reads_only(self):
        assert dict(guard.CLASS2_PROBE) == {"3F": 2, "3C": 4, "22": 8}
        assert guard.CLASS2_ID_BLOCKS == frozenset({"04", "08", "0A"})  # never 01-03: VIN pieces
        for sid in guard.CLASS2_PROBE:
            assert sid not in guard.CORE_BLOCKED and sid not in guard.CLASS2_BLOCKED

    @pytest.mark.parametrize("req", NEVER)
    @pytest.mark.parametrize("target", ["FE", "10", "28"])
    def test_never_sent(self, req, target):
        assert guard.class2_probe_blocked(GM, target, req) is not None

    @pytest.mark.parametrize("sid", [f"{x:02X}" for x in range(0x40, 0x50)])
    def test_no_4x_service(self, sid):
        for target in ("FE", "10"):
            assert guard.class2_probe_blocked(GM, target, sid) is not None
            assert guard.class2_probe_blocked(GM, target, sid + "00") is not None

    def test_tester_present_only_to_every_node(self):
        assert guard.class2_probe_blocked(GM, "FE", "3F") is None
        assert guard.class2_probe_blocked(GM, "10", "3F") is not None
        assert guard.class2_probe_blocked(GM, "FE", "3F 00") is not None
        for req in ("3C 0A", "22 1940 01", "19 D2 FF 00", "20"):
            assert guard.class2_probe_blocked(GM, "FE", req) is not None

    def test_id_blocks_to_profile_modules_only(self):
        for m in GM.modules:
            for blk in ("04", "08", "0A"):
                assert guard.class2_probe_blocked(GM, m.request_id, f"3C {blk}") is None
        for blk in ("01", "02", "03", "6D", "FF"):
            assert guard.class2_probe_blocked(GM, "10", f"3C {blk}") is not None
        for addr in ("80", "18", "6A", "F1", "FF", "00"):
            assert guard.class2_probe_blocked(GM, addr, "3C 0A") is not None

    def test_sweep_only_to_the_sweep_module(self):
        assert guard.class2_probe_blocked(GM, "10", "22 1205 01") is None
        assert guard.class2_probe_blocked(GM, "10", "22 FFFF 01") is None
        for addr in ("28", "40", "60", "FE"):
            assert guard.class2_probe_blocked(GM, addr, "22 1205 01") is not None
        for req in ("22 1205", "22 1205 02", "22 1205 01 00", "22 12 01"):
            assert guard.class2_probe_blocked(GM, "10", req) is not None

    def test_not_for_can_profiles_or_none(self):
        assert guard.class2_probe_blocked(ford.PROFILE, "FE", "3F") is not None
        assert guard.class2_probe_blocked(None, "FE", "3F") is not None

    def test_smuggling_refused(self):
        for req in ("3F\r04", "3F 04", "3C 0A\r14", "AT SH 6C 10 F1", "3G"):
            assert guard.class2_probe_blocked(GM, "FE", req) is not None
            assert guard.class2_probe_blocked(GM, "10", req) is not None

    def test_all_nodes_header_only_on_the_probe_link(self):
        assert guard.link_blocked("ATSH 6C FE F1", GM) is not None  # scan, read, log: never FE
        assert guard.probe_link_blocked("ATSH 6C FE F1", GM) is None
        for addr in ("80", "18", "F0", "FF", "6A"):
            assert guard.probe_link_blocked(f"ATSH 6C {addr} F1", GM) is not None
        assert guard.probe_link_blocked("ATSH 6C FE F1", ford.PROFILE) is not None
        assert guard.probe_link_blocked("ATSH 6C FE F1\r04", GM) is not None
        fake = FakeCar(GMT800, GM)
        with pytest.raises(guard.Refused):
            Elm(fake, fake.port, 38400).link_cmd("ATSH 6C FE F1", GM)

    def test_named_reads_cannot_reach_every_node(self):
        # The FE header exists only for the probe's 3F: module_blocked still refuses any named read to FE.
        for req in ("22 1940 01", "3C 0A", "19 D2 FF 00", "20"):
            assert guard.module_blocked(GM, "CLASS2", "FE", req) is not None

    def test_profile_cannot_enable_3f(self):
        bad = guard.MakeProfile(**{**GM.__dict__, "services": ("19", "22", "3C", "3F")})
        with pytest.raises(guard.ProfileError):
            guard.validate(bad)

    def test_sweep_fields_validated(self):
        for kw in (
            {"sweep_module": "NOPE"},
            {"sweep_pids": (("12G5", "x", "s"),)},
            {"sweep_range": ("1300", "1200")},
            {"sweep_range": ("1200",)},
        ):
            with pytest.raises(guard.ProfileError):
                guard.validate(guard.MakeProfile(**{**GM.__dict__, **kw}))
        with pytest.raises(guard.ProfileError):
            guard.validate(guard.MakeProfile(**{**ford.PROFILE.__dict__, "sweep_module": "PCM"}))

    def test_session_refuses_unsent(self):
        fake = FakeCar(GMT800, GM)
        e = Elm(fake, fake.port, 38400)
        with pytest.raises(guard.Refused):
            e.probe_request(GM, "10", "3C 0A")  # header not set to 10
        e.link_cmd("ATSH 6C 28 F1", GM)
        with pytest.raises(guard.Refused):
            e.probe_request(GM, "10", "3C 0A")  # header on another module
        e.link_cmd("ATSH 6C FE F1", GM, probe=True)
        for req in ("3C 0A", "04", "AE 04", "28 00"):
            with pytest.raises(guard.Refused):
                e.probe_request(GM, "FE", req)
        with pytest.raises(guard.Refused):
            e.link_request(GM, "CLASS2", "FE", "22 1940 01")
        for req in ("0100", "03", "0902", "04"):  # no generic read goes to every node
            with pytest.raises(guard.Refused):
                e.cmd(req)
        assert not [w for w in fake.written if not w.startswith("AT")]

    def test_named_read_after_probe_re_aims(self):
        from autodiag.adapter import link as ml

        fake = FakeCar(truck(), GM)
        e = Elm(fake, fake.port, 38400)
        with ml.ModuleLink(e, GM) as link:
            assert link.probe("FE", "3F").status == "ok"
            assert link.request("PCM", "22 1940 01").status == "ok"
        i = fake.written.index("22 194001")
        assert [w for w in fake.written[:i] if w.startswith("ATSH")][-1] == "ATSH 6C 10 F1"

    def test_no_gm_data_in_core(self):
        src = (SRC / "capture/class2_probe.py").read_text(encoding="utf-8")
        for x in ("1940", "1205", "EBCM", "SDM", "PCM", "BCM"):
            assert re.search(rf"\b{x}\b", src) is None, x


# ------------------------------------------------------------------------------------------------ the truck
def truck(**extra):
    car = copy.deepcopy(GMT800)
    car["all_nodes"] = {"3F": {"10": "7F", "40": "7F", "80": "7F"}}  # 80: answers, not in the profile
    car["modules"]["28"]["3C0A"] = "7C 0A 00 12 34 56"
    car["modules"]["40"]["3C04"] = "7F 3C 04 12"  # refuses a block: still present
    car["modules"]["10"]["22120501"] = "62 12 05 00 03"
    car["modules"]["10"]["2211EA01"] = "7F 22 11 EA 01 31"
    for k, v in extra.items():
        car[k] = v
    return car


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def now(self):
        self.t += 0.05
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def run(tmp_path, car=None, vin=None, **kw):
    (tmp_path / "profile.md").write_text("- Make: Chevrolet\n" + (f"- VIN: {vin}\n" if vin else ""), encoding="utf-8")
    fake = FakeCar(car or truck(), GM)
    clock = Clock()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        md, js = cp.run(
            Elm(fake, fake.port, 38400), GM, tmp_path, stamp="2026-12-17_1000", now=clock.now, sleep=clock.sleep, **kw
        )
    return fake, md, json.loads(js.read_text(encoding="utf-8")), out.getvalue(), clock


class TestDiscover:
    def test_who_answers(self, tmp_path):
        fake, md, rec, out, _ = run(tmp_path)
        assert rec["kind"] == "class2_probe" and rec["protocol"] == "A2"
        assert rec["all_nodes"]["request"] == "3F" and rec["all_nodes"]["answered"] == ["10", "40", "80"]
        assert rec["not_in_profile"] == ["80"]
        mods = rec["modules"]
        assert mods["PCM"]["status"] == "answered" and mods["PCM"]["blocks"]["0A"]["raw"] == "00 BC 61 50"
        assert mods["EBCM"]["status"] == "answered"
        assert mods["BCM"]["status"] == "answered"  # 3F answer, and a refusal to 3C 04
        assert mods["SDM"]["status"] == "no answer"
        assert rec["sweep"] is None
        assert rec["adapter_restored"] is True
        # never addressed: 80 (not in the profile), and no VIN block
        assert "ATSH 6C 80 F1" not in fake.written
        assert not any(w.replace(" ", "").startswith(("3C01", "3C02", "3C03")) for w in fake.written)
        # a silent module is asked one block, not three
        sdm = [w for w in fake.written if w.startswith("3C")]
        assert sdm.count("3C 0A") == len(GM.modules)
        assert fake.written[-4:] == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]
        assert "check before sharing" in md.read_text(encoding="utf-8").lower()

    def test_inventory_saved(self, tmp_path):
        run(tmp_path)
        inv = json.loads((tmp_path / "module_inventory.json").read_text(encoding="utf-8"))
        assert inv["modules"]["PCM"]["confidence"] == "checked on this car"
        assert inv["modules"]["SDM"]["status"] == "no answer"

    def test_wrong_protocol_sends_nothing_to_a_module(self, tmp_path):
        car = truck(protocol="6")
        car["replies"]["0100"] = {"7E8": "41 00 BE 3E B8 11"}
        with pytest.raises(UserError):
            run(tmp_path, car=car)

    def test_key_off(self, tmp_path):
        car = truck()
        car["replies"]["0100"] = "NO DATA"
        with pytest.raises(UserError):
            run(tmp_path, car=car)


class TestSweep:
    def test_named_first_then_range(self, tmp_path):
        fake, md, rec, out, clock = run(tmp_path, sweep=True, pid_range=("1100", "1103"))
        s = rec["sweep"]
        pids = [r["pid"] for r in s["results"]]
        named = [p for p, _, _ in GM.sweep_pids]
        assert pids[: len(named)] == named and pids[len(named) :] == ["1100", "1101", "1102", "1103"]
        hit = {r["pid"]: r for r in s["results"]}
        assert hit["1205"]["status"] == "ok" and hit["1205"]["raw"] == "00 03"
        assert hit["11EA"]["status"] == "not_supported"
        assert s["stopped"] is None and s["module"] == "PCM"
        assert clock.slept and clock.t >= (s["asked"] - 1) * cp.MIN_INTERVAL  # rate-limited
        header = None
        for w in fake.written:
            header = w if w.startswith("ATSH") else header
            if w.startswith("22"):
                assert header == "ATSH 6C 10 F1", w

    def test_sweep_is_opt_in(self, tmp_path):
        fake, _, rec, _, _ = run(tmp_path)
        assert not any(w.startswith("22") for w in fake.written)

    def test_count_cap(self, tmp_path):
        with pytest.raises(UserError):
            run(tmp_path, sweep=True, pid_range=("0000", "FFFF"))
        assert cp.MAX_PIDS <= 512

    def test_count_is_deduped(self):
        pids = cp.sweep_pids(GM, ("1100", "12EF"))
        assert len(pids) == len({p for p, _ in pids}) <= cp.MAX_PIDS
        assert len(cp.sweep_pids(GM)) == 256 + sum(1 for p, _, _ in GM.sweep_pids if not "1100" <= p <= "11FF")

    def test_time_cap(self, tmp_path):
        _, _, rec, _, _ = run(tmp_path, sweep=True, pid_range=("1000", "10FF"), max_seconds=9.0)
        assert rec["sweep"]["stopped"].startswith("time cap")
        assert rec["sweep"]["asked"] < rec["sweep"]["requested"]
        assert 0 < rec["sweep"]["asked"]

    def test_negative_storm_stops(self, tmp_path):
        car = truck()
        for i in range(0x1300, 0x1310):
            car["modules"]["10"][f"22{i:04X}01"] = f"7F 22 {i >> 8:02X} {i & 0xFF:02X} 01 22"
        _, _, rec, _, _ = run(tmp_path, car=car, sweep=True, pid_range=("1300", "130F"))
        s = rec["sweep"]
        assert s["stopped"].startswith("negative-answer storm")
        assert s["asked"] == len(GM.sweep_pids) + cp.STORM
        assert rec["adapter_restored"] is True

    def test_not_supported_is_not_a_storm(self, tmp_path):
        car = truck()
        for i in range(0x1300, 0x1320):
            car["modules"]["10"][f"22{i:04X}01"] = f"7F 22 {i >> 8:02X} {i & 0xFF:02X} 01 31"
        _, _, rec, _, _ = run(tmp_path, car=car, sweep=True, pid_range=("1300", "131F"))
        assert rec["sweep"]["stopped"] is None

    def test_vin_text_redacted(self, tmp_path):
        vin = "1GCEK19T0XE" + "000123"  # made up; split so no full VIN sits in the source
        car = truck()
        car["modules"]["10"]["22110001"] = "62 11 00 " + " ".join(f"{ord(c):02X}" for c in vin[5:13])
        _, md, rec, _, _ = run(tmp_path, car=car, vin=vin, sweep=True, pid_range=("1100", "1100"))
        hit = next(r for r in rec["sweep"]["results"] if r["pid"] == "1100")
        assert hit["raw"] is None and "redacted" in hit["note"]
        text = json.dumps(rec) + md.read_text(encoding="utf-8")
        assert vin not in text and vin[5:13] not in text
        assert " ".join(f"{ord(c):02X}" for c in vin[5:13]) not in text


class Interrupting(FakeCar):
    """Ctrl-C once, when `at` is written."""

    def __init__(self, car, profile, at):
        super().__init__(car, profile)
        self.at = at

    def write(self, data):
        if data.decode().strip() == self.at:
            self.at = None
            raise KeyboardInterrupt
        return super().write(data)


class BusErrors(FakeCar):
    def answer(self, c):
        n = guard.normalize(c)
        if self.target == "10" and n.startswith("2213"):
            return ["BUS ERROR"]
        return super().answer(c)


def run_fake(tmp_path, fake, **kw):
    (tmp_path / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
    clock = Clock()
    with contextlib.redirect_stdout(io.StringIO()):
        md, js = cp.run(
            Elm(fake, fake.port, 38400), GM, tmp_path, stamp="2026-12-17_1000", now=clock.now, sleep=clock.sleep, **kw
        )
    return fake, json.loads(js.read_text(encoding="utf-8"))


class OtherHeaders(FakeCar):
    def answer(self, c):
        if self.target == "FE" and guard.normalize(c) == "3F":
            return ["8C F1 10 7F 00", "6C F1 40 7F 00"]
        return super().answer(c)


class TestFindings:
    def test_other_reply_headers_listed(self, tmp_path):
        _, rec = run_fake(tmp_path, OtherHeaders(truck(), GM))
        assert rec["all_nodes"]["answered"] == ["40"] and rec["all_nodes"]["other_headers"] == ["8C F1 10"]

    def test_ascii_id_block_kept(self, tmp_path):
        car = truck()
        car["modules"]["10"]["3C08"] = "7C 08 " + " ".join(f"{ord(c):02X}" for c in "12588804")
        _, rec = run_fake(tmp_path, FakeCar(car, GM))
        assert rec["modules"]["PCM"]["blocks"]["08"]["raw"] == "31 32 35 38 38 38 30 34"

    @pytest.mark.parametrize("filler", ["FF FF FF FF FF FF", "FF FF FF FE", "FF FE", "FF"])
    def test_filler_is_not_an_id(self, tmp_path, filler):
        car = truck()
        for blk in ("0A", "04", "08"):
            car["modules"]["40"]["3C" + blk] = f"7C {blk} {filler}"
        fake, rec = run_fake(tmp_path, FakeCar(car, GM))
        bcm = rec["modules"]["BCM"]
        assert bcm["status"] == "answered"  # the module is there; it just holds no ID
        for blk in ("0A", "04", "08"):
            b = bcm["blocks"][blk]
            assert b["status"] == "answered" and b["raw"] is None and b["note"].startswith("no ID")
        md = (tmp_path / "scans" / f"{rec['file']}.md").read_text(encoding="utf-8")
        row = next(ln for ln in md.splitlines() if ln.startswith("| BCM "))
        assert row.count("no ID") == 3 and "FF" not in row
        inv = json.loads((tmp_path / "module_inventory.json").read_text(encoding="utf-8"))
        assert not inv["modules"]["BCM"].get("part_number")

    def test_a_filler_number_saved_earlier_is_dropped(self, tmp_path):
        run_fake(tmp_path, FakeCar(truck(), GM))
        p = tmp_path / "module_inventory.json"
        inv = json.loads(p.read_text(encoding="utf-8"))
        inv["modules"]["BCM"]["part_number"] = "hex FF FF FF FE"
        p.write_text(json.dumps(inv), encoding="utf-8")
        car = truck()
        car["modules"]["40"]["3C04"] = "7C 04 FF FF FF FE"
        run_fake(tmp_path, FakeCar(car, GM))
        assert json.loads(p.read_text(encoding="utf-8"))["modules"]["BCM"]["part_number"] is None

    @pytest.mark.parametrize("data", ["FF FF 12 FE", "FE FF FF FF", "00 00 00 00", "FF FF FE FE", "FE"])
    def test_other_bytes_stay_an_id(self, tmp_path, data):
        car = truck()
        car["modules"]["40"]["3C04"] = f"7C 04 {data}"
        _, rec = run_fake(tmp_path, FakeCar(car, GM))
        assert rec["modules"]["BCM"]["blocks"]["04"]["raw"] == data

    def test_forged_every_node_module_refused(self):
        from autodiag.adapter import link as ml

        fake = FakeCar(truck(), GM)
        forged = guard.Module("FORGED", "FE", "6CF1FE", "CLASS2", "reported", "test")
        with ml.ModuleLink(Elm(fake, fake.port, 38400), GM) as link:
            with pytest.raises(guard.Refused):
                link.request(forged, "3F")
        assert not any("FE" in w for w in fake.written)

    def test_module_loop_deadline(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cp, "DISCOVER_SECONDS", 0.12)
        _, rec = run_fake(tmp_path, FakeCar(truck(), GM))
        assert rec["not_asked"] and len(rec["modules"]) < len(GM.modules)


class TestStops:
    def test_ctrl_c_mid_sweep_keeps_what_was_asked(self, tmp_path):
        fake, rec = run_fake(tmp_path, Interrupting(truck(), GM, "22 110101"), sweep=True, pid_range=("1100", "1103"))
        s = rec["sweep"]
        assert rec["interrupted"] and s["stopped"] == "Ctrl-C"
        assert s["asked"] == len(GM.sweep_pids) + 1 and len(s["results"]) == s["asked"]
        assert s["answered"] >= 1 and rec["adapter_restored"] is True
        assert fake.written[-4:] == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]

    def test_ctrl_c_in_module_loop(self, tmp_path):
        fake, rec = run_fake(tmp_path, Interrupting(truck(), GM, "ATSH 6C 58 F1"))
        assert rec["interrupted"] and "SDM" in rec["not_asked"] and "PCM" in rec["modules"]
        assert rec["adapter_restored"] is True
        inv = json.loads((tmp_path / "module_inventory.json").read_text(encoding="utf-8"))
        assert "SDM" not in inv["modules"] and "PCM" in inv["modules"]

    def test_ctrl_c_at_start_turns_headers_off(self, tmp_path):
        fake = Interrupting(truck(), GM, "ATDPN")
        (tmp_path / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
        with pytest.raises(KeyboardInterrupt), contextlib.redirect_stdout(io.StringIO()):
            cp.run(Elm(fake, fake.port, 38400), GM, tmp_path)
        assert fake.written[-1] == "ATH0"

    def test_adapter_error_storm(self, tmp_path):
        _, rec = run_fake(tmp_path, BusErrors(truck(), GM), sweep=True, pid_range=("1300", "130F"))
        assert rec["sweep"]["stopped"].startswith("negative-answer storm")
        assert rec["sweep"]["asked"] == len(GM.sweep_pids) + cp.STORM

    def test_cut_short_storm(self, tmp_path):
        car = truck()
        for i in range(0x1300, 0x1310):
            car["modules"]["10"][f"22{i:04X}01"] = "62 99"  # answers another parameter: unreadable
        _, rec = run_fake(tmp_path, FakeCar(car, GM), sweep=True, pid_range=("1300", "130F"))
        assert rec["sweep"]["stopped"].startswith("negative-answer storm")

    def test_silent_module_stops(self, tmp_path):
        _, rec = run_fake(tmp_path, FakeCar(truck(), GM), sweep=True, pid_range=("1300", "13FF"))
        s = rec["sweep"]
        assert s["stopped"].startswith("the module went silent")
        assert s["results"][-cp.SILENT_STOP :] and all(
            r["status"] == "no_answer" for r in s["results"][-cp.SILENT_STOP :]
        )
        assert s["asked"] < s["requested"]


class TestCommand:
    def test_range_needs_sweep(self):
        from autodiag.commands import module as cmd

        with pytest.raises(UserError):
            cmd.parse_range("12FF-1100")
        assert cmd.parse_range("1100-12ff") == ("1100", "12FF")
        for bad in ("1100", "11-12", "GGGG-HHHH", "1100-1100-1200"):
            with pytest.raises(UserError):
                cmd.parse_range(bad)


def _truck_home(data_home, monkeypatch, car=None):
    from autodiag.commands import module as module_command

    d = data_home / "vehicles" / "test-truck"
    d.mkdir()
    (d / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
    fake = FakeCar(car or truck(), GM)
    opened = []

    def fake_open(*a, **k):
        opened.append(a)
        return Elm(fake, fake.port, 38400)

    monkeypatch.setattr(module_command, "open_adapter", fake_open)
    monkeypatch.setattr(cp.time, "sleep", lambda s: None)
    return d, fake, opened


class TestCli:
    def test_discover_json(self, data_home, monkeypatch, capsys):
        from autodiag.cli import main

        d, fake, _ = _truck_home(data_home, monkeypatch)
        assert main(["module", "discover", "--sweep", "--range", "1100-1101", "--vehicle", "test-truck", "--json"]) == 0
        out = json.loads(capsys.readouterr().out)
        det = out["details"]
        assert det["kind"] == "class2_probe" and det["sweep"]["asked"] == len(GM.sweep_pids) + 2
        assert out["adapter_restored"] is True
        assert any(f.endswith(".md") for f in out["files"]) and list((d / "scans").glob("class2_probe_*.json"))

    @pytest.mark.parametrize(
        "argv",
        [
            ["module", "discover", "--range", "1100-1101"],
            ["module", "discover", "--sweep", "--range", "0000-FFFF"],
            ["module", "discover", "--sweep", "--range", "11-12"],
            ["module", "probe", "--sweep"],
        ],
    )
    def test_bad_flags_never_open_the_port(self, data_home, monkeypatch, capsys, argv):
        from autodiag.cli import main

        _, _, opened = _truck_home(data_home, monkeypatch)
        assert main([*argv, "--vehicle", "test-truck", "--json"]) == ExitCode.USAGE
        err = json.loads(capsys.readouterr().out)
        assert err["fix"] and opened == []

    def test_sweep_refused_on_can(self, data_home, monkeypatch, capsys):
        from autodiag.cli import main
        from autodiag.commands import module as module_command

        d = data_home / "vehicles" / "test-can"
        d.mkdir()
        (d / "profile.md").write_text("- Make: Ford\n", encoding="utf-8")
        monkeypatch.setattr(module_command, "open_adapter", lambda *a, **k: pytest.fail("opened"))
        assert main(["module", "discover", "--sweep", "--vehicle", "test-can", "--json"]) == ExitCode.USAGE


class RefusesRestoreHeader(FakeCar):
    """An adapter that answers ? to the restore's default Class 2 header (QA, ticket 40)."""

    def answer(self, c):
        if guard.normalize(c) == guard.normalize(f"ATSH {guard.CLASS2_DEFAULT_HEADER}"):
            return ["?"]
        return super().answer(c)


class TestHeaderStuck:
    def test_refused_atsh_keeps_the_old_header(self):
        fake = RefusesRestoreHeader(truck(), GM)
        e = Elm(fake, fake.port, 38400)
        e.link_cmd("ATSH 6C FE F1", GM, probe=True)
        e.link_cmd(f"ATSH {guard.CLASS2_DEFAULT_HEADER}", GM)
        assert e.header == guard.norm("6C FE F1")
        with pytest.raises(guard.Refused):
            e.cmd("0100")  # still on every node: no generic read goes there

    def test_failed_restore_off_every_node_warm_starts(self):
        from autodiag.adapter import link as ml

        fake = RefusesRestoreHeader(truck(), GM)
        e = Elm(fake, fake.port, 38400)
        with ml.ModuleLink(e, GM) as link:
            assert link.probe("FE", "3F").status == "ok"
        assert fake.written[-1] == "ATWS"
        assert e.header is None
        assert not link.restored
        assert any("FE" in p for p in link.restore_problems)
