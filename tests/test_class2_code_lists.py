"""Ticket 38 (reopened): the ends a GM Class 2 code list can have, from the module's reply to the saved scan, the
car report and the scorecard. Made-up codes on the made-up truck (golden_cars.GMT800); the fake car computes every
J1850 checksum. No real truck's data."""

import contextlib
import copy
import io
import json

import pytest

from autodiag import report, views
from autodiag.adapter import guard
from autodiag.adapter.session import Elm
from autodiag.capture import module_codes as mc
from autodiag.capture import scan as scan_mod
from autodiag.makes import gm
from autodiag.purchase import make_patterns
from fake_car import FakeCar
from golden_cars import GMT800

GM = gm.PROFILE
READ = "19D2FF00"
ABS = "28"  # EBCM's address
END = "59 00 00 20"


class Truck(FakeCar):
    """FakeCar whose modules can answer the code read differently each time: `replies` = {address: [answer, ...]},
    an answer being a list of payloads, None (silence) or an exception. The last one repeats."""

    def __init__(self, replies):
        super().__init__(copy.deepcopy(GMT800), GM)
        self.script = {a: list(r) for a, r in replies.items()}
        self.asked = []

    def answer(self, c):
        if guard.normalize(c) == READ and self.target:
            self.asked.append(self.target)
            todo = self.script.get(self.target)
            if todo:
                now = todo.pop(0) if len(todo) > 1 else todo[0]
                if isinstance(now, BaseException):
                    raise now
                self.car["modules"].setdefault(self.target, {})[READ] = now
        return super().answer(c)


def read(tmp_path, *answers, addr=ABS):
    fake = Truck({addr: answers})
    res = mc.read_all(Elm(fake, fake.port, 38400), GM, tmp_path)
    return fake, res


def ebcm(tmp_path, *answers):
    fake, res = read(tmp_path, *answers)
    return fake.asked.count(ABS), res["modules"]["EBCM"]


def codes(r):
    return [(c["code"], c["status"]) for c in r["codes"]]


ONE, TWO = "59 42 65 91", "59 40 35 10"  # C0265 lamp + history + the unnamed bit 0; C0035 history


