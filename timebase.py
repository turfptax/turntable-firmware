# Board clock and the position log. No hardware imports.

from array import array


class Clock:
    """Turns the wrapping ticks_us counter into a count that never wraps.

    now() must be called at least once every few minutes. The main loop calls
    it about every millisecond.
    """

    def __init__(self, ticks_us, ticks_diff):
        self._ticks_us = ticks_us
        self._ticks_diff = ticks_diff
        self.raw = ticks_us()
        self.total = self.raw

    def now(self):
        raw = self._ticks_us()
        self.total += self._ticks_diff(raw, self.raw)
        self.raw = raw
        return self.total


class RingLog:
    """Rows of (time, microsteps, steps per second). Row numbers only grow."""

    def __init__(self, size):
        self.size = size
        self.count = 0
        self._t = array("q", [0] * size)
        self._p = array("q", [0] * size)
        self._v = array("i", [0] * size)

    def add(self, t_us, steps, sps):
        i = self.count % self.size
        self._t[i] = t_us
        self._p[i] = steps
        self._v[i] = sps
        self.count += 1

    def oldest(self):
        return max(0, self.count - self.size)

    def read(self, since, limit):
        start = max(since, self.oldest())
        stop = min(self.count, start + limit)
        rows = []
        for n in range(start, stop):
            i = n % self.size
            rows.append([n, self._t[i], self._p[i], self._v[i]])
        return rows, max(stop, start)
