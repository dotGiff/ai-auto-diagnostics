"""Arrow-key menus (autodiag.menus) and `autodiag go` using them. The menu tests run in a child process on a real
pseudo-terminal: keys go in as bytes, and what comes out is played onto a small screen. Every command is stubbed."""

import builtins
import contextlib
import importlib
import io
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from autodiag import menus, term
from autodiag.menus import Option

pty = pytest.importorskip("pty")
fcntl = pytest.importorskip("fcntl")
termios = pytest.importorskip("termios")

REPO = Path(__file__).resolve().parent.parent
UP, DOWN, ENTER, ESC = b"\x1b[A", b"\x1b[B", b"\r", b"\x1b"
WAIT_S = 20.0  # only a hang takes this long

# The child: take the pseudo-terminal as its own (so Ctrl-C signals it), then run the body.
CHILD = """
import atexit, fcntl, json, os, signal, sys, termios
signal.signal(signal.SIGINT, signal.default_int_handler)  # ignored when the tests run as a shell's background job
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
def mode():
    now = termios.tcgetattr(0)
    now[3] &= ~termios.PENDIN
    return now
before = mode()
atexit.register(lambda: print("TERMINAL", "AS BEFORE" if mode() == before else "CHANGED", flush=True))
from autodiag import menus, term
from autodiag.menus import Option
"""

PICK = """
term.start(True)
OPTIONS = [Option(str(i), f"Item {i}") for i in range(1, int(sys.argv[1]) + 1)] + [Option("q", "Quit")]
EARLY = "late-enter" not in sys.argv
"""

GO = """
from pathlib import Path
from autodiag import runbooks
from autodiag.commands import go
log = Path(sys.argv[1])
codes = json.loads(os.environ.get("CODES", "{}"))
def run(argv, home):
    with log.open("a") as f:
        f.write(json.dumps(argv) + "\\n")
    left = codes.get(argv[0], [])
    code = left.pop(0) if left else 0
    if code == "ctrl-c":
        raise KeyboardInterrupt
    return code
go.run_command = run
go.launch_agent = lambda argv, cwd: print("AGENT OPENED") or 0
go.shutil.which = lambda name: "/usr/bin/" + name
if os.environ.get("BOOK"):
    rb, real = runbooks.parse(os.environ["BOOK"], "t"), runbooks.load
    runbooks.load = lambda name: rb if name == "t" else real(name)
from autodiag.cli import main
code = main(sys.argv[2:])
print("EXIT", int(code))
"""


class Screen:
    """Enough of a terminal to see what a person sees: text, line breaks, cursor up, clear to the end, wrapping."""

    def __init__(self, cols: int) -> None:
        self.cols, self.rows, self.y, self.x = cols, [[]], 0, 0

    def play(self, text: str) -> list[str]:
        for part in re.findall(r"\x1b\[[0-9;?]*[@-~]|\x1b.|[^\x1b]", text, re.S):
            if part == "\r":
                self.x = 0
            elif part == "\n":
                self.y += 1
            elif m := re.fullmatch(r"\x1b\[(\d*)A", part):
                self.y = max(self.y - int(m[1] or 1), 0)
            elif part == "\x1b[J":
                self.rows[self.y] = self.rows[self.y][: self.x]
                del self.rows[self.y + 1 :]
            elif not part.startswith("\x1b"):
                if self.x == self.cols:
                    self.y, self.x = self.y + 1, 0
                self._line()
                self.rows[self.y] += [" "] * (self.x + 1 - len(self.rows[self.y]))
                self.rows[self.y][self.x] = part
                self.x += 1
            self._line()
        return ["".join(r).rstrip() for r in self.rows]

    def _line(self) -> None:
        while len(self.rows) <= self.y:
            self.rows.append([])


