"""Audit A (2026-12-17): the session only trusts adapter state the adapter confirmed.

A-5 the strict fake adapter; A-3 the every-node header after a lost reply; A-7 open_adapter's setup replies;
A-11 a late reply after a timeout; A-4 the poll opener's known state and SIGTERM / SIGHUP as Ctrl-C.
Fakes only: no serial port is opened. The truck is the made-up GMT800.
"""

from __future__ import annotations

import copy
import os
import signal
import time

import pytest

from autodiag import cli, home
from autodiag.adapter import guard, session
from autodiag.adapter import link as ml
from autodiag.adapter.lock import PortLock
from autodiag.contract import AdapterError, GuardRefusal
from autodiag.makes import gm
from fake_adapter import FAKE_PORT, FakeSerial, install
from fake_car import FakeCar
from golden_cars import GMT800

GM = gm.PROFILE
FE = "ATSH 6C FE F1"


def truck():
    car = copy.deepcopy(GMT800)
    car["all_nodes"] = {"3F": {"10": "7F", "40": "7F"}}
    return car


def elm(fake):
    return session.Elm(fake, FAKE_PORT, 38400)


def read_all(fake, wait=0.5):
    buf, end = b"", time.time() + wait
    while time.time() < end and not buf.endswith(b">"):
        buf += fake.read(256)
    return buf.decode()


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(session, "DRAIN_WAIT", 0.05)
    monkeypatch.setattr(session, "SYNC_WAIT", 1.0)
    monkeypatch.setattr(session, "QUIET_WAIT", 0.05)


# ----------------------------------------------------------------------------------------------- A-5 the fake
class TestStrictFake:
    def test_unknown_adapter_command_is_question_mark(self):
        f = FakeSerial(strict=True)
        f.write(b"ATXYZ\r")
        assert "?" in read_all(f)
        f.write(b"0902\r")
        assert "NO DATA" in read_all(f)

    def test_loose_fake_still_says_ok(self):
        f = FakeSerial()
        f.write(b"ATXYZ\r")
        assert "OK" in read_all(f)

    def test_keeps_the_header(self):
        f = FakeSerial(strict=True)
        f.write(b"ATSH 6C 10 F1\r")
        assert f.header == "6C10F1"
        f.write(b"ATWS\r")
        assert f.header is None and "ELM327" in read_all(f)

    def test_silent_takes_the_command_but_sends_nothing(self):
        f = FakeSerial(strict=True, silent={FE})
        f.write(f"{FE}\r".encode())
        assert f.header == "6CFEF1" and read_all(f, 0.05) == ""

    def test_late_reply_arrives_later(self):
        f = FakeSerial(late={"0100": 0.2})
        f.write(b"0100\r")
        assert read_all(f, 0.02) == ""
        assert "41 00" in read_all(f)

    def test_a_write_stops_a_busy_reply(self):
        f = FakeSerial(strict=True, late={"0100": 5})
        f.write(b"0100\r")
        f.write(b"ATRV\r")  # the A stops 0100 and is dropped: the adapter gets TRV
        out = read_all(f)
        assert out.startswith("STOPPED") and "41 00" not in out
        assert f.written == ["0100", "TRV"]