class TestReads:
    @pytest.mark.parametrize("status", ["FF", "20", "01"])
    def test_any_ending_status(self, tmp_path, status):
        end = f"59 00 00 {status}"
        n, r = ebcm(tmp_path, [ONE, end])
        assert (n, r["result"], r["result_text"], codes(r)) == (1, "codes", "1 code", [("C0265", "91")])
        n, r = ebcm(tmp_path, [end])
        assert (n, r["result"], r["result_text"], r["stored"]) == (1, "no_codes", "no codes", [])

    @pytest.mark.parametrize("bad", [["59 42 65", END], [ONE, END, TWO, END], [END, ONE]])
    def test_malformed_is_still_unreadable(self, tmp_path, bad):
        n, r = ebcm(tmp_path, bad)
        assert (n, r["result"], r["codes"], r["stored"]) == (1, "unreadable", [], None)

    def test_no_end_frame_asks_once_more_then_says_incomplete(self, tmp_path):
        n, r = ebcm(tmp_path, [ONE])
        assert (n, r["result"], codes(r)) == (2, "incomplete", [("C0265", "91")])
        assert "1 code" in r["result_text"] and "may be incomplete" in r["result_text"]
        assert r["stored"] == ["C0265"] and r["pending"] is None  # none seen, so unknown: never "none"
        assert not mc.readable(r) and mc.heard_from(r)
        assert len(r["raw"]) == 2  # both replies kept

    def test_second_read_complete_settles_it(self, tmp_path):
        n, r = ebcm(tmp_path, [ONE], [ONE, TWO, END])
        assert (n, r["result"], r["result_text"]) == (2, "codes", "2 codes")
        assert codes(r) == [("C0265", "91"), ("C0035", "10")] and r["pending"] == []

    @pytest.mark.parametrize("second", [[TWO, END], [TWO], [END]])
    def test_reads_that_differ_keep_every_code_and_stay_incomplete(self, tmp_path, second):
        _, r = ebcm(tmp_path, [ONE], second)
        want = [("C0265", "91")] + ([("C0035", "10")] if TWO in second else [])
        assert r["result"] == "incomplete" and codes(r) == want
        assert "two answers differ" in r["result_text"]

    @pytest.mark.parametrize("second", [None, ["7F 19 D2 FF 00 22"], ["59 42 65"], [END, ONE]])
    def test_second_read_without_a_list_keeps_the_first(self, tmp_path, second):
        _, r = ebcm(tmp_path, [ONE], second)
        assert r["result"] == "incomplete" and codes(r) == [("C0265", "91")] and r["nrc"] is None

    @pytest.mark.parametrize("rest", [["59 42 65"], [END, END]])
    def test_whole_codes_in_an_unreadable_second_read_are_kept(self, tmp_path, rest):
        _, r = ebcm(tmp_path, [ONE], [ONE, TWO, *rest])
        assert r["result"] == "incomplete" and codes(r) == [("C0265", "91"), ("C0035", "10")]
        assert "second answer was unreadable" in r["result_text"]

    def test_same_code_with_two_statuses_shows_both_and_counts_once(self, tmp_path):
        _, r = ebcm(tmp_path, ["59 42 65 02"], ["59 42 65 10", END])
        assert codes(r) == [("C0265", "02"), ("C0265", "10")]
        assert r["result"] == "codes" and r["result_text"] == "1 code"
        assert r["stored"] == ["C0265"] and r["failing_now"] == ["C0265"]

    @pytest.mark.parametrize("stop", [KeyboardInterrupt(), OSError("adapter unplugged")])
    def test_stop_during_the_second_read_keeps_the_first(self, tmp_path, stop):
        _, res = read(tmp_path, [ONE], stop)
        r = res["modules"]["EBCM"]
        assert r["result"] == "incomplete" and codes(r) == [("C0265", "91")]
        assert res["interrupted"] or res["error"]

    def test_stop_during_the_second_read_prints_the_first(self, tmp_path):
        said = []
        fake = Truck({ABS: [[ONE], KeyboardInterrupt()]})
        mc.read_all(Elm(fake, fake.port, 38400), GM, tmp_path, report=said.append)
        assert [r["result"] for r in said if r.get("module") == "EBCM"] == ["incomplete"]

    def test_named_reads_still_go_to_a_module_with_an_incomplete_list(self, tmp_path):
        _, res = read(tmp_path, ["59 18 70 90"], addr="10")
        assert res["modules"]["PCM"]["result"] == "incomplete"
        assert {x["did"]: x["status"] for x in res["reads"]}["1940"] == "ok"

    def test_status_bit_0_is_raw_only(self, tmp_path):
        _, a = ebcm(tmp_path, ["59 42 65 11", END])
        _, b = ebcm(tmp_path, ["59 42 65 10", END])
        a, b = a["codes"][0], b["codes"][0]
        assert (a.pop("status"), b.pop("status")) == ("11", "10") and a == b


def scan(tmp_path, *answers):
    (tmp_path / "profile.md").write_text("- Make: Chevrolet\n", encoding="utf-8")
    fake, out = Truck({ABS: answers}), io.StringIO()
    with contextlib.redirect_stdout(out):
        md, js = scan_mod.scan(Elm(fake, fake.port, 38400), tmp_path, modules=True)
    return out.getvalue(), md.read_text(encoding="utf-8"), json.loads(js.read_text(encoding="utf-8"))


def shown(view):
    from rich.console import Console

    con = Console(width=200, file=io.StringIO())
    con.print(view)
    return con.file.getvalue()


class TestConsumers:
    def test_saved_scan_text_and_view(self, tmp_path):
        text, md, rec = scan(tmp_path, [ONE])
        m = rec["module_codes"]
        assert m["incomplete"] == ["EBCM"] and "EBCM" not in m["unread"]
        assert m["modules"]["EBCM"]["result"] == "incomplete"
        for t in (text, shown(views.scan(rec, text))):
            line = next(ln for ln in t.splitlines() if "EBCM " in ln)
            assert "1 code" in line and "may be incomplete" in line
        assert "| CLASS2 | EBCM | C0265 | 91 |" in md  # the raw status byte
        row = next(ln for ln in md.splitlines() if ln.startswith("| CLASS2 | EBCM | 28"))
        assert "C0265, maybe more" in row and "unknown" in row and "—" not in row
        assert "1 module's code list may be incomplete" in md

    def test_complete_scan_has_an_empty_list(self, tmp_path):
        _, md, rec = scan(tmp_path, [ONE, END])
        assert rec["module_codes"]["incomplete"] == [] and "may be incomplete" not in md

    def test_car_report(self, tmp_path):
        _, _, rec = scan(tmp_path, [ONE])
        (line,) = report._module_codes(rec)
        assert "EBCM" in line.split("not read (unknown)")[0] and "may be incomplete: EBCM" in line
        del rec["module_codes"]["incomplete"]  # a scan saved before this field
        assert "incomplete" not in report._module_codes(rec)[0]


