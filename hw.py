# The motor pins: PWM for STEP, pulse counter on the same pin, DIR, EN, home.
# This is the only file, with net.py and app.py, that touches the hardware.

import time

import machine

try:
    import esp32
except ImportError:
    esp32 = None

from stepper import COUNT_PERIOD


class MissingApi(Exception):
    pass


def require(cfg=None):
    """Stop at start, with a clear text, if this firmware lacks what we use."""
    missing = []
    if cfg is not None:
        if cfg.HOME_MODE == "analog" and not hasattr(
                getattr(machine, "ADC", None), "read_uv"):
            missing.append("machine.ADC.read_uv")
        if cfg.WDT_MS and not hasattr(machine, "WDT"):
            missing.append("machine.WDT")
    for name in ("Pin", "PWM", "UART", "reset"):
        if not hasattr(machine, name):
            missing.append("machine." + name)
    for name in ("ticks_us", "ticks_ms", "ticks_diff", "sleep_ms"):
        if not hasattr(time, name):
            missing.append("time." + name)
    pcnt = getattr(esp32, "PCNT", None)
    if pcnt is not None:
        for name in ("value", "start", "INCREMENT", "IGNORE", "NORMAL", "REVERSE"):
            if not hasattr(pcnt, name):
                missing.append("esp32.PCNT." + name)
    if missing:
        raise MissingApi("this MicroPython build lacks: " + ", ".join(missing)
                         + ". Flash MicroPython 1.30 or newer for ESP32-S3 or S2.")


def reset_cause_name():
    """Why the board last started. Brownout shows as power_on."""
    read = getattr(machine, "reset_cause", None)
    if read is None:
        return "not available"
    cause = read()
    for name in ("PWRON_RESET", "HARD_RESET", "WDT_RESET", "DEEPSLEEP_RESET",
                 "SOFT_RESET"):
        if getattr(machine, name, None) == cause:
            return {"PWRON_RESET": "power_on", "HARD_RESET": "hard",
                    "WDT_RESET": "watchdog", "DEEPSLEEP_RESET": "deep_sleep",
                    "SOFT_RESET": "soft"}[name]
    return "unknown (%s)" % cause


class MotorPins:
    def __init__(self, cfg, invert=False):
        Pin = machine.Pin
        self._en = Pin(cfg.PIN_EN, Pin.OUT, value=1)    # driver off first
        # Then the 5 V for the driver. It has the whole Wi-Fi start to settle
        # before the driver is first asked anything.
        self.supply_pin = getattr(cfg, "PIN_SUPPLY_ON", None)
        self._supply = None
        if self.supply_pin is not None:
            self._supply = Pin(self.supply_pin, Pin.OUT, value=1)
        self._step = Pin(cfg.PIN_STEP, Pin.OUT, value=0)
        # On the esp32 port Pin.OUT also leaves the input path on, so the
        # pulse counter can read DIR and STEP while they are outputs.
        self._dir = Pin(cfg.PIN_DIR, Pin.OUT, value=1)
        self.invert = invert
        self._sign = 1
        self._home = None
        self._adc = None
        self._home_level = cfg.HOME_ACTIVE
        self.home_mode = cfg.HOME_MODE
        if self.home_mode == "digital":
            if cfg.HOME_PULL_UP:
                self._home = Pin(cfg.PIN_HOME, Pin.IN, Pin.PULL_UP)
            else:
                self._home = Pin(cfg.PIN_HOME, Pin.IN)
        elif self.home_mode == "analog":
            # ADC1 only (ADC2 is taken by Wi-Fi), and GPIO3 is a strapping pin.
            if cfg.PIN_HOME not in (1, 2, 4, 5, 6, 7, 8, 9, 10):
                raise MissingApi("PIN_HOME must be an ADC1 pin: GPIO 1 to 10, "
                                 "not 3")
            self._adc = machine.ADC(Pin(cfg.PIN_HOME),
                                    atten=machine.ADC.ATTN_11DB)
        elif self.home_mode != "none":
            raise MissingApi('HOME_MODE must be "none", "digital" or "analog"')
        self.counted = False
        self.counter_error = None
        self._pcnt = None
        pcnt = getattr(esp32, "PCNT", None)
        if cfg.COUNTER != "none" and pcnt is not None:
            source = self._step
            if cfg.PIN_COUNT is not None:
                source = Pin(cfg.PIN_COUNT, Pin.IN)
            self._pcnt = pcnt(cfg.PCNT_UNIT, channel=0, pin=source,
                              rising=pcnt.INCREMENT, falling=pcnt.IGNORE,
                              mode_pin=self._dir, mode_low=pcnt.REVERSE,
                              mode_high=pcnt.NORMAL, filter=0,
                              min=-COUNT_PERIOD, max=COUNT_PERIOD)
            self._pcnt.start()
            self.counted = True
        # PWM comes after the counter so that its output routing is last.
        self._pwm = machine.PWM(self._step, freq=1000, duty_u16=0)
        if self.counted:
            self._self_test()

    def _self_test(self):
        """Send 50 pulses each way with the driver off and count them."""
        for direction in (1, -1):
            self.set_direction(direction)
            self.zero_count()
            self.set_rate(1000)
            time.sleep_ms(50)
            self.stop_pulses()
            time.sleep_ms(3)
            seen = self.count() * direction
            if not 35 <= seen <= 75:
                self.counter_error = (
                    "expected about 50 counts in direction %d, saw %d. Try the "
                    "jumper option PIN_COUNT in ttcfg.py" % (direction, seen))
                break
        self.set_direction(1)
        self.zero_count()

    def enable(self, on):
        self._en.value(0 if on else 1)

    def set_direction(self, direction):
        self._sign = -1 if self.invert else 1
        self._dir.value(1 if direction * self._sign > 0 else 0)

    def set_rate(self, sps):
        self._pwm.freq(sps)
        self._pwm.duty_u16(32768)

    def stop_pulses(self):
        self._pwm.duty_u16(0)

    def count(self):
        if self._pcnt is None:
            return 0
        return self._pcnt.value() * self._sign

    def zero_count(self):
        if self._pcnt is not None:
            self._pcnt.value(0)

    def home_active(self):
        if self._home is None:
            return None
        return self._home.value() == self._home_level

    def hall_read(self, samples=4):
        """Millivolts, the mean of a few calibrated readings."""
        total = 0
        for _ in range(samples):
            total += self._adc.read_uv()
        return total / (samples * 1000.0)

    def off(self):
        """Last resort: pulses off, driver off."""
        try:
            self._pwm.duty_u16(0)
        finally:
            self._en.value(1)
