"""`autodiag serve` on a log the real logger writes, from a fake car: both must mean the same by the `read` column."""

import json

from autodiag import home
from autodiag.drive import control, gauges
from test_log_read_column import Car, can_log


def test_the_server_reads_the_real_loggers_marks(data_home):
    vdir = home.vehicles_dir(data_home) / "2015-example-wagon"
    logs = vdir / "logs"
    logs.mkdir(parents=True)
    car = Car(logs, silent=lambda t: t > 40)
    f = gauges.Follower(data_home, clock=lambda: car.clock.t, running=lambda st: True)
    answers, real = [], car.cmd

    def cmd(c, wait=5.0):
        """The server looks at the log just before each request to the car, as if it ran beside the logger."""
        log = next(iter(logs.glob("*.csv")), None)
        if log:
            if not control.state_path(data_home).exists():
                control.state_path(data_home).write_text(json.dumps({"log": str(log)}))
            f.tick()
            rows = max(0, log.read_bytes().count(b"\n") - 1)  # 0: no header yet, or only that
            answers.append((rows, car.clock.t, f.live()))
        return real(c, wait)

    car.cmd = cmd
    rows, marks, want = can_log(vdir, "test_drive_1200", secs=120, car=car)
    assert marks == want
    times = [float(r["t_s"]) for r in rows]
    states = [a["state"] for _, _, a in answers]
    assert states[0] == "starting" and "live" in states and states[-1] == "no_answer"

    zero, checked, carried = min(at - times[n - 1] for n, at, _ in answers if n), 0, 0
    for n, at, a in answers:
        if not n or a["state"] == "starting":
            continue
        for key, got in a["values"].items():
            # the newest row in which the fake car itself says it answered this column
            last = max((i for i in range(n) if key in want[i]), default=None)
            assert got["seen"] == (last is not None), (key, n)
            if last is None:
                continue
            age = at - zero - times[last]
            if age > 61:
                assert got == {"value": None, "age_s": None, "seen": True}
            elif age < 59:
                assert got["value"] == float(rows[last][key]), (key, n)
                assert abs(got["age_s"] - age) < 1, (key, n, got, age)
                checked += 1
                carried += last < n - 1
    assert checked > 500 and carried > 100  # copies in the rows between never look new
    assert all(v["value"] is None and v["seen"] for v in answers[-1][2]["values"].values())