# ----------------------------------------------------------------------------------------------- A-3 header
class TestEveryNodeHeader:
    def test_lost_ok_on_every_node_header_refuses_generic_reads(self, quick):
        fake = FakeSerial(strict=True, silent={FE})
        e = elm(fake)
        assert e.link_cmd(FE, GM, probe=True, wait=0.05) == []
        assert e.header is None and e.maybe_every_node
        with pytest.raises(guard.Refused, match="every Class 2 node"):
            e.cmd("0100")
        assert "0100" not in fake.written

    def test_unconfirmed_warm_start_keeps_refusing(self, quick):
        fake = FakeSerial(strict=True, silent={FE, "ATWS"})
        e = elm(fake)
        e.link_cmd(FE, GM, probe=True, wait=0.05)
        e.cmd("ATWS", wait=0.05)
        with pytest.raises(guard.Refused):
            e.cmd("0100")
        assert "0100" not in fake.written

    def test_confirmed_warm_start_clears_it(self, quick):
        e = elm(FakeSerial(strict=True, silent={FE}))
        e.link_cmd(FE, GM, probe=True, wait=0.05)
        assert e.cmd("ATWS") == ["ELM327 v1.4b"]
        assert not e.maybe_every_node and e.header is None
        assert e.cmd("0100") == ["41 00 BE 3F A8 13"]

    def test_confirmed_module_header_clears_it(self, quick):
        e = elm(FakeSerial(strict=True, silent={FE}))
        e.link_cmd(FE, GM, probe=True, wait=0.05)
        e.link_cmd(f"ATSH {guard.CLASS2_DEFAULT_HEADER}", GM)
        assert e.header == "686AF1" and not e.maybe_every_node

    def test_refused_reset_does_not_clear_it(self):
        fake = FakeSerial(replies={"ATI": ["ELM327 v1.4b"], "ATD": ["?"]}, strict=True)
        e = elm(fake)
        e.link_cmd(FE, GM, probe=True)
        e.cmd("ATD")
        assert e.header == "6CFEF1"
        with pytest.raises(guard.Refused):
            e.cmd("0100")

    def test_clear_refused_while_header_unknown(self, quick):
        e = elm(FakeSerial(strict=True, silent={FE}))
        e.link_cmd(FE, GM, probe=True, wait=0.05)
        with pytest.raises(GuardRefusal) as cm:
            e._clear_header_check()
        assert cm.value.error == "clear_header_set"

    def test_probe_with_lost_ok_and_failed_restore_warm_starts(self, quick):
        class Car(FakeCar):
            def answer(self, c):  # restore's default header refused, as in the 194aab6 QA test
                if guard.normalize(c) == guard.normalize(f"ATSH {guard.CLASS2_DEFAULT_HEADER}"):
                    return ["?"]
                return super().answer(c)

        fake = Car(dict(GMT800), GM)
        fake.silent = {FE}
        e = elm(fake)
        link = ml.ModuleLink(e, GM, wait=0.05)
        with pytest.raises(ml.LinkError), link:
            link.probe("FE", "3F")
        assert fake.written[-1] == "ATWS"
        assert not link.restored and not e.maybe_every_node and e.header is None
        assert any("warm-started" in p for p in link.restore_problems)

    def test_silent_warm_start_in_restore_is_reported(self, quick):
        fake = FakeCar(truck(), GM)
        e = elm(fake)
        with ml.ModuleLink(e, GM) as link:
            assert link.probe("FE", "3F").status == "ok"
            fake.silent = {"ATSH 68 6A F1", "ATWS"}
        assert fake.written[-1] == "ATWS"
        assert e.maybe_every_node and not link.restored
        assert any("not confirmed" in p and "replug" in p for p in link.restore_problems)
        with pytest.raises(guard.Refused):
            e.cmd("0100")


# ----------------------------------------------------------------------------------------------- A-11 late reply
class TestLateReply:
    def test_late_reply_is_drained_before_the_next_command(self, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 1.0)
        e = elm(FakeSerial(late={"0100": 0.2}))
        assert e.cmd("0100", wait=0.01) == []
        assert e.cmd("ATRV") == ["12.4V"]
        assert e.trusted

    def test_reply_later_than_the_drain_is_skipped_with_ati(self, quick):
        fake = FakeSerial(late={"0100": 0.3})
        e = elm(fake)
        e.cmd("0100", wait=0.01)
        assert e.cmd("ATRV") == ["12.4V"]
        assert fake.written == ["0100", "ATI", "ATRV"]

    def test_late_ok_is_not_taken_as_a_reset(self, quick):
        fake = FakeSerial(replies={"ATI": ["ELM327 v1.4b"], "ATD": ["?"]}, strict=True, late={FE: 0.3})
        e = elm(fake)
        e.link_cmd(FE, GM, probe=True, wait=0.01)  # its OK comes late
        e.cmd("ATD")  # refused by the adapter: the late OK must not count for it
        assert e.maybe_every_node
        with pytest.raises(guard.Refused):
            e.cmd("0100")

    def test_adapter_that_never_settles_is_not_trusted(self, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 0.01)
        monkeypatch.setattr(session, "SYNC_WAIT", 0.01)
        fake = FakeSerial(strict=True, silent={FE, "ATI", "ATWS"})
        e = elm(fake)
        e.link_cmd(FE, GM, probe=True, wait=0.01)
        e.cmd("ATWS", wait=0.01)
        assert not e.trusted and e.maybe_every_node


