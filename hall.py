# Finding the home magnet with a linear (analog) Hall sensor. No hardware
# imports. Readings are in millivolts, positions in microsteps.
#
# A pass is the stretch where the reading is more than half the threshold away
# from the baseline, and it only counts if it goes over the whole threshold.
# Its place is the centre of area of (deviation - half threshold) over the
# position, so it does not depend on the direction, the speed or how often the
# sensor was read.


def median(values):
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


class PassDetector:
    SPACING = 20     # steps between readings that move the baseline
    WINDOW = 31      # the baseline is the median of this many
    QUIET = 100      # steps of quiet needed before a pass can count

    def __init__(self, threshold, polarity, seed, max_pass):
        """seed: readings taken at standstill before the search."""
        self.threshold = float(threshold)
        self.half = self.threshold / 2.0
        self.polarity = polarity          # "either", "positive", "negative"
        self.max_pass = max_pass
        self.window = list(seed)[-self.WINDOW:]
        self.baseline = median(self.window)
        self.error = None
        self._base_at = None
        self._quiet_from = None
        self._armed = False
        self._last = None                 # (position, excess)
        self._start = None

    def _add(self, position, excess):
        last_position, last_excess = self._last
        width = abs(position - last_position)
        weight = (excess + last_excess) * width / 2.0
        self._sum += weight
        self._moment += weight * ((position + last_position) / 2.0 - self._start)

    def feed(self, position, reading):
        """Returns (centre, sign) when a pass has just ended, else None."""
        deviation = reading - self.baseline
        size = abs(deviation)
        sign = 1 if deviation > 0 else -1
        excess = max(0.0, size - self.half)
        result = None
        if size > self.half:
            if self._start is None:
                self._start = position
                self._counts = self._armed
                self._peak = 0.0
                self._sign = sign
                self._sum = 0.0
                self._moment = 0.0
            if self._last is not None:
                self._add(position, excess)
            if size > self._peak:
                self._peak = size
                self._sign = sign
            if (self._peak > self.threshold
                    and abs(position - self._start) > self.max_pass):
                self.error = (
                    "the reading stayed away from the baseline for more than "
                    "%d steps. The magnet was probably on the sensor at the "
                    "start: turn the plate away from it and try again. Else "
                    "raise hall_threshold_mv or hall_max_pass_steps"
                    % self.max_pass)
        else:
            if self._start is not None:
                self._add(position, excess)
                if self._peak > self.threshold:
                    wanted = (self.polarity == "either"
                              or (self.polarity == "positive") == (self._sign > 0))
                    if self._counts and wanted and self._sum > 0:
                        result = (self._start + self._moment / self._sum,
                                  self._sign)
                    self._armed = False
                    self._quiet_from = position
                self._start = None
            if not self._armed:
                if self._quiet_from is None:
                    self._quiet_from = position
                elif abs(position - self._quiet_from) >= self.QUIET:
                    self._armed = True
            if self._base_at is None or abs(position - self._base_at) >= self.SPACING:
                self._base_at = position
                self.window.append(reading)
                if len(self.window) > self.WINDOW:
                    self.window.pop(0)
                self.baseline = median(self.window)
        self._last = (position, excess)
        return result