class Terminal:
    """A child process on a pseudo-terminal."""

    def __init__(self, body: str, *argv: str, size=(100, 30), env=None, stdin=None, stdout=None) -> None:
        self.cols = size[0]
        self.master, self.slave = pty.openpty()
        self.resize(*size)
        self.before = self.mode()
        full = {k: v for k, v in os.environ.items() if k not in ("NO_COLOR", "FORCE_COLOR", "COLUMNS", "LINES")}
        full |= {"TERM": "xterm-256color", "AUTODIAG_VOICE": "0", "PYTHONPATH": str(REPO / "src"), **(env or {})}
        self.proc = subprocess.Popen(
            [sys.executable, "-c", (CHILD if stdin is None else "import json, os, sys\n") + body, *argv],
            stdin=self.slave if stdin is None else stdin,
            stdout=self.slave if stdout is None else stdout,
            stderr=self.slave,
            env=full,
            start_new_session=True,
        )
        self.out, self.seen = "", 0

    def resize(self, cols: int, rows: int) -> None:
        import struct

        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self, wait: float) -> bool:
        if not select.select([self.master], [], [], wait)[0]:
            return False
        try:
            data = os.read(self.master, 65536)
        except OSError:  # Linux: the child is gone
            return False
        self.out += data.decode(errors="replace")
        return bool(data)  # none: the child is gone (macOS)

    def until(self, text: str) -> None:
        """Wait until `text` appears, whatever its colours, in output not yet waited for."""
        end = time.monotonic() + WAIT_S
        colours = r"(?:\x1b\[[0-9;]*m)*"
        wanted = re.compile(colours.join(map(re.escape, text)))
        while not (found := wanted.search(self.out, self.seen)):
            assert time.monotonic() < end, f"no {text!r} in {self.out[self.seen :]!r}"
            self._read(0.05)
        self.seen = found.end()

    def settle(self, quiet: float = 0.4) -> None:
        while self._read(quiet):
            pass
        self.seen = len(self.out)

    def send(self, *keys: bytes, gap: float = 0) -> None:
        for key in keys:
            os.write(self.master, key)
            time.sleep(gap)

    def press(self, *keys: bytes) -> None:
        self.send(*keys)
        self.settle()

    def screen(self) -> list[str]:
        return Screen(self.cols).play(self.out)

    def highlighted(self) -> str:
        return next((ln[4:] for ln in reversed(self.screen()) if ln.startswith("  > ")), "")

    def mode(self) -> list:
        """The terminal's settings, without PENDIN: macOS sets it itself on the way back to line input and clears it
        at the next read."""
        now = termios.tcgetattr(self.slave)
        now[3] &= ~termios.PENDIN
        return now

    def end(self) -> int:
        """Wait for the child to exit. macOS takes the terminal away with it, so the child itself says at the end
        whether the terminal's settings are what they were."""
        end = time.monotonic() + WAIT_S
        while self.proc.poll() is None:
            assert time.monotonic() < end, f"still running: {self.out!r}"
            self._read(0.05)
        while self._read(0.1):
            pass
        assert "TERMINAL CHANGED" not in self.out
        return self.proc.returncode

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        os.close(self.master)  # first: macOS holds an exiting process until its output is read or can't be
        os.close(self.slave)
        self.proc.wait()


@pytest.fixture
def terminal():
    made = []

    def start(*args, **kw) -> Terminal:
        made.append(Terminal(*args, **kw))
        return made[-1]

    yield start
    for t in made:
        t.close()


SHOW = PICK + "\nprint('GOT', repr(menus.pick(OPTIONS, 0, early_enter=EARLY)))\n"


@pytest.fixture
def menu(terminal):
    def start(n: int = 3, body: str = SHOW, **kw) -> Terminal:
        t = terminal(body, str(n), **kw)
        t.until(menus.HINT[:10])
        t.settle()
        return t

    return start


# ---- keys and answers ----