# ----------------------------------------------------------------------------------------------- A-7 setup
class TestSetupChecked:
    @pytest.mark.parametrize("step", ["ATE0", "ATH0", "ATSP0"])
    def test_refused_step_is_an_error_naming_it(self, step, data_home, monkeypatch):
        opened = install(monkeypatch, replies={"ATI": ["ELM327 v1.4b"], step: ["?"]}, strict=True)
        lock = home.adapter_lock_path(data_home)
        with pytest.raises(AdapterError) as cm:
            session.open_adapter(FAKE_PORT, lock)
        assert cm.value.error == "adapter_setup_failed" and step in cm.value.cause and cm.value.fix
        assert opened[-1].closed
        PortLock(lock).acquire().release()

    def test_reset_without_banner_is_an_error(self, data_home, monkeypatch):
        install(monkeypatch, replies={"ATI": ["ELM327 v1.4b"], "ATZ": ["OK"]}, strict=True)
        with pytest.raises(AdapterError) as cm:
            session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home))
        assert "ATZ" in cm.value.cause and "banner" in cm.value.cause

    def test_silent_step_is_an_error(self, data_home, monkeypatch, quick):
        install(monkeypatch, strict=True, silent={"ATL0"})
        monkeypatch.setattr(session.Elm, "cmd", _short_waits(session.Elm.cmd))
        with pytest.raises(AdapterError) as cm:
            session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home))
        assert "ATL0" in cm.value.cause and "no reply" in cm.value.cause

    def test_good_adapter_opens(self, data_home, monkeypatch):
        opened = install(monkeypatch, strict=True)
        with session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home)):
            pass
        assert opened[-1].written == ["ATI", *session.INIT_CMDS]


def _short_waits(cmd):
    def short(self, c, wait=5.0):
        return cmd(self, c, wait=min(wait, 0.05))

    return short


# ----------------------------------------------------------------------------------------------- A-4 poll + signals
class TestPollKnownState:
    def test_poll_resets_and_keeps_the_protocol(self, data_home, monkeypatch):
        replies = {"ATI": ["ELM327 v1.4b"], "ATDPN": ["A6"], "ATRV": ["12.4V"]}
        opened = install(monkeypatch, replies=replies, strict=True)
        e = session.open_for_poll(FAKE_PORT, home.adapter_lock_path(data_home))
        assert e is not None
        e.close()
        assert opened[-1].written == ["ATI", "ATDPN", "ATD", "ATE0", "ATL0", "ATS1", "ATH0", "ATTPA6"]

    def test_poll_after_a_killed_probe_clears_the_every_node_header(self, data_home, monkeypatch):
        fake = FakeSerial(replies={"ATI": ["ELM327 v1.4b"], "ATDPN": ["2"]}, strict=True)
        fake.header = "6CFEF1"  # left by a probe killed mid roll-call
        monkeypatch.setattr(session, "open_serial", lambda port, baud: fake)
        monkeypatch.setattr(session, "find_ports", lambda setting: [FAKE_PORT])
        e = session.open_for_poll(FAKE_PORT, home.adapter_lock_path(data_home))
        assert fake.written == ["ATI", "ATDPN", "ATD", "ATE0", "ATL0", "ATS1", "ATH0", "ATTP2"]
        assert fake.header is None and not e.maybe_every_node
        e.close()

    def test_unclear_protocol_sends_no_attp(self, data_home, monkeypatch, quick):
        opened = install(monkeypatch, strict=True, silent={"ATDPN"})
        session.open_for_poll(FAKE_PORT, home.adapter_lock_path(data_home)).close()
        assert not any(w.startswith("ATTP") for w in opened[-1].written)

    def test_no_protocol_yet_sends_no_attp(self, data_home, monkeypatch):
        opened = install(monkeypatch, replies={"ATI": ["ELM327 v1.4b"], "ATDPN": ["A0"]}, strict=True)
        session.open_for_poll(FAKE_PORT, home.adapter_lock_path(data_home)).close()
        assert not any(w.startswith("ATTP") for w in opened[-1].written)

    def test_unconfirmed_reset_means_no_poll(self, data_home, monkeypatch):
        lock = home.adapter_lock_path(data_home)
        opened = install(monkeypatch, replies={"ATI": ["ELM327 v1.4b"], "ATD": ["?"]}, strict=True)
        with pytest.raises(AdapterError) as cm:
            session.open_for_poll(FAKE_PORT, lock)
        assert cm.value.error == "adapter_setup_failed" and "ATD" in cm.value.cause
        assert opened[-1].closed and "0100" not in opened[-1].written
        PortLock(lock).acquire().release()


