"""#78: make profiles, the module transport and the `module` command.

Ported from the old repo's tests/test_make_profile.py. CoreBlocklist, Guard and RawUnchanged moved to
test_guard.py in slice 3; the Docs check (old CLAUDE.md/README) and the examples/ test car lookup are dropped (no
such files here); the two `module` CLI tests run `autodiag module` against a temp data home.

No adapter: a scripted fake answers each command. Reply lines are OBDb's Ford-Fusion 2010 test-data
responses (https://github.com/OBDb/Ford-Fusion, tests/test_cases/2010/commands, CC BY-SA 4.0) re-spaced the
way the adapter prints them with ATS1/ATH1. Verified only against those recorded replies, not the car.
"""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from autodiag import makes
from autodiag.adapter import guard
from autodiag.adapter import link as ml
from autodiag.adapter.session import Elm
from autodiag.capture import module_read as modcmd
from autodiag.makes import ford
from fake_adapter import LinkFake

FORD = ford.PROFILE

SRC = Path(__file__).resolve().parents[1] / "src" / "autodiag"


def spaced(resp):
    """OBDb '7E805621E1C051B' -> '7E8 05 62 1E 1C 05 1B'."""
    return resp[:3] + " " + " ".join(resp[i : i + 2] for i in range(3, len(resp), 2))


class FakeElm(LinkFake):
    """Scripted adapter: replies[cmd] = list of lines, or an exception to raise. `more` = lines a late read gets."""

    def __init__(self, replies=None, more=None):
        self.replies = dict(replies or {})
        self.more_lines = list(more or [])
        self.sent = []

    def cmd(self, c, wait=5.0):
        self.sent.append(c)
        r = self.replies.get(c)
        if isinstance(r, BaseException) or (isinstance(r, type) and issubclass(r, BaseException)):
            raise r
        if r is None:
            return ["OK"] if c.startswith(("AT", "ST")) else ["NO DATA"]
        return list(r)

    def more(self, wait=1.0):
        out, self.more_lines = self.more_lines, []
        return out


def dummy_profile(services=("22",), buses=None, **kw):
    buses = buses or (guard.Bus(name="BUS-A", protocol="6", default=True),)
    return guard.MakeProfile(
        make="Dummy",
        names=("Dummy",),
        wmis=("ZZZ",),
        buses=buses,
        modules=(
            guard.Module(
                name="ENG", request_id="701", response_id="709", bus="BUS-A", confidence="reported", source="test"
            ),
        ),
        dids=(
            guard.Did(
                did="ABCD",
                name="Test value",
                module="ENG",
                nbytes=2,
                unit="u",
                div=2,
                signed=True,
                confidence="reported",
                source="from a test",
            ),
        ),
        services=tuple(services),
        **kw,
    )


RESTORE = ["ATCRA", "ATTP 6", "ATSH 7DF", "ATH0"]


