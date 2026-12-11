"""Clock-time helpers for logs that cross midnight. Stdlib only.

Moved unchanged from the old repo's `tools/platform_util.py` (MidnightUnwrap, nearest_day), the only parts of it
the analysis modules use.
"""


class MidnightUnwrap:
    """Clock times (seconds of day) in file order → a monotonic timeline: a time that jumps back by more than
    12 h crossed midnight, so it and everything after it gets +24 h (drives logged 23:58 → 00:03)."""

    def __init__(self):
        self.prev, self.days = None, 0

    def __call__(self, sod):
        if self.prev is not None and sod + self.days * 86400 < self.prev - 43200:
            self.days += 1
        self.prev = sod + self.days * 86400
        return self.prev


def nearest_day(sod, log_a, log_b):
    """A clock time (seconds of day) on a log's timeline (log_a..log_b, from MidnightUnwrap): the day (−1, 0, +1)
    that puts it in or nearest the log, so a remark or mark at 00:01 lands in a 23:58 → 00:03 log."""
    return min((sod + k * 86400 for k in (0, 1, -1)), key=lambda t: max(log_a - t, t - log_b, 0))
