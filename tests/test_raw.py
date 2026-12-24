"""`autodiag raw` with the key off, a searching adapter, or a silent adapter.

Ported from the old repo's `tests/test_obd_tool.py` RawKeyOff (#103). Changes: the command raises AdapterError
(exit 3) instead of the old exit codes, so `rc == KEY_OFF_EXIT` is error `key_off` and `rc == NO_ANSWER_EXIT` is
error `no_reply` (owner decision 2026-12-08); `send()` still names the stop "key off" / "no answer"; `--wait` is
parsed by argparse. Not ported: the car_checks gate parser checks (car_checks
is not part of the new tool).
"""

import argparse
import json

import pytest

import autodiag.commands.raw as raw
from autodiag.adapter import session
from autodiag.cli import main
from autodiag.contract import AdapterError, ExitCode, render_text


class FakeElm:
    """Adapter stand-in for `raw`: replies[cmd] is a list of successive replies (the last repeats)."""

    def __init__(self, replies, late=None, clock=None, cmd_s=1.0):
        self.replies, self.sent, self.closed = {k: list(v) for k, v in replies.items()}, [], False
        self.late = list(late or [])  # successive Elm.more() replies ([] = nothing more)
        self.clock, self.cmd_s = clock, cmd_s

    def cmd(self, c, wait=5.0):
        self.sent.append(c)
        if self.clock is not None:
            self.clock[0] += self.cmd_s
        seq = self.replies.get(c, [["OK"]])
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def more(self, wait=1.0):
        self.sent.append("<more>")
        return self.late.pop(0) if self.late else []

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


KEY_OFF = ["SEARCHING...", "UNABLE TO CONNECT"]


