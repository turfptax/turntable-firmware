# Motion: ramps, positioned moves, home search, position keeping and the log.
# All hardware goes through the `hw` object (see hw.py), so this file runs
# on a PC with a fake.
#
# Position is in microsteps as counted from the STEP pulses. It never comes
# from the target of a move.

import math

from hall import PassDetector, median
from timebase import RingLog

COUNT_PERIOD = 32000     # the pulse counter goes back to 0 at this count
HOME_QUIET_STEPS = 100   # sensor must be inactive this long before an edge counts


class MotionError(Exception):
    pass


class Motion:
    def __init__(self, hw, clock, log, values, tick_ms=10, min_sps=16,
                 scan_rows=1000):
        self.scan_log = RingLog(scan_rows)   # (time, steps, millivolts)
        self.scan_id = 0
        self.scanning = None
        self.hall_baseline = None
        self.search_error = None
        self.hw = hw
        self.clock = clock
        self.log = log
        self.values = values          # the live settings dictionary
        self.tick_us = tick_ms * 1000
        self.min_sps = min_sps
        self.events = []
        self.enabled = False
        self.homed = False
        self.zeroed = False
        self.position = 0
        self.mode = "idle"            # idle, run, move, stop, home, measure
        self.direction = 1
        self.speed = 0.0              # ramp value, steps per second
        self.out_sps = 0              # rate the PWM is putting out
        self.cruise = 0.0
        self.target = 0
        self.pending_run = 0
        self.reason = ""
        self.settle_until = None
        self.run_deadline = None
        self._last_raw = 0
        self._last_read = clock.now()
        self._fraction = 0.0
        self._last_tick = self._last_read
        self._last_log = self._last_read
        self._idle_since = self._last_read
        self._search = None
        self.hw.enable(False)

    # ----- helpers -----

    def busy(self):
        return self.mode != "idle" or self.settle_until is not None

    def signed_sps(self):
        return self.out_sps * self.direction

    def degrees(self, steps=None):
        per_turn = self.values["steps_per_turn"]
        if per_turn is None:
            return None
        if steps is None:
            steps = self.position
        return (steps % per_turn) * 360.0 / per_turn

    def _log(self, now):
        self.log.add(now, self.position, self.signed_sps())
        self._last_log = now

    def _event(self, name, extra=None):
        now = self.clock.now()
        event = {"ev": name, "t_us": self.clock.raw, "t64_us": now,
                 "steps": self.position, "deg": self.degrees()}
        if extra:
            event.update(extra)
        self.events.append(event)

    def update_position(self, now):
        elapsed = now - self._last_read
        self._last_read = now
        expected = self.out_sps * elapsed / 1000000.0
        if self.hw.counted:
            raw = self.hw.count()
            delta = raw - self._last_raw
            self._last_raw = raw
            # The direction is fixed between two zeroings, so the counter only
            # wraps one way. The pulse rate tells how many times it wrapped.
            wraps = int(round((expected * self.direction - delta)
                              / float(COUNT_PERIOD)))
            self.position += delta + wraps * COUNT_PERIOD
        else:
            self._fraction += expected
            whole = int(self._fraction)
            self._fraction -= whole
            self.position += whole * self.direction

    def _output(self, now, sps):
        """Change the pulse rate. The position is read first."""
        sps = int(sps + 0.5)
        if sps == self.out_sps:
            return
        self.update_position(now)
        self.hw.set_rate(sps)
        self.out_sps = sps
        self._log(now)

    # ----- commands -----

    def enable(self):
        self.enabled = True
        self.hw.enable(True)
        self._idle_since = self.clock.now()

    def disable(self):
        if self.busy():
            self.halt("disable")
        self.enabled = False
        self.hw.enable(False)

    def _need_enabled(self):
        if not self.enabled:
            raise MotionError("driver is off: send enable first")

    def _check_speed(self, sps):
        if sps > self.values["max_sps"]:
            raise MotionError("speed %d is above max_sps %d steps per second"
                              % (sps, self.values["max_sps"]))
        if sps < self.min_sps:
            raise MotionError("speed must be at least %d steps per second"
                              % self.min_sps)

    def _start(self, mode, direction, cruise):
        now = self.clock.now()
        self.update_position(now)
        self.scanning = None
        self.search_error = None
        self.hw.enable(True)
        self.direction = direction
        self.hw.invert = self.values["invert"]
        self.hw.set_direction(direction)
        self.hw.zero_count()
        self._last_raw = 0
        self._fraction = 0.0
        self.mode = mode
        self.cruise = float(cruise)
        self.speed = float(min(self.values["start_sps"], cruise))
        self._last_tick = now
        self._output(now, self.speed)

    def turn(self, sps):
        """Continuous turn, signed steps per second. Renews the run timeout."""
        self._need_enabled()
        if sps == 0:
            self.stop()
            return
        self._check_speed(abs(sps))
        if self.mode not in ("idle", "run") and not (
                self.mode == "stop" and self.reason in ("reverse", "stop")):
            raise MotionError("busy: send stop first")
        now = self.clock.now()
        self.run_deadline = now + self.values["max_run_s"] * 1000000
        direction = 1 if sps > 0 else -1
        self.pending_run = 0
        if self.mode == "idle" and self.settle_until is None:
            self._start("run", direction, abs(sps))
        elif self.settle_until is None and direction == self.direction:
            self.mode = "run"
            self.cruise = float(abs(sps))
        else:
            self.pending_run = sps
            if self.settle_until is None:
                self.mode = "stop"
                self.reason = "reverse"

    def move_to(self, target, sps, reason="move"):
        self._need_enabled()
        self._check_speed(sps)
        if self.busy():
            raise MotionError("busy: send stop first")
        distance = target - self.position
        self.target = target
        self.reason = reason
        if distance == 0:
            self._event("done", {"reason": reason})
            return
        self._start("move", 1 if distance > 0 else -1, sps)

    def search(self, mode, direction, sps, save):
        """Find the home mark. mode is home (one edge) or measure (two edges)."""
        self._need_enabled()
        if self.hw.home_mode == "none":
            raise MotionError("no home sensor: set HOME_MODE in ttcfg.py")
        self._check_speed(sps)
        if self.busy():
            raise MotionError("busy: send stop first")
        self._search = {"mode": mode, "first": None, "edge": None, "quiet": None,
                        "armed": False, "save": save, "sign": None,
                        "from": self.position}
        if self.hw.home_mode == "analog":
            longest = self.values["hall_max_pass_steps"]
            per_turn = self.values["steps_per_turn"]
            if per_turn is not None:
                longest = min(longest, int(per_turn / 4))
            detector = PassDetector(self.values["hall_threshold_mv"],
                                    self.values["hall_polarity"],
                                    self._still_readings(), longest)
            self.hall_baseline = detector.baseline
            self._search["detector"] = detector
        now = self.clock.now()
        self.run_deadline = now + self.values["max_run_s"] * 1000000
        self.reason = mode
        self._start(mode, direction, sps)

    def _still_readings(self):
        return [self.hw.hall_read(4) for _ in range(31)]

    def scan(self, steps, sps):
        """Turn `steps` and record (position, sensor reading) pairs."""
        self._need_enabled()
        if self.hw.home_mode != "analog":
            raise MotionError('scan needs HOME_MODE = "analog" in ttcfg.py')
        self._check_speed(sps)
        if self.busy():
            raise MotionError("busy: send stop first")
        if steps == 0:
            raise MotionError("scan needs steps other than 0")
        every = max(1, int(math.ceil(abs(steps) / float(self.scan_log.size - 2))))
        self.hall_baseline = median(self._still_readings())
        self.scan_log.count = 0
        self.scan_id += 1
        self.move_to(self.position + steps, sps, "scan")
        self.scanning = {"every": every, "at": None}
        self._record_scan(self.clock.now())
        return every

    def _record_scan(self, now, last=False):
        at = self.scanning["at"]
        if (at is None or abs(self.position - at) >= self.scanning["every"]
                or (last and self.position != at)):
            self.scanning["at"] = self.position
            self.scan_log.add(now, self.position,
                              int(round(self.hw.hall_read(4))))

    def stop(self):
        self.pending_run = 0
        if self.mode != "idle" and self.settle_until is None:
            self.mode = "stop"
            self.reason = "stop"
        elif self.settle_until is not None:
            self.reason = "stop"
        else:
            self._event("done", {"reason": "stop"})

    def halt(self, reason="halt"):
        """Pulses off at once, no ramp."""
        self.pending_run = 0
        self._search = None
        self.reason = reason
        if self.out_sps:
            self._end_pulses(self.clock.now())
        elif self.settle_until is None:
            self.mode = "idle"
            self._event("done", {"reason": reason})

    def zero(self):
        if self.busy():
            raise MotionError("busy: send stop first")
        self.position = 0
        self.zeroed = True
        self.scanning = None
        self.homed = False
        self._log(self.clock.now())

    def fault(self, message):
        self.pending_run = 0
        self._search = None
        if self.out_sps:
            self.reason = "fault"
            self._end_pulses(self.clock.now())
        self.enabled = False
        self.hw.enable(False)
        self._event("fault", {"error": message})

    # ----- running -----

    def _end_pulses(self, now):
        rate = self.out_sps
        self.update_position(now)
        self.hw.stop_pulses()
        self.out_sps = 0
        self.speed = 0.0
        self.mode = "idle"
        # The PWM finishes its running period before it goes quiet.
        self.settle_until = now + int(1500000 / max(rate, 1)) + 1000

    def _settled(self, now):
        self.update_position(now)
        self.settle_until = None
        self._idle_since = now
        self._log(now)
        if self.pending_run and self.enabled:
            sps = self.pending_run
            self.pending_run = 0
            self._start("run", 1 if sps > 0 else -1, abs(sps))
            return
        search = self._search
        self._search = None
        if search is not None and search["edge"] is not None:
            self._finish_search(search)
            return
        extra = {"reason": self.reason}
        if self.search_error:
            extra["error"] = self.search_error
            self.search_error = None
        if self.scanning is not None:
            self._record_scan(now, True)
            self.scanning = None
            extra["rows"] = self.scan_log.count
        self._event("done", extra)

    def _finish_search(self, search):
        extra = {"reason": search["mode"]}
        self.position -= int(round(search["edge"]))
        self.homed = True
        self.zeroed = True
        if search["mode"] == "measure":
            per_turn = round(abs(search["edge"] - search["first"]), 2)
            extra["steps_per_turn"] = per_turn
            extra["save"] = search["save"]
        self._log(self.clock.now())
        self._event("home", extra)

    def _digital_mark(self, search):
        """Position where the sensor just became active, or None."""
        if self.hw.home_active():
            if search["armed"]:
                search["armed"] = False
                search["quiet"] = None
                return self.position
            search["quiet"] = None
        elif not search["armed"]:
            if search["quiet"] is None:
                search["quiet"] = self.position
            elif abs(self.position - search["quiet"]) >= HOME_QUIET_STEPS:
                search["armed"] = True
        return None

    def _analog_mark(self, search):
        """Centre of a magnet pass that just ended, or None."""
        detector = search["detector"]
        found = detector.feed(self.position, self.hw.hall_read(4))
        self.hall_baseline = detector.baseline
        if detector.error:
            self.search_error = detector.error
            self._search = None
            self.reason = "home failed"
            self.mode = "stop"
            return None
        if found is None:
            return None
        centre, sign = found
        # The second pass of a measure must be the same pole as the first.
        if search["sign"] is not None and sign != search["sign"]:
            return None
        search["sign"] = sign
        return centre

    def _watch_home(self):
        search = self._search
        if search is None or search["edge"] is not None:
            return
        if self.hw.home_mode == "analog":
            mark = self._analog_mark(search)
        else:
            mark = self._digital_mark(search)
        if self._search is None:
            return
        if mark is not None:
            if self.mode == "home" or search["first"] is not None:
                search["edge"] = mark
                self.mode = "stop"
                return
            search["first"] = mark
        per_turn = self.values["steps_per_turn"]
        if per_turn is not None:
            limit = per_turn * (1.5 if search["first"] is None else 2.6)
            if abs(self.position - search["from"]) > limit:
                self._search = None
                self.reason = "home mark not found"
                self.mode = "stop"

    def _tick(self, now):
        elapsed = now - self._last_tick
        self._last_tick = now
        # A late tick must not make one big jump in speed.
        step = self.values["accel_sps2"] * min(elapsed, 3 * self.tick_us) / 1000000.0
        low = float(min(self.values["start_sps"], self.cruise))
        want = self.cruise
        if self.mode == "move":
            left = (self.target - self.position) * self.direction
            left -= self.speed * self.tick_us / 1000000.0
            brake = math.sqrt(low * low
                              + 2.0 * self.values["accel_sps2"] * max(left, 0))
            want = min(want, brake)
        elif self.mode == "stop":
            if self.speed <= low:
                self._end_pulses(now)
                return
            want = low
        if self.speed < want:
            self.speed = min(self.speed + step, want)
        else:
            self.speed = max(self.speed - step, want)
        self._output(now, max(self.speed, self.min_sps))

    def service(self):
        """Call as often as possible."""
        now = self.clock.now()
        self.update_position(now)
        if self.scanning is not None:
            self._record_scan(now)
        if self.settle_until is not None:
            if now >= self.settle_until:
                self._settled(now)
            return
        if self.mode == "idle":
            if (self.enabled and self.values["idle"] == "off"
                    and now - self._idle_since
                    >= self.values["idle_off_s"] * 1000000):
                self.hw.enable(False)
            return
        if self.mode == "move":
            if (self.target - self.position) * self.direction <= 0:
                self._end_pulses(now)
                return
        elif self.mode in ("home", "measure"):
            self._watch_home()
        if self.mode in ("run", "home", "measure") and now >= self.run_deadline:
            self.mode = "stop"
            self.reason = "max_run"
            self._search = None
            self.pending_run = 0
        if now - self._last_tick >= self.tick_us:
            self._tick(now)
        if self.out_sps and now - self._last_log >= 1000000 // self.values["report_hz"]:
            self._log(now)
