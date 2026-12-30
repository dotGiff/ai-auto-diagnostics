"""`autodiag serve`: a small read-only web server a phone app asks for live gauges while a drive is logged.

  autodiag serve [--port 8787]           answer until Ctrl-C
  autodiag serve --once [live|gauges]    print the answer the app would get now, then exit
  autodiag serve --demo [--scene NAME]   the same server on a made-up car, for building an app with no car

It answers GET /v1/live (the state, the car and every current value with its age) and GET /v1/gauges (names, units and
decimals), as JSON. docs/phone-server.md describes both.

It follows the drive log autodiag already writes (`autodiag drive`, or the key-on watcher) and finds the running drive
by itself, for your cars and for listings. It never opens the adapter, sends nothing to the car, writes nothing in the
data home and answers on this computer only (127.0.0.1). The answers hold the car's folder name, but no VIN, folder
path, user name or time of day.

--demo needs no data home. Without --scene it plays every scene in turn. With --once it prints one answer from the
scene (without --scene: `drive`) at the point where it shows what it is for, and exits.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import tempfile
import time

from autodiag import config, home
from autodiag.commands._common import live_output, text_of
from autodiag.contract import Command, Result, UsageError
from autodiag.drive import gauge_demo, gauge_server, gauges

CLOCK, SLEEP = gauges.steady, time.sleep
ONCE_S = 10  # --once mid-drive: how long to wait for each value to be read again


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--port", type=int, metavar="N", help="port to answer on (default: [serve] port, else 8787; 0: any free port)"
    )
    parser.add_argument(
        "--once",
        nargs="?",
        const="live",
        choices=tuple(gauge_server.PATHS),
        help="print one answer and exit: `live` (the default) or `gauges`",
    )
    parser.add_argument("--demo", action="store_true", help="serve a made-up car whose log grows as it runs")
    parser.add_argument("--scene", choices=tuple(gauge_demo.SCENES), help="--demo: stay on this one scene")


def _check(ns: argparse.Namespace) -> None:
    if ns.port is not None and not 0 <= ns.port <= 65535:
        raise UsageError("bad_port", f"{ns.port} is not a port number.", "Pass --port with 0 to 65535, e.g. 8787.")
    if ns.scene and not ns.demo:
        raise UsageError("bad_usage", "--scene is for --demo.", f"Run `autodiag serve --demo --scene {ns.scene}`.")


def _say(line: str) -> None:
    with contextlib.suppress(OSError, ValueError):  # nobody reads the output any more: the demo plays on
        print(line, flush=True)


def _once(which: str) -> Result:
    follower = gauges.Follower(home.require_home(), clock=CLOCK)
    follower.tick()
    until = CLOCK() + ONCE_S
    while which == "live" and follower.joining() and CLOCK() < until:
        SLEEP(gauge_server.READ_EVERY_S)
        follower.tick()
    return _answer(which, follower)


def _once_demo(which: str, scene: str) -> Result:
    """The answer once `scene` shows what it is for. The demo's clock is moved by hand, so nothing waits."""
    now = 0.0
    with tempfile.TemporaryDirectory(prefix="autodiag-demo-") as folder:
        demo = gauge_demo.Demo(folder, clock=lambda: now, scene=scene)
        follower = gauges.Follower(demo.home, clock=lambda: now, running=demo.running)
        while True:
            demo.step()
            follower.tick()
            if now >= gauge_demo.SCENES[scene].shows:
                return _answer(which, None if demo.muted() else follower)
            now += gauge_server.READ_EVERY_S


def _answer(which: str, follower: gauges.Follower | None) -> Result:
    """follower None: the demo's server isn't answering."""
    path, answer = gauge_server.PATHS[which], None
    if follower:
        answer = follower.live() if which == "live" else follower.gauge_list()
    shown = json.dumps(answer, indent=2, ensure_ascii=False) if follower else "No answer: the server isn't replying."
    return Result(data={"address": None, "path": path, "answer": answer}, text=f"{path}\n{shown}")


def _serve(port: int, follower: gauges.Follower, demo: gauge_demo.Demo | None = None) -> str:
    """Answer until Ctrl-C (or SIGTERM). Returns the address it had."""

    def step() -> None:
        if demo:
            demo.step()
        follower.tick()

    server = gauge_server.GaugeServer(port, follower, muted=demo.muted if demo else lambda: False)
    if demo:  # the address on every line: a terminal shows only the last few
        demo.say = lambda line: _say(f"{server.address}  {line}")
    try:
        with gauge_server.reading(step):
            print(f"Answering {server.address}/v1/live and {server.address}/v1/gauges. Ctrl-C stops it.", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return server.address


def _run(ns: argparse.Namespace) -> Result:
    _check(ns)
    if ns.once and ns.demo:
        return _once_demo(ns.once, ns.scene or "drive")
    if ns.once:
        return _once(ns.once)
    if ns.demo:
        h = home.home_dir()
        port = config.get("serve.port", ns.port, h if h.is_dir() else None)
        with live_output() as tee, tempfile.TemporaryDirectory(prefix="autodiag-demo-") as folder:
            demo = gauge_demo.Demo(folder, clock=CLOCK, scene=ns.scene)
            address = _serve(port, gauges.Follower(demo.home, clock=CLOCK, running=demo.running), demo)
    else:
        h = home.require_home()
        port = config.get("serve.port", ns.port, h)
        with live_output() as tee:
            address = _serve(port, gauges.Follower(h, clock=CLOCK))
    return Result(data={"address": address, "path": None, "answer": None}, text=f"{text_of(tee)}\nStopped.")


COMMAND = Command(
    name="serve",
    summary="Answer a phone app's requests for live gauges from the running drive's log (read-only).",
    run=_run,
    result_keys=("address", "path", "answer"),
    add_arguments=_add_arguments,
    example_argv=("--once",),
    error_argv=("--port", "99999"),
    needs_home=False,  # --demo has its own; everything else checks it itself
    description=__doc__,
)