class TestStopSignals:
    @pytest.mark.parametrize("name", ["SIGTERM", "SIGHUP"])
    def test_signal_raises_like_ctrl_c_and_handler_comes_back(self, name):
        sig = getattr(signal, name)
        before = signal.getsignal(sig)
        with pytest.raises(KeyboardInterrupt), cli.stop_signals_as_ctrl_c():
            os.kill(os.getpid(), sig)
            time.sleep(1)
        assert signal.getsignal(sig) == before

    def test_sigterm_mid_link_restores_the_adapter(self):
        fake = FakeCar(truck(), GM)
        e = elm(fake)
        with pytest.raises(KeyboardInterrupt), cli.stop_signals_as_ctrl_c(), ml.ModuleLink(e, GM) as link:
            link.request("PCM", "22 1940 01")
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
        assert link.restored and fake.written[-4:] == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]

    def test_main_reports_the_signal(self, monkeypatch, capsys):
        def run(command, ns):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)

        monkeypatch.setattr(cli, "_run", run)
        assert cli.main(["ports"]) == cli.INTERRUPTED
        assert "Stopped (SIGTERM)" in capsys.readouterr().err


# ----------------------------------------------------------------------------------------------- review round 1
class TestReviewRound1:
    def test_nothing_is_sent_to_an_adapter_that_never_settles(self, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 0.01)
        monkeypatch.setattr(session, "SYNC_WAIT", 0.01)
        fake = FakeSerial(silent={"0100", "ATI"})
        e = elm(fake)
        e.cmd("0100", wait=0.01)
        assert e.cmd("010C") == [] and not e.trusted
        assert "010C" not in fake.written

    def test_module_and_probe_reads_refused_while_header_may_be_every_node(self, quick):
        fake = FakeSerial(strict=True, silent={FE})
        e = elm(fake)
        e.link_cmd("ATSH 6C 10 F1", GM)
        assert e.header == "6C10F1"
        e.link_cmd(FE, GM, probe=True, wait=0.05)
        with pytest.raises(guard.Refused, match="every Class 2 node"):
            e.probe_request(GM, "10", "3C 04")
        with pytest.raises(guard.Refused, match="every Class 2 node"):
            e.link_request(GM, "CLASS2", "10", "22 194001")
        assert not [w for w in fake.written if not w.startswith("AT")]

    def test_reset_turns_echo_on_and_replies_still_parse(self):
        e = elm(FakeSerial(strict=True))
        assert e.cmd("ATZ") == ["ELM327 v1.4b"] and e.cmd("ATE0") == ["OK"] and e.cmd("ATRV") == ["12.4V"]

    def test_ignored_sighup_stays_ignored(self):
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            with cli.stop_signals_as_ctrl_c():
                assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
                assert signal.getsignal(signal.SIGTERM) is cli._stop
        finally:
            signal.signal(signal.SIGHUP, before)

    def test_silent_baud_costs_no_resync(self, data_home, monkeypatch, quick):
        opened = []

        def fake_open(port, baud):
            opened.append(FakeSerial(strict=True, silent={"ATI"} if not opened else ()))
            return opened[-1]

        monkeypatch.setattr(session, "open_serial", fake_open)
        monkeypatch.setattr(session, "WAKE_S", 0)
        monkeypatch.setattr(session.Elm, "cmd", _short_waits(session.Elm.cmd))
        with session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home)):
            pass
        assert opened[0].written == ["ATI", "ATI"]  # the two wake tries, no ATI resync between them

    def test_go_passes_a_stop_signal_to_its_step(self, monkeypatch, tmp_path):
        from autodiag.commands import go
        from autodiag.contract import StopSignal

        class Child:
            sent = []
            calls = 0

            def __init__(self, *a, **k):
                pass

            def wait(self):
                Child.calls += 1
                if Child.calls == 1:
                    raise StopSignal("SIGTERM", signal.SIGTERM)
                return 143

            def send_signal(self, sig):
                Child.sent.append(sig)

        monkeypatch.setattr(go.subprocess, "Popen", Child)
        with pytest.raises(StopSignal):
            go.run_command(["scan"], tmp_path)
        assert Child.sent == [signal.SIGTERM]