@pytest.fixture
def run_raw(data_home, monkeypatch, capsys):
    """Run `autodiag raw <args>` on a FakeElm. Returns (error code or None, text output, the fake, sleeps). A key-off
    or no-answer stop raises AdapterError; the text is then what was printed before it plus its cause and fix."""

    def run(args, replies, late=None, cmd_s=1.0):
        clock = [1000.0]  # fake monotonic clock: each request takes cmd_s, each sleep its seconds
        slept = []

        def sleep(s):
            slept.append(s)
            clock[0] += s

        e = FakeElm(replies, late, clock, cmd_s)
        monkeypatch.setattr(raw, "open_adapter", lambda *a, **k: e)
        monkeypatch.setattr(raw.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(raw.time, "sleep", sleep)
        parser = argparse.ArgumentParser()
        raw._add_arguments(parser)
        try:
            result = raw._run(parser.parse_args(args))
        except AdapterError as ex:
            assert ex.exit_code == ExitCode.ADAPTER
            return ex.error, capsys.readouterr().err + f"{ex.cause} {ex.fix}\n", e, slept
        return None, render_text(result) + "\n", e, slept

    return run


def test_key_off_one_message_rest_skipped_at_still_run(run_raw):
    stopped, out, e, _ = run_raw(
        ["ATRV", "010C", "0105", "ATI", "010D"],
        {"ATRV": [["12.4V"]], "010C": [KEY_OFF], "ATI": [["ELM327 v1.4b"]]},
    )
    assert stopped == raw.KEY_OFF_ERROR
    assert out.count("No ECU answered 010C") == 1
    assert out.count("UNABLE TO CONNECT") == 1  # only inside the one key-off line
    assert "Turn the key on" in out
    # 0105/010D never sent; protocol 2 tried once and automatic search put back; AT commands still run
    assert e.sent == ["ATRV", "010C", "ATSP2", "0100", "ATSP0", "ATI"]
    assert "ATRV: ['12.4V']" in out
    assert "ATI: ['ELM327 v1.4b']" in out
    assert "Not sent: 0105 010D." in out
    assert e.closed


def test_bus_init_error_is_key_off_no_data_is_not():
    assert session.key_off_reply(["BUS INIT: ...ERROR"])
    assert session.key_off_reply(KEY_OFF)
    assert not session.key_off_reply(["NO DATA"])
    assert not session.key_off_reply(["41 0C 0B B8"])


def test_key_on_batch_unchanged(run_raw):
    stopped, out, e, _ = run_raw(["010C", "0105"], {"010C": [["41 0C 0B B8"]], "0105": [["NO DATA"]]})
    assert stopped is None
    assert out == "010C: ['41 0C 0B B8']\n0105: ['NO DATA']\n"


def test_wait_until_key_on(run_raw):
    stopped, out, e, slept = run_raw(
        ["--wait", "10", "010C", "0105"], {"010C": [KEY_OFF, KEY_OFF, ["41 0C 00 00"]], "0105": [["41 05 3C"]]}
    )
    assert stopped is None
    assert slept == [raw.KEY_OFF_POLL_S] * 2
    assert "KEY OFF:" not in out
    assert "010C: ['41 0C 00 00']" in out
    assert "0105: ['41 05 3C']" in out


def test_wait_gives_up_on_a_wall_clock_deadline(data_home, monkeypatch):
    """Review: each re-ask takes up to 10 s with the key off, so --wait counts real time, not just sleeps."""
    clock, slept = [1000.0], []

    def sleep(s):
        slept.append(s)
        clock[0] += s

    e = FakeElm({"010C": [KEY_OFF]}, clock=clock, cmd_s=10.0)
    monkeypatch.setattr(raw.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(raw.time, "sleep", sleep)
    _, out, stopped, _ = raw.send(e, ["010C", "0105"], 60)
    assert stopped == raw.KEY_OFF
    assert sum("KEY OFF:" in line for line in out) == 1
    assert "0105" not in e.sent
    # 60 s at 12 s per (2 s sleep + 10 s ask): 1 first ask + 5 re-asks, not 30 re-asks (sleep sum = 60)
    assert e.sent.count("010C") <= 6
    assert sum(slept) < 60


def test_wait_short_deadline(run_raw):
    stopped, out, e, slept = run_raw(["--wait", "4", "010C"], {"010C": [KEY_OFF]})
    assert stopped == raw.KEY_OFF_ERROR
    assert sum(slept) <= 4
    assert out.count("No ECU answered 010C (adapter") == 1


def test_searching_only_reads_the_late_reply(run_raw):
    """Review: a reply that is only SEARCHING... (search outlasted the wait) is read on, so a late UNABLE TO
    CONNECT isn't lost and 0105 never goes to a busy adapter."""
    stopped, out, e, _ = run_raw(["010C", "0105"], {"010C": [["SEARCHING..."]]}, late=[["UNABLE TO CONNECT"]])
    assert stopped == raw.KEY_OFF_ERROR
    assert e.sent == ["010C", "<more>", "ATSP2", "0100", "ATSP0"]
    assert out.count("No ECU answered 010C (adapter") == 1
    assert "Not sent: 0105." in out


def test_searching_only_late_data_is_printed(run_raw):
    stopped, out, e, _ = run_raw(
        ["010C", "0105"], {"010C": [["SEARCHING..."]], "0105": [["41 05 7B"]]}, late=[["41 0C 00 00"]]
    )
    assert stopped is None
    assert "010C: ['SEARCHING...', '41 0C 00 00']" in out
    assert "0105: ['41 05 7B']" in out


def test_searching_with_nothing_late_asks_once_more_then_no_answer(run_raw):
    stopped, out, e, _ = run_raw(["010C", "0105"], {"010C": [["SEARCHING..."]]})
    assert stopped == raw.NO_ANSWER_ERROR
    assert e.sent == ["010C", "<more>", "010C"]  # one retry, then the checks
    assert "No ECU answered" not in out
    assert out.count("The adapter didn't answer 010C") == 1
    assert "0105" not in e.sent


def test_empty_reply_is_adapter_no_answer_not_key_off(run_raw):
    """Review 2: an adapter that sends nothing is not "key off" (all() over [] was True)."""
    assert not session.searching_only([])
    stopped, out, e, _ = run_raw(["010C", "0105"], {"010C": [[]]})
    assert stopped == raw.NO_ANSWER_ERROR
    assert e.sent == ["010C", "<more>", "010C"]
    assert "The adapter didn't answer 010C (no reply" in out
    assert "No ECU answered" not in out
    assert "Not sent: 0105." in out


@pytest.mark.parametrize("first", [["STOPPED"], ["SEARCHING...", "STOPPED"]])
def test_stopped_is_no_answer_not_data(first):
    e = FakeElm({"010C": [first, first]})
    replies, out, stopped, _ = raw.send(e, ["010C"], 0)
    assert stopped == raw.NO_ANSWER
    assert not any(line.startswith("010C: [") for line in out)
    assert e.sent == ["010C", "<more>", "010C"]


def test_stopped_then_the_retry_answers():
    e = FakeElm({"010C": [["STOPPED"], ["41 0C 00 00"]]})
    replies, out, stopped, _ = raw.send(e, ["010C"], 0)
    assert stopped is None
    assert "010C: ['41 0C 00 00']" in out


def test_wait_equals_form():
    parser = argparse.ArgumentParser()
    raw._add_arguments(parser)
    ns = parser.parse_args(["--wait=120", "010C"])
    assert (ns.commands, ns.wait) == (["010C"], 120.0)
    ns = parser.parse_args(["010C", "--wait", "30"])
    assert (ns.commands, ns.wait) == (["010C"], 30.0)
    with pytest.raises(SystemExit):
        parser.parse_args(["--wait=x", "010C"])


def test_negative_wait_is_usage_error(data_home, capsys):
    assert main(["raw", "--wait", "-1", "010C", "--json"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "bad_wait"


# ----------------------------------------------------------------------------- owner decision 2026-12-08
@pytest.mark.parametrize(
    "reply, error, fix_says",
    [(KEY_OFF, "key_off", "Turn the key on"), ([], "no_reply", "adapter is seated")],
)
def test_key_off_or_no_answer_is_an_adapter_error_with_a_fix(data_home, monkeypatch, capsys, reply, error, fix_says):
    """Key off or a silent car is exit 3 with {error, cause, fix}, not exit 0 with `stopped`."""
    e = FakeElm({"010C": [reply]})
    monkeypatch.setattr(raw, "open_adapter", lambda *a, **k: e)
    assert main(["raw", "ATRV", "010C", "0105", "--json"]) == ExitCode.ADAPTER
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == error
    assert "010C" in payload["cause"] and "0105" in payload["cause"]  # what failed and what was skipped
    assert fix_says in payload["fix"]
    assert "0105" not in e.sent and e.closed  # port released