@pytest.mark.parametrize(
    "keys, got",
    [
        ([ENTER], "1"),
        ([DOWN, ENTER], "2"),
        ([b"\x1bOB", b"\x1bOB", b"\x1bOA", ENTER], "2"),  # the other arrow encoding
        ([UP, ENTER], "q"),  # wraps
        ([b"\x1b[1;5B", ENTER], "2"),  # Ctrl-Down
        ([b"\x1bO5B", ENTER], "2"),  # the same, as some older terminals send it
        ([b"\x1b[C", b"\x1b[3~", b"\x1b[H", ENTER], "1"),  # other keys do nothing and print nothing
        ([b"3", ENTER], "3"),
        ([b"Q", ENTER], "Q"),  # returned as typed; the caller lowers it, as it always has
        ([b"12", b"\x7f", ENTER], "1"),
        ([b"99", ENTER], "99"),  # no such option: the caller says so
        ([b"9", b"\x15", DOWN, ENTER], "2"),  # Ctrl-U clears
        ([b"two words", b"\x17", ENTER], "two "),
        ([b"3", DOWN, ENTER], "q"),  # an arrow goes on from the typed option
        ([DOWN, b" ", ENTER], "2"),  # a space or Tab alone is nothing typed: the highlighted option stands
        ([DOWN, b"\t", b" ", DOWN, ENTER], "3"),
        (["dark\u00a0red\u3000x".encode(), ENTER], "dark\u00a0red\u3000x"),
        ([ESC, ENTER], "1"),  # the Esc key alone does nothing
        ([ESC, b"2", ENTER], "2"),
        ([b"\x1b[[A", b"\x1b[[B", ENTER], "1"),  # F1 and F2 on a Linux text console
        (["caf\u00e9".encode(), ENTER], "caf\u00e9"),
        ([b"\n"], "1"),
    ],
)
def test_keys(menu, keys, got):
    t = menu()
    t.send(*keys)
    t.until(f"GOT {got!r}")
    assert t.end() == 0


def test_an_escape_sequence_arriving_in_pieces_is_one_arrow(menu):
    t = menu()
    t.send(b"\x1b", b"[", b"B", ENTER, gap=0.3)
    t.until("GOT '2'")


@pytest.mark.parametrize(
    "burst, shown",
    [
        (UP + b"\x1b[C", "q. Quit"),
        (DOWN + ESC, "2. Item 2"),
        (b"3\x0c", "3. Item 3"),
        (b"\x1b[200~3\x1b[201~", "3. Item 3"),  # pasted
    ],
)
def test_the_highlight_is_always_what_enter_gives(menu, burst, shown):
    """Keys that arrive together, the last of them one that does nothing."""
    t = menu()
    t.press(burst)
    assert t.highlighted() == shown
    t.send(ENTER)
    t.until(f"GOT {shown[0]!r}")


def test_a_multi_digit_number_is_typed_whole(menu):
    t = menu(12)
    t.press(b"1")
    assert t.highlighted() == "1. Item 1"
    t.press(b"2")
    assert t.highlighted() == "12. Item 12"
    t.send(ENTER)
    t.until("GOT '12'")


def test_the_picked_line_replaces_the_menu(menu):
    t = menu()
    assert t.screen()[-5:] == ["  > 1. Item 1", "    2. Item 2", "    3. Item 3", "    q. Quit", menus.HINT.rstrip()]
    t.press(DOWN, DOWN)
    assert t.highlighted() == "3. Item 3"
    t.send(ENTER)
    t.end()
    assert [ln for ln in t.screen() if ln] == ["  > 3. Item 3", "GOT '3'", "TERMINAL AS BEFORE"]


def test_an_enter_left_over_from_before_the_menu_is_dropped_where_enter_was_no_answer(terminal):
    body = PICK + "\nprint('READY', flush=True); sys.stdin.fileno(); import time; time.sleep(1)\n" + SHOW[len(PICK) :]
    for argv, got in (["3", "late-enter"], None), (["3"], "1"):
        t = terminal(body, *argv)
        t.until("READY")
        t.send(b"\n")
        if got is None:
            t.until(menus.HINT[:10])
            t.settle()
            assert "GOT" not in t.out
            t.send(DOWN, ENTER)
            got = "2"
        t.until(f"GOT {got!r}")