# ----------------------------------------------------------------------------------------------- review round 2
class TestReviewRound2:
    def test_second_sighup_does_not_cut_the_restore_short(self):
        fake = FakeCar(truck(), GM)
        e = elm(fake)
        sent = []

        def write(data, _w=fake.write):
            if data.startswith(b"ATAR"):  # the restore's first step: the terminal's second SIGHUP lands here
                os.kill(os.getpid(), signal.SIGHUP)
            sent.append(data)
            return _w(data)

        fake.write = write
        with pytest.raises(KeyboardInterrupt), cli.stop_signals_as_ctrl_c(), ml.ModuleLink(e, GM) as link:
            link.request("PCM", "22 1940 01")
            os.kill(os.getpid(), signal.SIGHUP)
            time.sleep(1)
        assert link.restored and fake.written[-4:] == ["ATAR", "ATNL", "ATSH 68 6A F1", "ATH0"]

    def test_sync_stops_a_busy_adapter_before_ati(self, quick):
        fake = FakeSerial(late={"04": 5})  # a busy request that would answer much later
        e = elm(fake)
        e._settled = False  # as after 04 timed out
        fake.write(b"04\r")
        assert e.cmd("ATRV") == ["12.4V"]
        assert fake.written == ["04", "ATI", "ATRV"]  # 04 never repeated: no bare CR reached the busy adapter

    def test_wait_for_adapter_waits_out_a_failed_setup(self, monkeypatch, capsys):
        calls = []

        def opener():
            calls.append(1)
            if len(calls) == 1:
                raise AdapterError("adapter_setup_failed", "ATZ: no banner", "replug")
            return "adapter"

        assert session.wait_for_adapter(FAKE_PORT, None, limit=5, poll=0, opener=opener) == "adapter"
        assert "setup" in capsys.readouterr().out


# ----------------------------------------------------------------------------------------------- review round 3
class TestReviewRound3:
    def test_interrupt_mid_read_leaves_the_session_unsettled(self, quick):
        fake = FakeSerial(late={"0100": 0.2})
        e = elm(fake)
        real_read = fake.read

        def interrupted(n):
            raise KeyboardInterrupt

        fake.read = interrupted
        with pytest.raises(KeyboardInterrupt):
            e.cmd("0100")
        fake.read = real_read
        assert not e.trusted
        assert e.cmd("ATRV") == ["12.4V"] and e.trusted  # resynced first, not 0100's late reply

    def test_a_late_banner_from_a_slow_ati_is_not_the_next_reply(self, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 0.05)
        monkeypatch.setattr(session, "SYNC_WAIT", 0.05)
        fake = FakeSerial(late={"0100": 0.3, "ATI": 0.08})
        e = elm(fake)
        e.cmd("0100", wait=0.01)
        r = e.cmd("ATRV", wait=1)
        assert r == ["12.4V"] or (r == [] and not e.trusted)  # never ATI's banner read as ATRV's answer

    def test_bytes_after_the_banner_mean_not_settled(self, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 0.01)
        monkeypatch.setattr(session, "SYNC_WAIT", 0.5)
        monkeypatch.setattr(session, "QUIET_WAIT", 0.3)

        class InFlight:  # a reply still in transit (Bluetooth lag) arrives just after ATI's banner
            def __init__(self):
                self.written, self.due = [], []

            def reset_input_buffer(self):
                pass

            def write(self, data):
                self.written.append(data)
                if data == b"ATI\r":
                    now = time.time()
                    self.due = [(now, b"ELM327 v1.4b\r\r>"), (now + 0.1, b"41 00 BE 3F A8 13\r\r>")]
                return len(data)

            def read(self, n):
                if self.due and self.due[0][0] <= time.time():
                    return self.due.pop(0)[1]
                return b""

        fake = InFlight()
        e = elm(fake)
        e._settled = False
        assert e.cmd("ATRV") == [] and not e.trusted
        assert b"ATRV\r" not in fake.written

    def test_wake_retry_throws_away_a_slow_first_banner(self, data_home, monkeypatch):
        monkeypatch.setattr(session, "DRAIN_WAIT", 1.0)

        class SlowFirstAti(FakeSerial):
            def write(self, data):
                n = super().write(data)
                self.late = {}  # only the first ATI is slow
                return n

        opened = []

        def fake_open(port, baud):
            opened.append(SlowFirstAti(strict=True, late={"ATI": 0.3}))
            return opened[-1]

        monkeypatch.setattr(session, "open_serial", fake_open)
        monkeypatch.setattr(session, "WAKE_S", 0)
        monkeypatch.setattr(session.Elm, "cmd", _short_waits(session.Elm.cmd))
        with session.open_adapter(FAKE_PORT, home.adapter_lock_path(data_home)):
            pass
        assert opened[-1].written[-len(session.INIT_CMDS) :] == list(session.INIT_CMDS)