# ----------------------------------------------------------------------------------------------- registry
class Registry(unittest.TestCase):
    def test_make_or_wmi_picks_ford(self):
        self.assertIs(makes.select(make="Ford"), FORD)
        self.assertIs(makes.select(make="ford"), FORD)
        self.assertIs(makes.select(vin="1FTFW1EF2EF123456"), FORD)
        self.assertIs(makes.select(vin="1FTFW1EF2EF******"), FORD)  # masked VIN still shows the WMI

    def test_unknown_make_or_nothing_is_generic_only(self):
        self.assertIsNone(makes.select(make="Toyota"))
        self.assertIsNone(makes.select(vin="JTDKB20U793123456"))
        self.assertIsNone(makes.select())
        self.assertIsNone(makes.select(vin="***FW1EF2EF123456"))

    def test_make_written_beats_the_wmi(self):
        self.assertIsNone(makes.select(make="Toyota", vin="1FTFW1EF2EF123456"))

    def test_from_vehicle_dir(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            self.assertIsNone(makes.for_vehicle(d)[0])
            (d / "profile.md").write_text("# x\n## Identity\n- **VIN `1FTFW1EF2EF******`** (verified)\n")
            self.assertIs(makes.for_vehicle(d)[0], FORD)
            (d / "profile.md").write_text("# x\n- **Make:** Toyota\n- VIN `1FTFW1EF2EF******`\n")
            self.assertIsNone(makes.for_vehicle(d)[0])
            (d / "profile.md").write_text("# x\n- Make: Ford\n")
            self.assertIs(makes.for_vehicle(d)[0], FORD)

    def test_vin_from_newest_scan_when_profile_has_none(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "scans").mkdir()
            (d / "scans" / "scan_2026-12-01_1714.json").write_text(json.dumps({"vin": "1FTFW1EF2EF123456"}))
            self.assertIs(makes.for_vehicle(d)[0], FORD)

    def test_dummy_second_profile_works_end_to_end(self):
        dummy = dummy_profile()
        self.assertIs(makes.select(make="dummy", profiles=[FORD, dummy]), dummy)
        self.assertIs(makes.select(vin="ZZZ12345678901234", profiles=[FORD, dummy]), dummy)
        self.assertIsNone(guard.module_blocked(dummy, "BUS-A", "701", "22 ABCD"))
        e = FakeElm({"22 ABCD": ["709 05 62 AB CD FF FE"]})
        with ml.ModuleLink(e, dummy) as link:
            r = ml.read_did(link, dummy.did("ABCD"))
        self.assertEqual((r["status"], r["value"]), ("ok", -1.0))
        self.assertEqual(e.sent, ["ATH1", "ATSH 701", "ATCRA 709", "22 ABCD"] + RESTORE)


class CoreHasNoFordData(unittest.TestCase):
    def test_no_ford_ids_or_dids_in_core(self):
        ids = {m.request_id for m in FORD.modules} | {m.response_id for m in FORD.modules} | {d.did for d in FORD.dids}
        for f in (
            "adapter/guard.py",
            "adapter/link.py",
            "capture/module_read.py",
            "capture/discover.py",
            "capture/module_codes.py",
            "makes/__init__.py",
        ):
            src = (SRC / f).read_text(encoding="utf-8")
            for x in ids:
                with self.subTest(file=f, id=x):
                    self.assertIsNone(re.search(rf"\b{x}\b", src, re.I))

    def test_ford_data_lives_in_the_ford_profile(self):
        self.assertEqual(FORD.module("PCM").request_id, "7E0")
        self.assertEqual(FORD.module("PCM").response_id, "7E8")
        self.assertEqual(FORD.module("PCM").bus, "HS-CAN")
        self.assertIn("1E1C", {d.did for d in FORD.dids})
        self.assertNotIn("10", FORD.services)


# ----------------------------------------------------------------------------------------------- blocklist
# ----------------------------------------------------------------------------------------------- guard
# ----------------------------------------------------------------------------------------------- transport
class Transport(unittest.TestCase):
    PCM = FORD.module("PCM")
    SEQ = ["ATH1", "ATSH 7E0", "ATCRA 7E8", "22 1E1C"]

    def test_exact_sequence_and_restore(self):
        e = FakeElm({"22 1E1C": ["7E8 05 62 1E 1C 05 1B"]})
        with ml.ModuleLink(e, FORD) as link:
            r = link.request(self.PCM, "22 1E1C")
        self.assertEqual(r.status, "ok")
        self.assertEqual(e.sent, self.SEQ + RESTORE)
        self.assertTrue(link.restored)

    def test_header_set_once_for_two_reads(self):
        e = FakeElm({"22 1E1C": ["7E8 05 62 1E 1C 05 1B"], "22 0382": ["7E8 04 62 03 82 01"]})
        with ml.ModuleLink(e, FORD) as link:
            link.request(self.PCM, "22 1E1C")
            link.request(self.PCM, "22 0382")
        self.assertEqual(e.sent, self.SEQ + ["22 0382"] + RESTORE)

    def test_restore_after_error_reply(self):
        e = FakeElm({"22 1E1C": ["7E8 03 7F 22 31"]})
        with ml.ModuleLink(e, FORD) as link:
            r = link.request(self.PCM, "22 1E1C")
        self.assertEqual(r.status, "not_supported")
        self.assertEqual(e.sent, self.SEQ + RESTORE)

    def test_restore_after_ctrl_c(self):
        e = FakeElm({"22 1E1C": KeyboardInterrupt})
        with self.assertRaises(KeyboardInterrupt):
            with ml.ModuleLink(e, FORD) as link:
                link.request(self.PCM, "22 1E1C")
        self.assertEqual(e.sent, self.SEQ + RESTORE)
        self.assertTrue(link.restored)

    def test_restore_after_adapter_error_during_setup(self):
        e = FakeElm({"ATCRA 7E8": OSError("unplugged")})
        with self.assertRaises(OSError):
            with ml.ModuleLink(e, FORD) as link:
                link.request(self.PCM, "22 1E1C")
        self.assertEqual(e.sent, ["ATH1", "ATSH 7E0", "ATCRA 7E8"] + RESTORE)

    def test_failed_restore_is_reported_not_hidden(self):
        e = FakeElm({"ATSH 7DF": OSError("gone")})
        with ml.ModuleLink(e, FORD) as link:
            link.request(self.PCM, "22 1E1C")
        self.assertFalse(link.restored)
        self.assertIn("ATH0", e.sent)  # the later restore steps are still tried

    def test_refused_request_never_reaches_the_adapter(self):
        e = FakeElm()
        with self.assertRaises(guard.Refused):
            with ml.ModuleLink(e, FORD) as link:
                link.request(self.PCM, "2E 1E 1C 00")
        self.assertEqual(e.sent, RESTORE)

    def test_bus_switch_from_profile_and_back(self):
        prof = dummy_profile(
            buses=(
                guard.Bus(name="BUS-A", protocol="6", default=True),
                guard.Bus(name="BUS-B", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33")),
            )
        )
        prof = guard.MakeProfile(
            **dict(
                prof.__dict__,
                modules=(
                    guard.Module(
                        name="BODY", request_id="726", response_id="72E", bus="BUS-B", confidence="reported", source="t"
                    ),
                ),
                dids=(
                    guard.Did(
                        did="ABCD", name="x", module="BODY", nbytes=1, unit="", confidence="reported", source="t"
                    ),
                ),
            )
        )
        guard.validate(prof)
        e = FakeElm({"22 ABCD": KeyboardInterrupt, "STPR": ["33"]})
        with self.assertRaises(KeyboardInterrupt):
            with ml.ModuleLink(e, prof) as link:
                link.request(prof.module("BODY"), "22 ABCD")
        self.assertEqual(
            e.sent,
            ["STP 53", "ATH1", "ATSH 726", "ATCRA 72E", "22 ABCD", "ATCRA", "ATSH 7DF", "ATH0", "STP 33", "STPR"],
        )  # off the default bus: STP 33 re-arms the filter
        self.assertTrue(link.restored)


# ----------------------------------------------------------------------------------------------- replies
class Replies(unittest.TestCase):
    PCM = FORD.module("PCM")

    def read(self, did, lines, more=None):
        e = FakeElm({f"22 {did}": lines}, more=more)
        with ml.ModuleLink(e, FORD) as link:
            return ml.read_did(link, FORD.did(did))

    def test_obdb_2010_samples_decode(self):
        cases = [
            ("1E1C", "7E805621E1C051B", 81.6875),
            ("1E1C", "7E805621E1C0520", 82.0),
            ("0382", "7E80462038201", 0.015625),
            ("0382", "7E804620382FF", -0.015625),
            ("0398", "7E804620398F9", -0.109375),
            ("0334", "7E8056203341853", 97.296875),
            ("0334", "7E805620334188E", 98.21875),
            ("F43C", "7E80562F43C0F25", 347.7),
            ("F43C", "7E80562F43C121A", 423.4),
            ("1166", "7E8056211660EF4", 11.68213),
            ("0304", "7E8056203046F14", 13.87677),
            ("0345", "7E80762034500000000", 0),
            ("03EC", "7E8056203EC0000", 0),
            ("1E12", "7E804621E1201", 1),
        ]
        for did, resp, want in cases:
            with self.subTest(did=did, resp=resp):
                r = self.read(did, [spaced(resp)])
                self.assertEqual(r["status"], "ok")
                self.assertAlmostEqual(r["value"], want, places=4)

    def test_not_supported_is_not_zero(self):
        r = self.read("1E1C", ["7E8 03 7F 22 31"])
        self.assertEqual(r["status"], "not_supported")
        self.assertIsNone(r["value"])
        self.assertIn("not supported on this car", ml.STATUS_TEXT[r["status"]])

    def test_busy_then_answer_in_one_reply(self):
        r = self.read("1E1C", ["7E8 03 7F 22 78", "7E8 05 62 1E 1C 05 1B"])
        self.assertEqual((r["status"], r["value"]), ("ok", 81.6875))

    def test_busy_then_late_answer(self):
        r = self.read("1E1C", ["7E8 03 7F 22 78"], more=["7E8 05 62 1E 1C 05 1B"])
        self.assertEqual((r["status"], r["value"]), ("ok", 81.6875))

    def test_busy_forever_is_no_answer(self):
        with mock.patch.object(ml, "PENDING_WAIT", 0.05):
            r = self.read("1E1C", ["7E8 03 7F 22 78"])
        self.assertEqual(r["status"], "no_answer")
        self.assertIsNone(r["value"])

    def test_silence_is_no_answer(self):
        for lines in (["NO DATA"], [], ["CAN ERROR"], ["?"]):
            with self.subTest(lines):
                r = self.read("1E1C", lines)
                self.assertIn(r["status"], ("no_answer", "unreadable"))
                self.assertIsNone(r["value"])
        self.assertEqual(self.read("1E1C", ["NO DATA"])["status"], "no_answer")

    def test_truncated_or_wrong_length_is_unreadable(self):
        for lines in (["7E8 05 62 1E 1C 05"], ["7E8 04 62 1E 1C 05"], ["7E8 05 62 03 82 05 1B"]):
            with self.subTest(lines):
                r = self.read("1E1C", lines)
                self.assertEqual(r["status"], "unreadable")
                self.assertIsNone(r["value"])

    def test_other_negative_replies(self):
        r = self.read("1E1C", ["7E8 03 7F 22 11"])
        self.assertEqual(r["status"], "service_not_supported")
        r = self.read("1E1C", ["7E8 03 7F 22 22"])
        self.assertEqual((r["status"], r["nrc"]), ("refused", 0x22))
        self.assertIsNone(r["value"])

    def test_other_module_answering_is_ignored(self):
        r = self.read("1E1C", ["7E9 05 62 1E 1C 05 1B"])
        self.assertEqual(r["status"], "no_answer")


# ----------------------------------------------------------------------------------------------- command
class ModuleCommand(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.vdir = Path(self.tmp.name)
        (self.vdir / "profile.md").write_text("# test car\n- Make: Ford\n")
        self.quiet = mock.patch("sys.stdout")
        self.quiet.start()

    def tearDown(self):
        self.quiet.stop()
        self.tmp.cleanup()

    def elm(self, extra=None):
        replies = {
            "0100": ["7E8 06 41 00 BE 3F A8 13"],
            "ATDPN": ["A6"],
            "22 1E1C": ["7E8 05 62 1E 1C 05 1B"],
            "22 0382": ["7E8 04 62 03 82 01"],
            "22 0388": ["7E8 03 7F 22 31"],
            "22 F43C": ["7E8 05 62 F4 3C 0F 25"],
        }
        replies.update(extra or {})
        return FakeElm(replies)

    def test_probe_saves_support_with_date_and_report(self):
        e = self.elm()
        out = modcmd.run(e, FORD, self.vdir, "probe", today="2026-12-02", stamp="2026-12-02_1000")
        sup = json.loads((self.vdir / ml.SUPPORT_FILE).read_text())
        dids = sup["modules"]["PCM"]["dids"]
        self.assertEqual(dids["1E1C"], {"status": "supported", "checked": "2026-12-02"})
        self.assertEqual(dids["0388"], {"status": "not_supported", "checked": "2026-12-02"})
        self.assertEqual(dids["0334"]["status"], "no_answer")
        self.assertEqual(len(dids), len(FORD.dids))
        md, js = out
        self.assertEqual(md.parent, self.vdir / "scans")
        self.assertTrue(md.name.startswith("enhanced_2026-12-02_1000"))
        rec = json.loads(js.read_text())
        v = rec["modules"]["PCM"]["dids"]
        self.assertEqual(v["1E1C"]["value"], 81.6875)
        self.assertEqual(v["1E1C"]["source"], "checked on this car")
        self.assertIsNone(v["0388"]["value"])
        self.assertIsNone(v["0334"]["value"])
        self.assertIn("seen on a 2010", v["0334"]["source"])
        self.assertTrue(rec["adapter_restored"])
        text = md.read_text()
        self.assertIn("not supported on this car", text)
        self.assertIn("no answer", text)
        self.assertIn("OBDb", text)
        # every 22 request was one named DID; the run ended restored
        reqs = [c for c in e.sent if c.startswith("22")]
        self.assertEqual(len(reqs), len(FORD.dids))
        self.assertEqual(e.sent[-len(RESTORE) :], RESTORE)

    def test_read_asks_only_supported_dids_after_a_probe(self):
        modcmd.run(self.elm(), FORD, self.vdir, "probe", today="2026-12-02", stamp="2026-12-02_1000")
        e = self.elm()
        modcmd.run(e, FORD, self.vdir, "read", today="2026-12-03", stamp="2026-12-03_1000")
        self.assertEqual(sorted(c for c in e.sent if c.startswith("22")), ["22 0382", "22 1E1C", "22 F43C"])

    def test_read_named_dids_and_refuse_unknown(self):
        e = self.elm()
        modcmd.run(e, FORD, self.vdir, "read", dids=["1e1c"], today="2026-12-02", stamp="2026-12-02_1000")
        self.assertEqual([c for c in e.sent if c.startswith("22")], ["22 1E1C"])
        with self.assertRaises(SystemExit):
            modcmd.run(self.elm(), FORD, self.vdir, "read", dids=["F190"], today="2026-12-02", stamp="2026-12-02_1001")

    def test_interrupted_run_restores_and_keeps_what_it_read(self):
        e = self.elm({"22 0388": KeyboardInterrupt})
        md, js = modcmd.run(e, FORD, self.vdir, "probe", today="2026-12-02", stamp="2026-12-02_1000")
        rec = json.loads(js.read_text())
        self.assertTrue(rec["interrupted"])
        self.assertTrue(rec["adapter_restored"])
        self.assertEqual(rec["modules"]["PCM"]["dids"]["1E1C"]["value"], 81.6875)
        self.assertNotIn("0388", rec["modules"]["PCM"]["dids"])
        self.assertEqual(e.sent[-len(RESTORE) :], RESTORE)
        self.assertNotIn("0388", json.loads((self.vdir / ml.SUPPORT_FILE).read_text())["modules"]["PCM"]["dids"])

    def test_not_can_11bit_refuses_before_any_header(self):
        e = self.elm({"ATDPN": ["A7"]})
        with self.assertRaises(SystemExit):
            modcmd.run(e, FORD, self.vdir, "probe", today="2026-12-02", stamp="2026-12-02_1000")
        self.assertFalse(any(c.startswith(("ATSH", "22")) for c in e.sent))


class ElmLateReply(unittest.TestCase):
    def test_more_reads_until_the_prompt(self):
        class Port:
            chunks = [b"7E8 05 62 1E 1C 05 1B\r", b"\r>"]

            def read(self, n):
                return self.chunks.pop(0) if self.chunks else b""

        e = Elm.__new__(Elm)
        e.s = Port()
        self.assertEqual(e.more(0.5), ["7E8 05 62 1E 1C 05 1B"])
        self.assertEqual(e.more(0.05), [])


class ReviewRound1(unittest.TestCase):
    """#78 review round 1: restore checks replies, survives a second Ctrl-C; core limits module IDs and names."""

    PCM = FORD.module("PCM")

    def two_bus(self):
        prof = dummy_profile(
            buses=(
                guard.Bus(name="BUS-A", protocol="6", default=True),
                guard.Bus(name="BUS-B", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33")),
            )
        )
        prof = guard.MakeProfile(
            **dict(
                prof.__dict__,
                modules=(
                    guard.Module(
                        name="BODY", request_id="726", response_id="72E", bus="BUS-B", confidence="reported", source="t"
                    ),
                ),
                dids=(
                    guard.Did(
                        did="ABCD", name="x", module="BODY", nbytes=1, unit="", confidence="reported", source="t"
                    ),
                ),
            )
        )
        return guard.validate(prof)

    def test_restore_needs_ok_replies(self):
        for bad, shown in ((["?"], "?"), ([], "no reply"), (["NO DATA"], "NO DATA")):
            for step in ("ATCRA", "ATTP 6", "ATSH 7DF", "ATH0"):
                with self.subTest(step=step, reply=bad):
                    e = FakeElm({"22 1E1C": ["7E8 05 62 1E 1C 05 1B"], step: bad})
                    with ml.ModuleLink(e, FORD) as link:
                        link.request(self.PCM, "22 1E1C")
                    self.assertFalse(link.restored)
                    self.assertEqual(len(link.restore_problems), 1)
                    self.assertIn(step, link.restore_problems[0])
                    self.assertIn(shown, link.restore_problems[0])
                    self.assertEqual(e.sent[-len(RESTORE) :], RESTORE)

    def test_bus_leave_and_confirm_checked(self):
        prof = self.two_bus()
        for replies, step in (({"STP 33": ["?"], "STPR": ["33"]}, "STP 33"), ({"STPR": ["53"]}, "STPR")):
            with self.subTest(step):
                e = FakeElm(dict(replies, **{"22 ABCD": ["72E 04 62 AB CD 01"]}))
                with ml.ModuleLink(e, prof) as link:
                    link.request(prof.module("BODY"), "22 ABCD")
                self.assertFalse(link.restored)
                self.assertIn(step, " ".join(link.restore_problems))

    def test_second_ctrl_c_during_restore_still_runs_every_step(self):
        prof = self.two_bus()
        e = FakeElm({"22 ABCD": KeyboardInterrupt, "ATSH 7DF": KeyboardInterrupt, "STPR": ["33"]})
        with self.assertRaises(KeyboardInterrupt):
            with ml.ModuleLink(e, prof) as link:
                link.request(prof.module("BODY"), "22 ABCD")
        self.assertEqual(e.sent[-5:], ["ATCRA", "ATSH 7DF", "ATH0", "STP 33", "STPR"])
        self.assertFalse(link.restored)
        self.assertIn("ATSH 7DF: interrupted during restore", link.restore_problems)

    def test_report_says_not_restored_with_step(self):
        for reply, why in ((["?"], "?"), ([], "no reply")):
            with self.subTest(reply), tempfile.TemporaryDirectory() as d, mock.patch("sys.stdout"):
                e = FakeElm(
                    {
                        "0100": ["7E8 06 41 00 BE 3F A8 13"],
                        "ATDPN": ["A6"],
                        "22 1E1C": ["7E8 05 62 1E 1C 05 1B"],
                        "ATSH 7DF": reply,
                    }
                )
                md, js = modcmd.run(e, FORD, d, "read", dids=["1E1C"], today="2026-12-02", stamp="2026-12-02_1000")
                text = md.read_text()
                self.assertIn("Adapter restored: NO (ATSH 7DF", text)
                self.assertIn(why, text)
                self.assertFalse(json.loads(js.read_text())["adapter_restored"])

    def test_ctrl_c_during_restore_in_the_report(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stdout"):
            e = FakeElm(
                {
                    "0100": ["7E8 06 41 00 BE 3F A8 13"],
                    "ATDPN": ["A6"],
                    "22 1E1C": ["7E8 05 62 1E 1C 05 1B"],
                    "ATSH 7DF": KeyboardInterrupt,
                }
            )
            md, js = modcmd.run(e, FORD, d, "read", dids=["1E1C"], today="2026-12-02", stamp="2026-12-02_1000")
            self.assertEqual(e.sent[-1], "ATH0")
            rec = json.loads(js.read_text())
            self.assertTrue(rec["interrupted"])
            self.assertIn("ATSH 7DF: interrupted during restore", md.read_text())

    def module_ids(self, *pairs):
        mods = tuple(
            guard.Module(name=f"M{i}", request_id=q, response_id=r, bus="BUS-A", confidence="reported", source="t")
            for i, (q, r) in enumerate(pairs)
        )
        return guard.MakeProfile(
            **dict(
                dummy_profile().__dict__,
                modules=mods,
                dids=(dataclasses_replace(dummy_profile().dids[0], module="M0"),),
            )
        )

    def test_core_limits_module_ids(self):
        bad = [
            ("3B3", "3BB"),  # a normal network message ID
            ("7E8", "7E0"),
            ("7EF", "7F7"),  # OBD response IDs as requests
            ("7DF", "7E8"),  # functional broadcast
            ("7F8", "7FF"),  # above the request range
            ("6FF", "707"),  # below it
            ("7E0", "7E0"),  # request == response
            ("7E0", "7DF"),  # response = broadcast
            ("7E0", "6F8"),  # response outside 700-7FF
            ("7e0", "7e8"),
        ]  # not upper-case hex
        for q, r in bad:
            with self.subTest(q=q, r=r):
                with self.assertRaises(guard.ProfileError):
                    guard.validate(self.module_ids((q, r)))
        with self.assertRaises(guard.ProfileError):  # one module's request is another's response
            guard.validate(self.module_ids(("720", "728"), ("728", "730")))
        guard.validate(self.module_ids(("7E0", "7E8"), ("720", "728"), ("7D0", "7D8"), ("701", "709")))

    def test_duplicate_module_names_refused(self):
        p = guard.MakeProfile(
            **dict(
                dummy_profile().__dict__,
                modules=(
                    guard.Module(
                        name="ENG", request_id="701", response_id="709", bus="BUS-A", confidence="r", source="t"
                    ),
                    guard.Module(
                        name="ENG", request_id="702", response_id="70A", bus="BUS-A", confidence="r", source="t"
                    ),
                ),
            )
        )
        with self.assertRaises(guard.ProfileError) as cm:
            guard.validate(p)
        self.assertIn("ENG", str(cm.exception))

    def test_ford_wmis_from_the_public_list(self):
        for w in ("2FB", "2FC", "2FD", "3FB", "3FD"):
            self.assertNotIn(w, FORD.wmis)
        self.assertIn("3FA", FORD.wmis)


class ReviewRound2(unittest.TestCase):
    """#78 review round 2: canonical bus commands, checked setup replies, response = request + 8."""

    PCM = FORD.module("PCM")

    def bus_profile(self, enter="STP 53", leave="STP 33"):
        return guard.MakeProfile(
            **dict(
                dummy_profile().__dict__,
                buses=(
                    guard.Bus(name="BUS-A", protocol="6", default=True),
                    guard.Bus(name="BUS-B", protocol="6", enter=(enter,), leave=(leave,), confirm=("STPR", "33")),
                ),
                modules=(
                    guard.Module(
                        name="BODY", request_id="726", response_id="72E", bus="BUS-B", confidence="reported", source="t"
                    ),
                ),
                dids=(
                    guard.Did(
                        did="ABCD", name="x", module="BODY", nbytes=1, unit="", confidence="reported", source="t"
                    ),
                ),
            )
        )

    def test_control_characters_in_bus_commands_refused(self):
        for cmd in ["STP\r53", "STP\n53", "STP 53\r", "STP\t53", "STP  53", "stp 53", "STP53", " STP 53"]:
            for where in ("enter", "leave"):
                with self.subTest(cmd=cmd, where=where):
                    with self.assertRaises(guard.ProfileError):
                        guard.validate(self.bus_profile(**{where: cmd}))
        with self.assertRaises(guard.ProfileError):
            guard.validate(
                guard.MakeProfile(
                    **dict(
                        self.bus_profile().__dict__,
                        buses=(
                            guard.Bus(name="BUS-A", protocol="6", default=True),
                            guard.Bus(
                                name="BUS-B",
                                protocol="6",
                                enter=("STP 53",),
                                leave=("STP 33",),
                                confirm=("STPR\r", "33"),
                            ),
                        ),
                    )
                )
            )

    def test_transport_sends_only_canonical_core_strings(self):
        prof = guard.validate(self.bus_profile())
        e = FakeElm({"22 ABCD": ["72E 04 62 AB CD 01"], "STPR": ["33"]})
        with ml.ModuleLink(e, prof) as link:
            link.request(prof.module("BODY"), "22 ABCD")
        self.assertTrue(link.restored)
        for c in e.sent:
            self.assertIsNone(re.search(r"[\x00-\x1f]", c))
        self.assertTrue({"STP 53", "STP 33", "STPR"} <= set(e.sent))

    def test_send_refuses_control_characters(self):
        e = FakeElm()
        link = ml.ModuleLink(e, FORD)
        for c in ["STP\r53", "ATH1\n", "22\x001E1C"]:
            with self.subTest(repr(c)):
                with self.assertRaises(guard.Refused):
                    link._send(c)
        self.assertEqual(e.sent, [])

    def test_setup_reply_must_be_ok(self):
        for step in ("ATH1", "ATSH 7E0", "ATCRA 7E8"):
            for bad in (["?"], []):
                with self.subTest(step=step, reply=bad):
                    e = FakeElm({step: bad, "22 1E1C": ["7E8 05 62 1E 1C 05 1B"]})
                    with self.assertRaises(ml.LinkError):
                        with ml.ModuleLink(e, FORD) as link:
                            link.request(self.PCM, "22 1E1C")
                    self.assertNotIn("22 1E1C", e.sent)
                    self.assertEqual(e.sent[e.sent.index(step) + 1 :], RESTORE)
                    self.assertTrue(link.restored)

    def test_bus_enter_reply_must_be_ok(self):
        prof = guard.validate(self.bus_profile())
        for reply, leaves in ((["?"], False), (["STOPPED"], True), ([], True)):
            with self.subTest(reply=reply):
                e = FakeElm({"STP 53": reply, "STPR": ["33"]})
                with self.assertRaises(ml.LinkError):
                    with ml.ModuleLink(e, prof) as link:
                        link.request(prof.module("BODY"), "22 ABCD")
                self.assertNotIn("22 ABCD", e.sent)
                self.assertNotIn("ATSH 726", e.sent)
                # "?" = rejected, still on the default bus: nothing to leave (#81 review). Anything else: state
                # unknown, so it still leaves the half-switched bus.
                self.assertEqual(e.sent[-2:] == ["STP 33", "STPR"], leaves)
                self.assertTrue(link.restored)

    def test_run_stops_with_reason_and_no_value(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("sys.stdout"):
            e = FakeElm(
                {
                    "0100": ["7E8 06 41 00 BE 3F A8 13"],
                    "ATDPN": ["A6"],
                    "ATSH 7E0": ["?"],
                    "22 1E1C": ["7E8 05 62 1E 1C 05 1B"],
                }
            )
            md, js = modcmd.run(e, FORD, d, "read", dids=["1E1C"], today="2026-12-02", stamp="2026-12-02_1000")
            rec = json.loads(js.read_text())
            self.assertEqual(rec["modules"], {})
            self.assertIn("ATSH 7E0", rec["error"])
            self.assertTrue(rec["adapter_restored"])
            self.assertFalse((Path(d) / ml.SUPPORT_FILE).exists())
            self.assertNotIn("22 1E1C", e.sent)

    def test_response_is_request_plus_8(self):
        mk = ReviewRound1.module_ids
        for q, r in (("7A0", "700"), ("7A0", "7C0"), ("7E0", "7E9"), ("700", "6F8")):
            with self.subTest(q=q, r=r):
                with self.assertRaises(guard.ProfileError):
                    guard.validate(mk(None, (q, r)))
        guard.validate(mk(None, ("7E0", "7E8"), ("720", "728"), ("7D0", "7D8")))


class ReviewRound3(unittest.TestCase):
    """#78 review round 3: a non-default bus must leave to the default bus and confirm it."""

    def prof(self, **bus_kw):
        kw = dict(enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33"))
        kw.update(bus_kw)
        return ReviewRound2.bus_profile(None).__class__(
            **dict(
                ReviewRound2.bus_profile(None).__dict__,
                buses=(
                    guard.Bus(name="BUS-A", protocol="6", default=True),
                    guard.Bus(name="BUS-B", protocol="6", **kw),
                ),
            )
        )

    def test_leave_must_return_to_the_default_bus(self):
        for kw in (
            dict(leave=("STP 53",), confirm=("STPR", "53")),  # stays on the other bus
            dict(leave=("STP 53",)),
            dict(confirm=()),  # no confirm
            dict(confirm=("STPR", "53")),  # confirms the wrong bus
            dict(confirm=("STP 33", "OK")),
            dict(leave=("STP 33", "STPR")),
        ):
            with self.subTest(kw):
                with self.assertRaises(guard.ProfileError):
                    guard.validate(self.prof(**kw))
        guard.validate(self.prof())

    def test_default_bus_needs_a_known_return_command(self):
        p = guard.MakeProfile(
            **dict(
                self.prof().__dict__,
                buses=(
                    guard.Bus(name="BUS-A", protocol="7", default=True),
                    guard.Bus(name="BUS-B", protocol="6", enter=("STP 53",), leave=("STP 33",), confirm=("STPR", "33")),
                ),
            )
        )
        with self.assertRaises(guard.ProfileError):
            guard.validate(p)


class ReviewRound4(unittest.TestCase):
    """#78 review round 4: the link resolves every module through the profile; replies must echo the ask."""

    PCM = FORD.module("PCM")
    OK = {"22 1E1C": ["7E8 05 62 1E 1C 05 1B"]}

    @staticmethod
    def two_modules():
        p = dummy_profile()
        return guard.validate(
            guard.MakeProfile(
                **dict(
                    p.__dict__,
                    modules=p.modules
                    + (
                        guard.Module(
                            name="TCM",
                            request_id="702",
                            response_id="70A",
                            bus="BUS-A",
                            confidence="reported",
                            source="test",
                        ),
                    ),
                    dids=p.dids + (dataclasses_replace(p.dids[0], module="TCM"),),
                )
            )
        )

    def refused_before_writing(self, prof, module, request, first=None):
        e = FakeElm(dict(self.OK, **{"22 ABCD": ["709 04 62 AB CD 01"]}))
        with ml.ModuleLink(e, prof) as link:
            if first is not None:
                link.request(first, request)
            before = list(e.sent)
            with self.assertRaises(guard.Refused):
                link.request(module, request)
            self.assertEqual(e.sent, before)  # nothing written for the refused request
        return e

    def test_mismatched_response_id_refused(self):
        self.refused_before_writing(FORD, dataclasses_replace(self.PCM, response_id="7FF"), "22 1E1C")

    def test_mismatched_bus_refused(self):
        prof = ReviewRound2.bus_profile(None)
        self.refused_before_writing(prof, dataclasses_replace(prof.module("BODY"), bus="BUS-A"), "22 ABCD")
        # Same request ID declared on both buses (two names): the guard sees (BUS-A, 726) as declared, but the
        # caller's copy of the BUS-B entry must not be sent on BUS-A under the BUS-B entry's name.
        twin = guard.validate(
            guard.MakeProfile(
                **dict(
                    prof.__dict__,
                    modules=prof.modules
                    + (
                        guard.Module(
                            name="BODY-A",
                            request_id="726",
                            response_id="72E",
                            bus="BUS-A",
                            confidence="reported",
                            source="t",
                        ),
                    ),
                    dids=prof.dids + (dataclasses_replace(prof.dids[0], module="BODY-A"),),
                )
            )
        )
        evil = dataclasses_replace(twin.module("BODY"), bus="BUS-A")
        self.assertIsNone(guard.module_blocked(twin, evil.bus, evil.request_id, "22ABCD"))  # guard alone lets it by
        self.refused_before_writing(twin, evil, "22 ABCD")

    def test_mismatched_request_id_under_a_cached_name_refused(self):
        prof = self.two_modules()
        eng = prof.module("ENG")
        evil = dataclasses_replace(eng, request_id="702", response_id="70A")  # TCM's IDs, ENG's name
        self.assertIsNone(guard.module_blocked(prof, evil.bus, evil.request_id, "22ABCD"))  # guard alone lets it by
        self.refused_before_writing(prof, evil, "22 ABCD", first=eng)

    def test_unknown_name_refused(self):
        for m in ("XYZ", dataclasses_replace(self.PCM, name="XYZ"), None, 7):
            with self.subTest(m=m):
                self.refused_before_writing(FORD, m, "22 1E1C")

    def test_lookalikes_refused(self):
        class Sub(guard.Module):
            pass

        sub = Sub(**self.PCM.__dict__)

        class Named:
            name = "PCM"
            request_id, response_id, bus = "7E0", "7FF", "HS-CAN"

        for m in (sub, Named(), dataclasses_replace(self.PCM, presence_did="F190"), ("PCM",)):
            with self.subTest(m=m):
                self.refused_before_writing(FORD, m, "22 1E1C")

    def test_profile_module_and_its_name_still_work(self):
        for m in (self.PCM, "PCM", FORD.module("PCM")):
            with self.subTest(m=m):
                e = FakeElm(self.OK)
                with ml.ModuleLink(e, FORD) as link:
                    r = link.request(m, "22 1E1C")
                self.assertEqual(r.status, "ok")
                self.assertEqual(e.sent, Transport.SEQ + RESTORE)

    def test_same_module_by_object_then_name_sets_header_once(self):
        e = FakeElm(self.OK)
        with ml.ModuleLink(e, FORD) as link:
            link.request(self.PCM, "22 1E1C")
            link.request("PCM", "22 1E1C")
        self.assertEqual(e.sent, Transport.SEQ + ["22 1E1C"] + RESTORE)

    def test_19_sub_function_echo_checked(self):
        self.assertNotEqual(ml.classify(["7E8 03 59 04 FF"], self.PCM, "1902FF").status, "ok")
        self.assertNotEqual(ml.classify(["7E8 03 59 02 FF"], self.PCM, "1901FF").status, "ok")
        self.assertEqual(ml.classify(["7E8 03 59 02 FF"], self.PCM, "1902FF").status, "ok")
        self.assertEqual(ml.classify(["7E8 03 59 02 FF"], self.PCM, "1902FF").data, [0x02, 0xFF])  # unchanged

    def test_19_02_bad_echo_through_the_link(self):
        e = FakeElm({"19 028F": ["7E8 03 59 04 FF"]})
        with ml.ModuleLink(e, FORD) as link:
            r = link.request(self.PCM, "19 02 8F")
        self.assertEqual(r.status, "unreadable")

    def test_3e_00_echo_checked(self):
        self.assertEqual(ml.classify(["7E8 02 7E 00"], self.PCM, "3E00").status, "ok")
        self.assertNotEqual(ml.classify(["7E8 02 7E 80"], self.PCM, "3E00").status, "ok")
        self.assertNotEqual(ml.classify(["7E8 01 7E"], self.PCM, "3E00").status, "ok")


def dataclasses_replace(obj, **kw):
    import dataclasses

    return dataclasses.replace(obj, **kw)


# `autodiag module` (was `./diag <vehicle> module ...`): no make profile never opens the port; info needs no adapter.
def _no_port(*a, **k):
    raise AssertionError("port opened")


def test_no_profile_never_opens_the_port(data_home, capsys, monkeypatch):
    from autodiag.cli import main
    from autodiag.commands import module as module_command

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    (car / "profile.md").write_text("# car\n- Make: Toyota\n")
    monkeypatch.setattr(module_command, "open_adapter", _no_port)
    assert main(["module", "probe", "--vehicle", "demo-car"]) == 4
    assert "generic OBD-II" in capsys.readouterr().err


def test_info_needs_no_adapter(data_home, capsys, monkeypatch):
    from autodiag.cli import main
    from autodiag.commands import module as module_command

    car = data_home / "vehicles" / "demo-car"
    car.mkdir()
    (car / "profile.md").write_text("# car\n- Make: Ford\n")
    monkeypatch.setattr(module_command, "open_adapter", _no_port)
    assert main(["module", "info", "--vehicle", "demo-car", "--json"]) == 0
    out = capsys.readouterr()
    payload = json.loads(out.out)
    assert payload["make"] == "Ford"
    assert "1E1C" in {d["did"] for d in payload["details"]["dids"]}
    assert "1E1C" in out.err  # the old printed listing still reaches the terminal