# ---- the window ----


def test_a_menu_longer_than_the_window_scrolls(menu):
    t = menu(30, size=(60, 10))
    assert "    (24 more below)" in t.screen()
    for _ in range(14):
        t.send(DOWN)
        t.settle(0.05)
    assert t.highlighted() == "15. Item 15"
    screen = t.screen()
    assert len(screen) <= 10 and any("more above" in ln for ln in screen) and any("more below" in ln for ln in screen)
    t.press(b"28")
    assert t.highlighted() == "28. Item 28"
    t.send(ENTER)
    t.until("GOT '28'")


def test_a_narrow_window_wraps_long_options_and_redraws_cleanly(menu):
    body = PICK + "\nOPTIONS[1] = Option('2', 'a long line ' * 5)\nprint('GOT', menus.pick(OPTIONS))\n"
    t = menu(3, body=body, size=(24, 20))
    for key in (DOWN, DOWN, UP, UP, DOWN):
        t.press(key)
    screen = t.screen()
    assert max(map(len, screen)) < 24
    assert sum("1. Item 1" in ln for ln in screen) == 1 and sum("2. a long" in ln for ln in screen) == 1
    t.send(ENTER)
    t.until("GOT 2")


def test_a_resized_window_redraws(menu):
    t = menu(30, size=(60, 40))
    assert "more below" not in t.out
    t.resize(60, 10)
    t.until("more below")


# ---- the terminal is put back ----


ENDINGS = """
try:
    print("GOT", menus.pick(OPTIONS))
except BaseException as ex:
    print("RAISED", type(ex).__name__)
import time
print("DONE", flush=True)
time.sleep(30)
"""


@pytest.mark.parametrize(
    "keys, said",
    [(ENTER, "GOT 1"), (b"\x03", "RAISED KeyboardInterrupt"), (b"\x04", "RAISED EOFError")],
)
def test_settings_come_back_after_enter_ctrl_c_and_ctrl_d(menu, keys, said):
    t = menu(body=PICK + ENDINGS)
    assert t.mode() != t.before
    t.send(keys)
    t.until(said)
    t.until("DONE")
    assert t.mode() == t.before


def test_ctrl_d_after_typed_text_does_not_end_it(menu):
    t = menu()
    t.press(b"2", b"\x04")
    t.send(ENTER)
    t.until("GOT '2'")


def test_settings_come_back_after_an_error(menu):
    broken = "\nreal = menus._Menu.move\ndef move(*a): raise RuntimeError\nmenus._Menu.move = move\n"
    t = menu(body=PICK + broken + ENDINGS)
    t.send(DOWN)
    t.until("RAISED RuntimeError")
    t.until("DONE")
    assert t.mode() == t.before


def test_a_terminal_that_goes_away_is_the_end_of_input(menu):
    gone = "\nreal = os.read\ndef read(fd, n):\n    real(fd, n)\n    raise OSError(5, 'gone')\nmenus.os.read = read\n"
    t = menu(body=PICK + gone + ENDINGS)
    t.send(DOWN)
    t.until("RAISED EOFError")


def test_settings_come_back_and_the_menu_returns_after_ctrl_z(menu):
    t = menu()
    raw = t.mode()
    # Stopped as Ctrl-Z would, with the shell putting its own settings on meanwhile.
    os.kill(t.proc.pid, signal.SIGSTOP)
    termios.tcsetattr(t.slave, termios.TCSANOW, t.before)
    os.kill(t.proc.pid, signal.SIGCONT)
    t.until(menus.HINT[:10])
    assert t.mode() == raw
    t.send(DOWN, ENTER)
    t.until("GOT '2'")
    t.end()
    assert "TERMINAL AS BEFORE" in t.out