def abs_row(rec):
    return next(r for r in make_patterns.rows(rec, "GM") if r["id"] == "gm_abs_wheel_speed")


OTHER = "59 52 34 10"  # C1234: not one of the wheel speed codes


class TestScorecard:
    def test_incomplete_list_never_passes(self, tmp_path):
        _, _, rec = scan(tmp_path, [OTHER])
        assert abs_row(rec)["status"] == "pending" and "may be incomplete" in abs_row(rec)["detail"]
        # the other ABS address gave a full, empty list: still not a pass
        rec["module_codes"]["modules"]["EBCM-29"].update(result="no_codes", codes=[])
        assert abs_row(rec)["status"] == "pending"

    def test_complete_list_passes(self, tmp_path):
        _, _, rec = scan(tmp_path, [OTHER, END])
        assert abs_row(rec)["status"] == "pass"

    def test_code_in_an_incomplete_list_counts_and_says_so(self, tmp_path):
        _, _, rec = scan(tmp_path, [ONE])
        r = abs_row(rec)
        assert r["status"] == "fail" and r["value"] == "C0265" and "EBCM's code list may be incomplete" in r["detail"]

    def card(self, tmp_path, *scans):
        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
        for i, answer in enumerate(scans):
            d = tmp_path / str(i)
            d.mkdir()
            make_patterns.apply(sc, scan(d, answer)[2])
        return next(c for c in sc["checks"] if c["id"] == "gm_abs_wheel_speed")

    def test_incomplete_scan_does_not_replace_a_worse_result(self, tmp_path):
        pending = "59 40 35 08"  # C0035 pending only: a warn; the stored C0265 may be in the missing part
        c = self.card(tmp_path, [ONE, END], [pending])
        assert c["status"] == "fail" and c["value"] == "C0035, C0265"
        assert "may be incomplete" in c["detail"] and "C0265: EBCM stored in an earlier scan" in c["detail"]

    def test_codes_stay_through_more_incomplete_scans(self, tmp_path):
        c = self.card(tmp_path, [ONE, END], ["59 40 35 08"], ["59 40 35 08"], [OTHER])
        assert c["status"] == "fail" and c["value"] == "C0035, C0265" and "may be incomplete" in c["scan_note"]
        assert (
            c["detail"].count("in an earlier scan") == 1
            and c["detail"].count("C0035:") == 1
            and "C0265: EBCM stored in an earlier" in c["detail"]
        )

    def test_a_code_from_an_unexpected_module_needs_its_full_list_to_clear(self, tmp_path):
        _, _, rec = scan(tmp_path, [END])
        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
        other = rec["module_codes"]["modules"]["BCM"]
        hit = {"code": "C0265", "dtc": "C0265", "status": "10", "stored": True, "pending": False, "failing_now": False}
        for result, found in (("incomplete", [hit]), ("incomplete", []), ("no_codes", [])):
            other.update(result=result, codes=found)
            make_patterns.apply(sc, rec)
            c = next(c for c in sc["checks"] if c["id"] == "gm_abs_wheel_speed")
            assert c["status"] == ("pass" if result == "no_codes" else "fail")

    def test_compare_says_why(self, tmp_path):
        from autodiag.purchase import compare

        _, _, rec = scan(tmp_path, [ONE])
        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
        make_patterns.apply(sc, rec)
        why = " ".join(compare.car("x", sc)["pending"])
        assert "a module's code list may be incomplete" in why and "couldn't decode" not in why

    def test_a_code_missing_from_an_incomplete_list_stays_on_the_row(self, tmp_path):
        other = "59 40 35 10"  # C0035 stored: also a fail
        c = self.card(tmp_path, [ONE, END], [other], [other])
        assert c["status"] == "fail" and c["value"] == "C0035, C0265" and c["incomplete"] is True
        assert "scan_note" not in c  # this scan's own result, not one kept from an earlier scan
        assert "C0265: EBCM stored in an earlier scan" in c["detail"]

    def test_complete_scan_after_an_incomplete_one_clears_the_mark(self, tmp_path):
        c = self.card(tmp_path, [ONE], [END])
        assert c["status"] == "pass" and "incomplete" not in c

    def test_p_codes_need_the_whole_pcm_list_too(self, tmp_path):
        _, _, rec = scan(tmp_path, [END])  # the engine codes are read and empty
        rec["module_codes"]["modules"]["PCM"].update(result="incomplete", codes=[])
        r = next(r for r in make_patterns.rows(rec, "GM") if r["id"] == "gm_knock")
        assert r["status"] == "pending" and "PCM's code list may be incomplete" in r["detail"]

    @pytest.mark.parametrize("answer", [ONE, OTHER])
    def test_status_and_handoff_say_so(self, tmp_path, answer, capsys, monkeypatch):
        from types import SimpleNamespace

        from autodiag.purchase import handoff, scorecard

        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "listing": {"asking_price": 5000}, "checks": []}
        sc["checks"] = [scorecard.new_check(r) for r in scorecard.STANDARD_CHECKS]
        make_patterns.apply(sc, scan(tmp_path, answer)[2])
        monkeypatch.setattr(scorecard, "load", lambda d: sc)
        scorecard.cmd_status(SimpleNamespace(dir=tmp_path, vehicle_dir=tmp_path, all=True))
        out = capsys.readouterr().out
        row = out[out.index("ABS module and wheel speed") :].split("\n")
        assert "may be incomplete" in " ".join(row[:2])
        h = {**handoff.handoff_data(sc), "scanned": True}
        if answer is ONE:
            # the hand-off prints a label this long as "Other check" (its own rule for custom labels)
            assert handoff.handoff_text(h).count("(code list may be incomplete)") == 1
        else:
            assert handoff.none_found(h).startswith("none so far; the scan couldn't fully read")

    def test_incomplete_scan_over_a_pass_keeps_it_with_a_note(self, tmp_path):
        c = self.card(tmp_path, [END], [OTHER])
        assert c["status"] == "pass" and "may be incomplete" in c["scan_note"]

    def test_a_kept_pass_is_never_none_found(self, tmp_path):
        from autodiag.purchase import compare, handoff, scorecard

        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
        for answer in (END, OTHER):
            make_patterns.apply(sc, scan(tmp_path, answer)[2])
        h = handoff.handoff_data(sc)
        assert h["unread"] == 1 and "couldn't fully read 1 check" in handoff.none_found({**h, "scanned": True})
        assert any(x.startswith("Re-check, passed only on the earlier scan") for x in h["also"])
        assert "passed on an earlier scan" in " ".join(compare.car("x", sc)["pending"])
        line = scorecard.kept_line(sc)
        assert "code list may be incomplete" in line and "adapter/read failure" not in line

    @pytest.mark.parametrize("status", ["pass", "warn", "fail"])
    @pytest.mark.parametrize("answers", [[ONE], [END, OTHER]])
    def test_a_result_set_by_hand_drops_the_mark(self, tmp_path, status, answers):
        from autodiag.purchase import scorecard

        sc = {"vehicle": {"make": "Chevrolet", "vin": "1GC"}, "checks": []}
        for answer in answers:
            make_patterns.apply(sc, scan(tmp_path, answer)[2])
        c, _ = scorecard.set_check(sc, "gm_abs_wheel_speed", status)
        assert c["status"] == status and "incomplete" not in c and "scan_note" not in c

    def test_complete_scan_replaces_it(self, tmp_path):
        c = self.card(tmp_path, [ONE, END], [END])
        assert c["status"] == "pass" and "scan_note" not in c