def test_settings_come_back_after_ctrl_backslash(menu):
    # The menu's process ends by the signal, as at a typed prompt; its parent (a script, say) keeps the terminal.
    body = PICK + "\nif os.fork():\n    signal.signal(signal.SIGQUIT, signal.SIG_IGN)\n    status = os.wait()[1]\n"
    body += "    print('ENDED BY', os.WTERMSIG(status), flush=True)\nelse:\n    menus.pick(OPTIONS)\n"
    t = menu(body=body)
    assert t.mode() != t.before
    t.send(b"\x1c")
    t.until(f"ENDED BY {int(signal.SIGQUIT)}")
    t.end()
    assert "TERMINAL AS BEFORE" in t.out


# ---- when it can't be used ----


def test_without_termios_the_module_imports_and_is_not_usable(monkeypatch):
    real = builtins.__import__

    def no_termios(name, *a, **kw):
        if name == "termios":
            raise ImportError(name)
        return real(name, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(builtins, "__import__", no_termios)
        importlib.reload(menus)
        m.setattr(term, "active", lambda: True)
        assert menus.termios is None and not menus.usable()
    importlib.reload(menus)


@pytest.mark.parametrize("name", ["", "dumb", "unknown"])
def test_a_terminal_that_cannot_move_the_cursor_is_not_usable(monkeypatch, name):
    monkeypatch.setattr(term, "active", lambda: True)
    monkeypatch.setenv("TERM", name)
    assert not menus.usable()


def test_a_stdin_without_a_file_is_not_usable(monkeypatch):
    monkeypatch.setattr(term, "active", lambda: True)
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr("sys.stdin", io.StringIO("1\n"))
    assert not menus.usable()


def test_option_line():
    assert [Option(a, "Go").line for a in ("", "1", "q", "-")] == ["Go", "1. Go", "q. Go", "- Go"]


# ---- autodiag go ----


@pytest.fixture
def demo(data_home) -> Path:
    shutil.copytree(REPO / "examples" / "demo-car", data_home / "vehicles" / "demo-car")
    return data_home / "vehicles" / "demo-car"


@pytest.fixture
def go(terminal, demo, tmp_path):
    """Start `autodiag go ...` on a terminal; `.ran()` gives the commands it ran."""

    def start(*argv: str, book: str = "", codes: dict | None = None, env=None, **kw) -> Terminal:
        log = tmp_path / "ran.jsonl"
        extra = {"BOOK": book, "CODES": json.dumps(codes or {}), **(env or {})}
        t = terminal(GO, str(log), *argv, env=extra, **kw)
        t.ran = lambda: [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
        return t

    return start


def _book(*steps: str) -> str:
    head = 'name = "t"\ntitle = "T"\nsummary = "S"\norder = 1\ncar = "pick"\n'
    return head + "\n".join(steps) + '\n[[steps]]\nkind = "agent"\n'


def _plan(vdir: Path, *commands: str) -> None:
    from autodiag.cli import main

    argv = ["next", "set", "--vehicle", vdir.name, "--reason", "made up"]
    with contextlib.redirect_stdout(io.StringIO()):
        assert main(argv + [a for c in commands for a in ("--step", c)]) == 0


def _choose(t: Terminal, wait_for: str, *keys: bytes) -> None:
    """Wait for a question's menu to be up, then press keys."""
    t.until(wait_for)
    t.until("Arrows and Enter")
    t.send(*keys)


def test_go_answers_every_question_with_arrows(go, demo):
    (demo.parent / "other-car").mkdir()
    t = go("go")
    _choose(t, "Runbooks:", DOWN, ENTER)  # continue
    _choose(t, "Which car?", ENTER)
    _choose(t, "DO THIS", ENTER)
    _choose(t, "Run the next test?", ENTER)  # 1. Cold start
    t.until("  > 1. Cold start")
    while True:  # the pauses of that test and after it
        t.until("Arrows and Enter")
        t.settle()
        if "Open the agent now?" in t.out:
            break
        t.send(ENTER)
    t.send(DOWN, ENTER)
    assert t.end() == 0
    assert "EXIT 0" in t.out and "AGENT OPENED" not in t.out
    assert ["scan", "--vehicle", "demo-car"] in t.ran() and any(c[0] == "cold" for c in t.ran())
    assert "Car: demo-car." in t.out
    assert "TERMINAL AS BEFORE" in t.out


def test_go_answers_by_typing_in_the_menu(go, demo):
    (demo.parent / "other-car").mkdir()
    t = go("go")
    _choose(t, "Runbooks:", b"2", ENTER)
    _choose(t, "Which car?", b"9", ENTER)
    t.until("'9' isn't an answer here. Type a number from 1 to 2, or q to quit.")
    _choose(t, "", b"1", ENTER)
    _choose(t, "DO THIS", b"q", ENTER)
    t.until("EXIT 0")


def test_no_then_space_then_enter_is_no(go, demo):
    _plan(demo, "run: cold --vehicle {vehicle}")
    t = go("go", "continue", "--vehicle", "demo-car")
    _choose(t, "DO THIS", ENTER)
    _choose(t, "Run it now?", DOWN, b" ", ENTER)
    t.until("Arrows and Enter")  # the next question: the plan would have run by now
    assert not any(c[0] == "cold" for c in t.ran())


CONFIRM = _book(
    '[[steps]]\nkind = "run"\ntext = "Save."\ncommand = "fix-check status --vehicle {vehicle} --apply"\n'
    'confirm = "Save it?"'
)


@pytest.mark.parametrize(
    "keys, runs", [([ENTER], False), ([UP, ENTER], True), ([b"yes", ENTER], True), ([b"n", ENTER], False)]
)
def test_a_save_confirm_still_defaults_to_no(go, keys, runs):
    t = go("go", "t", "--vehicle", "demo-car", book=CONFIRM)
    _choose(t, "Save it?", *keys)
    _choose(t, "Open the agent now?", b"n", ENTER)
    assert t.end() == 0
    assert bool(t.ran()) is runs


@pytest.mark.parametrize(
    "extra, keys, answer",
    [
        ('default = "blue"', [ENTER], "blue"),
        ('default = "blue"', [b"dark red", ENTER], "dark red"),
        ('default = "blue"\noptional = true', [DOWN, ENTER], "unknown (left blank)"),
        ('default = "blue"\noptional = true', [b" ", DOWN, b" ", ENTER], "unknown (left blank)"),
        ("optional = true", [ENTER], "unknown (left blank)"),
        ("optional = true", [b"green", ENTER], "green"),
        ("optional = true", [b"a long reply", DOWN, UP, DOWN, ENTER], "a long reply"),  # an arrow never drops it
    ],
)
def test_a_question_with_a_default_takes_arrows_or_text(go, demo, extra, keys, answer):
    book = _book(f'[[steps]]\nkind = "ask"\nkey = "note"\ntext = "Your note?"\ncheck = "text"\n{extra}')
    t = go("go", "t", "--vehicle", "demo-car", book=book)
    _choose(t, "Your note?", *keys)
    _choose(t, "Open the agent now?", b"n", ENTER)
    assert t.end() == 0
    (prompt,) = (demo / "runs").glob("*-t-prompt*.md")
    assert f"- note: {answer}\n" in prompt.read_text()


def test_a_failed_step_and_a_stopped_step_are_menus(go):
    steps = ['[[steps]]\nkind = "run"\ntext = "R"\ncommand = "report {vehicle}"'] * 2
    t = go("go", "t", "--vehicle", "demo-car", book=_book(*steps), codes={"report": [4, 0, "ctrl-c"]})
    _choose(t, "That step failed (exit 4)", ENTER)  # retry
    _choose(t, "Step stopped (Ctrl-C)", ENTER)  # go on
    _choose(t, "Open the agent now?", b"n", ENTER)
    assert t.end() == 0
    assert len(t.ran()) == 3


def test_ctrl_c_in_a_menu_quits_go_as_at_a_typed_prompt(go):
    t = go("go")
    _choose(t, "Runbooks:", b"\x03")
    t.until("EXIT 0")
    t.end()
    assert "TERMINAL AS BEFORE" in t.out


def test_settings_come_back_when_go_is_told_to_stop(go):
    t = go("go")
    _choose(t, "Runbooks:")
    t.settle()
    assert t.mode() != t.before
    t.proc.terminate()
    t.end()
    assert "TERMINAL AS BEFORE" in t.out


# ---- a command that writes to the car stays typed ----


def _to_the_plan(t: Terminal) -> None:
    _choose(t, "DO THIS", ENTER)
    _choose(t, "Run it now?", ENTER)


def _finish(t: Terminal) -> None:
    """Answer whatever menus are left with their highlighted option, and don't open the agent."""
    while "Open the agent now?" not in t.out:
        t.until("Arrows and Enter")
        t.settle()
        if "Open the agent now?" not in t.out:
            t.send(b"q" if "Run the next test?" in t.out else b"", ENTER)
    t.send(b"n", ENTER)
    t.end()


@pytest.mark.parametrize("keys", [[ENTER], [DOWN, ENTER], [UP, UP, ENTER], [b"y", ENTER], [b"1", ENTER]], ids=repr)
def test_no_stray_key_approves_a_clear(go, demo, keys):
    _plan(demo, "run: clear --vehicle {vehicle}")
    t = go("go", "continue", "--vehicle", "demo-car")
    _to_the_plan(t)
    t.until("Type yes to run it; anything else skips it, q quits: ")
    t.settle()
    assert t.mode() == t.before  # an ordinary typed line, no menu
    t.send(*keys)
    t.until("Skipped: not confirmed.")
    _finish(t)
    assert not any(c[0] == "clear" for c in t.ran())


def test_a_typed_yes_approves_a_clear_and_a_failed_clear_is_resent_only_on_a_typed_r(go, demo):
    _plan(demo, "run: clear --vehicle {vehicle}")
    t = go("go", "continue", "--vehicle", "demo-car", codes={"clear": [4, 4]})
    _to_the_plan(t)
    t.until("Type yes to run it; anything else skips it, q quits: ")
    t.send(b"yes", b"\r")
    t.until("r to retry, s to skip, q to quit: ")
    t.settle()
    assert t.mode() == t.before
    t.send(b"\r")
    t.until("isn't an answer here")
    t.until("r to retry, s to skip, q to quit: ")
    clears = [c for c in t.ran() if c[0] == "clear"]
    assert clears == [["clear", "--vehicle", "demo-car", "--yes"]]
    t.send(b"q\r")
    t.end()


# ---- typed answers, unchanged, everywhere else ----

TYPED = "Pick one [1-"


@pytest.mark.parametrize("env, argv", [({"NO_COLOR": "1"}, []), ({"TERM": "dumb"}, []), ({}, ["--plain"])])
def test_plain_runs_ask_for_typed_answers(go, env, argv):
    t = go(*argv, "go", env=env)
    t.until("  1. ")
    t.until(TYPED)
    assert t.mode() == t.before
    t.send(b"q\r")
    assert t.end() == 0
    assert "Arrows" not in t.out and "\x1b" not in t.out


def test_a_window_too_small_for_a_menu_gets_the_typed_prompt(go):
    t = go("go", size=(80, 4))
    t.until(TYPED)
    t.send(b"q\r")
    t.until("EXIT 0")


def test_output_to_a_file_asks_for_typed_answers(go, tmp_path):
    with (tmp_path / "out.txt").open("w") as f:
        t = go("go", stdout=f)
        t.settle(1.5)
        t.send(b"q\r")
        assert t.end() == 0
    text = (tmp_path / "out.txt").read_text()
    assert TYPED in text + t.out and "Arrows" not in text + t.out and "\x1b" not in text


def test_not_a_terminal_is_refused_as_before(go):
    t = go("go", stdin=subprocess.DEVNULL)
    assert t.end() == 0
    assert "EXIT 2" in t.out and "Arrows" not in t.out