class TestTriage:
    def triage(self, tmp_path, answer, stored=()):
        from types import SimpleNamespace

        from autodiag.commands import triage

        rec = scan(tmp_path, answer)[2]
        rec["codes"] = {"stored": list(stored), "pending": [], "permanent": []}
        path = tmp_path / "scan_made_up.json"
        path.write_text(json.dumps(rec), encoding="utf-8")
        return triage._run(SimpleNamespace(scan=str(path), codes=None))

    def test_names_the_module_and_does_not_say_no_codes(self, tmp_path):
        res = self.triage(tmp_path, ONE)
        assert res.data["modules_incomplete"] == {"EBCM": ["C0265"]} and res.data["no_codes"] is None
        assert "EBCM's code list may be incomplete (it gave C0265, not triaged here)" in res.text
        assert "symptom only" not in res.text

    def test_with_engine_codes_too(self, tmp_path):
        res = self.triage(tmp_path, ONE, ["P0171"])
        assert "P0171" in res.text and "EBCM's code list may be incomplete" in res.text
        assert "No engine codes" not in res.text

    def test_a_full_list_changes_nothing(self, tmp_path):
        res = self.triage(tmp_path, END)
        assert res.data["modules_incomplete"] == {} and res.data["no_codes"] and res.data["no_codes"] in res.text
